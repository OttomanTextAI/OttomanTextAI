"""
Alternative deskew: angle confidence, projection-profile estimate, no
rotation for tiny angles, expanded canvas and paper-tone fill.

deskew_image() (deskew.py) estimates the angle from text-line contours,
always rotates, keeps the canvas size (ink in the corners is cut off) and
fills the uncovered corners with pure white. deskew_image_robust():

  estimate   "contour"     the current contour estimate, with a confidence
                           from the number of lines, the share of lines
                           that agree and their angular spread
             "projection"  the angle whose horizontal projection profile
                           of the ink (central disc of the page) is
                           sharpest - text lines become narrow peaks -
                           with a confidence from how much the best angle
                           stands out
             "auto"        contour, refined by the projection profile near
                           its angle; projection alone when the contour
                           estimate fails or its confidence is low; no
                           rotation when neither is confident
  rotate     only when |angle| >= min_angle (default 0.3 degrees): straight
             pages are returned unchanged, pixel for pixel
  canvas     "expand": the output grows so that the whole rotated page fits
             (no ink is cut off); "same": the current behaviour
  fill       "paper": uncovered corners get the estimated paper colour
             (median of the background pixels); "white": 255

Selected with the deskew stage parameters (method = "robust"); the default
is method = "legacy", which runs deskew_image() unchanged. Perspective
correction is not touched.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

import cv2
import numpy as np

from src.image_enhancement import deskew as legacy
from src.image_enhancement.enhance import convert_to_grayscale
from src.image_enhancement.utils import validate_image
from src.image_enhancement.geometry_trace import record

DEFAULT_ROBUST_DESKEW = {
    "estimator": "auto",
    "min_angle": 0.3,
    "canvas": "expand",
    "fill": "paper",
    "min_confidence": 0.5,
    "max_angle": 15.0,
    "refine": True,
}


@dataclass
class SkewEstimate:
    """Correction angle (degrees, as deskew_image uses it) and how sure it is."""

    angle: float
    confidence: float
    method: str
    details: dict = field(default_factory=dict)


# --- contour estimate with confidence ---------------------------------------------------

def estimate_skew_contour(image: np.ndarray) -> SkewEstimate:
    """
    The current contour-based estimate plus a confidence in [0, 1]:
    min(1, lines / 6) * agreeing share of line width * (1 - spread / 1 deg).
    Raises ValueError like estimate_skew_angle() when too few lines exist.
    """
    validate_image(image)
    binary = legacy._create_binary_foreground(image)
    contours = legacy._find_text_line_contours(legacy._connect_text_characters(binary))
    measurements = legacy._collect_text_line_measurements(contours, binary.shape)
    if len(measurements) < legacy._MINIMUM_TEXT_LINE_COUNT:
        raise ValueError("too few text lines for a contour estimate")
    inliers = legacy._remove_measurement_outliers(measurements)
    angle = legacy._calculate_weighted_median(inliers)
    angles = np.array([a for a, _ in inliers], np.float64)
    weights = np.array([w for _, w in inliers], np.float64)
    spread = float(np.average(np.abs(angles - angle), weights=weights))
    agreeing = float(weights.sum() / sum(w for _, w in measurements))
    confidence = min(1.0, len(inliers) / 6.0) * agreeing * max(0.0, 1.0 - spread / 1.0)
    return SkewEstimate(angle, float(confidence), "contour",
                        {"lines": len(measurements), "inliers": len(inliers), "spread": spread})


# --- projection-profile estimate ------------------------------------------------------------

def _projection_foreground(image: np.ndarray, max_side: int = 900) -> np.ndarray:
    gray = convert_to_grayscale(image)
    height, width = gray.shape
    factor = min(1.0, max_side / float(max(height, width)))
    if factor < 1.0:
        gray = cv2.resize(gray, (max(1, int(width * factor)), max(1, int(height * factor))),
                          interpolation=cv2.INTER_AREA)
    block = max(15, (min(gray.shape) // 16) | 1)
    ink = cv2.adaptiveThreshold(gray, 255, cv2.ADAPTIVE_THRESH_MEAN_C, cv2.THRESH_BINARY_INV, block, 10)
    # only the central disc counts: rotating it never moves ink out of the
    # frame, so no angle is favoured just because the corners stay inside
    height, width = ink.shape
    ys, xs = np.ogrid[:height, :width]
    radius = 0.5 * min(height, width) - 2
    disc = (xs - (width - 1) / 2.0) ** 2 + (ys - (height - 1) / 2.0) ** 2 <= radius ** 2
    ink = np.where(disc, ink, 0).astype(np.float32) / 255.0
    # a light blur makes the score independent of how rotation resamples the
    # pixel grid (otherwise 0 degrees is favoured even on pure noise)
    return cv2.GaussianBlur(ink, (5, 5), 1.2)


def _profile_score(ink: np.ndarray, angle: float) -> float:
    height, width = ink.shape
    matrix = cv2.getRotationMatrix2D((width / 2.0, height / 2.0), angle, 1.0)
    rotated = cv2.warpAffine(ink, matrix, (width, height), flags=cv2.INTER_LINEAR,
                             borderMode=cv2.BORDER_CONSTANT, borderValue=0)
    profile = rotated.sum(axis=1)
    return float(np.sum(np.diff(profile) ** 2))


def estimate_skew_projection(
    image: np.ndarray,
    max_angle: float = 15.0,
    center: float = 0.0,
    search: float | None = None,
) -> SkewEstimate:
    """
    Correction angle that makes the horizontal ink profile sharpest.

    Coarse search in 0.5 degree steps over center +- search (default
    +- max_angle), then 0.05 degree steps around the best angle. The
    confidence is (best - median score) / best over the coarse search,
    0 for a page without structure.
    """
    validate_image(image)
    ink = _projection_foreground(image)
    if ink.sum() < 50:
        return SkewEstimate(0.0, 0.0, "projection", {"reason": "no ink"})
    search = max_angle if search is None else search
    coarse = np.arange(center - search, center + search + 1e-9, 0.5)
    scores = np.array([_profile_score(ink, a) for a in coarse])
    best = float(coarse[int(np.argmax(scores))])
    fine = np.arange(best - 0.5, best + 0.5 + 1e-9, 0.05)
    fine_scores = np.array([_profile_score(ink, a) for a in fine])
    angle = float(fine[int(np.argmax(fine_scores))])
    peak = float(fine_scores.max())
    confidence = 0.0 if peak <= 0 else float(np.clip((peak - np.median(scores)) / peak, 0.0, 1.0))
    return SkewEstimate(angle, confidence, "projection", {"searched": [float(coarse[0]), float(coarse[-1])]})


# --- combined estimate -------------------------------------------------------------------------

def estimate_skew(
    image: np.ndarray,
    estimator: str = "auto",
    min_confidence: float = 0.5,
    max_angle: float = 15.0,
    refine: bool = True,
) -> SkewEstimate:
    """Skew estimate with the chosen estimator (see the module docstring)."""
    if estimator == "contour":
        try:
            return estimate_skew_contour(image)
        except ValueError:
            return SkewEstimate(0.0, 0.0, "contour", {"reason": "too few lines"})
    if estimator == "projection":
        return estimate_skew_projection(image, max_angle=max_angle)
    if estimator != "auto":
        raise ValueError("estimator must be 'contour', 'projection' or 'auto'.")

    try:
        contour = estimate_skew_contour(image)
    except ValueError:
        contour = None
    if contour is not None and contour.confidence >= min_confidence and abs(contour.angle) <= max_angle:
        if not refine:
            return contour
        refined = estimate_skew_projection(image, max_angle=max_angle, center=contour.angle, search=1.5)
        return SkewEstimate(refined.angle, contour.confidence, "contour+projection",
                            {"contour_angle": contour.angle, **contour.details})
    projection = estimate_skew_projection(image, max_angle=max_angle)
    if projection.confidence >= min_confidence:
        return SkewEstimate(projection.angle, projection.confidence, "projection",
                            {"contour_confidence": None if contour is None else contour.confidence})
    return SkewEstimate(0.0, max(projection.confidence, 0.0 if contour is None else contour.confidence),
                        "none", {"reason": "low confidence"})


# --- rotation ----------------------------------------------------------------------------------------

def estimate_paper_colour(image: np.ndarray):
    """Median colour of the background (pixels brighter than the Otsu threshold)."""
    gray = convert_to_grayscale(image)
    level, _ = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    paper = gray > level
    if not paper.any():
        paper = np.ones_like(gray, bool)
    if image.ndim == 2:
        return float(np.median(gray[paper]))
    return tuple(float(np.median(image[:, :, c][paper])) for c in range(image.shape[2]))


def rotate_image(image: np.ndarray, angle: float, canvas: str = "expand", fill: str = "paper") -> np.ndarray:
    """Rotate about the centre; expand the canvas and/or fill with the paper colour."""
    if canvas not in ("expand", "same"):
        raise ValueError("canvas must be 'expand' or 'same'.")
    if fill not in ("paper", "white"):
        raise ValueError("fill must be 'paper' or 'white'.")
    height, width = image.shape[:2]
    matrix = cv2.getRotationMatrix2D((width / 2.0, height / 2.0), angle, 1.0)
    out_w, out_h = width, height
    if canvas == "expand":
        cos, sin = abs(math.cos(math.radians(angle))), abs(math.sin(math.radians(angle)))
        # +4: two pixels per side, so the eroded rotation border never
        # covers ink that touched the input border
        out_w = int(math.ceil(width * cos + height * sin)) + 4
        out_h = int(math.ceil(width * sin + height * cos)) + 4
        matrix[0, 2] += (out_w - width) / 2.0
        matrix[1, 2] += (out_h - height) / 2.0
    if fill == "paper":
        colour = estimate_paper_colour(image)
    else:
        colour = 255.0 if image.ndim == 2 else (255.0,) * image.shape[2]
    rotated = cv2.warpAffine(image, matrix, (out_w, out_h), flags=cv2.INTER_LINEAR,
                             borderMode=cv2.BORDER_CONSTANT, borderValue=colour)
    valid = cv2.warpAffine(np.full((height, width), 255, np.uint8), matrix, (out_w, out_h),
                           flags=cv2.INTER_NEAREST, borderMode=cv2.BORDER_CONSTANT, borderValue=0)
    valid = cv2.erode(valid, np.ones((3, 3), np.uint8))
    fill_value = np.round(np.asarray(colour)).astype(image.dtype)
    rotated[valid == 0] = fill_value
    record(matrix)
    return rotated


def deskew_image_robust(
    image: np.ndarray,
    angle: float | None = None,
    estimator: str = "auto",
    min_angle: float = 0.3,
    canvas: str = "expand",
    fill: str = "paper",
    min_confidence: float = 0.5,
    max_angle: float = 15.0,
    refine: bool = True,
) -> tuple[np.ndarray, dict]:
    """
    Deskew with the robust options. Returns (image, info); info holds
    numbers only (angle, confidence, estimator used, rotated or not).
    Below min_angle the input itself is returned (same object), unchanged.
    """
    validate_image(image)
    if angle is None:
        estimate = estimate_skew(image, estimator=estimator, min_confidence=min_confidence,
                                 max_angle=max_angle, refine=refine)
    else:
        estimate = SkewEstimate(float(angle), 1.0, "given")
    info = {"angle": estimate.angle, "confidence": estimate.confidence, "estimator": estimate.method,
            "rotated": False}
    if abs(estimate.angle) < min_angle:
        return image, info
    info["rotated"] = True
    return rotate_image(image, estimate.angle, canvas=canvas, fill=fill), info
