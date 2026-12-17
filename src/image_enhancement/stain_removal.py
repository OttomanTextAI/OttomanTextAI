"""
Alternatives to suppress_stains() (background.py), for evaluation only.

  legacy  suppress_stains(): closing with a fixed kernel, then division. Kept
          unchanged as the default and the reference.
  masked  grey only, no colour needed: the paper background is interpolated
          from pixels that are not ink (paper_background.py). Marks with soft
          edges (stains, smudges) stay in the background and are divided
          away; sharp marks (ink, also strokes wider than any kernel, faint
          characters, dots) are not.
  lab     masked plus colour (CIE Lab). A mark whose colour change from its
          surroundings is that of a stain (darker and more yellow-brown) is
          background even when its edge is fairly sharp (tide lines), unless
          it is as sharp as ink. Marks of another colour than the paper
          (rubrics, faded headings) are darkened by their chroma difference,
          so they survive the grey conversion. Grey input: same as masked.

colour_contrast_gray() is the colour part alone, as a grey conversion: the
luminance, with coloured sharp marks darkened by their chroma difference.
"""

from __future__ import annotations

from typing import Any

import cv2
import numpy as np

from src.image_enhancement.paper_background import (
    estimate_paper,
    mark_features,
    normalized_convolution,
    reference_sharpness,
    stain_like,
    thin_kernel_size,
    tile_size,
    to_full_size,
    working_lab,
)
from src.image_enhancement.utils import is_grayscale, validate_image

STAIN_METHODS = ("legacy", "masked", "lab")

DEFAULT_STAIN_OPTIONS: dict[str, Any] = {
    "method": "legacy",
    "kernel_size": 31,                 # legacy only
    "ink_contrast": 0.08,              # darker than the coarse background by this share: a mark
    "coarse_kernel_ratio": 0.12,       # coarse closing kernel / short side (wider than thick strokes)
    "background_sigma_ratio": 0.016,   # interpolation sigma / short side
    "working_max_side": 800,           # larger images are measured on a downscaled copy
    "soft_edge_ratio": 0.45,           # sharpness below this x clear ink: stain, not ink
    "tile_ratio": 0.05,                # marks are measured in cells of this x the short side
    "max_soft_contrast": 0.3,          # darker marks are ink even with soft edges
    "stain_edge_ratio": 0.5,           # lab: thin stain-coloured marks below this x clear ink: stain
    "stain_hue_min": 35.0,             # lab: hue range of a stain's colour change (degrees, a*b*)
    "stain_hue_max": 115.0,
    "stain_chroma_ratio": 0.3,         # lab: chroma gained per unit of lightness lost
    "max_stain_darkening": 30.0,       # lab: darker marks (L units) are ink whatever their colour
    "chroma_contrast": 8.0,            # lab: chroma difference that makes a mark (a*b* units)
    "colour_gain": 8.0,                # lab: grey levels of darkening per unit of chroma difference
}

_ESTIMATE_KEYS = ("ink_contrast", "coarse_kernel_ratio", "background_sigma_ratio", "working_max_side",
                  "soft_edge_ratio", "tile_ratio", "max_soft_contrast")


def _gray(image: np.ndarray) -> np.ndarray:
    validate_image(image)
    if not is_grayscale(image):
        raise ValueError("Stain removal requires a grayscale image (colour goes in colour_image).")
    return image.squeeze(axis=2) if image.ndim == 3 else image


def _colour(colour_image: np.ndarray | None, shape: tuple[int, int]) -> np.ndarray | None:
    """The colour image if it is usable (3 channels, same size, not grey), else None."""
    if colour_image is None or colour_image.ndim != 3 or colour_image.shape[2] < 3:
        return None
    if colour_image.shape[:2] != tuple(shape):
        raise ValueError("colour_image must have the size of the grey image.")
    colour_image = colour_image[:, :, :3]
    if is_grayscale(colour_image) or (np.array_equal(colour_image[:, :, 0], colour_image[:, :, 1])
                                      and np.array_equal(colour_image[:, :, 1], colour_image[:, :, 2])):
        return None
    return colour_image


def _divide(gray: np.ndarray, background_small: np.ndarray) -> np.ndarray:
    background = to_full_size(background_small, gray.shape)
    return cv2.divide(gray.astype(np.float32), np.maximum(background, 1.0), scale=255).clip(0, 255).astype(np.uint8)


