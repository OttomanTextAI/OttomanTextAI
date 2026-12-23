"""
Alternative local thresholds with a window adapted to the page.

The current methods (threshold.py) stay unchanged: Otsu (one global
threshold) and OpenCV's adaptive Gaussian threshold with a fixed block
(51, or 31 for delicate). A fixed block narrower than about twice a stroke
hollows the stroke: inside it the local mean is the ink itself.

Methods here (m, s: local mean and standard deviation in a window w):

  gaussian    OpenCV adaptive Gaussian threshold, T = gaussian mean - C
  sauvola     T = m * (1 + k * (s / R - 1))                (Sauvola 2000)
  wolf        T = (1 - k) * m + k * M + k * s / S * (m - M)
              M = darkest grey of the page, S = largest s  (Wolf & Jolion 2004)
  hysteresis  certain ink: a strict Sauvola threshold, optionally also
              pixels hysteresis_contrast grey levels below the local mean
              (0 = off; measured: it turns CLAHE-enhanced stains into ink);
              candidate ink: a lenient Sauvola threshold. Candidate components are kept only
              when they contain certain ink: faint parts of a stroke stay
              attached, texture specks and pale stains drop.
  hybrid      two scales: adaptive Gaussian (mean - constant) in a small
              window of line_factor * line height finds thin and faint
              strokes, Sauvola in the large window fills wide strokes; the
              union is ink.

Window: fixed (window), or adapted (adaptive_window=True) to the page as
max(min_window, line_factor * line height, stroke_factor * widest stroke),
odd and at most max_window_ratio of the short side. Line height and stroke
widths are estimated from a coarse local threshold of the same image.

Selected with the local_threshold stage (method != "none"); the default
"none" keeps the configured Otsu/adaptive threshold.
"""

from __future__ import annotations

import cv2
import numpy as np

from src.image_enhancement.utils import is_grayscale, validate_image

LOCAL_METHODS = ("gaussian", "sauvola", "wolf", "hysteresis", "hybrid", "multi", "trust")

DEFAULT_LOCAL_THRESHOLD = {
    "method": "none",
    "window": 51,
    "adaptive_window": True,
    "min_window": 15,
    "line_factor": 1.5,
    "stroke_factor": 3.0,
    "max_window_ratio": 0.5,
    "constant": 10.0,
    "sauvola_k": 0.2,
    "sauvola_r": 128.0,
    "wolf_k": 0.5,
    "hysteresis_strong_k": 0.3,
    "hysteresis_weak_k": 0.05,
    "hysteresis_contrast": 0.0,
}


def _odd(value: float, minimum: int = 3) -> int:
    size = max(minimum, int(round(value)))
    return size if size % 2 == 1 else size + 1


def estimate_text_geometry(gray: np.ndarray) -> dict:
    """
    Line height and stroke widths of a grey page, numbers only.

    A local mean threshold over a quarter of the short side (wide enough
    not to hollow thick strokes, local enough for shading) gives the ink.
    line_height: area-weighted median height of the ink components;
    stroke_width: 2 * area / boundary of all ink; max_stroke_width: 99th
    percentile over components of twice their largest distance to paper.
    """
    height, width = gray.shape
    block = _odd(min(height, width) / 4, minimum=15)
    ink = cv2.adaptiveThreshold(gray, 1, cv2.ADAPTIVE_THRESH_MEAN_C, cv2.THRESH_BINARY_INV, block, 10)
    count, labels, stats, _ = cv2.connectedComponentsWithStats(ink, connectivity=8)
    if count <= 1:
        return {"line_height": None, "stroke_width": None, "max_stroke_width": None}
    areas = stats[1:, cv2.CC_STAT_AREA].astype(np.float64)
    heights = stats[1:, cv2.CC_STAT_HEIGHT].astype(np.float64)
    plausible = (areas >= 4) & (areas <= 0.2 * height * width)
    if not plausible.any():
        return {"line_height": None, "stroke_width": None, "max_stroke_width": None}
    order = np.argsort(heights[plausible])
    cumulative = np.cumsum(areas[plausible][order])
    line_height = float(heights[plausible][order][np.searchsorted(cumulative, cumulative[-1] / 2.0)])

    eroded = cv2.erode(ink, cv2.getStructuringElement(cv2.MORPH_CROSS, (3, 3)),
                       borderType=cv2.BORDER_CONSTANT, borderValue=0)
    boundary = max(1, int(np.count_nonzero(ink & (eroded == 0))))
    stroke_width = 2.0 * float(ink.sum()) / boundary

    distance = cv2.distanceTransform(ink, cv2.DIST_L2, 3)
    widest = np.zeros(count, np.float32)
    np.maximum.at(widest, labels.ravel(), distance.ravel())
    max_stroke = float(2.0 * np.percentile(widest[1:][plausible], 99))
    return {"line_height": line_height, "stroke_width": stroke_width, "max_stroke_width": max_stroke}


