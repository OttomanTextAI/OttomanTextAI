"""
Combined evaluation of the configurable alternatives (stage 5).

A *factor* is one configurable alternative with its option(s); a
*selection* maps factors to options, the default pipeline being the empty
selection. Two page sets are used and kept apart:

  development   probes of image_enhancement_fixtures.py and pages of the
                evaluation-set generator with development seeds; candidate
                combinations and the auto quality score are set here
  evaluation    image_enhancement_evaluation_set.py; only measures the
                chosen combinations, add-one / leave-one-out ablations and
                interactions, never chooses anything

Geometry stages are switched off (pixel coordinates must match the ground
truth); robust deskew is measured separately on turned evaluation pages,
with the output registered onto the straight ground truth.

Page score (0..1, higher is better) = 0.6 F1 + 0.2 dot recall
+ 0.2 (1 - split rate); pages without known dots use F1 and split only
(0.75 / 0.25).
"""

from __future__ import annotations

import time
from functools import lru_cache

import cv2
import numpy as np

import image_enhancement_evaluation_set as evaluation_set
import image_enhancement_fixtures as fixtures
from image_enhancement_comparison import _present, pixel_scores, split_rate
from image_enhancement_quality import NO_GEOMETRY, output_ink
from src.image_enhancement.preprocess import AUTO_PROFILES, _auto_selection, preprocess_image

FACTORS = {
    "stain": {"lab": {"stain_suppression": {"enabled": True, "method": "lab"}}},
    "bleed": {"classify": {"bleed_through": {"enabled": True, "method": "classify"}}},
    "fold": {"geometric": {"fold_line_removal": {"enabled": True, "method": "geometric"}}},
    "grey": {"colour_contrast": {"grayscale": {"method": "colour_contrast"}}},
    "contrast": {"stretch": {"clahe": {"enabled": True, "method": "background_stretch"}},
                 "off": {"clahe": {"enabled": False}}},
    "speckle": {"contextual": {"speckle_removal_v4": {"method": "contextual"}}},
    "background": {"morph_close": {"background_normalization": {"method": "morph_close", "adaptive_kernel": True}}},
    "threshold": {"hybrid": {"local_threshold": {"method": "hybrid"}}},
}

MIN_GAIN = 0.003          # greedy selection stops below this mean development gain
DEVELOPMENT_GENERATED_PAGES = 8   # development-seed pages of the evaluation-set generator


def _freeze(selection):
    return tuple(sorted(selection.items()))


def overrides_for(selection, geometry=False, extra=None):
    """Stage overrides of a selection {factor: option}."""
    overrides = {} if geometry else {stage: dict(values) for stage, values in NO_GEOMETRY.items()}
    for factor, option in sorted(dict(selection).items()):
        for stage, values in FACTORS[factor][option].items():
            overrides[stage] = {**overrides.get(stage, {}), **values}
    for stage, values in (extra or {}).items():
        overrides[stage] = {**overrides.get(stage, {}), **values}
    return overrides


# --- pages ------------------------------------------------------------------------------

@lru_cache(maxsize=None)
def development_pages():
    """(name, image, truth) of the development probes."""
    pages = []
    for name, kwargs in (("degradation_colour", {}), ("degradation_grey", {"colour": False}),
                         ("degradation_bleed_between_lines", {"bleed_shift": (22, -13)})):
        image, truth = fixtures.degradation_probe(**kwargs)
        pages.append((name, image, {"ink": truth["ink"], "text": truth["text"], "dots": truth["dots"],
                                    "faint": truth["faint"]}))
    for name in ("clean", "degraded", "shadow", "low_contrast", "thin_strokes"):
        image, mask = fixtures.auto_probe(name)
        pages.append((f"auto_{name}", image, {"ink": mask, "text": mask, "dots": None, "faint": None}))
    image, truth = fixtures.threshold_probe(texture=8.0, noise_sigma=6.0)
    pages.append(("threshold_stains_texture", image, {"ink": truth["ink"], "text": truth["text"],
                                                      "dots": truth["dots"], "faint": None}))
    for index in range(DEVELOPMENT_GENERATED_PAGES):
        image, truth, _ = evaluation_set.development_page(index)
        pages.append((f"dev_{index:02d}_{evaluation_set.kind_of(index)}", image, truth))
    return tuple(pages)


