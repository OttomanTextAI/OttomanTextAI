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


# =====================================================================================
# stage 3: deskew and threshold alternatives
# =====================================================================================

import tracemalloc  # noqa: E402

from src.image_enhancement.deskew import deskew_image, estimate_skew_angle  # noqa: E402
from src.image_enhancement.deskew_robust import deskew_image_robust  # noqa: E402
from src.image_enhancement.threshold import apply_adaptive_threshold, apply_otsu_threshold  # noqa: E402
from src.image_enhancement.threshold_local import apply_local_threshold  # noqa: E402

DESKEW_METHODS = {
    "legacy": None,                                            # deskew_image(), the default
    "robust": {},                                              # auto estimate, expand, paper fill
    "robust_contour": {"estimator": "contour"},                # contour estimate only
    "robust_same_canvas": {"canvas": "same"},                  # crop like legacy, paper fill
}


def _ink_count(image, ink, background):
    gray = image if image.ndim == 2 else cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    return int(np.count_nonzero(gray < (ink + background) / 2.0))


def _ink_outside_frame(image, output, angle, ink, background):
    """Share of input ink pixels mapped outside the output (1 px border, as the valid mask erodes)."""
    if not angle:
        return 0.0
    gray = image if image.ndim == 2 else cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    ys, xs = np.nonzero(gray < (ink + background) / 2.0)
    if xs.size == 0:
        return 0.0
    height, width = gray.shape
    out_h, out_w = output.shape[:2]
    matrix = cv2.getRotationMatrix2D((width / 2.0, height / 2.0), angle, 1.0)
    matrix[0, 2] += (out_w - width) / 2.0
    matrix[1, 2] += (out_h - height) / 2.0
    mx = matrix[0, 0] * xs + matrix[0, 1] * ys + matrix[0, 2]
    my = matrix[1, 0] * xs + matrix[1, 1] * ys + matrix[1, 2]
    inside = (mx >= 1) & (mx <= out_w - 2) & (my >= 1) & (my <= out_h - 2)
    return float(1.0 - inside.mean())


@lru_cache(maxsize=None)
def deskew_eval(method, angle, scale=1.0, ink=25.0, background=238.0, stroke=3, crop=True):
    """Angle error, remaining skew, cropped ink and time of one deskew method."""
    image = fixtures.skew_page(angle, scale=scale, ink=ink, background=background, stroke=stroke, crop=crop)
    start = time.perf_counter()
    if DESKEW_METHODS[method] is None:
        try:
            estimate = float(estimate_skew_angle(image))
            output = deskew_image(image)
        except ValueError:
            estimate, output = 0.0, image.copy()
        applied, confidence, used = estimate, None, "contour"
    else:
        output, info = deskew_image_robust(image, **DESKEW_METHODS[method])
        estimate, confidence, used = info["angle"], info["confidence"], info["estimator"]
        applied = estimate if info["rotated"] else 0.0
    seconds = time.perf_counter() - start
    ink_in = _ink_count(image, ink, background)
    ink_out = _ink_count(output, ink, background)
    outside = _ink_outside_frame(image, output, applied, ink, background)
    gray_out = output if output.ndim == 2 else cv2.cvtColor(output, cv2.COLOR_BGR2GRAY)
    return {
        "estimate": float(estimate),
        "confidence": confidence,
        "estimator": used,
        "angle_error": abs(float(estimate) + angle),
        "residual_skew": abs(float(applied) + angle),
        "rotated": bool(abs(applied) > 0),
        "unchanged": output.shape == image.shape and bool(np.array_equal(output, image)),
        # geometric: share of input ink pixels that the rotation maps outside the output frame
        "ink_cropped": outside,
        # photometric: change of the dark-pixel count (interpolation softens thin strokes)
        "dark_pixels_lost": max(0.0, 1.0 - ink_out / max(1, ink_in)),
        "white_corners": float(np.mean(gray_out >= 254)) if background < 250 else 0.0,
        "seconds": seconds,
        "output_shape": tuple(int(v) for v in output.shape[:2]),
    }


