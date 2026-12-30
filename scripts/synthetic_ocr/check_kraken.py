"""
Run "ketos compile" on the format samples and compare the result with them.

Needs an environment with Kraken (pyarrow comes with it) but nothing else from
this repository, so it also runs from the extracted ZIP:

    python check_kraken.py --samples FOLDER --out kraken_check.json

Both formats are compiled (alto and path). The compiled files are read back:
every line must be there, with unchanged text.

--model BASE.mlmodel also trains for one epoch on the ALTO file, once with the
raw text and once with "-u NFD". The trained weights are thrown away: this only
shows that training starts, finishes and which characters are new to the model.
It says nothing about the quality of a trained model.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import platform
import re
import subprocess
import sys
import tempfile
from importlib import metadata
from pathlib import Path

FORMATS = {"alto": "alto/*.xml", "path": "lines/*.png"}


def sample_hashes(root: Path) -> dict:
    files = sorted(p for folder in ("alto", "lines") for p in (root / folder).iterdir() if p.is_file())
    return {p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest() for p in files}


def compiled_lines(path: Path) -> list:
    import pyarrow as pa
    from PIL import Image

    with pa.memory_map(str(path), "rb") as source:
        rows = pa.ipc.open_file(source).read_all().column("lines").to_pylist()
    return [(row["text"], Image.open(io.BytesIO(row["im"])).size) for row in rows]


def train_once(ketos: str, model: Path, xml_files: list, output: Path, device: str, options: list) -> dict:
    # "-q fixed" is needed: with the default early stopping, Kraken 7 ignores --epochs.
    command = [ketos, "-v", "--device", device, "train", "-i", str(model), "--resize", "union", "-o", str(output),
               "-q", "fixed", "--epochs", "1", "--batch-size", "32", *options, "-f", "alto", *xml_files]
    run = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace",
                         stdin=subprocess.DEVNULL)
    log = run.stdout + run.stderr
    added = re.search(r"codec to include\s+(\d+)", log)
    result = {"options": options, "device": device, "exit_code": run.returncode,
              "new_characters": int(added.group(1)) if added else 0}
    if run.returncode:
        result["error"] = log[-2000:]
    return result


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--samples", type=Path, required=True, help="folder with alto/ and lines/")
    parser.add_argument("--out", type=Path, default=Path("kraken_check.json"))
    parser.add_argument("--ketos", default=None, help="ketos executable (default: next to this Python)")
    parser.add_argument("--model", type=Path, default=None, help="base model for a one-epoch training trial")
    parser.add_argument("--device", default="cpu", help="device for the training trial, e.g. cuda:0")
    args = parser.parse_args(argv)

    ketos = args.ketos or str(next(iter(Path(sys.executable).parent.glob("ketos*")), "ketos"))
    expected = [p.read_bytes().decode("utf-8") for p in sorted((args.samples / "lines").glob("*.gt.txt"))]
    report = {
        "kraken": metadata.version("kraken"), "torch": metadata.version("torch"),
        "python": platform.python_version(), "system": platform.system(),
        "samples": sample_hashes(args.samples), "compile": {}, "train": {},
    }
    with tempfile.TemporaryDirectory() as tmp:
        for name, pattern in FORMATS.items():
            output = Path(tmp) / f"{name}.arrow"
            files = [str(p) for p in sorted(args.samples.glob(pattern))]
            run = subprocess.run([ketos, "compile", "-f", name, "-o", str(output), *files],
                                 capture_output=True, text=True, encoding="utf-8", errors="replace")
            result = {"exit_code": run.returncode, "lines": 0, "text_identical": False}
            if run.returncode == 0 and output.is_file():
                lines = compiled_lines(output)
                result.update(lines=len(lines), text_identical=[text for text, _ in lines] == expected,
                              image_sizes=[list(size) for _, size in lines])
            else:
                result["error"] = (run.stdout + run.stderr)[-2000:]
            report["compile"][name] = result
        if args.model:
            xml_files = [str(p) for p in sorted(args.samples.glob(FORMATS["alto"]))]
            for name, options in (("raw", []), ("nfd", ["-u", "NFD"])):
                report["train"][name] = train_once(ketos, args.model, xml_files, Path(tmp) / f"model_{name}",
                                                   args.device, options)
    report["passed"] = (all(r["exit_code"] == 0 and r["text_identical"] for r in report["compile"].values())
                        and all(r["exit_code"] == 0 for r in report["train"].values()))
    args.out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    for name, result in report["compile"].items():
        print(f"{name}: exit {result['exit_code']}, {result['lines']} lines, text identical: {result['text_identical']}")
        if "error" in result:
            print(result["error"])
    for name, result in report["train"].items():
        print(f"train {name}: exit {result['exit_code']}, {result['new_characters']} new characters")
        if "error" in result:
            print(result["error"])
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
