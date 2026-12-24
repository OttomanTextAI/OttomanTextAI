"""
Pipeline configuration: stage overrides, formerly inline parameters, and
YAML keys that are not read by the code.
"""

import copy
import inspect
from pathlib import Path

import numpy as np
import pytest
import yaml

import image_enhancement_fixtures as fixtures
from src.image_enhancement import enhance as enhance_module
from src.image_enhancement.pipeline_config import (
    DEFAULT_PIPELINE_PARAMETERS,
    STAGES,
    load_pipeline_parameters,
    validate_stage_overrides,
)
from src.image_enhancement.preprocess import AUTO_PROFILES, preprocess_image

CONFIG_PATH = Path(__file__).resolve().parents[1] / "configs" / "image_enhancement.yaml"
CONFIG = yaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8"))

# YAML keys present in configs/image_enhancement.yaml that no code reads.
# They are documented here and deliberately NOT activated: activating them
# would change outputs (e.g. perspective.minimum_document_area_ratio is 0.20
# here, while perspective.py uses 0.60).
DEAD_KEYS = [
    ("threshold", "enabled"),
    ("threshold", "default_method"),
    ("enhancement", "morphology", "enabled"),          # profiles' morphology_enabled is used
    ("enhancement", "speckle_removal", "enabled"),     # profiles' speckle_removal_enabled is used
    ("enhancement", "bleed_through", "enabled"),       # profiles' bleed_through_enabled is used
    ("enhancement", "text_region", "enabled"),         # profiles' text_region_enabled is used
    ("enhancement", "text_regions"),                   # detect_text_regions() uses its own defaults
    ("deskew",),                                       # deskew.py uses module constants
    ("perspective",),                                  # perspective.py uses module constants
]


def _get(data, path):
    for key in path:
        data = data[key]
    return data


def _without(data, path):
    data = copy.deepcopy(data)
    parent = _get(data, path[:-1])
    del parent[path[-1]]
    return data


def _write(tmp_path, data, name="config.yaml"):
    path = tmp_path / name
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    return path


@pytest.fixture(scope="module")
def page():
    return fixtures.printed_degraded()


@pytest.fixture(scope="module")
def default_outputs(page):
    return {mode: preprocess_image(page, profile=mode) for mode in AUTO_PROFILES + ("auto",)}


# --- defaults: nothing changes ------------------------------------------------

def test_yaml_pipeline_section_equals_code_defaults():
    assert CONFIG["pipeline"] == DEFAULT_PIPELINE_PARAMETERS
    assert load_pipeline_parameters(CONFIG) == DEFAULT_PIPELINE_PARAMETERS


def test_missing_pipeline_section_falls_back_to_the_same_values(tmp_path, page, default_outputs):
    path = _write(tmp_path, _without(CONFIG, ("pipeline",)))
    assert load_pipeline_parameters(yaml.safe_load(path.read_text(encoding="utf-8"))) == DEFAULT_PIPELINE_PARAMETERS
    for mode in ("printed-degraded", "delicate"):
        assert np.array_equal(preprocess_image(page, profile=mode, config_path=path), default_outputs[mode])


@pytest.mark.parametrize("mode", AUTO_PROFILES + ("auto",))
@pytest.mark.parametrize("overrides", [None, {}])
def test_no_overrides_keeps_the_default_output(page, default_outputs, mode, overrides):
    assert np.array_equal(preprocess_image(page, profile=mode, stage_overrides=overrides), default_outputs[mode])


@pytest.mark.parametrize("mode", AUTO_PROFILES)
def test_overrides_equal_to_the_defaults_keep_the_output(page, default_outputs, mode):
    overrides = {stage: dict(values) for stage, values in DEFAULT_PIPELINE_PARAMETERS.items()
                 if stage != "auto_selection"}
    overrides["denoise"] = dict(CONFIG["enhancement"]["denoise"], **CONFIG["profiles"][mode].get("denoise", {}))
    assert np.array_equal(preprocess_image(page, profile=mode, stage_overrides=overrides), default_outputs[mode])


def test_stage_overrides_are_not_reachable_from_enhance_image_or_the_api():
    assert "stage_overrides" not in inspect.signature(enhance_module.enhance_image).parameters
    backend = (Path(__file__).resolve().parents[1] / "backend.py").read_text(encoding="utf-8")
    assert "stage_overrides" not in backend


# --- overrides take effect ------------------------------------------------------

