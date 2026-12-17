"""
Stage 5: combined evaluation, automatic profile selection, shared
computations, the robust-deskew regression check and the OCR evaluation
script.

Production defaults are unchanged (auto_selection.method "legacy"); the
"quality" method is only reachable through configuration or overrides.
"""

from __future__ import annotations

import copy
import importlib.util
import json
from pathlib import Path

import cv2
import numpy as np
import pytest

import image_enhancement_combinations as combinations
import image_enhancement_comparison as comparison
import image_enhancement_evaluation_set as evaluation_set
import image_enhancement_fixtures as fixtures
import src.image_enhancement.preprocess as preprocess_module
from image_enhancement_quality import NO_GEOMETRY, auto_behaviour
from src.image_enhancement.auto_quality import analyse_input, choose_profile, quality_score
from src.image_enhancement.paper_background import normalized_convolution, working_lab, bgr_to_lab, to_working_size
from src.image_enhancement.pipeline_config import DEFAULT_PIPELINE_PARAMETERS, validate_stage_overrides
from src.image_enhancement.preprocess import (
    AUTO_PROFILES,
    _auto_selection,
    _legacy_auto_choice,
    _load_preprocessing_config,
    _score_enhancement_candidate,
    _select_auto_profile,
    preprocess_image,
)
from src.image_enhancement.stain_removal import colour_contrast_gray, suppress_stains_alternative
from src.image_enhancement.bleed_through_classify import suppress_bleed_through_classified

ROOT = Path(__file__).resolve().parents[1]
KNOWN = "known issue (stage 5, documented, default unchanged): "


def known_issue(reason):
    return pytest.mark.xfail(strict=True, reason=KNOWN + reason)


def _skew_setup(fold=None):
    image, truth = fixtures.degradation_probe()
    overrides = comparison.degradation_overrides("stage4_all", combo=True, geometry=True)
    overrides.update({"orientation": {"enabled": False}, "perspective": {"enabled": False},
                      "fold_line_removal": fold or {"enabled": False}})
    return image, truth, overrides


# --- evaluation pages --------------------------------------------------------------------

def test_evaluation_pages_are_deterministic_and_read_only():
    first, truth, spec = evaluation_set.evaluation_page(0)
    evaluation_set._page.cache_clear()
    again, truth_again, _ = evaluation_set.evaluation_page(0)
    assert np.array_equal(first, again) and np.array_equal(truth["ink"], truth_again["ink"])
    assert not first.flags.writeable
    assert spec["kind"] == "printed_clean"


def test_evaluation_pages_differ_from_the_development_pages():
    for index in range(4):
        evaluation, _, eval_spec = evaluation_set.evaluation_page(index)
        development, _, dev_spec = evaluation_set.development_page(index)
        assert evaluation.shape != development.shape or not np.array_equal(evaluation, development)
        assert eval_spec["shape"] != fixtures.PAGE_SIZE
    assert evaluation_set.EVALUATION_SEED - evaluation_set.DEVELOPMENT_SEED > 10_000


def test_evaluation_pages_cover_every_kind_with_ground_truth():
    kinds = set()
    for name, index in combinations.evaluation_pages():
        image, truth, spec = evaluation_set.evaluation_page(index)
        kinds.add(spec["kind"])
        assert truth["ink"].shape == image.shape[:2] and 0.02 < truth["ink"].mean() < 0.25
        assert truth["plain_paper"].any()
    assert kinds == set(evaluation_set.KINDS)


def test_degraded_evaluation_pages_carry_their_degradations():
    for index in (1, 5, 9):
        _, truth, spec = evaluation_set.evaluation_page(index)
        assert spec["kind"] == "printed_degraded"
        assert truth["bleed"].any() and truth["folds"].any() and spec["stains"]


# --- combinations helpers -----------------------------------------------------------------

def test_overrides_for_merges_factors_on_the_same_stage():
    overrides = combinations.overrides_for({"contrast": "stretch", "stain": "lab"},
                                           extra={"clahe": {"deadband": 2}})
    assert overrides["clahe"] == {"enabled": True, "method": "background_stretch", "deadband": 2}
    assert overrides["deskew"] == {"enabled": False}
    validate_stage_overrides(overrides)


