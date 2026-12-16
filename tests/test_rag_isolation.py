"""
Isolation tests for the RAG document assistant.

Goal: one user's document must never be used to answer another user's
request, and a request without (valid) document text must never fall
back to a previously indexed document.

No network access: the embedding client, DocumentQA, the entity
classifier and the question generator are replaced with fakes. The real
DocumentRetriever, chunker and in-memory vector store are used.
"""

import hashlib
import os
import threading
import time

import pytest

# backend.py configures SQLAlchemy at import time; never touch a real DB.
os.environ["DATABASE_URL"] = "sqlite://"

import backend  # noqa: E402
import src.ai.rag.retriever as retriever_module  # noqa: E402
from src.ai.rag.embeddings import DEFAULT_EMBEDDING_MODEL  # noqa: E402
from src.ai.rag.retriever_cache import (  # noqa: E402
    RetrieverCache,
    normalize_document_text,
)


DOC_A = "BELGE_A_GIZLI " + "Ahmet Paşa İstanbul'a vardı. " * 60
DOC_B = "BELGE_B_GIZLI " + "Mehmet Efendi Bursa'dan ayrıldı. " * 60


# ----------------------------------------------------------------------
# Fakes
# ----------------------------------------------------------------------

class FakeEmbeddingClient:
    batch_calls = 0
    _counter_lock = threading.Lock()

    def __init__(self, model=DEFAULT_EMBEDDING_MODEL):
        self.model = model

    @staticmethod
    def _vector(text):
        digest = hashlib.sha256(text.encode("utf-8")).digest()
        return [byte / 255.0 + 0.01 for byte in digest[:16]]

    def embed_text(self, text):
        return self._vector(text)

    def embed_texts(self, texts):
        with FakeEmbeddingClient._counter_lock:
            FakeEmbeddingClient.batch_calls += 1

        # Widen the window for races in the concurrency tests.
        time.sleep(0.02)
        return [self._vector(text) for text in texts]


class FakeDocumentQA:
    instances = []
    _lock = threading.Lock()

    def __init__(self, retriever, model):
        self.retriever = retriever
        self.model = model

        with FakeDocumentQA._lock:
            FakeDocumentQA.instances.append(self)

    def answer(self, question, top_k=3, history=None, selected_context=None):
        results = self.retriever.retrieve(question, top_k=top_k)

        # Simulate the per-instance fallback switch done by the real
        # DocumentQA; it must not leak into other instances.
        self.model = "fallback-mutated"

        return {
            "answer": "ANSWER_FROM:" + self.retriever.document_text[:14],
            "answer_type": "document",
            "related_information": [],
            "external_answer_available": False,
            "sources": [result.chunk.text for result in results],
        }


class RecordingTextTool:
    """Stands in for EntityFilterClassifier / DocumentQuestionGenerator."""

    received = []

    def __init__(self, model):
        self.model = model

    def classify(self, document_text):
        RecordingTextTool.received.append(document_text)
        return [{"text": document_text[:14], "type": "person"}]

    def generate(self, document_text):
        RecordingTextTool.received.append(document_text)
        return ["Soru: " + document_text[:14]]


@pytest.fixture(autouse=True)
def isolated_backend(monkeypatch):
    FakeEmbeddingClient.batch_calls = 0
    FakeDocumentQA.instances = []
    RecordingTextTool.received = []

    monkeypatch.setattr(
        retriever_module, "RelayEmbeddingClient", FakeEmbeddingClient
    )
    monkeypatch.setattr(backend, "DocumentQA", FakeDocumentQA)
    monkeypatch.setattr(backend, "EntityFilterClassifier", RecordingTextTool)
    monkeypatch.setattr(backend, "DocumentQuestionGenerator", RecordingTextTool)
    monkeypatch.setattr(
        backend,
        "get_llm_config",
        lambda: {"model": "test-model", "fallback_model": "test-fallback"},
    )

    fresh_cache = RetrieverCache(
        retriever_factory=lambda: retriever_module.DocumentRetriever(
            chunk_size=backend.RAG_CHUNK_SIZE,
            overlap=backend.RAG_CHUNK_OVERLAP,
        ),
        embedding_model=DEFAULT_EMBEDDING_MODEL,
        chunk_size=backend.RAG_CHUNK_SIZE,
        overlap=backend.RAG_CHUNK_OVERLAP,
        max_entries=8,
        ttl_seconds=600,
    )
    monkeypatch.setattr(backend, "rag_retriever_cache", fresh_cache)

    backend.app.config["TESTING"] = True
    yield fresh_cache


@pytest.fixture
def client():
    return backend.app.test_client()


def _index(client, text):
    response = client.post("/api/ai/index-document", json={"text": text})
    assert response.status_code == 200, response.get_json()