def test_disabling_a_stage_changes_only_what_it_should(page, default_outputs):
    no_clahe = preprocess_image(page, profile="printed", stage_overrides={"clahe": {"enabled": False}})
    assert not np.array_equal(no_clahe, default_outputs["printed"])
    # manuscript has no threshold: forcing it on gives a binary image
    forced = preprocess_image(page, profile="manuscript", stage_overrides={"threshold": {"enabled": True}})
    assert np.isin(forced, (0, 255)).all()
    grey = preprocess_image(page, profile="printed", stage_overrides={"threshold": {"enabled": False}})
    assert not np.isin(grey, (0, 255)).all()


def test_geometry_stages_can_be_switched_off():
    image = fixtures.skewed()
    default = preprocess_image(image, profile="printed")
    off = preprocess_image(image, profile="printed",
                           stage_overrides={"perspective": {"enabled": False}, "deskew": {"enabled": False}})
    assert not np.array_equal(default, off)


def test_parameter_override_is_applied(page, default_outputs):
    changed = preprocess_image(page, profile="printed-degraded",
                               stage_overrides={"threshold": {"block_size": 31, "constant": 4}})
    assert not np.array_equal(changed, default_outputs["printed-degraded"])
    upscale_off = preprocess_image(page, profile="delicate", stage_overrides={"upscale": {"max_width": 100}})
    assert upscale_off.shape == page.shape[:2]


def test_threshold_method_given_twice_is_rejected(page):
    with pytest.raises(ValueError):
        preprocess_image(page, threshold_method="otsu", stage_overrides={"threshold": {"method": "adaptive"}})


def test_printed_degraded_stages_can_be_tested_alone(page):
    full = preprocess_image(page, profile="printed-degraded")
    for stage in ("faint_text_recovery", "fold_line_removal", "text_restoration", "speckle_removal_v4",
                  "text_protection"):
        result = preprocess_image(page, profile="printed-degraded", stage_overrides={stage: {"enabled": False}})
        assert result.shape == full.shape


# --- invalid input is rejected --------------------------------------------------

@pytest.mark.parametrize("overrides,error", [
    ("deskew", TypeError),
    ({"unknown_stage": {}}, ValueError),
    ({"deskew": "off"}, TypeError),
    ({"deskew": {"enabled": "no"}}, TypeError),
    ({"deskew": {"angle": 3}}, ValueError),
    ({"denoise": {"diameter": 0}}, ValueError),
    ({"denoise": {"diameter": 2.5}}, TypeError),
    ({"denoise": {"sigma_color": True}}, TypeError),
    ({"clahe": {"tile_grid_size": [8]}}, TypeError),
    ({"clahe": {"tile_grid_size": [8, 0]}}, ValueError),
    ({"threshold": {"method": "sauvola"}}, ValueError),
    ({"threshold": {"block_size": 30}}, ValueError),
    ({"threshold": {"block_size": 1}}, ValueError),
    ({"text_protection": {"long_artifact_horizontal_ratio": 1.5}}, ValueError),
    ({"text_restoration": {"darkness_percentile": 140}}, ValueError),
    ({"upscale": {"factor": -2}}, ValueError),
    ({"speckle_removal_v4": {"max_speckle_area": "20"}}, TypeError),
    ({"speckle_removal_v4": {"method": "v5"}}, ValueError),
    ({"speckle_removal_v4": {"method": 1}}, TypeError),
    ({"speckle_removal_v4": {"min_relative_darkness": 1.5}}, ValueError),
    ({"speckle_removal_v4": {"max_aspect_ratio": 0.5}}, ValueError),
    ({"speckle_removal_v4": {"min_fill_ratio": 0}}, ValueError),
    ({"speckle_removal_v4": {"reference_stroke_width": -1}}, ValueError),
    ({"background_normalization": {"method": "sauvola"}}, ValueError),
    ({"background_normalization": {"adaptive_kernel": "yes"}}, TypeError),
    ({"background_normalization": {"max_kernel_ratio": 2}}, ValueError),
    ({"background_normalization": {"working_max_kernel": 0}}, ValueError),
    ({"deskew": {"method": "hough"}}, ValueError),
    ({"deskew": {"estimator": "fft"}}, ValueError),
    ({"deskew": {"min_angle": -0.1}}, ValueError),
    ({"deskew": {"min_confidence": 2}}, ValueError),
    ({"deskew": {"max_angle": 0}}, ValueError),
    ({"deskew": {"canvas": "crop"}}, ValueError),
    ({"deskew": {"fill": "black"}}, ValueError),
    ({"deskew": {"refine": "yes"}}, TypeError),
    ({"local_threshold": {"method": "niblack"}}, ValueError),
    ({"local_threshold": {"window": 20}}, ValueError),
    ({"local_threshold": {"min_window": 1}}, ValueError),
    ({"local_threshold": {"adaptive_window": 1}}, TypeError),
    ({"local_threshold": {"line_factor": 0}}, ValueError),
    ({"local_threshold": {"max_window_ratio": 1.5}}, ValueError),
    ({"local_threshold": {"sauvola_k": 0}}, ValueError),
    ({"local_threshold": {"sauvola_r": -1}}, ValueError),
    ({"local_threshold": {"hysteresis_weak_k": 1.5}}, ValueError),
    ({"local_threshold": {"hysteresis_contrast": -5}}, ValueError),
    ({"local_threshold": {"constant": "10"}}, TypeError),
    ({"stain_suppression": {"method": "inpaint"}}, ValueError),
    ({"stain_suppression": {"ink_contrast": 0}}, ValueError),
    ({"stain_suppression": {"working_max_side": 0}}, ValueError),
    ({"stain_suppression": {"colour_gain": -1}}, ValueError),
    ({"stain_suppression": {"tile_ratio": 2}}, ValueError),
    ({"bleed_through": {"method": "mirror"}}, ValueError),
    ({"bleed_through": {"sharp_ratio": 0}}, ValueError),
    ({"bleed_through": {"max_removed_share": 1.5}}, ValueError),
    ({"bleed_through": {"anchor_width": 1.5}}, TypeError),
    ({"fold_line_removal": {"method": "hough"}}, ValueError),
    ({"fold_line_removal": {"min_fold_ratio": 0}}, ValueError),
    ({"fold_line_removal": {"junction_reach": 0}}, ValueError),
    ({"clahe": {"method": "equalize"}}, ValueError),
    ({"clahe": {"gamma": 0}}, ValueError),
    ({"clahe": {"ink_percentile": 101}}, ValueError),
    ({"grayscale": {"method": "lightness"}}, ValueError),
    ({"grayscale": {"colour_gain": "8"}}, TypeError),
])
def test_invalid_overrides_are_rejected_before_processing(overrides, error):
    with pytest.raises(error):
        validate_stage_overrides(overrides)
    with pytest.raises(error):
        preprocess_image(np.zeros((5, 5, 3), np.uint8), stage_overrides=overrides)


