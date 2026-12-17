"""
Configurable alternatives of stage 2, compared with the current algorithms
on the same synthetic inputs.

  speckle_removal_v4.method = "contextual"    (contextual_speckle.py)
  background_normalization.method = "morph_close", adaptive_kernel = true
                                              (background_estimation.py)

Production defaults ("area", "gaussian" with kernel 31) are unchanged; the
golden tests guard that. Here the alternatives must
  - fix the measured issue (dots/harakat, hollow thick strokes),
  - not give up what the current method does (noise removal, illumination
    flattening, thin and faint strokes, character connections),
over resolutions, stroke widths, contrasts and noise levels.

Numbers were measured with OpenCV 5.0.0 / NumPy 2.4.6;
scripts/image_enhancement/compare_algorithms.py prints the full tables.
"""

import cv2
import numpy as np
import pytest

import image_enhancement_comparison as comparison
from src.image_enhancement.background import normalize_background
from src.image_enhancement.background_estimation import (
    adaptive_kernel_size,
    estimate_background,
    normalize_background_estimated,
)
from src.image_enhancement.contextual_speckle import (
    classify_components,
    estimate_stroke_width,
    remove_isolated_speckles_contextual,
)
from image_enhancement_quality import NO_GEOMETRY
from src.image_enhancement import preprocess as preprocess_module
from src.image_enhancement.morphology import remove_isolated_speckles_v4
from src.image_enhancement.preprocess import preprocess_image

# probe variations: resolution, stroke width, dot size, contrast, noise
SPECKLE_CASES = {
    "base": {},
    "dots_r1": {"dot_radius": 1.0},
    "dots_r3": {"dot_radius": 3.0},
    "scale_2x": {"scale": 2.0},
    "scale_2x_thick": {"scale": 2.0, "stroke": 5, "dot_radius": 3.0},
    "thin_stroke": {"stroke": 2},
    "thick_stroke": {"stroke": 5, "dot_radius": 3.0},
    "low_contrast": {"ink": 150.0, "background": 205.0},
    "faint_ink": {"ink": 170.0},
    "strong_noise": {"noise_sigma": 6.0},
    "very_strong_noise": {"noise_sigma": 10.0},
    "uneven_light": {"illumination": 80.0},
}

BACKGROUND_CASES = {
    "base": {},
    "strong_shadow": {"illumination": 150.0},
    "scale_0_75x": {"scale": 0.75},
    "scale_2x": {"scale": 2.0},
    "faint_thin": {"stroke": 2, "ink": 150.0, "background": 215.0},
    "strong_noise": {"noise_sigma": 8.0},
}


# =====================================================================================
# contextual speckle removal
# =====================================================================================

def _page_with_word():
    """Binary page: one word (bar with teeth), a dot above it, specks elsewhere."""
    image = np.full((120, 200), 255, np.uint8)
    cv2.rectangle(image, (40, 60), (160, 63), 0, -1)              # baseline stroke
    for x in range(50, 160, 12):
        cv2.rectangle(image, (x, 44), (x + 3, 63), 0, -1)          # teeth / letters
    return image


def test_contextual_keeps_a_dot_above_a_word_and_removes_a_margin_speck():
    image = _page_with_word()
    cv2.circle(image, (100, 34), 2, 0, -1)       # dot above the letters
    cv2.circle(image, (10, 110), 2, 0, -1)       # same speck in the margin
    cleaned = remove_isolated_speckles_contextual(image)
    assert cleaned[34, 100] == 0
    assert cleaned[110, 10] == 255
    # v4 without a text mask removes both
    v4 = remove_isolated_speckles_v4(image)
    assert v4[34, 100] == 255 and v4[110, 10] == 255


