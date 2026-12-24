"""
Ground-truth-free quality score for automatic profile selection
(auto_selection.method "quality"; the default "legacy" is
preprocess._score_enhancement_candidate). Options (min_quality, tie_margin,
fallback, prescreen_*) are in the auto_selection section of
pipeline_config.DEFAULT_PIPELINE_PARAMETERS.

The legacy score compares every candidate with a plain Otsu threshold of
the input (edges, foreground amount, component count). A profile that
reproduces that threshold scores about 1.0, also where the threshold keeps
shading, stains or bleed-through as ink and loses faint text. This score
compares the candidate with evidence taken from the input itself, without
a global threshold:

  strong ink   pixels much darker than their close surroundings (black
               top-hat a few strokes wide, relative to the local paper level)
  weak marks   pixels a little darker than their surroundings: faint ink,
               bleed-through, tide lines
  plain paper  no local contrast and away from every mark: paper, shading,
               the inside of broad stains

Criteria, each 0..1 (higher is better):

  ink        share of strong ink the candidate keeps
  faint      share of weak marks it keeps (small weight: bleed-through is
             weak as well)
  clean      1 - share of its foreground lying on plain paper
  tight      1 - share of its foreground outside the extent of the input's
             marks (pixels darker than half of the local peak contrast,
             grown by one pixel): strokes thickened by the threshold,
             shading next to the text
  noise      1 - share of its components touching no mark at all
  integrity  1 - share of strong-ink strokes split over several components
  blobs      no large black blobs (the legacy blob rule)
  contrast   separation of its grey levels (a binary output is 1.0)

No reference image or ground truth is needed. Only numbers are returned or
logged, never image content.
"""

from __future__ import annotations

from dataclasses import dataclass

import cv2
import numpy as np

from src.image_enhancement.paper_background import odd

# Set on the development pages only (development probes and development-seed
# pages of tests/image_enhancement_evaluation_set.py), never on the evaluation
# pages; the result is insensitive to +-30 % changes of single weights there.
QUALITY_WEIGHTS = {
    "ink": 0.12,
    "faint": 0.06,
    "clean": 0.25,
    "tight": 0.04,
    "noise": 0.08,
    "integrity": 0.30,
    "blobs": 0.12,
    "contrast": 0.03,
}
CLEAN_SCALE = 0.05       # foreground share on plain paper that gives clean = 0
TIGHT_SCALE = 0.2        # foreground share outside the marks' extent that gives tight = 0


@dataclass
class InputEvidence:
    """Marks found in one preview (all masks at preview size)."""

    shape: tuple[int, int]
    strong: np.ndarray
    weak: np.ndarray
    extent: np.ndarray
    plain: np.ndarray
    strong_labels: np.ndarray
    strong_count: int
    min_area: int
    weak_threshold: float
    strong_threshold: float


def _gray(image: np.ndarray) -> np.ndarray:
    if image.ndim == 3:
        return cv2.cvtColor(image[:, :, :3], cv2.COLOR_BGR2GRAY)
    return image


def _otsu_between(values: np.ndarray, low: float, high: float) -> float:
    if values.size < 16:
        return low
    scaled = np.clip(values * 255.0, 0, 255).astype(np.uint8).reshape(-1, 1)
    threshold, _ = cv2.threshold(scaled, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    return float(np.clip(threshold / 255.0, low, high))


def analyse_input(image: np.ndarray, kernel_ratio: float = 0.025) -> InputEvidence:
    """Strong ink, weak marks and plain paper of the (preview) input."""
    gray = _gray(image).astype(np.float32)
    height, width = gray.shape
    size = odd(max(7.0, kernel_ratio * min(height, width)))
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (size, size))
    closed = cv2.morphologyEx(gray, cv2.MORPH_CLOSE, kernel)
    contrast = np.clip((closed - gray) / np.maximum(closed, 1.0), 0.0, 1.0)
    # noise from the fine-scale residual of the paper level
    residual = (gray - cv2.medianBlur(gray.astype(np.uint8), 3).astype(np.float32)) / np.maximum(closed, 1.0)
    noise = float(1.4826 * np.median(np.abs(residual - np.median(residual))))
    weak_threshold = max(0.05, 3.0 * noise)
    weak = contrast >= weak_threshold
    strong_threshold = _otsu_between(contrast[weak], max(0.15, weak_threshold), 0.5)
    strong = contrast >= strong_threshold
    # extent of every mark: darker than half of its local peak contrast
    peak = cv2.dilate(contrast, kernel)
    extent = contrast >= np.maximum(weak_threshold, 0.5 * peak)
    extent = cv2.dilate(extent.astype(np.uint8), np.ones((3, 3), np.uint8)) > 0
    near_ink = cv2.dilate(strong.astype(np.uint8), np.ones((5, 5), np.uint8)) > 0
    plain = (contrast < weak_threshold) & ~near_ink
    min_area = max(6, int(round(0.00002 * height * width)))
    count, labels, stats, _ = cv2.connectedComponentsWithStats(strong.astype(np.uint8), connectivity=8)
    keep = np.zeros(count, bool)
    keep[1:] = stats[1:, cv2.CC_STAT_AREA] >= min_area
    labels = np.where(keep[labels], labels, 0)
    return InputEvidence((height, width), strong, weak, extent, plain, labels, int(keep.sum()), min_area,
                         weak_threshold, strong_threshold)


