"""
Download the pinned open-licence fonts listed in configs/synthetic_ocr_fonts.yaml.

For every family: download the release archive (or take it from
--archive-dir), check its SHA-256, extract the listed font files and the
licence file, check their SHA-256, and confirm the licence is the SIL OFL 1.1.
Nothing is written if a hash does not match.

    python scripts/synthetic_ocr/fetch_fonts.py
    python scripts/synthetic_ocr/fetch_fonts.py --archive-dir D:/downloads   # offline
    python scripts/synthetic_ocr/fetch_fonts.py --check                      # verify only

Output (ignored by git):
  data/raw/fonts/<family>/<font files>, OFL.txt
  data/raw/fonts/fonts.lock.json   versions, sources and hashes of what is installed
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import sys
import urllib.request
import zipfile
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
MANIFEST = ROOT / "configs" / "synthetic_ocr_fonts.yaml"
OFL_MARKER = "SIL OPEN FONT LICENSE Version 1.1"
USER_AGENT = "synthetic-ocr-font-fetch/1.0"


class FetchError(RuntimeError):
    pass


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def load_manifest(path: Path = MANIFEST) -> tuple[Path, list[dict]]:
    with open(path, "r", encoding="utf-8") as handle:
        data = yaml.safe_load(handle)
    target = (path.parent / data["target_dir"]).resolve()
    fonts = data["fonts"]
    for entry in fonts:
        for key in ("family", "name", "version", "license", "source", "url", "sha256", "files", "license_file"):
            if key not in entry:
                raise FetchError(f"{entry.get('family', '?')}: manifest entry lacks '{key}'")
        if entry["license"] != "OFL-1.1":
            raise FetchError(f"{entry['family']}: only OFL-1.1 fonts are accepted")
    return target, fonts


def download(url: str, timeout: float = 60.0) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read()


def archive_bytes(entry: dict, archive_dir: Path | None) -> bytes:
    name = entry["url"].rsplit("/", 1)[-1]
    if archive_dir is not None:
        path = archive_dir / name
        if not path.is_file():
            raise FetchError(f"{entry['family']}: {path} not found")
        data = path.read_bytes()
    else:
        data = download(entry["url"])
    actual = sha256(data)
    if actual != entry["sha256"]:
        raise FetchError(f"{entry['family']}: archive SHA-256 {actual} != pinned {entry['sha256']}")
    return data


def extract(entry: dict, data: bytes) -> dict[str, bytes]:
    """{dest name: bytes} for the fonts and the licence, all hash-checked."""
    wanted = list(entry["files"]) + [entry["license_file"]]
    out = {}
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        for item in wanted:
            try:
                content = archive.read(item["member"])
            except KeyError as error:
                raise FetchError(f"{entry['family']}: {item['member']} not in archive") from error
            actual = sha256(content)
            if actual != item["sha256"]:
                raise FetchError(f"{entry['family']}: {item['member']} SHA-256 {actual} != pinned {item['sha256']}")
            dest = Path(item["dest"]).name  # never write outside the family folder
            out[dest] = content
    licence = out[Path(entry["license_file"]["dest"]).name].decode("utf-8", "replace")
    if OFL_MARKER not in licence:
        raise FetchError(f"{entry['family']}: licence file is not the SIL OFL 1.1")
    return out


def installed_ok(entry: dict, target: Path) -> bool:
    folder = target / entry["family"]
    for item in list(entry["files"]) + [entry["license_file"]]:
        path = folder / Path(item["dest"]).name
        if not path.is_file() or sha256(path.read_bytes()) != item["sha256"]:
            return False
    return True


def lock_entry(entry: dict, target: Path) -> dict:
    folder = target / entry["family"]
    return {
        "family": entry["family"],
        "name": entry["name"],
        "version": entry["version"],
        "license": entry["license"],
        "source": entry["source"],
        "url": entry["url"],
        "archive_sha256": entry["sha256"],
        "files": [
            {"path": str((folder / Path(item["dest"]).name).relative_to(target)).replace("\\", "/"),
             "sha256": item["sha256"]}
            for item in entry["files"]
        ],
        "license_file": str((folder / Path(entry["license_file"]["dest"]).name).relative_to(target)).replace("\\", "/"),
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--manifest", type=Path, default=MANIFEST)
    parser.add_argument("--archive-dir", type=Path, default=None, help="use local archives instead of downloading")
    parser.add_argument("--target", type=Path, default=None, help="override the manifest's target_dir")
    parser.add_argument("--check", action="store_true", help="only verify installed files")
    parser.add_argument("--force", action="store_true", help="re-install even if files verify")
    args = parser.parse_args(argv)

    target, fonts = load_manifest(args.manifest)
    if args.target is not None:
        target = args.target.resolve()

    failures = 0
    for entry in fonts:
        label = f"{entry['name']} {entry['version']}"
        if installed_ok(entry, target) and not args.force:
            print(f"ok       {label}")
            continue
        if args.check:
            print(f"MISSING  {label}")
            failures += 1
            continue
        try:
            files = extract(entry, archive_bytes(entry, args.archive_dir))
        except (FetchError, OSError) as error:
            print(f"FAILED   {label}: {error}", file=sys.stderr)
            failures += 1
            continue
        folder = target / entry["family"]
        folder.mkdir(parents=True, exist_ok=True)
        for name, content in files.items():
            (folder / name).write_bytes(content)
        print(f"fetched  {label} -> {folder}")

    if not args.check and failures == 0:
        target.mkdir(parents=True, exist_ok=True)
        lock = [lock_entry(entry, target) for entry in fonts]
        (target / "fonts.lock.json").write_text(json.dumps(lock, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