def test_contextual_removes_tiny_light_and_line_shaped_marks_near_text():
    image = _page_with_word()
    intensity = np.where(image == 0, 40, 230).astype(np.uint8)
    image[36, 70] = 0                                   # 1 px: too small for a dot
    cv2.circle(image, (118, 34), 2, 0, -1)              # dot-sized but light ink
    intensity[32:37, 116:121] = 170
    cv2.line(image, (130, 38), (141, 38), 0, 1)         # 12 x 1 line fragment
    cv2.circle(image, (90, 34), 2, 0, -1)               # a real dot, dark
    intensity[32:37, 88:93] = 40
    labels, decisions, _ = classify_components(image, intensity_image=intensity)
    decision_at = {name: decisions[labels[y, x]] for name, (y, x) in
                   {"tiny": (36, 70), "light": (34, 118), "line": (38, 135), "dot": (34, 90)}.items()}
    assert decision_at == {"tiny": "tiny", "light": "light", "line": "shape", "dot": "kept_as_mark"}


def test_contextual_still_removes_tiny_and_light_specks_inside_the_protected_mask():
    image = _page_with_word()
    intensity = np.where(image == 0, 40, 230).astype(np.uint8)
    image[40, 60] = 0                                    # 1 px inside the mask
    cv2.circle(image, (80, 40), 1, 0, -1)                # light, inside the mask
    intensity[38:43, 78:83] = 180
    cv2.circle(image, (110, 40), 1, 0, -1)               # dark, inside the mask
    intensity[38:43, 108:113] = 40
    mask = np.zeros_like(image)
    mask[30:70, 30:170] = 255
    labels, decisions, _ = classify_components(image, text_mask=mask, intensity_image=intensity)
    assert decisions[labels[40, 60]] == "tiny"
    assert decisions[labels[40, 80]] == "light"
    assert decisions[labels[40, 110]] == "protected"


def test_contextual_without_text_removes_small_components_like_v4():
    image = np.full((80, 80), 255, np.uint8)
    for x in (10, 30, 50):
        cv2.circle(image, (x, 40), 2, 0, -1)
    assert np.array_equal(remove_isolated_speckles_contextual(image), remove_isolated_speckles_v4(image))


def test_contextual_does_not_touch_large_components():
    image = _page_with_word()
    cleaned = remove_isolated_speckles_contextual(image)
    assert np.array_equal(cleaned, image)


@pytest.mark.parametrize("case", ["base", "thick_stroke", "scale_2x"])
def test_contextual_only_deletes_whole_small_components(monkeypatch, case):
    image, _ = comparison._speckle_probe(comparison._freeze(SPECKLE_CASES[case]))
    captured = {}

    def spy(**kwargs):
        captured.update(kwargs)
        captured["result"] = remove_isolated_speckles_contextual(**kwargs)
        return captured["result"]

    monkeypatch.setattr(preprocess_module, "remove_isolated_speckles_contextual", spy)
    preprocess_image(image, profile="printed-degraded",
                     stage_overrides={**NO_GEOMETRY, "speckle_removal_v4": {"method": "contextual"}})
    before, after = captured["image"] < 128, captured["result"] < 128
    assert not (after & ~before).any()                     # no ink added
    count, labels = cv2.connectedComponents(before.astype(np.uint8), connectivity=8)
    kept_share = np.bincount(labels[after], minlength=count) / np.maximum(1, np.bincount(labels.ravel(), minlength=count))
    assert set(np.round(kept_share[1:], 6)) <= {0.0, 1.0}  # every component kept or removed whole


def test_contextual_rejects_mismatched_inputs():
    image = _page_with_word()
    with pytest.raises(ValueError):
        remove_isolated_speckles_contextual(image, text_mask=np.zeros((5, 5), np.uint8))
    with pytest.raises(ValueError):
        remove_isolated_speckles_contextual(image, intensity_image=np.zeros((5, 5), np.uint8))
    with pytest.raises(ValueError):
        remove_isolated_speckles_contextual(np.dstack([image] * 3))


@pytest.mark.parametrize("width", [2, 3, 5, 8])
def test_stroke_width_estimate_follows_the_stroke(width):
    image = np.zeros((200, 400), np.uint8)
    for y in range(20, 180, 40):
        image[y:y + width, 20:380] = 1
    assert estimate_stroke_width(image) == pytest.approx(width, rel=0.12)