def test_page_metrics_score_perfect_and_empty_outputs():
    _, truth, _ = evaluation_set.evaluation_page(0)
    perfect = combinations.page_metrics(truth["ink"], truth)
    empty = combinations.page_metrics(np.zeros_like(truth["ink"]), truth)
    assert perfect["f1"] == 1.0 and perfect["score"] > 0.99
    assert empty["score"] < 0.3


def test_registration_recovers_a_translation():
    _, truth, _ = evaluation_set.evaluation_page(0)
    moved = np.roll(truth["ink"], (7, -11), axis=(0, 1))
    padded = np.pad(moved, ((20, 20), (30, 30)))
    aligned, shift = combinations.register(padded, truth["ink"])
    assert shift == (-7, 11)
    assert (aligned & truth["ink"]).sum() / truth["ink"].sum() > 0.97


# --- robust deskew regression check, verified with deliberate faults -----------------------

def test_skew_check_passes_on_the_unchanged_pipeline():
    image, truth, overrides = _skew_setup()
    result = combinations.skew_check(image, truth, overrides)
    assert not combinations.skew_check_failures(result), result


def test_skew_check_catches_a_missing_deskew():
    image, truth, overrides = _skew_setup()
    overrides["deskew"] = {"enabled": False}
    failures = combinations.skew_check_failures(combinations.skew_check(image, truth, overrides))
    assert any("residual skew" in failure for failure in failures)


def test_skew_check_catches_a_rotation_in_the_wrong_direction(monkeypatch):
    original = preprocess_module.deskew_image_robust

    def wrong_way(image, angle=None, **options):
        from src.image_enhancement.deskew_robust import estimate_skew
        estimate = estimate_skew(image)
        return original(image, angle=-estimate.angle, **options)

    monkeypatch.setattr(preprocess_module, "deskew_image_robust", wrong_way)
    image, truth, overrides = _skew_setup()
    failures = combinations.skew_check_failures(combinations.skew_check(image, truth, overrides))
    assert any("residual skew" in failure for failure in failures)


def test_skew_check_catches_stroke_loss_in_the_rotation(monkeypatch):
    original = preprocess_module.deskew_image_robust

    def thinning(image, **options):
        output, info = original(image, **options)
        if info["rotated"]:
            output = cv2.dilate(output, np.ones((3, 3), np.uint8))   # paper grows: strokes thin
        return output, info

    monkeypatch.setattr(preprocess_module, "deskew_image_robust", thinning)
    image, truth, overrides = _skew_setup()
    failures = combinations.skew_check_failures(combinations.skew_check(image, truth, overrides))
    assert any("recall_change" in failure or "ink_kept_change" in failure for failure in failures)


def test_cross_version_difference_comes_from_the_rotation_only():
    # Same deskewed input -> same output: the pipeline after the rotation is deterministic;
    # OpenCV versions differ only in cv2.warpAffine (up to 7 grey levels).
    image, _, overrides = _skew_setup(fold={"method": "geometric"})
    from src.image_enhancement.deskew_robust import rotate_image
    deskewed = rotate_image(fixtures._rotate(image, 3.0, 225), -3.0)
    no_deskew = {**overrides, "deskew": {"enabled": False}}
    first = preprocess_image(deskewed, profile="printed-degraded", stage_overrides=no_deskew)
    second = preprocess_image(deskewed.copy(), profile="printed-degraded", stage_overrides=no_deskew)
    assert np.array_equal(first, second)


@known_issue("geometric fold-line removal on a deskewed page deletes word pieces (40-50 px) where "
             "the slightly uneven fold crosses text: recall -0.03..-0.05 at +3 or -2 degrees "
             "(which angle depends on the OpenCV version: warpAffine differs by a few grey levels); "
             "the 25 % ink-amount tolerance used before hid it. Legacy fold removal loses more")
def test_geometric_fold_removal_keeps_text_after_robust_deskew():
    image, truth, overrides = _skew_setup(fold={"method": "geometric"})
    result = combinations.skew_check(image, truth, overrides)
    assert not combinations.skew_check_failures(result), result


# --- automatic profile selection --------------------------------------------------------------

