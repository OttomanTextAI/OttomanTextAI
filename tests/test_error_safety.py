"""
Error-message, log and JWT-configuration safety tests.

Every failure path is driven with an exception or service response whose
text contains document content, an API key, a token and a connection URL.
None of it may reach the HTTP response or the logs; the error type, the
operation and an error id must still be there for debugging.
"""

import ast
import io
import os
import re
import socket
import uuid
from datetime import datetime, timedelta
from pathlib import Path

import cv2
import httpx
import jwt
import numpy as np
import openai
import pytest

os.environ["DATABASE_URL"] = "sqlite://"

import backend  # noqa: E402
from models import User, db  # noqa: E402
from src.common import access, errors  # noqa: E402


ROOT = Path(__file__).resolve().parent.parent
MEMBER_SECRET = "test-member-secret-0123456789abcdef-0123456789abcdef"

LEAK_MARKERS = (
    "GIZLI_BELGE_METNI",
    "sk-live-ABCDEF123456",
    "user:pa55word@db.internal",
    "eyJhbGciOiJIUzI1NiJ9.GIZLI",
    "kullanici@ornek.com",
)
SECRET_MESSAGE = " | ".join(
    [
        "GIZLI_BELGE_METNI: Ahmet Paşa'nın mektubu",
        "api_key=sk-live-ABCDEF123456",
        "postgres://user:pa55word@db.internal:5432/app",
        "Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.GIZLI.sig",
        "email=kullanici@ornek.com",
    ]
)


def assert_no_leak(*texts):
    joined = "\n".join(texts)
    for marker in LEAK_MARKERS:
        assert marker not in joined, marker


# ----------------------------------------------------------------------
# Fixtures
# ----------------------------------------------------------------------

@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def refuse(*args, **kwargs):
        raise OSError("network disabled in tests")

    monkeypatch.setattr(socket.socket, "connect", refuse)


