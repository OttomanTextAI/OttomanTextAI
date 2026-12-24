"""
Alternative to remove_fold_lines_with_text_protection() (line_removal.py),
for evaluation only.

The legacy method removes every horizontal or vertical run longer than
18 % / 12 % of the page (after a small closing) that is not protected
text. Word baselines and kashida strokes are such runs, and the text
protection mask drops long runs on purpose, so they are cut.

"geometric" finds the same candidates (the legacy detectors) and then asks
of every candidate line whether it behaves like a fold or like writing:

  fold   spans at least min_fold_ratio of the text block, or reaches into
         the margin beyond the text block by more than margin_ratio x the
         line height, or (horizontal) lies outside every text line band,
         or (vertical) runs straight through two or more text lines
  text   otherwise: a baseline or kashida inside a text line, a stack of
         letters, which is kept

A fold is then removed except where writing touches it: columns (rows
for vertical folds) with ink just above and below the fold are crossed by a
stroke and kept; columns touched from one side are kept for short runs (a
stroke ending on the fold). Diagonal lines and bottom-edge artefacts are
removed as in the legacy method. Protected text pixels are never removed.
The input is not changed.
"""

from __future__ import annotations

from typing import Any

import cv2
import numpy as np

from src.image_enhancement.line_removal import (
    detect_bottom_edge_artifacts,
    detect_diagonal_long_lines,
    detect_fold_line_components,
    detect_fragmented_vertical_fold,
)
from src.image_enhancement.utils import validate_image

FOLD_METHODS = ("legacy", "geometric")

DEFAULT_FOLD_OPTIONS: dict[str, Any] = {
    "method": "legacy",
    "min_fold_ratio": 0.6,          # share of the text block a fold spans
    "margin_ratio": 1.0,            # reach into the margin, in line heights
    "max_straight_deviation": 1.5,  # px: vertical folds are straight
    "junction_reach": 3,            # px above / below a fold searched for crossing strokes
    "touch_run_factor": 2.0,        # one-sided runs up to this x stroke width + 2 are kept
}


def _text_geometry(text: np.ndarray) -> tuple[float, float]:
    """Area-weighted median component height (line height) and stroke width of binary text."""
    count, labels, stats, _ = cv2.connectedComponentsWithStats(text.astype(np.uint8), connectivity=8)
    if count <= 1:
        return 20.0, 3.0
    areas = stats[1:, cv2.CC_STAT_AREA].astype(np.float64)
    heights = stats[1:, cv2.CC_STAT_HEIGHT].astype(np.float64)
    order = np.argsort(heights)
    cumulative = np.cumsum(areas[order])
    line_height = float(heights[order][np.searchsorted(cumulative, cumulative[-1] / 2.0)])
    eroded = cv2.erode(text.astype(np.uint8), np.ones((3, 3), np.uint8))
    boundary = max(1, int(np.count_nonzero(text & (eroded == 0))))
    stroke = 2.0 * float(text.sum()) / boundary
    return max(4.0, line_height), max(1.0, stroke)


def _extent(mask: np.ndarray, axis: int, size: int) -> tuple[float, float]:
    profile = mask.any(axis=axis)
    index = np.flatnonzero(profile)
    if index.size == 0:
        return 0.0, float(size)
    return float(np.percentile(index, 0.5)), float(np.percentile(index, 99.5))


def _bands(text: np.ndarray, line_height: float) -> np.ndarray:
    """Rows that belong to a text line (smoothed row profile above 10 % of its peak)."""
    profile = text.sum(axis=1).astype(np.float32)
    window = max(3, int(line_height / 2) | 1)
    profile = np.convolve(profile, np.ones(window, np.float32) / window, mode="same")
    peak = profile.max()
    return profile > 0.1 * peak if peak > 0 else np.zeros_like(profile, bool)


