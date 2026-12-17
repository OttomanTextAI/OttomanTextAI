"""
Compare current and alternative image-enhancement algorithms on the same
synthetic inputs.

  speckle removal:          area (v4, default)  vs  contextual
  background normalization: gaussian (default)  vs  morph_close / median,
                            fixed or adaptive kernel

Writes to data/processed/image_enhancement/comparison/ (ignored by git):

  comparison.json   all numbers
  comparison.md     tables
  *.png             before/after panels: input | current | alternative |
                    difference (red: ink only in current, blue: ink only in
                    the alternative, black: both)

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
    args = parser.parse_args(argv)
    args.out.mkdir(parents=True, exist_ok=True)

    result = {
        "versions": {"opencv": cv2.__version__, "numpy": np.__version__, "python": platform.python_version()},
        "speckle": speckle_table(),
        "background": background_table(),
        "probes": probe_table(),
        "images": [] if args.no_images else images(args.out),
    }
    (args.out / "comparison.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    (args.out / "comparison.md").write_text(markdown(result), encoding="utf-8")
    print(f"written: {args.out / 'comparison.md'}")


if __name__ == "__main__":
    main()