def _legacy_auto_before(image, overrides=None):
    """The earlier procedure: every candidate runs the geometry stages itself."""
    preview = preprocess_module._create_auto_preview(image, DEFAULT_PIPELINE_PARAMETERS["auto_selection"][
        "preview_max_long_edge"])
    scores, details = {}, {}
    for profile in AUTO_PROFILES:
        candidate = preprocess_image(preview, profile=profile, stage_overrides=overrides)
        scores[profile], details[profile] = _score_enhancement_candidate(candidate, reference_image=preview,
                                                                         return_details=True)
    return _legacy_auto_choice(scores, details), scores


@pytest.mark.parametrize("name", ["clean", "degraded", "shadow"])
def test_shared_geometry_keeps_the_legacy_scores(name):
    image, _ = fixtures.auto_probe(name)
    selected, scores = _legacy_auto_before(image)
    result = _auto_selection(image)
    assert result["selected"] == selected
    assert result["legacy_scores"] == {k: round(v, 4) for k, v in scores.items()}


def test_shared_geometry_keeps_the_legacy_choice_with_deskew_on_a_turned_page():
    image = fixtures.skew_page(3.0)
    for overrides in (None, {"deskew": {"method": "robust"}}):
        selected, _ = _legacy_auto_before(image, overrides)
        assert _select_auto_profile(image, stage_overrides=overrides) == selected


def test_legacy_is_the_default_auto_method():
    assert DEFAULT_PIPELINE_PARAMETERS["auto_selection"]["method"] == "legacy"
    config = _load_preprocessing_config()
    assert config["pipeline"]["auto_selection"]["method"] == "legacy"
    image, _ = fixtures.auto_probe("clean")
    assert _auto_selection(image)["method"] == "legacy"


def test_quality_method_fixes_the_shaded_page_choice():
    # The development probe of the stage-1 known issue (used while setting the score).
    image, mask = fixtures.auto_probe("shadow")
    overrides = {**NO_GEOMETRY, "auto_selection": {"method": "quality"}}
    selected = _select_auto_profile(image, stage_overrides=overrides)
    f1 = auto_behaviour("shadow")["f1"]
    assert max(f1.values()) - f1[selected] <= 0.01


@pytest.mark.parametrize("name", ["clean", "low_contrast", "degraded", "thin_strokes"])
def test_control_quality_method_is_near_best_where_legacy_is(name):
    image, _ = fixtures.auto_probe(name)
    overrides = {**NO_GEOMETRY, "auto_selection": {"method": "quality"}}
    selected = _select_auto_profile(image, stage_overrides=overrides)
    f1 = auto_behaviour(name)["f1"]
    assert max(f1.values()) - f1[selected] <= 0.01


def test_low_confidence_falls_back_to_legacy_or_a_fixed_profile():
    image, _ = fixtures.auto_probe("degraded")
    legacy = _select_auto_profile(image, stage_overrides=NO_GEOMETRY)
    result = _auto_selection(image, stage_overrides={**NO_GEOMETRY, "auto_selection": {
        "method": "quality", "min_quality": 1.0}})
    assert result["selected"] == legacy and result["reason"].startswith("low quality")
    fixed = _auto_selection(image, stage_overrides={**NO_GEOMETRY, "auto_selection": {
        "method": "quality", "min_quality": 1.0, "fallback": "manuscript"}})
    assert fixed["selected"] == "manuscript"


def test_ties_are_broken_by_the_legacy_score():
    options = {"min_quality": 0.5, "tie_margin": 0.02, "fallback": "legacy"}
    quality = {"printed": 0.90, "delicate": 0.91, "manuscript": 0.70}
    legacy = {"printed": 0.95, "delicate": 0.80, "manuscript": 0.99}
    assert choose_profile(quality, legacy, options) == ("printed", "tie: legacy score among tied candidates")
    assert choose_profile(quality, legacy, {**options, "tie_margin": 0.0})[0] == "delicate"


