"""Stage 8 synthetic development, validation and isolated benchmarks."""
import argparse
import csv
import json
import platform
import subprocess
import sys
import time
from pathlib import Path

import cv2
import numpy as np

import evaluate_manuscript as baseline
from image_enhancement_ink_metrics import measure
from image_enhancement_manuscript import page, specs
from src.image_enhancement.manuscript_filters import correct_illumination

previous = baseline.previous
OUT = previous.ROOT / "data/processed/image_enhancement/stage8"
LIGHT = {"background_normalization": {"enabled": True, "method": "ink_illumination"}}
GUIDED = {"denoise": {"method": "guided"}}
PROTECT = {"denoise": {"method": "guided_ink"}}
EXPERIMENTS = {"E1": LIGHT, "E2": GUIDED, "E3": PROTECT, "E4": {**LIGHT, **PROTECT}}
BASE = dict(zip(("B0", "B1", "B2", "B3", "B4"), baseline.METHODS))
NAMES = [*BASE, *EXPERIMENTS]
ZOOM = {"faint": 3, "spine": 1, "uneven": 4, "groups": 0, "marks": 2,
        "links": 1, "fibres": 2, "bleed": 0, "coloured": 0, "all": 3}


def run(image, name, geometry=False):
    if name in BASE:
        return baseline.run(image, BASE[name], geometry)
    options = {"orientation": {"enabled": False}, **EXPERIMENTS[name]}
    overrides = previous.combinations.overrides_for({}, geometry=geometry, extra=options)
    return previous.preprocess_image(image, profile="manuscript", stage_overrides=overrides)


def table(path, rows):
    with path.open("w", encoding="utf8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=rows[0].keys())
        writer.writeheader()
        writer.writerows(rows)


def panel(folder, case, outputs):
    y = ZOOM[case]*112
    tiles = []
    for name, output in outputs.items():
        crop = output[y:y+140, :345]
        if crop.ndim == 2:
            crop = cv2.cvtColor(crop, cv2.COLOR_GRAY2BGR)
        tile = cv2.resize(crop, None, fx=2, fy=2, interpolation=cv2.INTER_NEAREST)
        tile = cv2.copyMakeBorder(tile, 45, 0, 0, 3, cv2.BORDER_CONSTANT, value=(45, 39, 24))
        label = BASE.get(name, {"E1": "illumination", "E2": "guided", "E3": "guided ink",
                                "E4": "guided ink + illumination"}.get(name))
        cv2.putText(tile, name+"  "+label, (12, 31), cv2.FONT_HERSHEY_SIMPLEX,
                    .8, (255, 255, 255), 2)
        tiles.append(tile)
    sheet = np.vstack([np.hstack(tiles[i:i+3]) for i in range(0, 9, 3)])
    if not cv2.imwrite(str(folder / (case+".png")), sheet):
        raise OSError(case)


def quality(split):
    if split not in ("development", "validation"):
        raise ValueError("unsupported split")
    folder = OUT / split
    folder.mkdir(exist_ok=True)
    rows = []
    for spec in specs():
        if spec["split"] != split:
            continue
        image, _, truth = page(spec)
        case = spec["case"]
        outputs = {}
        for name in NAMES:
            outputs[name] = run(image, name)
            metrics = measure(outputs[name], truth, np.eye(3))
            rows.append(dict(case=case, source=spec["source"], method=name, **metrics))
        if case in ZOOM:
            panel(folder, case, outputs)
        if case == "coloured":
            corrected, _ = correct_illumination(image)
            if not cv2.imwrite(str(folder / "colour_option.png"), np.vstack([image, corrected])):
                raise OSError(case)
        print(case, flush=True)
    table(folder / "scenarios.csv", rows)
    summary = []
    for name in NAMES:
        group = [r for r in rows if r["method"] == name]
        row = {"method": name}
        for key in metrics:
            vals = [r[key] for r in group if r[key] is not None]
            row[key] = float(np.mean(vals)) if vals else None
            row[key+"_n"] = len(vals)
        summary.append(row)
    table(folder / "summary.csv", summary)


def worker(path, name):
    image = cv2.imread(path)
    if image is None:
        raise OSError(path)
    records = []
    for state in ("cold", "warm"):
        _, before = previous._peak_mb()
        start = time.perf_counter()
        result = run(image, name, geometry=True)
        elapsed = time.perf_counter()-start
        peak, after = previous._peak_mb()
        records.append(dict(state=state, seconds=elapsed, before=before, after=after,
                            delta=after-before, process_peak=peak))
        del result
    print(json.dumps(records))


def performance(repeats):
    rows = []
    for scale in (1, 2, 3):
        image = previous.evaluation_set.evaluation_page(3, scale)[0]
        path = OUT / f"perf_{scale}.png"
        if not cv2.imwrite(str(path), image):
            raise OSError(path)
        for i in range(repeats):
            for name in NAMES[i % len(NAMES):]+NAMES[:i % len(NAMES)]:
                cmd = [sys.executable, __file__, "--worker", str(path), name]
                lines = subprocess.check_output(cmd, text=True).splitlines()
                for sample in json.loads(lines[-1]):
                    rows.append(dict(scale=scale, pixels=int(np.prod(image.shape[:2])),
                                     method=name, repeat=i, **sample))
                table(OUT / "samples.csv", rows)
            print(scale, i, flush=True)
    report = []
    for scale in (1, 2, 3):
        for name in NAMES:
            for state in ("cold", "warm"):
                samples = [r for r in rows if (r["scale"], r["method"], r["state"])
                           == (scale, name, state)]
                summary = dict(scale=scale, method=name, state=state, n=len(samples))
                for key in ("seconds", "delta", "process_peak"):
                    vals = [r[key] for r in samples]
                    summary[key+"_median"], summary[key+"_p95"] = np.percentile(vals, [50, 95])
                summary["peak_max"] = max(r["process_peak"] for r in samples)
                report.append(summary)
    table(OUT / "performance.csv", report)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--worker", nargs=2)
    parser.add_argument("--only", choices=("development", "validation", "performance"),
                        default="development")
    parser.add_argument("--repeats", type=int, default=3)
    args = parser.parse_args()
    OUT.mkdir(exist_ok=True, parents=True)
    if args.worker:
        worker(*args.worker)
    else:
        (OUT / (args.only+".json")).write_text(json.dumps(dict(
            cv2=cv2.__version__, numpy=np.__version__, python=platform.python_version(),
            methods={**BASE, **EXPERIMENTS}), indent=2), encoding="utf8")
        if args.only == "performance":
            if args.repeats < 2:
                parser.error("repeat at least twice")
            performance(args.repeats)
        else:
            quality(args.only)
