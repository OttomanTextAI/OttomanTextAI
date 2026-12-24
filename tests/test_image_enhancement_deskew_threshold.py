"""
Stage 3 alternatives, compared with the current algorithms on the same
synthetic inputs:

  deskew.method = "robust"             (deskew_robust.py)
  local_threshold.method = "hybrid"    (threshold_local.py; also sauvola,
                                        wolf, hysteresis, gaussian)

Production defaults (deskew "legacy", local_threshold "none") are
unchanged; the golden tests guard that. The alternatives must fix the
measured issues without giving up what the current methods do, over
resolutions, skew angles, contrasts and stroke widths.

Numbers were measured with OpenCV 5.0.0 / NumPy 2.4.6;
scripts/image_enhancement/compare_algorithms.py prints the full tables.
"""

import math

import cv2
import numpy as np
import pytest

import image_enhancement_comparison as comparison
import image_enhancement_fixtures as fixtures
from image_enhancement_quality import NO_GEOMETRY
from src.image_enhancement.deskew_robust import (
    deskew_image_robust,
    estimate_paper_colour,
    estimate_skew,
    rotate_image,
)
from src.image_enhancement.preprocess import preprocess_image
from src.image_enhancement.threshold_local import (
    apply_local_threshold,
    choose_window,
    sauvola_threshold,
    wolf_threshold,
)

ROBUST = {"deskew": {"method": "robust"}}

DESKEW_CASES = {
    "1x": {},
    "0.5x": {"scale": 0.5},
    "2x": {"scale": 2.0},
    "low_contrast": {"ink": 150.0},
    "thin_stroke": {"stroke": 2},
    "thick_stroke": {"stroke": 5},
    "with_margins": {"crop": False},
}
ANGLES = [0.5, 1.0, 2.0, 4.0, 6.0, 10.0]


# =====================================================================================
# deskew
# =====================================================================================

@pytest.mark.parametrize("case", DESKEW_CASES)
@pytest.mark.parametrize("angle", ANGLES)
def test_robust_deskew_estimates_and_corrects_the_angle(case, angle):
    result = comparison.deskew_eval("robust", angle, **DESKEW_CASES[case])
    assert result["rotated"]
    assert result["angle_error"] <= 0.15, result
    assert result["residual_skew"] <= 0.15, result


@pytest.mark.parametrize("case", DESKEW_CASES)
@pytest.mark.parametrize("angle", ANGLES)
def test_robust_deskew_never_crops_ink_and_fills_with_paper(case, angle):
    result = comparison.deskew_eval("robust", angle, **DESKEW_CASES[case])
    assert result["ink_cropped"] == 0.0
    assert result["white_corners"] < 0.001


@pytest.mark.parametrize("case", DESKEW_CASES)
def test_robust_deskew_is_at_least_as_accurate_as_legacy(case):
    for angle in ANGLES:
        robust = comparison.deskew_eval("robust", angle, **DESKEW_CASES[case])
        legacy = comparison.deskew_eval("legacy", angle, **DESKEW_CASES[case])
        assert robust["residual_skew"] <= legacy["residual_skew"] + 0.1, (angle, robust, legacy)
        assert robust["ink_cropped"] <= legacy["ink_cropped"]


@pytest.mark.parametrize("case", DESKEW_CASES)
@pytest.mark.parametrize("angle", [0.0, 0.2])
def test_robust_deskew_leaves_straight_pages_untouched(case, angle):
    result = comparison.deskew_eval("robust", angle, **DESKEW_CASES[case])
    assert not result["rotated"] and result["unchanged"]


@pytest.mark.parametrize("name", list(fixtures.DOCUMENTS)[:4])   # the straight golden pages
def test_robust_deskew_does_not_transform_straight_documents(name):
    image = fixtures.DOCUMENTS[name]()
    output, info = deskew_image_robust(image)
    assert output is image and not info["rotated"]
    # in the pipeline: identical to switching deskew off
    for profile in ("printed", "printed-degraded"):
        robust = preprocess_image(image, profile=profile, stage_overrides=ROBUST)
        off = preprocess_image(image, profile=profile, stage_overrides={"deskew": {"enabled": False}})
        assert np.array_equal(robust, off)


def _noise_page():
    rng = np.random.default_rng(0)
    page = np.full((480, 640), 230, np.uint8)
    page.flat[rng.integers(0, page.size, 3000)] = 40
    return page


def _one_line_page(angle=3.0):
    page = np.full((480, 640), 235, np.float32)
    fixtures._word(page, 500, 240, 300, 30.0, np.random.default_rng(5))
    return fixtures._rotate(np.clip(page, 0, 255).astype(np.uint8), angle, 235)