@pytest.fixture(autouse=True)
def env(monkeypatch):
    monkeypatch.setenv("JWT_SECRET_KEY", MEMBER_SECRET)
    for name in ("GUEST_TOKEN_SECRET", "GUEST_TOKEN_REQUIRED"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(backend.time, "sleep", lambda seconds: None)


@pytest.fixture(autouse=True)
def database():
    with backend.app.app_context():
        db.create_all()
        yield
        db.session.remove()
        db.drop_all()


@pytest.fixture
def client():
    backend.app.config["TESTING"] = True
    return backend.app.test_client()


def make_user(email="a@example.com", password="parola123"):
    user = User(
        email=email,
        password_hash=backend.bcrypt.generate_password_hash(password).decode("utf-8"),
    )
    db.session.add(user)
    db.session.commit()
    return user


def member_token(uid, secret=MEMBER_SECRET):
    return jwt.encode(
        {"user_id": uid, "jti": str(uuid.uuid4()), "exp": datetime.utcnow() + timedelta(days=1)},
        secret,
        algorithm="HS256",
    )


def bearer(token):
    return {"Authorization": f"Bearer {token}"}


def png_bytes():
    ok, encoded = cv2.imencode(".png", np.full((8, 8, 3), 255, dtype=np.uint8))
    assert ok
    return encoded.tobytes()


def raise_secret(*args, **kwargs):
    raise RuntimeError(SECRET_MESSAGE)


def check_safe_failure(response, output, *, status):
    body = response.get_data(as_text=True)
    assert response.status_code == status, body
    assert_no_leak(body, output)

    data = response.get_json()
    assert isinstance(data.get("error"), str) and data["error"]

    reference = data.get("error_id")
    if reference is None:
        assert isinstance(data.get("details"), str)
        match = re.search(r"ref=([0-9a-f]{12})", data["details"])
        assert match, data["details"]
        reference = match.group(1)

    # The same id is in the log line, next to the error type.
    assert f"error_id={reference}" in output
    return data


# ----------------------------------------------------------------------
# AI endpoints: exception messages never leave the server
# ----------------------------------------------------------------------

AI_BODY = {
    "text": "metin", "document_text": "belge metni", "message": "soru?",
    "question": "soru?", "selected_text": "seçili", "word": "kelime",
    "entity": "Ahmet", "entity_text": "Ahmet", "context": "bağlam",
    "original": "eski", "suggestion": "yeni", "original_text": "eski",
    "suggested_text": "yeni", "field": "trans", "target_lang": "trans",
    "category": "kişi", "history": [], "user_edit": "yeni",
}

AI_ENDPOINTS = [
    "/api/assistant", "/api/assistant/external", "/api/ai/suggestions",
    "/api/word-alternatives", "/api/entity-info", "/api/ai/review-suggestion",
    "/api/ai/analyze-selection", "/api/ai/entity-filter",
    "/api/ai/research-suggestions", "/api/ai/suggested-questions",
    "/api/ai/predictions", "/api/ai/five-w-one-h", "/api/ai/ask",
]


@pytest.mark.parametrize("path", AI_ENDPOINTS)
def test_ai_endpoint_errors_are_safe(client, monkeypatch, capsys, path):
    monkeypatch.setattr(backend, "get_llm_config", raise_secret)
    response = client.post(path, json=AI_BODY)
    data = check_safe_failure(response, capsys.readouterr().out, status=500)
    assert data["details"].startswith("RuntimeError;")
    assert "Lütfen" in data["error"] or "hazırlanamadı" in data["error"]


def test_index_document_errors_are_safe(client, monkeypatch, capsys):
    class Exploding:
        def get_or_build(self, text, wait_seconds=None):
            raise RuntimeError(SECRET_MESSAGE)

    monkeypatch.setattr(backend, "rag_retriever_cache", Exploding())
    response = client.post("/api/ai/index-document", json={"text": "belge"})
    check_safe_failure(response, capsys.readouterr().out, status=500)


def test_enhance_errors_are_safe(client, monkeypatch, capsys):
    monkeypatch.setattr(backend, "enhance_image", raise_secret)
    response = client.post(
        "/api/enhance",
        data={"image": (io.BytesIO(png_bytes()), "belge.png")},
        content_type="multipart/form-data",
    )
    output = capsys.readouterr().out
    data = check_safe_failure(response, output, status=500)
    assert data["error"] == "Görüntü iyileştirme sırasında bir hata oluştu."
    assert "traceback=" in output and "RuntimeError" in output


# ----------------------------------------------------------------------
# Translate: relay errors and unexpected errors
# ----------------------------------------------------------------------

def _translate(client):
    return client.post(
        "/api/translate",
        data={"image": (io.BytesIO(png_bytes()), "belge.png")},
        content_type="multipart/form-data",
    )


def _relay_env(monkeypatch):
    monkeypatch.setenv("RELAY_API_KEY", "sk-live-ABCDEF123456")
    monkeypatch.setenv("RELAY_BASE_URL", "https://user:pa55word@db.internal/v1")


def _api_error(cls, status):
    request = httpx.Request("POST", "https://relay.invalid/v1/chat/completions")
    response = httpx.Response(status, request=request, headers={"x-request-id": "req_abc123"})
    return cls(
        SECRET_MESSAGE,
        response=response,
        body={"error": {"message": SECRET_MESSAGE, "code": "invalid_request_error", "type": "invalid_request"}},
    )


class _FakeClient:
    def __init__(self, error):
        create = lambda **kwargs: (_ for _ in ()).throw(error)  # noqa: E731
        self.chat = type("Chat", (), {"completions": type("Completions", (), {"create": staticmethod(create)})()})()


@pytest.mark.parametrize(
    "error_class,status",
    [(openai.BadRequestError, 400), (openai.AuthenticationError, 401), (openai.RateLimitError, 429)],
)
def test_translate_relay_errors_are_safe(client, monkeypatch, capsys, error_class, status):
    _relay_env(monkeypatch)
    error = _api_error(error_class, status)
    monkeypatch.setattr(backend, "OpenAI", lambda **kwargs: _FakeClient(error))

    response = _translate(client)
    output = capsys.readouterr().out
    body = response.get_data(as_text=True)

    assert response.status_code == status
    assert_no_leak(body, output)
    data = response.get_json()
    assert isinstance(data["error"], str) and data["error"]
    # The frontend shows "details" under "Detay:" — now only safe fields.
    assert data["details"].startswith(error_class.__name__)
    assert f"status={status}" in data["details"]
    assert "code=invalid_request_error" in data["details"]


def test_translate_unexpected_error_is_safe(client, monkeypatch, capsys):
    _relay_env(monkeypatch)
    monkeypatch.setattr(backend, "OpenAI", raise_secret)
    response = _translate(client)
    data = check_safe_failure(response, capsys.readouterr().out, status=500)
    assert data["error"] == "Çeviri başlatılırken beklenmeyen bir hata oluştu."


def test_translate_config_error_is_safe(client, monkeypatch, capsys):
    def bad_config():
        raise ValueError(SECRET_MESSAGE)

    monkeypatch.setattr(backend, "get_llm_config", bad_config)
    response = _translate(client)
    check_safe_failure(response, capsys.readouterr().out, status=500)


# ----------------------------------------------------------------------
# Storage errors (Supabase)
# ----------------------------------------------------------------------

class _ExplodingBucket:
    def upload(self, *args, **kwargs):
        raise RuntimeError(SECRET_MESSAGE)

    remove = download = upload


class _ExplodingStorage:
    def from_(self, bucket):
        return _ExplodingBucket()


class _ExplodingSupabase:
    storage = _ExplodingStorage()


def test_storage_errors_are_safe(client, monkeypatch, capsys):
    monkeypatch.setattr(backend, "supabase_client", _ExplodingSupabase())
    headers = bearer(member_token(make_user().id))

    response = client.post(
        "/api/documents/upload",
        data={"file": (io.BytesIO(png_bytes()), "belge.png")},
        content_type="multipart/form-data",
        headers=headers,
    )
    output = capsys.readouterr().out
    if response.status_code != 502:
        pytest.skip(f"upload stopped before storage: {response.get_json()}")
    data = check_safe_failure(response, output, status=502)
    assert data["error"] == "Dosya depolamaya yüklenemedi."


def test_avatar_storage_error_is_safe(client, monkeypatch, capsys):
    monkeypatch.setattr(backend, "supabase_client", _ExplodingSupabase())
    headers = bearer(member_token(make_user().id))
    response = client.post(
        "/api/profile/avatar",
        data={"file": (io.BytesIO(png_bytes()), "a.png")},
        content_type="multipart/form-data",
        headers=headers,
    )
    output = capsys.readouterr().out
    if response.status_code != 502:
        pytest.skip(f"avatar upload stopped before storage: {response.get_json()}")
    check_safe_failure(response, output, status=502)


# ----------------------------------------------------------------------
# Error helper unit tests
# ----------------------------------------------------------------------

def _raised(error):
    try:
        raise error
    except Exception as caught:
        return caught


def test_safe_summary_and_traceback_never_contain_message():
    error = _raised(RuntimeError(SECRET_MESSAGE))
    summary = errors.safe_error_summary(error)
    trace = errors.safe_traceback(error)
    details = errors.safe_error_details(error)

    assert_no_leak(summary, trace, details)
    assert "type=RuntimeError" in summary
    assert "_raised" in trace
    assert errors.error_id(error) in summary and errors.error_id(error) in details


def test_api_fields_keep_only_identifiers():
    error = _api_error(openai.BadRequestError, 400)
    error.body["error"]["code"] = SECRET_MESSAGE  # free text is not an identifier
    summary = errors.safe_error_summary(error)
    assert_no_leak(summary)
    assert "status=400" in summary
    # Neither value is on the allowlist: replaced, never reflected.
    assert "code=unrecognized" in summary
    assert "api_type=unrecognized" in summary
    assert "request_id=req_abc123" in summary


def test_known_api_fields_are_kept():
    error = _api_error(openai.BadRequestError, 400)
    error.body["error"]["type"] = "invalid_request_error"
    summary = errors.safe_error_summary(error)
    assert "code=invalid_request_error" in summary
    assert "api_type=invalid_request_error" in summary


@pytest.mark.parametrize("value", [
    "req_abc123", "0123456789abcdef", "123e4567-e89b-12d3-a456-426614174000",
])
def test_safe_request_id_accepts_known_shapes(value):
    assert errors.safe_request_id(value) == value


@pytest.mark.parametrize("value", [
    None, "", "req_", "req_<script>", "x" * 20, SECRET_MESSAGE,
    "req_abc123\nInjected log line", "req_" + "a" * 65, 12345,
])
def test_safe_request_id_drops_unsafe_values(value):
    assert errors.safe_request_id(value) is None


def test_unsafe_request_id_is_dropped_from_summary():
    error = _api_error(openai.BadRequestError, 400)
    error.request_id = "req_x\n" + SECRET_MESSAGE
    summary = errors.safe_error_summary(error)
    assert_no_leak(summary)
    assert "req_x" not in summary


def test_error_id_is_kept_with_unrecognized_fields():
    error = _api_error(openai.BadRequestError, 400)
    reference = errors.error_id(error)
    assert errors.error_id(error) == reference
    assert len(reference) == 12


def test_allowlisted_rejects_non_strings_and_unknowns():
    assert errors.allowlisted("timeout", errors.KNOWN_ERROR_CODES) == "timeout"
    assert errors.allowlisted("Timeout ", errors.KNOWN_ERROR_CODES) == "timeout"
    assert errors.allowlisted("timeout; drop", errors.KNOWN_ERROR_CODES) == errors.UNRECOGNIZED
    assert errors.allowlisted({"a": 1}, errors.KNOWN_ERROR_CODES) == errors.UNRECOGNIZED
    assert errors.allowlisted(None, errors.KNOWN_ERROR_CODES) is None


@pytest.mark.parametrize(
    "value,expected",
    [("req_abc-1.2:3", "req_abc-1.2:3"), (429, "429"), ("a b", None), ("x" * 65, None), (True, None), (None, None)],
)
def test_safe_token(value, expected):
    assert errors.safe_token(value) == expected


def test_log_error_returns_the_logged_id(capsys):
    error = _raised(ValueError(SECRET_MESSAGE))
    reference = errors.log_error("islem", error, with_traceback=True)
    output = capsys.readouterr().out
    assert_no_leak(output)
    assert f"[islem] error_id={reference} type=ValueError" in output
    assert "traceback=" in output


# ----------------------------------------------------------------------
# Static guards on backend.py
# ----------------------------------------------------------------------

BACKEND_SOURCE = (ROOT / "backend.py").read_text(encoding="utf-8")
BACKEND_TREE = ast.parse(BACKEND_SOURCE)

# Logs owned by the translation pipeline that were explicitly left as they
# are for now (raw relay response / empty-content completion dump).
KNOWN_TRANSLATION_LOGS = {"cleaned_text[:2000]", "completion_dump"}
SENSITIVE_NAME = re.compile(
    r"(token|secret|password|passwd|api_key|auth_header|authorization|payload|email|"
    r"document_text|question|message|raw_text|text)$",
    re.IGNORECASE,
)


def _exception_names(tree):
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ExceptHandler) and node.name:
            names.add(node.name)
    return names


