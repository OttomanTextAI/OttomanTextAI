"""
Check exported ground truth by reading the files back from disk.

Nothing here uses values from the renderer: geometry is compared with the ink
found in the PNG, text with the original source lines. Every function returns
a list of problems; an empty list means the check passed.
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from pathlib import Path

import numpy as np
from PIL import Image

from .export import ALTO_NS

NS = {"a": ALTO_NS}
BOM = b"\xef\xbb\xbf"


def read_gray(path) -> np.ndarray:
    with Image.open(path) as image:
        return np.asarray(image.convert("L"))


def _numbers(text: str | None) -> list:
    values = [int(v) for v in (text or "").replace(",", " ").split()]
    return list(zip(values[::2], values[1::2])) if len(values) % 2 == 0 else []


def read_alto(path) -> dict:
    root = ET.fromstring(Path(path).read_bytes())
    page = root.find(".//a:Page", NS)
    lines = []
    for element in root.iterfind(".//a:TextLine", NS):
        polygon = element.find("a:Shape/a:Polygon", NS)
        lines.append({
            "id": element.get("ID"),
            "box": tuple(int(element.get(k)) for k in ("HPOS", "VPOS", "WIDTH", "HEIGHT")),
            "baseline": _numbers(element.get("BASELINE")),
            "polygon": _numbers(polygon.get("POINTS")) if polygon is not None else [],
            "strings": [string.get("CONTENT") for string in element.iterfind("a:String", NS)],
        })
    return {
        "tag": root.tag,
        "unit": root.findtext(".//a:MeasurementUnit", namespaces=NS),
        "image": root.findtext(".//a:fileName", namespaces=NS),
        "size": (int(page.get("WIDTH")), int(page.get("HEIGHT"))),
        "lines": lines,
    }


def check_utf8(path) -> list[str]:
    data = Path(path).read_bytes()
    name = Path(path).name
    if data.startswith(BOM):
        return [f"{name}: has a byte order mark"]
    try:
        data.decode("utf-8")
    except UnicodeDecodeError as error:
        return [f"{name}: not UTF-8 ({error})"]
    return []


def check_schema(xml_path, xsd_path, xlink_path) -> list[str]:
    """Validate against the official ALTO XSD, with a local copy of the xlink schema it imports (needs lxml)."""
    from lxml import etree

    schema_doc = etree.parse(str(xsd_path))
    for element in schema_doc.iterfind(".//{http://www.w3.org/2001/XMLSchema}import"):
        element.set("schemaLocation", Path(xlink_path).resolve().as_uri())
    schema = etree.XMLSchema(schema_doc)
    schema.validate(etree.parse(str(xml_path)))
    return [f"line {error.line}: {error.message}" for error in schema.error_log]


def check_alto(xml_path, texts: list, *, ink_pad: int, background: int = 255) -> list[str]:
    """Structure, text and geometry of an ALTO file against its PNG and the source lines."""
    xml_path = Path(xml_path)
    problems = check_utf8(xml_path)
    if problems:
        return problems
    data = read_alto(xml_path)
    if data["tag"] != f"{{{ALTO_NS}}}alto":
        problems.append(f"unexpected root element {data['tag']}")
    if data["unit"] != "pixel":
        problems.append(f"measurement unit is {data['unit']!r}")
    image_path = xml_path.parent / (data["image"] or "")
    if not data["image"] or not image_path.is_file():
        return problems + [f"image {data['image']!r} not found"]
    image = read_gray(image_path)
    height, width = image.shape
    if data["size"] != (width, height):
        problems.append(f"page size {data['size']} but the PNG is {(width, height)}")
    if len({line["id"] for line in data["lines"]}) != len(data["lines"]):
        problems.append("duplicate line ids")
    if [line["strings"] for line in data["lines"]] != [[text] for text in texts]:
        problems.append("String CONTENT differs from the source lines")

    ink = image < background
    covered = np.zeros_like(ink)
    for line in data["lines"]:
        name, (x, y, w, h) = line["id"], line["box"]
        if x < 0 or y < 0 or w <= 0 or h <= 0 or x + w > width or y + h > height:
            problems.append(f"{name}: box outside the page")
            continue
        if covered[y:y + h, x:x + w].any():
            problems.append(f"{name}: box overlaps another line")
        covered[y:y + h, x:x + w] = True

        ys, xs = np.nonzero(ink[y:y + h, x:x + w])
        if not len(xs):
            problems.append(f"{name}: no ink in the box")
            continue
        baseline = line["baseline"]
        if len(baseline) < 2 or any(a[0] >= b[0] for a, b in zip(baseline, baseline[1:])):
            problems.append(f"{name}: baseline must run left to right")
            continue
        base_y = baseline[0][1] - y
        # The box is the ink box (which includes the baseline) plus ink_pad.
        found = (xs.min(), min(ys.min(), base_y), w - 1 - xs.max(), h - 1 - max(ys.max(), base_y))
        if any(gap != ink_pad for gap in found):
            problems.append(f"{name}: gaps between box and ink are {tuple(map(int, found))}, expected {ink_pad}")
        if (baseline[0][0] - x, baseline[-1][0] - x) != (xs.min(), xs.max()):
            problems.append(f"{name}: baseline does not span the ink")
        if line["polygon"] != [(x, y), (x + w - 1, y), (x + w - 1, y + h - 1), (x, y + h - 1)]:
            problems.append(f"{name}: polygon does not match the box")
        offset = baseline_offset(image[y:y + h, x:x + w], base_y, background)
        if abs(offset) > max(2, 0.06 * h):
            problems.append(f"{name}: connecting strokes are {offset}px away from the baseline")
    if (ink & ~covered).any():
        problems.append("ink outside all line boxes")
    return problems


def baseline_offset(line_image: np.ndarray, baseline_y: int, background: int = 255) -> int:
    """
    Distance in rows from baseline_y to the bottom of the connecting stroke,
    estimated from the image alone: Arabic letters join along a horizontal
    stroke, so the rows just above the baseline carry the most ink. The bottom
    edge is the steepest drop in ink at or below the fullest row.
    """
    profile = (background - line_image.astype(np.float64)).sum(axis=1)
    peak = int(profile.argmax())
    drop = profile[peak:-1] - profile[peak + 1:]
    reach = max(3, len(profile) // 8)
    return peak + int(drop[:reach].argmax()) + 1 - baseline_y if len(drop) else peak - baseline_y


def check_line_pairs(directory, texts: dict) -> list[str]:
    """Every PNG has a .gt.txt and vice versa, and each file holds exactly its source line."""
    directory = Path(directory)
    problems = []
    images = {path.name[:-4] for path in directory.glob("*.png")}
    ground_truth = {path.name[:-7] for path in directory.glob("*.gt.txt")}
    if images != ground_truth:
        problems.append(f"unpaired files: {sorted(images ^ ground_truth)}")
    if images != set(texts):
        problems.append(f"files do not match the expected lines: {sorted(images ^ set(texts))}")
    for name in sorted(ground_truth & set(texts)):
        path = directory / f"{name}.gt.txt"
        problems += check_utf8(path)
        if path.read_bytes() != texts[name].encode("utf-8"):
            problems.append(f"{path.name}: differs from the source line")
    return problems


def check_same_pixels(xml_path, directory) -> list[str]:
    """Line PNGs are pixel-identical to the page at the ALTO boxes."""
    data = read_alto(xml_path)
    page = read_gray(Path(xml_path).parent / data["image"])
    problems = []
    for line in data["lines"]:
        x, y, w, h = line["box"]
        path = Path(directory) / f"{line['id']}.png"
        if not path.is_file() or not np.array_equal(read_gray(path), page[y:y + h, x:x + w]):
            problems.append(f"{line['id']}: line PNG differs from the page")
    return problems


def check_rtl(result) -> list[str]:
    """
    In every RTL run the glyphs, taken left to right, go backwards through the
    stored text; in LTR runs (digits) they go forwards. So the stored text is in
    logical order and the image in visual order.
    """
    runs = []
    for glyph in result.glyphs:
        if runs and runs[-1][0] == glyph.rtl:
            runs[-1][1].append(glyph.cluster)
        else:
            runs.append((glyph.rtl, [glyph.cluster]))
    problems = []
    for rtl, clusters in runs:
        if clusters != sorted(clusters, reverse=rtl):
            problems.append(f"glyph order is not {'right to left' if rtl else 'left to right'}")
    return problems
