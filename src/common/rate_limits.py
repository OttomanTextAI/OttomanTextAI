"""
Rate-limit configuration and helpers (Flask-Limiter).

Everything here is configuration: limit values, the storage backend, the
trusted-proxy setup and the optional proxy-header probe. The routes and
key functions live in backend.py.

Storage
-------
RATE_LIMIT_STORAGE_URI defaults to "memory://": counters live in each
gunicorn worker's memory. With N workers every limit is effectively
N times higher (one counter per worker), and counters reset when a
worker restarts, on deploy, and when the Render instance sleeps.

A "redis://" (or "rediss://") URI shares counters across workers and
instances and keeps them across app restarts. If Redis becomes
unreachable, Flask-Limiter falls back to per-worker memory with the SAME
limits (in_memory_fallback is intentionally empty) and checks Redis again
with exponential backoff. Limits never disappear because Redis is down.

Client IP
---------
TRUSTED_PROXY_COUNT is unset by default: the client IP is NOT verified,
X-Forwarded-For and similar headers are ignored, and every IP-keyed limit
falls back to one shared total ("ip:unverified") so minting guest tokens
can never escape a quota. Only after the proxy chain in front of the app
has been verified (see PROXY_HEADER_PROBE) should TRUSTED_PROXY_COUNT be
set: 0 = no proxy (remote_addr is the client), N >= 1 = ProxyFix with
x_for=N.
"""

import functools
import hashlib
import hmac
import ipaddress
import math
import os
import secrets
import threading
import time

from flask_limiter import Limiter
from limits import parse_many
from limits.storage import MemoryStorage
from limits.strategies import MovingWindowRateLimiter
from werkzeug.middleware.proxy_fix import ProxyFix

from src.common.access import secret_usable

DEFAULT_STORAGE_URI = "memory://"
MAX_TRUSTED_PROXY_COUNT = 5

# Cost classes of the member-or-guest endpoints (and documents/analyze).
COST_TRANSLATE = "translate"    # vision model, up to 12k tokens, up to 3 calls
COST_ENHANCE = "enhance"        # CPU-heavy OpenCV on up to 20 MB uploads
COST_DOC_AI = "doc-ai"          # whole-document model calls / RAG / embeddings
COST_SHORT_AI = "short-ai"      # short selected text, called on clicks

COST_ENV_PREFIX = {
    COST_TRANSLATE: "TRANSLATE",
    COST_ENHANCE: "ENHANCE",
    COST_DOC_AI: "DOC_AI",
    COST_SHORT_AI: "SHORT_AI",
}