def test_prescreen_runs_fewer_full_preview_candidates():
    image, _, _ = evaluation_set.evaluation_page(1, 2.0)
    overrides = {**NO_GEOMETRY, "auto_selection": {"method": "quality", "prescreen_max_long_edge": 500,
                                                   "prescreen_margin": 0.0}}
    result = _auto_selection(np.array(image), stage_overrides=overrides)
    assert set(result["prescreen"]) == set(AUTO_PROFILES)
    assert len(result["quality"]) < len(AUTO_PROFILES)
    assert result["selected"] in AUTO_PROFILES


def test_invalid_auto_options_are_rejected():
    for bad in ({"method": "best"}, {"min_quality": 1.5}, {"fallback": "nothing"},
                {"prescreen_max_long_edge": -1}, {"unknown": 1}):
        with pytest.raises((TypeError, ValueError)):
            validate_stage_overrides({"auto_selection": bad})


def _evidence_page():
    image, mask = fixtures.auto_probe("clean")
    return image, mask, analyse_input(image)


def test_quality_score_prefers_the_clean_output_over_broken_ones():
    image, mask, evidence = _evidence_page()
    clean = np.where(mask, 0, 255).astype(np.uint8)
    good, _ = quality_score(clean, evidence)
    empty, _ = quality_score(np.full_like(clean, 255), evidence)
    stained = clean.copy()
    cv2.circle(stained, (320, 240), 120, 0, -1)                       # a big black blob
    noisy = clean.copy()
    rng = np.random.default_rng(3)
    ys, xs = rng.integers(0, 480, 2500), rng.integers(0, 640, 2500)
    noisy[ys, xs] = 0                                                  # salt on paper
    broken = clean.copy()
    broken[:, ::6] = 255                                               # strokes cut every 6 px
    scores = {name: quality_score(output, evidence)[0]
              for name, output in (("stained", stained), ("noisy", noisy), ("broken", broken))}
    assert good > max(scores.values()) and good > empty + 0.3
    _, criteria = quality_score(broken, evidence)
    assert criteria["integrity"] < 0.6


def test_quality_score_does_not_need_otsu_similarity():
    # A candidate with the shading removed must not lose against one that keeps it.
    image, mask = fixtures.auto_probe("shadow")
    evidence = analyse_input(image)
    clean = np.where(mask, 0, 255).astype(np.uint8)
    otsu = cv2.threshold(cv2.cvtColor(image, cv2.COLOR_BGR2GRAY), 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)[1]
    assert quality_score(clean, evidence)[0] > quality_score(otsu, evidence)[0]


# --- shared computations ---------------------------------------------------------------------

def test_config_cache_hands_out_independent_copies(tmp_path):
    first = _load_preprocessing_config()
    first["profiles"]["printed"]["clahe_enabled"] = "changed"
    assert _load_preprocessing_config()["profiles"]["printed"]["clahe_enabled"] != "changed"
    path = tmp_path / "config.yaml"
    path.write_text((ROOT / "configs/image_enhancement.yaml").read_text(encoding="utf-8"), encoding="utf-8")
    assert _load_preprocessing_config(path)["orientation"]["enabled"] is False
    path.write_text(path.read_text(encoding="utf-8").replace("enabled: false", "enabled: true", 1), encoding="utf-8")
    assert _load_preprocessing_config(path)["orientation"]["enabled"] is True


def test_working_lab_cache_returns_the_same_values_once():
    image, _ = fixtures.degradation_probe()
    cache = {}
    first = working_lab(image, 800, cache)
    assert working_lab(image, 800, cache) is first and not first.flags.writeable
    reference = bgr_to_lab(to_working_size(cv2.GaussianBlur(image, (3, 3), 0), 800)[0])
    assert np.array_equal(first, reference)
    assert working_lab(image, 400, cache) is not first


def _normalized_convolution_reference(values, weight, sigma, fallback):
    """The implementation before the stage-5 speed-up (boolean indexing, both scales)."""
    from src.image_enhancement.paper_background import _shrink, to_full_size
    shape = values.shape[:2]
    values = values.astype(np.float32)
    weight = weight.astype(np.float32)
    factor = max(1, int(sigma / 2.5))
    weighted = values * (weight if values.ndim == 2 else weight[:, :, None])
    small_weighted, small_weight = _shrink(weighted, factor), _shrink(weight, factor)
    small_sigma = sigma / factor
    result = fallback.astype(np.float32).copy()
    filled = np.zeros(shape, bool)
    for scale in (1.0, 4.0):
        numerator = to_full_size(cv2.GaussianBlur(small_weighted, (0, 0), small_sigma * scale), shape)
        denominator = to_full_size(cv2.GaussianBlur(small_weight, (0, 0), small_sigma * scale), shape)
        valid = (denominator > 0.02) & ~filled
        if values.ndim == 2:
            result[valid] = numerator[valid] / denominator[valid]
        else:
            result[valid] = numerator[valid] / denominator[valid][:, None]
        filled |= valid
    return result


