"""
Stage 4 alternatives, compared with the current algorithms on the same
synthetic inputs (image_enhancement_fixtures.degradation_probe: large
irregular stains with a tide line, mirrored blurred bleed-through, fold
lines, faint words, a red and a faded orange heading, kashida strokes;
the clean ink mask and the mask of every degradation are known):

  stain_suppression.method = "masked" | "lab"     (stain_removal.py)
  bleed_through.method = "classify"               (bleed_through_classify.py)
  fold_line_removal.method = "geometric"          (fold_lines.py)
  clahe.method = "background_stretch"             (contrast_stretch.py)
  grayscale.method = "colour_contrast"            (stain_removal.py)

Production defaults are unchanged (the golden tests guard that). Stain
suppression and bleed-through suppression are off in every profile, so
their alternatives are compared with the legacy method switched on and
with the stage off. The probes are for evaluation only, never training
data.

Numbers were measured with OpenCV 5.0.0 / NumPy 2.4.6;
scripts/image_enhancement/compare_algorithms.py prints the full tables.
"""

import cv2
import numpy as np
import pytest

import image_enhancement_comparison as comparison
import image_enhancement_fixtures as fixtures
from image_enhancement_quality import NO_GEOMETRY
from src.image_enhancement.bleed_through_classify import suppress_bleed_through_classified
from src.image_enhancement.contrast_stretch import background_stretch
from src.image_enhancement.fold_lines import remove_fold_lines_geometric
from src.image_enhancement.paper_background import estimate_paper, mark_features
from src.image_enhancement.preprocess import preprocess_image
from src.image_enhancement.stain_removal import colour_contrast_gray, suppress_stains_alternative

PROFILES = ("printed", "printed-degraded", "delicate", "manuscript")


@pytest.fixture(scope="module")
def probe():
    return fixtures.degradation_probe()


@pytest.fixture(scope="module")
def gray(probe):
    return cv2.cvtColor(probe[0], cv2.COLOR_BGR2GRAY)


def evaluate(variant, profile="printed", **kwargs):
    return comparison.degradation_eval(variant, profile=profile, **kwargs)


# --- the probe itself --------------------------------------------------------------------

def test_probe_is_deterministic_and_has_every_degradation(probe):
    image, truth = probe
    again, _ = fixtures.degradation_probe()
    assert np.array_equal(image, again)
    for key in ("stains", "bleed", "folds", "faint", "plain_paper"):
        assert truth[key].sum() > 500, key
    assert set(truth["headings"]) == {"red", "orange"}
    assert len(truth["kashida"]) == 2 and len(truth["dots"]) > 100
    # degradation masks never overlap the clean ink
    for key in ("stains", "bleed", "folds"):
        assert not (truth[key] & truth["ink"]).any(), key


def test_grey_probe_is_the_luminance_of_the_colour_probe(probe):
    grey, _ = fixtures.degradation_probe(colour=False)
    assert np.array_equal(grey[:, :, 0], grey[:, :, 2])
    assert np.abs(grey[:, :, 0].astype(int) - cv2.cvtColor(probe[0], cv2.COLOR_BGR2GRAY)).max() <= 1


def test_orange_heading_has_little_luminance_contrast(probe, gray):
    _, truth = probe
    paper = np.median(gray[truth["plain_paper"]])
    assert paper - np.median(gray[truth["headings"]["orange"]]) < 30
    assert paper - np.median(gray[truth["headings"]["red"]]) > 100


# --- mark features ------------------------------------------------------------------------

def _stroke(blur, contrast, size=(80, 80)):
    page = np.full(size, 220.0, np.float32)
    page[30:50, 38:42] -= contrast
    page = cv2.GaussianBlur(page, (0, 0), blur) if blur else page
    return page


@pytest.mark.parametrize("contrast", [30.0, 150.0])
def test_sharpness_does_not_depend_on_contrast(contrast):
    sharp = _stroke(0.7, contrast)
    darkness = 1.0 - sharp / 220.0
    marks = mark_features(darkness, darkness > 0.02)
    reference = mark_features(1.0 - _stroke(0.7, 150.0) / 220.0, (1.0 - _stroke(0.7, 150.0) / 220.0) > 0.02)
    assert marks.sharpness[1] == pytest.approx(reference.sharpness[1], rel=0.15)


