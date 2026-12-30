"""Run with python -m scripts.image_enhancement.evaluate_ocr_v5."""
import argparse
from datetime import datetime, timezone
import importlib.metadata
import json
import logging
from pathlib import Path
import platform
from threading import Thread, Event
from time import perf_counter

import cv2
from PIL import Image

from . import evaluate_ocr as base
from .v5_manifest import load_pages, require
from .v5_engine import KrakenEngine, Unsupported, mapped_boxes, prepare
from .v5_metrics import normalizer, score, segmentation, compare, pool
from .v5_report import write_report


class KrakenWarnings(logging.Handler):
    """Preserve diagnostics even when Kraken returns an empty record."""
    def __init__(self):
        super().__init__(logging.WARNING)
        self.messages = []

    def emit(self, record):
        self.messages.append(record.getMessage())


class Peak:
    """Sample process RSS including cached weights and native allocations."""
    def __enter__(self):
        import psutil
        self.process = psutil.Process()
        self.stop = Event()
        self.peak = self.process.memory_info().rss
        self.worker = Thread(target=self.sample, daemon=True)
        self.worker.start()
        return self

    def sample(self):
        while not self.stop.wait(.01):
            self.peak = max(self.peak, self.process.memory_info().rss)

    def __exit__(self, *args):
        self.stop.set()
        self.worker.join()
        self.mb = max(self.peak, self.process.memory_info().rss)/2**20


def recognize(row, page, engine, image, experiment, boxes, normalize):
    started = perf_counter()
    if experiment == "A":
        lines = boxes
    else:
        lines, row["segmented"] = engine.segment(image, page["leaves"])
        row["cleaned"] = len(lines)
        count = len(page["lines"]) or len(page["reference"].splitlines())
        row.update(reference_lines=count, line_delta=len(lines)-count,
                   segmentation_delta=row["segmented"]-count)
    diagnostics = KrakenWarnings()
    logger = logging.getLogger("kraken")
    logger.addHandler(diagnostics)
    try:
        predictions = engine.predict(image, lines, experiment)
    finally:
        logger.removeHandler(diagnostics)
        if diagnostics.messages:
            row["recognition_warnings"] = diagnostics.messages
    row["ocr_seconds"] = perf_counter()-started
    if experiment == "B" and boxes:
        row["segmentation"] = segmentation(boxes, lines)
    require(len(lines) == len(predictions) and all(isinstance(s, str) for s in predictions),
            "missing recognition records")
    row["prediction"] = "\n".join(predictions)
    if diagnostics.messages and "" in predictions:
        raise RuntimeError("empty record with Kraken warning; inspect recognition_warnings")
    if experiment == "A":
        results = []
        for line, ref, hyp in zip(lines, page["reference"].splitlines(), predictions, strict=True):
            results.append(dict(line, **score(ref, hyp, normalize)))
        row["lines"] = results
        row.update(pool(results, timings=False))
    else:
        row["lines"] = [dict(r, prediction=t) for r, t in zip(lines, predictions)]
        row.update(score(page["reference"], row["prediction"], normalize))


def run(pages, cfg, experiment, engine, out):
    norm = normalizer(cfg)
    rows = []
    for i, page in enumerate(pages):
        for j, pipeline in enumerate(cfg["pipelines"]):
            row = dict(document=page["document"], page=page["page"], method=pipeline["name"],
                       reference=page["reference"], status="ok")
            rows.append(row)
            start = perf_counter()
            ocr_start = None
            with Peak() as rss:
                try:
                    if experiment == "A" and pipeline.get("profile") == "auto":
                        row["geometry"] = "unmapped"
                        raise Unsupported("auto has no reliable coordinate mapping")
                    pixels, field, decision = prepare(page["image"], pipeline)
                    row["geometry"] = decision
                    if decision == "unmapped" and experiment == "A":
                        raise Unsupported("no reliable coordinate mapping")
                    boxes = None if decision == "unmapped" else mapped_boxes(
                        page["lines"], field, fixed=experiment == "A")
                    if pixels is None:
                        with Image.open(page["image"]) as original:
                            image = original.copy()
                    else:
                        image = Image.fromarray(cv2.cvtColor(pixels, cv2.COLOR_BGR2RGB)
                                                if pixels.ndim == 3 else pixels)
                    ocr_start = perf_counter()
                    recognize(row, page, engine, image, experiment, boxes, norm)
                    row["image"] = f"{i}-{j}.png"
                    image.save(out/row["image"])
                except Exception as exc:
                    row.update(status="unsupported" if isinstance(exc, Unsupported) else "technical_error",
                               error=f"{type(exc).__name__}: {exc}")
                finally:
                    end = perf_counter()
                    row["preprocess_seconds"] = (ocr_start or end)-start
                    row.setdefault("ocr_seconds", end-ocr_start if ocr_start else 0)
                    row["total_seconds"] = end-start
            row["peak_rss_mb"] = rss.mb
    summary, docs = compare(rows, cfg)
    policy = cfg["policy"]
    rules = {"raw": {"unicode_form": "none", "preserve_codepoints": True},
             "nfc": cfg["normalization"], "custom": cfg["custom"]}[policy]
    for stats in summary:
        stats.update(policy=policy, rules=rules, experiment=experiment)
    return dict(summary=summary, documents=docs, pages=rows)