def test_area_limits_scale_with_resolution():
    small = _page_with_word()
    large = cv2.resize(small, None, fx=2, fy=2, interpolation=cv2.INTER_NEAREST)
    _, _, low = classify_components(small)
    _, _, high = classify_components(large)
    assert high["stroke_width"] == pytest.approx(2 * low["stroke_width"], rel=0.15)
    assert high["area_limit"] >= 3 * low["area_limit"]
    assert high["line_height"] == pytest.approx(2 * low["line_height"], rel=0.15)


# --- pipeline comparison on the speckle probe ------------------------------------------

@pytest.mark.parametrize("case", SPECKLE_CASES)
def test_contextual_keeps_dots_and_harakat(case):
    contextual = comparison.speckle_eval("contextual", **SPECKLE_CASES[case])
    area = comparison.speckle_eval("area", **SPECKLE_CASES[case])
    assert contextual["dot_recall"] >= 0.95
    assert contextual["dot_recall"] >= area["dot_recall"]


@pytest.mark.parametrize("case", SPECKLE_CASES)
def test_contextual_removes_at_least_as_much_noise_as_v4(case):
    contextual = comparison.speckle_eval("contextual", **SPECKLE_CASES[case])["noise"]
    area = comparison.speckle_eval("area", **SPECKLE_CASES[case])["noise"]
    # 0.02 tolerance: at 2x with 5 px strokes dark dot-sized specks next to
    # letters cannot be told from dots (measured 0.500 vs 0.506)
    assert contextual["all"]["removed_by_stage"] >= area["all"]["removed_by_stage"] - 0.02
    assert contextual["all"]["removed_by_stage"] >= 0.45      # cleaning is not switched off
    assert contextual["far"]["removed_by_stage"] >= max(0.65, area["far"]["removed_by_stage"])


@pytest.mark.parametrize("case", SPECKLE_CASES)
def test_contextual_keeps_pixel_quality_and_connections(case):
    contextual = comparison.speckle_eval("contextual", **SPECKLE_CASES[case])
    area = comparison.speckle_eval("area", **SPECKLE_CASES[case])
    assert contextual["f1"] >= area["f1"] - 0.002
    assert contextual["ink_kept"] >= area["ink_kept"] - 0.002
    # split_rate is reported, not compared: a stage that only deletes whole
    # components looks "less split" when it deletes letter fragments (v4),
    # so a lower value here would reward lost ink. That the stage never
    # splits or adds ink is checked structurally below.


def test_speckle_stage_is_measurable():
    none = comparison.speckle_eval("none")
    area = comparison.speckle_eval("area")
    # without the stage the noise survives thresholding: removal is measured, not assumed
    assert none["noise"]["all"]["removed_by_stage"] == 0.0
    assert none["noise"]["all"]["after_threshold"] >= 100
    assert area["dot_recall"] < 0.9          # the measured issue of the default


# =====================================================================================
# background normalization
# =====================================================================================

def _shaded(size=(240, 320), bar=30):
    height, width = size
    ys, xs = np.mgrid[0:height, 0:width].astype(np.float32)
    page = 230.0 - 90.0 * (xs / width) * (ys / height)
    page[100:100 + bar, 60:200] = 40.0
    return np.clip(page, 0, 255).astype(np.uint8)


def test_gaussian_alternative_path_equals_the_current_function():
    image = _shaded()
    current = normalize_background(image, kernel_size=31)
    alternative, used = normalize_background_estimated(image, kernel_size=31, method="gaussian")
    assert np.array_equal(current, alternative)
    assert used == {"method": "gaussian", "kernel_size": 31, "stroke_width": None}


def test_closing_estimate_is_never_darker_than_the_image():
    image = _shaded()
    background = estimate_background(image, 91, method="morph_close")
    assert (background >= image).all()


