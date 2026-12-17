"""
Alternative to suppress_bleed_through() (bleed_through.py), for evaluation only.

Ink from the back of the page shows through the paper as marks that are
lighter than the front text and blurred by the paper. A mark is removed as
bleed-through only when both hold:

  contrast   below the split between light marks and front ink (Otsu over
             the darkness of all marks), and
  edges      softer than the front ink: sharpness (paper_background.py)
             below sharp_ratio x the median of the dark front marks.

Faint front characters, dots and harakat are light but sharp and stay.
Pixels close to dark front ink (anchor) are never candidates, so strokes
that cross the bleed-through keep their edges. With colour, a light mark
whose colour differs from the paper in a way other than a stain does
(rubrics, faded headings) is kept as well.

It does nothing (and says why) when separation is not reliable: too few
dark front marks to measure their sharpness, no light marks, light marks
as sharp as the front ink, or removal of more than max_removed_share of all
marked pixels. Removed pixels take the interpolated paper value.
"""

from __future__ import annotations

from typing import Any

import cv2
import numpy as np

from src.image_enhancement.paper_background import (
    bgr_to_lab,
    coarse_background,
    mark_features,
    noise_level,
    normalized_convolution,
    stain_like,
    tile_size,
    to_full_size,
    to_working_size,
)
from src.image_enhancement.utils import is_grayscale, validate_image

DEFAULT_BLEED_OPTIONS: dict[str, Any] = {
    "method": "legacy",
    "weak_contrast": 0.04,          # lightest mark considered (also >= 4 x paper noise)
    "anchor_width": 2,              # pixels around dark front ink that are never removed
    "sharp_ratio": 0.6,             # light marks softer than this x front ink: bleed-through
    "min_front_marks": 8,           # fewer dark front marks: no reliable reference, no removal
    "max_removed_share": 0.35,      # more than this share of marked pixels: no removal
    "coarse_kernel_ratio": 0.12,
    "background_sigma_ratio": 0.016,
    "working_max_side": 800,
    "colour_keep": 10.0,            # chroma difference (a*b*) of a non-stain colour that keeps a mark
    "tile_ratio": 0.05,             # marks are measured in cells of this x the short side
}


def _otsu(values: np.ndarray) -> float:
    histogram, edges = np.histogram(values, bins=128, range=(0.0, 1.0))
    histogram = histogram.astype(np.float64)
    centres = (edges[:-1] + edges[1:]) / 2.0
    weight = np.cumsum(histogram)
    total = weight[-1]
    if total <= 0:
        return 1.0
    mean = np.cumsum(histogram * centres)
    between = (mean[-1] * weight / total - mean) ** 2 / np.maximum(weight * (total - weight), 1e-9) * total
    return float(centres[int(np.argmax(between))])