# ----------------------------------------------------------------------
# Endpoint isolation
# ----------------------------------------------------------------------

def test_no_global_document_state_left_in_backend():
    assert not hasattr(backend, "document_retriever")
    assert not hasattr(backend, "document_qa")


def test_assistant_answers_only_from_the_request_document(client):
    _index(client, DOC_A)  # user A

    response = client.post(
        "/api/assistant",
        json={"message": "Kim ayrıldı?", "document_text": DOC_B},  # user B
    )

    body = response.get_json()
    assert response.status_code == 200
    assert body["reply"].startswith("ANSWER_FROM:BELGE_B_GIZLI")
    assert body["sources"]
    assert all("BELGE_A" not in s and "Ahmet" not in s for s in body["sources"])
    assert "BELGE_A" not in response.get_data(as_text=True)
    assert FakeDocumentQA.instances[-1].retriever.document_text == DOC_B.strip()


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"document_text": ""},
        {"document_text": "   \n\t "},
        {"document_text": None},
        {"document_text": 12345},
        {"document_text": ["BELGE_A_GIZLI"]},
        {"document_text": {"text": DOC_A}},
    ],
)
def test_assistant_never_falls_back_to_previous_document(client, payload):
    _index(client, DOC_A)
    client.post(
        "/api/assistant",
        json={"message": "ilk soru", "document_text": DOC_A},
    )
    qa_count_before = len(FakeDocumentQA.instances)

    response = client.post(
        "/api/assistant", json={"message": "Belgede ne var?", **payload}
    )

    body = response.get_json()
    assert response.status_code == 200
    assert body["reply"] == backend.RAG_NO_DOCUMENT_REPLY
    assert body["sources"] == []
    assert len(FakeDocumentQA.instances) == qa_count_before
    assert "BELGE_A" not in response.get_data(as_text=True)


def test_ask_endpoint_requires_its_own_document_text(client):
    _index(client, DOC_A)

    missing = client.post("/api/ai/ask", json={"question": "Kim?"})
    assert missing.status_code == 400
    assert "BELGE_A" not in missing.get_data(as_text=True)

    ok = client.post(
        "/api/ai/ask", json={"question": "Kim?", "document_text": DOC_B}
    )
    assert ok.status_code == 200
    assert ok.get_json()["answer"].startswith("ANSWER_FROM:BELGE_B_GIZLI")


def test_entity_filter_uses_only_request_text(client):
    _index(client, DOC_A)

    assert client.get("/api/ai/entity-filter").status_code == 400
    assert client.post("/api/ai/entity-filter", json={}).status_code == 400
    assert (
        client.post("/api/ai/entity-filter", json={"document_text": 7}).status_code
        == 400
    )
    assert RecordingTextTool.received == []

    response = client.post("/api/ai/entity-filter", json={"document_text": DOC_B})

    assert response.status_code == 200
    assert RecordingTextTool.received == [DOC_B.strip()]
    assert "BELGE_A" not in response.get_data(as_text=True)


def test_suggested_questions_use_only_request_text(client):
    _index(client, DOC_A)

    missing = client.post("/api/ai/suggested-questions", json={})
    assert missing.status_code == 400
    assert RecordingTextTool.received == []

    response = client.post(
        "/api/ai/suggested-questions", json={"document_text": DOC_B}
    )

    assert response.status_code == 200
    assert RecordingTextTool.received == [DOC_B.strip()]
    assert "BELGE_A" not in response.get_data(as_text=True)


def test_same_text_users_get_independent_document_qa(client, isolated_backend):
    for _ in range(2):  # two different users, identical document
        response = client.post(
            "/api/assistant",
            json={"message": "Kim vardı?", "document_text": DOC_A},
        )
        assert response.status_code == 200

    first, second = FakeDocumentQA.instances
    assert first is not second
    # A fallback switch on one request must not affect the other.
    assert first.model == "fallback-mutated"
    assert second.model == "fallback-mutated"
    third = backend._new_document_qa(first.retriever, "test-model")
    assert third.model == "test-model"
    # The indexed retriever itself is shared (read-only) and was
    # embedded only once.
    assert first.retriever is second.retriever
    assert FakeEmbeddingClient.batch_calls == 1
    assert _stats_match(isolated_backend.stats(), {"entries": 1, "in_flight": 0})


def test_too_long_text_is_rejected_without_indexing(client, monkeypatch):
    monkeypatch.setattr(backend, "RAG_MAX_DOCUMENT_CHARS", 100)
    long_text = "x" * 101

    assistant = client.post(
        "/api/assistant", json={"message": "?", "document_text": long_text}
    )
    index = client.post("/api/ai/index-document", json={"text": long_text})

    assert assistant.status_code == 413
    assert index.status_code == 413
    assert FakeEmbeddingClient.batch_calls == 0