def evaluation_pages(pages_per_kind=evaluation_set.PAGES_PER_KIND):
    return tuple((f"eval_{index:02d}_{evaluation_set.kind_of(index)}", index)
                 for index in evaluation_set.page_ids(pages_per_kind))


# --- measuring ---------------------------------------------------------------------------

def page_metrics(ink, truth):
    scores = pixel_scores(ink, truth["ink"])
    split = split_rate(ink, truth["text"])
    dots = None
    if truth.get("dots"):
        dots = float(np.mean([_present(ink, cx, cy, r) for cx, cy, r in truth["dots"]]))
    faint = None
    if truth.get("faint") is not None and np.any(truth["faint"]):
        faint = float(ink[truth["faint"]].mean())
    result = {**scores, "split": split, "dots": dots, "faint": faint}
    for key in ("stains", "bleed", "folds", "plain_paper"):
        mask = truth.get(key)
        result[f"{key}_fg"] = float(ink[mask].mean()) if mask is not None and mask.any() else None
    if dots is None:
        result["score"] = 0.75 * scores["f1"] + 0.25 * (1.0 - split)
    else:
        result["score"] = 0.6 * scores["f1"] + 0.2 * dots + 0.2 * (1.0 - split)
    return result


def _measure(image, truth, profile, overrides):
    start = time.perf_counter()
    output = preprocess_image(image, profile=profile, stage_overrides=overrides)
    seconds = time.perf_counter() - start
    return {**page_metrics(output_ink(output, image.shape), truth), "seconds": seconds}


@lru_cache(maxsize=None)
def development_result(profile, frozen_selection, page_index):
    name, image, truth = development_pages()[page_index]
    return _measure(image, truth, profile, overrides_for(dict(frozen_selection)))


@lru_cache(maxsize=None)
def evaluation_result(profile, frozen_selection, index):
    image, truth, _ = evaluation_set.evaluation_page(index)
    return _measure(image, truth, profile, overrides_for(dict(frozen_selection)))


def _mean(rows, key):
    values = [row[key] for row in rows if row.get(key) is not None]
    return float(np.mean(values)) if values else None


def summarise(rows):
    keys = ("score", "f1", "precision", "recall", "dots", "split", "faint", "stains_fg", "bleed_fg",
            "folds_fg", "plain_paper_fg", "seconds")
    return {key: _mean(rows, key) for key in keys}


def development_summary(profile, selection):
    frozen = _freeze(selection)
    return summarise([development_result(profile, frozen, i) for i in range(len(development_pages()))])


def evaluation_summary(profile, selection, pages_per_kind=evaluation_set.PAGES_PER_KIND, kind=None):
    frozen = _freeze(selection)
    indexes = [index for _, index in evaluation_pages(pages_per_kind)
               if kind is None or evaluation_set.kind_of(index) == kind]
    return summarise([evaluation_result(profile, frozen, index) for index in indexes])


# --- choosing on the development set ----------------------------------------------------

@lru_cache(maxsize=None)
def effective_options(profile):
    """Factor options that change the output of this profile on the development probes."""
    options = []
    pages = development_pages()
    for factor, choices in FACTORS.items():
        for option in choices:
            for index in (0, 1, 3, 7):
                _, image, _ = pages[index]
                base = preprocess_image(image, profile=profile, stage_overrides=overrides_for({}))
                changed = preprocess_image(image, profile=profile, stage_overrides=overrides_for({factor: option}))
                if base.shape != changed.shape or not np.array_equal(base, changed):
                    options.append((factor, option))
                    break
    return tuple(options)


@lru_cache(maxsize=None)
def greedy_selection(profile, min_gain=MIN_GAIN):
    """Forward selection on the development probes; returns the steps taken."""
    selection = {}
    current = development_summary(profile, selection)["score"]
    steps = [{"added": None, "score": current, "gain": 0.0}]
    available = list(effective_options(profile))
    while available:
        trials = {}
        for factor, option in available:
            if factor in selection:
                continue
            trials[(factor, option)] = development_summary(profile, {**selection, factor: option})["score"]
        if not trials:
            break
        best = max(trials, key=trials.get)
        gain = trials[best] - current
        if gain < min_gain:
            break
        selection[best[0]] = best[1]
        current = trials[best]
        steps.append({"added": f"{best[0]}={best[1]}", "score": current, "gain": gain})
        available = [item for item in available if item[0] != best[0]]
    return {"selection": dict(selection), "steps": steps}