def _remove_keeping_junctions(line: np.ndarray, other: np.ndarray, reach: int, max_touch_run: int) -> np.ndarray:
    """Pixels of one horizontal line (bool mask) to remove; strokes that cross or touch it stay."""
    ys, xs = np.nonzero(line)
    if xs.size == 0:
        return line
    height, width = line.shape
    x0, x1 = xs.min(), xs.max() + 1
    columns = np.arange(x0, x1)
    top = np.full(columns.size, height, np.int64)
    bottom = np.full(columns.size, -1, np.int64)
    np.minimum.at(top, xs - x0, ys)
    np.maximum.at(bottom, xs - x0, ys)
    present = bottom >= 0
    above = np.zeros(columns.size, bool)
    below = np.zeros(columns.size, bool)
    for step in range(1, reach + 1):
        rows_up = np.clip(top - step, 0, height - 1)
        rows_down = np.clip(bottom + step, 0, height - 1)
        above |= present & (top - step >= 0) & other[rows_up, columns]
        below |= present & (bottom + step < height) & other[rows_down, columns]
    keep = above & below
    touch = (above | below) & ~keep
    if touch.any():
        edges = np.diff(np.concatenate([[0], touch.astype(np.int8), [0]]))
        starts, ends = np.flatnonzero(edges == 1), np.flatnonzero(edges == -1)
        for start, end in zip(starts, ends):
            if end - start <= max_touch_run:
                keep[start:end] = True
    remove = line.copy()
    kept_columns = columns[keep]
    if kept_columns.size:
        remove[:, kept_columns] = False
    return remove


def _straightness(component: np.ndarray) -> float:
    """Standard deviation of the per-row centre of a vertical component (px)."""
    ys, xs = np.nonzero(component)
    if ys.size == 0:
        return 0.0
    rows = ys - ys.min()
    centre = np.bincount(rows, weights=xs) / np.maximum(np.bincount(rows), 1)
    valid = np.bincount(rows) > 0
    return float(np.std(centre[valid]))