def test_default_length_limit_accepts_long_translations(client):
    # ~100k chars is the upper bound of a split-image translation.
    long_doc = "Uzun belge cümlesi. " * 5000
    assert len(long_doc) > 99_000
    assert len(long_doc) <= backend.RAG_MAX_DOCUMENT_CHARS

    response = client.post(
        "/api/assistant", json={"message": "Özet?", "document_text": long_doc}
    )
    assert response.status_code == 200


def test_translation_prewarm_does_not_select_a_current_document(client, capsys):
    backend._index_translation_for_rag({"trans_modern": DOC_A})
    assert FakeEmbeddingClient.batch_calls == 1

    response = client.post("/api/assistant", json={"message": "Ne var?"})
    assert response.get_json()["reply"] == backend.RAG_NO_DOCUMENT_REPLY

    # Same text later: cache hit, no second embedding call.
    client.post("/api/assistant", json={"message": "Kim?", "document_text": DOC_A})
    assert FakeEmbeddingClient.batch_calls == 1

    # backend.py's own RAG log lines must not contain document content.
    backend._index_translation_for_rag({"trans": DOC_B})
    client.post("/api/ai/index-document", json={"text": DOC_B})
    backend_lines = [
        line
        for line in capsys.readouterr().out.splitlines()
        if line.startswith(("[RAG INDEX]", "[ASSISTANT RAG]", "[AI INDEX]"))
    ]
    assert backend_lines
    assert all("BELGE_" not in line for line in backend_lines)


def test_rag_pipeline_logs_contain_no_document_content(client, capsys):
    # chunker.py (indexing) and retriever.py (query + retrieved chunks).
    client.post(
        "/api/assistant", json={"message": "SORU_GIZLI", "document_text": DOC_A}
    )
    logs = capsys.readouterr().out
    assert "[RAG CHUNK]" in logs and "[RAG QUERY]" in logs  # still logged
    assert "BELGE_A" not in logs and "Ahmet" not in logs
    assert "SORU_GIZLI" not in logs


class _FakeCompletions:
    def __init__(self, replies):
        self._replies = list(replies)

    def create(self, **kwargs):
        content = self._replies.pop(0)
        message = type("Msg", (), {"content": content})()
        choice = type("Choice", (), {"message": message, "finish_reason": "stop"})()
        return type("Completion", (), {"choices": [choice]})()


def test_document_qa_does_not_log_raw_model_responses(monkeypatch, capsys):
    import src.ai.assistant.qa as qa_module

    monkeypatch.setenv("RELAY_API_KEY", "test-key")
    monkeypatch.setenv("RELAY_BASE_URL", "http://relay.invalid")

    # Invalid JSON twice: exercises the raw-response, retry and
    # retry-failed log lines.
    replies = ["MODEL_CEVAP_GIZLI bozuk", "MODEL_RETRY_GIZLI bozuk"]
    fake_client = type(
        "Client", (), {"chat": type("Chat", (), {"completions": _FakeCompletions(replies)})()}
    )()
    monkeypatch.setattr(qa_module, "OpenAI", lambda **kwargs: fake_client)

    retriever = backend.rag_retriever_cache.get_or_build(DOC_A)
    qa = qa_module.DocumentQA(retriever=retriever, model="test-model")
    capsys.readouterr()

    result = qa.answer(question="SORU_GIZLI nedir?")

    logs = capsys.readouterr().out
    assert result["answer_type"] == "unavailable"
    assert "[DOCUMENT QA] Raw response chars:" in logs
    for secret in ("MODEL_CEVAP_GIZLI", "MODEL_RETRY_GIZLI", "SORU_GIZLI", "BELGE_A", "Ahmet"):
        assert secret not in logs


def test_concurrent_users_never_see_each_others_documents():
    texts = [
        f"KULLANICI_{i:02d}_BELGESI " + f"Bu {i} numaralı belgenin içeriği. " * 80
        for i in range(8)
    ]
    results = {}
    barrier = threading.Barrier(len(texts))

    def worker(index, text):
        local_client = backend.app.test_client()
        barrier.wait()
        response = local_client.post(
            "/api/assistant",
            json={"message": "İçerik nedir?", "document_text": text},
        )
        results[index] = response.get_json()

    threads = [
        threading.Thread(target=worker, args=(i, text))
        for i, text in enumerate(texts)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)

    assert len(results) == len(texts)

    for index, body in results.items():
        own_marker = f"KULLANICI_{index:02d}"
        assert body["reply"] == f"ANSWER_FROM:{own_marker}_B"
        for source in body["sources"]:
            assert f"Bu {index} numaralı" in source or own_marker in source
            for other in range(len(texts)):
                if other != index:
                    assert f"KULLANICI_{other:02d}" not in source