def test_confidence_separates_text_from_structureless_pages():
    text = estimate_skew(fixtures.skew_probe(4.0), estimator="projection")
    noise = estimate_skew(_noise_page(), estimator="projection")
    blob = np.full((480, 640), 230, np.uint8)
    cv2.circle(blob, (320, 240), 150, 60, -1)
    blob_estimate = estimate_skew(blob, estimator="projection")
    assert text.confidence >= 0.9
    assert noise.confidence < 0.4 and blob_estimate.confidence < 0.4


@pytest.mark.parametrize("page", ["noise", "blob", "blank"])
def test_low_confidence_means_no_rotation(page):
    image = {"noise": _noise_page(), "blank": np.full((480, 640), 230, np.uint8)}.get(page)
    if image is None:
        image = np.full((480, 640), 230, np.uint8)
        cv2.circle(image, (320, 240), 150, 60, -1)
    output, info = deskew_image_robust(image)
    assert output is image and not info["rotated"] and info["estimator"] == "none"


def test_projection_profile_is_used_when_the_contour_estimate_fails():
    # one text line: the contour method needs two lines and gives up
    output, info = deskew_image_robust(_one_line_page(3.0))
    assert info["estimator"] == "projection" and info["rotated"]
    assert abs(info["angle"] + 3.0) <= 0.15


@pytest.mark.parametrize("angle", [0.5, 1.0, 2.0])
def test_contour_estimate_is_refined_by_the_projection_profile(angle):
    page = fixtures.skew_page(angle, crop=False)       # contour confidence >= 0.5 here
    estimate = estimate_skew(page, estimator="auto")
    contour = estimate_skew(page, estimator="contour")
    assert contour.confidence >= 0.5
    assert estimate.method == "contour+projection"
    assert abs(estimate.angle + angle) <= abs(contour.angle + angle)
    assert abs(estimate.angle + angle) <= 0.1


def test_low_contour_confidence_falls_back_to_the_projection_profile():
    page = fixtures.skew_page(1.0)                      # cropped: contour lines disagree
    contour = estimate_skew(page, estimator="contour")
    estimate = estimate_skew(page, estimator="auto")
    assert contour.confidence < 0.5 and estimate.method == "projection"
    assert abs(estimate.angle + 1.0) < abs(contour.angle + 1.0)


@pytest.mark.parametrize("angle", [3.0, -7.5, 12.0])
def test_expanded_canvas_holds_the_whole_rotated_page(angle):
    image = np.full((200, 300), 200, np.uint8)
    rotated = rotate_image(image, angle, canvas="expand", fill="paper")
    cos, sin = abs(math.cos(math.radians(angle))), abs(math.sin(math.radians(angle)))
    assert rotated.shape == (math.ceil(300 * sin + 200 * cos) + 4, math.ceil(300 * cos + 200 * sin) + 4)
    assert (rotated == 200).all()          # paper fill: no white wedges


def test_paper_colour_is_estimated_per_channel():
    image = np.zeros((50, 50, 3), np.uint8)
    image[:] = (180, 200, 220)
    image[20:30, 20:30] = (20, 20, 20)
    assert estimate_paper_colour(image) == (180.0, 200.0, 220.0)


def test_robust_deskew_rejects_unknown_options():
    with pytest.raises(ValueError):
        rotate_image(np.zeros((10, 10), np.uint8), 2.0, canvas="crop")
    with pytest.raises(ValueError):
        rotate_image(np.zeros((10, 10), np.uint8), 2.0, fill="black")
    with pytest.raises(ValueError):
        estimate_skew(np.zeros((10, 10), np.uint8), estimator="hough")


def test_robust_deskew_in_the_pipeline_keeps_the_corner_text():
    image = fixtures.skew_probe(4.0)
    legacy = preprocess_image(image, profile="printed")
    robust = preprocess_image(image, profile="printed", stage_overrides=ROBUST)
    assert robust.shape[0] > legacy.shape[0] and robust.shape[1] > legacy.shape[1]
    assert (robust < 128).sum() > (legacy < 128).sum()


# =====================================================================================
# thresholding
# =====================================================================================

THRESHOLD_CASES = {
    "base": {},
    "low_contrast": {"ink": 120.0, "background": 215.0},
    "stains_texture": {"texture": 8.0, "noise_sigma": 6.0},
    "scale_0_75x": {"scale": 0.75},
    "scale_2x": {"scale": 2.0},
    "strong_light": {"illumination": 140.0},
    "thick_stroke": {"stroke": 5},
}

# (profile, with the stage-2 alternatives): where the hybrid threshold is evaluated
HYBRID_SETTINGS = [("printed-degraded", True), ("delicate", False)]


def test_sauvola_and_wolf_follow_their_formulas():
    flat = np.full((60, 60), 200, np.uint8)
    assert np.allclose(sauvola_threshold(flat, 15, k=0.2, r=128.0), 200 * 0.8)
    assert np.allclose(wolf_threshold(flat, 15, k=0.5), 0.5 * 200 + 0.5 * 200)


