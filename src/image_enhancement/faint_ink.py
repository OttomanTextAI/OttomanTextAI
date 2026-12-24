"""Local dark-stroke evidence on uint8 gray. No segmentation or annotation input."""
from functools import lru_cache

import cv2
import numpy as np

from .background_estimation import estimate_max_stroke_width
from .paper_background import gradient_magnitude, to_working_size
from .utils import validate_image


def _unit(x):
    return np.clip(x, 0, 1)


@lru_cache(maxsize=20)
def _ellipse(r):
    return cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2*r+1,)*2)


def evidence(x, radius, guard):
    """Complementary narrow and broad black hats, ridge support and sharpness."""
    def hat(r):
        return cv2.morphologyEx(x, cv2.MORPH_BLACKHAT, _ellipse(r)).astype(np.float32, copy=False)

    narrow = hat(radius)
    depth = np.maximum(narrow, hat(2*radius))
    x = x.astype(np.float32, copy=False)
    # Opposite neighbours support a line. Compact dots have 2D support.
    support = np.zeros_like(x)
    for kernel in (np.ones((1, 3), np.uint8), np.ones((3, 1), np.uint8),
                   np.eye(3, dtype=np.uint8), np.fliplr(np.eye(3, dtype=np.uint8))):
        np.maximum(support, cv2.erode(depth, kernel), out=support)
    continuity = _unit(np.maximum(support, cv2.blur(depth, (3, 3))*.8)/(depth+.01))
    confidence = continuity * _unit((depth-6)/14) * _unit((120-depth)/50)
    confidence *= _unit((x-65)/60)
    if guard:
        # Reuse the same Sobel measure as paper/bleed classification, but
        # discount uncertain strokes instead of deleting any components.
        edge = cv2.dilate(gradient_magnitude(x), np.ones((2*radius+1,)*2, np.uint8))
        sharp = _unit((edge/(depth+1)-.28)/.18)
        confidence *= sharp * _unit((narrow/(depth+1)-.15)/.60)
    return depth, confidence


def _source_support(source, radius):
    """Raw evidence before smoothing. Reject texture and soft reverse-side ink."""
    if source.ndim == 3:
        raw = cv2.cvtColor(source, cv2.COLOR_BGR2GRAY)
        b, g, r = cv2.split(source)
        chroma = cv2.max(cv2.max(b, g), r)-cv2.min(cv2.min(b, g), r)
        del b, g, r
        colour = _unit((cv2.absdiff(chroma, cv2.blur(chroma, (15, 15))).astype(np.float32)-8)/24)
    else:
        raw, colour = source, 0
    values = raw.astype(np.float32)
    d = cv2.morphologyEx(raw, cv2.MORPH_BLACKHAT, _ellipse(2*radius)).astype(np.float32)
    sharp = cv2.dilate(gradient_magnitude(values), np.ones((2*radius+1,)*2, np.uint8))
    rough = cv2.blur(cv2.absdiff(raw, cv2.medianBlur(raw, 3)).astype(np.float32), (15, 15))
    # A steep one-pixel transition somewhere along the stroke boundary
    # must also be steep relative to the strongest neighbouring residual.
    jump = np.maximum(np.abs(np.diff(values, axis=0, prepend=values[:1])),
                      np.abs(np.diff(values, axis=1, prepend=values[:, :1])))
    kernel = np.ones((2*radius+1,)*2, np.uint8)
    peak = cv2.dilate(d, kernel)
    step = cv2.dilate(jump, kernel)/(peak+1)
    support = _unit((sharp/(d+1)-.35)/.12) * _unit((d-19)/13)
    support *= _unit((step-.7)/.2)*_unit((d/(peak+1)-.55)/.35)
    support *= _unit((110-peak)/30)
    # Broad penumbrae are ambiguous even next to a sharp speck.
    ratio = d/(peak+1)
    soft = ((ratio > .12) & (ratio < .8)).astype(np.float32)
    support *= _unit((.20-cv2.blur(soft, (9, 9)))/.15)
    return support * _unit((4-rough)/3) * (1-.8*colour)


def recover(gray, *, gain=1.3, guard=True, confidence_map=False, source=None):
    """Return gray and optionally the confidence map. Gain is extra contrast."""
    validate_image(gray)
    if gray.ndim != 2 or gray.dtype != np.uint8:
        raise ValueError("expected grayscale uint8")
    if isinstance(gain, bool) or not 0 <= gain <= 2 or not isinstance(guard, bool):
        raise ValueError("invalid gain or guard")
    if source is not None and (source.dtype != np.uint8 or source.shape not in
                               (gray.shape, (*gray.shape, 3))):
        raise ValueError("expected registered gray or BGR source")
    small, scale = to_working_size(gray, 640)
    width = estimate_max_stroke_width(small, percentile=75)/scale
    radius = int(np.clip(round(width*.75), 3, 10))
    output = np.empty_like(gray)
    weights = np.empty_like(gray) if confidence_map else None
    pad = 5*radius+4
    rows = min(384, max(96, 600000 // gray.shape[1]))
    for y in range(0, len(gray), rows):
        start = max(0, y-pad)
        end = y+rows+pad
        band = slice(y-start, y-start+rows)
        x = gray[start:end]
        if guard:
            original = gray if source is None else source
            support = _source_support(original[start:end], radius)[band]
            if not support.any():
                output[y:y+rows] = x[band]
                if weights is not None:
                    weights[y:y+rows] = 0
                continue
        depth, confidence = evidence(x, radius, guard)
        if guard:
            confidence[band] *= support
        change = np.minimum(gain*confidence[band]*depth[band], 76)
        values = x[band].astype(np.float32)
        output[y:y+rows] = np.rint(values-np.minimum(change, np.maximum(values-1, 0)))
        if weights is not None:
            weights[y:y+rows] = np.rint(255*confidence[band])
    return output, weights
