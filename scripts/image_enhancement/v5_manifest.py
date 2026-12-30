"""Checked, page-based inputs for paired evaluation."""
import json
from xml.etree import ElementTree as ET

import cv2
import numpy as np
from PIL import Image

from .evaluate_ocr import read_image, sha256_file


def require(ok, message):
    if not ok:
        raise ValueError(message)


def alto_lines(root):
    rows = []
    for node in root.findall(".//{*}TextLine"):
        if node.get("DISABLED") == "true":
            continue
        values = [float(node.attrib[k]) for k in ("HPOS", "VPOS", "WIDTH", "HEIGHT")]
        require(all(n.is_integer() for n in values), "ALTO requires integer pixel boxes")
        x, y, w, h = map(int, values)
        row = dict(id=node.attrib["ID"], box=[x, y, x+w, y+h])
        polygon = node.find("./{*}Shape/{*}Polygon")
        for name, points in (("baseline", node.get("BASELINE")),
                             ("boundary", polygon.get("POINTS") if polygon is not None else None)):
            if points:
                nums = [round(float(s)) for s in points.replace(",", " ").split()]
                require(len(nums) % 2 == 0, "invalid ALTO points")
                row[name] = list(zip(nums[::2], nums[1::2]))
        rows.append(row)
    return rows


def checked_lines(path, shape):
    h, w = shape[:2]
    if path.suffix.lower() == ".xml":
        root = ET.parse(path).getroot()
        pages = root.findall(".//{*}Page")
        require(len(pages) == 1 and (int(pages[0].get("WIDTH")), int(pages[0].get("HEIGHT"))) == (w, h),
                "ALTO page dimensions")
        rows = alto_lines(root)
    else:
        rows = json.loads(path.read_text(encoding="utf8"))
    seen = set()
    require(isinstance(rows, list) and rows, "empty annotations")
    for row in rows:
        key = row["id"]
        require(isinstance(key, str) and key.strip() and key not in seen, "duplicate/empty line id")
        seen.add(key)
        x, y, r, b = row["box"]
        require(all(type(i) is int for i in row["box"]) and 0 <= x < r <= w and 0 <= y < b <= h,
                f"invalid box {key}")
        for attr in ("boundary", "baseline"):
            if attr in row:
                pts = np.asarray(row[attr], dtype=float)
                require(pts.ndim == 2 and pts.shape[1] == 2 and len(pts) >= (3 if attr == "boundary" else 2)
                        and (pts >= 0).all() and (pts <= [w, h]).all(), f"invalid {attr}")
                if attr == "boundary":
                    require(cv2.contourArea(pts.astype(np.float32)) > 0, "degenerate polygon")
    return rows


def load_pages(path, split, experiment):
    require(split in ("development", "validation", "test"), "non-evaluation split")
    seen, images, groups, pages = set(), {}, {}, []
    for item in json.loads(path.read_text(encoding="utf8")):
        doc, page, part = item["document"], item["page"], item["split"]
        require(all(isinstance(k, str) and k.strip() for k in (doc, page, item["source"])), "empty id")
        require((doc, page) not in seen, "duplicate page")
        seen.add((doc, page))
        require(part in ("train", "development", "validation", "test"), "unknown split")
        require(item["kind"] in ("manuscript", "printed") and type(item["leaves"]) is int
                and item["leaves"] in (1, 2), "page type")
        require(isinstance(item.get("degradations", []), list) and
                all(isinstance(d, str) for d in item.get("degradations", [])), "degradations")
        for key in ("document", "source"):
            require(groups.setdefault((key, item[key]), part) == part, f"split leakage: {key}")
        paths = {}
        for key in ("image", "reference", "lines"):
            if key == "lines" and not item.get(key):
                continue
            file = path.parent / item[key]
            digest = sha256_file(file)
            require(digest == item["sha256"][key], f"SHA-256 mismatch: {file}")
            if key == "image":
                require(images.setdefault(digest, part) == part, "identical image across splits")
            paths[key] = file
        # Check the entire split inventory, but do not read locked transcripts for scoring.
        if part != split:
            continue
        with paths["reference"].open(encoding="utf8", newline="") as stream:
            ref = stream.read()
        require(ref.strip(), "empty reference")
        with Image.open(paths["image"]) as original:
            require(original.getexif().get(274, 1) == 1 and original.mode in ("RGB", "L")
                    and getattr(original, "n_frames", 1) == 1, "ambiguous orientation, mode or frame")
        shape = read_image(paths["image"]).shape
        lines = checked_lines(paths["lines"], shape) if "lines" in paths else []
        if experiment == "A":
            require(lines and len(lines) == len(ref.splitlines()) and all(t.strip() for t in ref.splitlines()),
                    "A requires ordered boxes and one transcript per line")
        pages.append(dict(document=doc, page=page, image=paths["image"], leaves=item["leaves"],
                          reference=ref, lines=lines, metadata=item))
    require(pages, "empty evaluation split")
    return sorted(pages, key=lambda p: (p["document"], p["page"]))
