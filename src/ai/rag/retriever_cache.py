"""
Process-local, content-addressed cache of indexed DocumentRetriever objects.

Isolation model
---------------
The cache is keyed only by a hash of the document text the caller sends
in the same request (plus the embedding model and chunk parameters).
No user id, session id or document id from the client is used to look
anything up, so a request can only ever reach the index of the exact
text it already holds. There is deliberately no "current document":
an empty or invalid text never falls back to a previously indexed one.

Thread safety
-------------
A retriever is fully indexed by the builder before it is published to
the cache and is never re-indexed afterwards; once published it is only
read (DocumentRetriever.retrieve does not mutate state), so the same
instance can be shared by concurrent requests. Callers must create their
own DocumentQA per request instead of caching one, so per-request state
(e.g. the model switched by a fallback) never leaks between users.

Per-key build locks exist only while a build for that key is in flight
and are removed as soon as the last waiter leaves, so they cannot grow
without bound. Requests waiting on the same in-flight build reuse its
result, even when that result is too large to be cached.

Memory bounds
-------------
Two limits apply together, evicting least-recently-used entries first:
max_entries (number of documents) and max_total_chunks (sum of chunk
counts; memory is roughly proportional to it, ~52 KB per chunk with
1536-dim float lists). A single document larger than max_total_chunks
is returned to the caller but not cached, and evicts nothing.

Concurrent builds
-----------------
Building an index holds the whole embeddings response in memory (~37 MB
transient for a maximum-size document), so at most max_concurrent_builds
different documents are indexed at the same time per worker. A build
waits at most build_wait_seconds for a slot and then fails with
RagIndexBusyError instead of queueing forever; requests waiting on the
same in-flight build get that error immediately (no chained waits).
Slots are released on success and on failure.

Multiple gunicorn workers each hold their own cache. A miss is always
recoverable because the text is in the request: the index is rebuilt
locally, at the cost of one extra embedding call.
"""

from __future__ import annotations

import hashlib
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Callable


CACHE_KEY_VERSION = "v1"


class RagIndexBusyError(RuntimeError):
    """No indexing slot became free in time; the caller may retry later."""


def normalize_document_text(value) -> str:
    """
    Return the stripped text, or "" when the value is missing or is not
    a string. Callers treat "" as "no document" and must never substitute
    another document for it.
    """
    if not isinstance(value, str):
        return ""

    return value.strip()


def retriever_chunk_count(retriever) -> int:
    """Number of indexed chunks of a DocumentRetriever."""
    vector_store = getattr(retriever, "vector_store", None)
    return len(getattr(vector_store, "chunks", None) or [])


@dataclass
class _CacheEntry:
    retriever: object
    text: str
    chunks: int
    expires_at: float


@dataclass
class _InFlightBuild:
    lock: threading.Lock = field(default_factory=threading.Lock)
    users: int = 0
    # Set by the builder; lets requests that waited on this build reuse
    # it (also when it was too large to cache). Dropped together with the
    # build object once the last waiter leaves.
    result: object = None
    # Set when the builder gave up waiting for an indexing slot, so the
    # requests queued on this build fail fast instead of waiting again.
    busy: bool = False


