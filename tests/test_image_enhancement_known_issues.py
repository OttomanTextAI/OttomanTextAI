"""
KNOWN ISSUES of the current image-enhancement pipeline, measured on
synthetic probes with ground truth (see tests/image_enhancement_quality.py).

Every test marked xfail(strict=True) asserts the DESIRED behaviour and fails
today. They are expected failures, reported as "xfailed", not hidden: when a
later change fixes an issue, the test passes, strict mode turns that into a
failure, and the marker must be removed in the same change. The algorithms
are deliberately not changed here.

Tests without the marker are controls: they show the measurement itself
works (the same probe passes on another profile or setting).

Stage 2 added configurable alternatives for two issues (dot loss and
printed-degraded thick-stroke hollowing). The production defaults are
unchanged until real documents and CER are evaluated, so the issue tests
of the default pipeline keep their markers; the same assertions on the
alternative run here as normal regression tests ("fixed by alternative").
Detailed comparisons are in tests/test_image_enhancement_alternatives.py.

Stage 3 added the same for deskew (deskew.method = robust) and
thresholding (local_threshold.method = hybrid), and measured two further
issues of the defaults (legacy deskew on larger angles and tiny angles;
fold-line removal cutting word baselines).

Stage 4 measured stains, bleed-through, fold lines and colour on
fixtures.degradation_probe() and added alternatives for them
(tests/test_image_enhancement_degradations.py); issues of the defaults that
no alternative fixes yet stay marked here too.

Numbers in the reasons were measured with OpenCV 5.0.0 / NumPy 2.4.6
(scripts/image_enhancement/measure_quality.py prints the full table).
"""

import pytest

import image_enhancement_comparison as comparison
import image_enhancement_fixtures as fixtures
import image_enhancement_quality as quality

KNOWN = "KNOWN ISSUE (measured, not fixed yet): "


def known_issue(reason):
    return pytest.mark.xfail(strict=True, reason=KNOWN + reason)


# --- dot / haraka loss ----------------------------------------------------------

@known_issue("printed-degraded removes 30-45 % of dots with radius <= 2 px; "
             "cause: speckle_removal_v4 (max_speckle_area 20) - without it all dots stay. "
             "Default unchanged; fixed by speckle_removal_v4.method=contextual (see below)")
@pytest.mark.parametrize("radius", [1.0, 1.5, 2.0])
def test_printed_degraded_keeps_small_dots(radius):
    assert quality.dot_retention("printed-degraded", radius) >= 0.95


@pytest.mark.parametrize("radius", [1.0, 1.5, 2.0, 3.0])
def test_fixed_by_alternative_contextual_speckle_keeps_small_dots(radius):
    assert quality.dot_retention("printed-degraded", radius, variant="contextual_speckle") >= 0.95


@pytest.mark.parametrize("profile", ["printed", "delicate"])
@pytest.mark.parametrize("radius", [1.0, 1.5, 2.0])
def test_control_other_profiles_keep_small_dots(profile, radius):
    assert quality.dot_retention(profile, radius) >= 0.95


def test_control_dot_loss_comes_from_speckle_removal_v4():
    image, truth = quality.fixtures.dot_probe(1.5)
    without_v4 = quality.run(image, "printed-degraded",
                             {**quality.NO_GEOMETRY, "speckle_removal_v4": {"enabled": False}})
    ink = quality.output_ink(without_v4, image.shape)
    kept = sum(ink[max(0, cy - 2):cy + 3, max(0, cx - 2):cx + 3].any() for cx, cy, _ in truth["dots"])
    assert kept / len(truth["dots"]) >= 0.95


# --- hollow thick strokes ---------------------------------------------------------

@known_issue("delicate hollows strokes >= 16 px wide (core fill 0.31 at 16 px, 0 at 24 px); "
             "cause: adaptive threshold block_size 31 after x2 upscaling is narrower than the stroke")
@pytest.mark.parametrize("width", [16, 24])
def test_delicate_keeps_thick_strokes_filled(width):
    assert quality.thick_stroke_fill("delicate")[width] >= 0.9


@pytest.mark.parametrize("width", [16, 24, 40])
def test_fixed_by_alternative_hybrid_threshold_keeps_delicate_strokes_filled(width):
    assert quality.thick_stroke_fill("delicate", variant="hybrid_threshold")[width] >= 0.9


@known_issue("printed-degraded hollows strokes >= 24 px wide (core fill 0.23 at 24 px); "
             "cause: background_normalization kernel_size 31 flattens wide strokes. "
             "Default unchanged; fixed by method=morph_close + adaptive_kernel (see below)")
