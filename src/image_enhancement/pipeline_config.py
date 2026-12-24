"""
Stage parameters and internal stage overrides for preprocess_image().

DEFAULT_PIPELINE_PARAMETERS holds values that used to be written inline in
preprocess.py. They can be set in the optional "pipeline" section of
configs/image_enhancement.yaml; missing keys fall back to these defaults,
which are the previous inline values, so outputs do not change.

Stage overrides (preprocess_image(..., stage_overrides=...)) switch single
stages on or off and replace their parameters, so stages can be evaluated
independently. They are for internal evaluation only: enhance_image() and
the HTTP API do not accept them.

    stage_overrides = {
        "deskew": {"enabled": False},
        "threshold": {"method": "adaptive", "block_size": 41},
    }

Unknown stages, unknown parameters and invalid values raise TypeError or
ValueError before any image is processed.
"""

from __future__ import annotations

import copy
from numbers import Real
from typing import Any, Callable

DEFAULT_PIPELINE_PARAMETERS: dict[str, dict[str, Any]] = {
    "auto_selection": {
        "preview_max_long_edge": 1100,
        # alternative (auto_quality.py); "legacy" scores by similarity to an Otsu threshold
        "method": "legacy",
        "min_quality": 0.6,
        "tie_margin": 0.005,
        "fallback": "legacy",
        "prescreen_max_long_edge": 0,
        "prescreen_margin": 0.12,
    },
    "upscale": {"max_width": 1000},
    "text_protection": {
        "mask_padding": 1,
        "long_artifact_horizontal_ratio": 0.18,
        "long_artifact_vertical_ratio": 0.12,
    },
    "faint_ink": {"method": "none", "gain": 1.3},
    "faint_text_recovery": {"block_size": 31, "constant": 3.0},
    "fold_line_removal": {
        "horizontal_ratio": 0.18,
        "vertical_ratio": 0.12,
        "protection_dilation": 0,
        # "legacy": every long run is removed (default). "geometric": a
        # candidate is a fold only if it spans the text block, reaches into
        # the margin, lies outside the text lines or (vertical) runs straight
        # through text lines; strokes crossing it are kept (fold_lines.py).
        # Evaluation only.
        "method": "legacy",
        "min_fold_ratio": 0.6,
        "margin_ratio": 1.0,
        "max_straight_deviation": 1.5,
        "junction_reach": 3,
        "touch_run_factor": 2.0,
    },
    # "luminance": cv2 BGR2GRAY (default). "colour_contrast": luminance, with
    # sharp marks of another colour than the paper (rubrics, faded headings)
    # darkened by their chroma difference; stains are not (stain_removal.py).
    # Evaluation only.
    "grayscale": {"method": "luminance", "colour_gain": 8.0, "chroma_contrast": 8.0},
    "text_restoration": {"darkness_percentile": 40.0},
    "speckle_removal_v4": {
        "max_speckle_area": 20,
        "text_protection_margin": 3,
        # "area": v4, fixed area and protection margin (default).
        # "contextual": stroke width, line geometry, shape, ink density and
        # nearby text decide (contextual_speckle.py). Evaluation only.
        "method": "area",
        "reference_stroke_width": 4.0,
        "min_component_area": 3,
        "neighbourhood_width": 0.6,
        "neighbourhood_height": 1.1,
        "line_band_margin": 0.5,
        "min_fill_ratio": 0.3,
        "max_aspect_ratio": 4.0,
        "min_relative_darkness": 0.65,
    },
    # "legacy": deskew_image() unchanged (default). "robust": angle
    # confidence, projection-profile fallback, no rotation below min_angle,
    # expanded canvas, paper-tone fill (deskew_robust.py). Evaluation only.
    "dewarp": {"method": "none", "min_confidence": 0.72},
    "deskew": {
        "method": "legacy",
        "estimator": "auto",
        "min_angle": 0.3,
        "canvas": "expand",
        "fill": "paper",
        "min_confidence": 0.5,
        "max_angle": 15.0,
        "refine": True,
    },
    # "none": the configured Otsu / adaptive threshold (default). Otherwise
    # gaussian | sauvola | wolf | hysteresis with a window adapted to line
    # height and stroke width (threshold_local.py). Evaluation only.
    "local_threshold": {
        "method": "none",
        "ink_margin": 24.0,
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
    },
}


# --- value validators --------------------------------------------------------

def _is_number(value) -> bool:
    return isinstance(value, Real) and not isinstance(value, bool)