def test_blurred_marks_are_softer_than_sharp_ones():
    sharp = 1.0 - _stroke(0.7, 60.0) / 220.0
    blurred = 1.0 - _stroke(2.5, 60.0) / 220.0
    s_sharp = mark_features(sharp, sharp > 0.02).sharpness[1]
    s_blurred = mark_features(blurred, blurred > 0.02).sharpness[1]
    assert s_blurred < 0.7 * s_sharp


def test_tiles_split_a_page_wide_mark():
    darkness = np.zeros((100, 200), np.float32)
    darkness[50:52, :] = 0.5
    assert mark_features(darkness, darkness > 0.1).count == 2
    assert mark_features(darkness, darkness > 0.1, tile=20).count > 5


def test_marks_wholly_next_to_ignored_ink_have_no_sharpness():
    darkness = np.zeros((60, 60), np.float32)
    darkness[20:40, 20:24] = 0.8
    darkness[20:40, 25:27] = 0.1
    candidates = darkness > 0.05
    ink = darkness > 0.5
    marks = mark_features(darkness, candidates & ~ink, ignore=ink)
    assert np.isnan(marks.sharpness[1:]).all()


def test_paper_background_ignores_thick_strokes_and_follows_stains(probe, gray):
    _, truth = probe
    estimate = estimate_paper(gray)
    background = estimate.background
    assert np.median(background[truth["ink"]]) > np.median(gray[truth["plain_paper"]]) - 40
    # inside the stains the background is darker than on plain paper: stains are background
    assert np.median(background[truth["stains"]]) < np.median(background[truth["plain_paper"]]) - 10


# --- stain removal -------------------------------------------------------------------------

def test_stain_methods_check_their_input(probe, gray):
    with pytest.raises(ValueError):
        suppress_stains_alternative(probe[0], method="masked")             # colour as the grey image
    with pytest.raises(ValueError):
        suppress_stains_alternative(gray, method="legacy")                 # legacy is suppress_stains()
    with pytest.raises(ValueError):
        suppress_stains_alternative(gray, method="masked", window=3)
    with pytest.raises(ValueError):
        suppress_stains_alternative(gray, colour_image=probe[0][:100], method="lab")


def test_lab_without_colour_is_the_masked_method(gray):
    grey_bgr = cv2.cvtColor(gray, cv2.COLOR_GRAY2BGR)
    masked, _ = suppress_stains_alternative(gray, method="masked")
    for colour in (None, grey_bgr):
        lab, info = suppress_stains_alternative(gray, colour_image=colour, method="lab")
        assert np.array_equal(lab, masked)
        assert "grey input" in info["method"]


def test_stain_removal_does_not_change_its_input(probe, gray):
    before = gray.copy(), probe[0].copy()
    suppress_stains_alternative(gray, colour_image=probe[0], method="lab")
    assert np.array_equal(gray, before[0]) and np.array_equal(probe[0], before[1])


def test_lab_flattens_stains_and_keeps_coloured_headings(probe, gray):
    _, truth = probe
    result, info = suppress_stains_alternative(gray, colour_image=probe[0], method="lab")
    assert np.median(result[truth["stains"]]) >= 245
    assert np.median(result[truth["plain_paper"]]) >= 250
    assert np.median(result[truth["headings"]["orange"]]) < 120       # was 201 in luminance
    assert np.median(result[truth["text"] & ~truth["faint"]]) < 90
    assert set(info) >= {"marks", "stain_marks", "stain_pixels", "ink_pixels"}


def test_report_has_counts_only(probe, gray):
    for _, info in (suppress_stains_alternative(gray, colour_image=probe[0], method="lab"),
                    suppress_bleed_through_classified(gray, colour_image=probe[0]),
                    background_stretch(gray), colour_contrast_gray(probe[0])):
        assert all(isinstance(value, (int, float, str, type(None))) for value in info.values())


@pytest.mark.parametrize("method", ["masked", "lab"])
def test_stain_alternatives_remove_stains_in_the_pipeline(method):
    default = evaluate("default")
    result = evaluate(f"stain_{method}")
    assert result["stain_fg"] <= 0.01 < default["stain_fg"]
    assert result["bleed_fg"] <= 0.01
    assert result["f1"] >= default["f1"] + 0.08
    assert result["dot_recall"] >= 0.97 and result["split_rate"] <= 0.03


def test_lab_keeps_the_faded_heading_that_luminance_loses():
    assert evaluate("default")["heading_recall"]["orange"] == 0.0
    assert evaluate("stain_lab")["heading_recall"]["orange"] >= 0.9
    assert evaluate("stain_lab", profile="manuscript")["heading_recall"]["orange"] >= 0.9


