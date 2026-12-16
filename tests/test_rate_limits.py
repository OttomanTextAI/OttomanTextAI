"""
Rate-limit tests (Flask-Limiter, memory:// storage).

No network access. Limit values are lowered per test through the same
RATE_LIMIT_<NAME> environment variables production uses.
"""

import logging
import os
import socket
import time
import uuid
from datetime import datetime, timedelta

import jwt
import pytest
from flask import Flask, request

os.environ["DATABASE_URL"] = "sqlite://"

import backend  # noqa: E402
from models import User, db  # noqa: E402
from src.common import access, rate_limits  # noqa: E402


MEMBER_SECRET = "test-member-secret-0123456789abcdef-0123456789abcdef"
FRONTEND_ORIGIN = "https://ottomantextai.github.io"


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
    for name in ("GUEST_TOKEN_SECRET", "GUEST_TOKEN_REQUIRED", "PROXY_HEADER_PROBE"):
        monkeypatch.delenv(name, raising=False)
    for name in rate_limits.DEFAULT_LIMITS:
        monkeypatch.delenv(f"RATE_LIMIT_{name}", raising=False)


@pytest.fixture(autouse=True)
def rate_limits_on(monkeypatch):
    # tests/conftest.py switches the limiter off for all other tests.
    monkeypatch.setattr(backend.limiter, "enabled", True)
    monkeypatch.setattr(backend, "PROXY_IP_VERIFIED", False)
    backend.limiter.reset()
    yield
    backend.limiter.reset()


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
def verified_ip(monkeypatch):
    monkeypatch.setattr(backend, "PROXY_IP_VERIFIED", True)


def set_limits(monkeypatch, **values):
    for name, value in values.items():
        monkeypatch.setenv(f"RATE_LIMIT_{name}", value)


def bearer(token):
    return {"Authorization": f"Bearer {token}"}


def guest_token():
    token, _, _ = access.issue_guest_token(access.guest_signing_key(MEMBER_SECRET))
    return token


def make_user(email="a@example.com", password="parola123"):
    user = User(
        email=email,
        password_hash=backend.bcrypt.generate_password_hash(password).decode("utf-8"),
    )
    db.session.add(user)
    db.session.commit()
    return user


def member_token(uid):
    return jwt.encode(
        {"user_id": uid, "jti": str(uuid.uuid4()), "exp": datetime.utcnow() + timedelta(days=1)},
        MEMBER_SECRET,
        algorithm="HS256",
    )


def ip(address):
    return {"REMOTE_ADDR": address}


def ask(client, headers=None, environ=None, path="/api/ai/ask"):
    return client.post(path, json={}, headers=headers or {}, environ_base=environ or ip("198.51.100.1"))


def statuses(responses):
    return [response.status_code for response in responses]


# ----------------------------------------------------------------------
# Configured values
# ----------------------------------------------------------------------

@pytest.mark.parametrize(
    "name,daily",
    [
        ("TRANSLATE_GUEST", "20/day"), ("TRANSLATE_MEMBER", "60/day"),
        ("ENHANCE_GUEST", "120/day"), ("ENHANCE_MEMBER", "300/day"),
        ("DOC_AI_GUEST", "150/day"), ("DOC_AI_MEMBER", "500/day"),
        ("SHORT_AI_GUEST", "500/day"), ("SHORT_AI_MEMBER", "1500/day"),
    ],
)
def test_daily_defaults(name, daily):
    assert rate_limits.DEFAULT_LIMITS[name].endswith(daily)


def test_every_default_parses():
    for name in rate_limits.DEFAULT_LIMITS:
        if not rate_limits.limit_disabled(name):
            assert rate_limits._is_valid_limit(rate_limits.limit_value(name)), name


def test_ip_aggregate_is_at_least_the_per_guest_limit():
    from limits import parse_many

    for prefix in rate_limits.COST_ENV_PREFIX.values():
        guest = {item.GRANULARITY.name: item.amount for item in parse_many(rate_limits.DEFAULT_LIMITS[f"{prefix}_GUEST"])}
        for suffix in ("IP", "IP_UNVERIFIED"):
            shared = {item.GRANULARITY.name: item.amount for item in parse_many(rate_limits.DEFAULT_LIMITS[f"{prefix}_{suffix}"])}
            for granularity, amount in guest.items():
                assert shared[granularity] >= amount, (prefix, suffix, granularity)


def test_env_override_invalid_value_and_off(monkeypatch):
    monkeypatch.setenv("RATE_LIMIT_DOC_AI_GUEST", "7/minute")
    assert rate_limits.limit_value("DOC_AI_GUEST") == "7/minute"
    monkeypatch.setenv("RATE_LIMIT_DOC_AI_GUEST", "çok fazla")
    assert rate_limits.limit_value("DOC_AI_GUEST") == rate_limits.DEFAULT_LIMITS["DOC_AI_GUEST"]
    monkeypatch.setenv("RATE_LIMIT_TRANSLATE_SYSTEM", "off")
    assert rate_limits.limit_disabled("TRANSLATE_SYSTEM")
    assert not rate_limits.limit_disabled("TRANSLATE_GUEST")