# Every value can be overridden with RATE_LIMIT_<NAME>, e.g.
# RATE_LIMIT_TRANSLATE_GUEST="3/minute;10/hour;20/day".
#
#   *_GUEST            per guest session (sid); also per anonymous caller
#   *_MEMBER           per member (user id)
#   *_IP               all guests + anonymous callers of one verified IP
#   *_IP_UNVERIFIED    all guests + anonymous callers together, used while
#                      the client IP is not verified
#   *_SYSTEM           everyone together (members included), per class;
#                      "off" disables it
DEFAULT_LIMITS = {
    "TRANSLATE_GUEST": "3/minute;10/hour;20/day",
    "TRANSLATE_MEMBER": "5/minute;30/hour;60/day",
    "TRANSLATE_IP": "6/minute;30/hour;60/day",
    "TRANSLATE_IP_UNVERIFIED": "20/minute;150/hour;400/day",
    "TRANSLATE_SYSTEM": "30/minute;400/hour;1500/day",

    "ENHANCE_GUEST": "10/minute;60/hour;120/day",
    "ENHANCE_MEMBER": "20/minute;150/hour;300/day",
    "ENHANCE_IP": "20/minute;180/hour;360/day",
    "ENHANCE_IP_UNVERIFIED": "60/minute;600/hour;2000/day",
    "ENHANCE_SYSTEM": "off",

    "DOC_AI_GUEST": "15/minute;60/hour;150/day",
    "DOC_AI_MEMBER": "30/minute;200/hour;500/day",
    "DOC_AI_IP": "30/minute;180/hour;450/day",
    "DOC_AI_IP_UNVERIFIED": "90/minute;900/hour;3000/day",
    "DOC_AI_SYSTEM": "120/minute;2500/hour;15000/day",

    "SHORT_AI_GUEST": "30/minute;200/hour;500/day",
    "SHORT_AI_MEMBER": "60/minute;600/hour;1500/day",
    "SHORT_AI_IP": "60/minute;600/hour;1500/day",
    "SHORT_AI_IP_UNVERIFIED": "180/minute;3000/hour;10000/day",
    "SHORT_AI_SYSTEM": "300/minute;6000/hour;40000/day",

    # Requests that present an invalid/expired/revoked token (401). They
    # never touch the AI quotas but are limited here.
    "AUTH_FAILURE_IP": "30/minute;300/hour",
    "AUTH_FAILURE_IP_UNVERIFIED": "300/minute;3000/hour",

    "GUEST_ISSUE_IP": "10/minute;30/hour;100/day",
    "GUEST_ISSUE_IP_UNVERIFIED": "120/minute;2000/hour;10000/day",
    "GUEST_ISSUE_SYSTEM": "300/minute;5000/hour;20000/day",

    # Login: all attempts per IP, plus FAILED attempts per account. The
    # tight per-account limit is keyed by (account, IP), so an attacker
    # cannot lock a user out from another address; the account-wide one
    # is loose and only stops distributed guessing.
    "LOGIN_IP": "10/minute;50/hour",
    "LOGIN_IP_UNVERIFIED": "100/minute;2000/hour",
    "LOGIN_FAILED_ACCOUNT_IP": "5 per 15 minutes",
    "LOGIN_FAILED_ACCOUNT": "20/hour;50/day",

    "REGISTER_IP": "3/hour;10/day",
    "REGISTER_IP_UNVERIFIED": "30/hour;200/day",
    "CONTACT_IP": "3/hour;10/day",
    "CONTACT_IP_UNVERIFIED": "30/hour;200/day",
    "DICTIONARY_IP": "120/minute",
    "DICTIONARY_IP_UNVERIFIED": "1200/minute",

    # Member-only endpoints (per user).
    "MEMBER_GENERAL": "300/minute",
    "MEMBER_UPLOAD": "30/hour",
    "MEMBER_AVATAR": "10/hour",
    "MEMBER_PASSWORD": "5/hour",
}

_DISABLED_VALUES = {"off", "none", "disabled", "0"}
# Valid placeholder when a limit is disabled; the limit is also exempt.
_UNREACHABLE_LIMIT = "1000000000/day"

_KEY_SALT_LABEL = b"divane-rate-limit-key-v1"
_PROCESS_SALT = secrets.token_hex(32)


@functools.lru_cache(maxsize=256)
def _is_valid_limit(value):
    try:
        return bool(parse_many(value))
    except ValueError:
        return False


@functools.lru_cache(maxsize=64)
def _warn_invalid(name):
    print(
        f"[rate-limit] UYARI: RATE_LIMIT_{name} geçersiz; varsayılan kullanılıyor.",
        flush=True,
    )


def limit_disabled(name):
    raw = os.getenv(f"RATE_LIMIT_{name}")
    value = (raw if raw is not None else DEFAULT_LIMITS[name]).strip().lower()
    return value in _DISABLED_VALUES


def limit_value(name):
    """Limit string for RATE_LIMIT_<name>, read per request (env override)."""
    if limit_disabled(name):
        return _UNREACHABLE_LIMIT

    raw = os.getenv(f"RATE_LIMIT_{name}")

    if raw is not None and raw.strip():
        if _is_valid_limit(raw.strip()):
            return raw.strip()
        _warn_invalid(name)

    return DEFAULT_LIMITS[name]


def rate_limiting_enabled():
    value = os.getenv("RATE_LIMIT_ENABLED", "true")
    return value.strip().lower() not in {"0", "false", "no", "off"}


def storage_uri():
    return (os.getenv("RATE_LIMIT_STORAGE_URI") or DEFAULT_STORAGE_URI).strip()


def storage_scheme(uri):
    """Scheme only: the URI may contain credentials and is never logged."""
    return uri.split("://", 1)[0].lower() if "://" in uri else "invalid"


def build_limiter(app, key_func, uri=None):
    """
    Limiter bound to app. memory:// by default; redis:// falls back to
    per-worker memory with the same limits if Redis is unreachable.
    """
    uri = uri or storage_uri()

    limiter = Limiter(
        key_func=key_func,
        app=app,
        storage_uri=uri,
        strategy="moving-window",
        key_prefix="divane",
        headers_enabled=False,
        in_memory_fallback_enabled=True,
        # Last resort only: if even the memory fallback fails, serve the
        # request instead of returning 500 (logged by Flask-Limiter).
        swallow_errors=True,
    )
    limiter.enabled = rate_limiting_enabled()
    return limiter


