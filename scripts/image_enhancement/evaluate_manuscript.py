"""Synthetic stage 7 audit. No locked scoring or training path."""
import argparse
import json
from pathlib import Path
import subprocess
import sys
import time

import cv2
import numpy as np

import evaluate_pipeline as previous
from image_enhancement_manuscript import export, page, specs, digest
from image_enhancement_ink_metrics import measure, grey

OUT = previous.ROOT / "data/processed/image_enhancement/stage7"
METHODS = {
    "raw": ("raw", {}),
    "manuscript": ("manuscript", {}),
    "auto_legacy": ("auto", {}),
    "lab": ("manuscript", {"stain": "lab"}),
    "stretch": ("manuscript", {"contrast": "stretch"}),
}


def run(image, name, geometry=False):
    profile, options = METHODS[name]
    if profile == "raw":
        return image
    extra = {"orientation": {"enabled": False}}
    if profile == "auto":
        extra["auto_selection"] = {"method": "legacy"}
    overrides = previous.combinations.overrides_for(options, geometry=geometry, extra=extra)
    return previous.preprocess_image(image, profile=profile, stage_overrides=overrides)


def save(name, data):
    (OUT / name).write_text(json.dumps(data, indent=2, allow_nan=False), encoding="utf8")


def worker(path, name):
    image = cv2.imread(path)
    run(np.full((64, 64, 3), 230, np.uint8), "manuscript", True)
    _, before = previous._peak_mb()
    start = time.perf_counter()
    result = run(image, name, True)
    elapsed = time.perf_counter() - start
    peak, _ = previous._peak_mb()
    print(json.dumps(dict(seconds=elapsed, peak_mib=peak, before_mib=before,
                          output_shape=result.shape)))


def performance():
    rows = []
    for scale in (1, 2, 3):
        image, _, _ = previous.evaluation_set.evaluation_page(3, scale)
        path = OUT / f"performance_{scale}.png"
        if not cv2.imwrite(str(path), image):
            raise OSError(path)
        for name in METHODS:
            line = subprocess.check_output([sys.executable, __file__, "--worker", str(path), name],
                                           text=True).splitlines()[-1]
            rows.append(dict(method=name, pixels=int(np.prod(image.shape[:2])), **json.loads(line)))
            save("performance.json", rows)
            print(name, scale, line, flush=True)


def panel(outputs, path):
    tiles = []
    for name, image in outputs.items():
        tile = image if image.ndim == 3 else cv2.cvtColor(image, cv2.COLOR_GRAY2BGR)
        tile = cv2.copyMakeBorder(tile, 43, 0, 0, 0, cv2.BORDER_CONSTANT, value=(45, 39, 24))
        cv2.putText(tile, name, (12, 30), cv2.FONT_HERSHEY_SIMPLEX, .8, (255, 255, 255), 2)
        tiles.append(tile)
    sheet = np.vstack([np.hstack(tiles[i:i+2]) for i in range(0, len(tiles), 2)])
    if not cv2.imwrite(str(path), sheet):
        raise OSError(path)


def evaluate():
    rows = []
    for spec in specs():
        if spec["split"] != "validation":
            continue
        image, clean, truth = page(spec)
        outputs = {"clean synthetic": clean}
        for name in METHODS:
            output = run(image, name)
            outputs[name] = output
            row = measure(output, truth, np.eye(3))
            rows.append(dict(source=spec["source"], case=spec["case"], method=name, **row))
        panel(outputs, OUT / ("compare_" + spec["case"] + ".png"))
        print(spec["case"], flush=True)
    save("pages.json", rows)
    summary = {}
    for name in METHODS:
        group = [row for row in rows if row["method"] == name]
        summary[name] = {}
        for key in group[0].keys() - {"source", "method", "case"}:
            values = [row[key] for row in group if row[key] is not None]
            summary[name][key] = dict(mean=float(np.mean(values)) if values else None, n=len(values))
    save("summary.json", summary)


def regression():
    rows = {}
    for name in ("manuscript", "stretch"):
        profile, options = METHODS[name]
        rows[name] = previous.combinations.evaluation_summary(profile, options)
        rows[name + "_manuscript_only"] = previous.combinations.evaluation_summary(
            profile, options, kind="manuscript")
    save("regression.json", rows)


def arabic():
    """Optional visual probe with three explicitly joined Arabic glyph sequences."""
    from PIL import Image, ImageDraw, ImageFont
    path = previous.ROOT / "data/raw/fonts/amiri/Amiri-Regular.ttf"
    face = ImageFont.truetype(str(path), 85, layout_engine=ImageFont.Layout.BASIC)
    canvas = Image.new("L", (1120, 360), 242)
    # Display order, final meem, medial lam, then initial ain / hah / qaf.
    for i, first in enumerate(("\ufecb", "\ufea3", "\ufed7")):
        for j, tone in enumerate((35, 130, 207)):
            ImageDraw.Draw(canvas).text((100+365*i, 90+118*j), "\ufee2\ufee0"+first,
                                        font=face, fill=tone, anchor="ls")
    clean = cv2.cvtColor(np.array(canvas), cv2.COLOR_GRAY2BGR)
    image = cv2.GaussianBlur(clean, (5, 5), 1)
    panel({"clean synthetic Amiri": clean, **{n: run(image, n) for n in METHODS}},
          OUT / "compare_amiri.png")
    masks = dict(clean=clean, image=image, ink=(grey(clean) < 242).astype(np.uint8)*255)
    masks["faint"] = masks["ink"].copy()
    masks["faint"][:236] = 0
    files = {}
    for key, array in masks.items():
        target = OUT / f"amiri_{key}.png"
        if not cv2.imwrite(str(target), array):
            raise OSError(target)
        files[key] = dict(path=target.name, sha256=digest(target))
    save("amiri.json", dict(source="synthetic-amiri-visual", split="development",
                            font_sha256=digest(path), sigma=1, tones=[35, 130, 207],
                            files=files))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--worker", nargs=2)
    parser.add_argument("--only", choices=["performance", "quality", "arabic", "export", "regression"])
    args = parser.parse_args()
    OUT.mkdir(exist_ok=True, parents=True)
    if args.worker:
        worker(*args.worker)
    else:
        save("versions_" + (args.only or "suite") + ".json",
             dict(python=sys.version, opencv=cv2.__version__, numpy=np.__version__))
        for key, action in (("export", lambda: export(OUT)), ("quality", evaluate),
                            ("regression", regression), ("performance", performance), ("arabic", arabic)):
            if args.only == key or (not args.only and key != "arabic"):
                action()