def test_storage_defaults_to_memory(monkeypatch):
    monkeypatch.delenv("RATE_LIMIT_STORAGE_URI", raising=False)
    assert rate_limits.storage_uri() == "memory://"
    assert rate_limits.storage_scheme("redis://user:secret@host:6379/0") == "redis"


# ----------------------------------------------------------------------
# Cost-class quotas
# ----------------------------------------------------------------------

def test_guest_limit_returns_standard_429(client, monkeypatch):
    set_limits(monkeypatch, DOC_AI_GUEST="2/minute")
    headers = bearer(guest_token())
    responses = [ask(client, headers) for _ in range(3)]

    assert statuses(responses) == [400, 400, 429]
    limited = responses[-1]
    data = limited.get_json()
    assert data["code"] == "rate_limited"
    assert data["scope"] == "doc-ai"
    assert 1 <= data["retry_after"] <= 60
    assert limited.headers["Retry-After"] == str(data["retry_after"])
    assert "saniye sonra tekrar deneyin" in data["error"]
    assert "Üye girişi" in data["error"]


def test_endpoints_of_one_class_share_the_quota(client, monkeypatch):
    set_limits(monkeypatch, DOC_AI_GUEST="2/minute")
    headers = bearer(guest_token())
    assert ask(client, headers, path="/api/ai/ask").status_code == 400
    assert ask(client, headers, path="/api/ai/predictions").status_code == 400
    assert ask(client, headers, path="/api/assistant").status_code == 429


def test_classes_are_independent(client, monkeypatch):
    set_limits(monkeypatch, DOC_AI_GUEST="1/minute")
    headers = bearer(guest_token())
    assert ask(client, headers).status_code == 400
    assert ask(client, headers).status_code == 429
    assert ask(client, headers, path="/api/word-alternatives").status_code == 400
    assert ask(client, headers, path="/api/enhance").status_code == 400


def test_new_guest_tokens_do_not_reset_shared_quota_unverified_ip(client, monkeypatch):
    set_limits(monkeypatch, DOC_AI_GUEST="5/minute", DOC_AI_IP_UNVERIFIED="3/minute")
    results = [ask(client, bearer(guest_token()), ip(f"198.51.100.{n}")) for n in range(5)]

    # Unverified IP: all guests share one total, whatever their address.
    assert statuses(results) == [400, 400, 400, 429, 429]
    assert results[-1].get_json()["scope"] == "doc-ai"


def test_new_guest_tokens_do_not_reset_ip_quota_verified(client, monkeypatch, verified_ip):
    set_limits(monkeypatch, DOC_AI_GUEST="5/minute", DOC_AI_IP="3/minute")
    same_ip = [ask(client, bearer(guest_token()), ip("198.51.100.9")) for _ in range(4)]
    assert statuses(same_ip) == [400, 400, 400, 429]

    other_ip = ask(client, bearer(guest_token()), ip("198.51.100.10"))
    assert other_ip.status_code == 400


def test_anonymous_rollout_mode_cannot_bypass_limits(client, monkeypatch, verified_ip):
    set_limits(monkeypatch, DOC_AI_GUEST="2/minute", DOC_AI_IP="3/minute")
    environ = ip("198.51.100.20")

    anonymous = [ask(client, environ=environ) for _ in range(3)]
    assert statuses(anonymous) == [400, 400, 429]  # same quota as one guest

    # Anonymous calls already used the IP's shared quota.
    guest_headers = bearer(guest_token())
    assert ask(client, guest_headers, environ).status_code == 400
    assert ask(client, guest_headers, environ).status_code == 429


def test_anonymous_callers_share_one_quota_while_ip_unverified(client, monkeypatch):
    set_limits(monkeypatch, DOC_AI_GUEST="2/minute")
    results = [ask(client, environ=ip(f"198.51.100.{n}")) for n in range(3)]
    assert statuses(results) == [400, 400, 429]


def test_members_are_limited_per_user_not_per_ip(client, monkeypatch):
    set_limits(monkeypatch, DOC_AI_MEMBER="2/minute", DOC_AI_IP_UNVERIFIED="1/minute")
    alice = bearer(member_token(make_user("alice@example.com").id))
    bob = bearer(member_token(make_user("bob@example.com").id))

    assert statuses([ask(client, alice) for _ in range(3)]) == [400, 400, 429]
    assert statuses([ask(client, bob) for _ in range(2)]) == [400, 400]

    member_limited = ask(client, alice).get_json()
    assert "Üye girişi" not in member_limited["error"]