def key_salt():
    """
    Salt for hashed limit keys, stable across workers when a secret is
    configured (needed for a shared Redis), else random per process.
    """
    explicit = os.getenv("RATE_LIMIT_KEY_SALT")
    if explicit:
        return explicit.encode("utf-8")

    member_secret = os.getenv("JWT_SECRET_KEY")
    # A placeholder key would make hashed IPv4 addresses easy to reverse.
    if secret_usable(member_secret):
        return hmac.new(
            member_secret.encode("utf-8"), _KEY_SALT_LABEL, hashlib.sha256
        ).digest()

    return _PROCESS_SALT.encode("utf-8")


def hash_identifier(value):
    """Keyed hash so raw IPs / e-mails never appear in limit keys or logs."""
    return hmac.new(
        key_salt(), str(value).encode("utf-8"), hashlib.sha256
    ).hexdigest()[:32]


def parse_trusted_proxy_count(raw):
    """
    (count, verified). Unset or invalid -> (None, False): the client IP is
    unverified and no forwarding header is trusted.
    """
    if raw is None or not str(raw).strip():
        return None, False

    try:
        count = int(str(raw).strip())
    except ValueError:
        return None, False

    if count < 0 or count > MAX_TRUSTED_PROXY_COUNT:
        return None, False

    return count, True


def configure_trusted_proxy(app, raw):
    """Apply ProxyFix only for an explicit, valid TRUSTED_PROXY_COUNT."""
    count, verified = parse_trusted_proxy_count(raw)

    if verified and count > 0:
        # Only X-Forwarded-For; host/proto/port/prefix are not used.
        app.wsgi_app = ProxyFix(
            app.wsgi_app, x_for=count, x_proto=0, x_host=0, x_port=0, x_prefix=0
        )

    return count, verified


# --- Proxy header probe ---------------------------------------------------

_PROBE_HEADERS = (
    ("Forwarded", "forwarded"),
    ("X-Real-IP", "x-real-ip"),
    ("CF-Connecting-IP", "cf-connecting-ip"),
    ("True-Client-IP", "true-client-ip"),
)


def _address_class(value):
    try:
        address = ipaddress.ip_address(value.strip())
    except ValueError:
        return "invalid"

    if address.is_loopback:
        return "loopback"
    if address.is_private:
        return "private"
    return "public"


def describe_proxy_headers(remote_addr, headers, expected_ip=None):
    """
    Shape of the forwarding headers, with NO raw addresses or header
    values: entry count, address class per position (counted from the
    right) and, if PROXY_PROBE_EXPECTED_IP is set, which position equals
    it. Used once to decide TRUSTED_PROXY_COUNT.
    """
    forwarded_for = headers.get("X-Forwarded-For", "")
    entries = [entry.strip() for entry in forwarded_for.split(",") if entry.strip()]

    positions = []
    match_position = None
    for position, entry in enumerate(reversed(entries), start=1):
        item = f"{position}:{_address_class(entry)}"
        if expected_ip and entry == expected_ip.strip():
            item += ":expected"
            if match_position is None:
                match_position = position
        positions.append(item)

    present = [label for name, label in _PROBE_HEADERS if headers.get(name)]

    summary = (
        f"remote={_address_class(remote_addr or '')} "
        f"xff_count={len(entries)} "
        f"xff_from_right=[{', '.join(positions)}] "
        f"other_headers=[{', '.join(present)}]"
    )
    if expected_ip:
        summary += (
            f" suggested_TRUSTED_PROXY_COUNT={match_position}"
            if match_position
            else " expected_ip_not_found"
        )
    return summary


class ProxyHeaderProbe:
    """Logs describe_proxy_headers() for the first `limit` requests."""

    def __init__(self, limit=20):
        self.limit = limit
        self.count = 0
        self._lock = threading.Lock()

    def should_log(self):
        with self._lock:
            if self.count >= self.limit:
                return False
            self.count += 1
            return True


def proxy_probe_enabled():
    value = os.getenv("PROXY_HEADER_PROBE", "false")
    return value.strip().lower() in {"1", "true", "yes", "on"}


