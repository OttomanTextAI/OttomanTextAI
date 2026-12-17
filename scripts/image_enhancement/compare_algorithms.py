"""
Compare current and alternative image-enhancement algorithms on the same
synthetic inputs.

  speckle removal:          area (v4, default)  vs  contextual
  background normalization: gaussian (default)  vs  morph_close / median,
                            fixed or adaptive kernel
  deskew:                   legacy (default)  vs  robust (confidence, projection
                            fallback, expanded canvas, paper-coloured corners)
  thresholding:             profile Otsu / adaptive (default)  vs  local methods
                            (gaussian, hybrid, sauvola, wolf, hysteresis) with
                            a window from line height and stroke width

Writes to data/processed/image_enhancement/comparison/ (ignored by git):

  comparison.json   all numbers
  comparison.md     tables
  *.png             before/after panels: input | current | alternative |
                    difference (red: ink only in current, blue: ink only in
                    the alternative, black: both); deskew panels show
                    input | legacy | robust on a grey frame

    python scripts/image_enhancement/compare_algorithms.py [--out DIR]

Only synthetic probes are used; no document data is read.
"""

from __future__ import annotations

import argparse
import json
import platform
import sys
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

import image_enhancement_comparison as comparison  # noqa: E402
import image_enhancement_fixtures as fixtures  # noqa: E402
from image_enhancement_quality import NO_GEOMETRY, output_ink  # noqa: E402
from src.image_enhancement.preprocess import preprocess_image  # noqa: E402

SPECKLE_CASES = {
    "base (640x480, stroke 3, dots r 2)": {},
    "dots r 1": {"dot_radius": 1.0},
    "dots r 3": {"dot_radius": 3.0},
    "resolution 2x": {"scale": 2.0},
    "resolution 2x, stroke 5": {"scale": 2.0, "stroke": 5, "dot_radius": 3.0},
    "thin stroke 2": {"stroke": 2},
    "thick stroke 5": {"stroke": 5, "dot_radius": 3.0},
    "low contrast 150/205": {"ink": 150.0, "background": 205.0},
    "faint ink 170/236": {"ink": 170.0},
    "noise sigma 6": {"noise_sigma": 6.0},
    "noise sigma 10": {"noise_sigma": 10.0},
    "uneven light 80": {"illumination": 80.0},
}

BACKGROUND_CASES = {
    "base (light 80, stains)": {},
    "strong shadow 150": {"illumination": 150.0},
    "resolution 0.75x": {"scale": 0.75},
    "resolution 2x": {"scale": 2.0},
    "faint thin 150/215, stroke 2": {"stroke": 2, "ink": 150.0, "background": 215.0},
    "thick stroke 5": {"stroke": 5},
    "noise sigma 8": {"noise_sigma": 8.0},
}


DESKEW_CASES = {
    "1x": {},
    "0.5x": {"scale": 0.5},
    "2x": {"scale": 2.0},
    "low_contrast": {"ink": 150.0},
    "thin_stroke": {"stroke": 2},
    "thick_stroke": {"stroke": 5},
    "with_margins": {"crop": False},
}
DESKEW_ANGLES = (0.0, 0.2, 0.5, 2.0, 6.0, 10.0)

THRESHOLD_CASES = {
    "base": {},
    "low_contrast": {"ink": 120.0, "background": 215.0},
    "stains_texture": {"texture": 8.0, "noise_sigma": 6.0},
    "scale_0_75x": {"scale": 0.75},
    "scale_2x": {"scale": 2.0},
    "strong_light": {"illumination": 140.0},
    "thick_stroke": {"stroke": 5},
}
# (label, profile, with the stage-2 alternatives)
THRESHOLD_SETUPS = (
    ("printed-degraded", "printed-degraded", False),
    ("printed-degraded + stage 2", "printed-degraded", True),
    ("delicate", "delicate", False),
    ("printed", "printed", False),
)


