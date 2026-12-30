"""
Side-by-side preview of rendered lines: original | low | medium augmentation.

Not a training data generator. Each row is one test line in one font; the
baseline (red) and line polygon (blue) from the metadata are drawn on top so
that geometric transforms can be checked by eye. By default every operation
is applied (probability 1) with the level's parameter ranges.

    python scripts/synthetic_ocr/augment_preview.py
    python scripts/synthetic_ocr/augment_preview.py --font path/to/font.ttf --seed 7

Writes to data/processed/synthetic_ocr/augment_preview/ (ignored by git):
  preview.png        the grid
  preview_plain.png  the same grid without overlays
  metadata.jsonl     metadata of every cell (operations and parameters)
  rejected.jsonl     cells that failed a render or augmentation check
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from src.synthetic_ocr import FontSpec, LineSampler, RenderError, load_config  # noqa: E402
from src.synthetic_ocr.augment import OPERATIONS, AugmentationConfig, Augmenter  # noqa: E402

LINES = [
    "دولت علیه عثمانیه",   # دولت علیه عثمانیه
    "لا الله الا پادشاه",  # لا الله الا پادشاه
    "سنه ١٣٣٦ گوزل چاملیجه",  # سنه ١٣٣٦ گوزل چاملیجه
    "بِسْمِ اللَّهِ",              # بِسْمِ اللَّهِ
]
COLUMNS = ("original", "low", "medium")


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--config", type=Path, default=ROOT / "configs" / "synthetic_ocr.yaml")
    parser.add_argument("--font", action="append", default=[], help="font file; overrides config fonts")
    parser.add_argument("--out", type=Path, default=ROOT / "data" / "processed" / "synthetic_ocr" / "augment_preview")
    parser.add_argument("--seed", type=int, default=None)
    parser.add_argument("--level-probabilities", action="store_true",
                        help="use the levels' own probabilities instead of applying every operation")
    return parser.parse_args(argv)


def overlay(gray, baseline, polygon):
    rgb = cv2.cvtColor(gray, cv2.COLOR_GRAY2RGB)
    pts = np.array([[round(x), round(y)] for x, y in polygon], np.int32)
    cv2.polylines(rgb, [pts], True, (40, 90, 230), 1)
    (x0, y0), (x1, y1) = baseline
    cv2.line(rgb, (round(x0), round(y0)), (round(x1), round(y1)), (220, 30, 30), 1)
    return rgb


def grid(rows, gap=8):
    widths = [max(row[c].shape[1] for row in rows) for c in range(len(COLUMNS))]
    heights = [max(cell.shape[0] for cell in row) for row in rows]
    canvas = np.full((sum(heights) + gap * (len(rows) + 1), sum(widths) + gap * (len(widths) + 1), 3), 200, np.uint8)
    y = gap
    for row, height in zip(rows, heights):
        x = gap
        for cell, width in zip(row, widths):
            canvas[y:y + cell.shape[0], x + width - cell.shape[1]:x + width] = cell  # right-aligned
            x += width + gap
        y += height + gap
    return canvas


def main(argv=None) -> int:
    args = parse_args(argv)
    config = load_config(args.config)
    if args.font:
        config.fonts = [FontSpec(path=path) for path in args.font]
    if args.seed is not None:
        config.seed = args.seed
    missing = [spec.path for spec in config.fonts if not Path(spec.path).is_file()]
    if not config.fonts or missing:
        print(f"Fonts missing {missing}: run scripts/synthetic_ocr/fetch_fonts.py or pass --font.", file=sys.stderr)
        return 2

    sampler = LineSampler(config)
    # Every operation at probability 1 so each column shows the level's full range.
    operations = {} if args.level_probabilities else {op: {"probability": 1.0} for op in OPERATIONS}
    augmenters = {level: Augmenter(AugmentationConfig(enabled=True, level=level, operations=operations),
                                   seed=config.seed)
                  for level in ("low", "medium")}
    args.out.mkdir(parents=True, exist_ok=True)
    rows, plain_rows, meta, rejected = [], [], [], []
    index = 0
    for font_index, spec in enumerate(sampler.fonts):
        for text in LINES:
            index += 1
            params = sampler.params(index)
            try:
                result = sampler.renderer.render(text, spec, size_px=params.size_px, padding=params.padding,
                                                 foreground=params.foreground, background=params.background)
            except RenderError as error:
                rejected.append({"font": spec.spec.name, "text": text, "stage": "render", "error": error.code})
                continue
            cells = [(result.image, result.baseline, result.polygon, result.metadata())]
            for level, augmenter in augmenters.items():
                try:
                    out = augmenter.augment(result, index)
                    cells.append((out.image, out.baseline, out.polygon, out.metadata()))
                except RenderError as error:
                    rejected.append({"font": spec.spec.name, "text": text, "stage": level, "error": error.code,
                                     "message": str(error)})
                    blank = np.full_like(result.image, 160)
                    cells.append((blank, result.baseline, result.polygon, None))
            rows.append([overlay(image, baseline, polygon) for image, baseline, polygon, _ in cells])
            plain_rows.append([cv2.cvtColor(image, cv2.COLOR_GRAY2RGB) for image, *_ in cells])
            for column, (*_, data) in zip(COLUMNS, cells):
                if data is not None:
                    meta.append({"index": index, "column": column, **data})

    if not rows:
        print("Nothing rendered.", file=sys.stderr)
        return 1
    from PIL import Image

    Image.fromarray(grid(rows)).save(args.out / "preview.png")
    Image.fromarray(grid(plain_rows)).save(args.out / "preview_plain.png")
    with open(args.out / "metadata.jsonl", "w", encoding="utf-8") as handle:
        for item in meta:
            item.pop("glyphs", None)
            handle.write(json.dumps(item, ensure_ascii=False) + "\n")
    with open(args.out / "rejected.jsonl", "w", encoding="utf-8") as handle:
        for item in rejected:
            handle.write(json.dumps(item, ensure_ascii=False) + "\n")
    print(f"{len(rows)} rows, {len(rejected)} rejected cells -> {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