@pytest.mark.parametrize("channels", [1, 3])
@pytest.mark.parametrize("hole", [0, 60, 200])
def test_faster_normalized_convolution_is_bit_identical(channels, hole):
    rng = np.random.default_rng(channels + hole)
    shape = (300, 420)
    values = rng.uniform(0, 255, shape if channels == 1 else shape + (3,)).astype(np.float32)
    weight = rng.random(shape) > 0.3
    if hole:
        weight[50:50 + hole, 80:80 + hole] = False
    fallback = np.full(values.shape, 128.0, np.float32)
    new = normalized_convolution(values, weight, 6.0, fallback)
    old = _normalized_convolution_reference(values, weight, 6.0, fallback)
    assert np.array_equal(new, old)


def test_colour_alternatives_give_the_same_output_with_a_shared_lab_cache():
    image, _ = fixtures.degradation_probe()
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    cache = {}
    with_cache = [colour_contrast_gray(image, lab_cache=cache)[0],
                  suppress_bleed_through_classified(gray, colour_image=image, lab_cache=cache)[0],
                  suppress_stains_alternative(gray, colour_image=image, method="lab", lab_cache=cache)[0]]
    without = [colour_contrast_gray(image)[0],
               suppress_bleed_through_classified(gray, colour_image=image)[0],
               suppress_stains_alternative(gray, colour_image=image, method="lab")[0]]
    assert len(cache) == 1
    for a, b in zip(with_cache, without):
        assert np.array_equal(a, b)


# --- OCR evaluation script (no Kraken run here) -------------------------------------------------