def write_png(path: Path, image: np.ndarray) -> None:
    ok, data = cv2.imencode(".png", image)
    if not ok:
        raise RuntimeError(f"could not encode {path.name}")
    path.write_bytes(data.tobytes())


def _r(value, digits=3):
    return None if value is None else round(float(value), digits)


# --- tables -------------------------------------------------------------------------

def speckle_table():
    rows = []
    for case, probe in SPECKLE_CASES.items():
        for method in ("none", "area", "contextual"):
            result = comparison.speckle_eval(method, **probe)
            noise = result["noise"]
            rows.append({
                "case": case, "method": method,
                "dot_recall": _r(result["dot_recall"]),
                "noise_removed_by_stage": _r(noise["all"]["removed_by_stage"]),
                "noise_far": _r(noise["far"]["removed_by_stage"]),
                "noise_near": _r(noise["near"]["removed_by_stage"]),
                "noise_dark": _r(noise["dark"]["removed_by_stage"]),
                "noise_mid": _r(noise["mid"]["removed_by_stage"]),
                "noise_removed_total": _r(noise["all"]["removed"]),
                "ink_kept": _r(result["ink_kept"], 4),
                "precision": _r(result["precision"], 4),
                "recall": _r(result["recall"], 4),
                "f1": _r(result["f1"], 4),
                "split_rate": _r(result["split_rate"]),
                "stage_seconds": _r(result["seconds_stage"]),
                "total_seconds": _r(result["seconds_total"]),
            })
    return rows


def background_table():
    rows = []
    for case, probe in BACKGROUND_CASES.items():
        for method in comparison.BACKGROUND_METHODS:
            result = comparison.background_eval(method, **probe)
            rows.append({
                "case": case, "method": method,
                "illumination_removed": _r(result["illumination_removed"]),
                "spread_in": _r(result["illumination_spread_in"], 1),
                "spread_out": _r(result["illumination_spread_out"], 1),
                "contrast_out": _r(result["contrast_out"], 1),
                "bar_fill": {str(k): _r(v, 2) for k, v in result["bar_fill"].items()},
                "ink_kept": _r(result["ink_kept"], 4),
                "precision": _r(result["precision"], 4),
                "recall": _r(result["recall"], 4),
                "f1": _r(result["f1"], 4),
                "split_rate": _r(result["split_rate"]),
                "stage_seconds": _r(result["seconds_stage"]),
                "total_seconds": _r(result["seconds_total"]),
            })
    return rows


def probe_table():
    rows = []
    for method in comparison.BACKGROUND_METHODS:
        thick = comparison.thick_stroke_eval(method)
        thin = comparison.thin_line_eval(method)
        rows.append({
            "method": method,
            "thick_fill": {str(k): _r(v, 2) for k, v in thick.items()},
            "thin_line_recall_min": _r(min(thin.values()), 2),
            "faint_hairline_recall": _r(min(thin[(160.0, 1)], thin[(160.0, 2)]), 2),
        })
    return rows


def deskew_table():
    rows = []
    for case, options in DESKEW_CASES.items():
        for angle in DESKEW_ANGLES:
            for method in comparison.DESKEW_METHODS:
                result = comparison.deskew_eval(method, angle, **options)
                rows.append({
                    "case": case, "angle": angle, "method": method,
                    "estimator": result["estimator"],
                    "confidence": _r(result["confidence"], 2),
                    "angle_error": _r(result["angle_error"], 2),
                    "residual_skew": _r(result["residual_skew"], 2),
                    "rotated": result["rotated"],
                    "ink_cropped": _r(result["ink_cropped"], 4),
                    "dark_pixels_lost": _r(result["dark_pixels_lost"], 4),
                    "white_corners": _r(result["white_corners"], 4),
                    "seconds": _r(result["seconds"], 4),
                    "output_shape": list(result["output_shape"]),
                })
    return rows