# ----------------------------------------------------------------------
# RetrieverCache unit tests
# ----------------------------------------------------------------------


class _FakeEmbedding:
    def __init__(self, model):
        self.model = model


class FakeRetriever:
    index_calls = 0
    _lock = threading.Lock()

    def __init__(self, model="emb-model", chunk_size=1000, overlap=200, fail=False, delay=0.0):
        self.embedding_client = _FakeEmbedding(model)
        self.chunk_size = chunk_size
        self.overlap = overlap
        self.document_indexed = False
        self.document_text = ""
        self._fail = fail
        self._delay = delay
        # Chunk count used by the cache's memory limit: one per word.
        self.vector_store = type("Store", (), {"chunks": []})()

    def index_document(self, text):
        with FakeRetriever._lock:
            FakeRetriever.index_calls += 1
        if self._delay:
            time.sleep(self._delay)
        if self._fail:
            raise RuntimeError("embedding service down")
        self.document_text = text.strip()
        self.vector_store.chunks = self.document_text.split()
        self.document_indexed = True


class FakeClock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def _stats_match(actual, expected):
    """Compare only the keys given in expected."""
    return {key: actual[key] for key in expected} == expected


def make_cache(factory=FakeRetriever, **kwargs):
    defaults = dict(
        embedding_model="emb-model",
        chunk_size=1000,
        overlap=200,
        max_entries=4,
        ttl_seconds=60,
    )
    defaults.update(kwargs)
    return RetrieverCache(retriever_factory=factory, **defaults)


@pytest.fixture(autouse=True)
def reset_fake_retriever_counter():
    FakeRetriever.index_calls = 0


@pytest.mark.parametrize("value", [None, "", "   ", 5, ["x"], {"a": 1}])
def test_invalid_text_is_rejected(value):
    assert normalize_document_text(value) == ""
    with pytest.raises(ValueError):
        make_cache().get_or_build(value)


def test_hit_returns_same_retriever_for_same_text_only():
    cache = make_cache()
    a1 = cache.get_or_build("  belge A ")
    a2 = cache.get_or_build("belge A")
    b = cache.get_or_build("belge B")

    assert a1 is a2
    assert a1 is not b
    assert a1.document_text == "belge A"
    assert b.document_text == "belge B"
    assert FakeRetriever.index_calls == 2


def test_key_depends_on_text_model_and_chunk_params():
    base = make_cache()
    keys = {
        base.make_key("metin"),
        base.make_key("metin2"),
        make_cache(embedding_model="other-model").make_key("metin"),
        make_cache(chunk_size=500).make_key("metin"),
        make_cache(overlap=100).make_key("metin"),
    }
    assert len(keys) == 5
    assert base.make_key("metin") == make_cache().make_key("metin")


def test_retriever_config_mismatch_is_refused():
    cache = make_cache(factory=lambda: FakeRetriever(model="different-model"))
    with pytest.raises(RuntimeError):
        cache.get_or_build("metin")
    assert _stats_match(cache.stats(), {"entries": 0, "in_flight": 0})


def test_lru_eviction_respects_max_entries():
    cache = make_cache(max_entries=2)
    a = cache.get_or_build("A")
    cache.get_or_build("B")
    cache.get_or_build("A")  # A becomes most recently used
    cache.get_or_build("C")  # evicts B

    assert cache.stats()["entries"] == 2
    assert cache.get_or_build("A") is a
    calls = FakeRetriever.index_calls
    cache.get_or_build("B")
    assert FakeRetriever.index_calls == calls + 1


def test_entries_expire_after_ttl():
    clock = FakeClock()
    cache = make_cache(ttl_seconds=60, clock=clock)
    first = cache.get_or_build("A")

    clock.now += 59
    assert cache.get_or_build("A") is first  # refreshes TTL

    clock.now += 61
    assert cache.stats()["entries"] == 0
    assert cache.get_or_build("A") is not first


def test_concurrent_requests_for_same_text_index_once_and_release_locks():
    cache = make_cache(factory=lambda: FakeRetriever(delay=0.1))
    barrier = threading.Barrier(10)
    results = []

    def worker():
        barrier.wait()
        results.append(cache.get_or_build("aynı belge"))

    threads = [threading.Thread(target=worker) for _ in range(10)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)

    assert len(results) == 10
    assert all(result is results[0] for result in results)
    assert FakeRetriever.index_calls == 1
    assert _stats_match(cache.stats(), {"entries": 1, "in_flight": 0})


def test_many_distinct_texts_leave_no_per_key_locks_behind():
    cache = make_cache(max_entries=3)
    for i in range(200):
        cache.get_or_build(f"belge {i}")

    assert _stats_match(cache.stats(), {"entries": 3, "in_flight": 0})


