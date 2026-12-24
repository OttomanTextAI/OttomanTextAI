"""
OCR evaluation of image-enhancement pipelines on a fixed test set.

For every document the raw image and each configured pipeline (see
configs/ocr_evaluation.yaml) are OCRed with the same Kraken model and
segmentation settings: the call is run_inference_single() of
src/ocr_htr/inference.py, unchanged. Reported per document and in total:

  CER, WER                 edit distance / reference length (characters, words)
  error types              substitutions, deletions, insertions; most
                           frequent character confusions
  time                     preprocessing and OCR seconds
  memory                   peak traced memory of preprocessing, peak RSS of
                           the Kraken process
  metadata                 git commit, Python and package versions, model
                           files (size, SHA-256), test set fingerprint,
                           configuration (and its SHA-256)

The test set is a folder of images with a ground-truth text next to each
(same stem, .gt.txt or .txt, UTF-8), or a JSON manifest:
[{"image": "a.png", "text": "a.gt.txt"}, ...] with paths relative to it.

Evaluation only: there are no tuning options, and the fixed test set must
not be used to choose parameters. If the test set, Kraken or a model file
is missing, the script stops before producing any result. Document text is
not printed; OCR texts are written only with --save-text.

    python scripts/image_enhancement/evaluate_ocr.py --dataset DIR [--config FILE] [--out DIR]
    python scripts/image_enhancement/evaluate_ocr.py --dataset DIR --check
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import json
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import tracemalloc
import unicodedata
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

import cv2  # noqa: E402
import numpy as np  # noqa: E402
import yaml  # noqa: E402

DEFAULT_CONFIG = ROOT / "configs" / "ocr_evaluation.yaml"
IMAGE_SUFFIXES = (".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp")
TATWEEL = "\u0640"
HARAKAT = re.compile("[\u064b-\u0652\u0670]")
PACKAGES = ("kraken", "torch", "opencv-python", "opencv-python-headless", "numpy", "scipy", "pillow", "pyyaml")


class EvaluationError(RuntimeError):
    """A precondition is missing; no result is produced."""


# --- text normalization and metrics ---------------------------------------------------------

DEFAULT_NORMALIZATION = {
    "unicode_form": "NFC", "strip": True, "collapse_whitespace": True, "line_breaks": "space",
    "remove_tatweel": False, "remove_harakat": False, "character_map": {}, "approved_by": None,
}


def normalization_rules(config: dict | None) -> dict:
    rules = {**DEFAULT_NORMALIZATION, **(config or {})}
    unknown = set(rules) - set(DEFAULT_NORMALIZATION)
    if unknown:
        raise EvaluationError(f"unknown normalization rules: {sorted(unknown)}")
    if rules["unicode_form"] not in ("NFC", "NFKC", "none"):
        raise EvaluationError("normalization.unicode_form must be NFC, NFKC or none")
    if rules["line_breaks"] not in ("space", "keep"):
        raise EvaluationError("normalization.line_breaks must be space or keep")
    if not isinstance(rules["character_map"], dict):
        raise EvaluationError("normalization.character_map must be a mapping")
    return rules


def normalize(text: str, rules: dict) -> str:
    if rules["unicode_form"] != "none":
        text = unicodedata.normalize(rules["unicode_form"], text)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    for source, target in rules["character_map"].items():
        text = text.replace(source, target)
    if rules["remove_tatweel"]:
        text = text.replace(TATWEEL, "")
    if rules["remove_harakat"]:
        text = HARAKAT.sub("", text)
    if rules["line_breaks"] == "space":
        text = text.replace("\n", " ")
    if rules["collapse_whitespace"]:
        text = "\n".join(re.sub(r"[ \t\u00a0]+", " ", line) for line in text.split("\n"))
    if rules["strip"]:
        text = "\n".join(line.strip() for line in text.split("\n")).strip()
    return text


def align(reference, hypothesis):
    """Levenshtein alignment: (distance, substitutions, deletions, insertions, operations)."""
    n, m = len(reference), len(hypothesis)
    distance = np.zeros((n + 1, m + 1), np.int32)
    distance[:, 0] = np.arange(n + 1)
    distance[0, :] = np.arange(m + 1)
    for i in range(1, n + 1):
        row, previous = distance[i], distance[i - 1]
        ref = reference[i - 1]
        for j in range(1, m + 1):
            cost = 0 if ref == hypothesis[j - 1] else 1
            row[j] = min(previous[j] + 1, row[j - 1] + 1, previous[j - 1] + cost)
    operations = []
    i, j = n, m
    substitutions = deletions = insertions = 0
    while i > 0 or j > 0:
        if i > 0 and j > 0 and distance[i, j] == distance[i - 1, j - 1] + (reference[i - 1] != hypothesis[j - 1]):
            if reference[i - 1] != hypothesis[j - 1]:
                substitutions += 1
                operations.append(("sub", reference[i - 1], hypothesis[j - 1]))
            i, j = i - 1, j - 1
        elif i > 0 and distance[i, j] == distance[i - 1, j] + 1:
            deletions += 1
            operations.append(("del", reference[i - 1], ""))
            i -= 1
        else:
            insertions += 1
            operations.append(("ins", "", hypothesis[j - 1]))
            j -= 1
    return int(distance[n, m]), substitutions, deletions, insertions, operations[::-1]


def text_scores(reference: str, hypothesis: str) -> dict:
    chars = align(list(reference), list(hypothesis))
    ref_words, hyp_words = reference.split(), hypothesis.split()
    words = align(ref_words, hyp_words)
    return {
        "reference_chars": len(reference), "hypothesis_chars": len(hypothesis),
        "char_errors": chars[0], "substitutions": chars[1], "deletions": chars[2], "insertions": chars[3],
        "cer": chars[0] / max(1, len(reference)),
        "reference_words": len(ref_words), "word_errors": words[0],
        "wer": words[0] / max(1, len(ref_words)),
        "confusions": Counter(f"{kind}:{a}>{b}" for kind, a, b in chars[4]),
    }


def summarise(rows: list[dict]) -> dict:
    """Micro (pooled) and macro (mean of documents) CER / WER and error counts."""
    if not rows:
        return {}
    ref_chars = sum(r["reference_chars"] for r in rows)
    ref_words = sum(r["reference_words"] for r in rows)
    confusions = Counter()
    for row in rows:
        confusions.update(row["confusions"])
    return {
        "documents": len(rows),
        "cer": sum(r["char_errors"] for r in rows) / max(1, ref_chars),
        "wer": sum(r["word_errors"] for r in rows) / max(1, ref_words),
        "cer_mean": float(np.mean([r["cer"] for r in rows])),
        "wer_mean": float(np.mean([r["wer"] for r in rows])),
        "substitutions": sum(r["substitutions"] for r in rows),
        "deletions": sum(r["deletions"] for r in rows),
        "insertions": sum(r["insertions"] for r in rows),
        "top_confusions": confusions.most_common(20),
        "preprocess_seconds": float(np.mean([r["preprocess_seconds"] for r in rows])),
        "ocr_seconds": float(np.mean([r["ocr_seconds"] for r in rows])),
        "preprocess_peak_mb": float(np.max([r["preprocess_peak_mb"] for r in rows])),
        "ocr_peak_rss_mb": float(np.max([r["ocr_peak_rss_mb"] or 0.0 for r in rows])),
    }


# --- test set, configuration, metadata -------------------------------------------------------

def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def load_dataset(dataset: Path) -> list[dict]:
    """[{"id", "image", "text"}] of the test set; raises EvaluationError when unusable."""
    if not dataset.exists():
        raise EvaluationError(f"test set not found: {dataset}")
    items = []
    if dataset.is_file():
        try:
            entries = json.loads(dataset.read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            raise EvaluationError(f"manifest cannot be read: {error}") from None
        base = dataset.parent
        for entry in entries:
            items.append({"id": Path(entry["image"]).stem, "image": base / entry["image"], "text": base / entry["text"]})
    else:
        for image in sorted(p for p in dataset.iterdir() if p.suffix.lower() in IMAGE_SUFFIXES):
            for candidate in (image.with_suffix(".gt.txt"), image.with_suffix(".txt")):
                if candidate.exists():
                    items.append({"id": image.stem, "image": image, "text": candidate})
                    break
    missing = [str(item["image"]) for item in items if not item["image"].exists() or not item["text"].exists()]
    if missing:
        raise EvaluationError(f"{len(missing)} listed files are missing")
    if not items:
        raise EvaluationError("the test set has no image with a ground-truth text")
    return items


def dataset_fingerprint(items: list[dict], root: Path) -> dict:
    digest = hashlib.sha256()
    for item in items:
        for key in ("image", "text"):
            path = item[key]
            try:
                name = str(path.relative_to(root))
            except ValueError:
                name = path.name
            digest.update(f"{name}:{sha256_file(path)}\n".encode())
    return {"documents": len(items), "sha256": digest.hexdigest()}


def load_config(path: Path) -> dict:
    try:
        config = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError) as error:
        raise EvaluationError(f"configuration cannot be read: {error}") from None
    pipelines = config.get("pipelines") or []
    if not pipelines:
        raise EvaluationError("the configuration lists no pipelines")
    names = [p.get("name") for p in pipelines]
    if len(set(names)) != len(names) or not all(names):
        raise EvaluationError("pipeline names must be present and unique")
    from src.image_enhancement.pipeline_config import validate_stage_overrides
    for pipeline in pipelines:
        if pipeline.get("kind") not in ("raw", "profile"):
            raise EvaluationError(f"pipeline {pipeline['name']}: kind must be raw or profile")
        if pipeline["kind"] == "profile":
            if pipeline.get("profile") not in ("printed", "printed-degraded", "delicate", "manuscript", "auto"):
                raise EvaluationError(f"pipeline {pipeline['name']}: unknown profile")
            validate_stage_overrides(pipeline.get("stage_overrides") or {})
    config["normalization"] = normalization_rules(config.get("normalization"))
    return config


def ocr_settings(config: dict) -> dict:
    from src.ocr_htr import inference
    ocr = config.get("ocr") or {}
    model = Path(ocr.get("model") or inference.DEFAULT_OCR_MODEL)
    segmentation = Path(ocr.get("segmentation_model") or inference.DEFAULT_SEGMENTATION_MODEL)
    return {"model": model if model.is_absolute() else ROOT / model,
            "segmentation_model": segmentation if segmentation.is_absolute() else ROOT / segmentation,
            "base_dir": ocr.get("base_dir", "R")}


def check_kraken(settings: dict) -> dict:
    """Kraken executable and model files; raises EvaluationError when one is missing."""
    executable = shutil.which("kraken")
    if executable is None:
        raise EvaluationError("Kraken is not installed (no 'kraken' command on PATH)")
    for key in ("model", "segmentation_model"):
        if not Path(settings[key]).is_file():
            raise EvaluationError(f"{key.replace('_', ' ')} not found: {settings[key]}")
    try:
        version = subprocess.run([executable, "--version"], capture_output=True, text=True, timeout=120).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        version = None
    return {"executable": executable, "version": version}


def package_versions() -> dict:
    versions = {}
    for name in PACKAGES:
        try:
            versions[name] = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            continue
    versions["cv2"] = cv2.__version__
    return versions


def git_state() -> dict:
    def git(*args):
        try:
            return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, timeout=30).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            return None
    status = git("status", "--porcelain")
    return {"commit": git("rev-parse", "HEAD"), "branch": git("rev-parse", "--abbrev-ref", "HEAD"),
            "uncommitted_changes": bool(status) if status is not None else None}


# --- running ------------------------------------------------------------------------------------

def read_image(path: Path) -> np.ndarray:
    data = np.frombuffer(path.read_bytes(), np.uint8)
    image = cv2.imdecode(data, cv2.IMREAD_COLOR)
    if image is None:
        raise EvaluationError(f"image cannot be decoded: {path.name}")
    return image


class _ChildPeak:
    """Peak RSS (MB) of child processes while the block runs (the Kraken process)."""

    def __enter__(self):
        self.peak = None
        self._stop = threading.Event()
        try:
            import psutil
            self._process = psutil.Process()
        except ImportError:
            self._process = None
            return self
        self._thread = threading.Thread(target=self._poll, daemon=True)
        self._thread.start()
        return self

    def _poll(self):
        while not self._stop.is_set():
            try:
                total = sum(child.memory_info().rss for child in self._process.children(recursive=True))
            except Exception:  # a child can exit while it is read
                total = 0
            if total:
                self.peak = max(self.peak or 0.0, total / 2**20)
            self._stop.wait(0.05)

    def __exit__(self, *exc):
        self._stop.set()
        if self._process is not None:
            self._thread.join()
        return False


def kraken_engine(settings: dict) -> Callable[[Path], str]:
    from src.ocr_htr.inference import run_inference_single

    def ocr(image_path: Path) -> str:
        return run_inference_single(str(image_path), model_path=str(settings["model"]),
                                    segmentation_model_path=str(settings["segmentation_model"]),
                                    base_dir=settings["base_dir"])
    return ocr


def run_pipeline(image: np.ndarray, pipeline: dict) -> tuple[np.ndarray | None, float, float]:
    """(output or None for raw, seconds, peak traced MB)."""
    if pipeline["kind"] == "raw":
        return None, 0.0, 0.0
    from src.image_enhancement.preprocess import preprocess_image
    tracemalloc.start()
    start = time.perf_counter()
    output = preprocess_image(image, profile=pipeline["profile"], stage_overrides=pipeline.get("stage_overrides") or None)
    seconds = time.perf_counter() - start
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    return output, seconds, peak / 2**20


def evaluate(items: list[dict], config: dict, engine: Callable[[Path], str], save_text: Path | None = None,
             progress: Callable[[str], None] = print) -> dict:
    rules = config["normalization"]
    results = {pipeline["name"]: [] for pipeline in config["pipelines"]}
    with tempfile.TemporaryDirectory() as folder:
        for number, item in enumerate(items, 1):
            reference = normalize(item["text"].read_text(encoding="utf-8"), rules)
            image = read_image(item["image"])
            for pipeline in config["pipelines"]:
                output, pre_seconds, pre_peak = run_pipeline(image, pipeline)
                if output is None:
                    ocr_input = item["image"]
                else:
                    ocr_input = Path(folder) / f"{number:05d}.png"
                    ok, encoded = cv2.imencode(".png", output)
                    if not ok:
                        raise EvaluationError("enhanced image cannot be encoded")
                    ocr_input.write_bytes(encoded.tobytes())
                with _ChildPeak() as child:
                    start = time.perf_counter()
                    try:
                        hypothesis_raw = engine(ocr_input)
                        failed = False
                    except RuntimeError:
                        hypothesis_raw, failed = "", True
                    ocr_seconds = time.perf_counter() - start
                hypothesis = normalize(hypothesis_raw, rules)
                row = {"document": item["id"], "ocr_failed": failed, **text_scores(reference, hypothesis),
                       "preprocess_seconds": pre_seconds, "preprocess_peak_mb": pre_peak,
                       "ocr_seconds": ocr_seconds, "ocr_peak_rss_mb": child.peak}
                results[pipeline["name"]].append(row)
                if save_text is not None:
                    target = save_text / pipeline["name"]
                    target.mkdir(parents=True, exist_ok=True)
                    (target / f"{item['id']}.txt").write_text(hypothesis_raw, encoding="utf-8")
                if output is not None and ocr_input.exists():
                    ocr_input.unlink()
            progress(f"[{number}/{len(items)}] done")
    return results


def _jsonable(rows):
    out = []
    for row in rows:
        row = dict(row)
        row["confusions"] = row["confusions"].most_common(10)
        out.append(row)
    return out


def report(results: dict, metadata: dict) -> tuple[dict, str]:
    summary = {name: summarise(rows) for name, rows in results.items()}
    data = {"metadata": metadata, "summary": summary,
            "documents": {name: _jsonable(rows) for name, rows in results.items()}}
    lines = ["# OCR evaluation", "",
             f"Commit {metadata['git']['commit']} (uncommitted changes: {metadata['git']['uncommitted_changes']}), "
             f"{metadata['dataset']['documents']} documents, test set SHA-256 {metadata['dataset']['sha256'][:16]}..., "
             f"engine {metadata['engine']['name']}.",
             f"Normalization approved by: {metadata['normalization'].get('approved_by') or 'not approved yet'}.", "",
             "| pipeline | CER | WER | CER mean | WER mean | sub | del | ins | preprocess s | OCR s | "
             "preprocess peak MB | OCR peak MB |",
             "|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for name, s in summary.items():
        lines.append(f"| {name} | {s['cer']:.4f} | {s['wer']:.4f} | {s['cer_mean']:.4f} | {s['wer_mean']:.4f} | "
                     f"{s['substitutions']} | {s['deletions']} | {s['insertions']} | {s['preprocess_seconds']:.2f} | "
                     f"{s['ocr_seconds']:.2f} | {s['preprocess_peak_mb']:.0f} | {s['ocr_peak_rss_mb']:.0f} |")
    lines += ["", "Per document CER:", "", "| document | " + " | ".join(results) + " |",
              "|---|" + "---|" * len(results)]
    names = list(results)
    for index, row in enumerate(results[names[0]]):
        lines.append(f"| {row['document']} | " + " | ".join(f"{results[n][index]['cer']:.4f}" for n in names) + " |")
    return data, "\n".join(lines) + "\n"


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--dataset", type=Path, required=True, help="folder or JSON manifest of the fixed test set")
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--out", type=Path, default=None,
                        help="default: data/processed/image_enhancement/ocr_evaluation/<UTC time>")
    parser.add_argument("--check", action="store_true", help="only check test set, configuration, Kraken and models")
    parser.add_argument("--save-text", action="store_true", help="also write the OCR texts")
    args = parser.parse_args(argv)
    try:
        config = load_config(args.config)
        items = load_dataset(args.dataset)
        settings = ocr_settings(config)
        kraken = check_kraken(settings)
    except EvaluationError as error:
        print(f"Not evaluated: {error}. No result was written.", file=sys.stderr)
        return 2
    if args.check:
        print(f"Ready: {len(items)} documents, {len(config['pipelines'])} pipelines, Kraken {kraken['version']}.")
        return 0
    metadata = {
        "created_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "git": git_state(),
        "python": platform.python_version(), "platform": platform.platform(),
        "packages": package_versions(),
        "engine": {"name": "kraken", **kraken, "base_dir": settings["base_dir"],
                   "model": {"path": str(settings["model"]), "bytes": settings["model"].stat().st_size,
                             "sha256": sha256_file(settings["model"])},
                   "segmentation_model": {"path": str(settings["segmentation_model"]),
                                          "bytes": settings["segmentation_model"].stat().st_size,
                                          "sha256": sha256_file(settings["segmentation_model"])}},
        "dataset": dataset_fingerprint(items, args.dataset if args.dataset.is_dir() else args.dataset.parent),
        "config": {"path": str(args.config), "sha256": sha256_file(args.config),
                   "pipelines": config["pipelines"]},
        "image_enhancement_config_sha256": sha256_file(ROOT / "configs" / "image_enhancement.yaml"),
        "normalization": config["normalization"],
    }
    out = args.out or ROOT / "data/processed/image_enhancement/ocr_evaluation" / datetime.now(
        timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out.mkdir(parents=True, exist_ok=True)
    results = evaluate(items, config, kraken_engine(settings), save_text=out / "texts" if args.save_text else None)
    data, text = report(results, metadata)
    (out / "results.json").write_text(json.dumps(data, indent=1, ensure_ascii=False), encoding="utf-8")
    (out / "summary.md").write_text(text, encoding="utf-8")
    print(f"written: {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
