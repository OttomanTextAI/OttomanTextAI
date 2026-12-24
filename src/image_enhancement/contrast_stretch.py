"""
Alternative to CLAHE (enhance.apply_clahe), for evaluation only.

background_stretch: the grey image is divided by its masked paper
background (paper_background.py), so stains with soft edges and uneven
light become paper. Darkness within `deadband` x the paper noise maps to
white, so paper texture is not amplified; darkness from there up to the
level of the front ink (ink_percentile of the ink marks) is stretched to the
full range with a gamma below one, which strengthens faint ink most.
CLAHE instead equalises every tile, texture and stains included.
"""

from __future__ import annotations

from typing import Any

import numpy as np

from src.image_enhancement.paper_background import estimate_paper, noise_level, to_full_size
from src.image_enhancement.utils import is_grayscale, validate_image

CONTRAST_METHODS = ("clahe", "background_stretch")

DEFAULT_CONTRAST_OPTIONS: dict[str, Any] = {
    "method": "clahe",
    "deadband": 3.0,            # x paper noise: darker than this is ink, lighter is paper
    "gamma": 0.75,              # < 1 strengthens faint ink
    "ink_percentile": 90.0,     # darkness of the front ink mapped to black
    "ink_contrast": 0.08,
    "coarse_kernel_ratio": 0.12,
    "background_sigma_ratio": 0.016,
    "working_max_side": 800,
    "soft_edge_ratio": 0.45,
    "tile_ratio": 0.05,
    "max_soft_contrast": 0.3,
}

_ESTIMATE_KEYS = ("ink_contrast", "coarse_kernel_ratio", "background_sigma_ratio", "working_max_side",
                  "soft_edge_ratio", "tile_ratio", "max_soft_contrast")


def background_stretch(image: np.ndarray, **options: Any) -> tuple[np.ndarray, dict]:
    validate_image(image)
    if not is_grayscale(image):
        raise ValueError("Contrast stretching requires a grayscale image.")
    unknown = set(options) - set(DEFAULT_CONTRAST_OPTIONS)
    if unknown:
        raise ValueError(f"unknown contrast options: {sorted(unknown)}")
    settings = {**DEFAULT_CONTRAST_OPTIONS, **options}
    gray = image.squeeze(axis=2) if image.ndim == 3 else image
    estimate = estimate_paper(gray, **{key: settings[key] for key in _ESTIMATE_KEYS})
    background = to_full_size(estimate.background, gray.shape)
    darkness = np.clip(1.0 - gray.astype(np.float32) / background, 0.0, 1.0)
    paper = ~to_full_size(estimate.ink.astype(np.uint8), gray.shape, nearest=True).astype(bool)
    noise = noise_level(darkness[paper][:: max(1, paper.sum() // 200000)])
    low = settings["deadband"] * max(noise, 0.004)
    ink = ~paper
    high = float(np.percentile(darkness[ink], settings["ink_percentile"])) if ink.any() else 0.5
    high = max(high, low + 0.05)
    stretched = np.clip((darkness - low) / (high - low), 0.0, 1.0) ** settings["gamma"]
    result = (255.0 * (1.0 - stretched)).round().astype(np.uint8)
    return result, {"method": "background_stretch", "paper_noise": round(noise, 4),
                    "low": round(low, 4), "high": round(high, 4)}