def suppress_bleed_through_classified(image: np.ndarray, colour_image: np.ndarray | None = None,
                                      **options: Any) -> tuple[np.ndarray, dict]:
    """Grey image with soft light marks replaced by paper, and a report (counts only)."""
    validate_image(image)
    if not is_grayscale(image):
        raise ValueError("Bleed-through removal requires a grayscale image (colour goes in colour_image).")
    unknown = set(options) - set(DEFAULT_BLEED_OPTIONS)
    if unknown:
        raise ValueError(f"unknown bleed-through options: {sorted(unknown)}")
    settings = {**DEFAULT_BLEED_OPTIONS, **options}
    gray = image.squeeze(axis=2) if image.ndim == 3 else image
    small, _ = to_working_size(gray, settings["working_max_side"])
    small = small.astype(np.float32)

    coarse = coarse_background(small, settings["coarse_kernel_ratio"])
    coarse_darkness = np.clip(1.0 - small / coarse, 0.0, 1.0)
    paper_noise = noise_level(coarse_darkness[coarse_darkness < np.percentile(coarse_darkness, 60)])
    weak_level = max(settings["weak_contrast"], 4.0 * paper_noise)
    marked = coarse_darkness >= weak_level
    sigma = max(2.0, settings["background_sigma_ratio"] * min(small.shape))
    weight = ~(cv2.dilate(marked.astype(np.uint8), np.ones((5, 5), np.uint8)) > 0)
    background = np.maximum(normalized_convolution(small, weight, sigma, fallback=coarse), 1.0)
    darkness = np.clip(1.0 - small / background, 0.0, 1.0)
    weak = darkness >= weak_level
    info: dict[str, Any] = {"method": "classify", "removed_pixels": 0}

    def unchanged(reason):
        info["reason"] = reason
        return gray.copy(), info

    if not weak.any():
        return unchanged("no marks")
    split = _otsu(darkness[weak])
    info["split"] = round(split, 3)
    strong = darkness >= split
    tile = tile_size(small.shape, settings["tile_ratio"])
    regions, _, region_stats, _ = cv2.connectedComponentsWithStats(strong.astype(np.uint8), connectivity=8)
    if int(np.count_nonzero(region_stats[1:, cv2.CC_STAT_AREA] >= 10)) < settings["min_front_marks"]:
        return unchanged("too few dark front marks")
    front = mark_features(darkness, strong, tile=tile)
    clear = np.flatnonzero(front.area >= 10)
    clear = clear[clear > 0]
    front_sharpness = float(np.median(front.sharpness[clear]))
    info["front_sharpness"] = round(front_sharpness, 3)

    anchor_size = 2 * int(settings["anchor_width"]) + 1
    anchor = cv2.dilate(strong.astype(np.uint8), np.ones((anchor_size, anchor_size), np.uint8)) > 0
    candidates = weak & ~anchor
    light = mark_features(darkness, candidates, tile=tile, ignore=strong)
    if light.count <= 1:
        return unchanged("no light marks")
    bleed_labels = (light.sharpness < settings["sharp_ratio"] * front_sharpness) & (light.contrast < split)
    bleed_labels[0] = False

    colour = None
    if colour_image is not None and colour_image.ndim == 3 and colour_image.shape[2] >= 3:
        if colour_image.shape[:2] != gray.shape:
            raise ValueError("colour_image must have the size of the grey image.")
        bgr = colour_image[:, :, :3]
        if not (np.array_equal(bgr[:, :, 0], bgr[:, :, 1]) and np.array_equal(bgr[:, :, 1], bgr[:, :, 2])):
            colour = bgr
    if colour is not None and bleed_labels.any():
        lab = bgr_to_lab(to_working_size(cv2.GaussianBlur(colour, (3, 3), 0), settings["working_max_side"])[0])
        lab_background = normalized_convolution(lab, weight, sigma,
                                                fallback=np.broadcast_to(np.median(lab[weight], axis=0), lab.shape))
        delta = lab - lab_background
        flat = light.labels.ravel()
        area = np.maximum(light.area, 1.0)
        mean = [np.bincount(flat, weights=delta[:, :, c].ravel().astype(np.float64), minlength=light.count) / area
                for c in range(3)]
        chroma = np.hypot(mean[1], mean[2])
        stain_coloured = stain_like(mean[0], mean[1], mean[2], 35.0, 115.0, 0.3, 30.0)
        coloured = (chroma >= settings["colour_keep"]) & ~stain_coloured
        info["kept_for_colour"] = int((bleed_labels & coloured).sum())
        bleed_labels &= ~coloured

    removed = light.mask(bleed_labels)
    removed = cv2.dilate(removed.astype(np.uint8), np.ones((3, 3), np.uint8)) > 0
    removed &= weak & ~anchor
    info["light_marks"] = int(light.count - 1)
    info["bleed_marks"] = int(bleed_labels.sum())
    share = float(removed.sum()) / max(1.0, float(weak.sum()))
    info["removed_share"] = round(share, 3)
    if share > settings["max_removed_share"]:
        return unchanged("would remove too much")
    if not removed.any():
        return unchanged("no soft light marks")

    removed_full = to_full_size(removed.astype(np.uint8), gray.shape, nearest=True) > 0
    background_full = to_full_size(background, gray.shape)
    result = gray.copy()
    result[removed_full] = np.clip(background_full[removed_full], 0, 255).astype(np.uint8)
    info["removed_pixels"] = int(removed_full.sum())
    return result, info