def test_adaptive_window_grows_with_line_height_and_stroke_width():
    image, _ = fixtures.threshold_probe(illumination=0.0, stains=False)
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    window, geometry = choose_window(gray)
    # widest strokes = 99th percentile over components (a single blot must not decide)
    expected = max(15, 1.5 * geometry["line_height"], 3.0 * geometry["max_stroke_width"])
    assert window in (int(round(expected)), int(round(expected)) + 1) and window % 2 == 1
    assert geometry["max_stroke_width"] > 2 * geometry["stroke_width"]
    large, _ = choose_window(cv2.resize(gray, None, fx=2, fy=2, interpolation=cv2.INTER_LINEAR))
    assert large > window
    fixed, _ = choose_window(gray, window=41, adaptive_window=False)
    assert fixed == 41


@pytest.mark.parametrize("method", ["gaussian", "sauvola", "wolf", "hysteresis", "hybrid"])
def test_local_thresholds_return_binary_images(method):
    image, _ = fixtures.threshold_probe()
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    binary, info = apply_local_threshold(gray, method=method)
    assert binary.dtype == np.uint8 and binary.shape == gray.shape
    assert set(np.unique(binary)) <= {0, 255}
    assert info["method"] == method and info["window"] % 2 == 1


def test_hybrid_contains_the_small_window_result():
    image, _ = fixtures.threshold_probe()
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    hybrid, info = apply_local_threshold(gray, method="hybrid")
    small = cv2.adaptiveThreshold(gray, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY,
                                  info["small_window"], 10.0)
    assert not ((small == 0) & (hybrid == 255)).any()


def test_local_threshold_rejects_invalid_input():
    gray = np.full((40, 40), 200, np.uint8)
    with pytest.raises(ValueError):
        apply_local_threshold(gray, method="niblack")
    with pytest.raises(ValueError):
        apply_local_threshold(gray, method="sauvola", window=20, adaptive_window=False)
    with pytest.raises(ValueError):
        apply_local_threshold(gray, method="hysteresis", hysteresis_strong_k=0.1, hysteresis_weak_k=0.3)
    with pytest.raises(ValueError):
        apply_local_threshold(np.zeros((40, 40, 3), np.uint8), method="sauvola")


@pytest.mark.parametrize("profile,with_stage2", HYBRID_SETTINGS)
@pytest.mark.parametrize("case", THRESHOLD_CASES)
def test_hybrid_fills_thick_strokes_and_keeps_fine_structure(profile, with_stage2, case):
    result = comparison.threshold_eval("hybrid_adaptive", profile=profile, with_stage2=with_stage2,
                                       **THRESHOLD_CASES[case])
    assert min(result["bar_fill"].values()) >= 0.9, result["bar_fill"]      # 8 .. 40 px
    assert result["dot_recall"] >= 0.95
    assert min(result["lines"].values()) >= 0.9, result["lines"]             # 1-2 px, faint included


@pytest.mark.parametrize("profile,with_stage2", HYBRID_SETTINGS)
@pytest.mark.parametrize("case", THRESHOLD_CASES)
def test_hybrid_is_not_worse_than_the_default(profile, with_stage2, case):
    hybrid = comparison.threshold_eval("hybrid_adaptive", profile=profile, with_stage2=with_stage2,
                                       **THRESHOLD_CASES[case])
    default = comparison.threshold_eval("default", profile=profile, with_stage2=with_stage2,
                                        **THRESHOLD_CASES[case])
    assert hybrid["f1"] >= default["f1"] - 0.002
    assert hybrid["false_fg_paper"] <= default["false_fg_paper"] + 0.002   # texture
    assert hybrid["false_fg_stains"] <= default["false_fg_stains"] + 0.01  # stains
    assert hybrid["split_rate"] <= default["split_rate"] + 0.02             # connections


@pytest.mark.parametrize("case", THRESHOLD_CASES)
def test_hybrid_works_together_with_the_stage2_alternatives(case):
    """printed-degraded: only the combination fills 40 px strokes (normalization was the first cause)."""
    alone = comparison.threshold_eval("hybrid_adaptive", profile="printed-degraded", **THRESHOLD_CASES[case])
    combined = comparison.threshold_eval("hybrid_adaptive", profile="printed-degraded", with_stage2=True,
                                         **THRESHOLD_CASES[case])
    assert combined["bar_fill"][max(combined["bar_fill"])] >= 0.9
    assert combined["f1"] >= alone["f1"] - 0.002
    assert combined["dot_recall"] >= alone["dot_recall"]


def test_wolf_loses_faint_lines():
    """Measured reason Wolf is not recommended: its threshold follows the darkest ink of the page."""
    result = comparison.threshold_eval("wolf_adaptive", profile="printed-degraded", with_stage2=True)
    assert min(result["lines"].values()) < 0.5


def test_threshold_step_cost_is_measured():
    for variant in ("default", "hybrid_adaptive"):
        cost = comparison.threshold_stage_cost(variant, with_stage2=True)
        assert cost["seconds"] > 0 and cost["peak_mb"] > 0
