"""
Opt-in diagnostics for the image-enhancement pipeline.

By default nothing is written to disk and nothing is printed: intermediate
images of user documents never leave memory. Diagnostics are produced only
when explicitly enabled, either

  - for one call, in code:     with debug_run(enabled=True, base_dir=...):
                                   preprocess_image(...)
  - for a process, by setting:  IMAGE_ENHANCEMENT_DEBUG=1
                                (optional IMAGE_ENHANCEMENT_DEBUG_DIR=folder,
                                default data/processed/debug)

Each enabled run writes into its own new folder
(<base>/<YYYYmmdd-HHMMSS>-<random>/), file names carry a running number, and
files are created exclusively, so concurrent requests never overwrite each
other's files. The active run is held in a context variable: every thread
or task sees only its own run.

Diagnostic log lines (timings, region counts, scores) go through
debug_log() and are printed only for an enabled run. They contain numbers
and region coordinates, never pixel data or document text.
"""

from __future__ import annotations

import contextvars
import os
import re
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

import cv2
import numpy as np

ENV_ENABLE = "IMAGE_ENHANCEMENT_DEBUG"
ENV_DIR = "IMAGE_ENHANCEMENT_DEBUG_DIR"
DEFAULT_DIR = Path("data/processed/debug")

_TRUE_VALUES = {"1", "true", "yes", "on"}
_SAFE_NAME = re.compile(r"[^A-Za-z0-9_.-]+")


class DebugRun:
    """One enabled diagnostics run with its own output folder."""

    def __init__(self, base_dir: str | Path | None = None):
        base = Path(base_dir) if base_dir is not None else Path(os.environ.get(ENV_DIR) or DEFAULT_DIR)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        self.directory = base / f"{stamp}-{uuid.uuid4().hex[:12]}"
        self.directory.mkdir(parents=True, exist_ok=False)
        self.written: list[Path] = []
        self._counter = 0

    def save(self, name: str, image: np.ndarray) -> Path | None:
        self._counter += 1
        safe = _SAFE_NAME.sub("_", str(name)).strip("._") or "image"
        path = self.directory / f"{self._counter:03d}_{safe}.png"
        ok, data = cv2.imencode(".png", image)
        if not ok:
            return None
        # "xb": never overwrite an existing file.
        with open(path, "xb") as handle:
            handle.write(data.tobytes())
        self.written.append(path)
        return path


_current: contextvars.ContextVar[DebugRun | None] = contextvars.ContextVar(
    "image_enhancement_debug_run",
    default=None,
)


def enabled_by_environment() -> bool:
    return os.environ.get(ENV_ENABLE, "").strip().lower() in _TRUE_VALUES


def current_run() -> DebugRun | None:
    return _current.get()


@contextmanager
def debug_run(enabled: bool | None = None, base_dir: str | Path | None = None):
    """
    Activate diagnostics for the enclosed calls.

    enabled=None follows IMAGE_ENHANCEMENT_DEBUG. A run that is already
    active (e.g. the outer call of profile="auto") is reused, so nested
    pipeline calls write into the same folder. Yields the DebugRun or None.
    """
    active = _current.get()
    if active is not None:
        yield active
        return
    if enabled is None:
        enabled = enabled_by_environment()
    if not enabled:
        yield None
        return
    run = DebugRun(base_dir)
    token = _current.set(run)
    try:
        yield run
    finally:
        _current.reset(token)


def save_debug_image(name: str, image: np.ndarray) -> None:
    """Write an intermediate image, only inside an enabled run."""
    run = _current.get()
    if run is not None:
        run.save(name, image)


def debug_log(*args, **kwargs) -> None:
    """print() for diagnostics, only inside an enabled run."""
    if _current.get() is None:
        return
    kwargs.setdefault("flush", True)
    print(*args, **kwargs)
