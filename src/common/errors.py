"""
Safe error reporting.

Exception messages, tracebacks' final line and service responses can
carry document text, user data, API keys, tokens or connection URLs.
Nothing here ever logs or returns them. What is kept for debugging:

    - an error id (also returned to the client, to match a report with
      the log line),
    - the operation name and the exception type,
    - the HTTP status of API errors, their code/type only when the value
      is in a known allowlist (anything else becomes "unrecognized"), and
      the request id only when it has a known id format (else omitted),
    - traceback frames as file:line:function, without the message.
"""

import os
import re
import secrets
import traceback

_ERROR_ID_ATTR = "_divane_error_id"
_SAFE_TOKEN = re.compile(r"[A-Za-z0-9_.:\-]{1,64}")
_MAX_FRAMES = 8

# Error codes / types that OpenAI-compatible APIs (incl. the relay) are
# known to return. A value not listed here is never logged or returned,
# because a free-form field could echo request content.
KNOWN_ERROR_CODES = frozenset({
    "invalid_api_key", "insufficient_quota", "rate_limit_exceeded",
    "model_not_found", "model_not_available", "context_length_exceeded",
    "content_policy_violation", "content_filter", "invalid_request_error",
    "invalid_value", "invalid_type", "missing_required_parameter",
    "unsupported_parameter", "unsupported_value", "invalid_image",
    "invalid_image_format", "image_parse_error", "string_above_max_length",
    "request_too_large", "server_error", "service_unavailable", "timeout",
    "overloaded", "bad_gateway", "unauthorized", "forbidden", "not_found",
    "quota_exceeded", "billing_hard_limit_reached", "account_deactivated",
})
KNOWN_ERROR_TYPES = frozenset({
    "invalid_request_error", "authentication_error", "permission_error",
    "not_found_error", "conflict_error", "unprocessable_entity_error",
    "rate_limit_error", "insufficient_quota", "tokens", "requests",
    "server_error", "internal_server_error", "api_error", "overloaded_error",
    "service_unavailable", "timeout_error", "bad_request_error",
})
UNRECOGNIZED = "unrecognized"

# Request ids as issued by OpenAI-style APIs (req_…), UUIDs, or hex ids.
_REQUEST_ID = re.compile(
    r"req_[A-Za-z0-9]{6,64}"
    r"|[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
    r"|[0-9a-f]{16,64}"
)


def safe_token(value):
    """Identifier-like strings / ints only (codes, ids); else None."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return str(value)
    if isinstance(value, str) and _SAFE_TOKEN.fullmatch(value):
        return value
    return None


def allowlisted(value, allowed):
    """Canonical allowlisted value, UNRECOGNIZED for anything else, None if absent."""
    if value is None or value == "":
        return None
    if isinstance(value, str) and value.strip().lower() in allowed:
        return value.strip().lower()
    return UNRECOGNIZED


def safe_request_id(value):
    """The request id only if it has a known id format; else None."""
    if isinstance(value, str) and _REQUEST_ID.fullmatch(value):
        return value
    return None


def safe_api_fields(error):
    """
    {"status", "code", "type", "request_id"} of an HTTP / API error with
    only safe values (see module docstring); absent fields are None.
    """
    status = getattr(error, "status_code", None)
    if status is None:
        status = getattr(getattr(error, "response", None), "status_code", None)
    if not (isinstance(status, int) and not isinstance(status, bool) and 100 <= status <= 599):
        status = None

    body = getattr(error, "body", None)
    details = body.get("error") if isinstance(body, dict) else None
    if not isinstance(details, dict):
        details = body if isinstance(body, dict) else {}

    code = details.get("code", getattr(error, "code", None))
    kind = details.get("type", getattr(error, "type", None))

    return {
        "status": status,
        "code": allowlisted(code, KNOWN_ERROR_CODES),
        "type": allowlisted(kind, KNOWN_ERROR_TYPES),
        "request_id": safe_request_id(getattr(error, "request_id", None)),
    }


def error_id(error):
    """Short random id, attached to the exception so log and reply match."""
    existing = getattr(error, _ERROR_ID_ATTR, None)
    if existing:
        return existing

    new_id = secrets.token_hex(6)
    try:
        setattr(error, _ERROR_ID_ATTR, new_id)
    except Exception:
        pass
    return new_id


def _api_fields(error):
    """Rendered safe API fields, e.g. ["status=429", "code=rate_limit_exceeded"]."""
    fields = safe_api_fields(error)
    labels = {"status": "status", "code": "code", "type": "api_type", "request_id": "request_id"}
    return [
        f"{labels[name]}={fields[name]}"
        for name in ("status", "code", "type", "request_id")
        if fields[name] is not None
    ]


def safe_error_summary(error):
    """'error_id=… type=… [status=… code=… request_id=…]', never the message."""
    parts = [f"error_id={error_id(error)}", f"type={type(error).__name__}"]
    parts.extend(_api_fields(error))
    return " ".join(parts)


def safe_traceback(error):
    """Frames only (file:line:function), innermost last; no message, no code."""
    frames = traceback.extract_tb(getattr(error, "__traceback__", None))
    rendered = [
        f"{os.path.basename(frame.filename)}:{frame.lineno}:{frame.name}"
        for frame in frames[-_MAX_FRAMES:]
    ]
    return "traceback=" + (" > ".join(rendered) if rendered else "none")


def safe_error_details(error):
    """
    Value for the existing "details" response field: the exception type,
    safe API fields and the error id. No free text from the exception.
    """
    parts = [type(error).__name__]
    parts.extend(_api_fields(error))
    parts.append(f"ref={error_id(error)}")
    return "; ".join(parts)


def log_error(operation, error, with_traceback=False):
    """One safe log line for a caught exception; returns the error id."""
    line = f"[{operation}] {safe_error_summary(error)}"
    if with_traceback:
        line += " " + safe_traceback(error)
    print(line, flush=True)
    return error_id(error)