def _is_int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _check(condition: bool, error: type, message: str) -> None:
    if not condition:
        raise error(message)


def _positive_int(name, value):
    _check(_is_int(value), TypeError, f"{name} must be an integer.")
    _check(value > 0, ValueError, f"{name} must be greater than zero.")


def _non_negative_int(name, value):
    _check(_is_int(value), TypeError, f"{name} must be an integer.")
    _check(value >= 0, ValueError, f"{name} must not be negative.")


def _positive_number(name, value):
    _check(_is_number(value), TypeError, f"{name} must be numeric.")
    _check(value > 0, ValueError, f"{name} must be greater than zero.")


def _non_negative_number(name, value):
    _check(_is_number(value), TypeError, f"{name} must be numeric.")
    _check(value >= 0, ValueError, f"{name} must not be negative.")


def _number(name, value):
    _check(_is_number(value), TypeError, f"{name} must be numeric.")


def _ratio(name, value):
    _check(_is_number(value), TypeError, f"{name} must be numeric.")
    _check(0 < value <= 1, ValueError, f"{name} must be in (0, 1].")


def _percentile(name, value):
    _check(_is_number(value), TypeError, f"{name} must be numeric.")
    _check(0 <= value <= 100, ValueError, f"{name} must be in [0, 100].")


def _odd_block_size(name, value):
    _check(_is_int(value), TypeError, f"{name} must be an integer.")
    _check(value > 1 and value % 2 == 1, ValueError, f"{name} must be an odd integer greater than 1.")


def _int_pair(name, value):
    _check(isinstance(value, (list, tuple)) and len(value) == 2, TypeError,
           f"{name} must contain two integers.")
    for item in value:
        _positive_int(name, item)


def _bool(name, value):
    _check(isinstance(value, bool), TypeError, f"{name} must be true or false.")


def _unit_interval(name, value):
    _check(_is_number(value), TypeError, f"{name} must be numeric.")
    _check(0 <= value <= 1, ValueError, f"{name} must be in [0, 1].")


def _at_least_one(name, value):
    _check(_is_number(value), TypeError, f"{name} must be numeric.")
    _check(value >= 1, ValueError, f"{name} must be at least 1.")


def _bounded(check_type, low, high):
    def check(name, value):
        check_type(name, value)
        _check(low <= value <= high, ValueError, f"{name} must be in [{low}, {high}].")
    return check


def _choice(*options):
    def validate(name, value):
        _check(isinstance(value, str), TypeError, f"{name} must be a string.")
        _check(value in options, ValueError, f"{name} must be one of {list(options)}.")
    return validate


def _threshold_method(name, value):
    _check(isinstance(value, str), TypeError, f"{name} must be a string.")
    _check(value.strip().lower() in {"otsu", "adaptive"}, ValueError,
           f"{name} must be 'otsu' or 'adaptive'.")


Validator = Callable[[str, Any], None]

