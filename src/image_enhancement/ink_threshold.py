"""Three-scale local paper estimation. No gap filling or label inputs."""
import cv2
import numpy as np

from .background_estimation import estimate_max_stroke_width
from .paper_background import to_working_size
from .threshold_local import _local_mean_std
from .utils import validate_image


def windows(gray):
    small, scale = to_working_size(gray, 640)
    width = estimate_max_stroke_width(small, percentile=90) / scale
    radius = int(np.clip(round(width), 4, 16))
    return (2*radius+1, 4*radius+1, 8*radius+1)


def _surface(tile, sizes, margin):
    # Recover paper level in mixed windows, avoiding a hard union of masks.
    total = np.zeros(tile.shape, np.float32)
    weights = np.zeros_like(total)
    for i, size in enumerate(sizes):
        mean, sd = _local_mean_std(tile, size)
        residual = mean - tile
        paper = np.minimum(255, mean + np.minimum(.55*sd, 36))
        # Favour fine contrast, except inside wide dark strokes. Limit
        # influence of distant ink in high-variance coarse neighbourhoods.
        weight = (.25 + np.clip(residual/(sd+4), 0, 2))/(1 + sd/60 + .25*i)
        total += weight * (paper - margin - .26*sd)
        weights += weight
    return total/weights


def binarize(gray, *, confidence=None, margin=24., rows=128, diagnostics=False):
    """Return black ink on white, window sizes and optional decision surface."""
    validate_image(gray)
    if gray.dtype != np.uint8 or gray.ndim != 2:
        raise ValueError("expected gray uint8")
    if confidence is not None and (confidence.shape != gray.shape or confidence.dtype != np.uint8):
        raise ValueError("invalid confidence geometry or dtype")
    if isinstance(margin, bool) or not 8 <= margin <= 96 or rows < 1:
        raise ValueError("invalid margin or strip height")
    sizes = windows(gray)
    pad = sizes[-1]//2 + 2
    result = np.empty_like(gray)
    surface = np.empty_like(gray) if diagnostics else None
    for y in range(0, len(gray), rows):
        start = max(0, y-pad)
        sl = slice(start, y+rows+pad)
        band = slice(y-start, y-start+rows)
        tile = gray[sl]
        level = _surface(tile, sizes, margin)
        if confidence is not None:
            # Strict core. Weak pixels need their own dark signal, even
            # beside an anchor. Detached marks can qualify independently.
            core = tile < level-48
            nearby = cv2.dilate(core.astype(np.uint8), np.ones((5, 5), np.uint8))
            evidence = confidence[sl]
            paired = evidence.copy()
            for radius in range(1, 5):
                ends = np.zeros((1, radius*2+1), np.uint8)
                ends[0, [0, -1]] = 1
                for kernel in (ends, ends.T):
                    cv2.max(paired, cv2.erode(evidence, kernel, borderValue=0), dst=paired)
            trust = paired.astype(np.float32)/255
            penalty = (1-trust)*(56-16*nearby.astype(np.float32))
            level += 10*trust - penalty
            # Even a supported gap needs local darkness.
            level = np.minimum(level, cv2.blur(tile, (sizes[-1],)*2).astype(np.float32)-5)
        result[y:y+rows] = cv2.compare(tile[band].astype(np.float32), level[band], cv2.CMP_GE)
        if diagnostics:
            surface[y:y+rows] = np.clip(np.ceil(level[band]), 0, 255)
    return result, sizes, surface
