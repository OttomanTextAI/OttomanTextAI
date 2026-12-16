"""
Shared test setup.

Rate limits are switched off for every test and their counters are
cleared, so request-heavy tests never interfere with each other. Tests
that check rate limiting turn the limiter back on explicitly (see the
`rate_limits_on` fixture in tests/test_rate_limits.py).
"""

import sys

import pytest


@pytest.fixture(autouse=True)
def _rate_limits_off_by_default(monkeypatch):
    backend = sys.modules.get("backend")
    limiter = getattr(backend, "limiter", None) if backend else None

    if limiter is None:
        yield
        return

    guard = getattr(backend, "quota_guard", None)

    monkeypatch.setattr(limiter, "enabled", False)
    limiter.reset()
    if guard is not None:
        guard.reset()
    yield
    limiter.reset()
    if guard is not None:
        guard.reset()