def test_system_quota_applies_to_everyone(client, monkeypatch):
    set_limits(monkeypatch, DOC_AI_SYSTEM="3/minute")
    alice = bearer(member_token(make_user("alice@example.com").id))
    bob = bearer(member_token(make_user("bob@example.com").id))

    assert ask(client, alice).status_code == 400
    assert ask(client, bob).status_code == 400
    assert ask(client, bearer(guest_token())).status_code == 400

    limited = ask(client, alice)
    assert limited.status_code == 429
    assert "yoğun" in limited.get_json()["error"]


def test_system_quota_can_be_disabled(client, monkeypatch):
    set_limits(monkeypatch, DOC_AI_SYSTEM="off", DOC_AI_MEMBER="10/minute")
    alice = bearer(member_token(make_user().id))
    assert all(ask(client, alice).status_code == 400 for _ in range(5))


def test_quota_returns_after_window(client, monkeypatch):
    set_limits(monkeypatch, DOC_AI_GUEST="1/second")
    headers = bearer(guest_token())
    assert ask(client, headers).status_code == 400
    assert ask(client, headers).status_code == 429
    time.sleep(1.2)
    assert ask(client, headers).status_code == 400


def test_documents_analyze_uses_translate_quota(client, monkeypatch):
    set_limits(monkeypatch, TRANSLATE_MEMBER="1/minute")
    headers = bearer(member_token(make_user().id))
    assert client.post("/api/documents/1/analyze", headers=headers).status_code == 404
    response = client.post("/api/translate", headers=headers)
    assert response.status_code == 429
    assert response.get_json()["scope"] == "translate"


# ----------------------------------------------------------------------
# 401: not counted against AI quotas, but separately limited
# ----------------------------------------------------------------------

def test_invalid_tokens_do_not_consume_ai_quota(client, monkeypatch):
    set_limits(monkeypatch, DOC_AI_GUEST="1/minute", DOC_AI_IP_UNVERIFIED="1/minute")
    for _ in range(5):
        assert ask(client, bearer("not-a-jwt")).status_code == 401
    assert ask(client, bearer(guest_token())).status_code == 400


def test_auth_failures_are_limited_separately(client, monkeypatch):
    set_limits(monkeypatch, AUTH_FAILURE_IP_UNVERIFIED="3/minute")
    results = [ask(client, bearer("not-a-jwt")) for _ in range(4)]
    assert statuses(results) == [401, 401, 401, 429]
    assert results[-1].get_json()["scope"] == "auth-failure"

    # Valid sessions are not affected.
    assert ask(client, bearer(guest_token())).status_code == 400
    # Member-only routes count failures into the same bucket.
    assert client.get("/api/auth/me", headers=bearer("not-a-jwt")).status_code == 429


def test_missing_token_is_not_an_auth_failure(client, monkeypatch):
    set_limits(monkeypatch, AUTH_FAILURE_IP_UNVERIFIED="1/minute")
    monkeypatch.setenv("GUEST_TOKEN_REQUIRED", "true")
    assert statuses([ask(client) for _ in range(3)]) == [401, 401, 401]
    assert statuses([client.get("/api/auth/me") for _ in range(3)]) == [401, 401, 401]


def test_auth_failure_limit_is_per_ip_when_verified(client, monkeypatch, verified_ip):
    set_limits(monkeypatch, AUTH_FAILURE_IP="1/minute")
    assert ask(client, bearer("bad"), ip("198.51.100.30")).status_code == 401
    assert ask(client, bearer("bad"), ip("198.51.100.30")).status_code == 429
    assert ask(client, bearer("bad"), ip("198.51.100.31")).status_code == 401


# ----------------------------------------------------------------------
# Guest issuance, login, register, contact, dictionary, member-only
# ----------------------------------------------------------------------

def test_guest_issuance_limit(client, monkeypatch):
    set_limits(monkeypatch, GUEST_ISSUE_IP_UNVERIFIED="2/minute")
    results = [client.post("/api/auth/guest") for _ in range(3)]
    assert statuses(results) == [200, 200, 429]
    assert results[-1].get_json()["scope"] == "guest-issue"
    assert "token" not in results[-1].get_json()


def test_guest_issuance_system_limit(client, monkeypatch, verified_ip):
    set_limits(monkeypatch, GUEST_ISSUE_SYSTEM="2/minute")
    results = [client.post("/api/auth/guest", environ_base=ip(f"198.51.100.{n}")) for n in range(3)]
    assert statuses(results) == [200, 200, 429]


def _login(client, email, password, address="198.51.100.40"):
    return client.post(
        "/api/auth/login", json={"email": email, "password": password}, environ_base=ip(address)
    )


def test_login_ip_limit(client, monkeypatch):
    set_limits(monkeypatch, LOGIN_IP_UNVERIFIED="3/minute")
    make_user()
    results = [_login(client, "a@example.com", "parola123") for _ in range(4)]
    assert statuses(results) == [200, 200, 200, 429]


