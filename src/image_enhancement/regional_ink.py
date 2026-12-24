"""Registered source measurements. Scores are heuristics, not probabilities."""
import cv2
import numpy as np

from .ink_threshold import windows, _surface, _trusted
from .faint_ink import _ellipse

KEYS = ("multi", "trust", "E1", "E2", "E3", "E4", "E5", "E6",
        "regional", "bleed", "uncertain", "depth", "sharp")


def grow(seed, allowed, steps):
    result = (seed & allowed).astype(np.uint8)
    for _ in range(steps):
        result = cv2.dilate(result, None)
        result &= allowed
    return result.astype(bool)


def _unit(x):
    return np.clip(x, 0, 1)


def _region(src, x, confidence, sizes, margin):
    r = sizes[0]//2
    surface = _surface(x, sizes, margin)
    m = x < surface
    t = x < _trusted(x, surface, confidence, sizes)
    candidate = m | t
    gray = cv2.cvtColor(src, cv2.COLOR_BGR2GRAY) if src.ndim == 3 else src
    d = cv2.morphologyEx(gray, cv2.MORPH_BLACKHAT, _ellipse(2*r)).astype(np.float32)
    peak = cv2.dilate(d, _ellipse(r))
    fraction = d/(peak+1)
    # A compact steep step differs from a broad penumbra of equal depth.
    fine = cv2.morphologyEx(gray, cv2.MORPH_GRADIENT, _ellipse(1))
    coarse = cv2.morphologyEx(gray, cv2.MORPH_GRADIENT, _ellipse(3))
    sharp = cv2.dilate(fine, _ellipse(r)).astype(np.float32)/(cv2.dilate(coarse, _ellipse(r))+1.)
    rough = cv2.blur(cv2.absdiff(gray, cv2.medianBlur(gray, 3)), (9,9))
    colour = 0
    if src.ndim == 3:
        b,g,red = cv2.split(src)
        chroma = cv2.max(b, cv2.max(g, red))-cv2.min(b, cv2.min(g, red))
        colour = _unit(cv2.absdiff(chroma, cv2.blur(chroma, (15,15))).astype(np.float32)/55)
    edge = _unit((sharp-.35)/.5)
    risk = (1-edge)*_unit((90-peak)/40)
    strength = _unit((d-28)/65)
    score = _unit(.55*strength + .32*edge + .30*fraction + .17*colour
                  + .22*(confidence/np.float32(255)) - .27*risk - .16*_unit(rough/8))
    support = d >= 6
    core = t & support & ((d >= 60) | (confidence >= 100))
    anchor = grow(t, m, 2) | t
    weighted = support & (core | (candidate & (score >= .5)))
    # Opposing samples along a stroke, plus independent compact peaks.
    aligned = np.zeros_like(d)
    for axis in (np.eye(3), np.fliplr(np.eye(3)), np.ones((1,3)), np.ones((3,1))):
        cv2.max(aligned, cv2.erode(d, axis.astype(np.uint8),
                                   borderValue=0), dst=aligned)
    line = aligned >= .65*d
    compact = (fraction > .78) & (edge > .68) & (rough < 5)
    marks = compact & (cv2.blur((d >= 8).astype(np.float32), (11,11)) < .58)
    valid = support & candidate
    interior = valid & (fraction > .49) & ((peak > 86) | (edge > .7))
    reconstructed = grow(core | (weighted & compact), interior, min(r, 8))
    structure = weighted | reconstructed | (valid & (marks | (line & (score > .41))))
    certain = valid & (core | marks | reconstructed | (score >= .56))
    uncertain = valid & ~certain & ((score >= .22) | structure | t)
    # Binary fallback only retains uncertain pixels corroborated by both methods.
    conservative = certain | (uncertain & t & m & (fraction > .52))
    return (m,t,m&t,candidate,anchor,weighted,structure,conservative,
            score,risk,uncertain,d,sharp)


def fuse(gray, source, confidence, *, method="E6", margin=24., rows=80, diagnostics=False,
         uncertainty=False):
    if (gray.ndim != 2 or source.shape not in (gray.shape, (*gray.shape,3))
            or confidence.shape != gray.shape or not gray.size
            or any(a.dtype != np.uint8 for a in (gray, source, confidence))):
        raise ValueError("registered uint8 images required")
    if method not in ("E4","E5","E6") or isinstance(margin,bool) or not 8 <= margin <= 96 or rows < 1:
        raise ValueError("invalid fusion parameters")
    sizes = windows(gray)
    pad = sizes[-1]//2 + 12
    outputs = {k: np.empty_like(gray) for k in (KEYS if diagnostics else (method,))}
    if uncertainty and not diagnostics:
        outputs["uncertain"] = np.empty_like(gray)
    for y in range(0,len(gray),rows):
        start = max(0,y-pad)
        sl = slice(start,y+rows+pad)
        band = slice(y-start,y-start+rows)
        parts = _region(source[sl],gray[sl],confidence[sl],sizes,margin)
        for k, arr in zip(KEYS,parts):
            if k in outputs:
                v = arr[band]
                if k in KEYS[:8]:
                    v = (~v)*np.uint8(255)
                elif k != "depth":
                    v = np.rint(v*255)
                outputs[k][y:y+rows] = v
        del parts
    return outputs