def preflight(cfg, experiment, split):
    errors, hashes, pages = [], {}, []
    keys = ["manifest", "reader"] + (["segmenter", "cleaner"] if experiment == "B" else [])
    for key in keys:
        path = Path(cfg[key])
        if not path.is_file() or not path.stat().st_size:
            errors.append(f"Missing or empty {key}: {path}")
        else:
            hashes[key] = base.sha256_file(path)
    if experiment == "B" and (not cfg["cleaner_sha256"] or hashes.get("cleaner") != cfg["cleaner_sha256"]):
        errors.append("Unconfirmed satir_duzelt.py SHA-256")
    versions = base.package_versions()
    if not cfg["kraken_version"] or versions.get("kraken") != cfg["kraken_version"]:
        errors.append("Missing Kraken or unconfirmed version")
    try:
        versions["psutil"] = importlib.metadata.version("psutil")
    except importlib.metadata.PackageNotFoundError:
        errors.append("Missing psutil")
    try:
        require(cfg["pipelines"][0] == {"name": "raw", "kind": "raw"} and
                all(p["kind"] == "profile" for p in cfg["pipelines"][1:]), "raw must be first and unique")
        normalizer(cfg)
        if "manifest" in hashes:
            pages = load_pages(Path(cfg["manifest"]), split, experiment)
    except Exception as exc:
        errors.append(f"{type(exc).__name__}: {exc}")
    hashes["image_config"] = base.sha256_file(base.ROOT/"configs/image_enhancement.yaml")
    meta = dict(config=cfg, hashes=hashes, versions=versions, python=platform.python_version(),
                platform=platform.platform(),
                git=base.git_state(), utc=datetime.now(timezone.utc).isoformat(), split=split,
                experiment=experiment, inputs=[p["metadata"] for p in pages])
    return errors, meta, pages


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", type=Path, default=Path("configs/ocr_evaluation_v5.yaml"))
    parser.add_argument("--experiment", choices=["A", "B"], required=True)
    parser.add_argument("--split", choices=["development", "validation", "test"], default="development")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--unlock-test", action="store_true")
    args = parser.parse_args(argv)
    if args.split == "test" and not args.unlock_test:
        parser.error("locked test requires --unlock-test")
    cfg = base.load_config(args.config)
    out = args.out.resolve()
    if not out.is_relative_to((base.ROOT/"outputs").resolve()) and out.is_relative_to(base.ROOT):
        parser.error("use outputs/ or a directory outside this repository")
    out.mkdir(parents=True, exist_ok=False)
    start = perf_counter()
    errors, meta, pages = preflight(cfg, args.experiment, args.split)
    if args.execute and not errors:
        try:
            import random
            import numpy as np
            import torch
            random.seed(cfg["seed"])
            np.random.seed(cfg["seed"])
            torch.manual_seed(cfg["seed"])
            cv2.setRNGSeed(cfg["seed"])
            engine = KrakenEngine(cfg, args.experiment)
            result = run(pages, cfg, args.experiment, engine, out)
        except Exception as exc:
            errors.append(f"{type(exc).__name__}: {exc}")
        else:
            failed = any(r["status"] == "technical_error" for r in result["pages"])
            meta["elapsed_seconds"] = perf_counter()-start
            write_report(out, dict(result, metadata=meta, status="partial" if failed else "completed"))
            return int(failed)
    check = dict(status="blocked" if errors else "ready", errors=errors, metadata=meta)
    (out/"preflight.json").write_text(json.dumps(check, indent=2, ensure_ascii=False), encoding="utf8")
    print(check["status"], *errors, sep="\n")
    return 2 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
