"""
Evaluate the configurable alternatives together (stage 5).

  combinations   per profile: greedy forward selection on the development
                 pages, then on the independent evaluation pages the
                 default, every add-one option, the selection, every
                 leave-one-out, all alternatives on, and pairwise
                 interactions of the selected factors
  deskew         robust vs legacy deskew on turned evaluation pages,
                 measured after registering the output onto the straight
                 ground truth
  auto           legacy vs quality profile selection (and quality with a
                 prescreen): choice, loss against the best profile by
                 ground truth, candidates run, time; preview vs full
                 resolution agreement
  performance    time and real process peak memory (separate processes)
                 for single profiles, the selected combinations and auto
                 mode, at several page sizes; "auto legacy, before" repeats
                 the earlier auto procedure (geometry and YAML parsing once
                 per candidate)

Writes data/processed/image_enhancement/evaluation/ (ignored by git):
evaluation.json, evaluation.md and a few panels. Only synthetic pages are
used; the evaluation pages choose nothing (see
tests/image_enhancement_evaluation_set.py).

    python scripts/image_enhancement/evaluate_pipeline.py [--only SECTION] [--out DIR]
"""

from __future__ import annotations

import argparse
import json
import platform
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

import image_enhancement_combinations as combinations  # noqa: E402
import image_enhancement_evaluation_set as evaluation_set  # noqa: E402
from image_enhancement_quality import output_ink  # noqa: E402
from src.image_enhancement.preprocess import AUTO_PROFILES, preprocess_image  # noqa: E402

PROFILES = AUTO_PROFILES
SKEW_ANGLES = (-3.0, 1.5, 4.0)
SKEW_PAGES = (0, 1, 2, 3, 5, 7)
CONSISTENCY_SCALE = 2.0
CONSISTENCY_PAGES = 8
PERFORMANCE_SCALES = (1.0, 2.0, 3.0)
PRESCREEN = {"prescreen_max_long_edge": 500}


def _r(value, digits=3):
    if value is None:
        return None
    if isinstance(value, float):
        return round(value, digits)
    return value


def _rounded(summary):
    return {key: _r(value, 4 if key.endswith("_fg") else 3) for key, value in summary.items()}


# --- combinations --------------------------------------------------------------------------

def combinations_section():
    result = {}
    for profile in PROFILES:
        greedy = combinations.greedy_selection(profile)
        selection = greedy["selection"]
        rows = [{"setup": row.pop("setup"), **_rounded(row)} for row in combinations.ablation(profile, selection)]
        default = next(row for row in rows if row["setup"] == "default")
        chosen = next(row for row in rows if row["setup"] == "selected")
        for row in rows:
            row["gain"] = _r(row["score"] - default["score"], 4)
            row["vs_selected"] = _r(row["score"] - chosen["score"], 4)
        per_kind = {}
        for kind in evaluation_set.KINDS:
            per_kind[kind] = {
                "default": _rounded(combinations.evaluation_summary(profile, {}, kind=kind)),
                "selected": _rounded(combinations.evaluation_summary(profile, selection, kind=kind)),
                "all_on": _rounded(combinations.evaluation_summary(profile, combinations.all_on(profile), kind=kind)),
            }
        flags = []
        for row in rows:
            if row["setup"].startswith("leave out") and row["vs_selected"] >= -0.002:
                factor = row["setup"].split()[-1]
                flags.append(f"{factor}: leaving it out costs {-row['vs_selected']:.4f} score on the evaluation "
                             f"pages (not needed there)")
            if row["setup"].startswith("add ") and row["gain"] < -0.002:
                flags.append(f"{row['setup'][4:]}: on its own it lowers the evaluation score by {-row['gain']:.4f}")
        result[profile] = {
            "effective_options": [f"{f}={o}" for f, o in combinations.effective_options(profile)],
            "greedy_steps": [{**step, "score": _r(step["score"], 4), "gain": _r(step["gain"], 4)}
                             for step in greedy["steps"]],
            "selection": selection,
            "development": {"default": _rounded(combinations.development_summary(profile, {})),
                            "selected": _rounded(combinations.development_summary(profile, selection))},
            "ablation": rows,
            "per_kind": per_kind,
            "interactions": [{key: _r(value, 4) for key, value in row.items()}
                             for row in combinations.interactions(profile, selection)],
            "flags": flags,
        }
        print(f"[combinations] {profile}: {selection}", flush=True)
    return result


# --- deskew on turned pages ------------------------------------------------------------------