def test_stain_alternatives_keep_more_faint_ink_than_the_legacy_closing():
    legacy = evaluate("stain_legacy")
    for method in ("masked", "lab"):
        assert evaluate(f"stain_{method}")["faint_recall"] >= legacy["faint_recall"] + 0.08
    assert evaluate("stain_masked", profile="manuscript")["faint_recall"] >= 0.9
    assert evaluate("stain_legacy", profile="manuscript")["faint_recall"] < 0.7


@pytest.mark.parametrize("profile", PROFILES)
def test_grey_input_gives_the_same_result_for_masked_and_lab(profile):
    masked = evaluate("stain_masked", profile=profile, colour=False)
    lab = evaluate("stain_lab", profile=profile, colour=False)
    assert {k: v for k, v in masked.items() if "seconds" not in k} == \
        {k: v for k, v in lab.items() if "seconds" not in k}


def test_masked_method_without_colour_still_removes_stains():
    result = evaluate("stain_masked", colour=False)
    assert result["stain_fg"] <= 0.01 and result["f1"] >= 0.89


# --- colour-preserving grey conversion -------------------------------------------------------

def test_colour_contrast_gray_of_a_grey_image_is_its_luminance(gray):
    grey_bgr = cv2.cvtColor(gray, cv2.COLOR_GRAY2BGR)
    for image in (gray, grey_bgr):
        result, _ = colour_contrast_gray(image)
        assert np.array_equal(result, gray)


def test_colour_contrast_gray_darkens_only_coloured_marks(probe, gray):
    _, truth = probe
    result, _ = colour_contrast_gray(probe[0])
    assert (result <= gray).all()                       # never lighter than the luminance
    assert np.median(result[truth["headings"]["orange"]]) < 120
    assert np.mean(result[truth["plain_paper"]] < gray[truth["plain_paper"]]) < 0.01
    assert np.mean(result[truth["stains"]] < gray[truth["stains"]] - 20) < 0.05


@pytest.mark.parametrize("profile", PROFILES)
def test_colour_contrast_keeps_the_faded_heading_in_every_profile(profile):
    default = evaluate("default", profile=profile)
    result = evaluate("gray_colour_contrast", profile=profile)
    assert result["heading_recall"]["orange"] >= max(0.8, default["heading_recall"]["orange"])
    assert result["heading_recall"]["red"] >= 0.98
    assert result["stain_fg"] <= default["stain_fg"] + 0.005
    assert result["ink_kept"] >= default["ink_kept"]


# --- bleed-through ------------------------------------------------------------------------------

def test_bleed_options_are_checked(probe, gray):
    with pytest.raises(ValueError):
        suppress_bleed_through_classified(probe[0])
    with pytest.raises(ValueError):
        suppress_bleed_through_classified(gray, sharpness=0.5)


@pytest.mark.parametrize("image,reason", [
    (np.full((200, 200), 230, np.uint8), "no marks"),
    (cv2.line(np.full((200, 200), 230, np.uint8), (20, 100), (180, 100), 30, 3), "too few dark front marks"),
])
def test_bleed_removal_does_nothing_without_a_reliable_reference(image, reason):
    result, info = suppress_bleed_through_classified(image)
    assert np.array_equal(result, image) and info["reason"] == reason


def test_bleed_removal_refuses_to_remove_too_much(gray):
    result, info = suppress_bleed_through_classified(gray, max_removed_share=0.0)
    assert np.array_equal(result, gray) and info["reason"] == "would remove too much"


def test_bleed_removal_never_touches_front_ink(probe, gray):
    _, truth = probe
    result, info = suppress_bleed_through_classified(gray, colour_image=probe[0])
    changed = result != gray
    assert info["removed_pixels"] > 0
    assert not changed[truth["ink"]].any()
    assert changed[truth["bleed"]].mean() > 0.1


@pytest.mark.parametrize("profile", ["printed", "manuscript"])
@pytest.mark.parametrize("colour", [True, False])
def test_bleed_classify_reduces_bleed_through_without_losing_ink(profile, colour):
    default = evaluate("default", profile=profile, colour=colour)
    result = evaluate("bleed_classify", profile=profile, colour=colour)
    assert result["bleed_fg"] <= 0.7 * default["bleed_fg"]
    assert result["ink_kept"] >= default["ink_kept"] - 0.002
    assert result["faint_recall"] >= default["faint_recall"] - 0.03
    assert result["dot_recall"] >= default["dot_recall"] - 0.01