def test_login_failed_attempts_per_account(client, monkeypatch):
    set_limits(monkeypatch, LOGIN_FAILED_ACCOUNT="2/hour")
    make_user("a@example.com")
    make_user("b@example.com")

    assert _login(client, "a@example.com", "yanlis").status_code == 401
    assert _login(client, "A@Example.com ", "yanlis").status_code == 401
    blocked = _login(client, "a@example.com", "parola123")
    assert blocked.status_code == 429
    assert blocked.get_json()["scope"] == "login"

    # Other accounts are unaffected.
    assert _login(client, "b@example.com", "parola123").status_code == 200


def test_successful_logins_do_not_count_as_failures(client, monkeypatch):
    set_limits(monkeypatch, LOGIN_FAILED_ACCOUNT="1/hour", LOGIN_IP_UNVERIFIED="50/minute")
    make_user()
    assert all(_login(client, "a@example.com", "parola123").status_code == 200 for _ in range(4))


def test_login_lockout_mitigation_per_account_and_ip(client, monkeypatch, verified_ip):
    set_limits(monkeypatch, LOGIN_FAILED_ACCOUNT_IP="2/minute", LOGIN_FAILED_ACCOUNT="20/hour")
    make_user()

    for _ in range(2):
        assert _login(client, "a@example.com", "yanlis", "203.0.113.66").status_code == 401
    assert _login(client, "a@example.com", "parola123", "203.0.113.66").status_code == 429

    # The real user, from another address, can still log in.
    assert _login(client, "a@example.com", "parola123", "198.51.100.50").status_code == 200


def test_account_ip_limit_is_skipped_while_ip_unverified(client, monkeypatch):
    set_limits(monkeypatch, LOGIN_FAILED_ACCOUNT_IP="1/minute", LOGIN_FAILED_ACCOUNT="20/hour")
    make_user()
    assert _login(client, "a@example.com", "yanlis").status_code == 401
    assert _login(client, "a@example.com", "parola123").status_code == 200


def test_register_and_contact_limits(client, monkeypatch):
    set_limits(monkeypatch, REGISTER_IP_UNVERIFIED="1/hour", CONTACT_IP_UNVERIFIED="1/hour")
    assert client.post("/api/auth/register", json={}).status_code == 400
    assert client.post("/api/auth/register", json={}).status_code == 429
    assert client.post("/api/contact", json={}).status_code == 400
    response = client.post("/api/contact", json={})
    assert response.status_code == 429
    assert response.get_json()["scope"] == "contact"


def test_dictionary_routes_share_one_limit(client, monkeypatch):
    set_limits(monkeypatch, DICTIONARY_IP_UNVERIFIED="2/minute")
    assert client.get("/api/dictionary/random").status_code != 429
    assert client.get("/api/dictionary/letter?letter=a").status_code != 429
    assert client.get("/api/dictionary/search?q=ab").status_code == 429


def test_member_only_limits(client, monkeypatch):
    set_limits(monkeypatch, MEMBER_GENERAL="3/minute", MEMBER_PASSWORD="1/hour")
    user = make_user()
    headers = bearer(member_token(user.id))

    assert client.put("/api/auth/password", json={}, headers=headers).status_code != 429
    assert client.put("/api/auth/password", json={}, headers=headers).status_code == 429
    # The rejected request still counted against the user's own general quota.
    assert client.get("/api/auth/me", headers=headers).status_code == 200
    assert client.get("/api/auth/me", headers=headers).status_code == 429


def test_translation_save_counts_only_after_authentication(client, monkeypatch):
    set_limits(monkeypatch, MEMBER_UPLOAD="1/hour")
    for _ in range(3):
        assert client.post("/api/translations/save", headers=bearer(guest_token())).status_code == 401

    headers = bearer(member_token(make_user().id))
    assert client.post("/api/translations/save", headers=headers).status_code == 400
    response = client.post("/api/translations/save", headers=headers)
    assert response.status_code == 429
    assert response.get_json()["code"] == "rate_limited"


def test_preflight_and_health_are_not_limited(client, monkeypatch):
    set_limits(monkeypatch, DOC_AI_GUEST="1/minute", DOC_AI_IP_UNVERIFIED="1/minute")
    for _ in range(5):
        preflight = client.options(
            "/api/ai/ask",
            headers={"Origin": FRONTEND_ORIGIN, "Access-Control-Request-Method": "POST"},
        )
        assert preflight.status_code == 200
        assert client.get("/api/health").status_code == 200
    assert ask(client).status_code == 400


