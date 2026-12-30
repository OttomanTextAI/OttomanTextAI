"""Optional Kraken adapter. No Kraken import or model loading during preflight."""
import importlib.util
from pathlib import Path
from tempfile import TemporaryDirectory
from xml.etree import ElementTree as ET

import numpy as np

from .evaluate_ocr import read_image
from .v5_manifest import alto_lines, require


class Unsupported(ValueError):
    pass


def prepare(path, pipeline):
    """Return pixels, actual warp (if any), and a geometry decision."""
    from src.image_enhancement import preprocess
    from src.image_enhancement.dewarp import estimate

    if pipeline["kind"] == "raw":
        return None, None, "identity"
    pixels = read_image(path)
    overrides = pipeline.get("stage_overrides", {}).copy()
    if pipeline["profile"] != "manuscript" or any(
        overrides.get(stage, {}).get("enabled") is not False
        for stage in ("orientation", "deskew", "perspective", "upscale", "text_region_crop")
    ):
        return preprocess.preprocess_image(pixels, profile=pipeline["profile"],
                                           stage_overrides=overrides or None), None, "unmapped"
    options = overrides.pop("dewarp", {})
    field, decision = None, "identity"
    if options.get("method") == "guarded" and options.get("enabled", True):
        result = estimate(pixels, min_confidence=options["min_confidence"])
        decision = result.reason
        if decision == "applied":
            field = result
            pixels = field.apply(pixels)
    overrides["dewarp"] = {"enabled": False}
    output = preprocess.preprocess_image(pixels, profile="manuscript", stage_overrides=overrides)
    require(output.shape[:2] == pixels.shape[:2], "untracked resize")
    return output, field, decision


def mapped_boxes(lines, field, *, fixed=True):
    """Map pixel centres along both complete edges of each half-open rectangle."""
    result = []
    for line in lines:
        x, y, r, b = line["box"]
        if field is not None:
            xs = np.arange(x, r)
            edges = np.column_stack((np.tile(xs, 2), np.repeat([y, b-1], len(xs))))
            ys = field.points(edges, forward=True)[:, 1]
            y, b = int(np.floor(ys.min())), int(np.ceil(ys.max())) + 1
            if not 0 <= y < b <= field.shape[0]:
                raise Unsupported("line outside mapped canvas")
            if fixed:
                for previous in result:
                    left, top, right, bottom = previous["box"]
                    if max(x, left) < min(r, right) and max(y, top) < min(b, bottom):
                        raise Unsupported(f"overlapping mapped boxes: {previous['id']}, {line['id']}")
        result.append(dict(id=line["id"], box=[x, y, r, b]))
    return result


class KrakenEngine:
    def __init__(self, cfg, experiment):
        from kraken.lib import models, vgsl
        self.reader = models.load_any(cfg["reader"])
        if experiment == "B":
            self.segmenter = vgsl.TorchVGSLModel.load_model(cfg["segmenter"])
            spec = importlib.util.spec_from_file_location("v5_cleaner", cfg["cleaner"])
            self.cleaner = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(self.cleaner)

    def segment(self, image, leaves):
        from kraken import blla
        from kraken.serialization import serialize
        bounds = blla.segment(image, text_direction="horizontal-rl", model=self.segmenter,
                              raise_on_error=True)
        if not bounds.lines:
            return [], 0
        bounds.imagename = "page.png"
        with TemporaryDirectory() as folder:
            xml, png = Path(folder)/"page.xml", Path(folder)/"page.png"
            image.save(png)
            payload = serialize(bounds, image_size=image.size, template="alto")
            root = ET.fromstring(payload)
            require(len(root.findall(".//{*}TextLine")) == len(bounds.lines), "ALTO line count mismatch")
            xml.write_text(payload, encoding="utf8")
            settings = dict(self.cleaner.AYARLAR, cift_sayfa_sira="sag_once")
            tree, info = self.cleaner.sayfa_duzelt(xml, png, settings)
            require(info["cift_sayfa"] == (leaves == 2), "cleaner/manifest leaf mismatch")
            if leaves == 2:
                blocks = info["blok_adlari"]
                require(blocks == sorted(blocks, key=lambda b: b.startswith("sol")), "leaf order")
            lines = alto_lines(tree.getroot())
            require(len(lines) == info["yeni"], "invalid cleaned ALTO")
            require(len({r["id"] for r in lines}) == len(lines), "duplicate cleaned line ID")
            require(len({(tuple(r["baseline"]), tuple(r["boundary"])) for r in lines}) == len(lines),
                    "duplicate cleaned line geometry")
            return lines, len(bounds.lines)

    def predict(self, image, lines, experiment):
        from kraken.containers import BBoxLine, BaselineLine, Segmentation
        from kraken.rpred import rpred
        if not lines:
            return []
        if experiment == "A":
            regions = [BBoxLine(id=r["id"], bbox=tuple(r["box"]), text_direction="horizontal-rl")
                       for r in lines]
        else:
            regions = [BaselineLine(id=r["id"], baseline=r["baseline"], boundary=r["boundary"])
                       for r in lines]
        bounds = Segmentation(type="bbox" if experiment == "A" else "baselines",
                              imagename="page.png", text_direction="horizontal-rl",
                              script_detection=False, lines=regions)
        records = list(rpred(self.reader, image, bounds, bidi_reordering="R"))
        require([r.id for r in records] == [r["id"] for r in lines], "recognition ID/order mismatch")
        return [r.prediction for r in records]