@pytest.mark.parametrize("profile", PROFILES)
def test_bleed_classify_is_never_worse_than_the_legacy_method(profile):
    legacy = evaluate("bleed_legacy", profile=profile)
    result = evaluate("bleed_classify", profile=profile)
    assert result["bleed_fg"] <= legacy["bleed_fg"] + 0.002
    assert result["precision"] >= legacy["precision"] - 0.002


def test_bleed_between_the_lines_is_reduced_too():
    shifted = {"bleed_shift": (22, -13)}
    default = evaluate("default", **shifted)
    result = evaluate("bleed_classify", **shifted)
    assert result["bleed_fg"] <= 0.5 * default["bleed_fg"]
    assert result["ink_kept"] >= default["ink_kept"] - 0.002


# --- fold lines -------------------------------------------------------------------------------

def _binary(image):
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    return cv2.adaptiveThreshold(gray, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY, 51, 8)


def test_geometric_fold_removal_checks_its_input(probe):
    binary = _binary(probe[0])
    with pytest.raises(ValueError):
        remove_fold_lines_geometric(binary[:, :, None].repeat(3, axis=2))
    with pytest.raises(ValueError):
        remove_fold_lines_geometric(binary, text_mask=binary[:10])
    with pytest.raises(ValueError):
        remove_fold_lines_geometric(binary, min_length=3)


def test_geometric_fold_removal_keeps_kashida_and_removes_folds(probe):
    image, truth = probe
    binary = _binary(image)
    before = binary.copy()
    result, info = remove_fold_lines_geometric(binary)
    assert np.array_equal(binary, before)
    ink = result == 0
    folds = truth["folds"] & (binary == 0)
    assert ink[folds].mean() <= 0.1
    kashida = np.zeros_like(ink)
    for x0, y0, x1, y1 in truth["kashida"]:
        kashida[y0:y1, x0:x1] = True
    kashida &= truth["text"] & (binary == 0)
    assert ink[kashida].mean() >= 0.97
    assert info["horizontal_folds"] >= 1 and info["vertical_folds"] >= 1


def test_geometric_fold_removal_on_a_page_without_folds_changes_nothing():
    image, _ = fixtures.auto_probe("clean")
    binary = _binary(image)
    result, info = remove_fold_lines_geometric(binary)
    assert np.mean(result != binary) < 0.0005
    assert info["horizontal_folds"] == 0


def test_geometric_fold_removal_fixes_kashida_and_word_splits():
    default = evaluate("default", profile="printed-degraded")
    off = evaluate("fold_off", profile="printed-degraded")
    result = evaluate("fold_geometric", profile="printed-degraded")
    assert result["kashida_recall"] >= 0.95 and default["kashida_recall"] < 0.05
    assert result["split_rate"] <= off["split_rate"] + 0.01
    assert result["fold_fg"] <= 0.35 < off["fold_fg"]
    assert result["f1"] >= off["f1"]


@pytest.mark.parametrize("name", ["clean", "degraded", "low_contrast"])
def test_geometric_fold_removal_equals_no_removal_on_pages_without_folds(name):
    import image_enhancement_quality as quality
    image, truth = fixtures.auto_probe(name)
    off = quality.run(image, "printed-degraded", {**NO_GEOMETRY, "fold_line_removal": {"enabled": False}})
    geometric = quality.run(image, "printed-degraded", {**NO_GEOMETRY, "fold_line_removal": {"method": "geometric"}})
    assert np.array_equal(off, geometric)


@pytest.mark.parametrize("profile", ["printed", "delicate"])
def test_geometric_fold_removal_can_run_without_a_text_mask(profile):
    default = evaluate("default", profile=profile)
    result = evaluate("fold_geometric_on", profile=profile)
    assert result["fold_fg"] <= 0.5 * default["fold_fg"]
    assert result["kashida_recall"] >= 0.95 and result["split_rate"] <= default["split_rate"] + 0.01


# --- contrast ------------------------------------------------------------------------------------

def test_background_stretch_whitens_paper_and_keeps_ink(probe, gray):
    _, truth = probe
    result, info = background_stretch(gray)
    assert np.median(result[truth["plain_paper"]]) == 255
    assert np.median(result[truth["stains"]]) >= 250
    assert np.median(result[truth["text"] & ~truth["faint"]]) < 40
    assert np.median(result[truth["faint"]]) < 200
    assert info["low"] < info["high"]
    with pytest.raises(ValueError):
        background_stretch(probe[0])


