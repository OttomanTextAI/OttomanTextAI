"""Stage 9 research alternatives and benchmark. Locked sources are never rendered."""
import argparse
import json
import subprocess
import sys
import time

import cv2
import numpy as np

import evaluate_filters as s8
from image_enhancement_faint_metrics import signal_metrics
from image_enhancement_ink_metrics import measure
from image_enhancement_manuscript import specs, page
from src.image_enhancement.faint_ink import evidence, recover

OUT = s8.OUT.parent / "stage9"
BASE = {**{k: k for k in s8.BASE}, "B5": "E1", "B6": "E3"}
NAMES = [*BASE, "E1", "E2", "E3", "E4", "E5", "E6"]
SIGMAS = (3, 12, 36)
GAIN = 1.3


def msr(x, sigmas=SIGMAS):
    """Mean log reflectance with explicitly truncated 3 sigma Gaussian kernels."""
    x = x.astype(np.float32)
    log = np.log1p(x)
    accum = np.zeros_like(x)
    for sigma in sigmas:
        accum += log - np.log1p(cv2.GaussianBlur(x, (6*sigma+1,)*2, sigma))
    return accum/len(sigmas)


def retinex(gray, protected):
    out = np.empty_like(gray)
    pad = 3*max(SIGMAS)
    for y in range(0, len(gray), 160):
        start = max(0, y-pad)
        tile = gray[start:y+160+pad]
        band = slice(y-start, y-start+160)
        response = msr(tile)[band]
        if protected:
            x = tile.astype(np.float32)
            depth, confidence = evidence(x, 5, True)
            change = np.clip(-160*response, 0, np.minimum(depth[band]*1.3, 76))
            mapped = x[band] - change*confidence[band]
        else:
            mapped = 235 + 100*response
        out[y:y+160] = np.rint(np.clip(mapped, 0, 255))
    return out


def homomorphic(gray):
    """Log high-pass via separable frequency-domain Gaussian on a reduced grid."""
    h, w = gray.shape
    factor = min(1, 900/max(h, w))
    work = cv2.resize(gray, (max(1, round(w*factor)), max(1, round(h*factor))),
                      interpolation=cv2.INTER_AREA)
    x = np.log1p(work.astype(np.float32))
    fy, fx = [np.fft.fftfreq(n) for n in x.shape]
    low = np.exp(-2*np.pi**2*(18*factor)**2*(fy[:, None]**2 + fx**2)).astype(np.float32)
    spectrum = cv2.dft(x, flags=cv2.DFT_COMPLEX_OUTPUT)
    smooth = cv2.idft(spectrum*low[..., None], flags=cv2.DFT_REAL_OUTPUT | cv2.DFT_SCALE)
    out = np.empty_like(gray)
    field = cv2.resize(smooth, (w, h))
    for y in range(0, h, 128):
        sl = slice(y, y+128)
        detail = np.log1p(gray[sl].astype(np.float32))-field[sl]
        out[sl] = np.clip(np.rint(np.expm1(np.log(236.)+1.15*detail)), 0, 255)
    return out


def run(image, name, geometry=False, maps=False):
    if name == "E5" and not maps:
        options = {"orientation": {"enabled": False},
                   "faint_ink": {"method": "guarded", "gain": GAIN}}
        overrides = s8.previous.combinations.overrides_for({}, geometry=geometry, extra=options)
        return s8.previous.preprocess_image(image, profile="manuscript", stage_overrides=overrides), None
    base = BASE.get(name, "E1" if name == "E4" else "B1")
    x = s8.run(image, base, geometry)
    if name in BASE:
        return x, None
    if name in ("E1", "E4", "E5"):
        return recover(x, guard=name == "E5", gain=GAIN, confidence_map=maps,
                       source=image if image.shape[:2] == x.shape else None)
    if name == "E6":
        return homomorphic(x), None
    return retinex(x, name == "E3"), None