def candidate_foreground(candidate: np.ndarray, shape: tuple[int, int]) -> tuple[np.ndarray, float]:
    """Foreground of a candidate at preview size and its grey-level separation (0..1)."""
    gray = _gray(candidate)
    if gray.shape != tuple(shape):
        gray = cv2.resize(gray, (shape[1], shape[0]), interpolation=cv2.INTER_AREA)
    threshold, binary = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    foreground = binary > 0
    values = gray.astype(np.float32)
    total = float(values.var())
    if total <= 1e-6 or not foreground.any() or foreground.all():
        separation = 0.0
    else:
        share = float(foreground.mean())
        between = share * (1 - share) * (float(values[foreground].mean()) - float(values[~foreground].mean())) ** 2
        separation = float(np.clip(between / total, 0.0, 1.0))
    return foreground, separation


def _blob_score(foreground: np.ndarray, stats: np.ndarray) -> float:
    area = float(foreground.size)
    areas = stats[1:, cv2.CC_STAT_AREA].astype(np.float64) if len(stats) > 1 else np.zeros(0)
    if areas.size == 0:
        return 1.0
    largest = float(areas.max()) / area
    large = float(areas[areas > 0.01 * area].sum()) / area
    score = 1.0
    if largest > 0.035:
        score -= min((largest - 0.035) * 8.0, 0.65)
    if large > 0.08:
        score -= min((large - 0.08) * 3.0, 0.35)
    return float(np.clip(score, 0.0, 1.0))


def quality_score(candidate: np.ndarray, evidence: InputEvidence) -> tuple[float, dict[str, float]]:
    """Weighted quality (0..1) of one candidate output and its criteria."""
    foreground, separation = candidate_foreground(candidate, evidence.shape)
    tolerant = cv2.dilate(foreground.astype(np.uint8), np.ones((3, 3), np.uint8)) > 0
    strong_total = int(evidence.strong.sum())
    ink = float((tolerant & evidence.strong).sum() / strong_total) if strong_total else 1.0
    weak_only = evidence.weak & ~evidence.strong
    weak_total = int(weak_only.sum())
    faint = float((tolerant & weak_only).sum() / weak_total) if weak_total else 1.0
    fg_total = int(foreground.sum())
    on_plain = float((foreground & evidence.plain).sum() / fg_total) if fg_total else 0.0
    clean = float(np.clip(1.0 - on_plain / CLEAN_SCALE, 0.0, 1.0))
    outside = float((foreground & ~evidence.extent & ~evidence.plain).sum() / fg_total) if fg_total else 0.0
    tight = float(np.clip(1.0 - outside / TIGHT_SCALE, 0.0, 1.0))

    count, labels, stats, _ = cv2.connectedComponentsWithStats(foreground.astype(np.uint8), connectivity=8)
    if count > 1:
        touching = np.zeros(count, bool)
        touching[np.unique(labels[evidence.weak & foreground])] = True
        stray = float(np.mean(~touching[1:]))
    else:
        stray = 0.0
    noise = float(np.clip(1.0 - stray / 0.5, 0.0, 1.0))

    # strokes of strong ink split over several candidate components
    if evidence.strong_count:
        both = (evidence.strong_labels > 0) & foreground
        pairs = np.unique(np.stack([evidence.strong_labels[both], labels[both]], axis=1), axis=0) \
            if both.any() else np.zeros((0, 2), np.int64)
        size = int(evidence.strong_labels.max()) + 1
        parts = np.bincount(pairs[:, 0], minlength=size) if pairs.size else np.zeros(size, np.int64)
        present = np.unique(evidence.strong_labels[evidence.strong_labels > 0])
        split = float(np.mean(parts[present] > 1)) if present.size else 0.0
    else:
        split = 0.0
    integrity = float(np.clip(1.0 - split / 0.5, 0.0, 1.0))

    criteria = {
        "ink": ink,
        "faint": faint,
        "clean": clean,
        "tight": tight,
        "noise": noise,
        "integrity": integrity,
        "blobs": _blob_score(foreground, stats),
        "contrast": separation if fg_total else 0.0,
    }
    if fg_total < 0.002 * foreground.size:      # (nearly) empty output keeps no text
        criteria["ink"] = criteria["faint"] = criteria["integrity"] = 0.0
    score = float(sum(QUALITY_WEIGHTS[name] * value for name, value in criteria.items()))
    return score, {**criteria, "foreground_on_plain_paper": on_plain, "foreground_outside_marks": outside,
                   "split": split, "stray": stray}


def choose_profile(quality: dict[str, float], legacy: dict[str, float] | None, options: dict) -> tuple[str, str]:
    """
    Profile from the quality scores, and why.

    Candidates within tie_margin of the best are tied; the legacy score
    breaks ties (it prefers the output closest to the input). If even the
    best quality is below min_quality, the choice is the fallback: the
    legacy choice or a fixed profile.
    """
    best = max(quality, key=quality.get)
    if quality[best] < options["min_quality"]:
        if options["fallback"] == "legacy" and legacy:
            return max(legacy, key=legacy.get), "low quality: legacy choice"
        if options["fallback"] in quality:
            return options["fallback"], "low quality: fallback profile"
        return best, "low quality: no fallback available"
    tied = [name for name, value in quality.items() if value >= quality[best] - options["tie_margin"]]
    if len(tied) > 1 and legacy:
        chosen = max(tied, key=lambda name: legacy.get(name, float("-inf")))
        return chosen, "tie: legacy score among tied candidates"
    return best, "quality"