def deskew_section(selections):
    rows = []
    for profile in ("printed", "printed-degraded"):
        for label, selection in (("default", {}), ("selected", selections.get(profile, {}))):
            for method in ("legacy", "robust"):
                metrics = []
                for index in SKEW_PAGES:
                    for angle in SKEW_ANGLES:
                        image, truth, _ = evaluation_set.skewed_evaluation_page(index, angle)
                        overrides = combinations.overrides_for(selection, geometry=True, extra={
                            "orientation": {"enabled": False}, "perspective": {"enabled": False},
                            "deskew": {"method": method}})
                        output = preprocess_image(image, profile=profile, stage_overrides=overrides)
                        if output.shape[:2] != image.shape[:2] and max(output.shape[:2]) > 1.6 * max(image.shape[:2]):
                            output = cv2.resize(output, None, fx=0.5, fy=0.5, interpolation=cv2.INTER_AREA)
                        aligned = combinations.aligned_metrics(output, truth)
                        aligned["residual_skew"] = combinations.residual_skew(output < 128)
                        metrics.append(aligned)
                rows.append({
                    "profile": profile, "combination": label, "deskew": method,
                    "f1": _r(float(np.mean([m["f1"] for m in metrics]))),
                    "ink_kept_1px": _r(float(np.mean([m["ink_kept_1px"] for m in metrics]))),
                    "ink_outside_truth": _r(float(np.mean([m["ink_outside_truth"] for m in metrics]))),
                    "residual_skew_mean": _r(float(np.mean([m["residual_skew"] for m in metrics])), 2),
                    "residual_skew_max": _r(float(np.max([m["residual_skew"] for m in metrics])), 2),
                })
                print(f"[deskew] {profile} {label} {method}: f1 {rows[-1]['f1']}", flush=True)
    return rows


# --- automatic profile selection ---------------------------------------------------------------

def _auto_rows(method, options=(), scale=1.0, pages=None):
    indexes = [index for _, index in combinations.evaluation_pages()]
    if pages is not None:
        indexes = indexes[:pages]
    return [{"page": index, "kind": evaluation_set.kind_of(index),
             **combinations.auto_result(index, method, options, (), scale)} for index in indexes]


def auto_section():
    setups = {
        "legacy": ("legacy", ()),
        "quality": ("quality", ()),
        "quality + prescreen 500": ("quality", tuple(PRESCREEN.items())),
    }
    summary, per_page = [], {}
    for label, (method, options) in setups.items():
        rows = _auto_rows(method, options)
        per_page[label] = [{key: row[key] for key in ("page", "kind", "selected", "best", "loss", "reason",
                                                         "candidates_run", "seconds")} for row in rows]
        summary.append({
            "setup": label,
            "best_chosen": _r(float(np.mean([row["selected"] == row["best"] for row in rows]))),
            "mean_loss": _r(float(np.mean([row["loss"] for row in rows])), 4),
            "max_loss": _r(float(np.max([row["loss"] for row in rows])), 4),
            "loss_over_0.01": int(sum(row["loss"] > 0.01 for row in rows)),
            "candidates_run": _r(float(np.mean([row["candidates_run"] for row in rows])), 2),
            "seconds": _r(float(np.mean([row["seconds"] for row in rows]))),
        })
        print(f"[auto] {label}: {summary[-1]}", flush=True)
    development = []
    for method in ("legacy", "quality"):
        rows = [combinations.auto_development_result(i, method) for i in range(len(combinations.development_pages()))]
        development.append({"setup": method, "mean_loss": _r(float(np.mean([r["loss"] for r in rows])), 4),
                            "best_chosen": _r(float(np.mean([r["selected"] == r["best"] for r in rows])))})
    consistency = []
    for label, (method, options) in setups.items():
        preview = _auto_rows(method, options, CONSISTENCY_SCALE, CONSISTENCY_PAGES)
        full = _auto_rows(method, options + (("preview_max_long_edge", 100000),), CONSISTENCY_SCALE,
                          CONSISTENCY_PAGES)
        consistency.append({
            "setup": label,
            "pages": len(preview),
            "same_choice": _r(float(np.mean([a["selected"] == b["selected"] for a, b in zip(preview, full)]))),
            "preview_loss": _r(float(np.mean([row["loss"] for row in preview])), 4),
            "full_resolution_loss": _r(float(np.mean([row["loss"] for row in full])), 4),
            "preview_seconds": _r(float(np.mean([row["seconds"] for row in preview]))),
            "full_resolution_seconds": _r(float(np.mean([row["seconds"] for row in full]))),
        })
        print(f"[auto consistency] {consistency[-1]}", flush=True)
    return {"summary": summary, "development": development, "consistency": consistency, "pages": per_page}


# --- performance (separate processes) -------------------------------------------------------------

def _peak_mb():
    import psutil
    info = psutil.Process().memory_info()
    peak = getattr(info, "peak_wset", None)
    if peak is None:
        import resource
        peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024
    return peak / 2**20, info.rss / 2**20


