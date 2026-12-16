"""Runs the frontend Node tests (tests/frontend): session auth and XSS (Y1)."""

import shutil
import subprocess
from pathlib import Path

import pytest

FRONTEND_DIR = Path(__file__).resolve().parent / "frontend"
FRONTEND_TESTS = FRONTEND_DIR / "fetch_auth.test.mjs"
XSS_TESTS = FRONTEND_DIR / "xss.test.mjs"


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js is not installed")
def test_frontend_session_auth():
    _run_node(FRONTEND_TESTS)


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js is not installed")
def test_frontend_xss():
    _run_node(XSS_TESTS)


def _run_node(path):
    result = subprocess.run(
        ["node", "--test", str(path)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
    )
    assert result.returncode == 0, result.stdout[-4000:] + result.stderr[-2000:]
