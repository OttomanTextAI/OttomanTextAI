"""
Record golden outputs of the image-enhancement pipeline on synthetic fixtures.

Runs every fixture in tests/image_enhancement_fixtures.py through the four
profiles and "auto", and writes to tests/golden/image_enhancement/:
  <fixture>__<profile>.png        binary outputs, lossless
  <fixture>__<profile>.ink.png    grey outputs (manuscript): ink mask at 128
  <fixture>__<profile>.small.png  grey outputs: 1/4-size grey image (INTER_AREA)
  golden.json                     SHA-256 of every full output, shape, foreground
                                  ratio, selected auto profile, OpenCV/NumPy versions
Auto outputs are not stored again: golden.json names the selected profile,
and the test compares the auto output with that profile's stored output.

Golden files describe the behaviour that must not change by accident.
Re-record them only for an intended output change, and say so in the commit:

    python scripts/image_enhancement/record_golden.py --force
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
# Imported by file location: an installed package named "tests" can shadow the folder.
sys.path.insert(0, str(ROOT / "tests"))

import image_enhancement_fixtures as fixtures  # noqa: E402
from src.image_enhancement.preprocess import AUTO_PROFILES, _select_auto_profile, preprocess_image  # noqa: E402

GOLDEN_DIR = ROOT / "tests" / "golden" / "image_enhancement"
MODES = AUTO_PROFILES + ("auto",)


def describe(image: np.ndarray) -> dict:
    return {
        "sha256": hashlib.sha256(np.ascontiguousarray(image).tobytes()).hexdigest(),
        "shape": list(image.shape),
        "dtype": str(image.dtype),
        "binary": bool(np.isin(image, (0, 255)).all()),
        "foreground_ratio": round(float(np.mean(fixtures.ink_mask(image))), 6),
    }


def write_png(path: Path, image: np.ndarray) -> None:
    # cv2.imwrite cannot open non-ASCII paths on Windows; encode in memory.
    ok, data = cv2.imencode(".png", image)
    if not ok:
        raise RuntimeError(f"could not encode {path.name}")
    path.write_bytes(data.tobytes())


def small(image: np.ndarray) -> np.ndarray:
    height, width = image.shape[:2]
    return cv2.resize(image, (max(1, width // 4), max(1, height // 4)), interpolation=cv2.INTER_AREA)


def write_outputs(folder: Path, stem: str, output: np.ndarray, item: dict) -> None:
    if item["binary"]:
        item["files"] = {"full": f"{stem}.png"}
        write_png(folder / item["files"]["full"], output)
    else:
        item["files"] = {"ink": f"{stem}.ink.png", "small": f"{stem}.small.png"}
        write_png(folder / item["files"]["ink"], np.where(fixtures.ink_mask(output), 0, 255).astype(np.uint8))
        write_png(folder / item["files"]["small"], small(output))


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", type=Path, default=GOLDEN_DIR)
    parser.add_argument("--force", action="store_true", help="overwrite existing golden files")
    args = parser.parse_args(argv)

    if (args.out / "golden.json").exists() and not args.force:
        print(f"{args.out / 'golden.json'} exists; pass --force to re-record.", file=sys.stderr)
        return 2
    args.out.mkdir(parents=True, exist_ok=True)

    entries = {}
    for name, image in fixtures.documents().items():
        entries[name] = {"input": describe(image), "outputs": {}}
        for mode in MODES:
            output = preprocess_image(image, profile=mode)
            item = describe(output)
            if mode == "auto":
                item["selected_profile"] = _select_auto_profile(image)
                same = entries[name]["outputs"][item["selected_profile"]]["sha256"] == item["sha256"]
                item["same_as_selected_profile"] = same
                if not same:
                    write_outputs(args.out, f"{name}__{mode}", output, item)
            else:
                write_outputs(args.out, f"{name}__{mode}", output, item)
            entries[name]["outputs"][mode] = item

    golden = {
        "fixture_version": fixtures.FIXTURE_VERSION,
        "opencv": cv2.__version__,
        "numpy": np.__version__,
        "fixtures": entries,
    }
    (args.out / "golden.json").write_text(json.dumps(golden, indent=2) + "\n", encoding="utf-8")
    print(f"recorded {sum(len(e['outputs']) for e in entries.values())} outputs -> {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