def test_printed_degraded_keeps_thick_strokes_filled():
    assert quality.thick_stroke_fill("printed-degraded")[24] >= 0.9


def test_fixed_by_alternative_morph_close_keeps_thick_strokes_filled():
    fill = quality.thick_stroke_fill("printed-degraded", variant="morph_close_adaptive")
    assert fill[16] >= 0.9 and fill[24] >= 0.9


@known_issue("printed-degraded hollows 40 px strokes (core fill 0 by default, 0.55 with "
             "morph_close + adaptive kernel, 0.54 with background normalization off); remaining "
             "cause: adaptive threshold block_size 51. Fixed by morph_close + local_threshold hybrid")
@pytest.mark.parametrize("variant", ["default", "morph_close_adaptive"])
def test_printed_degraded_keeps_very_thick_strokes_filled(variant):
    assert quality.thick_stroke_fill("printed-degraded", variant=variant)[40] >= 0.9


def test_fixed_by_alternative_morph_close_and_hybrid_threshold_fill_40px_strokes():
    fill = quality.thick_stroke_fill("printed-degraded", variant="morph_close_hybrid")
    assert min(fill.values()) >= 0.9, fill


@pytest.mark.parametrize("profile", ["printed", "manuscript"])
def test_control_global_threshold_keeps_thick_strokes_filled(profile):
    assert min(quality.thick_stroke_fill(profile).values()) >= 0.9


@pytest.mark.parametrize("profile", ["printed-degraded", "delicate"])
def test_control_normal_strokes_are_not_hollowed(profile):
    fill = quality.thick_stroke_fill(profile)
    assert fill[4] >= 0.9 and fill[8] >= 0.9


# --- thin line loss -----------------------------------------------------------------

@known_issue("printed drops faint hairlines (ink 160 on paper 236, 1-2 px): recall 0; "
             "cause: one global Otsu threshold set by the dark text")
@pytest.mark.parametrize("thickness", [1, 2])
def test_printed_keeps_faint_hairlines(thickness):
    assert quality.thin_line_recall("printed")[(160.0, thickness)] >= 0.9


@pytest.mark.parametrize("profile", ["printed", "printed-degraded", "delicate"])
def test_control_dark_hairlines_are_kept(profile):
    recall = quality.thin_line_recall(profile)
    assert all(recall[(ink, thickness)] >= 0.9 for ink in (30.0, 110.0) for thickness in (1, 2))


@pytest.mark.parametrize("profile", ["printed-degraded", "delicate"])
def test_control_adaptive_profiles_keep_faint_hairlines(profile):
    recall = quality.thin_line_recall(profile)
    assert recall[(160.0, 1)] >= 0.9 and recall[(160.0, 2)] >= 0.9


# --- deskew cropping ------------------------------------------------------------------

@known_issue("deskew rotates on a canvas of the same size: on a tightly cropped skewed page "
             "3.8 % (2 deg), 5.5 % (4 deg), 6.7 % (6 deg) of the ink is cut off at the corners")
@pytest.mark.parametrize("angle", [2.0, 4.0, 6.0])
def test_deskew_keeps_all_ink(angle):
    assert quality.deskew_ink_kept(angle)["ink_kept"] >= 0.995


@known_issue("deskew fills uncovered corners with pure white (255) instead of the paper tone "
             "(237 here), adding artificial edges on grey or tinted paper")
def test_deskew_fills_corners_with_the_paper_tone():
    assert quality.deskew_ink_kept(4.0)["white_fill_ratio"] < 0.001


@pytest.mark.parametrize("angle", [2.0, 4.0, 6.0])
def test_fixed_by_alternative_robust_deskew_keeps_all_ink(angle):
    # skew_page(crop=True) is the same situation as skew_probe: text into the corners
    assert comparison.deskew_eval("robust", angle)["ink_cropped"] == 0.0


def test_fixed_by_alternative_robust_deskew_fills_corners_with_the_paper_tone():
    output, info = comparison.deskew_image_robust(fixtures.skew_probe(4.0))
    assert info["rotated"] and (comparison.cv2.cvtColor(output, comparison.cv2.COLOR_BGR2GRAY) >= 254).mean() < 0.001


@known_issue("legacy deskew on larger angles: on a tightly cropped page at 6 degrees too few "
             "text lines stay inside the frame and nothing is rotated; at 10 degrees the "
             "estimate is 3.7 degrees off")
@pytest.mark.parametrize("angle", [6.0, 10.0])
def test_legacy_deskew_corrects_larger_angles(angle):
    assert comparison.deskew_eval("legacy", angle)["residual_skew"] <= 0.5


