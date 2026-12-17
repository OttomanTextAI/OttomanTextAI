"""
Paper background and mark features shared by the stage-4 alternatives.

The paper background is interpolated from the pixels that are not marks
(normalized convolution: blur(image * weight) / blur(weight)), so it follows
stains closely without being pulled down by ink, also by strokes wider than
any fixed kernel. Marks are the connected regions darker than a coarse
background; each one gets a contrast and an edge sharpness:

  sharpness = mean gradient on its inner boundary / its mean contrast

Ink has sharp edges (a step softened only by the scan), stains and
bleed-through have soft ones. The value does not depend on the contrast, so
faint ink is as sharp as dark ink. Large images are measured on a
downscaled copy (working_max_side).

Used by stain_removal.py, bleed_through_classify.py and contrast_stretch.py.
Nothing here is part of the default pipeline.
"""

from __future__ import annotations

from dataclasses import dataclass

import cv2
import numpy as np


def odd(value: float) -> int:
    value = max(1, int(round(value)))
    return value if value % 2 else value + 1


def to_working_size(image: np.ndarray, max_side: int) -> tuple[np.ndarray, float]:
    """Downscaled copy (INTER_AREA) with its scale; the image itself when small enough."""
    height, width = image.shape[:2]
    scale = min(1.0, float(max_side) / max(height, width))
    if scale >= 1.0:
        return image, 1.0
    size = (max(1, int(round(width * scale))), max(1, int(round(height * scale))))
    return cv2.resize(image, size, interpolation=cv2.INTER_AREA), scale


def to_full_size(layer: np.ndarray, shape: tuple[int, int], nearest: bool = False) -> np.ndarray:
    if layer.shape[:2] == tuple(shape[:2]):
        return layer
    interpolation = cv2.INTER_NEAREST if nearest else cv2.INTER_LINEAR
    return cv2.resize(layer, (shape[1], shape[0]), interpolation=interpolation)