def all_on(profile):
    """Every effective factor at its first option (the 'switch everything on' baseline)."""
    chosen = {}
    for factor, option in effective_options(profile):
        chosen.setdefault(factor, option)
    return chosen


def ablation(profile, selection, pages_per_kind=evaluation_set.PAGES_PER_KIND):
    """
    Evaluation-set ablation of one selection: the default, every add-one
    option, the selection, every leave-one-out and all-on.
    """
    rows = [{"setup": "default", **evaluation_summary(profile, {}, pages_per_kind)}]
    for factor, option in effective_options(profile):
        rows.append({"setup": f"add {factor}={option}",
                     **evaluation_summary(profile, {factor: option}, pages_per_kind)})
    chosen = {"setup": "selected", **evaluation_summary(profile, selection, pages_per_kind)}
    rows.append(chosen)
    for factor in selection:
        rest = {key: value for key, value in selection.items() if key != factor}
        rows.append({"setup": f"leave out {factor}", **evaluation_summary(profile, rest, pages_per_kind)})
    rows.append({"setup": "all on", **evaluation_summary(profile, all_on(profile), pages_per_kind)})
    return rows


def interactions(profile, selection, pages_per_kind=evaluation_set.PAGES_PER_KIND):
    """
    Pairwise interaction of the selected factors on the evaluation set:
    score(A+B) - score(A) - score(B) + score(default). Negative: the two
    work against each other (together they give less than their gains add up to).
    """
    base = evaluation_summary(profile, {}, pages_per_kind)["score"]
    factors = sorted(selection)
    result = []
    for i, first in enumerate(factors):
        for second in factors[i + 1:]:
            a = evaluation_summary(profile, {first: selection[first]}, pages_per_kind)["score"]
            b = evaluation_summary(profile, {second: selection[second]}, pages_per_kind)["score"]
            both = evaluation_summary(profile, {first: selection[first], second: selection[second]},
                                      pages_per_kind)["score"]
            result.append({"pair": f"{first}+{second}", "gain_a": a - base, "gain_b": b - base,
                           "gain_both": both - base, "interaction": both - a - b + base})
    return result


# --- registration onto a straight ground truth (turned pages) ----------------------------

def register(ink, truth_ink, max_shift=None):
    """
    Translate an output ink mask onto the ground truth (same canvas size
    after cropping or padding around the centre); returns the moved mask
    and the shift (dy, dx). Rotation is not corrected: what remains after
    translation is residual skew or lost ink.
    """
    th, tw = truth_ink.shape
    oh, ow = ink.shape
    canvas = np.zeros((max(th, oh), max(tw, ow)), np.float32)
    reference = canvas.copy()
    oy, ox = (canvas.shape[0] - oh) // 2, (canvas.shape[1] - ow) // 2
    ty, tx = (canvas.shape[0] - th) // 2, (canvas.shape[1] - tw) // 2
    canvas[oy:oy + oh, ox:ox + ow] = ink
    reference[ty:ty + th, tx:tx + tw] = truth_ink
    window = cv2.createHanningWindow(canvas.shape[::-1], cv2.CV_32F)
    (dx, dy), _ = cv2.phaseCorrelate(cv2.GaussianBlur(reference, (0, 0), 2.0),
                                     cv2.GaussianBlur(canvas, (0, 0), 2.0), window)
    shift = (-int(round(dy)), -int(round(dx)))
    if max_shift is not None and max(abs(shift[0]), abs(shift[1])) > max_shift:
        shift = (0, 0)
    moved = np.roll(canvas, shift, axis=(0, 1))
    return moved[ty:ty + th, tx:tx + tw] > 0.5, shift


def residual_skew(ink):
    """Text-line skew left in an output (degrees, robust deskew estimator; 0 = straight)."""
    from src.image_enhancement.deskew_robust import estimate_skew_projection
    gray = np.where(ink, 0, 255).astype(np.uint8)
    return abs(float(estimate_skew_projection(gray).angle))


def aligned_metrics(output, truth):
    """Ground-truth metrics of the output of a turned page, after registration."""
    ink = output < 128 if np.isin(output, (0, 255)).all() else output_ink(output, output.shape)
    if ink.ndim == 3:
        ink = ink[:, :, 0]
    moved, shift = register(ink, truth["ink"])
    tolerant = cv2.dilate(moved.astype(np.uint8), np.ones((3, 3), np.uint8)) > 0
    kept = float((tolerant & truth["ink"]).sum() / max(1, truth["ink"].sum()))
    grown_truth = cv2.dilate(truth["ink"].astype(np.uint8), np.ones((5, 5), np.uint8)) > 0
    extra = float((moved & ~grown_truth).sum() / max(1, moved.sum()))
    return {**pixel_scores(moved, truth["ink"]), "ink_kept_1px": kept, "ink_outside_truth": extra,
            "shift": shift, "ink_ratio": float(moved.sum() / max(1, truth["ink"].sum()))}