def test_failed_build_is_not_cached_and_releases_lock():
    attempts = {"n": 0}

    def factory():
        attempts["n"] += 1
        return FakeRetriever(fail=attempts["n"] == 1)

    cache = make_cache(factory=factory)

    with pytest.raises(RuntimeError):
        cache.get_or_build("A")
    assert _stats_match(cache.stats(), {"entries": 0, "in_flight": 0})

    retriever = cache.get_or_build("A")
    assert retriever.document_text == "A"


# ----------------------------------------------------------------------
# RetrieverCache memory limit (total chunk count)
# ----------------------------------------------------------------------

def test_invalid_total_chunk_limit_is_rejected():
    with pytest.raises(ValueError):
        make_cache(max_total_chunks=0)


def test_total_chunk_limit_evicts_least_recently_used():
    cache = make_cache(max_entries=10, max_total_chunks=10)
    a = cache.get_or_build("a1 a2 a3 a4")
    cache.get_or_build("b1 b2 b3 b4")
    cache.get_or_build("a1 a2 a3 a4")  # A becomes most recently used
    cache.get_or_build("c1 c2 c3 c4")  # 12 > 10 chunks: evicts B

    assert _stats_match(cache.stats(), {"entries": 2, "total_chunks": 8})
    calls = FakeRetriever.index_calls
    assert cache.get_or_build("a1 a2 a3 a4") is a
    assert FakeRetriever.index_calls == calls

    cache.get_or_build("b1 b2 b3 b4")  # B was evicted: rebuilt
    assert FakeRetriever.index_calls == calls + 1
    assert cache.stats()["total_chunks"] <= 10


def test_document_exactly_at_the_limit_is_cached():
    cache = make_cache(max_total_chunks=5)
    cache.get_or_build("s1 s2")
    full = cache.get_or_build("f1 f2 f3 f4 f5")

    assert _stats_match(cache.stats(), {"entries": 1, "total_chunks": 5})
    assert cache.get_or_build("f1 f2 f3 f4 f5") is full


def test_document_larger_than_cache_is_served_uncached_and_evicts_nothing():
    cache = make_cache(max_total_chunks=5)
    small = cache.get_or_build("s1 s2")
    big_text = " ".join(f"w{i}" for i in range(6))

    big = cache.get_or_build(big_text)

    assert big.document_text == big_text
    assert _stats_match(
        cache.stats(), {"entries": 1, "total_chunks": 2, "in_flight": 0}
    )
    assert cache.get_or_build("s1 s2") is small

    calls = FakeRetriever.index_calls
    again = cache.get_or_build(big_text)
    assert again is not big
    assert FakeRetriever.index_calls == calls + 1


def test_concurrent_waiters_share_an_uncacheable_build():
    cache = make_cache(
        factory=lambda: FakeRetriever(delay=0.2), max_total_chunks=2
    )
    barrier = threading.Barrier(10)
    results = []

    def worker():
        barrier.wait()
        results.append(cache.get_or_build("x1 x2 x3"))

    threads = [threading.Thread(target=worker) for _ in range(10)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)

    assert len(results) == 10
    assert all(result is results[0] for result in results)
    assert FakeRetriever.index_calls == 1
    assert _stats_match(
        cache.stats(), {"entries": 0, "total_chunks": 0, "in_flight": 0}
    )


def test_total_chunks_stay_consistent_after_expiry_and_clear():
    clock = FakeClock()
    cache = make_cache(clock=clock, ttl_seconds=60)
    cache.get_or_build("a b c")
    cache.get_or_build("d e")
    assert cache.stats()["total_chunks"] == 5

    clock.now += 61
    assert _stats_match(cache.stats(), {"entries": 0, "total_chunks": 0})

    cache.get_or_build("f g")
    cache.clear()
    assert _stats_match(cache.stats(), {"entries": 0, "total_chunks": 0})


def test_backend_cache_configuration_defaults():
    defaults = {
        "RAG_CACHE_MAX_ENTRIES": ("max_entries", 32),
        "RAG_CACHE_TTL_SECONDS": ("ttl_seconds", 1800),
        "RAG_CACHE_MAX_TOTAL_CHUNKS": ("max_total_chunks", 1500),
    }
    for env_name, (attribute, default) in defaults.items():
        if env_name not in os.environ:
            assert getattr(PRODUCTION_RAG_CACHE, attribute) == default


def test_assistant_serves_document_too_large_for_cache(
    client, monkeypatch, isolated_backend
):
    # DOC_A indexes into 2 chunks; a 1-chunk cache cannot hold it.
    monkeypatch.setattr(isolated_backend, "max_total_chunks", 1)

    response = client.post(
        "/api/assistant", json={"message": "Kim?", "document_text": DOC_A}
    )

    assert response.status_code == 200
    assert response.get_json()["reply"].startswith("ANSWER_FROM:BELGE_A")
    assert _stats_match(
        isolated_backend.stats(), {"entries": 0, "in_flight": 0}
    )