def test_429_carries_cors_headers(client, monkeypatch):
    set_limits(monkeypatch, DOC_AI_GUEST="1/minute")
    headers = {"Origin": FRONTEND_ORIGIN, **bearer(guest_token())}
    ask(client, headers)
    response = ask(client, headers)
    assert response.status_code == 429
    assert response.headers["Access-Control-Allow-Origin"] == FRONTEND_ORIGIN
    assert "retry-after" in response.headers["Access-Control-Expose-Headers"].lower()


def test_long_waits_are_shown_in_minutes(client, monkeypatch):
    set_limits(monkeypatch, DOC_AI_GUEST="1/hour")
    headers = bearer(guest_token())
    ask(client, headers)
    data = ask(client, headers).get_json()
    assert data["retry_after"] > 120
    assert "dakika" in data["error"]


# ----------------------------------------------------------------------
# Route inventory: every route except health is rate limited
# ----------------------------------------------------------------------

NOT_LIMITED = {("/api/health", "GET")}


def _all_routes():
    for rule in backend.app.url_map.iter_rules():
        if rule.endpoint == "static":
            continue
        for method in sorted(rule.methods - {"HEAD", "OPTIONS"}):
            yield rule.rule, method


@pytest.mark.parametrize("path,method", sorted(_all_routes()))
def test_every_route_is_rate_limited(client, monkeypatch, path, method):
    for name in rate_limits.DEFAULT_LIMITS:
        monkeypatch.setenv(f"RATE_LIMIT_{name}", "1/minute")

    user = make_user()
    url = path.replace("<int:document_id>", "1").replace("<int:note_id>", "1")
    guest = guest_token()

    def send():
        # A fresh member token each time: logout revokes the one it gets.
        headers = bearer(member_token(user.id))
        if path.startswith(("/api/ai/", "/api/assistant", "/api/translate", "/api/enhance",
                            "/api/word-alternatives", "/api/entity-info")):
            headers = bearer(guest)
        return client.open(url, method=method, json={}, headers=headers)

    first, second = send(), send()
    if (path, method) in NOT_LIMITED:
        assert second.status_code != 429
    else:
        assert first.status_code != 429, first.get_json()
        assert second.status_code == 429, (second.status_code, second.get_json())


# ----------------------------------------------------------------------
# Storage: Redis unavailable -> same limits per worker
# ----------------------------------------------------------------------

def _toy_app(uri):
    app = Flask("toy")
    limiter = rate_limits.build_limiter(app, key_func=lambda: "k", uri=uri)

    @app.route("/x")
    @limiter.limit("2/minute")
    def x():
        return "ok"

    return app, limiter


def test_unreachable_redis_falls_back_to_same_limits_in_memory(caplog):
    app, limiter = _toy_app("redis://127.0.0.1:1/0")
    client = app.test_client()
    with caplog.at_level(logging.WARNING):
        results = [client.get("/x").status_code for _ in range(4)]
    assert results == [200, 200, 429, 429]
    assert limiter._storage_dead is True
    assert "falling back to in-memory" in caplog.text


def test_redis_recovers_after_outage(monkeypatch):
    app, limiter = _toy_app("redis://127.0.0.1:1/0")
    client = app.test_client()
    client.get("/x")
    assert limiter._storage_dead is True

    from limits.storage import MemoryStorage
    from limits.strategies import MovingWindowRateLimiter

    healthy = MemoryStorage()
    monkeypatch.setattr(limiter, "_storage", healthy)
    monkeypatch.setattr(limiter, "_limiter", MovingWindowRateLimiter(healthy))
    monkeypatch.setattr(limiter, "_Limiter__last_check_backend", 0)
    monkeypatch.setattr(limiter, "_Limiter__check_backend_count", 0)

    assert client.get("/x").status_code == 200
    assert limiter._storage_dead is False


def test_broken_storage_never_blocks_auth_failure_path(client, monkeypatch):
    class Broken:
        def hit(self, *args, **kwargs):
            raise ConnectionError("storage down")

    monkeypatch.setattr(type(backend.limiter), "limiter", property(lambda self: Broken()))
    assert ask(client, bearer("bad")).status_code == 401


def test_disabled_limiter_does_not_limit(client, monkeypatch):
    set_limits(monkeypatch, DOC_AI_GUEST="1/minute", AUTH_FAILURE_IP_UNVERIFIED="1/minute")
    monkeypatch.setattr(backend.limiter, "enabled", False)
    headers = bearer(guest_token())
    assert statuses([ask(client, headers) for _ in range(3)]) == [400, 400, 400]
    assert statuses([ask(client, bearer("bad")) for _ in range(3)]) == [401, 401, 401]


# ----------------------------------------------------------------------
# Proxy handling and logging
# ----------------------------------------------------------------------

@pytest.mark.parametrize(
    "raw,expected",
    [
        (None, (None, False)), ("", (None, False)), ("abc", (None, False)),
        ("-1", (None, False)), ("9", (None, False)), ("0", (0, True)), ("1", (1, True)),
    ],
)
def test_trusted_proxy_count_parsing(raw, expected):
    assert rate_limits.parse_trusted_proxy_count(raw) == expected


