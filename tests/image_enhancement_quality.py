"""
Reproducible measurements of known image-enhancement quality issues.

Each function runs the current pipeline on a synthetic probe with a known
ground truth (tests/image_enhancement_fixtures.py) and returns plain numbers.
They are used by tests/test_image_enhancement_known_issues.py and by
scripts/image_enhancement/measure_quality.py. Nothing here changes the
pipeline.

Geometry stages (orientation, perspective, deskew) are switched off with
stage overrides where a measurement needs pixel coordinates to stay put;
deskew itself is measured separately.

The pipeline is deterministic, so results are cached per argument set; the
returned dicts must not be modified by callers.
"""

from __future__ import annotations

from functools import lru_cache

import cv2
import numpy as np

import image_enhancement_fixtures as fixtures
from src.image_enhancement.deskew import deskew_image, estimate_skew_angle
from src.image_enhancement.preprocess import (
    AUTO_PROFILES,
    _create_auto_preview,
    _score_enhancement_candidate,
    _select_auto_profile,
    preprocess_image,
)

NO_GEOMETRY = {"orientation": {"enabled": False}, "perspective": {"enabled": False}, "deskew": {"enabled": False}}

# Configurable alternatives (stage 2). "default" is the production pipeline.
VARIANTS = {
    "default": {},
    "contextual_speckle": {"speckle_removal_v4": {"method": "contextual"}},
    "morph_close_adaptive": {"background_normalization": {"method": "morph_close", "adaptive_kernel": True}},
    "hybrid_threshold": {"local_threshold": {"method": "hybrid"}},
    "morph_close_hybrid": {"background_normalization": {"method": "morph_close", "adaptive_kernel": True},
                           "local_threshold": {"method": "hybrid"}},
}


def run(image, profile, stage_overrides=None):
    return preprocess_image(image, profile=profile, stage_overrides=stage_overrides)


def output_ink(output, shape):
    """Ink mask of a pipeline output at the input resolution."""
    if output.shape[:2] != tuple(shape[:2]):
        output = cv2.resize(output, (shape[1], shape[0]), interpolation=cv2.INTER_AREA)
    if np.isin(output, (0, 255)).all():
        return output < 128
    _, binary = cv2.threshold(output, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    return binary < 128


# --- dots and harakat -------------------------------------------------------------

@lru_cache(maxsize=None)
def dot_retention(profile, radius, seed=11, variant="default"):
    """Share of drawn dots that still have ink at their position."""
    image, truth = fixtures.dot_probe(radius, seed=seed)
    ink = output_ink(run(image, profile, {**NO_GEOMETRY, **VARIANTS[variant]}), image.shape)
    kept = 0
    for cx, cy, r in truth["dots"]:
        reach = int(np.ceil(r))
        window = ink[max(0, cy - reach):cy + reach + 1, max(0, cx - reach):cx + reach + 1]
        kept += bool(window.any())
    return kept / max(1, len(truth["dots"]))


# --- thick strokes ----------------------------------------------------------------

@lru_cache(maxsize=None)
def thick_stroke_fill(profile, variant="default"):
    """Ink share inside the core of each bar (bar shrunk by a quarter of its height per side)."""
    image, truth = fixtures.thick_stroke_probe()
    ink = output_ink(run(image, profile, {**NO_GEOMETRY, **VARIANTS[variant]}), image.shape)
    fill = {}
    for x0, y0, x1, y1 in truth["bars"]:
        width = y1 - y0
        margin = max(1, width // 4)
        core = ink[y0 + margin:y1 - margin, x0 + margin:x1 - margin]
        fill[width] = float(core.mean()) if core.size else float(ink[y0:y1, x0:x1].mean())
    return fill


# --- thin lines --------------------------------------------------------------------

@lru_cache(maxsize=None)
def thin_line_recall(profile):
    """Share of each thin line's pixels that are ink in the output, keyed by (ink, thickness)."""
    image, truth = fixtures.thin_line_probe()
    ink = output_ink(run(image, profile, NO_GEOMETRY), image.shape)
    recall = {}
    for line in truth["lines"]:
        x0, y0, x1, y1 = line["box"]
        # one pixel of tolerance across the line
        band = ink[max(0, y0 - 1):y1 + 1, x0:x1].any(axis=0)
        recall[(line["ink"], line["thickness"])] = float(band.mean())
    return recall


# --- deskew cropping ------------------------------------------------------------------

@lru_cache(maxsize=None)
def deskew_ink_kept(angle):
    """Ink kept by deskew_image on a tightly cropped skewed page, and the estimated angle."""
    image = fixtures.skew_probe(angle)
    estimated = estimate_skew_angle(image)
    deskewed = deskew_image(image)
    kept = float(fixtures.ink_mask(deskewed).sum() / max(1, fixtures.ink_mask(image).sum()))
    # deskew fills uncovered corners with pure white instead of the paper tone
    paper = float(np.median(cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)))
    white_fill = float(np.mean(cv2.cvtColor(deskewed, cv2.COLOR_BGR2GRAY) == 255))
    return {"estimated_angle": estimated, "ink_kept": kept, "white_fill_ratio": white_fill, "paper_level": paper}


def pipeline_ink_kept(angle, profile="printed"):
    """Ink of the full pipeline output relative to plain Otsu of the input."""
    image = fixtures.skew_probe(angle)
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    _, reference = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    output = output_ink(run(image, profile), image.shape)
    return float(output.sum() / max(1, (reference < 128).sum()))


# --- automatic profile selection -------------------------------------------------------

def f1(prediction, truth):
    tp = float(np.logical_and(prediction, truth).sum())
    precision = tp / max(1.0, float(prediction.sum()))
    recall = tp / max(1.0, float(truth.sum()))
    return 0.0 if precision + recall == 0 else 2 * precision * recall / (precision + recall)


@lru_cache(maxsize=None)
def auto_behaviour(name):
    """Ground-truth F1 of every profile, auto's internal scores and its choice."""
    image, truth = fixtures.auto_probe(name)
    preview = _create_auto_preview(image)
    quality, scores = {}, {}
    for profile in AUTO_PROFILES:
        output = run(image, profile, NO_GEOMETRY)
        quality[profile] = f1(output_ink(output, image.shape), truth)
        scores[profile] = float(_score_enhancement_candidate(run(preview, profile), reference_image=preview))
    selected = _select_auto_profile(image)
    best = max(quality, key=quality.get)
    return {
        "selected": selected,
        "best_by_ground_truth": best,
        "f1": quality,
        "auto_scores": scores,
        "f1_lost_by_auto": quality[best] - quality[selected],
    }


@lru_cache(maxsize=None)
def auto_stability(name, brightness_steps=(-6, -3, 3, 6)):
    """Auto's choice for small global brightness changes of the same page."""
    image, _ = fixtures.auto_probe(name)
    choices = {0: _select_auto_profile(image)}
    for step in brightness_steps:
        shifted = np.clip(image.astype(np.int16) + step, 0, 255).astype(np.uint8)
        choices[step] = _select_auto_profile(shifted)
    return choices
