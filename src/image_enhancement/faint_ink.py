"""Local dark-stroke evidence on uint8 gray. No segmentation or annotation input."""
import cv2
import numpy as np

from .background_estimation import estimate_max_stroke_width
from .paper_background import gradient_magnitude, to_working_size
from .utils import validate_image


def _unit(x):
    return np.clip(x, 0, 1)


def evidence(x, radius, guard):
    """Complementary narrow and broad black hats, ridge support and sharpness."""
    def hat(r):
        size = (2*r+1,)*2
        return cv2.morphologyEx(x, cv2.MORPH_BLACKHAT,
                                cv2.getStructuringElement(cv2.MORPH_ELLIPSE, size))

    narrow = hat(radius)
    depth = np.maximum(narrow, hat(2*radius))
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
        chroma = source.max(axis=2)-source.min(axis=2)
        colour = _unit((cv2.absdiff(chroma, cv2.blur(chroma, (15, 15))).astype(np.float32)-8)/24)
    else:
        raw, colour = source, 0
    values = raw.astype(np.float32)
    size = (4*radius+1,)*2
    d = cv2.morphologyEx(values, cv2.MORPH_BLACKHAT, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, size))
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
    for y in range(0, len(gray), 96):
        start = max(0, y-pad)
        x = gray[start:y+96+pad].astype(np.float32)
        depth, confidence = evidence(x, radius, guard)
        if guard:
            original = gray if source is None else source
            confidence *= _source_support(original[start:y+96+pad], radius)
        band = slice(y-start, y-start+96)
        change = np.minimum(gain*confidence[band]*depth[band], 76)
        output[y:y+96] = np.rint(x[band]-np.minimum(change, np.maximum(x[band]-1, 0))).astype(np.uint8)
        if weights is not None:
            weights[y:y+96] = np.rint(255*confidence[band])
    return output, weights