# stage -> {parameter: validator}. "enabled" is accepted for every stage.
STAGES: dict[str, dict[str, Validator]] = {
    # profile selection of profile="auto" ("enabled" has no effect here)
    "auto_selection": {
        "preview_max_long_edge": _positive_int,
        "method": _choice("legacy", "quality"),
        "min_quality": _unit_interval,
        "tie_margin": _unit_interval,
        "fallback": _choice("legacy", "printed", "printed-degraded", "delicate", "manuscript"),
        "prescreen_max_long_edge": _non_negative_int,
        "prescreen_margin": _unit_interval,
    },
    "orientation": {},
    "perspective": {},
    "dewarp": {"method": _choice("none", "guarded"), "min_confidence": _unit_interval},
    "deskew": {
        "method": _choice("legacy", "robust"),
        "estimator": _choice("auto", "contour", "projection"),
        "min_angle": _non_negative_number,
        "canvas": _choice("expand", "same"),
        "fill": _choice("paper", "white"),
        "min_confidence": _unit_interval,
        "max_angle": _positive_number,
        "refine": _bool,
    },
    "local_threshold": {
        "method": _choice("none", "gaussian", "sauvola", "wolf", "hysteresis", "hybrid", "multi", "trust", "regional"),
        "ink_margin": _bounded(_number, 8, 96),
        "window": _odd_block_size,
        "adaptive_window": _bool,
        "min_window": _odd_block_size,
        "line_factor": _positive_number,
        "stroke_factor": _positive_number,
        "max_window_ratio": _ratio,
        "constant": _number,
        "sauvola_k": _ratio,
        "sauvola_r": _positive_number,
        "wolf_k": _ratio,
        "hysteresis_strong_k": _ratio,
        "hysteresis_weak_k": _unit_interval,
        "hysteresis_contrast": _non_negative_number,
    },
    "text_region_crop": {
        "horizontal_kernel_width": _positive_int,
        "vertical_kernel_height": _positive_int,
        "min_region_area_ratio": _ratio,
        "padding": _non_negative_int,
    },
    "upscale": {"factor": _positive_number, "max_width": _positive_int},
    "grayscale": {
        "method": _choice("luminance", "colour_contrast"),
        "colour_gain": _positive_number,
        "chroma_contrast": _positive_number,
    },
    "text_protection": {
        "mask_padding": _non_negative_int,
        "long_artifact_horizontal_ratio": _ratio,
        "long_artifact_vertical_ratio": _ratio,
    },
    "denoise": {
        "method": _choice("bilateral", "guided", "guided_ink"),
        "radius": _bounded(_positive_int, 1, 32),
        "epsilon": _bounded(_positive_number, 0.001, 65025),
        "adaptive_radius": _bool,
        "ink_delta": _bounded(_positive_number, 1, 255),
        "diameter": _positive_int,
        "sigma_color": _positive_number,
        "sigma_space": _positive_number,
    },
    "background_normalization": {
        "kernel_size": _positive_int,
        "method": _choice("gaussian", "morph_close", "median", "ink_illumination"),
        "max_side": _bounded(_positive_int, 64, 1536),
        "max_gain": _bounded(_positive_number, 1, 2),
        "ink_delta": _bounded(_positive_number, 1, 255),
        "min_support": _bounded(_positive_number, 0.01, 0.95),
        "adaptive_kernel": _bool,
        "resolution_ratio": _positive_number,
        "stroke_width_factor": _positive_number,
        "max_kernel_ratio": _ratio,
        "working_max_kernel": _positive_int,
    },
    "bleed_through": {
        "background_kernel_size": _positive_int,
        "min_contrast": _non_negative_number,
        "foreground_gain": _positive_number,
        "edge_threshold": _non_negative_number,
        "connectivity_kernel_size": _positive_int,
        # alternative (bleed_through_classify.py); "legacy" is the method above
        "method": _choice("legacy", "classify"),
        "weak_contrast": _unit_interval,
        "anchor_width": _non_negative_int,
        "sharp_ratio": _ratio,
        "min_front_marks": _positive_int,
        "max_removed_share": _unit_interval,
        "colour_keep": _positive_number,
        "tile_ratio": _unit_interval,
    },
    "stain_suppression": {
        "kernel_size": _positive_int,
        # alternatives (stain_removal.py); "legacy" is the closing above
        "method": _choice("legacy", "masked", "lab"),
        "ink_contrast": _ratio,
        "coarse_kernel_ratio": _ratio,
        "background_sigma_ratio": _ratio,
        "working_max_side": _positive_int,
        "soft_edge_ratio": _ratio,
        "tile_ratio": _unit_interval,
        "max_soft_contrast": _ratio,
        "stain_edge_ratio": _ratio,
        "stain_hue_min": _number,
        "stain_hue_max": _number,
        "stain_chroma_ratio": _non_negative_number,
        "max_stain_darkening": _positive_number,
        "chroma_contrast": _positive_number,
        "colour_gain": _non_negative_number,
    },
    "clahe": {
        "clip_limit": _positive_number,
        "tile_grid_size": _int_pair,
        # alternative (contrast_stretch.py); "clahe" is the method above
        "method": _choice("clahe", "background_stretch"),
        "deadband": _non_negative_number,
        "gamma": _positive_number,
        "ink_percentile": _percentile,
    },
    "line_removal": {
        "min_line_length_ratio": _ratio,
        "max_line_gap": _non_negative_int,
        "hough_threshold": _positive_int,
        "line_thickness": _positive_int,
    },
    "threshold": {"method": _threshold_method, "block_size": _odd_block_size, "constant": _number},
    "faint_ink": {"method": _choice("none", "guarded"), "gain": _bounded(_number, 0, 2)},
    "faint_text_recovery": {"block_size": _odd_block_size, "constant": _number},
    "fold_line_removal": {
        "horizontal_ratio": _ratio,
        "vertical_ratio": _ratio,
        "protection_dilation": _non_negative_int,
        "method": _choice("legacy", "geometric"),
        "min_fold_ratio": _ratio,
        "margin_ratio": _non_negative_number,
        "max_straight_deviation": _positive_number,
        "junction_reach": _positive_int,
        "touch_run_factor": _non_negative_number,
    },
    "text_restoration": {"darkness_percentile": _percentile},
    "speckle_removal_v4": {
        "max_speckle_area": _positive_int,
        "text_protection_margin": _non_negative_int,
        "method": _choice("area", "contextual"),
        "reference_stroke_width": _positive_number,
        "min_component_area": _positive_int,
        "neighbourhood_width": _positive_number,
        "neighbourhood_height": _positive_number,
        "line_band_margin": _non_negative_number,
        "min_fill_ratio": _ratio,
        "max_aspect_ratio": _at_least_one,
        "min_relative_darkness": _unit_interval,
    },
    "morphology": {"kernel_size": _positive_int, "iterations": _positive_int},
    "speckle_removal": {
        "min_area": _positive_int,
        "anchor_area": _positive_int,
        "horizontal_distance": _positive_int,
        "vertical_distance": _positive_int,
    },
    "speckle_removal_v2": {
        "min_area": _positive_int,
        "text_anchor_area": _positive_int,
        "horizontal_distance": _positive_int,
        "vertical_distance": _positive_int,
        "max_isolated_distance": _positive_int,
    },
    "speckle_removal_v3": {
        "min_area": _positive_int,
        "line_kernel_width": _positive_int,
        "line_kernel_height": _positive_int,
        "line_dilation_iterations": _positive_int,
        "safe_vertical_margin": _non_negative_int,
    },
}