def _proxy_app(raw):
    app = Flask("proxy")
    count, verified = rate_limits.configure_trusted_proxy(app, raw)

    @app.route("/ip")
    def show_ip():
        return request.remote_addr

    return app, verified


def test_forwarded_headers_ignored_without_verified_proxy():
    app, verified = _proxy_app(None)
    response = app.test_client().get(
        "/ip", headers={"X-Forwarded-For": "1.2.3.4"}, environ_base=ip("10.0.0.5")
    )
    assert verified is False
    assert response.get_data(as_text=True) == "10.0.0.5"


def test_proxyfix_uses_only_trusted_hop():
    app, verified = _proxy_app("1")
    response = app.test_client().get(
        "/ip",
        headers={"X-Forwarded-For": "1.2.3.4, 93.184.216.34"},  # client-forged, then real
        environ_base=ip("10.0.0.5"),
    )
    assert verified is True
    assert response.get_data(as_text=True) == "93.184.216.34"


def test_client_sent_ip_headers_do_not_change_backend_keys(client, monkeypatch):
    set_limits(monkeypatch, DOC_AI_GUEST="5/minute", DOC_AI_IP_UNVERIFIED="2/minute")
    for n in range(2):
        headers = {"X-Forwarded-For": f"9.9.9.{n}", "CF-Connecting-IP": f"8.8.8.{n}", **bearer(guest_token())}
        assert ask(client, headers).status_code == 400
    headers = {"X-Forwarded-For": "7.7.7.7", "True-Client-IP": "6.6.6.6", **bearer(guest_token())}
    assert ask(client, headers).status_code == 429


def test_probe_summary_contains_no_raw_addresses():
    summary = rate_limits.describe_proxy_headers(
        "10.0.0.5",
        {"X-Forwarded-For": "1.2.3.4, 93.184.216.34", "CF-Connecting-IP": "93.184.216.34"},
        expected_ip="93.184.216.34",
    )
    for raw in ("10.0.0.5", "1.2.3.4", "93.184.216.34"):
        assert raw not in summary
    assert "xff_count=2" in summary
    assert "1:public:expected" in summary
    assert "suggested_TRUSTED_PROXY_COUNT=1" in summary
    assert "cf-connecting-ip" in summary


def test_probe_is_off_by_default_and_logs_shape_only(client, monkeypatch, capsys):
    client.get("/api/health", headers={"X-Forwarded-For": "1.2.3.4"}, environ_base=ip("10.0.0.5"))
    assert "[proxy-probe]" not in capsys.readouterr().out

    monkeypatch.setenv("PROXY_HEADER_PROBE", "true")
    monkeypatch.setattr(backend, "_proxy_header_probe", rate_limits.ProxyHeaderProbe(limit=2))
    for _ in range(3):
        client.get("/api/health", headers={"X-Forwarded-For": "1.2.3.4"}, environ_base=ip("10.0.0.5"))
    out = capsys.readouterr().out
    assert out.count("[proxy-probe]") == 2
    assert "1.2.3.4" not in out and "10.0.0.5" not in out


def test_limit_logs_contain_no_raw_ip_or_email(client, monkeypatch, caplog, capsys, verified_ip):
    set_limits(
        monkeypatch,
        DOC_AI_GUEST="1/minute",
        LOGIN_FAILED_ACCOUNT="1/hour",
        AUTH_FAILURE_IP="1/minute",
    )
    secret_ip = ip("198.51.100.77")
    make_user("victim@example.com")

    with caplog.at_level(logging.DEBUG):
        headers = bearer(guest_token())
        ask(client, headers, secret_ip)
        ask(client, headers, secret_ip)
        for _ in range(2):
            client.post(
                "/api/auth/login",
                json={"email": "victim@example.com", "password": "yanlis"},
                environ_base=secret_ip,
            )
        ask(client, bearer("bad"), secret_ip)
        ask(client, bearer("bad"), secret_ip)

    logged = caplog.text + capsys.readouterr().out
    assert "198.51.100.77" not in logged
    assert "victim@example.com" not in logged


def test_hashed_identifiers():
    first = rate_limits.hash_identifier("198.51.100.77")
    assert first == rate_limits.hash_identifier("198.51.100.77")
    assert first != rate_limits.hash_identifier("198.51.100.78")
    assert len(first) == 32 and "198.51.100.77" not in first


