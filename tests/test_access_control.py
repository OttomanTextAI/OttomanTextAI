"""
Member / guest access control tests.

No network access: sockets are disabled for the whole module, the RAG
cache is replaced where an endpoint would build an index, and the
database is an in-memory SQLite created per test.
"""

import os
import socket
import time
import uuid
from datetime import datetime, timedelta

import jwt
import pytest

# backend.py configures SQLAlchemy at import time; never touch a real DB.
os.environ["DATABASE_URL"] = "sqlite://"

import backend  # noqa: E402
from models import Document, Note, TokenBlocklist, User, db  # noqa: E402
from src.common import access  # noqa: E402


MEMBER_SECRET = "test-member-secret-0123456789abcdef-0123456789abcdef"

PUBLIC = {
    ("/api/health", "GET"),
    ("/api/dictionary/search", "GET"),
    ("/api/dictionary/letter", "GET"),
    ("/api/dictionary/random", "GET"),
    ("/api/contact", "POST"),
    ("/api/auth/register", "POST"),
    ("/api/auth/login", "POST"),
    ("/api/auth/guest", "POST"),
}

MEMBER_OR_GUEST = {
    ("/api/enhance", "POST"),
    ("/api/translate", "POST"),
    ("/api/assistant", "POST"),
    ("/api/assistant/external", "POST"),
    ("/api/word-alternatives", "POST"),
    ("/api/entity-info", "POST"),
    ("/api/ai/suggestions", "POST"),
    ("/api/ai/review-suggestion", "POST"),
    ("/api/ai/analyze-selection", "POST"),
    ("/api/ai/entity-filter", "GET"),
    ("/api/ai/entity-filter", "POST"),
    ("/api/ai/research-suggestions", "POST"),
    ("/api/ai/suggested-questions", "POST"),
    ("/api/ai/index-document", "POST"),
    ("/api/ai/predictions", "POST"),
    ("/api/ai/five-w-one-h", "POST"),
    ("/api/ai/ask", "POST"),
}

MEMBER_ONLY = {
    ("/api/auth/logout", "POST"),
    ("/api/auth/me", "GET"),
    ("/api/profile", "PUT"),
    ("/api/profile/avatar", "POST"),
    ("/api/auth/password", "PUT"),
    ("/api/documents/upload", "POST"),
    ("/api/documents", "GET"),
    ("/api/documents/<int:document_id>", "DELETE"),
    ("/api/documents/<int:document_id>", "PUT"),
    ("/api/documents/<int:document_id>/analyze", "POST"),
    ("/api/documents/<int:document_id>/notes", "POST"),
    ("/api/documents/<int:document_id>/notes", "GET"),
    ("/api/notes", "GET"),
    ("/api/notes/<int:note_id>", "PATCH"),
    ("/api/notes/<int:note_id>", "DELETE"),
    ("/api/documents/check-duplicate", "POST"),
    ("/api/translations/save", "POST"),
}

MEMBER_OR_GUEST_PATHS = sorted({path for path, _ in MEMBER_OR_GUEST})


def _url(rule):
    return rule.replace("<int:document_id>", "1").replace("<int:note_id>", "1")


# ----------------------------------------------------------------------
# Fixtures and helpers
# ----------------------------------------------------------------------

@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def refuse(*args, **kwargs):
        raise OSError("network disabled in tests")

    monkeypatch.setattr(socket.socket, "connect", refuse)


@pytest.fixture(autouse=True)
def auth_env(monkeypatch):
    monkeypatch.setenv("JWT_SECRET_KEY", MEMBER_SECRET)
    monkeypatch.delenv("GUEST_TOKEN_SECRET", raising=False)
    monkeypatch.delenv("GUEST_TOKEN_REQUIRED", raising=False)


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


@pytest.fixture
def strict(monkeypatch):
    monkeypatch.setenv("GUEST_TOKEN_REQUIRED", "true")


def bearer(token):
    return {"Authorization": f"Bearer {token}"}


def guest_key():
    return access.guest_signing_key(MEMBER_SECRET)


def make_user(email="a@example.com", password="parola123"):
    user = User(
        email=email,
        password_hash=backend.bcrypt.generate_password_hash(password).decode("utf-8"),
    )
    db.session.add(user)
    db.session.commit()
    return user