class RetrieverCache:
    def __init__(
        self,
        retriever_factory: Callable[[], object],
        embedding_model: str,
        chunk_size: int,
        overlap: int,
        max_entries: int = 32,
        ttl_seconds: float = 1800.0,
        max_total_chunks: int = 1500,
        clock: Callable[[], float] = time.monotonic,
        entry_size: Callable[[object], int] = retriever_chunk_count,
        max_concurrent_builds: int = 2,
        build_wait_seconds: float = 20.0,
    ) -> None:
        if max_entries <= 0:
            raise ValueError("max_entries must be greater than 0.")

        if ttl_seconds <= 0:
            raise ValueError("ttl_seconds must be greater than 0.")

        if max_total_chunks <= 0:
            raise ValueError("max_total_chunks must be greater than 0.")

        if max_concurrent_builds <= 0:
            raise ValueError("max_concurrent_builds must be greater than 0.")

        if build_wait_seconds < 0:
            raise ValueError("build_wait_seconds must not be negative.")

        self._retriever_factory = retriever_factory
        self.embedding_model = embedding_model
        self.chunk_size = chunk_size
        self.overlap = overlap
        self.max_entries = max_entries
        self.ttl_seconds = ttl_seconds
        self.max_total_chunks = max_total_chunks
        self._clock = clock
        self._entry_size = entry_size

        self._lock = threading.Lock()
        self._entries: OrderedDict[str, _CacheEntry] = OrderedDict()
        self._total_chunks = 0
        self._in_flight: dict[str, _InFlightBuild] = {}

        self.max_concurrent_builds = max_concurrent_builds
        self.build_wait_seconds = build_wait_seconds
        self._build_slots = threading.BoundedSemaphore(max_concurrent_builds)
        self._active_builds = 0

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def make_key(self, text: str) -> str:
        header = (
            f"{CACHE_KEY_VERSION}|{self.embedding_model}|"
            f"{self.chunk_size}|{self.overlap}\n"
        )
        return hashlib.sha256(
            (header + text).encode("utf-8")
        ).hexdigest()

    def get_or_build(self, text: str, wait_seconds: float | None = None):
        """
        Return an indexed retriever for exactly this text, building and
        caching it if needed. Raises ValueError for empty text and
        RagIndexBusyError when no indexing slot frees up within
        wait_seconds (default build_wait_seconds; 0 = do not wait).
        """
        if wait_seconds is None:
            wait_seconds = self.build_wait_seconds

        text = normalize_document_text(text)

        if not text:
            raise ValueError("Document text cannot be empty.")

        key = self.make_key(text)

        with self._lock:
            cached = self._get_valid_locked(key, text)

            if cached is not None:
                return cached

            build = self._in_flight.get(key)

            if build is None:
                build = _InFlightBuild()
                self._in_flight[key] = build

            build.users += 1

        try:
            with build.lock:
                # Another request may have finished the same build
                # while we were waiting on the per-key lock.
                if build.result is not None:
                    return build.result

                if build.busy:
                    raise RagIndexBusyError("No indexing slot available.")

                with self._lock:
                    cached = self._get_valid_locked(key, text)

                if cached is not None:
                    return cached

                retriever = self._build_with_slot(text, build, wait_seconds)

                with self._lock:
                    self._store_locked(key, text, retriever)

                build.result = retriever
                return retriever

        finally:
            with self._lock:
                build.users -= 1

                if (
                    build.users == 0
                    and self._in_flight.get(key) is build
                ):
                    del self._in_flight[key]

    def stats(self) -> dict:
        with self._lock:
            self._purge_expired_locked()

            return {
                "entries": len(self._entries),
                "total_chunks": self._total_chunks,
                "in_flight": len(self._in_flight),
                "active_builds": self._active_builds,
            }

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()
            self._total_chunks = 0

    # ------------------------------------------------------------------
    # Internals (the *_locked helpers require self._lock to be held)
    # ------------------------------------------------------------------

    def _build_with_slot(self, text: str, build: _InFlightBuild, wait_seconds: float):
        if not self._build_slots.acquire(timeout=max(0.0, float(wait_seconds))):
            build.busy = True
            raise RagIndexBusyError("No indexing slot available.")

        with self._lock:
            self._active_builds += 1

        try:
            return self._build(text)
        finally:
            with self._lock:
                self._active_builds -= 1
            self._build_slots.release()

    def _build(self, text: str):
        retriever = self._retriever_factory()
        self._check_retriever_matches_key(retriever)

        retriever.index_document(text)

        if (
            not getattr(retriever, "document_indexed", False)
            or getattr(retriever, "document_text", None) != text
        ):
            raise RuntimeError(
                "Retriever did not index the requested document."
            )

        return retriever

    def _check_retriever_matches_key(self, retriever) -> None:
        embedding_client = getattr(retriever, "embedding_client", None)
        actual = (
            getattr(embedding_client, "model", None),
            getattr(retriever, "chunk_size", None),
            getattr(retriever, "overlap", None),
        )
        expected = (self.embedding_model, self.chunk_size, self.overlap)

        if actual != expected:
            raise RuntimeError(
                "Retriever configuration does not match the cache key "
                f"parameters (expected {expected}, got {actual})."
            )

    def _get_valid_locked(self, key: str, text: str):
        self._purge_expired_locked()

        entry = self._entries.get(key)

        if entry is None:
            return None

        # Defensive: never hand out an index for a different text, even
        # in the (practically impossible) case of a hash collision.
        if entry.text != text:
            self._remove_locked(key)
            return None

        self._entries.move_to_end(key)
        entry.expires_at = self._clock() + self.ttl_seconds

        return entry.retriever

    def _store_locked(self, key: str, text: str, retriever) -> bool:
        chunks = max(0, int(self._entry_size(retriever)))

        # Too large to ever fit: serve it uncached, keep the others.
        if chunks > self.max_total_chunks:
            return False

        if key in self._entries:
            self._remove_locked(key)

        self._entries[key] = _CacheEntry(
            retriever=retriever,
            text=text,
            chunks=chunks,
            expires_at=self._clock() + self.ttl_seconds,
        )
        self._total_chunks += chunks

        while (
            len(self._entries) > self.max_entries
            or self._total_chunks > self.max_total_chunks
        ):
            oldest_key = next(iter(self._entries))
            self._remove_locked(oldest_key)

        return True

    def _remove_locked(self, key: str) -> None:
        entry = self._entries.pop(key)
        self._total_chunks -= entry.chunks

    def _purge_expired_locked(self) -> None:
        now = self._clock()

        expired = [
            key
            for key, entry in self._entries.items()
            if entry.expires_at <= now
        ]

        for key in expired:
            self._remove_locked(key)