@pytest.mark.parametrize("angle", [0.5, 1.0, 2.0, 4.0, 6.0, 10.0])
def test_fixed_by_alternative_robust_deskew_corrects_larger_angles(angle):
    assert comparison.deskew_eval("robust", angle)["residual_skew"] <= 0.2


@known_issue("legacy deskew rotates for tiny angles (0.2 degrees here), which only resamples "
             "the page: thin strokes lose dark pixels and corners turn white")
def test_legacy_deskew_does_not_rotate_tiny_angles():
    assert not comparison.deskew_eval("legacy", 0.2)["rotated"]


def test_fixed_by_alternative_robust_deskew_does_not_rotate_tiny_angles():
    for angle in (0.0, 0.2):
        result = comparison.deskew_eval("robust", angle)
        assert not result["rotated"] and result["unchanged"]


def test_control_deskew_estimates_the_angle_direction():
    for angle in (2.0, 4.0):
        estimated = quality.deskew_ink_kept(angle)["estimated_angle"]
        assert estimated < 0 and abs(abs(estimated) - angle) < 0.5


# --- automatic profile selection ----------------------------------------------------

@known_issue("auto picks printed on a strongly shaded page (ground-truth F1 0.93) although "
             "delicate reaches 0.999; cause: candidates are scored by similarity to a plain "
             "Otsu threshold of the input, so the Otsu-like profile always scores ~1.0")
def test_auto_picks_a_near_best_profile_on_a_shaded_page():
    assert quality.auto_behaviour("shadow")["f1_lost_by_auto"] <= 0.01


@pytest.mark.parametrize("name", ["clean", "low_contrast", "degraded", "thin_strokes"])
def test_control_auto_choice_is_near_best_on_other_probes(name):
    assert quality.auto_behaviour(name)["f1_lost_by_auto"] <= 0.01


@pytest.mark.parametrize("name", ["clean", "degraded", "shadow"])
def test_control_auto_choice_is_stable_under_small_brightness_changes(name):
    choices = quality.auto_stability(name)
    assert len(set(choices.values())) == 1, choices


# --- fold-line removal cuts word baselines (found in stage 3) -----------------------

@known_issue("printed-degraded fold-line removal deletes the long horizontal baseline strokes "
             "of words: 21 % of the letter components of a clean page are split, recall drops "
             "from 0.985 to 0.951 (0.432 split on the speckle probe); not changed in this stage")
def test_fold_line_removal_keeps_word_baselines():
    image, truth = fixtures.auto_probe("clean")
    ink = quality.output_ink(quality.run(image, "printed-degraded", quality.NO_GEOMETRY), image.shape)
    assert comparison.split_rate(ink, truth) <= 0.02


def test_control_baselines_are_kept_without_fold_line_removal():
    image, truth = fixtures.auto_probe("clean")
    overrides = {**quality.NO_GEOMETRY, "fold_line_removal": {"enabled": False}}
    ink = quality.output_ink(quality.run(image, "printed-degraded", overrides), image.shape)
    assert comparison.split_rate(ink, truth) <= 0.02


def test_fixed_by_alternative_geometric_fold_removal_keeps_word_baselines():
    image, truth = fixtures.auto_probe("clean")
    overrides = {**quality.NO_GEOMETRY, "fold_line_removal": {"method": "geometric"}}
    ink = quality.output_ink(quality.run(image, "printed-degraded", overrides), image.shape)
    assert comparison.split_rate(ink, truth) <= 0.02


# --- stains, bleed-through, fold lines, colour (stage 4) ------------------------------

@known_issue("printed-degraded fold-line removal deletes kashida strokes (recall 0.00 on the "
             "degradation probe, 42 % of letters split); fixed by fold_line_removal.method=geometric")
def test_fold_line_removal_keeps_kashida():
    assert comparison.degradation_eval("default", profile="printed-degraded")["kashida_recall"] >= 0.95


def test_fixed_by_alternative_geometric_fold_removal_keeps_kashida():
    result = comparison.degradation_eval("fold_geometric", profile="printed-degraded")
    assert result["kashida_recall"] >= 0.95 and result["split_rate"] <= 0.07


def test_control_kashida_is_kept_without_fold_line_removal():
    assert comparison.degradation_eval("fold_off", profile="printed-degraded")["kashida_recall"] >= 0.95


@pytest.mark.parametrize("profile", ["printed", "manuscript"])
@known_issue("the luminance grey conversion (cv2 BGR2GRAY) loses a faded orange heading: recall "
             "0.00 in printed and manuscript (25 grey levels of contrast); fixed by "
             "grayscale.method=colour_contrast and stain_suppression.method=lab")