def skew_check(image, truth, overrides, profile="printed-degraded", angles=(3.0, -2.0)):
    """
    Robust-deskew regression numbers for one page: the straight page and the
    page turned by each angle go through the same pipeline; the outputs are
    registered onto the straight ground truth. Returns per angle the
    residual skew, the change of recall and of ink kept (1 px tolerance)
    against the straight page, and the share of ink outside the truth.
    """
    def measure(source):
        output = preprocess_image(source, profile=profile, stage_overrides=overrides)
        metrics = aligned_metrics(output, truth)
        metrics["residual_skew"] = residual_skew(output < 128 if output.ndim == 2 else output[:, :, 0] < 128)
        return metrics

    straight = measure(image)
    result = {"straight": straight}
    for angle in angles:
        turned = measure(fixtures._rotate(np.array(image), angle, int(np.median(image))))
        result[angle] = {
            "residual_skew": turned["residual_skew"],
            "recall_change": turned["recall"] - straight["recall"],
            "ink_kept_change": turned["ink_kept_1px"] - straight["ink_kept_1px"],
            "ink_outside_truth": turned["ink_outside_truth"],
        }
    return result


SKEW_LIMITS = {"residual_skew": 0.3, "recall_change": -0.03, "ink_kept_change": -0.02}


def skew_check_failures(result, limits=SKEW_LIMITS):
    """Limits broken by a skew_check() result (empty list: passes)."""
    failures = []
    for angle, values in result.items():
        if angle == "straight":
            continue
        if values["residual_skew"] > limits["residual_skew"]:
            failures.append(f"{angle}: residual skew {values['residual_skew']:.2f}")
        for key in ("recall_change", "ink_kept_change"):
            if values[key] < limits[key]:
                failures.append(f"{angle}: {key} {values[key]:.3f}")
    return failures


# --- automatic profile selection ---------------------------------------------------------

@lru_cache(maxsize=None)
def best_profile_by_truth(index, frozen_selection=(), scale=1.0):
    image, truth, _ = evaluation_set.evaluation_page(index, scale)
    scores = {}
    for profile in AUTO_PROFILES:
        output = preprocess_image(image, profile=profile, stage_overrides=overrides_for(dict(frozen_selection)))
        scores[profile] = page_metrics(output_ink(output, image.shape), truth)["score"]
    return scores


@lru_cache(maxsize=None)
def auto_result(index, method, frozen_options=(), frozen_selection=(), scale=1.0):
    """Choice of one auto method on an evaluation page and its loss against the best profile."""
    image, _, _ = evaluation_set.evaluation_page(index, scale)
    overrides = overrides_for(dict(frozen_selection),
                              extra={"auto_selection": {"method": method, **dict(frozen_options)}})
    start = time.perf_counter()
    result = _auto_selection(image, stage_overrides=overrides)
    seconds = time.perf_counter() - start
    truth_scores = best_profile_by_truth(index, frozen_selection, scale)
    best = max(truth_scores, key=truth_scores.get)
    return {
        "selected": result["selected"], "reason": result.get("reason"), "best": best,
        "loss": truth_scores[best] - truth_scores[result["selected"]],
        "candidates_run": result["candidates_run"], "seconds": seconds,
        "quality": result.get("quality"), "legacy": result.get("legacy_scores"),
    }


@lru_cache(maxsize=None)
def auto_development_result(page_index, method, frozen_options=()):
    """Auto choice and its loss on one development probe (used to set the quality score)."""
    name, image, truth = development_pages()[page_index]
    overrides = overrides_for({}, extra={"auto_selection": {"method": method, **dict(frozen_options)}})
    result = _auto_selection(image, stage_overrides=overrides)
    scores = {}
    for profile in AUTO_PROFILES:
        scores[profile] = development_result(profile, (), page_index)["score"]
    best = max(scores, key=scores.get)
    return {"page": name, "selected": result["selected"], "best": best,
            "loss": scores[best] - scores[result["selected"]], "reason": result.get("reason")}