# --- thresholding -----------------------------------------------------------------------------

THRESHOLD_VARIANTS = {
    "default": {},                                                         # profile threshold
    "gaussian_adaptive": {"local_threshold": {"method": "gaussian"}},      # adaptive Gaussian, page window
    "hybrid_adaptive": {"local_threshold": {"method": "hybrid"}},          # small Gaussian + large Sauvola
    "sauvola_fixed": {"local_threshold": {"method": "sauvola", "adaptive_window": False}},
    "sauvola_adaptive": {"local_threshold": {"method": "sauvola"}},
    "wolf_adaptive": {"local_threshold": {"method": "wolf"}},
    "hysteresis_adaptive": {"local_threshold": {"method": "hysteresis"}},
}

STAGE2_ALTERNATIVES = {
    "speckle_removal_v4": {"method": "contextual"},
    "background_normalization": {"method": "morph_close", "adaptive_kernel": True},
}


@lru_cache(maxsize=None)
def _threshold_probe(frozen):
    return fixtures.threshold_probe(**dict(frozen))


def _threshold_overrides(variant, with_stage2):
    overrides = {**NO_GEOMETRY, **THRESHOLD_VARIANTS[variant]}
    if with_stage2:
        overrides.update(STAGE2_ALTERNATIVES)
    return overrides


@lru_cache(maxsize=None)
def threshold_stage_cost(variant, profile=PROFILE, with_stage2=False, **probe):
    """Time and peak memory of the threshold step alone, on the image it receives."""
    image, _ = _threshold_probe(_freeze(probe))
    overrides = _threshold_overrides(variant, with_stage2)
    gray = preprocess_image(image, profile=profile, stage_overrides={**overrides, "threshold": {"enabled": False}})
    local = {**_default_local_threshold(), **THRESHOLD_VARIANTS[variant].get("local_threshold", {})}
    tracemalloc.start()
    start = time.perf_counter()
    if local["method"] != "none":
        apply_local_threshold(gray, **local)
    elif profile == "printed":
        apply_otsu_threshold(gray)
    else:
        block = 31 if profile == "delicate" else 51
        apply_adaptive_threshold(gray, block_size=block, constant=5.0 if profile == "delicate" else 8.0)
    seconds = time.perf_counter() - start
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    return {"seconds": seconds, "peak_mb": peak / 2 ** 20, "pixels": int(gray.size)}


def _default_local_threshold():
    from src.image_enhancement.pipeline_config import DEFAULT_PIPELINE_PARAMETERS
    return dict(DEFAULT_PIPELINE_PARAMETERS["local_threshold"])


@lru_cache(maxsize=None)
def threshold_eval(variant, profile=PROFILE, with_stage2=False, **probe):
    """Pixel scores, dots, thick strokes, thin lines and false foreground of one threshold variant."""
    image, truth = _threshold_probe(_freeze(probe))
    output, total, _ = run_timed(image, _threshold_overrides(variant, with_stage2), profile=profile)
    ink = output_ink(output, image.shape)
    lines = {}
    for line in truth["lines"]:
        x0, y0, x1, y1 = line["box"]
        if not truth["ink"][y0:y1, x0:x1].any():
            continue          # a 1 px line can vanish from the ground truth when scaled below 1x
        lines[(line["contrast"], line["thickness"])] = float(ink[max(0, y0 - 1):y1 + 1, x0:x1].any(axis=0).mean())
    paper, stains = truth["paper"], truth["stains"]
    plain_paper = paper & ~stains
    return {
        **pixel_scores(ink, truth["ink"]),
        "dot_recall": float(np.mean([_present(ink, cx, cy, r) for cx, cy, r in truth["dots"]])),
        "bar_fill": _bar_fill(ink, truth["bars"]),
        "lines": lines,
        "faint_line_recall": min(v for (share, _), v in lines.items() if share < 0.5),
        "false_fg_paper": float(ink[plain_paper].mean()),
        "false_fg_stains": float(ink[stains].mean()) if stains.any() else 0.0,
        "split_rate": split_rate(ink, truth["text"]),
        "seconds_total": total,
    }
