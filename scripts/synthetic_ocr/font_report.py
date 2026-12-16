"""
Measure Ottoman character coverage and shaping behaviour of fonts.

    python scripts/synthetic_ocr/font_report.py                 # fonts from fonts.lock.json
    python scripts/synthetic_ocr/font_report.py --font a.ttf    # any font files

Writes data/processed/synthetic_ocr/font_report.json and font_report.md
(ignored by git) and prints the table.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from src.synthetic_ocr.font_report import markdown_table, measure_paths  # noqa: E402

LOCK = ROOT / "data" / "raw" / "fonts" / "fonts.lock.json"


def locked_fonts(lock: Path = LOCK) -> list[tuple[Path, dict]]:
    if not lock.is_file():
        return []
    entries = json.loads(lock.read_text(encoding="utf-8"))
    return [(lock.parent / item["path"], entry) for entry in entries for item in entry["files"]]


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--font", action="append", default=[])
    parser.add_argument("--out", type=Path, default=ROOT / "data" / "processed" / "synthetic_ocr")
    args = parser.parse_args(argv)

    if args.font:
        fonts = [(Path(path), {}) for path in args.font]
    else:
        fonts = locked_fonts()
    if not fonts:
        print("No fonts: run fetch_fonts.py first or pass --font.", file=sys.stderr)
        return 2

    reports = measure_paths([path for path, _ in fonts])
    for report, (_, entry) in zip(reports, fonts):
        if entry:
            report.update({"family": entry["family"], "version": entry["version"],
                           "license": entry["license"], "source": entry["source"]})

    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "font_report.json").write_text(json.dumps(reports, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    table = markdown_table(reports)
    (args.out / "font_report.md").write_text(table, encoding="utf-8")
    print(table)
    return 0


if __name__ == "__main__":
    sys.exit(main())