def deskew_summary(rows):
    summary = []
    for method in comparison.DESKEW_METHODS:
        mine = [r for r in rows if r["method"] == method]
        skewed = [r for r in mine if r["angle"] >= 0.5]
        tiny = [r for r in mine if r["angle"] < 0.3]
        summary.append({
            "method": method,
            "max_residual": max(r["residual_skew"] for r in skewed),
            "mean_residual": _r(np.mean([r["residual_skew"] for r in skewed]), 3),
            "max_cropped": max(r["ink_cropped"] for r in mine),
            "max_white_corners": max(r["white_corners"] for r in mine),
            "tiny_rotated": sum(r["rotated"] for r in tiny),
            "tiny_cases": len(tiny),
            "max_dark_lost": max(r["dark_pixels_lost"] for r in mine),
            "max_seconds": max(r["seconds"] for r in mine),
        })
    return summary


def threshold_table():
    rows = []
    for label, profile, stage2 in THRESHOLD_SETUPS:
        for case, probe in THRESHOLD_CASES.items():
            for variant in comparison.THRESHOLD_VARIANTS:
                result = comparison.threshold_eval(variant, profile=profile, with_stage2=stage2, **probe)
                row = {
                    "setup": label, "case": case, "variant": variant,
                    "precision": _r(result["precision"], 3),
                    "recall": _r(result["recall"], 3),
                    "f1": _r(result["f1"], 3),
                    "dot_recall": _r(result["dot_recall"], 2),
                    "bar_fill": {str(k): _r(v, 2) for k, v in result["bar_fill"].items()},
                    "faint_line_recall": _r(result["faint_line_recall"], 2),
                    "false_fg_paper": _r(result["false_fg_paper"], 4),
                    "false_fg_stains": _r(result["false_fg_stains"], 3),
                    "split_rate": _r(result["split_rate"], 3),
                    "total_seconds": _r(result["seconds_total"], 3),
                }
                if case in ("base", "scale_2x"):
                    cost = comparison.threshold_stage_cost(variant, profile=profile, with_stage2=stage2, **probe)
                    row["stage_seconds"] = _r(cost["seconds"], 4)
                    row["stage_peak_mb"] = _r(cost["peak_mb"], 1)
                rows.append(row)
    return rows