def choose_window(gray: np.ndarray, window: int = 51, adaptive_window: bool = True, min_window: int = 15,
                  line_factor: float = 1.5, stroke_factor: float = 3.0,
                  max_window_ratio: float = 0.5) -> tuple[int, dict]:
    """(window size, geometry) for one page; the fixed window when not adaptive."""
    if not adaptive_window:
        return int(window), {}
    geometry = estimate_text_geometry(gray)
    if geometry["line_height"] is None:
        return int(window), geometry
    size = max(min_window, line_factor * geometry["line_height"], stroke_factor * geometry["max_stroke_width"])
    size = min(size, max_window_ratio * min(gray.shape))
    return _odd(size), geometry


def _local_mean_std(gray: np.ndarray, window: int) -> tuple[np.ndarray, np.ndarray]:
    values = gray.astype(np.float32)
    mean = cv2.boxFilter(values, cv2.CV_32F, (window, window), borderType=cv2.BORDER_REFLECT)
    square = cv2.boxFilter(values * values, cv2.CV_32F, (window, window), borderType=cv2.BORDER_REFLECT)
    std = np.sqrt(np.maximum(square - mean * mean, 0.0))
    return mean, std


def sauvola_threshold(gray: np.ndarray, window: int, k: float = 0.2, r: float = 128.0) -> np.ndarray:
    mean, std = _local_mean_std(gray, window)
    return mean * (1.0 + k * (std / r - 1.0))


def wolf_threshold(gray: np.ndarray, window: int, k: float = 0.5) -> np.ndarray:
    mean, std = _local_mean_std(gray, window)
    darkest = float(gray.min())
    largest_std = max(1e-6, float(std.max()))
    return (1.0 - k) * mean + k * darkest + k * (std / largest_std) * (mean - darkest)


def _binary(ink: np.ndarray) -> np.ndarray:
    return np.where(ink, 0, 255).astype(np.uint8)


def apply_local_threshold(
    image: np.ndarray,
    method: str = "sauvola",
    window: int = 51,
    adaptive_window: bool = True,
    min_window: int = 15,
    line_factor: float = 1.5,
    stroke_factor: float = 3.0,
    max_window_ratio: float = 0.5,
    constant: float = 10.0,
    sauvola_k: float = 0.2,
    sauvola_r: float = 128.0,
    wolf_k: float = 0.5,
    hysteresis_strong_k: float = 0.3,
    hysteresis_weak_k: float = 0.05,
    hysteresis_contrast: float = 0.0,
    ink_margin: float = 24.,
    confidence: np.ndarray | None = None,
) -> tuple[np.ndarray, dict]:
    """
    Binarize a grey image (text 0, paper 255) with a local method.

    Returns (binary image, info) where info holds the window and the page
    geometry, numbers only.
    """
    validate_image(image)
    if not is_grayscale(image):
        raise ValueError("Thresholding requires a grayscale image.")
    if method not in LOCAL_METHODS:
        raise ValueError(f"method must be one of {list(LOCAL_METHODS)}.")
    gray = image.squeeze(axis=2) if image.ndim == 3 else image
    if method in ("multi", "trust"):
        from .ink_threshold import binarize
        if method == "trust" and confidence is None:
            raise ValueError("trust requires a registered confidence map")
        result, sizes, _ = binarize(gray, margin=ink_margin,
                                     confidence=confidence if method == "trust" else None)
        return result, dict(small=sizes[0], medium=sizes[1], large=sizes[2], margin=ink_margin)
    if window <= 1 or window % 2 == 0:
        raise ValueError("window must be an odd integer greater than one.")
    if method == "hysteresis" and hysteresis_weak_k > hysteresis_strong_k:
        raise ValueError("hysteresis_weak_k must not exceed hysteresis_strong_k "
                         "(a larger k is the stricter threshold).")

    size, geometry = choose_window(gray, window, adaptive_window, min_window, line_factor, stroke_factor,
                                   max_window_ratio)
    info = {"method": method, "window": size, **geometry}

    if method == "gaussian":
        binary = cv2.adaptiveThreshold(gray, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY,
                                       size, constant)
        return binary, info
    if method == "sauvola":
        return _binary(gray < sauvola_threshold(gray, size, sauvola_k, sauvola_r)), info
    if method == "wolf":
        return _binary(gray < wolf_threshold(gray, size, wolf_k)), info

    if method == "hybrid":
        line_height = geometry.get("line_height") if adaptive_window else None
        small = _odd(max(min_window, line_factor * line_height)) if line_height else min(size, 31) | 1
        small = min(small, size)
        fine = cv2.adaptiveThreshold(gray, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY,
                                     small, constant) == 0
        info["small_window"] = small
        return _binary(fine | (gray < sauvola_threshold(gray, size, sauvola_k, sauvola_r))), info

    strong = gray < sauvola_threshold(gray, size, hysteresis_strong_k, sauvola_r)
    if hysteresis_contrast > 0:
        mean, _ = _local_mean_std(gray, size)
        strong |= gray < mean - hysteresis_contrast
    weak = (gray < sauvola_threshold(gray, size, hysteresis_weak_k, sauvola_r)) | strong
    count, labels = cv2.connectedComponents(weak.astype(np.uint8), connectivity=8)
    anchored = np.bincount(labels[strong], minlength=count) > 0
    anchored[0] = False
    return _binary(anchored[labels]), info
