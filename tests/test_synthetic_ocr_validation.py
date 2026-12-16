"""
Stage-2 checks for the synthetic OCR rendering: bidi against a reference
implementation, rejection of unsupported text, font fetching/reporting.

The python-bidi comparison is skipped when python-bidi is not installed
(requirements/synthetic_ocr.txt). Font-report tests use the fonts fetched by
scripts/synthetic_ocr/fetch_fonts.py and are skipped when they are absent.
"""

import importlib.util
import io
import json
import sys
import zipfile
from pathlib import Path

import pytest

SYNTHETIC_OCR_DEPS = ("numpy", "PIL", "yaml", "uharfbuzz", "freetype", "fontTools")
# Skip (not error) when the synthetic OCR dependencies are not installed.
for _module in SYNTHETIC_OCR_DEPS:
    pytest.importorskip(_module, reason=f"synthetic OCR dependency '{_module}' is not installed "
                                       "(pip install -r requirements/synthetic_ocr.txt)")

import numpy as np  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


from src.synthetic_ocr import (  # noqa: E402
    LineRenderer,
    LoadedFont,
    NormalizationConfig,
    RenderConfig,
    RenderError,
)
from src.synthetic_ocr.bidi import BidiError, resolve_levels, unsupported  # noqa: E402
from src.synthetic_ocr.charsets import GROUPS, all_characters  # noqa: E402

FONT_DIR = ROOT / "data" / "raw" / "fonts"
OFL_FONTS = {
    "amiri": FONT_DIR / "amiri" / "Amiri-Regular.ttf",
    "scheherazade_new": FONT_DIR / "scheherazade_new" / "ScheherazadeNew-Regular.ttf",
    "noto_naskh_arabic": FONT_DIR / "noto_naskh_arabic" / "NotoNaskhArabic-Regular.ttf",
    "aref_ruqaa": FONT_DIR / "aref_ruqaa" / "ArefRuqaa-Regular.ttf",
}


def _load_script(name):
    path = ROOT / "scripts" / "synthetic_ocr" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"synthetic_ocr_{name}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# --- bidi: comparison with a full UAX #9 implementation ---------------------

def visual_order(text, direction):
    """Characters in display order from our levels (rule L2, no mirroring)."""
    levels = resolve_levels(text, direction)
    order = list(range(len(text)))
    if not levels:
        return ""
    lowest_odd = min(level for level in levels if level % 2) if any(l % 2 for l in levels) else None
    if lowest_odd is not None:
        for level in range(max(levels), lowest_odd - 1, -1):
            i = 0
            while i < len(order):
                if levels[order[i]] >= level:
                    j = i
                    while j < len(order) and levels[order[j]] >= level:
                        j += 1
                    order[i:j] = order[i:j][::-1]
                    i = j
                else:
                    i += 1
    return "".join(text[i] for i in order)


POOL = (
    list("\u0633\u0644\u0627\u0645\u062f\u0648\u0644\u062a\u067e\u06af")   # Arabic/Ottoman letters (AL)
    + list("abcXYZ")                                                       # L
    + list("0123") + list("\u0661\u0662") + list("\u06f1\u06f2")         # EN, AN, EN (extended)
    + [" ", " ", "(", ")", "[", "]", ".", ",", ":", "\u060c", "\u061f", "-", "+", "/", "%", "!"]
    + ["\u064e", "\u0651"]                                                 # NSM
)


def _reference():
    return pytest.importorskip("bidi", reason="python-bidi (comparison reference) is not installed "
                                                "(pip install -r requirements/synthetic_ocr.txt)").get_display


@pytest.mark.parametrize("direction", ["rtl", "ltr"])
def test_visual_order_matches_python_bidi_on_random_strings(direction):
    get_display = _reference()
    rng = np.random.default_rng(1)
    mismatches = []
    for _ in range(3000):
        text = "".join(rng.choice(POOL, size=int(rng.integers(1, 16))))
        if not text.strip():
            continue
        expected = get_display(text, base_dir="R" if direction == "rtl" else "L")
        if visual_order(text, direction) != expected:
            mismatches.append(text)
    assert mismatches == []


@pytest.mark.parametrize("text", [
    "Osman (Bey) \u0633\u0644\u0627\u0645",
    "\u0633\u0644\u0627\u0645 (Osman) \u062f\u0648\u0644\u062a",
    "\u0633\u0644\u0627\u0645 (1876) \u062f\u0648\u0644\u062a",
    "\u0633\u0644\u0627\u0645 [a (b) c] \u062f\u0648\u0644\u062a",
    "a(\u0633\u0644\u0627\u0645)b",
    "\u0633\u0644\u0627\u0645 1876-1922 \u062f\u0648\u0644\u062a",
    "\u0633\u0646\u0647 \u0661\u0663\u0663\u0666\u060c Osman.",
    "(\u0645\u062b\u0627\u0644)\u060c \u0646\u0647\u061f",
])
@pytest.mark.parametrize("direction", ["rtl", "ltr"])
def test_bracket_and_number_cases_match_python_bidi(text, direction):
    get_display = _reference()
    assert visual_order(text, direction) == get_display(text, base_dir="R" if direction == "rtl" else "L")