@pytest.mark.parametrize("method", ["morph_close", "median"])
def test_wide_kernels_on_a_downscaled_copy_match_full_resolution(method):
    image = _shaded(bar=20)
    fast = estimate_background(image, 61, method=method, working_max_kernel=21).astype(np.float32)
    full = estimate_background(image, 61, method=method, working_max_kernel=61).astype(np.float32)
    paper = image > 120
    assert np.mean(np.abs(fast - full)[paper]) < 6.0


def test_adaptive_kernel_grows_with_stroke_width_and_image_size():
    thin, _ = adaptive_kernel_size(_shaded(bar=6), 0.05, 3.0, 0.5)
    thick, stroke = adaptive_kernel_size(_shaded(bar=30), 0.05, 3.0, 0.5)
    assert stroke == pytest.approx(30, rel=0.2)
    assert thick > thin and thick >= 3 * 25
    big, _ = adaptive_kernel_size(cv2.resize(_shaded(bar=6), None, fx=4, fy=4), 0.05, 3.0, 0.5)
    assert big > thin
    capped, _ = adaptive_kernel_size(_shaded(bar=60), 0.05, 3.0, 0.2)
    assert capped <= 0.2 * 240 + 1


def test_alternative_keeps_a_wide_stroke_dark_where_the_gaussian_brightens_it():
    image = _shaded(bar=30)
    core = (slice(108, 122), slice(80, 180))
    gaussian = normalize_background(image, kernel_size=31)
    closing, _ = normalize_background_estimated(image, method="morph_close", adaptive_kernel=True)
    assert np.median(gaussian[core]) > 120          # hollowed: stroke turned light
    assert np.median(closing[core]) < 70            # still ink


def test_unknown_method_is_rejected():
    with pytest.raises(ValueError):
        estimate_background(_shaded(), 31, method="sauvola")
    with pytest.raises(ValueError):
        normalize_background_estimated(_shaded(), kernel_size=30, method="morph_close")


# --- pipeline comparison on the illumination probe --------------------------------------

@pytest.mark.parametrize("case", BACKGROUND_CASES)
def test_alternative_fills_thick_strokes_up_to_the_threshold_limit(case):
    """
    Bars must be as filled as with normalization switched off (what is left
    there is caused by the adaptive threshold, which is not changed here).
    """
    alternative = comparison.background_eval("morph_close_adaptive", **BACKGROUND_CASES[case])["bar_fill"]
    limit = comparison.background_eval("none", **BACKGROUND_CASES[case])["bar_fill"]
    gaussian = comparison.background_eval("gaussian", **BACKGROUND_CASES[case])["bar_fill"]
    for width in alternative:
        assert alternative[width] >= min(limit[width], 0.9) - 0.05, (width, alternative, limit)
        assert alternative[width] >= gaussian[width] - 0.02, (width, alternative, gaussian)


@pytest.mark.parametrize("case", BACKGROUND_CASES)
def test_alternative_still_flattens_uneven_illumination(case):
    alternative = comparison.background_eval("morph_close_adaptive", **BACKGROUND_CASES[case])
    none = comparison.background_eval("none", **BACKGROUND_CASES[case])
    assert none["illumination_removed"] < 0.05            # the probe really is unevenly lit
    assert alternative["illumination_removed"] >= 0.9
    assert alternative["illumination_spread_out"] <= 5.0  # grey levels left between page areas
    assert alternative["contrast_out"] >= alternative["contrast_in"] - 1.0


@pytest.mark.parametrize("case", BACKGROUND_CASES)
def test_alternative_keeps_ink_faint_strokes_and_connections(case):
    alternative = comparison.background_eval("morph_close_adaptive", **BACKGROUND_CASES[case])
    gaussian = comparison.background_eval("gaussian", **BACKGROUND_CASES[case])
    assert alternative["f1"] >= gaussian["f1"] - 0.002
    assert alternative["ink_kept"] >= gaussian["ink_kept"] - 0.005
    assert alternative["split_rate"] <= gaussian["split_rate"] + 0.02


def test_alternative_keeps_thin_and_faint_lines():
    recall = comparison.thin_line_eval("morph_close_adaptive")
    assert min(recall.values()) >= 0.9, recall