def worker(path, mode, profile, selection_json):
    """One measurement in this (fresh) process; prints one JSON line."""
    import src.image_enhancement.preprocess as preprocess_module
    selection = json.loads(selection_json)
    image = cv2.imread(path, cv2.IMREAD_COLOR)
    overrides = combinations.overrides_for(selection, geometry=True, extra={"orientation": {"enabled": False}})
    preprocess_image(np.full((64, 64, 3), 230, np.uint8), profile="printed", stage_overrides=overrides)
    _, rss_before = _peak_mb()
    start = time.perf_counter()
    if mode == "auto_legacy_before":
        # the earlier auto procedure: YAML parsed and geometry run for every candidate
        original = preprocess_module._load_preprocessing_config

        def uncached(config_path=None):
            preprocess_module._CONFIG_CACHE.clear()
            return original(config_path)

        preprocess_module._load_preprocessing_config = uncached
        preview = preprocess_module._create_auto_preview(image, 1100)
        scores, details = {}, {}
        for name in AUTO_PROFILES:
            candidate = preprocess_image(preview, profile=name, stage_overrides=overrides)
            scores[name], details[name] = preprocess_module._score_enhancement_candidate(
                candidate, reference_image=preview, return_details=True)
        chosen = preprocess_module._legacy_auto_choice(scores, details)
        preprocess_image(image, profile=chosen, stage_overrides=overrides)
    elif mode.startswith("auto"):
        extra = {"auto_selection": {"method": "legacy" if mode == "auto_legacy" else "quality",
                                    **(PRESCREEN if mode == "auto_quality_prescreen" else {})}}
        overrides = combinations.overrides_for(selection, geometry=True,
                                               extra={"orientation": {"enabled": False}, **extra})
        preprocess_image(image, profile="auto", stage_overrides=overrides)
    else:
        preprocess_image(image, profile=profile, stage_overrides=overrides)
    seconds = time.perf_counter() - start
    peak, rss_after = _peak_mb()
    print(json.dumps({"seconds": seconds, "peak_mb": peak, "rss_before_mb": rss_before, "rss_after_mb": rss_after}))


def performance_section(selections):
    cases = [("printed default", "profile", "printed", {}),
             ("printed-degraded default", "profile", "printed-degraded", {}),
             ("manuscript default", "profile", "manuscript", {})]
    for profile in PROFILES:
        if selections.get(profile):
            cases.append((f"{profile} selected", "profile", profile, selections[profile]))
    cases += [("auto legacy, before", "auto_legacy_before", "auto", {}),
              ("auto legacy", "auto_legacy", "auto", {}),
              ("auto quality", "auto_quality", "auto", {}),
              ("auto quality + prescreen 500", "auto_quality_prescreen", "auto", {})]
    rows = []
    with tempfile.TemporaryDirectory() as folder:
        for scale in PERFORMANCE_SCALES:
            image, _, _ = evaluation_set.evaluation_page(3, scale)
            path = str(Path(folder) / f"page_{scale}.png")
            cv2.imwrite(path, np.array(image))
            for label, mode, profile, selection in cases:
                completed = subprocess.run(
                    [sys.executable, __file__, "--worker", path, mode, profile, json.dumps(selection)],
                    capture_output=True, text=True, cwd=str(ROOT), check=True)
                measured = json.loads(completed.stdout.strip().splitlines()[-1])
                rows.append({"case": label, "scale": scale, "pixels": int(image.shape[0] * image.shape[1]),
                             "seconds": _r(measured["seconds"], 2), "peak_mb": _r(measured["peak_mb"], 0),
                             "rss_before_mb": _r(measured["rss_before_mb"], 0),
                             "peak_above_start_mb": _r(measured["peak_mb"] - measured["rss_before_mb"], 0)})
                print(f"[performance] {rows[-1]}", flush=True)
    return rows


# --- report ------------------------------------------------------------------------------------------

def _table(rows, columns):
    lines = ["| " + " | ".join(columns) + " |", "|" + "---|" * len(columns)]
    for row in rows:
        lines.append("| " + " | ".join("" if row.get(c) is None else str(row.get(c)) for c in columns) + " |")
    return lines