THRESHOLD_CASES = {
    "base": {},
    "low_contrast": {"ink": 120.0, "background": 215.0},
    "stains_texture": {"texture": 8.0, "noise_sigma": 6.0},
    "strong_light": {"illumination": 140.0},
    "scale_2x": {"scale": 2.0},
}


@pytest.mark.parametrize("case", THRESHOLD_CASES)
def test_hybrid_threshold_on_printed_needs_no_clahe(case):
    """Stage 3 found false foreground of hybrid on printed: CLAHE amplifies texture before it."""
    clahe = comparison.contrast_threshold_eval("clahe_hybrid", **THRESHOLD_CASES[case])
    for variant in ("no_clahe_hybrid", "stretch_hybrid"):
        result = comparison.contrast_threshold_eval(variant, **THRESHOLD_CASES[case])
        assert result["false_fg_paper"] <= min(0.006, clahe["false_fg_paper"] + 0.0005), variant
        assert result["false_fg_stains"] <= min(0.01, clahe["false_fg_stains"] + 0.001), variant
        assert result["f1"] >= max(0.98, clahe["f1"]), variant
        assert result["faint_line_recall"] == 1.0 and result["dot_recall"] == 1.0


def test_stretch_removes_stains_but_loses_faint_ink_with_otsu():
    """background_stretch is no replacement for CLAHE with a global threshold: faint ink is lost."""
    default = evaluate("default")
    result = evaluate("contrast_stretch")
    assert result["stain_fg"] <= 0.005 and result["f1"] >= default["f1"]
    assert result["faint_recall"] < default["faint_recall"] - 0.3


# --- combined with the earlier alternatives -------------------------------------------------------

def test_stage4_alternatives_combined_on_printed_degraded():
    default = evaluate("default", profile="printed-degraded")
    combined = evaluate("stage4_all", profile="printed-degraded")
    assert combined["f1"] >= default["f1"] + 0.07
    assert combined["kashida_recall"] >= 0.95 and combined["split_rate"] <= 0.07
    assert combined["heading_recall"]["orange"] >= 0.95
    assert combined["bleed_fg"] <= 0.6 * default["bleed_fg"]


def test_stage4_with_the_stage_2_and_3_alternatives():
    """contextual speckle, morph_close background, hybrid threshold (robust deskew needs geometry)."""
    earlier = evaluate("default", profile="printed-degraded", combo=True)
    combined = evaluate("stage4_all", profile="printed-degraded", combo=True)
    assert combined["f1"] >= earlier["f1"] + 0.07
    assert combined["recall"] >= 0.97 and combined["dot_recall"] >= 0.95
    assert combined["kashida_recall"] >= 0.95 and combined["split_rate"] <= 0.05
    assert combined["faint_recall"] >= earlier["faint_recall"]


def test_stage4_with_robust_deskew_on_a_skewed_probe():
    # Replaces an ink-amount check (skewed / straight dark pixels within 15 %, then 25 %).
    # That number moved between OpenCV versions (+11 % with 5.0, +17 % with 4.13): the
    # input and the estimated angle are identical, cv2.warpAffine differs by up to 7 grey
    # levels, and geometric fold-line removal then deletes word pieces on one version only
    # (see test_image_enhancement_stage5.py). The count also mixed in canvas border lines.
    # Measured now, after registration onto the straight ground truth: residual skew, and
    # recall / ink kept against the straight page (fold-line removal off; it has its own
    # known-issue test).
    image, truth = fixtures.degradation_probe()
    overrides = comparison.degradation_overrides("stage4_all", combo=True, geometry=True)
    overrides.update({"orientation": {"enabled": False}, "perspective": {"enabled": False},
                      "fold_line_removal": {"enabled": False}})
    import image_enhancement_combinations as combinations
    result = combinations.skew_check(image, truth, overrides)
    assert not combinations.skew_check_failures(result), result

def test_stage_costs_are_reported():
    for variant in ("stain_lab", "bleed_classify", "fold_geometric", "contrast_stretch"):
        profile = "printed-degraded" if variant.startswith("fold") else "printed"
        cost = comparison.stage_cost(variant, profile=profile)
        assert cost["calls"] == 1 and 0 < cost["seconds"] < 10 and 0 < cost["peak_mb"] < 400