# ----------------------------------------------------------------------
# Sensitive content in logs (AI modules, relay errors)
# ----------------------------------------------------------------------

SECRET_INPUT = "GIRDI_GIZLI_METIN"
SECRET_MODEL = "MODEL_GIZLI_CEVAP"


class _AlwaysInvalidCompletions:
    def create(self, **kwargs):
        content = SECRET_MODEL + " {bozuk json"
        message = type("Msg", (), {"content": content})()
        choice = type("Choice", (), {"message": message, "finish_reason": "stop"})()
        return type("Completion", (), {"choices": [choice]})()


AI_MODULE_CASES = [
    ("src.ai.analysis.entity_info", "EntityInfoGenerator", "generate",
     dict(entity=SECRET_INPUT, entity_type="person", sentence=SECRET_INPUT)),
    ("src.ai.analysis.predictions", "DocumentPredictionGenerator", "generate",
     dict(document_text=SECRET_INPUT)),
    ("src.ai.analysis.research", "ResearchSuggestionGenerator", "generate",
     dict(document_text=SECRET_INPUT)),
    ("src.ai.analysis.selected_text", "SelectedTextAnalyzer", "analyze",
     dict(selected_text=SECRET_INPUT)),
    ("src.ai.analysis.suggestion_review", "SuggestionReviewer", "review",
     dict(original_text=SECRET_INPUT, ai_suggestion=SECRET_INPUT, user_edit=SECRET_INPUT)),
    ("src.ai.analysis.suggestions", "AISuggestionGenerator", "generate",
     dict(text=SECRET_INPUT)),
    ("src.ai.analysis.word_alternatives", "WordAlternativesGenerator", "generate",
     dict(word=SECRET_INPUT, sentence=SECRET_INPUT, ocr_context=SECRET_INPUT, target_lang="tr")),
    ("src.ai.assistant.question_generator", "DocumentQuestionGenerator", "generate",
     dict(document_text=SECRET_INPUT)),
    ("src.ai.filters.entity_filter", "EntityFilterClassifier", "classify",
     dict(document_text=SECRET_INPUT)),
]


@pytest.mark.parametrize(
    "module_name, class_name, method_name, kwargs",
    AI_MODULE_CASES,
    ids=[case[1] for case in AI_MODULE_CASES],
)
def test_ai_modules_do_not_log_model_responses_or_inputs(
    monkeypatch, capsys, module_name, class_name, method_name, kwargs
):
    import importlib

    module = importlib.import_module(module_name)
    fake_client = type(
        "Client", (), {"chat": type("Chat", (), {"completions": _AlwaysInvalidCompletions()})()}
    )()
    monkeypatch.setenv("RELAY_API_KEY", "test-key")
    monkeypatch.setenv("RELAY_BASE_URL", "http://relay.invalid")
    monkeypatch.setattr(module, "OpenAI", lambda **kw: fake_client)

    instance = getattr(module, class_name)(model="test-model")
    capsys.readouterr()

    raised = None
    try:
        # Invalid JSON on both attempts: exercises the raw-response,
        # retry and unusable-result log lines.
        getattr(instance, method_name)(**kwargs)
    except Exception as error:  # some modules raise on unusable output
        raised = error

    logs = capsys.readouterr().out
    assert logs, "expected the module to log its processing status"
    assert SECRET_MODEL not in logs
    assert SECRET_INPUT not in logs
    if raised is not None:
        assert SECRET_MODEL not in str(raised)
        assert SECRET_INPUT not in str(raised)


def test_relay_error_log_contains_no_response_body(capsys):
    import httpx
    import openai

    body = {
        "error": {
            "message": "BELGE_A_GIZLI içeriği politika nedeniyle reddedildi",
            "type": "invalid_request_error",
            "code": "content_policy_violation",
        }
    }
    response = httpx.Response(
        403,
        request=httpx.Request("POST", "http://relay.invalid/v1/chat/completions"),
        json=body,
        headers={"x-request-id": "req_abc123"},
    )
    error = openai.APIStatusError(
        "Error code: 403 - BELGE_A_GIZLI", response=response, body=body
    )

    class FailingCompletions:
        def create(self, **kwargs):
            raise error

    failing_client = type(
        "Client", (), {"chat": type("Chat", (), {"completions": FailingCompletions()})()}
    )()

    result = backend._relay_completion(
        failing_client, "test-model", [], 0.1, 100, label="test"
    )

    logs = capsys.readouterr().out
    assert result["ok"] is False
    assert result["status_code"] == 403
    assert "BELGE_A_GIZLI" not in logs and "reddedildi" not in logs
    for expected in (
        "status=403",
        "code=content_policy_violation",
        "type=invalid_request_error",
        "request_id=req_abc123",
        "body_chars=",
    ):
        assert expected in logs


