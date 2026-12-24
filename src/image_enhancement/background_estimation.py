"""
Alternative background estimates for background normalization.

normalize_background() (background.py) divides the image by a Gaussian
blur with a fixed 31 px kernel. The blur averages ink into the background
estimate, so wherever a stroke is wider than a fraction of the kernel the
estimate darkens, the division brightens the stroke, and the threshold
hollows it out.

normalize_background_estimated() offers estimates that ignore dark
structures narrower than the kernel:

  morph_close  grey-level closing (dilation then erosion): every dark
               feature narrower than the kernel is replaced by the paper
               around it; the estimate never goes below the image, so text
               is never brightened above its local paper
  median       median filter: features covering less than half of the
               window are removed
  gaussian     the current method, for comparison with an adaptive kernel

and an adaptive kernel size: the larger of a share of the image size
(resolution) and a multiple of the widest typical stroke (estimated from
the distance transform of a local threshold), clamped to a share of the
image size so uneven illumination is still followed.

Large kernels are applied on a downscaled copy (at most working_max_kernel
pixels per kernel side) and the estimate is scaled back; the background is
smooth, so this loses nothing and keeps the cost low.

The default remains the Gaussian blur with the configured kernel; these
alternatives are selected with background_normalization.method and
background_normalization.adaptive_kernel and are for evaluation.
"""

from __future__ import annotations

import cv2
import numpy as np

from src.image_enhancement.utils import is_grayscale, validate_image

BACKGROUND_METHODS = ("gaussian", "morph_close", "median")

DEFAULT_BACKGROUND_OPTIONS = {
    "method": "gaussian",
    "adaptive_kernel": False,
    "resolution_ratio": 0.05,
    "stroke_width_factor": 3.0,
    "max_kernel_ratio": 0.5,
    "working_max_kernel": 31,
}


def _odd(value: float, minimum: int = 3) -> int:
    size = max(minimum, int(round(value)))
    return size if size % 2 == 1 else size + 1


def estimate_max_stroke_width(image: np.ndarray, percentile: float = 99.0) -> float:
    """
    Width of the widest typical strokes of a grey document image.

    Ink is found with a local mean threshold over a quarter of the short
    side: wide enough not to hollow thick strokes itself, local enough to
    follow shading. For every ink component of plausible size the width is
    twice its largest distance-transform value. The given percentile over
    components is returned, so a few thick strokes count but a single blot
    does not.
    """
    height, width = image.shape[:2]
    block = _odd(min(height, width) / 4, minimum=15)
    ink = cv2.adaptiveThreshold(image, 1, cv2.ADAPTIVE_THRESH_MEAN_C, cv2.THRESH_BINARY_INV, block, 10)
    count, labels, stats, _ = cv2.connectedComponentsWithStats(ink, connectivity=8)
    if count <= 1:
        return 0.0
    distance = cv2.distanceTransform(ink, cv2.DIST_L2, 3)
    widest = np.zeros(count, np.float32)
    np.maximum.at(widest, labels.ravel(), distance.ravel())
    areas = stats[:, cv2.CC_STAT_AREA]
    plausible = (areas >= 4) & (areas <= 0.2 * height * width)
    plausible[0] = False
    if not plausible.any():
        return 0.0
    return float(2.0 * np.percentile(widest[plausible], percentile))


def adaptive_kernel_size(
    image: np.ndarray,
    resolution_ratio: float,
    stroke_width_factor: float,
    max_kernel_ratio: float,
) -> tuple[int, float]:
    """(kernel size, estimated widest stroke width) for one image."""
    short_side = min(image.shape[:2])
    stroke = estimate_max_stroke_width(image)
    kernel = max(resolution_ratio * short_side, stroke_width_factor * stroke)
    kernel = min(kernel, max_kernel_ratio * short_side)
    return _odd(kernel), stroke


def estimate_background(
    image: np.ndarray,
    kernel_size: int,
    method: str = "morph_close",
    working_max_kernel: int = 31,
) -> np.ndarray:
    """Background estimate of a grey image with the given method and kernel."""
    if method not in BACKGROUND_METHODS:
        raise ValueError(f"method must be one of {list(BACKGROUND_METHODS)}.")
    if method == "gaussian":
        return cv2.GaussianBlur(image, (kernel_size, kernel_size), 0)

    height, width = image.shape[:2]
    factor = max(1.0, kernel_size / float(working_max_kernel))
    if factor > 1.0:
        small = cv2.resize(
            image,
            (max(1, int(round(width / factor))), max(1, int(round(height / factor)))),
            interpolation=cv2.INTER_AREA,
        )
        small_kernel = _odd(kernel_size / factor)
    else:
        small, small_kernel = image, kernel_size

    if method == "morph_close":
        element = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (small_kernel, small_kernel))
        estimate = cv2.morphologyEx(small, cv2.MORPH_CLOSE, element)
        # closing leaves flat plateaus; a light blur removes their edges
        estimate = cv2.GaussianBlur(estimate, (_odd(small_kernel / 2), _odd(small_kernel / 2)), 0)
    else:
        estimate = cv2.medianBlur(small, small_kernel)

    if factor > 1.0:
        estimate = cv2.resize(estimate, (width, height), interpolation=cv2.INTER_LINEAR)
    if method == "morph_close":
        # a closing is never darker than the image; keep that after the blur
        estimate = np.maximum(estimate, image)
    return estimate


def normalize_background_estimated(
    image: np.ndarray,
    kernel_size: int = 31,
    method: str = "morph_close",
    adaptive_kernel: bool = False,
    resolution_ratio: float = 0.05,
    stroke_width_factor: float = 3.0,
    max_kernel_ratio: float = 0.5,
    working_max_kernel: int = 31,
) -> tuple[np.ndarray, dict]:
    """
    Divide a grey image by its background estimate.

    Returns the normalized image and the parameters actually used
    (method, kernel_size, stroke_width), numbers only.
    """
    validate_image(image)
    if not is_grayscale(image):
        raise ValueError("Background normalization requires a grayscale image.")
    gray = image.squeeze(axis=2) if image.ndim == 3 else image

    stroke = None
    if adaptive_kernel:
        kernel_size, stroke = adaptive_kernel_size(gray, resolution_ratio, stroke_width_factor, max_kernel_ratio)
    elif kernel_size <= 1 or kernel_size % 2 == 0:
        raise ValueError("kernel_size must be an odd integer greater than one.")

    background = estimate_background(gray, kernel_size, method=method, working_max_kernel=working_max_kernel)
    normalized = cv2.divide(gray, background, scale=255)
    return normalized, {"method": method, "kernel_size": int(kernel_size), "stroke_width": stroke}
