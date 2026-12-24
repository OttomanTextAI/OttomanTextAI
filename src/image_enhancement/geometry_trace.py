"""Request-local capture of the actual page warps, excluding estimator previews."""
from contextlib import contextmanager
from contextvars import ContextVar

import numpy as np


_current = ContextVar("page_transforms", default=None)


@contextmanager
def trace():
    matrix = np.eye(3)
    token = _current.set(matrix)
    try:
        yield matrix
    finally:
        _current.reset(token)


def record(matrix):
    current = _current.get()
    if current is not None:
        if matrix.shape==(2,3):
            matrix = np.vstack([matrix,[0,0,1]])
        current[:] = matrix @ current