# --- Pre-execution quota reservation ---------------------------------------

class QuotaUnavailableError(RuntimeError):
    """Neither the configured storage nor the memory fallback could be used."""


class QuotaGuard:
    """
    Reserve several quotas at once BEFORE an expensive operation starts.

    reserve() first checks every limit (test) and only then counts them
    (hit), in order: per principal, per IP, system-wide. A request that
    is over any limit therefore consumes nothing, and it is counted before
    the work starts, so concurrent requests cannot all slip through.

    Atomicity: test + hit run under one lock per worker. With memory://
    (one counter set per worker) the reservation is fully atomic: no
    over-admission and no partial consumption. With a shared Redis every
    single counter is still updated atomically (moving-window Lua script),
    so no quota is ever exceeded; but between "test" and "hit" another
    worker may take the last slot. The request is then rejected and the
    quotas earlier in the order (principal, then IP) keep the unit they
    already counted; at most one unit per concurrent racing request.

    Storage errors: the guard switches to its own in-memory counters (per
    worker, starting empty) and retries the configured storage after
    retry_interval seconds, doubling up to max_retry_interval. Only if the
    memory fallback fails as well does reserve() raise
    QuotaUnavailableError; callers of expensive operations then refuse
    the request (fail closed).
    """

    def __init__(
        self,
        primary_provider,
        key_prefix="divane",
        retry_interval=30.0,
        max_retry_interval=300.0,
        clock=time.monotonic,
    ):
        self._primary_provider = primary_provider
        self._key_prefix = key_prefix
        self._fallback_storage = MemoryStorage()
        self._fallback = MovingWindowRateLimiter(self._fallback_storage)
        self._lock = threading.Lock()
        self._clock = clock
        self._base_retry_interval = retry_interval
        self._max_retry_interval = max_retry_interval
        self._retry_interval = retry_interval
        self._degraded = False
        self._next_primary_attempt = 0.0

    @property
    def degraded(self):
        return self._degraded

    def reset(self):
        """Clear the fallback counters and the degraded state (tests)."""
        with self._lock:
            self._fallback_storage.reset()
            self._degraded = False
            self._retry_interval = self._base_retry_interval
            self._next_primary_attempt = 0.0

    def reserve(self, requests):
        """
        requests: [(limit_string, key, scope), ...] in check order.
        Returns None when all were counted, else (index, retry_after) of
        the first exceeded quota.
        """
        prepared = [
            (parse_many(limit), (self._key_prefix, key, scope))
            for limit, key, scope in requests
        ]

        with self._lock:
            if not self._degraded or self._clock() >= self._next_primary_attempt:
                try:
                    result = self._reserve(self._primary_provider(), prepared)
                except Exception as error:
                    self._mark_degraded(error)
                else:
                    if self._degraded:
                        self._degraded = False
                        self._retry_interval = self._base_retry_interval
                        print(
                            "[rate-limit] Sayaç deposuna yeniden bağlanıldı.",
                            flush=True,
                        )
                    return result

            try:
                return self._reserve(self._fallback, prepared)
            except Exception as error:
                raise QuotaUnavailableError(type(error).__name__) from error

    def _mark_degraded(self, error):
        if not self._degraded:
            print(
                f"[rate-limit] UYARI: sayaç deposu kullanılamıyor "
                f"({type(error).__name__}); limitler worker belleğinde uygulanıyor.",
                flush=True,
            )
        else:
            self._retry_interval = min(self._retry_interval * 2, self._max_retry_interval)
        self._degraded = True
        self._next_primary_attempt = self._clock() + self._retry_interval

    @staticmethod
    def _retry_after(strategy, item, identifiers):
        reset_at, _ = strategy.get_window_stats(item, *identifiers)
        return max(1, math.ceil(reset_at - time.time()))

    def _reserve(self, strategy, prepared):
        for index, (items, identifiers) in enumerate(prepared):
            for item in items:
                if not strategy.test(item, *identifiers):
                    return index, self._retry_after(strategy, item, identifiers)

        for index, (items, identifiers) in enumerate(prepared):
            for item in items:
                if not strategy.hit(item, *identifiers):
                    # Only with shared storage: another worker took the
                    # last slot after our test (see class docstring).
                    return index, self._retry_after(strategy, item, identifiers)

        return None