def member_token(uid, **overrides):
    claims = {
        "user_id": uid,
        "jti": str(uuid.uuid4()),
        "exp": datetime.utcnow() + timedelta(days=7),
    }
    claims.update(overrides)
    claims = {key: value for key, value in claims.items() if value is not None}
    return jwt.encode(claims, MEMBER_SECRET, algorithm="HS256")


def guest_claims(**overrides):
    now = int(time.time())
    claims = {
        "typ": "guest",
        "sid": "0123456789abcdef0123456789abcdef",
        "iat": now,
        "exp": now + 3600,
        "aud": access.GUEST_TOKEN_AUDIENCE,
        "iss": access.GUEST_TOKEN_ISSUER,
    }
    claims.update(overrides)
    return {key: value for key, value in claims.items() if value is not None}


def signed_guest(claims, key=None, headers=None, algorithm="HS256"):
    return jwt.encode(
        claims,
        key or guest_key(),
        algorithm=algorithm,
        headers={"kid": access.GUEST_TOKEN_KID} if headers is None else headers,
    )


def issue_guest(client):
    response = client.post("/api/auth/guest")
    assert response.status_code == 200
    return response.get_json()["token"]


def code_of(response):
    return (response.get_json(silent=True) or {}).get("code")


def call(client, path, method="POST", headers=None):
    return client.open(_url(path), method=method, json={}, headers=headers or {})


# ----------------------------------------------------------------------
# Route inventory: every route must be classified
# ----------------------------------------------------------------------

def test_every_route_is_classified():
    routes = set()
    for rule in backend.app.url_map.iter_rules():
        if rule.endpoint == "static":
            continue
        for method in rule.methods - {"HEAD", "OPTIONS"}:
            routes.add((rule.rule, method))

    classified = PUBLIC | MEMBER_OR_GUEST | MEMBER_ONLY
    assert not (PUBLIC & MEMBER_OR_GUEST)
    assert not (PUBLIC & MEMBER_ONLY)
    assert not (MEMBER_OR_GUEST & MEMBER_ONLY)
    assert routes - classified == set(), "unclassified route(s)"
    assert classified - routes == set(), "classified route(s) no longer exist"
    assert len(MEMBER_OR_GUEST_PATHS) == 16


def test_frontend_allowlist_matches_member_or_guest_routes():
    source = open("app.js", encoding="utf-8").read()
    start = source.index("const MEMBER_OR_GUEST_PATHS = new Set([")
    block = source[start:source.index("]);", start)]
    frontend_paths = sorted(
        line.strip().strip(",").strip("'")
        for line in block.splitlines()[1:]
        if line.strip()
    )
    assert frontend_paths == MEMBER_OR_GUEST_PATHS


@pytest.mark.parametrize("path,method", sorted(PUBLIC))
def test_public_routes_need_no_token(client, strict, path, method):
    response = call(client, path, method)
    assert response.status_code != 401


@pytest.mark.parametrize("path,method", sorted(MEMBER_OR_GUEST))
def test_member_or_guest_routes_reject_missing_token_in_strict_mode(
    client, strict, path, method
):
    response = call(client, path, method)
    assert response.status_code == 401
    assert code_of(response) == "guest_token_required"


@pytest.mark.parametrize("path,method", sorted(MEMBER_OR_GUEST))
def test_member_or_guest_routes_accept_guest_and_member(client, strict, path, method):
    user = make_user()
    for headers in (bearer(issue_guest(client)), bearer(member_token(user.id))):
        response = call(client, path, method, headers)
        assert response.status_code != 401, response.get_json()


@pytest.mark.parametrize("path,method", sorted(MEMBER_OR_GUEST))
def test_member_or_guest_routes_reject_invalid_token_even_in_rollout_mode(
    client, path, method
):
    response = call(client, path, method, bearer("not-a-jwt"))
    assert response.status_code == 401
    assert code_of(response) == "token_invalid"


@pytest.mark.parametrize("path,method", sorted(MEMBER_ONLY))
def test_member_only_routes_reject_guest_token(client, path, method):
    response = call(client, path, method, bearer(issue_guest(client)))
    assert response.status_code == 401


@pytest.mark.parametrize("path,method", sorted(MEMBER_ONLY))
def test_member_only_routes_reject_missing_token(client, path, method):
    assert call(client, path, method).status_code == 401