# Parameters of the YAML "pipeline" section (a subset of the stages above).
PIPELINE_SECTION: dict[str, dict[str, Validator]] = {
    stage: {name: STAGES[stage][name] for name in DEFAULT_PIPELINE_PARAMETERS[stage]}
    for stage in DEFAULT_PIPELINE_PARAMETERS
}


def _validate_section(data: Any, schema: dict[str, dict[str, Validator]], where: str,
                      allow_enabled: bool) -> dict[str, dict[str, Any]]:
    if data is None:
        return {}
    _check(isinstance(data, dict), TypeError, f"{where} must be a mapping of stage names.")
    unknown = sorted(set(data) - set(schema))
    _check(not unknown, ValueError, f"{where}: unknown stages {unknown}. Supported: {sorted(schema)}.")
    resolved = {}
    for stage, values in data.items():
        values = {} if values is None else values
        _check(isinstance(values, dict), TypeError, f"{where}.{stage} must be a mapping.")
        allowed = set(schema[stage]) | ({"enabled"} if allow_enabled else set())
        unknown = sorted(set(values) - allowed)
        _check(not unknown, ValueError,
               f"{where}.{stage}: unknown parameters {unknown}. Supported: {sorted(allowed)}.")
        for name, value in values.items():
            if name == "enabled":
                _check(isinstance(value, bool), TypeError, f"{where}.{stage}.enabled must be true or false.")
            else:
                schema[stage][name](f"{where}.{stage}.{name}", value)
        resolved[stage] = dict(values)
    return resolved


def validate_stage_overrides(stage_overrides: Any) -> dict[str, dict[str, Any]]:
    return _validate_section(stage_overrides, STAGES, "stage_overrides", allow_enabled=True)


def validate_stage_parameters(stage: str, values: dict[str, Any]) -> dict[str, Any]:
    """Validate the merged parameters of one stage (e.g. from the YAML enhancement section)."""
    return _validate_section({stage: values}, STAGES, "configuration", allow_enabled=True)[stage]


def load_pipeline_parameters(config: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Defaults updated with the YAML "pipeline" section (validated)."""
    section = _validate_section(config.get("pipeline"), PIPELINE_SECTION, "pipeline", allow_enabled=False)
    parameters = copy.deepcopy(DEFAULT_PIPELINE_PARAMETERS)
    for stage, values in section.items():
        parameters[stage].update(values)
    return parameters


class StageSettings:
    """Answers "is this stage on?" and "with which parameters?" for one run."""

    def __init__(self, overrides: dict[str, dict[str, Any]] | None = None):
        self.overrides = overrides or {}

    def enabled(self, stage: str, default: bool) -> bool:
        return bool(self.overrides.get(stage, {}).get("enabled", default))

    def params(self, stage: str, base: dict[str, Any]) -> dict[str, Any]:
        values = {key: value for key, value in self.overrides.get(stage, {}).items() if key != "enabled"}
        return {**base, **values}
