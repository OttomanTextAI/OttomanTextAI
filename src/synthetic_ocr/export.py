"""
Write rendered lines as OCR ground truth, in two equivalent formats:

  page PNG + ALTO 4 XML   one TextLine per line with box, polygon, BASELINE
                          and one String whose CONTENT is the whole line
  line PNG + .gt.txt      the same pixels, cut out of the page at the ALTO box

Text is stored exactly as given: logical order, no Unicode normalisation, no
letter mapping, nothing removed. render_raw() refuses a line if the renderer
would have changed its text.

Coordinates are integer page pixels. A box covers the pixels
x .. x+width-1, y .. y+height-1. Baselines run left to right in the image,
also for RTL text: Kraken rotates a line by the direction of its baseline, so
a right-to-left baseline would turn the line upside down. The reading
direction is given by BASEDIRECTION="rtl".
"""

from __future__ import annotations

import unicodedata
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field

import numpy as np

from .config import NormalizationConfig, RenderConfig
from .errors import RenderError
from .render import LineRenderer, RenderResult

ALTO_NS = "http://www.loc.gov/standards/alto/ns-v4#"
XSI_NS = "http://www.w3.org/2001/XMLSchema-instance"
ALTO_SCHEMA = "http://www.loc.gov/standards/alto/v4/alto-4-4.xsd"


@dataclass(frozen=True)
class PageLine:
    id: str
    text: str
    box: tuple        # (x, y, width, height)
    baseline: tuple   # ((x0, y), (x1, y)), left to right

    @property
    def polygon(self) -> list:
        """Corner pixels of the box, clockwise from the top left."""
        x, y, width, height = self.box
        right, bottom = x + width - 1, y + height - 1
        return [(x, y), (right, y), (right, bottom), (x, bottom)]


@dataclass
class Page:
    image: np.ndarray
    lines: list = field(default_factory=list)

    @property
    def width(self) -> int:
        return int(self.image.shape[1])

    @property
    def height(self) -> int:
        return int(self.image.shape[0])

    def crop(self, line: PageLine) -> np.ndarray:
        x, y, width, height = line.box
        return self.image[y:y + height, x:x + width]


def check_raw_text(text: str) -> None:
    """Refuse text that a one-line ground-truth file or XML attribute cannot hold unchanged."""
    if not text.strip():
        raise RenderError("empty_text", "nothing to render")
    bad = [i for i, ch in enumerate(text) if unicodedata.category(ch) in ("Cc", "Cs", "Zl", "Zp")]
    if bad:
        raise RenderError("control_character", "line breaks, tabs and control characters are not allowed",
                          positions=bad)


def render_raw(text: str, font, render: RenderConfig | None = None, **options) -> RenderResult:
    """Render text without any normalisation; result.text is text itself."""
    check_raw_text(text)
    result = LineRenderer(render, NormalizationConfig(strip=False)).render(text, font, **options)
    if result.text != text:
        raise RenderError("text_changed", "the renderer changed the text")
    return result


def compose_page(results: list, *, ids: list | None = None, margin: int = 120, line_gap: int = 36,
                 ink_pad: int = 6) -> Page:
    """
    Stack rendered lines on one page, right-aligned, in the given order.

    Each line's box is its ink box grown by ink_pad on every side (and always
    contains the baseline). Boxes are line_gap pixels apart, so they never overlap.
    """
    if not results:
        raise ValueError("no lines")
    if min(margin, line_gap, ink_pad) < 0:
        raise ValueError("margin, line_gap and ink_pad must be >= 0")
    if len({result.background for result in results}) != 1:
        raise ValueError("all lines need the same background")
    ids = ids or [f"line_{i:03d}" for i in range(1, len(results) + 1)]
    if len(ids) != len(results) or len(set(ids)) != len(ids):
        raise ValueError("need one unique id per line")

    cuts = []
    for result in results:
        x0, y0, x1, y1 = result.ink_bbox
        cuts.append((x0, min(y0, result.baseline_y), x1, max(y1, result.baseline_y + 1)))

    width = max(x1 - x0 for x0, _, x1, _ in cuts) + 2 * (ink_pad + margin)
    height = sum(y1 - y0 + 2 * ink_pad for _, y0, _, y1 in cuts) + line_gap * (len(cuts) - 1) + 2 * margin
    image = np.full((height, width), results[0].background, dtype=np.uint8)

    lines = []
    y = margin
    for line_id, result, (x0, y0, x1, y1) in zip(ids, results, cuts):
        box = (width - margin - (x1 - x0 + 2 * ink_pad), y, x1 - x0 + 2 * ink_pad, y1 - y0 + 2 * ink_pad)
        left, top = box[0] + ink_pad, box[1] + ink_pad
        image[top:top + y1 - y0, left:left + x1 - x0] = result.image[y0:y1, x0:x1]
        baseline_y = top + result.baseline_y - y0
        lines.append(PageLine(line_id, result.text, box, ((left, baseline_y), (left + x1 - x0 - 1, baseline_y))))
        y += box[3] + line_gap
    return Page(image, lines)


def _points(points) -> str:
    return " ".join(f"{int(x)} {int(y)}" for x, y in points)


def alto_xml(page: Page, image_name: str, *, page_id: str = "page_001", language: str = "ota") -> bytes:
    """ALTO 4.4 document (UTF-8, no BOM) describing page; image_name is relative to the XML file."""
    ET.register_namespace("", ALTO_NS)
    ET.register_namespace("xsi", XSI_NS)

    def add(parent, tag, **attributes):
        return ET.SubElement(parent, f"{{{ALTO_NS}}}{tag}", {k: str(v) for k, v in attributes.items()})

    def position(x, y, width, height):
        return {"HPOS": x, "VPOS": y, "WIDTH": width, "HEIGHT": height}

    root = ET.Element(f"{{{ALTO_NS}}}alto", {f"{{{XSI_NS}}}schemaLocation": f"{ALTO_NS} {ALTO_SCHEMA}"})
    description = add(root, "Description")
    add(description, "MeasurementUnit").text = "pixel"
    add(add(description, "sourceImageInformation"), "fileName").text = image_name

    page_element = add(add(root, "Layout"), "Page", ID=page_id, PHYSICAL_IMG_NR=1,
                       WIDTH=page.width, HEIGHT=page.height, LANG=language)
    space = add(page_element, "PrintSpace", **position(0, 0, page.width, page.height))
    x0 = min(line.box[0] for line in page.lines)
    y0 = min(line.box[1] for line in page.lines)
    x1 = max(line.box[0] + line.box[2] for line in page.lines)
    y1 = max(line.box[1] + line.box[3] for line in page.lines)
    block = add(space, "TextBlock", ID="block_001", **position(x0, y0, x1 - x0, y1 - y0), LANG=language)
    for line in page.lines:
        element = add(block, "TextLine", ID=line.id, **position(*line.box), BASELINE=_points(line.baseline),
                      LANG=language, BASEDIRECTION="rtl")
        add(add(element, "Shape"), "Polygon", POINTS=_points(line.polygon))
        add(element, "String", ID=f"{line.id}_string", **position(*line.box), CONTENT=line.text)
    ET.indent(root)
    return ET.tostring(root, encoding="UTF-8", xml_declaration=True) + b"\n"


def gt_txt(text: str) -> bytes:
    """Content of a .gt.txt file: the text in UTF-8, no BOM, no trailing newline."""
    return text.encode("utf-8")