def test_brackets_take_the_embedding_direction_rule_n0():
    # In an RTL line, a bracket pair around Latin with RTL context outside
    # resolves to RTL (N0 c.1), not to the Latin direction.
    text = "\u0633\u0644\u0627\u0645 (Osman) \u062f\u0648\u0644\u062a"
    levels = resolve_levels(text, "rtl")
    assert levels[text.index("(")] == 1 and levels[text.index(")")] == 1


# --- unsupported text is refused, not drawn wrongly -------------------------

def test_unpaired_known_bracket_is_accepted():
    text = "\u0633\u0644\u0627\u0645 (x"   # listed bracket without its partner: N0 leaves it to N1/N2
    assert unsupported(text) == []
    resolve_levels(text, "rtl")


@pytest.mark.parametrize("text", [
    "\u0633\u0644\u0627\u0645 \u201e\u062f\u0648\u0644\u062a\u201c",   # Ps without bracket-pair data
    "\u0633\u0644\u0627\u0645\n\u062f\u0648\u0644\u062a",               # paragraph separator
    "\u0633\u0644\u0627\u0645\u2029",
    "\u0633\u0644\u0627\u0645 \u2067abc\u2069",                         # isolate
])
def test_unsupported_bidi_text_raises(text):
    assert unsupported(text)
    with pytest.raises(BidiError):
        resolve_levels(text, "rtl")


def test_too_deep_bracket_nesting_raises():
    with pytest.raises(BidiError):
        resolve_levels("(" * 64 + "a" + ")" * 64, "rtl")


@pytest.fixture(scope="module")
def any_font():
    for path in list(OFL_FONTS.values()) + [Path("C:/Windows/Fonts/segoeui.ttf"), Path("C:/Windows/Fonts/arial.ttf")]:
        if path.is_file():
            return LoadedFont(str(path))
    pytest.skip("no Arabic font available")


def test_renderer_rejects_unsupported_bidi(any_font):
    # U+201E is opening punctuation (Ps) without bracket-pair data: the font
    # can draw it, but its direction cannot be resolved reliably, so the line
    # is refused.
    if not any_font.covers("\u201e"):
        pytest.skip("font lacks U+201E")
    renderer = LineRenderer(RenderConfig(), NormalizationConfig())
    with pytest.raises(RenderError) as error:
        renderer.render("\u201e\u0633\u0644\u0627\u0645\u201c Osman", any_font)
    assert error.value.code == "unsupported_bidi"


def test_line_break_inside_a_line_is_refused(any_font):
    renderer = LineRenderer(RenderConfig(), NormalizationConfig())
    with pytest.raises(RenderError):
        renderer.render("\u0633\u0644\u0627\u0645\n\u062f\u0648\u0644\u062a", any_font)


def test_render_result_has_baseline_and_polygon(any_font):
    result = LineRenderer(RenderConfig(), NormalizationConfig()).render("\u062f\u0648\u0644\u062a \u0639\u0644\u06cc\u0647", any_font)
    (x0, y0), (x1, y1) = result.baseline
    assert y0 == y1 == result.baseline_y and x0 < x1
    xs = [x for x, _ in result.polygon]
    ys = [y for _, y in result.polygon]
    assert len(result.polygon) == 4
    assert min(ys) <= result.baseline_y <= max(ys)
    assert 0 <= min(xs) and max(xs) < result.width and max(ys) < result.height
    meta = result.metadata()
    assert meta["baseline"] and meta["polygon"]


# --- character sets ----------------------------------------------------------

def test_charset_groups_hold_the_ottoman_letters():
    letters = GROUPS["ottoman_persian_letters"]
    for ch in "\u067e\u0686\u0698\u06af\u06ad\u06a9\u06cc\u06cb\u06c0":
        assert ch in letters
    every = all_characters()
    assert all(ch in every for chars in GROUPS.values() for ch in chars)
    assert len(set(every)) == len(every)


# --- font fetching -----------------------------------------------------------

OFL_TEXT = b"Copyright\n\nSIL OPEN FONT LICENSE Version 1.1 - 26 February 2007\n"


def _fake_entry(fetch, archive_bytes_, font_bytes, licence=OFL_TEXT):
    return {
        "family": "fake", "name": "Fake", "version": "1", "license": "OFL-1.1",
        "source": "https://example.invalid", "url": "https://example.invalid/Fake-1.zip",
        "sha256": fetch.sha256(archive_bytes_),
        "files": [{"member": "Fake-1/Fake.ttf", "dest": "Fake.ttf", "sha256": fetch.sha256(font_bytes)}],
        "license_file": {"member": "Fake-1/OFL.txt", "dest": "OFL.txt", "sha256": fetch.sha256(licence)},
    }