def test_rejected_requests_do_not_drain_shared_quotas(client, monkeypatch, verified_ip):
    set_limits(
        monkeypatch,
        DOC_AI_GUEST="2/minute",
        DOC_AI_IP="100/minute",
        DOC_AI_SYSTEM="5/minute",
    )
    abuser = bearer(guest_token())
    abuser_ip = ip("198.51.100.90")
    results = [ask(client, abuser, abuser_ip) for _ in range(20)]
    assert statuses(results).count(429) == 18

    # Only the abuser's 2 accepted calls used the system quota (5).
    others = [ask(client, bearer(guest_token()), ip(f"198.51.100.{n}")) for n in range(3)]
    assert statuses(others) == [400, 400, 400]
    assert ask(client, bearer(guest_token()), ip("198.51.100.99")).status_code == 429


def test_manual_and_decorator_limits_share_member_buckets(client, monkeypatch):
    set_limits(monkeypatch, MEMBER_GENERAL="1/minute")
    headers = bearer(member_token(make_user().id))
    assert client.get("/api/auth/me", headers=headers).status_code == 200
    assert client.post("/api/translations/save", headers=headers).status_code == 429


# ----------------------------------------------------------------------
# QuotaGuard: reservation before the work, concurrency, storage outage
# ----------------------------------------------------------------------

import threading  # noqa: E402

from limits import parse as parse_limit  # noqa: E402
from limits.storage import MemoryStorage  # noqa: E402
from limits.strategies import MovingWindowRateLimiter  # noqa: E402


class _Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


class _Down:
    calls = 0

    def test(self, *args, **kwargs):
        _Down.calls += 1
        raise ConnectionError("storage down")

    hit = test
    get_window_stats = test


class _Slow(MovingWindowRateLimiter):
    """Widens the gap between test and hit, where a race would overshoot."""

    def test(self, *args, **kwargs):
        time.sleep(0.02)
        return super().test(*args, **kwargs)


def _memory_strategy():
    return MovingWindowRateLimiter(MemoryStorage())


def _guard(primary, clock=None):
    return rate_limits.QuotaGuard(
        primary_provider=lambda: primary(),
        retry_interval=30,
        max_retry_interval=120,
        clock=clock or _Clock(),
    )


def test_guard_reserves_all_or_nothing():
    strategy = _memory_strategy()
    guard = _guard(lambda: strategy)
    reqs = [("5/minute", "user:1", "c:principal"), ("1/minute", "sys", "c:system")]

    assert guard.reserve(reqs) is None
    index, retry_after = guard.reserve(reqs)
    assert index == 1 and retry_after >= 1

    # The rejected request did not consume the principal quota.
    remaining = strategy.get_window_stats(parse_limit("5/minute"), "divane", "user:1", "c:principal")[1]
    assert remaining == 4


def test_guard_concurrent_requests_never_exceed_quota():
    strategy = _Slow(MemoryStorage())
    guard = _guard(lambda: strategy)
    barrier = threading.Barrier(12)
    accepted = []

    def worker():
        barrier.wait()
        if guard.reserve([("100/minute", "user:1", "c:principal"), ("3/minute", "sys", "c:system")]) is None:
            accepted.append(1)

    threads = [threading.Thread(target=worker) for _ in range(12)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)

    assert len(accepted) == 3
    # Rejected requests consumed nothing on the earlier (principal) quota.
    assert strategy.get_window_stats(parse_limit("100/minute"), "divane", "user:1", "c:principal")[1] == 97


def test_guard_shared_storage_race_keeps_at_most_one_unit():
    class LostRace(MovingWindowRateLimiter):
        def hit(self, item, *identifiers, **kwargs):
            if identifiers[-1] == "c:system":
                return False  # another worker took the last slot
            return super().hit(item, *identifiers, **kwargs)

    strategy = LostRace(MemoryStorage())
    guard = _guard(lambda: strategy)
    breach = guard.reserve([("5/minute", "user:1", "c:principal"), ("5/minute", "sys", "c:system")])
    assert breach[0] == 1
    remaining = strategy.get_window_stats(parse_limit("5/minute"), "divane", "user:1", "c:principal")[1]
    assert remaining == 4  # documented partial consumption: one unit


def test_guard_falls_back_to_memory_and_keeps_limiting(capsys):
    guard = _guard(lambda: _Down())
    reqs = [("2/minute", "user:1", "c:principal")]
    assert [guard.reserve(reqs) is None for _ in range(3)] == [True, True, False]
    assert guard.degraded is True
    output = capsys.readouterr().out
    assert output.count("sayaç deposu kullanılamıyor") == 1  # warned once


def test_guard_retries_primary_with_backoff_then_reconnects(capsys):
    clock = _Clock()
    state = {"down": True}
    healthy = _memory_strategy()
    _Down.calls = 0
    guard = _guard(lambda: _Down() if state["down"] else healthy, clock=clock)
    reqs = [("100/minute", "user:1", "c:principal")]

    guard.reserve(reqs)
    assert _Down.calls == 1
    guard.reserve(reqs)  # within retry interval: primary not touched
    assert _Down.calls == 1

    clock.now = 31  # retry: still down, interval doubles to 60
    guard.reserve(reqs)
    assert _Down.calls == 2
    clock.now = 61
    guard.reserve(reqs)
    assert _Down.calls == 2

    state["down"] = False
    clock.now = 92
    assert guard.reserve(reqs) is None
    assert guard.degraded is False
    assert "yeniden bağlanıldı" in capsys.readouterr().out