def markdown(result):
    out = ["# Image enhancement: current vs alternative algorithms", ""]
    out.append(f"OpenCV {result['versions']['opencv']}, NumPy {result['versions']['numpy']}, "
               f"Python {result['versions']['python']}. Synthetic probes only; "
               "profile printed-degraded; geometry stages off.")
    out += ["", "## Speckle removal (dots / harakat vs noise)", "",
            "removed = share of noise specks that survived thresholding and were removed by the stage.", "",
            "| case | method | dot recall | noise removed | far | near | dark | mid | ink kept | P | R | F1 | split | stage s |",
            "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for row in result["speckle"]:
        out.append("| {case} | {method} | {dot_recall} | {noise_removed_by_stage} | {noise_far} | {noise_near} | "
                   "{noise_dark} | {noise_mid} | {ink_kept} | {precision} | {recall} | {f1} | {split_rate} | "
                   "{stage_seconds} |".format(**row))
    out += ["", "## Background normalization", "",
            "illumination removed = 1 - (spread of paper grey levels between page tiles after / before). "
            "bar fill = ink share in the core of thick strokes (width in px).", "",
            "| case | method | illum. removed | spread in/out | bar fill | ink kept | P | R | F1 | split | stage s |",
            "|---|---|---|---|---|---|---|---|---|---|---|"]
    for row in result["background"]:
        fill = ", ".join(f"{k}:{v}" for k, v in row["bar_fill"].items())
        out.append(f"| {row['case']} | {row['method']} | {row['illumination_removed']} | "
                   f"{row['spread_in']}/{row['spread_out']} | {fill} | {row['ink_kept']} | {row['precision']} | "
                   f"{row['recall']} | {row['f1']} | {row['split_rate']} | {row['stage_seconds']} |")
    out += ["", "## Stroke probes (background methods)", "",
            "| method | thick-stroke fill | thin lines min recall | faint hairlines |", "|---|---|---|---|"]
    for row in result["probes"]:
        fill = ", ".join(f"{k}:{v}" for k, v in row["thick_fill"].items())
        out.append(f"| {row['method']} | {fill} | {row['thin_line_recall_min']} | {row['faint_hairline_recall']} |")
    if result.get("deskew"):
        out += ["", "## Deskew: summary over all cases", "",
                "residual = remaining skew after correction (deg, angles >= 0.5). cropped = share of input ink "
                "mapped outside the output. white corners = share of pure white pixels added by the rotation. "
                "dark lost = drop of the dark-pixel count (interpolation; thin strokes).", "",
                "| method | max residual | mean residual | max cropped | max white corners | tiny angles rotated "
                "| max dark lost | max s |", "|---|---|---|---|---|---|---|---|"]
        for row in result["deskew_summary"]:
            out.append(f"| {row['method']} | {row['max_residual']} | {row['mean_residual']} | {row['max_cropped']} | "
                       f"{row['max_white_corners']} | {row['tiny_rotated']}/{row['tiny_cases']} | "
                       f"{row['max_dark_lost']} | {row['max_seconds']} |")
        out += ["", "## Deskew: per case", "",
                "| case | angle | method | estimator | conf. | error | residual | cropped | dark lost | white | s | shape |",
                "|---|---|---|---|---|---|---|---|---|---|---|---|"]
        for row in result["deskew"]:
            out.append("| {case} | {angle} | {method} | {estimator} | {confidence} | {angle_error} | {residual_skew} | "
                       "{ink_cropped} | {dark_pixels_lost} | {white_corners} | {seconds} | {shape} |".format(
                           shape="x".join(map(str, row["output_shape"])), **row))
    if result.get("threshold"):
        out += ["", "## Thresholding", "",
                "Probe: thick bars (8/16/24/40 px), 1-2 px lines at 100/60/37 % contrast, text with dots, "
                "paper texture and stains, uneven light. faint = recall of the weakest lines. "
                "false fg = share of paper (outside stains) / stain pixels that became ink. "
                "stage s / MB = threshold step alone (base and 2x cases).", ""]
        for label, _, _ in THRESHOLD_SETUPS:
            out += [f"### {label}", "",
                    "| case | variant | P | R | F1 | dots | bar fill | faint | false fg paper | false fg stains "
                    "| split | total s | stage s | peak MB |", "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
            for row in (r for r in result["threshold"] if r["setup"] == label):
                fill = ", ".join(f"{k}:{v}" for k, v in row["bar_fill"].items())
                out.append(f"| {row['case']} | {row['variant']} | {row['precision']} | {row['recall']} | "
                           f"{row['f1']} | {row['dot_recall']} | {fill} | {row['faint_line_recall']} | "
                           f"{row['false_fg_paper']} | {row['false_fg_stains']} | {row['split_rate']} | "
                           f"{row['total_seconds']} | {row.get('stage_seconds', '')} | {row.get('stage_peak_mb', '')} |")
            out.append("")
    out += ["", "## Images", ""] + [f"- {name}" for name in result["images"]]
    return "\n".join(out) + "\n"


# --- comparison images --------------------------------------------------------------------

def _panel(image, current, alternative, labels):
    gray = image if image.ndim == 2 else cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    a = output_ink(current, gray.shape)
    b = output_ink(alternative, gray.shape)
    diff = np.full(gray.shape + (3,), 255, np.uint8)
    diff[a & b] = (0, 0, 0)
    diff[a & ~b] = (0, 0, 255)      # only current: red
    diff[~a & b] = (255, 128, 0)    # only alternative: blue
    tiles = [cv2.cvtColor(gray, cv2.COLOR_GRAY2BGR),
             cv2.cvtColor(np.where(a, 0, 255).astype(np.uint8), cv2.COLOR_GRAY2BGR),
             cv2.cvtColor(np.where(b, 0, 255).astype(np.uint8), cv2.COLOR_GRAY2BGR),
             diff]
    out = []
    for tile, label in zip(tiles, labels):
        bar = np.full((24, tile.shape[1], 3), 255, np.uint8)
        cv2.putText(bar, label, (6, 17), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 0, 0), 1, cv2.LINE_AA)
        out.append(np.vstack([bar, tile]))
    separator = np.full((out[0].shape[0], 6, 3), 200, np.uint8)
    return np.hstack([x for tile in out for x in (tile, separator)][:-1])


def _labelled(tile, label, height):
    tile = tile if tile.ndim == 3 else cv2.cvtColor(tile, cv2.COLOR_GRAY2BGR)
    framed = cv2.copyMakeBorder(tile, 3, 3, 3, 3, cv2.BORDER_CONSTANT, value=(150, 150, 150))
    pad = height - framed.shape[0]
    framed = cv2.copyMakeBorder(framed, 0, max(0, pad), 0, 0, cv2.BORDER_CONSTANT, value=(200, 200, 200))
    bar = np.full((24, framed.shape[1], 3), 255, np.uint8)
    cv2.putText(bar, label, (6, 17), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 0, 0), 1, cv2.LINE_AA)
    return np.vstack([bar, framed])