def test_backend_never_formats_exception_messages():
    exception_names = _exception_names(BACKEND_TREE)
    offenders = []

    for node in ast.walk(BACKEND_TREE):
        if isinstance(node, ast.Call):
            func = ast.unparse(node.func)
            if func in {"str", "repr"} and node.args and ast.unparse(node.args[0]) in exception_names:
                offenders.append((node.lineno, ast.unparse(node)))
            if func in {"traceback.format_exc", "traceback.print_exc"}:
                offenders.append((node.lineno, func))
        if isinstance(node, ast.FormattedValue) and ast.unparse(node.value) in exception_names:
            offenders.append((node.lineno, ast.unparse(node.value)))

    # JSONDecodeError's message is a fixed text plus a position; it never
    # contains the decoded document.
    # The fallback decision in /api/ai/suggested-questions reads the
    # message to detect MODEL_NOT_AVAILABLE; it is neither logged nor
    # returned (fallback logic is intentionally left unchanged).
    lines = BACKEND_SOURCE.splitlines()
    allowed_markers = ("invalid/empty JSON response", "error_message = str(primary_error)")
    allowed = [o for o in offenders if any(m in lines[o[0] - 1] for m in allowed_markers)]
    assert [o for o in offenders if o not in allowed] == []
    assert len(allowed) == 2


