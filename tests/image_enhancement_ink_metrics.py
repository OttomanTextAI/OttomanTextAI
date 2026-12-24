"""Independent preservation diagnostics for aligned synthetic pages."""
import cv2
import numpy as np

from image_enhancement_manuscript import REGIONS
from image_enhancement_quality import output_ink
from image_enhancement_combinations import page_metrics


def grey(a):
    if a.dtype != np.uint8 or not (a.ndim == 2 or (a.ndim == 3 and a.shape[2] == 3)):
        raise ValueError("expected uint8 grey or BGR")
    return a if a.ndim == 2 else cv2.cvtColor(a, cv2.COLOR_BGR2GRAY)


def aligned(image, shape, transform):
    """Only known identity geometry. Refuse even same-sized warps."""
    if image.shape[:2] != shape or not np.array_equal(transform, np.eye(3)):
        raise ValueError("register output and masks before evaluation")
    return grey(image)


def fidelity(image, reference, transform):
    """Aligned, same-modality pairs only. Standard 11x11 Gaussian local SSIM."""
    if image.shape != reference.shape:
        raise ValueError("reference modality or geometry differs")
    a = aligned(image, reference.shape[:2], transform).astype(np.float32)
    b = grey(reference).astype(np.float32)
    mse = float(np.mean((a-b)**2))

    def blur(x):
        return cv2.GaussianBlur(x, (11, 11), 1.5)

    u, v = blur(a), blur(b)
    c, d = 2.55**2, 7.65**2
    similarity = ((2*u*v+c)*(2*(blur(a*b)-u*v)+d) /
                  ((u*u+v*v+c)*(blur(a*a)-u*u+blur(b*b)-v*v+d)))
    return dict(psnr=float(10*np.log10(255**2/mse)) if mse else float("inf"),
                ssim=float(similarity.mean()))


def fraction(values, mask):
    return float(values[mask].mean()) if mask.any() else None


def objects(mask, predicted, stats, dot):
    """One-to-one component matching by majority overlap of each reference."""
    n, labels, boxes, _ = cv2.connectedComponentsWithStats(mask.astype(np.uint8))
    w, h, size = stats[:, 2:].T
    if dot:
        candidates = (w <= 10) & (h <= 10) & (size >= 4)
    else:
        candidates = (w >= 11) & (w <= 26) & (h <= 18) & (size >= 8)
    candidates[0] = False
    hits = set()
    for i, (x, y, w, h, area) in enumerate(boxes[1:], 1):
        region = np.s_[y:y+h, x:x+w]
        ids, counts = np.unique(predicted[region][labels[region] == i], return_counts=True)
        for label, count in zip(ids, counts):
            if candidates[label] and count*2 > area:
                hits.add(int(label))
    count = int(candidates.sum())
    return (len(hits)/(n-1) if n > 1 else None,
            len(hits)/count if count else None)


def pair_rate(labels, pairs, expected):
    # Small anchor discs tolerate a one-pixel displacement of the pen.
    def ids(point):
        x, y = point
        return set(labels[y-1:y+2, x-1:x+2].flat) - {0}

    errors = [bool(ids(a) & ids(b)) != expected for a, b in pairs]
    return float(np.mean(errors)) if errors else None


def width_error(pred, body):
    # Absolute diameter error at centres of reference pen ridges.
    def distance(a):
        return cv2.distanceTransform(np.pad(a.astype(np.uint8), 1), cv2.DIST_L2, 5)[1:-1, 1:-1]

    ref = distance(body)
    ridge = body & (ref == cv2.dilate(ref, np.ones((3, 3), np.uint8)))
    return fraction(2*np.abs(distance(pred)-ref), ridge)


def measure(image, t, transform, prediction=None):
    ink = t["ink"]
    if ink.ndim != 2 or not ink.any() or ink.all():
        raise ValueError("invalid ink truth")
    g = aligned(image, ink.shape, transform)
    for key in ["ink", *REGIONS]:
        a = t[key]
        if a.dtype != bool or a.shape != ink.shape:
            raise ValueError("invalid mask " + key)
        if key not in ("bleed", "spots", "fibres") and (a & ~ink).any():
            raise ValueError("mask outside ink " + key)
    if not np.array_equal(ink, t["body"] | t["dots"] | t["marks"]):
        raise ValueError("inconsistent masks")
    pred = output_ink(g, ink.shape) if prediction is None else prediction
    if pred.dtype != bool or pred.shape != ink.shape:
        raise ValueError("invalid prediction")
    _, labels, stats, _ = cv2.connectedComponentsWithStats(pred.astype(np.uint8))
    dot, precision = objects(t["dots"], labels, stats, True)
    marks, _ = objects(t["marks"], labels, stats, False)
    old = page_metrics(pred, dict(ink=ink, text=t["body"], dots=t["centers"], faint=t["faint"]))
    result = dict(f1=old["f1"], historical_score=old["score"], ink_recall=fraction(pred, ink),
                  dot_recall=dot, dot_precision=precision, diacritic_recall=marks,
                  dot_pixels=fraction(pred, t["dots"]), mark_pixels=fraction(pred, t["marks"]),
                  faint_recall=fraction(pred, t["faint"]), thin_recall=fraction(pred, t["thin"]),
                  width_error_px=width_error(pred, t["body"]),
                  broken=pair_rate(labels, t["joins"], True),
                  false_connection=pair_rate(labels, t["gaps"], False),
                  fragmentation=old["split"],
                  false_ink=fraction(pred, ~ink), leakage=fraction(pred, t["bleed"] & ~ink),
                  thick_fill=fraction(pred, t["thick"]), kashida=fraction(pred, t["kashida"]))
    # Continuous diagnostics independent of Otsu.
    dist = cv2.distanceTransform((~ink).astype(np.uint8), cv2.DIST_L2, 3)
    paper = (dist > 4) & ~t["bleed"] & ~t["spots"] & ~t["fibres"]
    weights = paper.astype(np.float32)
    count = cv2.blur(weights, (41, 41))
    bg = cv2.blur(g * weights, (41, 41)) / np.maximum(count, 1e-6)
    contrast = (bg - g)/255
    result.update(contrast=fraction(contrast, ink & (count > 0)),
                  faint_contrast=fraction(contrast, t["faint"] & (count > 0)),
                  background_sd=float(bg[paper].std()/255) if paper.any() else None,
                  halo=fraction(np.abs(contrast), (dist > 0) & (dist <= 3) & (count > 0)))
    return result