def deskew_images(out_dir: Path):
    from src.image_enhancement.deskew import deskew_image
    from src.image_enhancement.deskew_robust import deskew_image_robust
    names = []
    for name, angle, options in (("deskew_6deg", 6.0, {}), ("deskew_10deg", 10.0, {}),
                                 ("deskew_2deg_margins", 2.0, {"crop": False}),
                                 ("deskew_0_2deg_thin", 0.2, {"stroke": 2})):
        image = fixtures.skew_page(angle, **options)
        try:
            legacy = deskew_image(image)
        except ValueError:
            legacy = image.copy()
        robust, info = deskew_image_robust(image)
        tiles = [image, legacy, robust]
        height = max(t.shape[0] for t in tiles) + 6
        labels = (f"input ({angle} deg)", "legacy (default)",
                  f"robust: {info['estimator']} {info['angle']:+.2f} conf {info['confidence']:.2f}"
                  + ("" if info["rotated"] else " (not rotated)"))
        out = [_labelled(t, l, height) for t, l in zip(tiles, labels)]
        separator = np.full((out[0].shape[0], 6, 3), 255, np.uint8)
        write_png(out_dir / f"{name}.png", np.hstack([x for t in out for x in (t, separator)][:-1]))
        names.append(f"{name}.png")
    return names


def threshold_images(out_dir: Path):
    names = []
    hybrid = {"local_threshold": {"method": "hybrid"}}
    sauvola = {"local_threshold": {"method": "sauvola"}}
    stage2 = dict(comparison.STAGE2_ALTERNATIVES)
    sets = [
        ("threshold_delicate_probe", "delicate", {}, {}, hybrid, "hybrid"),
        ("threshold_delicate_probe_2x", "delicate", {"scale": 2.0}, {}, hybrid, "hybrid"),
        ("threshold_degraded_stage2_probe", "printed-degraded", {}, stage2, hybrid, "stage 2 + hybrid"),
        ("threshold_degraded_stage2_low_contrast", "printed-degraded", {"ink": 120.0, "background": 215.0},
         stage2, hybrid, "stage 2 + hybrid"),
        ("threshold_printed_probe", "printed", {}, {}, hybrid, "hybrid"),
        ("threshold_degraded_sauvola_low_contrast", "printed-degraded", {"ink": 120.0, "background": 215.0},
         stage2, sauvola, "stage 2 + sauvola"),
    ]
    for name, profile, probe, base_extra, alternative, label in sets:
        image, _ = fixtures.threshold_probe(**probe)
        base = {**NO_GEOMETRY, **base_extra}
        current = preprocess_image(image, profile=profile, stage_overrides=base)
        new = preprocess_image(image, profile=profile, stage_overrides={**base, **alternative})
        write_png(out_dir / f"{name}.png", _panel(image, current, new,
                                                   ("input", f"{profile} (default)", label, "difference")))
        names.append(f"{name}.png")
    return names


