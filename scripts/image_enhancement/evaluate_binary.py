"""Stage 10 evaluation. Synthetic development and validation only."""
import argparse
import csv
import hashlib
import importlib.util
import json
import platform
import subprocess
import sys
import time
from pathlib import Path

import cv2
import numpy as np

import evaluate_faint as s9
from image_enhancement_faint_metrics import signal_metrics
from image_enhancement_ink_metrics import grey, measure
from image_enhancement_manuscript import page, specs
from src.image_enhancement.faint_ink import recover
from src.image_enhancement.ink_threshold import binarize
from src.image_enhancement.threshold import apply_otsu_threshold, apply_adaptive_threshold
from src.image_enhancement.threshold_local import apply_local_threshold, choose_window

OUT = s9.OUT.parent / "stage10"
REF = "6d4df549f4e4aaafef6ca707f8f240cf5287f2a1"
METHODS = ("otsu", "adaptive", "sauvola", "wolf", "nick", "hysteresis", "hybrid", "multi", "trust")
INPUTS = ("raw", "manuscript", "light", "e5")
table = s9.s8.table


def reference():
    """Load only the pinned local E5 snapshot for regression and timing."""
    content = subprocess.check_output(["git", "show", REF+":src/image_enhancement/faint_ink.py"],
                                      cwd=Path(__file__).resolve().parents[2])
    path = OUT / "reference_e5.py"
    path.write_bytes(content)
    spec = importlib.util.spec_from_file_location("src.image_enhancement.reference_e5", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.recover


def nick_surface(gray, size, k=-.15):
    # OpenCV ximgproc convention: variance + second raw moment.
    x = gray.astype(np.float32)
    mean = cv2.boxFilter(x, -1, (size, size), borderType=cv2.BORDER_REPLICATE)
    q = cv2.boxFilter(x*x, -1, (size, size), borderType=cv2.BORDER_REPLICATE)
    return mean + k*np.sqrt(np.maximum(2*q-mean*mean, 0))


def threshold(x, method, trust=None, diagnostics=False):
    if method in ("multi", "trust"):
        if method == "trust" and trust is None:
            raise ValueError("confidence required")
        result, _, surface = binarize(x, confidence=trust if method == "trust" else None,
                                      diagnostics=diagnostics)
        return result, surface
    if method == "otsu":
        return apply_otsu_threshold(x), None
    if method == "adaptive":
        return apply_adaptive_threshold(x, 51, 8), None
    if method == "nick":
        size, _ = choose_window(x)
        level = nick_surface(x, size)
        return cv2.compare(x, np.clip(np.rint(level), 0, 255).astype(np.uint8), cv2.CMP_GT), None
    return apply_local_threshold(x, method=method)[0], None


def metrics(binary, t):
    pred = binary == 0
    r = measure(binary, t, np.eye(3), pred)
    for key in ("contrast", "faint_contrast", "background_sd", "halo"):
        del r[key]
    fg = int(pred.sum())
    r["precision"] = float(t["ink"][pred].mean()) if fg else None
    pool = pred & (t["faint"] | ~t["ink"])
    r["faint_precision"] = float(t["faint"][pool].mean()) if pool.any() and t["faint"].any() else None
    return r


def panel(folder, case, images, t):
    y = dict(faint=3, mixed=1, thin=1, thick=2, marks=1, paper=3, book=3, all=3, ink=3).get(case, 0)*112
    x = 610 if case == "mixed" else 0
    tiles = []
    for name, data in images.items():
        part = data[y:y+145, x:x+414]
        if part.ndim == 2:
            part = cv2.cvtColor(part, cv2.COLOR_GRAY2BGR)
        tile = cv2.resize(part, None, fx=2, fy=2, interpolation=cv2.INTER_NEAREST)
        tile = cv2.copyMakeBorder(tile, 42, 0, 0, 2, cv2.BORDER_CONSTANT, value=(55, 41, 26))
        cv2.putText(tile, name, (12, 30), cv2.FONT_HERSHEY_SIMPLEX, .78, (255, 255, 255), 2)
        tiles.append(tile)
    sheet = np.vstack([np.hstack(tiles[i:i+3]) for i in range(0, len(tiles), 3)])
    if not cv2.imwrite(str(folder / (case+".png")), sheet):
        raise OSError(case)
    for method in ("multi", "trust"):
        pred = images["E5 + "+method] == 0
        for error, mask in (("lost", t["ink"] & ~pred), ("added", pred & ~t["ink"])):
            if not cv2.imwrite(str(folder/f"{case}_{method}_{error}.png"), mask.astype(np.uint8)*255):
                raise OSError(case)


def summarize(rows, folder):
    summary = []
    for src in INPUTS:
        for method in METHODS:
            group = [r for r in rows if r["input"] == src and r["method"] == method]
            row = dict(input=src, method=method)
            for key in list(group[0])[3:]:
                valid = [r for r in group if r[key] is not None]
                row[key] = float(np.mean([r[key] for r in valid])) if valid else None
                row[key+"_n"] = len(valid)
                worst = max if key in ("broken", "false_connection", "fragmentation", "false_ink",
                                       "leakage", "width_error_px") else min
                row[key+"_worst"] = worst(valid, key=lambda r: r[key])["case"] if valid else None
            summary.append(row)
    table(folder/"summary.csv", summary)


def equality(old, x, image, tag):
    a, b = old(x, source=image, confidence_map=True)
    c, d = recover(x, source=image, confidence_map=True)
    check = dict(case=tag, pixels=x.size, image_diff=int(np.sum(a != c)),
                 map_diff=int(np.sum(b != d)), sha256=hashlib.sha256(c.tobytes()).hexdigest())
    if check["image_diff"] or check["map_diff"]:
        raise AssertionError(check)
    return c, d, check


def quality(split):
    if split not in ("development", "validation"):
        raise ValueError(split)
    folder = OUT/split
    folder.mkdir(exist_ok=True)
    old = reference()
    rows, grays, curves, checks = [], [], [], []
    for spec in specs():
        if spec["split"] != split:
            continue
        case = spec["case"]
        image, _, t = page(spec)
        base = s9.run(image, "B1")[0]
        recovered, shared, check = equality(old, base, image, case)
        checks.append(check)
        inputs = dict(raw=grey(image), manuscript=base, light=s9.run(image, "B5")[0], e5=recovered)
        tiles = {"Raw": image, "Manuscript": base, "E5": recovered}
        for src, x in inputs.items():
            meta = dict(case=case, input=src)
            signal, curve = signal_metrics(x, t, np.eye(3))
            grays.append({**meta, **measure(x, t, np.eye(3)), **signal})
            curves.extend({**meta, **item} for item in curve)
            trust = shared if src in ("manuscript", "e5") else recover(
                x, source=image, confidence_map=True, gain=0)[1]
            for method in METHODS:
                output, surface = threshold(x, method, trust, diagnostics=src == "e5")
                rows.append(dict(**meta, method=method, **metrics(output, t)))
                if src == "e5" and method in ("otsu", "adaptive", "sauvola", "multi", "trust"):
                    tiles["E5 + "+method] = output
                    if surface is not None:
                        tiles[method+" threshold"] = surface
        tiles["E5 confidence"] = shared
        tiles["True ink"] = (~t["ink"]).astype(np.uint8)*255
        panel(folder, case, tiles, t)
        print(case, flush=True)
    for name, data in (("binary", rows), ("gray", grays), ("curves", curves), ("equality", checks)):
        table(folder/(name+".csv"), data)
    summarize(rows, folder)


# One process per cold call. A warm batch reuses the process, not image results.
CRITICAL = ("before", "after", "multi", "trust", "e5_multi", "e5_trust")
CASES = ("manuscript", *METHODS, "before", "after", "e5_multi", "e5_trust")


def worker(path, name, warm_count):
    from src.image_enhancement import preprocess
    if name == "before":
        preprocess.recover = reference()
    image = cv2.imread(str(path))
    if name in METHODS:
        sample = grey(image)
    samples = []
    for i in range(warm_count+1):
        _, before = s9.s8.previous._peak_mb()
        start = time.perf_counter()
        if name in METHODS:
            confidence = None
            if name == "trust":
                _, confidence = recover(sample, gain=0, confidence_map=True, source=image)
            result = threshold(sample, name, confidence)[0]
            del confidence
        elif name.startswith("e5_"):
            extra = {"orientation": {"enabled": False}, "threshold": {"enabled": True},
                     "faint_ink": {"method": "guarded"},
                     "local_threshold": {"method": name[3:]}}
            result = preprocess.preprocess_image(image, profile="manuscript", stage_overrides=extra)
        else:
            result = s9.run(image, "B1" if name == "manuscript" else "E5", geometry=True)[0]
        elapsed = time.perf_counter()-start
        peak, after = s9.s8.previous._peak_mb()
        samples.append(dict(state="cold" if not i else "warm", call=i, seconds=elapsed,
                            before=before, after=after, delta=after-before, process_peak=peak,
                            digest=hashlib.sha256(result).hexdigest(), threads=cv2.getNumThreads()))
        del result
    print(json.dumps(samples))


def performance():
    rows = []
    for scale in (1, 2, 3):
        image = s9.s8.previous.evaluation_set.evaluation_page(3, scale)[0]
        path = OUT / f"perf_{scale}.png"
        if not cv2.imwrite(str(path), image):
            raise OSError(path)
        for i in range(4):
            for name in CASES[i:]+CASES[:i]:
                cmd = [sys.executable, __file__, "--worker", str(path), name,
                       "5" if name in CRITICAL else "1"]
                line = subprocess.check_output(cmd, text=True).splitlines()[-1]
                for sample in json.loads(line):
                    rows.append(dict(scale=scale, pixels=int(np.prod(image.shape[:2])),
                                     method=name, repeat=i, **sample))
                table(OUT/"samples.csv", rows)
            print(scale, i, flush=True)
        hashes = {r["digest"] for r in rows if r["scale"] == scale and r["method"] in ("before", "after")}
        if len(hashes) != 1:
            raise AssertionError("E5 output changed")
    report = []
    for scale in (1, 2, 3):
        for name in CASES:
            for state in ("cold", "warm"):
                selected = [r for r in rows if (r["scale"], r["method"], r["state"])
                            == (scale, name, state)]
                row = dict(scale=scale, method=name, state=state, n=len(selected))
                for field in ("seconds", "before", "after", "delta", "process_peak"):
                    vals = [r[field] for r in selected]
                    row[field+"_median"], row[field+"_p95"] = np.percentile(vals, [50, 95])
                row["peak_max"] = max(r["process_peak"] for r in selected)
                report.append(row)
    table(OUT/"performance.csv", report)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--worker", nargs=3)
    parser.add_argument("--only", choices=("development", "validation", "performance"),
                        default="development")
    args = parser.parse_args()
    OUT.mkdir(exist_ok=True, parents=True)
    if args.worker:
        worker(args.worker[0], args.worker[1], int(args.worker[2]))
    else:
        (OUT / (args.only+".json")).write_text(json.dumps(dict(
            cv2=cv2.__version__, numpy=np.__version__, python=platform.python_version(),
            cpu=platform.processor(), threads=cv2.getNumThreads(), reference=REF,
            methods=METHODS, inputs=INPUTS), indent=2), encoding="utf8")
        if args.only == "performance":
            performance()
        else:
            quality(args.only)