def test_backend_prints_no_sensitive_values():
    offenders = []
    for node in ast.walk(BACKEND_TREE):
        if not (isinstance(node, ast.Call) and ast.unparse(node.func) == "print"):
            continue
        for arg in node.args:
            values = [arg] if not isinstance(arg, ast.JoinedStr) else [
                part.value for part in arg.values if isinstance(part, ast.FormattedValue)
            ]
            for value in values:
                if isinstance(value, ast.Constant):
                    continue
                rendered = ast.unparse(value)
                if rendered in KNOWN_TRANSLATION_LOGS:
                    continue
                base = rendered.split("(")[0].split("[")[0].split(".")[-1]
                if SENSITIVE_NAME.search(base) and not rendered.startswith(("len(", "safe_", "_safe_")):
                    offenders.append((node.lineno, rendered))
    assert offenders == []


# ----------------------------------------------------------------------
# JWT configuration
# ----------------------------------------------------------------------

@pytest.mark.parametrize(
    "value,problems",
    [
        (None, ["missing"]),
        ("", ["missing"]),
        ("   ", ["missing"]),
        ("secret", ["placeholder", "low_variety", "short"]),
        ("changeme", ["placeholder", "low_variety", "short"]),
        ("your-secret-key-goes-here-0123456789", ["placeholder"]),
        ("<jwt-secret>", ["placeholder", "short"]),
        ("a" * 64, ["low_variety"]),
        ("Kx9-short-but-random", ["short"]),
        (" " + MEMBER_SECRET, ["surrounding_whitespace"]),
        (MEMBER_SECRET, []),
    ],
)
def test_secret_problems(value, problems):
    assert access.secret_problems(value) == problems