# ----------------------------------------------------------------------
# Rollout mode, principal and rate-limit key
# ----------------------------------------------------------------------

def _principal_for(headers):
    seen = {}

    @backend.member_or_guest_required
    def view():
        seen["principal"] = dict(backend.g.principal)
        seen["rate_limit_key"] = backend.g.rate_limit_key
        seen["client_ip"] = backend.g.client_ip
        return "ok"

    with backend.app.test_request_context(
        "/probe", method="POST", headers=headers,
        environ_base={"REMOTE_ADDR": "203.0.113.7"},
    ):
        result = view()

    return result, seen


def test_rollout_mode_allows_missing_header_as_anonymous():
    result, seen = _principal_for({})
    assert result == "ok"
    assert seen["principal"] == {"kind": "anonymous", "id": "203.0.113.7"}
    # Client IP is unverified by default: one shared anonymous bucket.
    assert seen["rate_limit_key"] == "anon:ip:unverified"


def test_guest_principal_and_rate_limit_key(client):
    token = issue_guest(client)
    sid = access.decode_guest_token(token, guest_key())["sid"]
    result, seen = _principal_for(bearer(token))
    assert result == "ok"
    assert seen["principal"] == {"kind": "guest", "id": sid}
    assert seen["rate_limit_key"] == f"guest:{sid}"
    assert seen["client_ip"] == "203.0.113.7"


def test_member_principal_and_rate_limit_key():
    user = make_user()
    result, seen = _principal_for(bearer(member_token(user.id)))
    assert result == "ok"
    assert seen["principal"] == {"kind": "member", "id": user.id}
    assert seen["rate_limit_key"] == f"user:{user.id}"


@pytest.mark.parametrize("header", ["Basic abc", "Bearer ", "Bearer", "token"])
def test_malformed_authorization_header_is_not_anonymous(client, header):
    response = client.post("/api/ai/ask", json={}, headers={"Authorization": header})
    assert response.status_code == 401
    assert code_of(response) == "token_invalid"


@pytest.mark.parametrize("value", ["true", "1", "YES", "on"])
def test_strict_mode_flag_values(client, monkeypatch, value):
    monkeypatch.setenv("GUEST_TOKEN_REQUIRED", value)
    assert client.post("/api/ai/ask", json={}).status_code == 401


def test_rollout_mode_default_serves_without_token(client):
    assert client.post("/api/ai/ask", json={}).status_code == 400


# ----------------------------------------------------------------------
# Guest token issuance
# ----------------------------------------------------------------------

def test_guest_token_issuance(client):
    response = client.post("/api/auth/guest")
    data = response.get_json()

    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    assert data["token_type"] == "Bearer"
    assert 6 * 3600 - 5 <= data["expires_in"] <= 6 * 3600

    header = jwt.get_unverified_header(data["token"])
    assert header == {"alg": "HS256", "typ": "JWT", "kid": "guest-v1"}

    claims = access.decode_guest_token(data["token"], guest_key())
    assert claims["exp"] - claims["iat"] == 6 * 3600
    assert claims["exp"] == data["expires_at"]
    assert "user_id" not in claims


def test_each_guest_token_has_a_new_sid(client):
    sids = {
        access.decode_guest_token(issue_guest(client), guest_key())["sid"]
        for _ in range(5)
    }
    assert len(sids) == 5


def test_guest_issuance_rejects_get(client):
    assert client.get("/api/auth/guest").status_code == 405


def test_guest_issuance_unavailable_without_secret(client, monkeypatch):
    monkeypatch.delenv("JWT_SECRET_KEY")
    response = client.post("/api/auth/guest")
    assert response.status_code == 503
    assert code_of(response) == "guest_tokens_unavailable"
    assert "token" not in response.get_json()


def test_guest_key_is_never_the_member_key(monkeypatch):
    assert access.guest_signing_key(MEMBER_SECRET) != MEMBER_SECRET
    assert access.guest_signing_key(MEMBER_SECRET, MEMBER_SECRET) != MEMBER_SECRET
    separate = "separate-guest-secret-0123456789abcdef"
    assert access.guest_signing_key(MEMBER_SECRET, separate) == separate
    assert access.guest_signing_key(None) is None