def panel(path, case, outputs):
    row = dict(faint=3, mixed=1, marks=2, links=1, thin=1, thick=2,
               all=3, ink=3, paper=3, book=3).get(case, 0)
    left = 610 if case == "mixed" else 0
    tiles = []
    for name, im in outputs.items():
        crop = im[112*row:112*row+140, left:left+410]
        if crop.ndim == 2:
            crop = cv2.cvtColor(crop, cv2.COLOR_GRAY2BGR)
        tile = cv2.resize(crop, None, fx=2, fy=2, interpolation=cv2.INTER_NEAREST)
        tile = cv2.copyMakeBorder(tile, 40, 0, 0, 3, cv2.BORDER_CONSTANT, value=(53, 44, 21))
        cv2.putText(tile, name, (15, 28), cv2.FONT_HERSHEY_SIMPLEX, .8, (255, 255, 255), 2)
        tiles.append(tile)
    sheet = np.vstack([np.hstack(tiles[i:i+3]) for i in range(0, 15, 3)])
    if not cv2.imwrite(str(path / (case+".png")), sheet):
        raise OSError(case)


def quality(split):
    if split not in ("development", "validation"):
        raise ValueError(split)
    folder = OUT/split
    folder.mkdir(exist_ok=True)
    rows, curves = [], []
    for spec in specs():
        if spec["split"] != split:
            continue
        image, _, truth = page(spec)
        case = spec["case"]
        outputs, maps = {}, {}
        for name in NAMES:
            output, confidence = run(image, name, maps=name in ("E1", "E5"))
            if name == "E5" and not np.array_equal(output, run(image, name)[0]):
                raise RuntimeError("confidence visualization differs from pipeline")
            outputs[name] = output
            if confidence is not None:
                maps[name+" confidence"] = confidence
            meta = dict(case=case, source=spec["source"], method=name)
            scores = measure(output, truth, np.eye(3))
            signal, thresholds = signal_metrics(output, truth, np.eye(3))
            if name == "B0":
                raw = signal.copy()
            for k in ("dots_signal", "marks_signal", "bleed_signal", "faint_signal"):
                signal[k+"_delta"] = None if raw[k] is None else signal[k]-raw[k]
            rows.append({**meta, **scores, **signal})
            curves.extend({**meta, **v} for v in thresholds)
        panel(folder, case, {**outputs, **maps})
        print(case, flush=True)
    s8.table(folder/"scenarios.csv", rows)
    s8.table(folder/"curves.csv", curves)
    means = []
    for name in NAMES:
        row = dict(method=name)
        for key in list(rows[0])[3:]:
            vals = [r[key] for r in rows if r["method"] == name and r[key] is not None]
            row[key] = float(np.mean(vals)) if vals else None
            row[key+"_n"] = len(vals)
        means.append(row)
    s8.table(folder/"summary.csv", means)


def worker(path, name):
    image = cv2.imread(path)
    samples = []
    for state in ("cold", "warm"):
        _, before = s8.previous._peak_mb()
        start = time.perf_counter()
        result, _ = run(image, name, geometry=True)
        elapsed = time.perf_counter()-start
        peak, after = s8.previous._peak_mb()
        samples.append(dict(state=state, seconds=elapsed, before=before, after=after,
                            delta=after-before, process_peak=peak))
        del result
    print(json.dumps(samples))


def performance(repeats):
    rows = []
    for scale in (1, 2, 3):
        image = s8.previous.evaluation_set.evaluation_page(3, scale)[0]
        path = OUT / f"perf_{scale}.png"
        if not cv2.imwrite(str(path), image):
            raise OSError(path)
        for i in range(repeats):
            for name in NAMES[i % len(NAMES):]+NAMES[:i % len(NAMES)]:
                cmd = [sys.executable, __file__, "--worker", str(path), name]
                line = subprocess.check_output(cmd, text=True).splitlines()[-1]
                for sample in json.loads(line):
                    rows.append(dict(scale=scale, pixels=int(np.prod(image.shape[:2])),
                                     method=name, repeat=i, **sample))
                s8.table(OUT / "samples.csv", rows)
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
    s8.table(OUT / "performance.csv", report)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--worker", nargs=2)
    parser.add_argument("--only", choices=("development", "validation", "performance"),
                        default="development")
    parser.add_argument("--repeats", type=int, default=5)
    args = parser.parse_args()
    OUT.mkdir(exist_ok=True, parents=True)
    if args.worker:
        worker(*args.worker)
    else:
        (OUT / (args.only+".json")).write_text(json.dumps(dict(
            cv2=cv2.__version__, numpy=np.__version__, sigmas=SIGMAS, gain=GAIN,
            methods=NAMES), indent=2), encoding="utf8")
        if args.only == "performance":
            if args.repeats < 2:
                parser.error("repeat at least twice")
            performance(args.repeats)
        else:
            quality(args.only)