def images(out_dir: Path):
    names = []
    contextual = {**NO_GEOMETRY, "speckle_removal_v4": {"method": "contextual"}}
    closing = {**NO_GEOMETRY, "background_normalization": {"method": "morph_close", "adaptive_kernel": True}}
    both = {**contextual, **closing}
    sets = [
        ("speckle_base", fixtures.speckle_probe()[0], NO_GEOMETRY, contextual,
         ("input", "area (v4, default)", "contextual", "difference")),
        ("speckle_dots_r1", fixtures.speckle_probe(dot_radius=1.0)[0], NO_GEOMETRY, contextual,
         ("input", "area (v4, default)", "contextual", "difference")),
        ("speckle_2x", fixtures.speckle_probe(scale=2.0)[0], NO_GEOMETRY, contextual,
         ("input", "area (v4, default)", "contextual", "difference")),
        ("background_thick_strokes", fixtures.thick_stroke_probe()[0], NO_GEOMETRY, closing,
         ("input", "gaussian 31 (default)", "morph_close adaptive", "difference")),
        ("background_illumination", fixtures.illumination_probe()[0], NO_GEOMETRY, closing,
         ("input", "gaussian 31 (default)", "morph_close adaptive", "difference")),
        ("background_shadow", fixtures.illumination_probe(illumination=150.0)[0], NO_GEOMETRY, closing,
         ("input", "gaussian 31 (default)", "morph_close adaptive", "difference")),
        ("both_printed_degraded_page", fixtures.printed_degraded(), {}, {k: v for k, v in both.items()
                                                                       if k not in NO_GEOMETRY},
         ("input", "default", "contextual + morph_close", "difference")),
    ]
    for name, image, base, alternative, labels in sets:
        current = preprocess_image(image, profile="printed-degraded", stage_overrides=base or None)
        new = preprocess_image(image, profile="printed-degraded", stage_overrides=alternative)
        write_png(out_dir / f"{name}.png", _panel(image, current, new, labels))
        names.append(f"{name}.png")
    return names


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[1])
    parser.add_argument("--out", type=Path, default=ROOT / "data/processed/image_enhancement/comparison")
    parser.add_argument("--no-images", action="store_true")
    parser.add_argument("--only", choices=("all", "stage2", "stage3"), default="all",
                        help="stage2: speckle and background; stage3: deskew and thresholding")
    args = parser.parse_args(argv)
    args.out.mkdir(parents=True, exist_ok=True)

    stage2 = args.only in ("all", "stage2")
    stage3 = args.only in ("all", "stage3")
    result = {
        "versions": {"opencv": cv2.__version__, "numpy": np.__version__, "python": platform.python_version()},
        "speckle": speckle_table() if stage2 else [],
        "background": background_table() if stage2 else [],
        "probes": probe_table() if stage2 else [],
        "deskew": deskew_table() if stage3 else [],
        "threshold": threshold_table() if stage3 else [],
        "images": [],
    }
    result["deskew_summary"] = deskew_summary(result["deskew"]) if stage3 else []
    if not args.no_images:
        if stage2:
            result["images"] += images(args.out)
        if stage3:
            result["images"] += deskew_images(args.out) + threshold_images(args.out)
    (args.out / "comparison.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    (args.out / "comparison.md").write_text(markdown(result), encoding="utf-8")
    print(f"written: {args.out / 'comparison.md'}")


if __name__ == "__main__":
    main()