def _ocr_module():
    spec = importlib.util.spec_from_file_location("evaluate_ocr", ROOT / "scripts/image_enhancement/evaluate_ocr.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_ocr_metrics_count_error_types():
    ocr = _ocr_module()
    for hypothesis, kind in (("abxd uvw", "substitutions"), ("abd uvw", "deletions"), ("abcdz uvw", "insertions")):
        scores = ocr.text_scores("abcd uvw", hypothesis)
        assert scores[kind] == 1 and scores["char_errors"] == 1, (hypothesis, scores)
        assert abs(scores["cer"] - 1 / 8) < 1e-9 and scores["word_errors"] == 1 and scores["wer"] == 0.5
    scores = ocr.text_scores("abcd uvw xy", "abcd")
    assert scores["deletions"] == 7 and scores["word_errors"] == 2
    assert scores["confusions"]["del:x>"] == 1
    assert ocr.text_scores("", "")["cer"] == 0.0


def test_ocr_normalization_is_neutral_by_default_and_configurable():
    ocr = _ocr_module()
    rules = ocr.normalization_rules(None)
    text = "\u0643\u0640\u062a\u064e\u0628  \u0627\n\u0628 "
    assert ocr.normalize(text, rules) == "\u0643\u0640\u062a\u064e\u0628 \u0627 \u0628"
    strict = ocr.normalization_rules({"remove_tatweel": True, "remove_harakat": True,
                                      "character_map": {"\u06a9": "\u0643"}})
    assert ocr.normalize("\u06a9\u0640\u062a\u064e\u0628", strict) == "\u0643\u062a\u0628"
    with pytest.raises(ocr.EvaluationError):
        ocr.normalization_rules({"lowercase": True})


def test_ocr_default_config_does_not_decide_character_mappings():
    ocr = _ocr_module()
    config = ocr.load_config(ocr.DEFAULT_CONFIG)
    rules = config["normalization"]
    assert rules["character_map"] == {} and not rules["remove_tatweel"] and not rules["remove_harakat"]
    assert rules["approved_by"] is None
    assert {p["name"] for p in config["pipelines"]} >= {"raw", "current_auto"}


def test_ocr_script_refuses_without_test_set_or_kraken(tmp_path, capsys, monkeypatch):
    ocr = _ocr_module()
    out = tmp_path / "out"
    assert ocr.main(["--dataset", str(tmp_path / "missing"), "--out", str(out)]) == 2
    (tmp_path / "set").mkdir()
    ok, encoded = cv2.imencode(".png", np.full((30, 60, 3), 230, np.uint8))
    (tmp_path / "set/a.png").write_bytes(encoded.tobytes())
    (tmp_path / "set/a.gt.txt").write_text("x", encoding="utf-8")
    monkeypatch.setattr(ocr.shutil, "which", lambda name: None)
    assert ocr.main(["--dataset", str(tmp_path / "set"), "--out", str(out)]) == 2
    assert not out.exists()
    assert "No result was written" in capsys.readouterr().err


def test_ocr_script_refuses_without_model_files(tmp_path, monkeypatch):
    ocr = _ocr_module()
    monkeypatch.setattr(ocr.shutil, "which", lambda name: "kraken")
    settings = {"model": tmp_path / "none.mlmodel", "segmentation_model": tmp_path / "none.safetensors",
                "base_dir": "R"}
    with pytest.raises(ocr.EvaluationError, match="model not found"):
        ocr.check_kraken(settings)


def test_ocr_evaluation_pipeline_with_a_stand_in_engine(tmp_path):
    # Exercises the bookkeeping only; a stand-in engine is not an OCR result.
    ocr = _ocr_module()
    folder = tmp_path / "set"
    folder.mkdir()
    image, _ = fixtures.auto_probe("clean")
    for name, text in (("p1", "\u0627\u0628\u062c"), ("p2", "\u062f \u0647")):
        ok, encoded = cv2.imencode(".png", image)
        (folder / f"{name}.png").write_bytes(encoded.tobytes())
        (folder / f"{name}.gt.txt").write_text(text, encoding="utf-8")
    items = ocr.load_dataset(folder)
    config = {"pipelines": [{"name": "raw", "kind": "raw"},
                            {"name": "printed", "kind": "profile", "profile": "printed",
                             "stage_overrides": dict(NO_GEOMETRY)}],
              "normalization": ocr.normalization_rules(None)}
    results = ocr.evaluate(items, config, engine=lambda path: "\u0627\u0628", progress=lambda _: None)
    assert [row["document"] for row in results["raw"]] == ["p1", "p2"]
    assert results["raw"][0]["deletions"] == 1 and results["printed"][0]["preprocess_seconds"] > 0
    metadata = {"git": {"commit": "x", "uncommitted_changes": False},
                "dataset": ocr.dataset_fingerprint(items, folder), "engine": {"name": "stand-in"},
                "normalization": config["normalization"]}
    data, text = ocr.report(results, metadata)
    json.dumps(data)
    assert "| raw |" in text and data["summary"]["raw"]["documents"] == 2
    assert len(data["metadata"]["dataset"]["sha256"]) == 64


def test_ocr_manifest_and_missing_files(tmp_path):
    ocr = _ocr_module()
    (tmp_path / "manifest.json").write_text(json.dumps([{"image": "a.png", "text": "a.txt"}]), encoding="utf-8")
    with pytest.raises(ocr.EvaluationError, match="missing"):
        ocr.load_dataset(tmp_path / "manifest.json")


@known_issue("the quality auto method was set on development pages (loss 0.0001 there) but loses more "
             "than legacy on the independent evaluation pages (mean loss 0.0186 vs 0.0098 over 20 pages, "
             "best profile chosen 50 % vs 65 %): it prefers delicate too often. Not tuned further on the "
             "evaluation pages; legacy stays the default")
def test_quality_auto_is_not_worse_than_legacy_on_evaluation_pages():
    pages = [index for _, index in combinations.evaluation_pages()][:8]
    legacy = np.mean([combinations.auto_result(index, "legacy")["loss"] for index in pages])
    quality = np.mean([combinations.auto_result(index, "quality")["loss"] for index in pages])
    assert quality <= legacy
