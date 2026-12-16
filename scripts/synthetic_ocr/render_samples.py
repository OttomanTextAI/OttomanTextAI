"""
Render a few fixed test lines to check the synthetic OCR rendering setup.

Not a training data generator: the lines below only exercise joining,
lam-alef, Ottoman letters, digits, punctuation and mixed-direction text.

    python scripts/synthetic_ocr/render_samples.py --font C:/Windows/Fonts/arial.ttf
    python scripts/synthetic_ocr/render_samples.py --config configs/synthetic_ocr.yaml

Writes to data/processed/synthetic_ocr/samples/ (ignored by git):
  NNN.png         one image per accepted line and sample index
  samples.jsonl   text, font, parameters, warnings per image
  rejected.jsonl  lines that failed a check, with the error code
  preview.png     all accepted images stacked
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from src.synthetic_ocr import FontSpec, LineSampler, RenderError, load_config  # noqa: E402
from src.synthetic_ocr.config import SyntheticOCRConfig  # noqa: E402

TEST_LINES = [
    ("joining", "\u062f\u0648\u0644\u062a \u0639\u0644\u06cc\u0647"),                     # دولت علیه
    ("lam_alef", "\u0644\u0627 \u0627\u0644\u0644\u0647 \u0627\u0644\u0627"),              # لا الله الا
    ("ottoman_letters", "\u067e \u0686 \u0698 \u06af \u06ad \u06cb \u06a9"),               # پ چ ژ گ ڭ ۋ ک
    ("hamza", "\u0622 \u0623 \u0625 \u0624 \u0626 \u0621 \u0629"),                         # آ أ إ ؤ ئ ء ة
    ("arabic_indic_digits", "\u0633\u0646\u0647 \u0661\u0663\u0663\u0666"),                # سنه ١٣٣٦
    ("extended_digits", "\u0633\u0646\u0647 \u06f1\u06f3\u06f3\u06f6"),                    # سنه ۱۳۳۶
    ("ascii_digits_mixed", "Osman 1876 \u0633\u0646\u0647\u200c\u0633\u0646\u062f\u0647"),  # Osman 1876 سنه‌سنده
    ("punctuation", "(\u0645\u062b\u0627\u0644)\u060c \u0646\u0647\u061f"),                # (مثال)، نه؟
    ("harakat", "\u0628\u0650\u0633\u0652\u0645\u0650 \u0627\u0644\u0644\u0651\u064e\u0647\u0650"),  # بِسْمِ اللَّهِ
    ("zwnj", "\u0628\u0648\u200c\u06a9\u062a\u0627\u0628"),                                # بو‌کتاب
]


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--config", type=Path, default=ROOT / "configs" / "synthetic_ocr.yaml")
    parser.add_argument("--font", action="append", default=[], help="font file; overrides config fonts")
    parser.add_argument("--out", type=Path, default=ROOT / "data" / "processed" / "synthetic_ocr" / "samples")
    parser.add_argument("--seed", type=int, default=None)
    parser.add_argument("--variants", type=int, default=1, help="sample indices per line")
    return parser.parse_args(argv)


def stack_preview(images, gap=6, background=255):
    width = max(image.shape[1] for image in images)
    height = sum(image.shape[0] for image in images) + gap * (len(images) - 1)
    canvas = np.full((height, width), background, dtype=np.uint8)
    y = 0
    for image in images:
        # Right-aligned, like RTL text.
        canvas[y:y + image.shape[0], width - image.shape[1]:] = image
        y += image.shape[0] + gap
    return canvas


def main(argv=None) -> int:
    args = parse_args(argv)
    config = load_config(args.config) if args.config and args.config.is_file() else SyntheticOCRConfig()
    if args.font:
        config.fonts = [FontSpec(path=path) for path in args.font]
    if args.seed is not None:
        config.seed = args.seed
    if not config.fonts:
        print("No fonts: pass --font PATH or list fonts in the config.", file=sys.stderr)
        return 2

    sampler = LineSampler(config)
    args.out.mkdir(parents=True, exist_ok=True)

    accepted, rejected, images = [], [], []
    index = 0
    for label, text in TEST_LINES:
        for _ in range(args.variants):
            try:
                result = sampler.render(text, index)
            except RenderError as error:
                rejected.append({"index": index, "label": label, "text": text,
                                 "font": sampler.params(index).font_name,
                                 "code": error.code, "error": str(error)})
            else:
                name = f"{index:03d}.png"
                result.save_png(args.out / name)
                images.append(result.image)
                accepted.append({"file": name, "label": label, **result.metadata()})
            index += 1

    with open(args.out / "samples.jsonl", "w", encoding="utf-8") as handle:
        for row in accepted:
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")
    with open(args.out / "rejected.jsonl", "w", encoding="utf-8") as handle:
        for row in rejected:
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")
    if images:
        from PIL import Image

        Image.fromarray(stack_preview(images)).save(args.out / "preview.png")

    print(f"{len(accepted)} rendered, {len(rejected)} rejected -> {args.out}")
    for row in rejected:
        print(f"  rejected #{row['index']} {row['label']} ({row['font']}): {row['code']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
