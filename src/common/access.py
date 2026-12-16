"""
Member and guest access tokens.

Members keep the existing login JWT (HS256, signed with JWT_SECRET_KEY,
claims user_id / jti / exp, no "kid" header).

Guests get a short-lived, stateless JWT from POST /api/auth/guest:

    header  {"alg": "HS256", "typ": "JWT", "kid": "guest-v1"}
    claims  {"typ": "guest", "sid": <128-bit hex>, "iat", "exp",
             "aud": "divane-api", "iss": "divane-backend"}

Guest tokens are signed with a key that is never the member key, so a
guest token cannot pass member verification and a member token cannot
be turned into a guest token. Routing between the two is decided only by
the "kid" header: no kid -> member, "guest-v1" -> guest, anything else
-> rejected. A token that fails member verification is never retried as
a guest token.

This module holds no Flask or database state, so it can be tested alone.
"""

import hashlib
import hmac
import re
import secrets
import time

import jwt

JWT_ALGORITHM = "HS256"

GUEST_TOKEN_KID = "guest-v1"
GUEST_TOKEN_TYPE = "guest"
GUEST_TOKEN_AUDIENCE = "divane-api"
GUEST_TOKEN_ISSUER = "divane-backend"
GUEST_TOKEN_TTL_SECONDS = 6 * 60 * 60

_GUEST_KEY_DERIVATION_LABEL = b"divane-guest-token-v1"
_GUEST_SID = re.compile(r"[0-9a-f]{32}")

MEMBER_REQUIRED_CLAIMS = ("exp", "jti", "user_id")
GUEST_REQUIRED_CLAIMS = ("exp", "iat", "sid", "typ", "aud", "iss")

KIND_MEMBER = "member"
KIND_GUEST = "guest"


# --- Signing-key validation ----------------------------------------------
# HS256 keys should carry at least 256 bits; 32 random bytes encoded as
# text are longer than 32 characters, so 32 is a floor, not a target.
MIN_SECRET_LENGTH = 32

_PLACEHOLDER_SECRETS = {
    "secret", "secretkey", "secret_key", "secret-key", "mysecret", "my-secret",
    "supersecret", "super-secret", "changeme", "change-me", "change_me",
    "changethis", "change-this", "replaceme", "replace-me", "password",
    "jwt", "jwtsecret", "jwt_secret", "jwt-secret", "jwt_secret_key",
    "jwt-secret-key", "your-secret-key", "your_secret_key", "yoursecretkey",
    "your-jwt-secret", "default", "dev", "development", "test", "testing",
    "example", "sample", "none", "null", "todo", "xxx", "123456", "12345678",
    "1234567890", "qwerty", "admin",
}

# Problems that make a key unusable: tokens signed with it are forgeable,
# so verification fails closed. "short" and "surrounding_whitespace" are
# only warned about, so that existing member sessions are not broken.
FATAL_SECRET_PROBLEMS = {"missing", "placeholder", "low_variety"}


def secret_problems(value):
    """Problem codes for a signing key (never the key itself)."""
    if value is None or not str(value).strip():
        return ["missing"]

    problems = []
    stripped = value.strip()
    normalized = stripped.lower()

    if (
        normalized in _PLACEHOLDER_SECRETS
        or normalized.startswith(("<", "your", "change", "replace"))
        or "example" in normalized
    ):
        problems.append("placeholder")
    if len(set(stripped)) < 8:
        problems.append("low_variety")
    if len(value.encode("utf-8")) < MIN_SECRET_LENGTH:
        problems.append("short")
    if value != stripped:
        problems.append("surrounding_whitespace")

    return problems


def secret_usable(value):
    return not (set(secret_problems(value)) & FATAL_SECRET_PROBLEMS)