def markdown(result):
    out = ["# Stage 5: combined evaluation", "",
           f"Python {result['python']}, OpenCV {result['opencv']}, NumPy {result['numpy']}. "
           "Synthetic pages only. Score = 0.6 F1 + 0.2 dot recall + 0.2 (1 - split rate). "
           "Combinations are chosen on the development pages; the evaluation pages only measure.", ""]
    for profile, data in result.get("combinations", {}).items():
        out += [f"## {profile}", "",
                f"Selected on development pages: `{data['selection'] or 'default (nothing helps)'}`  ",
                "Greedy steps: " + ", ".join(f"{s['added'] or 'start'} {s['score']} (+{s['gain']})"
                                             for s in data["greedy_steps"]), ""]
        out += _table(data["ablation"], ["setup", "score", "gain", "vs_selected", "f1", "precision", "recall",
                                         "dots", "split", "faint", "stains_fg", "bleed_fg", "folds_fg",
                                         "plain_paper_fg", "seconds"])
        out += ["", "Per page kind (score): " + "; ".join(
            f"{kind} {v['default']['score']} -> {v['selected']['score']} (all on {v['all_on']['score']})"
            for kind, v in data["per_kind"].items()), ""]
        if data["interactions"]:
            out += _table(data["interactions"], ["pair", "gain_a", "gain_b", "gain_both", "interaction"]) + [""]
        if data["flags"]:
            out += ["Notes: " + "; ".join(data["flags"]), ""]
    if result.get("deskew"):
        out += ["## Deskew on turned evaluation pages (after registration)", ""]
        out += _table(result["deskew"], ["profile", "combination", "deskew", "f1", "ink_kept_1px",
                                         "ink_outside_truth", "residual_skew_mean", "residual_skew_max"]) + [""]
    if result.get("auto"):
        auto = result["auto"]
        out += ["## Automatic profile selection (evaluation pages)", ""]
        out += _table(auto["summary"], ["setup", "best_chosen", "mean_loss", "max_loss", "loss_over_0.01",
                                        "candidates_run", "seconds"]) + [""]
        out += ["Development pages (where the quality score was set): " + "; ".join(
            f"{row['setup']} loss {row['mean_loss']}, best chosen {row['best_chosen']}" for row in auto["development"]),
            "", f"Preview vs full resolution ({CONSISTENCY_SCALE}x pages):", ""]
        out += _table(auto["consistency"], ["setup", "pages", "same_choice", "preview_loss", "full_resolution_loss",
                                            "preview_seconds", "full_resolution_seconds"]) + [""]
    if result.get("performance"):
        out += ["## Time and process peak memory (separate process per case)", "",
                "peak_mb is the whole Python process (interpreter, NumPy, OpenCV included); the backend's own "
                "memory is not included and not known here.", ""]
        out += _table(result["performance"], ["case", "scale", "pixels", "seconds", "peak_mb", "rss_before_mb",
                                              "peak_above_start_mb"]) + [""]
    return "\n".join(out) + "\n"


def panels(out_dir, selections):
    names = []
    for profile in PROFILES:
        selection = selections.get(profile)
        if not selection:
            continue
        index = {"printed": 1, "printed-degraded": 5, "delicate": 2, "manuscript": 3}[profile]
        image, _, _ = evaluation_set.evaluation_page(index)
        image = np.array(image)
        default = preprocess_image(image, profile=profile, stage_overrides=combinations.overrides_for({}))
        chosen = preprocess_image(image, profile=profile, stage_overrides=combinations.overrides_for(selection))
        a, b = output_ink(default, image.shape), output_ink(chosen, image.shape)
        diff = np.full(image.shape, 255, np.uint8)
        diff[a & b] = 0
        diff[a & ~b] = (0, 0, 220)
        diff[~a & b] = (220, 110, 0)
        tiles = [image, cv2.cvtColor(np.where(a, 0, 255).astype(np.uint8), cv2.COLOR_GRAY2BGR),
                 cv2.cvtColor(np.where(b, 0, 255).astype(np.uint8), cv2.COLOR_GRAY2BGR), diff]
        gap = np.full((image.shape[0], 6, 3), 200, np.uint8)
        panel = np.hstack([tiles[0], gap, tiles[1], gap, tiles[2], gap, tiles[3]])
        name = f"evaluation_{profile}_default_vs_selected.png"
        cv2.imwrite(str(out_dir / name), panel)
        names.append(name)
    return names


def main():
    if len(sys.argv) > 1 and sys.argv[1] == "--worker":
        worker(*sys.argv[2:6])
        return
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", type=Path, default=ROOT / "data/processed/image_enhancement/evaluation")
    parser.add_argument("--only", choices=("all", "combinations", "deskew", "auto", "performance"), default="all")
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    result = {"python": platform.python_version(), "opencv": cv2.__version__, "numpy": np.__version__}
    run = lambda section: args.only in ("all", section)  # noqa: E731
    selections = {profile: combinations.greedy_selection(profile)["selection"] for profile in PROFILES} \
        if args.only != "auto" else {}
    if run("combinations"):
        result["combinations"] = combinations_section()
        result["images"] = panels(args.out, selections)
    if run("deskew"):
        result["deskew"] = deskew_section(selections)
    if run("auto"):
        result["auto"] = auto_section()
    if run("performance"):
        result["performance"] = performance_section(selections)
    (args.out / "evaluation.json").write_text(json.dumps(result, indent=1), encoding="utf-8")
    (args.out / "evaluation.md").write_text(markdown(result), encoding="utf-8")
    print("written:", args.out / "evaluation.md")


if __name__ == "__main__":
    main()