def test_safe_log_token_rejects_free_text():
    assert backend._safe_log_token("rate_limit_exceeded") == "rate_limit_exceeded"
    assert backend._safe_log_token("Belge metni: gizli içerik") is None
    assert backend._safe_log_token("x" * 65) is None
    assert backend._safe_log_token(None) is None
    assert backend._safe_log_token({"code": "x"}) is None


def test_ai_package_print_calls_have_no_content_arguments():
    """Static guard: print() in src/ai may only log constants, lengths,
    counts, ids, scores, finish reasons and model names."""
    import ast
    from pathlib import Path

    safe_attrs = {
        "finish_reason", "__name__", "status_code", "model",
        "chunk_id", "score", "start", "end",
    }
    safe_names = {"model", "fallback_model", "finish_reason", "retry_finish_reason"}

    def is_safe(node):
        if isinstance(node, ast.Constant):
            return True
        if isinstance(node, ast.JoinedStr):
            return all(
                is_safe(value.value)
                for value in node.values
                if isinstance(value, ast.FormattedValue)
            )
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            return node.func.id in {"len", "round"} or (
                node.func.id == "type" and True
            )
        if isinstance(node, ast.Attribute):
            if node.attr in safe_attrs:
                return True
            return isinstance(node.value, ast.Name) and node.value.id == "self" and node.attr == "model"
        if isinstance(node, ast.Name):
            return node.id in safe_names
        if isinstance(node, ast.Dict):
            return all(is_safe(v) for v in node.values)
        if isinstance(node, ast.ListComp):
            return is_safe(node.elt)
        if isinstance(node, ast.BinOp):
            return is_safe(node.left) and is_safe(node.right)
        return False

    offenders = []
    for path in sorted(Path("src/ai").rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "print"
            ):
                for argument in node.args:
                    if not is_safe(argument):
                        offenders.append(
                            f"{path}:{argument.lineno}: {ast.unparse(argument)}"
                        )

    assert offenders == []


# Captured at import time, before the autouse fixture swaps in a test cache.
PRODUCTION_RAG_CACHE = backend.rag_retriever_cache


# ----------------------------------------------------------------------
# Concurrent indexing limit (per worker)
# ----------------------------------------------------------------------

from src.ai.rag.retriever_cache import RagIndexBusyError  # noqa: E402


def _run_threads(target, count):
    threads = [threading.Thread(target=target, args=(n,)) for n in range(count)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)
    assert not any(thread.is_alive() for thread in threads)


def test_at_most_two_builds_run_at_once_by_default():
    active = {"now": 0, "peak": 0}
    lock = threading.Lock()

    class Tracking(FakeRetriever):
        def index_document(self, text):
            with lock:
                active["now"] += 1
                active["peak"] = max(active["peak"], active["now"])
            try:
                time.sleep(0.1)
                super().index_document(text)
            finally:
                with lock:
                    active["now"] -= 1

    cache = make_cache(factory=Tracking, max_entries=10)
    assert cache.max_concurrent_builds == 2
    barrier = threading.Barrier(6)
    results = []

    def worker(n):
        barrier.wait()
        results.append(cache.get_or_build(f"belge {n}"))

    _run_threads(worker, 6)
    assert len(results) == 6
    assert active["peak"] == 2
    assert _stats_match(cache.stats(), {"active_builds": 0, "in_flight": 0})


def test_waiting_for_a_slot_is_bounded():
    release = threading.Event()

    class Blocking(FakeRetriever):
        def index_document(self, text):
            release.wait(5)
            super().index_document(text)

    cache = make_cache(factory=Blocking, max_concurrent_builds=1, build_wait_seconds=0.2)
    holder = threading.Thread(target=lambda: cache.get_or_build("uzun belge"))
    holder.start()
    time.sleep(0.05)

    started = time.monotonic()
    with pytest.raises(RagIndexBusyError):
        cache.get_or_build("başka belge")
    assert time.monotonic() - started < 2

    with pytest.raises(RagIndexBusyError):
        cache.get_or_build("üçüncü belge", wait_seconds=0)

    release.set()
    holder.join(timeout=5)
    assert _stats_match(cache.stats(), {"active_builds": 0, "in_flight": 0})
    assert cache.get_or_build("başka belge").document_text == "başka belge"


