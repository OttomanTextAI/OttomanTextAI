"""
Side-by-side measurements of current and alternative algorithms.

Every function runs the full pipeline (profile printed-degraded unless
stated) on a synthetic probe with ground truth and returns plain numbers.
Alternatives are switched on with stage overrides only, so the default
pipeline is what "area" / "gaussian" measure. Used by
tests/test_image_enhancement_alternatives.py,
tests/test_image_enhancement_known_issues.py and
scripts/image_enhancement/compare_algorithms.py.

Results are cached; callers must not modify them.
"""

from __future__ import annotations

import contextlib
import io
import re
import time
from functools import lru_cache

import cv2
import numpy as np

import image_enhancement_fixtures as fixtures
from image_enhancement_quality import NO_GEOMETRY, output_ink
from src.image_enhancement.debug import perf_logging
from src.image_enhancement.preprocess import preprocess_image

PROFILE = "printed-degraded"

SPECKLE_METHODS = {
    "none": {"enabled": False},
    "area": {"method": "area"},                # v4, the default
    "contextual": {"method": "contextual"},
}

BACKGROUND_METHODS = {
    "none": {"enabled": False},                                          # reference: stage off
    "gaussian": {},                                                     # default: fixed 31 px blur
    "gaussian_adaptive": {"method": "gaussian", "adaptive_kernel": True},
    "morph_close": {"method": "morph_close"},
    "morph_close_adaptive": {"method": "morph_close", "adaptive_kernel": True},
    "median": {"method": "median"},
    "median_adaptive": {"method": "median", "adaptive_kernel": True},
}

_TIMING = re.compile(r"stage=(\w+) seconds=([0-9.]+)")


def _freeze(kwargs):
    return tuple(sorted(kwargs.items()))


def run_timed(image, overrides, profile=PROFILE):
    """Pipeline output, total seconds and per-stage seconds (from the performance log)."""
    buffer = io.StringIO()
    start = time.perf_counter()
    with perf_logging(True), contextlib.redirect_stdout(buffer):
        output = preprocess_image(image, profile=profile, stage_overrides=overrides)
    total = time.perf_counter() - start
    stages = {}
    for stage, seconds in _TIMING.findall(buffer.getvalue()):
        stages[stage] = stages.get(stage, 0.0) + float(seconds)
    return output, total, stages


def pixel_scores(prediction, truth):
    tp = float(np.logical_and(prediction, truth).sum())
    precision = tp / max(1.0, float(prediction.sum()))
    recall = tp / max(1.0, float(truth.sum()))
    f1 = 0.0 if precision + recall == 0 else 2 * precision * recall / (precision + recall)
    return {"precision": precision, "recall": recall, "f1": f1}


def ink_kept(prediction, truth, tolerance=1):
    """Share of ground-truth ink with output ink within `tolerance` pixels."""
    grown = cv2.dilate(prediction.astype(np.uint8), np.ones((2 * tolerance + 1,) * 2, np.uint8)) > 0
    return float(np.logical_and(grown, truth).sum() / max(1, truth.sum()))


def _present(ink, cx, cy, radius, extra=0):
    reach = int(np.ceil(radius)) + extra
    window = ink[max(0, cy - reach):cy + reach + 1, max(0, cx - reach):cx + reach + 1]
    return bool(window.any())


def split_rate(prediction, truth, min_area=20):
    """
    Share of ground-truth components (letters/words of at least min_area
    pixels) whose ink is split over more than one output component:
    0.0 = character connections kept.
    """
    count, truth_labels = cv2.connectedComponents(truth.astype(np.uint8), connectivity=8)
    _, predicted_labels = cv2.connectedComponents(prediction.astype(np.uint8), connectivity=8)
    areas = np.bincount(truth_labels.ravel(), minlength=count)
    both = (truth_labels > 0) & (predicted_labels > 0)
    pairs = np.unique(np.stack([truth_labels[both], predicted_labels[both]], axis=1), axis=0)
    parts = np.bincount(pairs[:, 0], minlength=count) if pairs.size else np.zeros(count, int)
    considered = np.flatnonzero(areas >= min_area)
    considered = considered[considered > 0]
    return float(np.mean(parts[considered] > 1)) if considered.size else 0.0


# --- dots, harakat and noise --------------------------------------------------------

@lru_cache(maxsize=None)
def _speckle_probe(frozen):
    return fixtures.speckle_probe(**dict(frozen))