def _shrink(layer: np.ndarray, factor: int) -> np.ndarray:
    if factor <= 1:
        return layer
    height, width = layer.shape[:2]
    size = (max(1, width // factor), max(1, height // factor))
    return cv2.resize(layer, size, interpolation=cv2.INTER_AREA)


def coarse_background(gray: np.ndarray, kernel_ratio: float) -> np.ndarray:
    """
    Closing with a kernel of kernel_ratio x the short side: removes every mark
    narrower than it. Run on a copy reduced so the kernel is about 15 px
    (the result is smooth), then blurred and brought back to full size.
    """
    kernel_size = odd(max(15, kernel_ratio * min(gray.shape[:2])))
    factor = max(1, kernel_size // 15)
    small = cv2.resize(gray, (max(1, gray.shape[1] // factor), max(1, gray.shape[0] // factor)),
                       interpolation=cv2.INTER_LINEAR) if factor > 1 else gray
    small_kernel = odd(kernel_size / factor)
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (small_kernel, small_kernel))
    closed = cv2.morphologyEx(small, cv2.MORPH_CLOSE, kernel).astype(np.float32)
    closed = cv2.GaussianBlur(closed, (0, 0), small_kernel / 6.0)
    closed = to_full_size(closed, gray.shape)
    return np.maximum(closed, 1.0)


def normalized_convolution(values: np.ndarray, weight: np.ndarray, sigma: float,
                           fallback: np.ndarray) -> np.ndarray:
    """
    Weighted Gaussian interpolation; holes wider than the kernel take a 4x
    wider one, then fallback. Computed on a copy reduced by about sigma / 2.5
    (the result is smooth) and brought back to full size.
    """
    shape = values.shape[:2]
    values = values.astype(np.float32)
    weight = weight.astype(np.float32)
    factor = max(1, int(sigma / 2.5))
    weighted = values * (weight if values.ndim == 2 else weight[:, :, None])
    small_weighted, small_weight = _shrink(weighted, factor), _shrink(weight, factor)
    small_sigma = sigma / factor
    result = fallback.astype(np.float32).copy()
    filled = np.zeros(shape, bool)
    for scale in (1.0, 4.0):
        numerator = to_full_size(cv2.GaussianBlur(small_weighted, (0, 0), small_sigma * scale), shape)
        denominator = to_full_size(cv2.GaussianBlur(small_weight, (0, 0), small_sigma * scale), shape)
        valid = (denominator > 0.02) & ~filled
        # the same division as numerator[valid] / denominator[valid], without
        # boolean indexing (much faster on three channels)
        if values.ndim == 2:
            np.divide(numerator, denominator, out=result, where=valid)
        else:
            np.divide(numerator, denominator[:, :, None], out=result, where=valid[:, :, None])
        filled |= valid
        if filled.all():
            break
    return result


def tile_size(shape: tuple[int, ...], tile_ratio: float) -> int:
    """Grid cell for local mark features: tile_ratio x the short side, at least 16 px (0: no grid)."""
    return 0 if tile_ratio <= 0 else max(16, int(round(tile_ratio * min(shape[:2]))))


def gradient_magnitude(layer: np.ndarray) -> np.ndarray:
    layer = layer.astype(np.float32)
    gx = cv2.Sobel(layer, cv2.CV_32F, 1, 0, ksize=3) / 8.0
    gy = cv2.Sobel(layer, cv2.CV_32F, 0, 1, ksize=3) / 8.0
    return cv2.magnitude(gx, gy)


@dataclass
class Marks:
    """Marks of a darkness map and their features (index 0 = background)."""

    labels: np.ndarray
    count: int
    area: np.ndarray
    contrast: np.ndarray
    sharpness: np.ndarray
    thin: np.ndarray            # True: thin structure (stroke, dot, rim), False: broad region

    def mask(self, selected: np.ndarray) -> np.ndarray:
        """Pixel mask of the marks where selected (bool per label) is True."""
        selected = np.asarray(selected, bool).copy()
        selected[0] = False
        return selected[self.labels]


def _pieces(mask: np.ndarray, tile: int) -> tuple[np.ndarray, int]:
    """Connected regions of mask, cut at a tile grid when tile > 0: (labels, count)."""
    mask = mask.astype(np.uint8)
    if tile <= 0:
        return cv2.connectedComponents(mask, connectivity=8)[::-1]
    grid = np.zeros(mask.shape, bool)
    grid[::tile, :] = True
    grid[:, ::tile] = True
    count, pieces = cv2.connectedComponents(mask & ~grid, connectivity=8)
    # grid pixels join a neighbouring piece (the largest label next to them)
    neighbour = cv2.dilate(pieces.astype(np.float32), np.ones((3, 3), np.uint8)).astype(np.int32)
    on_grid = (mask > 0) & grid
    pieces[on_grid] = neighbour[on_grid]
    return pieces, count


def _features(labels, count, darkness, peak_map, gradient_map):
    flat = labels.ravel()
    area = np.bincount(flat, minlength=count).astype(np.float64)
    contrast = np.bincount(flat, weights=darkness.ravel().astype(np.float64), minlength=count)
    contrast = contrast / np.maximum(area, 1.0)
    peak = np.zeros(count, np.float64)
    np.maximum.at(peak, flat, peak_map.ravel().astype(np.float64))
    steepest = np.zeros(count, np.float64)
    np.maximum.at(steepest, flat, gradient_map.ravel().astype(np.float64))
    return area, contrast, steepest / np.maximum(peak, 1e-3)


def mark_features(darkness: np.ndarray, candidates: np.ndarray, tile: int = 0, thin_kernel: int = 0,
                  thin_contrast: float = 0.04, smooth: float = 1.0,
                  ignore: np.ndarray | None = None) -> Marks:
    """
    Area, mean contrast and edge sharpness of the candidate marks.

    sharpness = steepest gradient at the mark (within 1 px) / its peak
    darkness, both on the darkness smoothed with sigma `smooth` (paper noise
    would make faint marks look sharp): about 1 / (edge blur) for a step, whatever
    the contrast and wherever the candidate threshold cuts the edge, so
    faint ink is as sharp as dark ink and blurred bleed-through is not.

    thin_kernel > 1 separates thin structures (darker than an opening with
    this kernel: strokes, dots, tide lines) from broad regions (stain lobes,
    thick strokes), so a stroke running through a stain is measured apart
    from the stain; a broad region ignores the gradient next to thin
    structures (those are the strokes' edges). tile > 0 also cuts the marks
    at a tile x tile grid, so a fold line or bleed-through that joins the
    page into one region still gives local features. Gradient and peak are
    not taken from pixels within 5 px of `ignore` (e.g. dark front ink next
    to light marks); a mark lying wholly there has no measurable sharpness
    (NaN), so no rule based on sharpness applies to it.
    """
    candidates = candidates.astype(bool)
    darkness = darkness.astype(np.float32)
    smoothed = cv2.GaussianBlur(darkness, (0, 0), smooth) if smooth > 0 else darkness
    gradient = cv2.dilate(gradient_magnitude(smoothed), np.ones((3, 3), np.uint8))
    peak_map = smoothed
    if thin_kernel > 1:
        kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (thin_kernel, thin_kernel))
        top_hat = darkness - cv2.morphologyEx(darkness, cv2.MORPH_OPEN, kernel)
        thin = candidates & (top_hat >= thin_contrast)
        thin = candidates & (cv2.dilate(thin.astype(np.uint8), np.ones((3, 3), np.uint8)) > 0)
    else:
        thin = candidates
    broad = candidates & ~thin
    near_thin = cv2.dilate(thin.astype(np.uint8), np.ones((7, 7), np.uint8)) > 0
    gradient_map = np.where(broad & near_thin, 0.0, gradient).astype(np.float32)
    if ignore is not None:
        near_ignore = cv2.dilate(ignore.astype(np.uint8), np.ones((11, 11), np.uint8)) > 0
        gradient_map[near_ignore] = 0.0
        peak_map = np.where(near_ignore, darkness, peak_map)

    labels = np.zeros(candidates.shape, np.int32)
    count = 1
    kinds = [np.zeros(1, bool)]
    for mask in (thin, broad):
        pieces, n = _pieces(mask, tile)
        labels[mask] = pieces[mask] + count - 1
        kinds.append(np.full(n - 1, mask is thin))
        count += n - 1
    area, contrast, sharpness = _features(labels, count, darkness, peak_map, gradient_map)
    if ignore is not None:
        outside = np.bincount(labels.ravel(), weights=(~near_ignore).ravel().astype(np.float64), minlength=count)
        sharpness[outside == 0] = np.nan
    return Marks(labels, count, area, contrast, sharpness, np.concatenate(kinds))


def thin_kernel_size(shape: tuple[int, ...], ratio: float = 0.025) -> int:
    """Opening kernel that separates strokes from broad regions: ratio x the short side, at least 7."""
    return odd(max(7, ratio * min(shape[:2])))


def reference_sharpness(marks: Marks, min_contrast: float, min_area: float = 10.0,
                        min_marks: int = 5) -> float | None:
    """Median sharpness of clear ink (contrast >= min_contrast); None when there is too little ink."""
    index = np.flatnonzero((marks.contrast >= min_contrast) & (marks.area >= min_area))
    index = index[index > 0]
    if index.size < min_marks:
        return None
    return float(np.median(marks.sharpness[index]))


def noise_level(values: np.ndarray) -> float:
    """Robust standard deviation (1.4826 x MAD)."""
    if values.size == 0:
        return 0.0
    median = np.median(values)
    return float(1.4826 * np.median(np.abs(values - median)))


@dataclass
class PaperEstimate:
    """Masked background of one grey image (all arrays at working size)."""

    gray: np.ndarray            # float32, working size
    scale: float
    coarse: np.ndarray          # coarse (closing) background
    background: np.ndarray      # interpolated from non-ink pixels
    marks: Marks
    ink: np.ndarray             # marks kept as ink (sharp)
    soft: np.ndarray            # marks with soft edges (stains, smudges)
    reference: float | None     # sharpness of clear ink
    sigma: float


def estimate_paper(gray: np.ndarray, ink_contrast: float = 0.08, coarse_kernel_ratio: float = 0.12,
                   background_sigma_ratio: float = 0.016, working_max_side: int = 800,
                   soft_edge_ratio: float = 0.45, tile_ratio: float = 0.05, max_soft_contrast: float = 0.3,
                   exclude: np.ndarray | None = None) -> PaperEstimate:
    """
    Background of the paper interpolated around ink.

    Marks darker than the coarse background by ink_contrast are ink unless
    their edges are soft (sharpness < soft_edge_ratio x that of clear ink)
    and they are light (mean contrast < max_soft_contrast: a dark mark is
    ink even when light bleed-through or a stain joins it); soft marks stay
    in the background. exclude (working size) adds marks
    that must also stay in the background.
    """
    small, scale = to_working_size(gray, working_max_side)
    small = small.astype(np.float32)
    coarse = coarse_background(small, coarse_kernel_ratio)
    darkness = np.clip(1.0 - small / coarse, 0.0, 1.0)
    candidates = darkness >= ink_contrast
    marks = mark_features(darkness, candidates, tile=tile_size(small.shape, tile_ratio),
                          thin_kernel=thin_kernel_size(small.shape))
    reference = reference_sharpness(marks, min_contrast=max(0.25, 2 * ink_contrast))
    if reference is None:
        soft_labels = np.zeros(marks.count, bool)
    else:
        soft_labels = (marks.sharpness < soft_edge_ratio * reference) & (marks.contrast < max_soft_contrast)
    soft = marks.mask(soft_labels)
    ink = candidates & ~soft
    if exclude is not None:
        ink &= ~exclude
        soft |= exclude & candidates
    sigma = max(2.0, background_sigma_ratio * min(small.shape[:2]))
    weight = ~(cv2.dilate(ink.astype(np.uint8), np.ones((5, 5), np.uint8)) > 0)
    background = normalized_convolution(small, weight, sigma, fallback=coarse)
    background = np.maximum(background, 1.0)
    return PaperEstimate(small, scale, coarse, background, marks, ink, soft, reference, sigma)


def bgr_to_lab(image: np.ndarray) -> np.ndarray:
    """CIE Lab as float32: L 0..100, a and b about -128..127 (8-bit conversion, table based)."""
    lab = cv2.cvtColor(np.ascontiguousarray(image[:, :, :3], dtype=np.uint8), cv2.COLOR_BGR2Lab).astype(np.float32)
    lab[:, :, 0] *= 100.0 / 255.0
    lab[:, :, 1:] -= 128.0
    return lab


def working_lab(colour: np.ndarray, max_side: int, cache: dict | None = None) -> np.ndarray:
    """
    Lab (bgr_to_lab) of the colour image, blurred 3x3 and reduced to
    max_side. cache is a dict that lives for one pipeline run: the grey
    conversion, bleed-through and stain removal use the same colour image,
    so it is converted once. The cached array is read-only.
    """
    key = None
    if cache is not None:
        key = (colour.__array_interface__["data"][0], colour.shape, colour.strides, int(max_side))
        if key in cache:
            return cache[key]
    lab = bgr_to_lab(to_working_size(cv2.GaussianBlur(colour, (3, 3), 0), max_side)[0])
    if cache is not None:
        lab.setflags(write=False)
        cache[key] = lab
    return lab


def stain_like(delta_l: np.ndarray, delta_a: np.ndarray, delta_b: np.ndarray, hue_min: float,
               hue_max: float, chroma_ratio: float, max_darkening: float) -> np.ndarray:
    """
    Colour change of a stain: a little darker and more yellow-brown.

    The hue of (delta_a, delta_b) lies in [hue_min, hue_max] degrees (90 =
    yellow, about 60 = orange-brown), the chroma gained per unit of
    lightness lost is at least chroma_ratio, and the mark is not darker
    than max_darkening (L units).
    """
    hue = np.degrees(np.arctan2(delta_b, delta_a))
    chroma = np.hypot(delta_a, delta_b)
    darkening = np.maximum(-delta_l, 0.0)
    return ((hue >= hue_min) & (hue <= hue_max)
            & (chroma >= chroma_ratio * np.maximum(darkening, 1.0))
            & (darkening <= max_darkening))