def test_waiters_on_a_busy_build_fail_fast():
    release = threading.Event()

    class Blocking(FakeRetriever):
        def index_document(self, text):
            release.wait(5)
            super().index_document(text)

    cache = make_cache(factory=Blocking, max_concurrent_builds=1, build_wait_seconds=0.3)
    holder = threading.Thread(target=lambda: cache.get_or_build("A"))
    holder.start()
    time.sleep(0.05)

    errors = []

    def worker(n):
        try:
            cache.get_or_build("B")
        except RagIndexBusyError:
            errors.append(n)

    started = time.monotonic()
    _run_threads(worker, 5)
    # One waits up to 0.3 s for the slot; the others give up right after.
    assert len(errors) == 5
    assert time.monotonic() - started < 1.5

    release.set()
    holder.join(timeout=5)
    assert _stats_match(cache.stats(), {"active_builds": 0, "in_flight": 0})


def test_failed_build_releases_its_slot():
    cache = make_cache(
        factory=lambda: FakeRetriever(fail=True), max_concurrent_builds=1, build_wait_seconds=0.1
    )
    for _ in range(3):
        with pytest.raises(RuntimeError):
            cache.get_or_build("A")
    assert _stats_match(cache.stats(), {"active_builds": 0, "in_flight": 0, "entries": 0})

    cache._retriever_factory = FakeRetriever
    assert cache.get_or_build("A").document_text == "A"
    assert cache.stats()["active_builds"] == 0


def test_failed_concurrent_builds_release_all_slots():
    cache = make_cache(
        factory=lambda: FakeRetriever(fail=True, delay=0.05), max_entries=10, build_wait_seconds=5
    )

    def worker(n):
        with pytest.raises(RuntimeError):
            cache.get_or_build(f"belge {n}")

    _run_threads(worker, 6)
    assert _stats_match(cache.stats(), {"active_builds": 0, "in_flight": 0})
    # Both slots are free again: two builds can run at once.
    assert cache._build_slots.acquire(timeout=0) and cache._build_slots.acquire(timeout=0)
    cache._build_slots.release()
    cache._build_slots.release()


def test_singleflight_is_kept_with_slot_limit():
    cache = make_cache(factory=lambda: FakeRetriever(delay=0.1), max_concurrent_builds=1)
    barrier = threading.Barrier(8)
    results = []

    def worker(n):
        barrier.wait()
        results.append(cache.get_or_build("aynı belge"))

    _run_threads(worker, 8)
    assert len(results) == 8 and all(r is results[0] for r in results)
    assert FakeRetriever.index_calls == 1


@pytest.mark.parametrize("kwargs", [
    dict(max_concurrent_builds=0), dict(max_concurrent_builds=-1), dict(build_wait_seconds=-1),
])
def test_invalid_build_limits_are_rejected(kwargs):
    with pytest.raises(ValueError):
        make_cache(**kwargs)


def test_backend_build_limit_defaults():
    if "RAG_MAX_CONCURRENT_BUILDS" not in os.environ:
        assert PRODUCTION_RAG_CACHE.max_concurrent_builds == 2
    if "RAG_BUILD_WAIT_SECONDS" not in os.environ:
        assert PRODUCTION_RAG_CACHE.build_wait_seconds == 20


def test_backend_reads_build_limit_env():
    import pathlib

    source = pathlib.Path(backend.__file__).read_text(encoding="utf-8")
    assert 'os.getenv("RAG_MAX_CONCURRENT_BUILDS", "2")' in source
    assert 'os.getenv("RAG_BUILD_WAIT_SECONDS", "20")' in source


class _BusyCache:
    calls = []

    def get_or_build(self, text, wait_seconds=None):
        _BusyCache.calls.append(wait_seconds)
        raise RagIndexBusyError("busy")


@pytest.mark.parametrize("path,payload", [
    ("/api/assistant", {"message": "Kim?", "document_text": DOC_A}),
    ("/api/ai/ask", {"question": "Kim?", "document_text": DOC_A}),
    ("/api/ai/index-document", {"text": DOC_A}),
])
def test_endpoints_answer_503_when_indexing_is_busy(client, monkeypatch, isolated_backend, path, payload):
    monkeypatch.setattr(backend, "rag_retriever_cache", _BusyCache())
    response = client.post(path, json=payload)
    assert response.status_code == 503
    assert response.get_json()["code"] == "rag_busy"
    assert response.headers["Retry-After"] == "5"
    assert "BELGE_A_GIZLI" not in response.get_data(as_text=True)


def test_translate_prewarm_never_waits_for_a_slot(monkeypatch, capsys):
    _BusyCache.calls = []
    monkeypatch.setattr(backend, "rag_retriever_cache", _BusyCache())
    backend._index_translation_for_rag({"trans_modern": DOC_A})  # must not raise
    assert _BusyCache.calls == [0]
    assert "BELGE_A_GIZLI" not in capsys.readouterr().out