def test_explicit_guest_secret_is_used(client, monkeypatch):
    monkeypatch.setenv("GUEST_TOKEN_SECRET", "explicit-guest-secret-0123456789")
    token = issue_guest(client)
    access.decode_guest_token(token, "explicit-guest-secret-0123456789")
    with pytest.raises(access.AccessTokenError):
        access.decode_guest_token(token, guest_key())


# ----------------------------------------------------------------------
# Token attacks on member-or-guest routes
# ----------------------------------------------------------------------

def _tampered(token):
    head, body, signature = token.split(".")
    flipped = ("A" if signature[0] != "A" else "B") + signature[1:]
    return ".".join([head, body, flipped])


GUEST_ATTACKS = {
    "tampered_signature": (lambda: _tampered(signed_guest(guest_claims())), "guest_token_invalid"),
    "expired": (
        lambda: signed_guest(guest_claims(iat=int(time.time()) - 7200, exp=int(time.time()) - 60)),
        "guest_token_expired",
    ),
    "alg_none": (
        lambda: jwt.encode(guest_claims(), None, algorithm="none", headers={"kid": "guest-v1"}),
        "token_invalid",
    ),
    "hs512": (lambda: signed_guest(guest_claims(), algorithm="HS512"), "token_invalid"),
    "unknown_kid": (lambda: signed_guest(guest_claims(), headers={"kid": "guest-v2"}), "token_invalid"),
    "member_key_with_guest_kid": (lambda: signed_guest(guest_claims(), key=MEMBER_SECRET), "guest_token_invalid"),
    "guest_key_without_kid": (lambda: signed_guest(guest_claims(), headers={}), "member_token_invalid"),
    "missing_sid": (lambda: signed_guest(guest_claims(sid=None)), "guest_token_invalid"),
    "missing_typ": (lambda: signed_guest(guest_claims(typ=None)), "guest_token_invalid"),
    "wrong_typ": (lambda: signed_guest(guest_claims(typ="member")), "guest_token_invalid"),
    "missing_exp": (lambda: signed_guest(guest_claims(exp=None)), "guest_token_invalid"),
    "missing_iat": (lambda: signed_guest(guest_claims(iat=None)), "guest_token_invalid"),
    "wrong_aud": (lambda: signed_guest(guest_claims(aud="other-api")), "guest_token_invalid"),
    "missing_aud": (lambda: signed_guest(guest_claims(aud=None)), "guest_token_invalid"),
    "wrong_iss": (lambda: signed_guest(guest_claims(iss="someone-else")), "guest_token_invalid"),
    "bad_sid": (lambda: signed_guest(guest_claims(sid="../../admin")), "guest_token_invalid"),
    "lifetime_too_long": (
        lambda: signed_guest(guest_claims(exp=int(time.time()) + 30 * 24 * 3600)),
        "guest_token_invalid",
    ),
    "guest_with_user_id": (lambda: signed_guest(guest_claims(user_id=1)), "guest_token_invalid"),
}


@pytest.mark.parametrize("name", sorted(GUEST_ATTACKS))
def test_forged_guest_tokens_are_rejected(client, name):
    make_token, expected_code = GUEST_ATTACKS[name]
    response = client.post("/api/ai/ask", json={}, headers=bearer(make_token()))
    assert response.status_code == 401
    assert code_of(response) == expected_code


def test_guest_token_cannot_be_used_after_user_id_injection_on_member_routes(client):
    token = signed_guest(guest_claims(user_id=1))
    assert client.get("/api/auth/me", headers=bearer(token)).status_code == 401


# ----------------------------------------------------------------------
# Member tokens never fall back to guest
# ----------------------------------------------------------------------

def test_expired_member_token_is_not_guest(client):
    user = make_user()
    token = member_token(user.id, exp=datetime.utcnow() - timedelta(seconds=1))
    response = client.post("/api/ai/ask", json={}, headers=bearer(token))
    assert response.status_code == 401
    assert code_of(response) == "member_token_expired"