@pytest.mark.parametrize("section,error", [
    ({"upscale": {"max_width": 0}}, ValueError),
    ({"upscale": {"factor": 2.0}}, ValueError),          # profile setting, not a pipeline key
    ({"faint_text_recovery": {"block_size": 32}}, ValueError),
    ({"unknown": {}}, ValueError),
    ({"text_restoration": {"enabled": False}}, ValueError),  # no switches in the YAML section
    ([1, 2], TypeError),
])
def test_invalid_pipeline_section_is_rejected(tmp_path, section, error):
    data = copy.deepcopy(CONFIG)
    data["pipeline"] = section
    path = _write(tmp_path, data)
    with pytest.raises(error):
        preprocess_image(fixtures.printed_clean(), config_path=path)


@pytest.mark.parametrize("values,error", [
    ({"method": "blur"}, ValueError),
    ({"adaptive_kernel": 1}, TypeError),
    ({"stroke_width_factor": 0}, ValueError),
])
def test_invalid_background_options_in_the_yaml_are_rejected(tmp_path, values, error):
    data = copy.deepcopy(CONFIG)
    data["enhancement"]["background_normalization"].update(values)
    path = _write(tmp_path, data)
    with pytest.raises(error):
        preprocess_image(fixtures.printed_degraded(), config_path=path, profile="printed-degraded")


def test_yaml_documents_the_production_defaults_of_the_alternatives():
    assert CONFIG["enhancement"]["background_normalization"]["method"] == "gaussian"
    assert CONFIG["enhancement"]["background_normalization"]["adaptive_kernel"] is False
    assert CONFIG["pipeline"]["speckle_removal_v4"]["method"] == "area"
    assert CONFIG["pipeline"]["deskew"]["method"] == "legacy"
    assert CONFIG["pipeline"]["local_threshold"]["method"] == "none"
    assert CONFIG["pipeline"]["fold_line_removal"]["method"] == "legacy"
    assert CONFIG["pipeline"]["grayscale"]["method"] == "luminance"
    assert CONFIG["enhancement"]["stain_suppression"]["method"] == "legacy"
    assert CONFIG["enhancement"]["bleed_through"]["method"] == "legacy"
    assert CONFIG["enhancement"]["clahe"]["method"] == "clahe"
    for name, profile in CONFIG["profiles"].items():
        assert profile["stain_suppression_enabled"] is False, name
        assert profile["bleed_through_enabled"] is False, name