@lru_cache(maxsize=None)
def speckle_eval(method, background_method="gaussian", **probe):
    """Dot recall, noise removal and pixel scores for one speckle method."""
    image, truth = _speckle_probe(_freeze(probe))
    overrides = {**NO_GEOMETRY, "speckle_removal_v4": SPECKLE_METHODS[method],
                 "background_normalization": BACKGROUND_METHODS[background_method]}
    output, total, stages = run_timed(image, overrides)
    ink = output_ink(output, image.shape)

    reference = ink
    if method != "none":
        reference = output_ink(
            run_timed(image, {**overrides, "speckle_removal_v4": SPECKLE_METHODS["none"]})[0], image.shape)

    dots = [_present(ink, cx, cy, r) for cx, cy, r in truth["dots"]]
    noise_present = [_present(ink, cx, cy, r, extra=1) for cx, cy, r, *_ in truth["noise"]]
    before = [_present(reference, cx, cy, r, extra=1) for cx, cy, r, *_ in truth["noise"]]

    def removal(select):
        chosen = [i for i, item in enumerate(truth["noise"]) if select(item)]
        survived_threshold = [i for i in chosen if before[i]]
        return {
            "count": len(chosen),
            "after_threshold": len(survived_threshold),
            "removed": float(np.mean([not noise_present[i] for i in chosen])) if chosen else None,
            # cleaning done by the speckle stage itself
            "removed_by_stage": (float(np.mean([not noise_present[i] for i in survived_threshold]))
                                 if survived_threshold else None),
        }

    return {
        "dot_recall": float(np.mean(dots)) if dots else None,
        "dot_count": len(dots),
        "noise": {
            "all": removal(lambda item: True),
            "far": removal(lambda item: item[4] == "far"),
            "near": removal(lambda item: item[4] == "near"),
            "dark": removal(lambda item: item[3] == "dark"),
            "mid": removal(lambda item: item[3] == "mid"),
        },
        "ink_kept": ink_kept(ink, truth["text"]),
        **pixel_scores(ink, truth["text"]),
        "split_rate": split_rate(ink, truth["text"]),
        "seconds_total": total,
        "seconds_stage": stages.get("speckle_removal_v4", 0.0),
    }


# --- background normalization -----------------------------------------------------------

@lru_cache(maxsize=None)
def _illumination_probe(frozen):
    return fixtures.illumination_probe(**dict(frozen))


def _tile_spread(gray, paper, tiles=6):
    """Max - min of per-tile paper medians: remaining uneven illumination in grey levels."""
    height, width = gray.shape
    medians = []
    for i in range(tiles):
        for j in range(tiles):
            ys = slice(i * height // tiles, (i + 1) * height // tiles)
            xs = slice(j * width // tiles, (j + 1) * width // tiles)
            values = gray[ys, xs][paper[ys, xs]]
            if values.size > 50:
                medians.append(float(np.median(values)))
    return max(medians) - min(medians) if medians else 0.0


def _bar_fill(ink, bars):
    fill = {}
    for x0, y0, x1, y1 in bars:
        width = y1 - y0
        margin = max(1, width // 4)
        core = ink[y0 + margin:y1 - margin, x0 + margin:x1 - margin]
        fill[width] = float(core.mean()) if core.size else 0.0
    return fill


@lru_cache(maxsize=None)
def background_eval(method, **probe):
    """
    Illumination flattening, contrast and the resulting binarization for one
    background method on an illumination probe.
    """
    image, truth = _illumination_probe(_freeze(probe))
    overrides = {**NO_GEOMETRY, "background_normalization": BACKGROUND_METHODS[method]}
    normalized, _, stages = run_timed(image, {**overrides, "threshold": {"enabled": False}})
    output, total, _ = run_timed(image, overrides)
    ink = output_ink(output, image.shape)

    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    paper, text = truth["paper"], truth["text"]
    contrast_in = float(np.median(gray[paper]) - np.median(gray[text]))
    contrast_out = float(np.median(normalized[paper]) - np.median(normalized[text]))
    spread_in = _tile_spread(gray, paper)
    spread_out = _tile_spread(normalized, paper)
    body = text.copy()
    for x0, y0, x1, y1 in truth["bars"]:
        body[y0:y1, x0:x1] = False   # strokes of text only, bars measured separately
    return {
        "illumination_spread_in": spread_in,
        "illumination_spread_out": spread_out,
        "illumination_removed": 1.0 - spread_out / max(1e-6, spread_in),
        "paper_noise": float(np.std(normalized[paper])),
        "contrast_in": contrast_in,
        "contrast_out": contrast_out,
        "bar_fill": _bar_fill(ink, truth["bars"]),
        "ink_kept": ink_kept(ink, body),
        **pixel_scores(ink, text),
        "split_rate": split_rate(ink, body),
        "seconds_total": total,
        "seconds_stage": stages.get("normalize_background", 0.0),
    }


@lru_cache(maxsize=None)
def thin_line_eval(method):
    """Recall of thin lines (keyed by (ink, thickness)) with one background method."""
    image, truth = fixtures.thin_line_probe()
    overrides = {**NO_GEOMETRY, "background_normalization": BACKGROUND_METHODS[method]}
    ink = output_ink(preprocess_image(image, profile=PROFILE, stage_overrides=overrides), image.shape)
    recall = {}
    for line in truth["lines"]:
        x0, y0, x1, y1 = line["box"]
        recall[(line["ink"], line["thickness"])] = float(ink[max(0, y0 - 1):y1 + 1, x0:x1].any(axis=0).mean())
    return recall


@lru_cache(maxsize=None)
def thick_stroke_eval(method):
    """Core fill of the thick-stroke probe bars with one background method."""
    image, truth = fixtures.thick_stroke_probe()
    overrides = {**NO_GEOMETRY, "background_normalization": BACKGROUND_METHODS[method]}
    ink = output_ink(preprocess_image(image, profile=PROFILE, stage_overrides=overrides), image.shape)
    return _bar_fill(ink, truth["bars"])