def test_revoked_member_token_is_not_guest(client):
    user = make_user()
    login = client.post(
        "/api/auth/login", json={"email": "a@example.com", "password": "parola123"}
    )
    token = login.get_json()["token"]

    assert client.post("/api/ai/ask", json={}, headers=bearer(token)).status_code == 400
    assert client.post("/api/auth/logout", headers=bearer(token)).status_code == 200

    response = client.post("/api/ai/ask", json={}, headers=bearer(token))
    assert response.status_code == 401
    assert code_of(response) == "member_token_revoked"
    assert TokenBlocklist.query.count() == 1
    assert user.id


def test_deleted_user_token_is_not_guest(client):
    user = make_user()
    token = member_token(user.id)
    db.session.delete(user)
    db.session.commit()

    response = client.post("/api/ai/ask", json={}, headers=bearer(token))
    assert response.status_code == 401
    assert code_of(response) == "member_user_not_found"


MEMBER_ATTACKS = {
    "wrong_key": lambda uid: jwt.encode(
        {"user_id": uid, "jti": "x", "exp": datetime.utcnow() + timedelta(days=1)},
        "wrong-key-0123456789abcdef0123456789", algorithm="HS256",
    ),
    "missing_jti": lambda uid: member_token(uid, jti=None),
    "missing_exp": lambda uid: jwt.encode({"user_id": uid, "jti": "x"}, MEMBER_SECRET, algorithm="HS256"),
    "missing_user_id": lambda uid: member_token(uid, user_id=None),
    "string_user_id": lambda uid: member_token(uid, user_id=str(uid)),
    "bool_user_id": lambda uid: member_token(uid, user_id=True),
    "member_with_guest_claims": lambda uid: member_token(uid, typ="guest"),
    "hs384": lambda uid: jwt.encode(
        {"user_id": uid, "jti": "x", "exp": datetime.utcnow() + timedelta(days=1)},
        MEMBER_SECRET, algorithm="HS384",
    ),
    "alg_none": lambda uid: jwt.encode(
        {"user_id": uid, "jti": "x", "exp": datetime.utcnow() + timedelta(days=1)},
        None, algorithm="none",
    ),
    "unknown_kid": lambda uid: jwt.encode(
        {"user_id": uid, "jti": "x", "exp": datetime.utcnow() + timedelta(days=1)},
        MEMBER_SECRET, algorithm="HS256", headers={"kid": "admin"},
    ),
}


@pytest.mark.parametrize("name", sorted(MEMBER_ATTACKS))
def test_forged_member_tokens_are_rejected_everywhere(client, name):
    user = make_user()
    token = MEMBER_ATTACKS[name](user.id)

    ai = client.post("/api/ai/ask", json={}, headers=bearer(token))
    assert ai.status_code == 401
    assert code_of(ai) in {"member_token_invalid", "token_invalid"}

    me = client.get("/api/auth/me", headers=bearer(token))
    assert me.status_code == 401
    assert me.get_json()["error"] == "Geçersiz oturum."


# ----------------------------------------------------------------------
# Existing member-only behaviour is unchanged
# ----------------------------------------------------------------------

def test_token_required_messages_unchanged(client):
    user = make_user()
    assert client.get("/api/auth/me").get_json()["error"] == "Giriş yapmanız gerekiyor."
    expired = member_token(user.id, exp=datetime.utcnow() - timedelta(seconds=1))
    assert (
        client.get("/api/auth/me", headers=bearer(expired)).get_json()["error"]
        == "Oturumunuzun süresi dolmuş, tekrar giriş yapın."
    )
    assert client.get("/api/auth/me", headers=bearer(issue_guest(client))).get_json()["error"] == "Geçersiz oturum."
    me = client.get("/api/auth/me", headers=bearer(member_token(user.id)))
    assert me.status_code == 200
    assert me.get_json()["email"] == "a@example.com"


def test_save_translation_rejects_guest_with_same_message(client):
    response = client.post("/api/translations/save", headers=bearer(issue_guest(client)))
    assert response.status_code == 401
    assert response.get_json() == {
        "error": "Çeviri geçmişinizi kaydetmek için giriş yapmalısınız."
    }


def test_save_translation_still_accepts_member(client):
    user = make_user()
    response = client.post("/api/translations/save", headers=bearer(member_token(user.id)))
    assert response.status_code == 400  # reaches the view: image is missing