def test_guard_raises_when_no_storage_works():
    guard = _guard(lambda: _Down())
    guard._fallback = _Down()
    with pytest.raises(rate_limits.QuotaUnavailableError):
        guard.reserve([("2/minute", "user:1", "c:principal")])


def _break_primary(monkeypatch):
    monkeypatch.setattr(type(backend.limiter), "limiter", property(lambda self: _Down()))


def test_endpoint_concurrent_requests_cannot_overshoot(monkeypatch, verified_ip):
    set_limits(monkeypatch, DOC_AI_GUEST="100/minute", DOC_AI_IP="100/minute", DOC_AI_SYSTEM="3/minute")
    strategy = _Slow(MemoryStorage())
    monkeypatch.setattr(type(backend.limiter), "limiter", property(lambda self: strategy))
    barrier = threading.Barrier(10)
    codes = []

    def worker(n):
        local = backend.app.test_client()
        headers = bearer(guest_token())
        barrier.wait()
        codes.append(ask(local, headers, ip(f"93.184.216.{n + 10}")).status_code)

    threads = [threading.Thread(target=worker, args=(n,)) for n in range(10)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=20)

    assert len(codes) == 10
    assert codes.count(429) == 7
    assert codes.count(400) == 3


def test_endpoint_quota_counted_before_view_runs(client, monkeypatch):
    set_limits(monkeypatch, DOC_AI_GUEST="1/minute")
    seen = []

    original = backend._reserve_quotas

    def spy(requests):
        seen.append("reserve")
        return original(requests)

    monkeypatch.setattr(backend, "_reserve_quotas", spy)
    monkeypatch.setattr(backend, "get_llm_config", lambda: seen.append("view") or {"model": None})
    headers = bearer(guest_token())
    ask(client, headers)
    assert seen and seen[0] == "reserve"
    assert ask(client, headers).status_code == 429
    assert seen.count("view") <= 1


def test_cost_limits_fall_back_to_memory_during_outage(client, monkeypatch):
    set_limits(monkeypatch, DOC_AI_GUEST="2/minute")
    _break_primary(monkeypatch)
    headers = bearer(guest_token())
    assert statuses([ask(client, headers) for _ in range(3)]) == [400, 400, 429]


def test_cost_endpoint_fails_closed_when_no_storage_works(client, monkeypatch):
    _break_primary(monkeypatch)
    monkeypatch.setattr(backend.quota_guard, "_fallback", _Down())
    response = ask(client, bearer(guest_token()))
    assert response.status_code == 503
    assert response.get_json()["code"] == "rate_limit_unavailable"


def test_guest_issuance_fails_closed_when_no_storage_works(client, monkeypatch):
    _break_primary(monkeypatch)
    monkeypatch.setattr(backend.quota_guard, "_fallback", _Down())
    response = client.post("/api/auth/guest", environ_base=ip("198.51.100.5"))
    assert response.status_code == 503


def test_manual_limits_use_fallback_during_outage(client, monkeypatch):
    set_limits(monkeypatch, AUTH_FAILURE_IP_UNVERIFIED="2/minute", MEMBER_UPLOAD="1/minute")
    _break_primary(monkeypatch)
    assert statuses([ask(client, bearer("bad")) for _ in range(3)]) == [401, 401, 429]

    headers = bearer(member_token(make_user().id))
    first = client.post("/api/translations/save", headers=headers)
    assert first.status_code != 429
    assert client.post("/api/translations/save", headers=headers).status_code == 429


def test_guest_issuance_limited_during_outage(client, monkeypatch):
    set_limits(monkeypatch, GUEST_ISSUE_IP_UNVERIFIED="1/minute")
    _break_primary(monkeypatch)
    assert client.post("/api/auth/guest").status_code == 200
    assert client.post("/api/auth/guest").status_code == 429


def test_limits_recover_after_reconnection(client, monkeypatch):
    set_limits(monkeypatch, DOC_AI_GUEST="5/minute")
    state = {"down": True}
    healthy = _memory_strategy()
    monkeypatch.setattr(
        type(backend.limiter), "limiter",
        property(lambda self: _Down() if state["down"] else healthy),
    )
    headers = bearer(guest_token())
    ask(client, headers)
    assert backend.quota_guard.degraded is True

    state["down"] = False
    monkeypatch.setattr(backend.quota_guard, "_next_primary_attempt", 0.0)
    assert ask(client, headers).status_code == 400
    assert backend.quota_guard.degraded is False