def remove_fold_lines_geometric(binary_image: np.ndarray, text_mask: np.ndarray | None = None,
                                horizontal_ratio: float = 0.18, vertical_ratio: float = 0.12,
                                protection_dilation: int = 0, **options: Any) -> tuple[np.ndarray, dict]:
    """Binary image (0 = ink) with fold lines removed, and a report (counts only)."""
    validate_image(binary_image)
    if binary_image.ndim != 2:
        raise ValueError("binary_image must be a 2D binary image.")
    if text_mask is not None and text_mask.shape != binary_image.shape:
        raise ValueError("text_mask and binary_image must have the same shape.")
    unknown = set(options) - set(DEFAULT_FOLD_OPTIONS)
    if unknown:
        raise ValueError(f"unknown fold-line options: {sorted(unknown)}")
    settings = {**DEFAULT_FOLD_OPTIONS, **options}
    height, width = binary_image.shape
    foreground = binary_image == 0
    foreground_u8 = foreground.astype(np.uint8) * 255

    # candidates: the legacy detectors
    horizontal_length = max(30, int(width * horizontal_ratio))
    vertical_length = max(30, int(height * vertical_ratio))
    closed_h = cv2.morphologyEx(foreground_u8, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_RECT, (9, 3)))
    closed_v = cv2.morphologyEx(foreground_u8, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_RECT, (3, 9)))
    horizontal = cv2.morphologyEx(closed_h, cv2.MORPH_OPEN,
                                  cv2.getStructuringElement(cv2.MORPH_RECT, (horizontal_length, 1))) > 0
    vertical = cv2.morphologyEx(closed_v, cv2.MORPH_OPEN,
                                cv2.getStructuringElement(cv2.MORPH_RECT, (1, vertical_length))) > 0
    components = detect_fold_line_components(binary_image, min_horizontal_ratio=0.30, min_vertical_ratio=0.20,
                                             max_horizontal_thickness=12, max_vertical_thickness=12) > 0
    fragmented = detect_fragmented_vertical_fold(binary_image, min_component_height=8, max_component_width=18,
                                                 x_tolerance=14, min_total_height_ratio=0.22, max_gap=45) > 0
    bottom = detect_bottom_edge_artifacts(binary_image, bottom_zone_ratio=0.12, min_width_ratio=0.15,
                                          max_distance_from_bottom=25) > 0
    diagonal = detect_diagonal_long_lines(binary_image, min_length_ratio=0.25, angle_margin=12.0, max_line_gap=25,
                                          hough_threshold=60, line_thickness=3) > 0
    count, labels, stats, _ = cv2.connectedComponentsWithStats(components.astype(np.uint8), connectivity=8)
    wide = np.zeros(count, bool)
    wide[1:] = stats[1:, cv2.CC_STAT_WIDTH] >= stats[1:, cv2.CC_STAT_HEIGHT]
    horizontal |= wide[labels] & components
    vertical |= (~wide[labels] & components) | fragmented
    horizontal &= foreground
    vertical &= foreground

    # text without the candidates: block extent, line height, text line bands
    candidates = cv2.dilate((horizontal | vertical).astype(np.uint8), np.ones((3, 3), np.uint8)) > 0
    text = foreground & ~candidates
    line_height, stroke = _text_geometry(text)
    x_lo, x_hi = _extent(text, 0, width)
    y_lo, y_hi = _extent(text, 1, height)
    bands = _bands(text, line_height)
    margin = settings["margin_ratio"] * line_height
    other = foreground & ~(horizontal | vertical)
    max_touch = int(settings["touch_run_factor"] * stroke + 2)
    reach = int(settings["junction_reach"])

    remove = np.zeros_like(foreground)
    info = {"method": "geometric", "line_height": round(line_height, 1), "stroke_width": round(stroke, 2),
            "horizontal_candidates": 0, "horizontal_folds": 0, "vertical_candidates": 0, "vertical_folds": 0}

    count, labels, stats, _ = cv2.connectedComponentsWithStats(horizontal.astype(np.uint8), connectivity=8)
    info["horizontal_candidates"] = count - 1
    for label in range(1, count):
        x, y, w, h = stats[label, :4]
        long = w >= settings["min_fold_ratio"] * max(1.0, x_hi - x_lo)
        into_margin = x < x_lo - margin or x + w > x_hi + margin
        outside_bands = not bands[min(height - 1, y + h // 2)]
        if long or into_margin or outside_bands:
            info["horizontal_folds"] += 1
            line = labels == label
            remove |= _remove_keeping_junctions(line, other, reach, max_touch)

    count, labels, stats, _ = cv2.connectedComponentsWithStats(vertical.astype(np.uint8), connectivity=8)
    info["vertical_candidates"] = count - 1
    for label in range(1, count):
        x, y, w, h = stats[label, :4]
        component = labels == label
        long = h >= settings["min_fold_ratio"] * max(1.0, y_hi - y_lo)
        into_margin = y < y_lo - margin or y + h > y_hi + margin
        rows = np.flatnonzero(component.any(axis=1))
        crossings = int(np.count_nonzero(np.diff(bands[rows].astype(np.int8)) == 1)) + int(bands[rows[0]])
        straight = _straightness(component) <= settings["max_straight_deviation"]
        if long or into_margin or (crossings >= 2 and straight):
            info["vertical_folds"] += 1
            remove |= _remove_keeping_junctions(component.T, other.T, reach, max_touch).T

    protected = np.zeros_like(foreground)
    if text_mask is not None:
        size = 2 * int(protection_dilation) + 1
        protected = cv2.dilate(text_mask, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (size, size))) > 0
    # diagonal lines as in the legacy method: unprotected part, closed with 5 x 5
    diagonal = cv2.morphologyEx((diagonal & ~protected).astype(np.uint8), cv2.MORPH_CLOSE,
                                cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5))) > 0
    remove = (remove | ((bottom | diagonal) & foreground)) & ~protected
    result = binary_image.copy()
    result[remove] = 255
    info["removed_pixels"] = int(remove.sum())
    return result, info