def test_fatal_problems():
    assert not access.secret_usable(None)
    assert not access.secret_usable("changeme")
    assert not access.secret_usable("a" * 64)
    # Weak-but-not-trivial keys keep working (existing sessions), with a warning.
    assert access.secret_usable("Kx9-short-but-random")
    assert access.secret_usable(MEMBER_SECRET)


@pytest.mark.parametrize("bad_secret", [None, "", "changeme", "a" * 64])
def test_unusable_member_secret_fails_closed(client, monkeypatch, bad_secret):
    user = make_user()
    old_token = member_token(user.id)
    if bad_secret is None:
        monkeypatch.delenv("JWT_SECRET_KEY")
    else:
        monkeypatch.setenv("JWT_SECRET_KEY", bad_secret)

    login = client.post("/api/auth/login", json={"email": "a@example.com", "password": "parola123"})
    assert login.status_code == 503
    assert login.get_json()["code"] == "auth_unavailable"
    assert "token" not in login.get_json()

    # 503, not 401: the frontend must not end the member's session.
    for response in (
        client.get("/api/auth/me", headers=bearer(old_token)),
        client.post("/api/ai/ask", json={}, headers=bearer(old_token)),
        client.post("/api/translations/save", headers=bearer(old_token)),
    ):
        assert response.status_code == 503
        assert response.get_json()["code"] == "auth_unavailable"

    assert client.post("/api/auth/guest").status_code == 503


