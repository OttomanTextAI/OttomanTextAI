"""
Measure known image-enhancement quality issues on synthetic probes.

Writes a JSON file and a Markdown table to
data/processed/image_enhancement/quality/ (ignored by git). The measurements
are the ones checked in tests/test_image_enhancement_known_issues.py; this
script reports all numbers instead of pass/fail.

    python scripts/image_enhancement/measure_quality.py
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

import image_enhancement_quality as quality  # noqa: E402

PROFILES = quality.AUTO_PROFILES


def timings():
    image = quality.fixtures.printed_degraded()
    out = {}
    for mode in PROFILES + ("auto",):
        start = time.perf_counter()
        quality.preprocess_image(image, profile=mode)
        out[mode] = round(time.perf_counter() - start, 3)
    return out


def collect():
    return {
        "versions": {"opencv": cv2.__version__, "numpy": np.__version__},
        "dot_retention": {str(r): {p: quality.dot_retention(p, r) for p in PROFILES} for r in (1.0, 1.5, 2.0, 3.0)},
        "thick_stroke_fill": {p: quality.thick_stroke_fill(p) for p in PROFILES},
        "thin_line_recall": {p: {f"ink{int(k[0])}_{k[1]}px": v for k, v in quality.thin_line_recall(p).items()}
                             for p in PROFILES},
        "deskew": {str(a): quality.deskew_ink_kept(a) for a in (2.0, 4.0, 6.0)},
        "auto": {name: quality.auto_behaviour(name) for name in quality.fixtures.AUTO_PROBES},
        "auto_stability": {name: quality.auto_stability(name) for name in ("clean", "degraded", "shadow")},
        "seconds_on_640x480": timings(),
    }


def markdown(data):
    lines = [f"OpenCV {data['versions']['opencv']}, NumPy {data['versions']['numpy']}", ""]
    header = "| | " + " | ".join(PROFILES) + " |"
    rule = "|---" * (len(PROFILES) + 1) + "|"

    lines += ["## Dots kept (share of drawn dots)", "", header.replace("| |", "| radius px |"), rule]
    for radius, row in data["dot_retention"].items():
        lines.append(f"| {radius} | " + " | ".join(f"{row[p]:.2f}" for p in PROFILES) + " |")

    widths = list(next(iter(data["thick_stroke_fill"].values())))
    lines += ["", "## Thick strokes: ink share in the stroke core", "",
              "| profile | " + " | ".join(f"{w} px" for w in widths) + " |", "|---" * (len(widths) + 1) + "|"]
    for p in PROFILES:
        lines.append(f"| {p} | " + " | ".join(f"{data['thick_stroke_fill'][p][w]:.2f}" for w in widths) + " |")

    keys = list(next(iter(data["thin_line_recall"].values())))
    lines += ["", "## Thin lines: recall (ink level on paper 236, thickness)", "",
              "| profile | " + " | ".join(keys) + " |", "|---" * (len(keys) + 1) + "|"]
    for p in PROFILES:
        lines.append(f"| {p} | " + " | ".join(f"{data['thin_line_recall'][p][k]:.2f}" for k in keys) + " |")

    lines += ["", "## Deskew on a tightly cropped skewed page", "",
              "| angle | estimated | ink kept | pure-white fill |", "|---|---|---|---|"]
    for angle, row in data["deskew"].items():
        lines.append(f"| {angle} | {row['estimated_angle']:.2f} | {row['ink_kept']:.3f} | {row['white_fill_ratio']:.3f} |")

    lines += ["", "## Auto selection vs ground truth (F1 of the ink mask)", "",
              "| probe | auto | best | F1 lost | " + " | ".join(f"F1 {p}" for p in PROFILES) + " |",
              "|---" * (len(PROFILES) + 4) + "|"]
    for name, row in data["auto"].items():
        lines.append(f"| {name} | {row['selected']} | {row['best_by_ground_truth']} | {row['f1_lost_by_auto']:.3f} | "
                     + " | ".join(f"{row['f1'][p]:.3f}" for p in PROFILES) + " |")
    lines += ["", "| probe | " + " | ".join(f"score {p}" for p in PROFILES) + " |", "|---" * (len(PROFILES) + 1) + "|"]
    for name, row in data["auto"].items():
        lines.append(f"| {name} | " + " | ".join(f"{row['auto_scores'][p]:.3f}" for p in PROFILES) + " |")

    lines += ["", "## Seconds per call (640x480)", "", "| " + " | ".join(data["seconds_on_640x480"]) + " |",
              "|---" * len(data["seconds_on_640x480"]) + "|",
              "| " + " | ".join(str(v) for v in data["seconds_on_640x480"].values()) + " |", ""]
    return "\n".join(lines)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", type=Path, default=ROOT / "data" / "processed" / "image_enhancement" / "quality")
    args = parser.parse_args(argv)
    data = collect()
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "quality.json").write_text(json.dumps(data, indent=2, default=str) + "\n", encoding="utf-8")
    (args.out / "quality.md").write_text(markdown(data), encoding="utf-8")
    print(markdown(data))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