def test_login_token_is_accepted_by_both_decorators(client):
    make_user()
    token = client.post(
        "/api/auth/login", json={"email": "a@example.com", "password": "parola123"}
    ).get_json()["token"]
    assert client.get("/api/auth/me", headers=bearer(token)).status_code == 200
    assert client.post("/api/ai/ask", json={}, headers=bearer(token)).status_code == 400


def _note_for(user, content):
    document = Document(
        user_id=user.id,
        filename=f"{content}.png",
        storage_path=f"{user.id}/{uuid.uuid4()}.png",
        file_type="png",
        file_size=1,
    )
    db.session.add(document)
    db.session.commit()
    note = Note(document_id=document.id, content=content)
    db.session.add(note)
    db.session.commit()
    return document, note


def test_notes_stay_isolated_between_members(client):
    alice = make_user("alice@example.com")
    bob = make_user("bob@example.com")
    _, alice_note = _note_for(alice, "ALICE_NOTE")
    bob_doc, _ = _note_for(bob, "BOB_NOTE")
    alice_headers = bearer(member_token(alice.id))

    notes = client.get("/api/notes", headers=alice_headers).get_json()
    assert [note["content"] for note in notes] == ["ALICE_NOTE"]

    assert client.get(f"/api/documents/{bob_doc.id}/notes", headers=alice_headers).status_code == 404
    bob_note_id = Note.query.filter_by(content="BOB_NOTE").one().id
    assert client.patch(
        f"/api/notes/{bob_note_id}", json={"content": "x"}, headers=alice_headers
    ).status_code == 404
    assert client.delete(f"/api/notes/{bob_note_id}", headers=alice_headers).status_code == 404
    assert Note.query.filter_by(content="BOB_NOTE").count() == 1
    assert alice_note.id


def test_guest_cannot_read_member_notes(client):
    alice = make_user("alice@example.com")
    _note_for(alice, "ALICE_NOTE")
    guest = bearer(issue_guest(client))
    assert client.get("/api/notes", headers=guest).status_code == 401
    assert client.get("/api/documents", headers=guest).status_code == 401


# ----------------------------------------------------------------------
# /api/ai/index-document for guests: no persistent writes
# ----------------------------------------------------------------------

class _FakeRetriever:
    class vector_store:
        chunks = ["c1", "c2"]


class _FakeCache:
    def __init__(self):
        self.texts = []

    def get_or_build(self, text, wait_seconds=None):
        self.texts.append(text)
        return _FakeRetriever()


def _row_counts():
    return {
        table.name: db.session.execute(table.select()).fetchall().__len__()
        for table in db.metadata.sorted_tables
    }


def test_guest_index_document_writes_nothing_persistent(client, monkeypatch, strict):
    cache = _FakeCache()
    monkeypatch.setattr(backend, "rag_retriever_cache", cache)
    before = _row_counts()

    response = client.post(
        "/api/ai/index-document",
        json={"text": "Misafir belgesi"},
        headers=bearer(issue_guest(client)),
    )

    assert response.status_code == 200
    assert response.get_json() == {"success": True, "chunk_count": 2}
    assert cache.texts == ["Misafir belgesi"]
    assert _row_counts() == before


# ----------------------------------------------------------------------
# CORS preflight (GitHub Pages -> Render)
# ----------------------------------------------------------------------

@pytest.mark.parametrize("path", ["/api/translate", "/api/ai/ask", "/api/auth/guest"])
def test_preflight_allows_authorization_from_frontend(client, strict, path):
    response = client.options(
        path,
        headers={
            "Origin": "https://ottomantextai.github.io",
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "authorization,content-type",
        },
    )
    assert response.status_code == 200
    assert response.headers["Access-Control-Allow-Origin"] == "https://ottomantextai.github.io"
    assert "authorization" in response.headers["Access-Control-Allow-Headers"].lower()


def test_preflight_from_unknown_origin_gets_no_cors_grant(client):
    response = client.options(
        "/api/ai/ask",
        headers={
            "Origin": "https://evil.example",
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "authorization",
        },
    )
    assert "Access-Control-Allow-Origin" not in response.headers


def test_guest_issuance_cors_from_frontend(client):
    response = client.post(
        "/api/auth/guest", headers={"Origin": "https://ottomantextai.github.io"}
    )
    assert response.headers["Access-Control-Allow-Origin"] == "https://ottomantextai.github.io"
    assert "Access-Control-Allow-Credentials" not in response.headers