@pytest.mark.parametrize("mode", ["printed", "printed-degraded", "delicate", "manuscript"])
def test_alternatives_set_to_their_defaults_keep_the_output(page, default_outputs, mode):
    overrides = {"deskew": {"method": "legacy"}, "local_threshold": {"method": "none"},
                 "stain_suppression": {"method": "legacy"}, "bleed_through": {"method": "legacy"},
                 "fold_line_removal": {"method": "legacy"}, "clahe": {"method": "clahe"},
                 "grayscale": {"method": "luminance"}}
    assert np.array_equal(preprocess_image(page, profile=mode, stage_overrides=overrides),
                          default_outputs[mode])


@pytest.mark.parametrize("key", ["method", "adaptive_kernel", "resolution_ratio", "stroke_width_factor",
                                 "max_kernel_ratio", "working_max_kernel"])
def test_removing_background_option_keys_keeps_the_default_output(tmp_path, page, default_outputs, key):
    data = copy.deepcopy(CONFIG)
    del data["enhancement"]["background_normalization"][key]
    path = _write(tmp_path, data)
    assert np.array_equal(preprocess_image(page, config_path=path, profile="printed-degraded"),
                          default_outputs["printed-degraded"])


def test_every_stage_is_documented_with_its_parameters():
    for stage, parameters in STAGES.items():
        assert all(isinstance(name, str) for name in parameters), stage


# --- dead YAML keys ----------------------------------------------------------------

def test_dead_keys_exist_in_the_configuration():
    for path in DEAD_KEYS:
        _get(CONFIG, path)  # KeyError if the documentation is out of date


def _mutate_dead_keys(data):
    data = copy.deepcopy(data)
    data["threshold"]["enabled"] = False
    data["threshold"]["default_method"] = "adaptive"
    for section in ("morphology", "speckle_removal", "bleed_through", "text_region"):
        data["enhancement"][section]["enabled"] = not data["enhancement"][section]["enabled"]
    for key in data["enhancement"]["text_regions"]:
        value = data["enhancement"]["text_regions"][key]
        data["enhancement"]["text_regions"][key] = (not value) if isinstance(value, bool) else value * 3
    data["deskew"]["maximum_accepted_angle"] = 0.5
    data["deskew"]["minimum_text_line_count"] = 50
    data["perspective"]["minimum_document_area_ratio"] = 0.01
    data["perspective"]["canny"] = {"lower_threshold": 1, "upper_threshold": 2}
    return data


@pytest.mark.parametrize("variant", ["changed", "removed"])
def test_dead_keys_do_not_affect_any_profile(tmp_path, page, default_outputs, variant):
    if variant == "changed":
        data = _mutate_dead_keys(CONFIG)
    else:
        data = CONFIG
        for path in DEAD_KEYS:
            data = _without(data, path)
    path = _write(tmp_path, data)
    for image, expected in ((page, default_outputs), (fixtures.skewed(), None)):
        for mode in AUTO_PROFILES + ("auto",):
            reference = expected[mode] if expected is not None else preprocess_image(image, profile=mode)
            assert np.array_equal(preprocess_image(image, profile=mode, config_path=path), reference), mode


@pytest.mark.parametrize("path", [("enhancement", "stain_suppression", "method"),
                                  ("enhancement", "bleed_through", "method"),
                                  ("enhancement", "clahe", "method")])
def test_removing_stage4_method_keys_keeps_the_default_output(tmp_path, page, default_outputs, path):
    data = copy.deepcopy(CONFIG)
    del data[path[0]][path[1]][path[2]]
    config_path = _write(tmp_path, data)
    for mode in AUTO_PROFILES:
        assert np.array_equal(preprocess_image(page, config_path=config_path, profile=mode),
                              default_outputs[mode]), mode


@pytest.mark.parametrize("stage", ["stain_suppression", "bleed_through"])
def test_legacy_stain_and_bleed_methods_are_unchanged_when_switched_on(page, stage):
    """The method key selects the legacy function; its result equals the run without the key."""
    with_key = preprocess_image(page, profile="printed-degraded",
                                stage_overrides={stage: {"enabled": True, "method": "legacy"}})
    without = preprocess_image(page, profile="printed-degraded", stage_overrides={stage: {"enabled": True}})
    assert np.array_equal(with_key, without)
