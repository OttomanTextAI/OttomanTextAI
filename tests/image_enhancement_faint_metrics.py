"""Additional measurements on registered synthetic images, independent of Otsu."""
import cv2
import numpy as np

from image_enhancement_ink_metrics import aligned, fraction

LEVELS = (4, 8, 12, 16, 24, 32, 48, 64, 96, 128)


def signal_metrics(image, truth, transform):
    ink = truth["ink"]
    gray = aligned(image, ink.shape, transform).astype(np.float32)
    for name in ("ink", "faint", "dots", "marks", "links", "thin", "bleed", "fibres", "spots"):
        if truth[name].shape != ink.shape or truth[name].dtype != bool:
            raise ValueError(name)
    distance = cv2.distanceTransform((~ink).astype(np.uint8), cv2.DIST_L2, 3)
    paper = (distance > 4) & ~truth["bleed"] & ~truth["fibres"] & ~truth["spots"]
    support = cv2.blur(paper.astype(np.float32), (41, 41))
    valid = support > 0
    residual = cv2.blur(gray*paper, (41, 41))/np.maximum(support, 1e-6)-gray
    faint = truth["faint"] & valid
    clean = residual[paper]
    weak = residual[faint]
    out = {}
    for key in ("faint", "dots", "marks", "thin", "links", "bleed", "fibres", "spots"):
        region = truth[key] & valid
        if key in ("bleed", "fibres", "spots"):
            region &= ~ink
        out[key+"_signal"] = fraction(residual, region)
    out["cnr"] = out["dprime"] = None
    if clean.size and weak.size:
        diff = float(weak.mean()-clean.mean())
        out["cnr"] = diff/max(1., float(clean.std()))
        out["dprime"] = diff/max(1., float(np.sqrt((clean.var()+weak.var())/2)))
    # Per reference link: can a dark run traverse the full annotated span?
    links = [residual[y, x+12:x+60] for (x, y), _ in truth["joins"]
             if truth["links"][:, x+12][y-10:y+11].sum() <= 3 and valid[y, x+12:x+60].all()]
    out["continuity"] = float(np.mean([np.all(a >= 12) for a in links])) if links else None
    curves = []
    for threshold in LEVELS:
        pred = (residual >= threshold) & valid
        pool = pred & (~ink | faint)
        curves.append(dict(level=threshold, recall=fraction(pred, faint),
                           precision=fraction(faint, pool) if weak.size else None,
                           ink_recall=fraction(pred, ink & valid), ink_precision=fraction(ink, pred)))
    out["recall_mean"] = float(np.mean([r["recall"] for r in curves])) if weak.size else None
    return out, curves