def test_grey_conversion_keeps_faded_coloured_headings(profile):
    assert comparison.degradation_eval("default", profile=profile)["heading_recall"]["orange"] >= 0.8


@pytest.mark.parametrize("profile", ["printed", "manuscript"])
@pytest.mark.parametrize("variant", ["gray_colour_contrast", "stain_lab"])
def test_fixed_by_alternative_colour_keeps_faded_coloured_headings(profile, variant):
    assert comparison.degradation_eval(variant, profile=profile)["heading_recall"]["orange"] >= 0.8


def test_control_dark_red_heading_survives_the_grey_conversion():
    assert comparison.degradation_eval("default", profile="printed")["heading_recall"]["red"] >= 0.98


@pytest.mark.parametrize("profile", ["printed", "delicate", "manuscript"])
@known_issue("printed / delicate / manuscript keep stains as foreground (6-15 % of the stain area "
             "on the degradation probe: 0.127 / 0.046 / 0.145); fixed for printed and manuscript by "
             "stain_suppression.method=lab, delicate not fixed (its adaptive threshold after 2x "
             "upscaling keeps the stain edges)")
def test_stains_do_not_become_foreground(profile):
    assert comparison.degradation_eval("default", profile=profile)["stain_fg"] <= 0.02


@pytest.mark.parametrize("profile", ["printed", "manuscript"])
def test_fixed_by_alternative_lab_stain_removal_removes_stains(profile):
    result = comparison.degradation_eval("stain_lab", profile=profile)
    assert result["stain_fg"] <= 0.02 and result["ink_kept"] >= 0.99


@known_issue("the legacy stain suppression (closing 31 px, off in every profile) removes stains "
             "but loses faint ink: faint-word recall 0.91 -> 0.62 in printed; the masked / lab "
             "alternatives keep more (0.75 / 0.72) but not all - not fixed")
def test_stain_suppression_keeps_faint_ink():
    assert comparison.degradation_eval("stain_legacy")["faint_recall"] >= 0.85


@pytest.mark.parametrize("profile", ["printed", "delicate"])
@known_issue("the legacy bleed-through suppression (off in every profile) makes bleed-through "
             "worse: foreground on bleed-through 0.062 -> 0.096 (printed), 0.202 -> 0.716 "
             "(delicate); fixed by bleed_through.method=classify (never worse than the stage off)")
def test_bleed_through_suppression_does_not_add_foreground(profile):
    default = comparison.degradation_eval("default", profile=profile)
    assert comparison.degradation_eval("bleed_legacy", profile=profile)["bleed_fg"] <= default["bleed_fg"]


@pytest.mark.parametrize("profile", ["printed", "delicate"])
def test_fixed_by_alternative_classified_bleed_removal_does_not_add_foreground(profile):
    default = comparison.degradation_eval("default", profile=profile)
    result = comparison.degradation_eval("bleed_classify", profile=profile)
    assert result["bleed_fg"] <= default["bleed_fg"] + 0.005
    assert result["ink_kept"] >= default["ink_kept"] - 0.002


@known_issue("bleed-through that touches the front text is kept by every method: delicate keeps "
             "20 % of it as foreground; the classifier leaves marks it cannot measure apart from "
             "the front ink, on purpose (no aggressive cleaning) - not fixed")
def test_bleed_through_next_to_text_is_removed():
    assert comparison.degradation_eval("bleed_classify", profile="delicate")["bleed_fg"] <= 0.05


@known_issue("hybrid threshold after CLAHE on normal printed pages turns paper texture into "
             "foreground (3.9 % of the paper, F1 0.874 on the textured probe); fixed by switching "
             "CLAHE off or clahe.method=background_stretch")
def test_hybrid_threshold_after_clahe_keeps_paper_white():
    result = comparison.contrast_threshold_eval("clahe_hybrid", texture=8.0, noise_sigma=6.0)
    assert result["false_fg_paper"] <= 0.01


@pytest.mark.parametrize("variant", ["no_clahe_hybrid", "stretch_hybrid"])
def test_fixed_by_alternative_hybrid_threshold_keeps_paper_white(variant):
    result = comparison.contrast_threshold_eval(variant, texture=8.0, noise_sigma=6.0)
    assert result["false_fg_paper"] <= 0.01


def test_control_otsu_after_clahe_keeps_paper_white():
    result = comparison.contrast_threshold_eval("clahe_otsu", texture=8.0, noise_sigma=6.0)
    assert result["false_fg_paper"] <= 0.01