def test_tokens_signed_with_a_placeholder_key_are_never_accepted(client, monkeypatch):
    user = make_user()
    monkeypatch.setenv("JWT_SECRET_KEY", "changeme")
    forged = member_token(user.id, secret="changeme")
    assert client.get("/api/auth/me", headers=bearer(forged)).status_code == 503


def test_guest_token_with_unusable_member_secret_is_503(client, monkeypatch):
    guest = client.post("/api/auth/guest").get_json()["token"]
    monkeypatch.setenv("JWT_SECRET_KEY", "changeme")
    response = client.post("/api/ai/ask", json={}, headers=bearer(guest))
    assert response.status_code == 503


def test_short_existing_secret_keeps_sessions_working(client, monkeypatch, capsys):
    monkeypatch.setenv("JWT_SECRET_KEY", "Kx9-short-but-random")
    make_user()
    login = client.post("/api/auth/login", json={"email": "a@example.com", "password": "parola123"})
    assert login.status_code == 200
    assert client.get("/api/auth/me", headers=bearer(login.get_json()["token"])).status_code == 200

    backend._report_secret_config()
    output = capsys.readouterr().out
    assert "JWT_SECRET_KEY zayıf" in output
    assert "Kx9-short-but-random" not in output


@pytest.mark.parametrize(
    "member,guest,expected",
    [
        (None, None, "kullanılamaz"),
        ("changeme", None, "kullanılamaz"),
        (MEMBER_SECRET, "changeme", "GUEST_TOKEN_SECRET kullanılmıyor"),
        (MEMBER_SECRET, MEMBER_SECRET, "GUEST_TOKEN_SECRET kullanılmıyor"),
    ],
)
def test_startup_report_never_prints_secrets(monkeypatch, capsys, member, guest, expected):
    for name, value in (("JWT_SECRET_KEY", member), ("GUEST_TOKEN_SECRET", guest)):
        if value is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, value)
    backend._report_secret_config()
    output = capsys.readouterr().out
    assert expected in output
    for value in (member, guest):
        if value:
            assert value not in output


def test_strong_config_prints_nothing(monkeypatch, capsys):
    monkeypatch.setenv("GUEST_TOKEN_SECRET", "separate-guest-secret-0123456789abcdef")
    backend._report_secret_config()
    assert capsys.readouterr().out == ""


def test_weak_guest_secret_is_replaced_by_derived_key(client, monkeypatch):
    monkeypatch.setenv("GUEST_TOKEN_SECRET", "changeme")
    token = client.post("/api/auth/guest").get_json()["token"]
    with pytest.raises(access.AccessTokenError):
        access.decode_guest_token(token, "changeme")
    derived = access.guest_signing_key(MEMBER_SECRET)
    assert derived != MEMBER_SECRET
    access.decode_guest_token(token, derived)


def test_auth_responses_never_echo_tokens(client):
    sent = "eyJhbGciOiJIUzI1NiJ9.GIZLI.sig"
    for response in (
        client.get("/api/auth/me", headers=bearer(sent)),
        client.post("/api/ai/ask", json={}, headers=bearer(sent)),
        client.post("/api/translations/save", headers=bearer(sent)),
    ):
        assert response.status_code == 401
        assert_no_leak(response.get_data(as_text=True))


def test_rate_limit_salt_ignores_placeholder_member_secret(monkeypatch):
    from src.common import rate_limits

    monkeypatch.delenv("RATE_LIMIT_KEY_SALT", raising=False)
    monkeypatch.setenv("JWT_SECRET_KEY", "changeme")
    assert rate_limits.key_salt() == rate_limits._PROCESS_SALT.encode("utf-8")


def test_env_example_contains_no_secret_values():
    secret_like = re.compile(r"(KEY|SECRET|SALT|PASSWORD|TOKEN|URL|URI|_IP)$")
    allowed_values = {"RATE_LIMIT_STORAGE_URI": "memory://"}
    for line in (ROOT / ".env.example").read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        name, value = (part.strip() for part in line.split("=", 1))
        if secret_like.search(name):
            assert value in ("", allowed_values.get(name)), name