class AccessTokenError(Exception):
    """A token was rejected. `code` is safe to return to the client."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


def guest_signing_key(member_secret, guest_secret=None):
    """
    Key used to sign guest tokens, or None if no key can be formed.

    GUEST_TOKEN_SECRET is used when set, strong (no problem at all) and
    different from the member secret; otherwise the key is derived from
    JWT_SECRET_KEY with HMAC, which is never equal to the member key
    itself. An unusable member secret yields no key.
    """
    if (
        guest_secret
        and guest_secret != member_secret
        and not secret_problems(guest_secret)
    ):
        return guest_secret

    if not secret_usable(member_secret):
        return None

    return hmac.new(
        member_secret.encode("utf-8"),
        _GUEST_KEY_DERIVATION_LABEL,
        hashlib.sha256,
    ).hexdigest()


def token_kind(token):
    """
    "member" or "guest", decided from the unverified header only.
    Anything malformed, not HS256 or with an unknown kid is rejected.
    """
    if not isinstance(token, str) or not token:
        raise AccessTokenError("token_invalid")

    try:
        header = jwt.get_unverified_header(token)
    except jwt.InvalidTokenError:
        raise AccessTokenError("token_invalid")

    if header.get("alg") != JWT_ALGORITHM:
        raise AccessTokenError("token_invalid")

    if "kid" not in header:
        return KIND_MEMBER

    if header["kid"] == GUEST_TOKEN_KID:
        return KIND_GUEST

    raise AccessTokenError("token_invalid")


def decode_member_token(token, member_secret):
    """Verified member claims; raises AccessTokenError."""
    if not secret_usable(member_secret):
        # Misconfiguration, not the client's fault: fail closed (503).
        raise AccessTokenError("auth_unavailable")

    if token_kind(token) != KIND_MEMBER:
        raise AccessTokenError("member_token_invalid")

    try:
        payload = jwt.decode(
            token,
            member_secret,
            algorithms=[JWT_ALGORITHM],
            options={"require": list(MEMBER_REQUIRED_CLAIMS)},
        )
    except jwt.ExpiredSignatureError:
        raise AccessTokenError("member_token_expired")
    except jwt.InvalidTokenError:
        raise AccessTokenError("member_token_invalid")

    user_id = payload.get("user_id")
    jti = payload.get("jti")

    if (
        not isinstance(user_id, int)
        or isinstance(user_id, bool)
        or not isinstance(jti, str)
        or not jti
        or "sid" in payload
        or "typ" in payload
    ):
        raise AccessTokenError("member_token_invalid")

    return payload


def issue_guest_token(signing_key, now=None, ttl_seconds=GUEST_TOKEN_TTL_SECONDS):
    """(token, sid, exp) for a new anonymous guest session."""
    if not signing_key:
        raise AccessTokenError("guest_tokens_unavailable")

    issued_at = int(time.time() if now is None else now)
    expires_at = issued_at + int(ttl_seconds)
    sid = secrets.token_hex(16)

    token = jwt.encode(
        {
            "typ": GUEST_TOKEN_TYPE,
            "sid": sid,
            "iat": issued_at,
            "exp": expires_at,
            "aud": GUEST_TOKEN_AUDIENCE,
            "iss": GUEST_TOKEN_ISSUER,
        },
        signing_key,
        algorithm=JWT_ALGORITHM,
        headers={"kid": GUEST_TOKEN_KID},
    )

    return token, sid, expires_at


def decode_guest_token(token, signing_key):
    """Verified guest claims; raises AccessTokenError."""
    if token_kind(token) != KIND_GUEST or not signing_key:
        raise AccessTokenError("guest_token_invalid")

    try:
        payload = jwt.decode(
            token,
            signing_key,
            algorithms=[JWT_ALGORITHM],
            audience=GUEST_TOKEN_AUDIENCE,
            issuer=GUEST_TOKEN_ISSUER,
            options={"require": list(GUEST_REQUIRED_CLAIMS)},
        )
    except jwt.ExpiredSignatureError:
        raise AccessTokenError("guest_token_expired")
    except jwt.InvalidTokenError:
        raise AccessTokenError("guest_token_invalid")

    sid = payload.get("sid")
    issued_at = payload.get("iat")
    expires_at = payload.get("exp")

    if (
        payload.get("typ") != GUEST_TOKEN_TYPE
        or not isinstance(sid, str)
        or not _GUEST_SID.fullmatch(sid)
        or "user_id" in payload
        or not isinstance(issued_at, int)
        or not isinstance(expires_at, int)
        # A token can never live longer than the guest TTL, even if a
        # leaked key were used to mint one with a far-away exp.
        or expires_at - issued_at > GUEST_TOKEN_TTL_SECONDS
    ):
        raise AccessTokenError("guest_token_invalid")

    return payload