def _colour_marks(gray: np.ndarray, colour: np.ndarray, options: dict[str, Any], lab_cache: dict | None = None):
    """
    Marks found in colour as well as in luminance, classified.

    Returns the luminance estimate, the working-size Lab image, its
    interpolated background, the ink and stain masks (working size) and the
    per-pixel chroma difference.
    """
    estimate = estimate_paper(gray, **{key: options[key] for key in _ESTIMATE_KEYS})
    lab = working_lab(colour, options["working_max_side"], lab_cache)
    weight = ~(cv2.dilate((estimate.ink | estimate.soft).astype(np.uint8), np.ones((5, 5), np.uint8)) > 0)
    lab_background = normalized_convolution(lab, weight, estimate.sigma,
                                            fallback=np.broadcast_to(np.median(lab[weight], axis=0),
                                                                     lab.shape))
    delta = lab - lab_background
    chroma = np.hypot(delta[:, :, 1], delta[:, :, 2])
    lightness = np.clip(-delta[:, :, 0], 0.0, None)
    candidates = (estimate.marks.labels > 0) | (chroma >= options["chroma_contrast"])
    # contrast of a mark in colour as well as lightness, scaled like the grey darkness (0..1)
    darkness = np.sqrt(lightness ** 2 + chroma ** 2) / 100.0
    marks = mark_features(darkness, candidates, tile=tile_size(darkness.shape, options["tile_ratio"]),
                          thin_kernel=thin_kernel_size(darkness.shape))
    count = marks.count
    flat = marks.labels.ravel()
    area = np.maximum(marks.area, 1.0)
    mean = [np.bincount(flat, weights=delta[:, :, c].ravel().astype(np.float64), minlength=count) / area
            for c in range(3)]
    stain_coloured = stain_like(mean[0], mean[1], mean[2], options["stain_hue_min"], options["stain_hue_max"],
                                options["stain_chroma_ratio"], options["max_stain_darkening"])
    reference = reference_sharpness(marks, min_contrast=0.25)
    if reference is None:
        stain_labels = np.zeros(count, bool)
    else:
        soft = ((marks.sharpness < options["soft_edge_ratio"] * reference)
                & (marks.contrast < options["max_soft_contrast"]))
        # broad stain-coloured regions are stains; thin ones (tide lines) only when
        # clearly softer than ink, so faded coloured writing stays
        stain_labels = soft | (stain_coloured & (~marks.thin
                                                 | (marks.sharpness < options["stain_edge_ratio"] * reference)))
    stain_labels[0] = False
    ink_labels = ~stain_labels
    ink_labels[0] = False
    info = {
        "marks": int(count - 1),
        "stain_marks": int(stain_labels.sum()),
        "reference_sharpness": None if reference is None else round(reference, 3),
    }
    return estimate, marks.mask(ink_labels), marks.mask(stain_labels), chroma, info


def _darken_colour_marks(result: np.ndarray, ink: np.ndarray, chroma: np.ndarray, gain: float,
                         minimum: float) -> np.ndarray:
    darkening = np.where(ink, np.clip(chroma - minimum / 2.0, 0.0, None) * gain, 0.0).astype(np.float32)
    darkening = to_full_size(darkening, result.shape)
    return np.minimum(result.astype(np.float32), 255.0 - darkening).clip(0, 255).astype(np.uint8)


def suppress_stains_alternative(image: np.ndarray, colour_image: np.ndarray | None = None,
                                method: str = "masked", lab_cache: dict | None = None,
                                **options: Any) -> tuple[np.ndarray, dict]:
    """
    Stain-suppressed grey image and a short report (no image content).

    image is the grey image of the pipeline; colour_image (same size) is used
    by "lab" only. "legacy" is not handled here: call suppress_stains().
    lab_cache: see paper_background.working_lab.
    """
    gray = _gray(image)
    if method not in ("masked", "lab"):
        raise ValueError(f"unknown stain removal method: {method!r}")
    unknown = set(options) - set(DEFAULT_STAIN_OPTIONS)
    if unknown:
        raise ValueError(f"unknown stain removal options: {sorted(unknown)}")
    settings = {**DEFAULT_STAIN_OPTIONS, **options}
    colour = _colour(colour_image, gray.shape) if method == "lab" else None
    if colour is None:
        estimate = estimate_paper(gray, **{key: settings[key] for key in _ESTIMATE_KEYS})
        info = {"method": "masked" if method == "masked" else "lab (grey input: masked)",
                "soft_marks_pixels": int(estimate.soft.sum()), "ink_pixels": int(estimate.ink.sum())}
        return _divide(gray, estimate.background), info
    estimate, ink, stains, chroma, info = _colour_marks(gray, colour, settings, lab_cache)
    weight = ~(cv2.dilate(ink.astype(np.uint8), np.ones((5, 5), np.uint8)) > 0)
    background = np.maximum(normalized_convolution(estimate.gray, weight, estimate.sigma,
                                                   fallback=estimate.coarse), 1.0)
    result = _divide(gray, background)
    result = _darken_colour_marks(result, ink, chroma, settings["colour_gain"], settings["chroma_contrast"])
    info.update({"method": "lab", "stain_pixels": int(stains.sum()), "ink_pixels": int(ink.sum())})
    return result, info


def colour_contrast_gray(colour_image: np.ndarray, lab_cache: dict | None = None,
                         **options: Any) -> tuple[np.ndarray, dict]:
    """
    Grey conversion that keeps coloured marks: luminance (cv2 BGR2GRAY),
    then sharp marks of a colour other than the paper's are darkened by
    their chroma difference. Stains are not darkened. Grey input: plain
    luminance.
    """
    validate_image(colour_image)
    unknown = set(options) - set(DEFAULT_STAIN_OPTIONS)
    if unknown:
        raise ValueError(f"unknown colour contrast options: {sorted(unknown)}")
    settings = {**DEFAULT_STAIN_OPTIONS, **options}
    if colour_image.ndim == 2 or colour_image.shape[2] == 1:
        gray = colour_image.squeeze(axis=2) if colour_image.ndim == 3 else colour_image
        return gray.copy(), {"method": "colour_contrast (grey input: luminance)"}
    bgr = colour_image[:, :, :3]
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    colour = _colour(bgr, gray.shape)
    if colour is None:
        return gray, {"method": "colour_contrast (grey input: luminance)"}
    _, ink, _, chroma, info = _colour_marks(gray, colour, settings, lab_cache)
    info["method"] = "colour_contrast"
    return _darken_colour_marks(gray, ink, chroma, settings["colour_gain"], settings["chroma_contrast"]), info
