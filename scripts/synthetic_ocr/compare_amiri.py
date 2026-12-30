"""Compare raw yeh variants using the project renderer and local Amiri."""
import sys
from pathlib import Path

import numpy as np
from fontTools.ttLib import TTFont
from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from src.synthetic_ocr import LineRenderer, LoadedFont  # noqa: E402

FONT = ROOT / "data/raw/fonts/amiri/Amiri-Regular.ttf"
OUTPUT = ROOT / "data/processed/synthetic_ocr/amiri_yeh.png"
LETTERS = "\u06cc\u064a\u0649"
ROWS = [
    ("Tek başına", "", "_"),
    ("Başta", "yek", "_ک"),
    ("Ortada", "meyl", "م_ل"),
    ("Sonda", "Ali", "عل_"),
]


def main():
    renderer = LineRenderer()
    font = LoadedFont(str(FONT))
    with TTFont(FONT) as tt:
        version = tt["name"].getDebugName(5)
    print(version)
    sheet = Image.new("RGB", (1920, 1800), "#edf3f4")
    draw = ImageDraw.Draw(sheet)

    def label(x, y, text, size, color="#14324a"):
        face = ImageFont.truetype(str(FONT), size)
        draw.text((x, y), text, font=face, anchor="mm", fill=color)

    draw.rectangle((0, 0, 1920, 155), fill="#14324a")
    label(490, 70, "Osmanlıca  /  Ye biçimleri", 72, "white")
    label(1440, 75, f"Amiri Regular  •  {version}  •  HarfBuzz", 40, "white")
    for col, ch in enumerate(LETTERS):
        label(600 + col * 520, 210, f"U+{ord(ch):04X}", 58)
    for row, (position, word, template) in enumerate(ROWS):
        y = 265 + row * 380
        label(165, y + 145, position, 54)
        label(165, y + 221, word, 47, "#167166")
        for col, ch in enumerate(LETTERS):
            x = 600 + col * 520
            result = renderer.render(template.replace("_", ch), font, size_px=180)
            gid, = [g.glyph_id for g in result.glyphs if g.cluster == template.index("_")]
            if col == 0:
                reference = result
            print(position, f"U+{ord(ch):04X}", gid,
                  "same as U+06CC:", np.array_equal(reference.image, result.image))
            draw.rounded_rectangle((x-251, y, x+251, y+362), 18, fill="white")
            ink = Image.fromarray(result.image).crop(result.ink_bbox)
            sheet.paste(ink, (x - ink.width // 2, y + 142 - ink.height // 2))
            label(x, y + 308, f"Glif ID  {gid}", 40, "#167166")
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(OUTPUT)
    print(OUTPUT)


if __name__ == "__main__":
    main()