def _zip(font_bytes, licence=OFL_TEXT):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("Fake-1/Fake.ttf", font_bytes)
        archive.writestr("Fake-1/OFL.txt", licence)
    return buffer.getvalue()


def _write_manifest(tmp_path, entry):
    import yaml

    manifest = tmp_path / "fonts.yaml"
    manifest.write_text(yaml.safe_dump({"target_dir": "out", "fonts": [entry]}), encoding="utf-8")
    return manifest


def test_fetch_fonts_installs_verified_archive(tmp_path):
    fetch = _load_script("fetch_fonts")
    data = _zip(b"font-bytes")
    archives = tmp_path / "archives"
    archives.mkdir()
    (archives / "Fake-1.zip").write_bytes(data)
    manifest = _write_manifest(tmp_path, _fake_entry(fetch, data, b"font-bytes"))
    assert fetch.main(["--manifest", str(manifest), "--archive-dir", str(archives)]) == 0
    assert (tmp_path / "out" / "fake" / "Fake.ttf").read_bytes() == b"font-bytes"
    lock = json.loads((tmp_path / "out" / "fonts.lock.json").read_text(encoding="utf-8"))
    assert lock[0]["version"] == "1" and lock[0]["files"][0]["path"] == "fake/Fake.ttf"
    assert fetch.main(["--manifest", str(manifest), "--check"]) == 0


def test_fetch_fonts_refuses_hash_mismatch(tmp_path):
    fetch = _load_script("fetch_fonts")
    data = _zip(b"font-bytes")
    archives = tmp_path / "archives"
    archives.mkdir()
    (archives / "Fake-1.zip").write_bytes(data)
    entry = _fake_entry(fetch, data, b"font-bytes")
    entry["files"][0]["sha256"] = "0" * 64
    manifest = _write_manifest(tmp_path, entry)
    assert fetch.main(["--manifest", str(manifest), "--archive-dir", str(archives)]) == 1
    assert not (tmp_path / "out" / "fake").exists()

    entry = _fake_entry(fetch, data, b"font-bytes")
    entry["sha256"] = "0" * 64
    manifest = _write_manifest(tmp_path, entry)
    assert fetch.main(["--manifest", str(manifest), "--archive-dir", str(archives)]) == 1


def test_fetch_fonts_refuses_non_ofl_licence(tmp_path):
    fetch = _load_script("fetch_fonts")
    licence = b"All rights reserved.\n"
    data = _zip(b"font-bytes", licence)
    entry = _fake_entry(fetch, data, b"font-bytes", licence)
    with pytest.raises(fetch.FetchError):
        fetch.extract(entry, data)
    entry["license"] = "proprietary"
    with pytest.raises(fetch.FetchError):
        fetch.load_manifest(_write_manifest(tmp_path, entry))


def test_check_reports_missing_fonts(tmp_path):
    fetch = _load_script("fetch_fonts")
    data = _zip(b"font-bytes")
    manifest = _write_manifest(tmp_path, _fake_entry(fetch, data, b"font-bytes"))
    assert fetch.main(["--manifest", str(manifest), "--check"]) == 1


def test_repository_font_manifest_is_pinned_and_ofl():
    fetch = _load_script("fetch_fonts")
    target, fonts = fetch.load_manifest()
    assert target == (ROOT / "data" / "raw" / "fonts").resolve()
    assert {entry["family"] for entry in fonts} == set(OFL_FONTS)
    for entry in fonts:
        assert entry["url"].startswith("https://github.com/")
        assert len(entry["sha256"]) == 64
        assert all(len(item["sha256"]) == 64 for item in entry["files"])


# --- font report on the fetched OFL fonts -----------------------------------

@pytest.mark.parametrize("family", sorted(OFL_FONTS))
def test_ofl_font_report(family):
    path = OFL_FONTS[family]
    if not path.is_file():
        pytest.skip(f"{family} not fetched (scripts/synthetic_ocr/fetch_fonts.py)")
    from src.synthetic_ocr.font_report import measure

    report = measure(LoadedFont(str(path)))
    assert report["joins_arabic"] and report["rtl_order"] and report["marks_positioned"]
    assert report["lam_alef"] in ("ligature", "contextual")
    assert not report["groups"]["arabic_letters"]["missing"]
    assert not report["groups"]["hamza_and_variants"]["missing"]
    missing_ottoman = report["groups"]["ottoman_persian_letters"]["missing"]
    assert missing_ottoman == (["U+06CB"] if family == "aref_ruqaa" else [])


def test_font_without_a_letter_rejects_the_line_instead_of_substituting():
    path = OFL_FONTS["aref_ruqaa"]
    if not path.is_file():
        pytest.skip("aref_ruqaa not fetched")
    font = LoadedFont(str(path))
    with pytest.raises(RenderError) as error:
        LineRenderer(RenderConfig(), NormalizationConfig()).render("\u06cb\u0627\u0631", font)
    assert error.value.code == "font_coverage"
