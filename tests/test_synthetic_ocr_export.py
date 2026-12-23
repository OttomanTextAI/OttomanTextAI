"""
Tests for the ALTO and .gt.txt export (src/synthetic_ocr/export.py), its
checks (export_check.py) and the format sample package.

Rendering tests use the fetched OFL fonts and are skipped without them.
"""

import json
import unicodedata
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

for _module in ("numpy", "PIL", "yaml", "uharfbuzz", "freetype", "fontTools", "cv2"):
    pytest.importorskip(_module, reason=f"synthetic OCR dependency '{_module}' is not installed "
                                       "(pip install -r requirements/synthetic_ocr.txt)")

import numpy as np  # noqa: E402
import yaml  # noqa: E402
from PIL import Image  # noqa: E402

from scripts.synthetic_ocr import build_format_samples, check_kraken  # noqa: E402
from src.synthetic_ocr import LoadedFont, RenderConfig, RenderError  # noqa: E402
from src.synthetic_ocr import export, export_check  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
SPEC = yaml.safe_load((ROOT / "configs" / "synthetic_ocr_format_samples.yaml").read_text(encoding="utf-8"))
TEXTS = [line["text"] for line in SPEC["lines"]]
FONTS = {
    "amiri": ROOT / "data/raw/fonts/amiri/Amiri-Regular.ttf",
    "scheherazade_new": ROOT / "data/raw/fonts/scheherazade_new/ScheherazadeNew-Regular.ttf",
}
NFC_ALEF_MADDA = "\u0622\u0628"           # آب, composed
NFD_ALEF_MADDA = "\u0627\u0653\u0628"     # the same letters, decomposed


@pytest.fixture(scope="module", params=sorted(FONTS))
def font(request):
    if not FONTS[request.param].is_file():
        pytest.skip("OFL fonts not fetched (scripts/synthetic_ocr/fetch_fonts.py)")
    return LoadedFont(str(FONTS[request.param]))


@pytest.fixture(scope="module")
def page(font):
    config = RenderConfig(**SPEC["render"])
    return export.compose_page([export.render_raw(text, font, config) for text in TEXTS], **SPEC["page"])


def write(page, folder):
    """Write both formats; returns the XML path."""
    (folder / "lines").mkdir()
    Image.fromarray(page.image).save(folder / "page.png")
    (folder / "page.xml").write_bytes(export.alto_xml(page, "page.png"))
    for line in page.lines:
        Image.fromarray(page.crop(line)).save(folder / "lines" / f"{line.id}.png")
        (folder / "lines" / f"{line.id}.gt.txt").write_bytes(export.gt_txt(line.text))
    return folder / "page.xml"


@pytest.fixture
def files(page, tmp_path):
    return write(page, tmp_path)


def check(xml_path, texts=TEXTS):
    return export_check.check_alto(xml_path, texts, ink_pad=SPEC["page"]["ink_pad"])


def edit(xml_path, change):
    """Apply change(root) to the XML file."""
    ET.register_namespace("", export.ALTO_NS)
    root = ET.fromstring(xml_path.read_bytes())
    change(root)
    xml_path.write_bytes(ET.tostring(root, encoding="UTF-8", xml_declaration=True))


def text_line(root, index=0):
    return root.findall(".//a:TextLine", export_check.NS)[index]


# -- sample texts -----------------------------------------------------------

def test_sample_texts_are_marked_unverified_and_have_a_source():
    assert len(TEXTS) == 10
    assert SPEC["text_status"] == "unverified" and SPEC["purpose"] == "format_check_only"
    assert all(line["source"] and line["work"] for line in SPEC["lines"])


def test_sample_texts_cover_what_normalisation_would_change():
    joined = "".join(TEXTS)
    assert all(ch in joined for ch in "\u064a\u06cc\u0649\u0643\u06ad\u06af\u0640\u200c\u064e")
    assert any(unicodedata.normalize("NFC", text) != text for text in TEXTS)
    assert any(unicodedata.normalize("NFD", text) != text for text in TEXTS)


# -- raw text ---------------------------------------------------------------

@pytest.mark.parametrize("text", TEXTS + [
    NFC_ALEF_MADDA, NFD_ALEF_MADDA,
    "\u064a\u06cc \u0643\u06a9",            # ي ی ك ک
    "\u0628\u0640\u0640\u0628",             # tatweel
    " \u0628\u0628  \u0628 ",               # outer and double spaces
    "\u0628 & < > \" '",                    # XML special characters
])
def test_text_survives_both_formats_unchanged(font, tmp_path, text):
    if font.missing_codepoints(text):
        pytest.skip("not covered by the font")
    xml_path = write(export.compose_page([export.render_raw(text, font)]), tmp_path)
    assert export_check.read_alto(xml_path)["lines"][0]["strings"] == [text]
    assert (tmp_path / "lines" / "line_001.gt.txt").read_bytes() == text.encode("utf-8")


@pytest.mark.parametrize("text", ["\u0628\n\u0628", "\u0628\t\u0628", "\u0628\u2028", "\u0628\r"])
def test_line_breaks_and_control_characters_are_refused(text):
    with pytest.raises(RenderError) as error:
        export.check_raw_text(text)
    assert error.value.code == "control_character"


def test_blank_text_is_refused():
    with pytest.raises(RenderError):
        export.check_raw_text("  ")


# -- geometry and structure -------------------------------------------------

def test_exported_files_pass_every_check(files):
    expected = {f"line_{i:03d}": text for i, text in enumerate(TEXTS, 1)}
    assert check(files) == []
    assert export_check.check_line_pairs(files.parent / "lines", expected) == []
    assert export_check.check_same_pixels(files, files.parent / "lines") == []


def test_page_pixels_equal_the_rendered_lines(font):
    result = export.render_raw(TEXTS[0], font)
    page = export.compose_page([result], ink_pad=0)
    x0, y0, x1, y1 = result.ink_bbox
    assert np.array_equal(page.crop(page.lines[0]), result.image[y0:y1, x0:x1])


def test_lines_share_the_right_edge_and_keep_their_order(page):
    assert len({line.box[0] + line.box[2] for line in page.lines}) == 1
    tops = [line.box[1] for line in page.lines]
    assert tops == sorted(tops)
    assert [line.text for line in page.lines] == TEXTS


def test_compose_page_rejects_bad_input(font):
    result = export.render_raw(TEXTS[0], font)
    with pytest.raises(ValueError):
        export.compose_page([])
    with pytest.raises(ValueError):
        export.compose_page([result, result], ids=["a", "a"])


def move(attribute, delta):
    def change(root):
        line = text_line(root)
        line.set(attribute, str(int(line.get(attribute)) + delta))
    return change


def reverse_baseline(root):
    x0, y0, x1, y1 = text_line(root).get("BASELINE").split()
    text_line(root).set("BASELINE", f"{x1} {y1} {x0} {y0}")


def lift_baseline(root):
    x0, y0, x1, y1 = map(int, text_line(root).get("BASELINE").split())
    text_line(root).set("BASELINE", f"{x0} {y0 - 12} {x1} {y1 - 12}")


def normalise_text(root):
    for string in root.iterfind(".//a:String", export_check.NS):
        string.set("CONTENT", unicodedata.normalize("NFD", string.get("CONTENT")))


def drop_line(root):
    block = root.find(".//a:TextBlock", export_check.NS)
    block.remove(text_line(root))


@pytest.mark.parametrize("change", [
    move("HPOS", 1), move("VPOS", -1), move("WIDTH", 3), move("HEIGHT", 5000),
    reverse_baseline, lift_baseline, normalise_text, drop_line,
], ids=["hpos", "vpos", "width", "outside", "reversed", "lifted", "nfd", "missing"])
def test_wrong_alto_is_detected(files, change):
    edit(files, change)
    assert check(files)


def test_wrong_image_size_and_missing_image_are_detected(files):
    image = Image.open(files.parent / "page.png")
    image.resize((image.width // 2, image.height // 2)).save(files.parent / "page.png")
    assert check(files)
    (files.parent / "page.png").unlink()
    assert "not found" in check(files)[0]


def test_wrong_line_files_are_detected(files):
    folder = files.parent / "lines"
    expected = {f"line_{i:03d}": text for i, text in enumerate(TEXTS, 1)}
    path = folder / "line_001.gt.txt"
    for broken in (TEXTS[0].encode("utf-8") + b"\n", b"\xef\xbb\xbf" + TEXTS[0].encode("utf-8"),
                   TEXTS[0].encode("utf-16"), TEXTS[1].encode("utf-8")):
        path.write_bytes(broken)
        assert export_check.check_line_pairs(folder, expected)
    path.unlink()
    assert "unpaired" in export_check.check_line_pairs(folder, expected)[0]


# -- direction and shaping --------------------------------------------------

def test_glyphs_run_right_to_left_over_logical_text(font):
    for text in TEXTS:
        result = export.render_raw(text, font)
        assert export_check.check_rtl(result) == []
        # The first stored character is drawn at the right end, the last at the left.
        assert result.glyphs[-1].cluster <= 1 or not result.glyphs[-1].rtl
        assert not any(0xFB50 <= ord(ch) <= 0xFDFF or 0xFE70 <= ord(ch) <= 0xFEFF for ch in result.text)


def test_reversed_glyph_order_is_detected(font):
    result = export.render_raw(TEXTS[0], font)
    result.glyphs = result.glyphs[::-1]
    assert export_check.check_rtl(result)


def test_lam_alef_is_formed(font):
    assert font.forms_lam_alef


# -- package ----------------------------------------------------------------

@pytest.fixture(scope="module")
def package(tmp_path_factory):
    if not all(path.is_file() for path in FONTS.values()):
        pytest.skip("OFL fonts not fetched (scripts/synthetic_ocr/fetch_fonts.py)")
    out = tmp_path_factory.mktemp("package")
    assert build_format_samples.main(["--out", str(out)]) == 0
    return out / SPEC["name"]


def test_package_without_kraken_does_not_claim_compatibility(package):
    readme = (package / "README.md").read_text(encoding="utf-8")
    assert "doğrulanmış değildir" in readme
    assert "Eğitim verisi değildir" in readme and "veri sızıntısı kontrolü yapılmadı" in readme
    assert json.loads((package / "checks.json").read_text(encoding="utf-8"))["kraken"] == "not run"


def test_package_contents(package):
    import hashlib
    import zipfile

    assert len(list((package / "lines").glob("*.png"))) == 10
    assert len(list((package / "lines").glob("*.gt.txt"))) == 10
    listed = {}
    for row in (package / "SHA256SUMS.txt").read_text(encoding="utf-8").splitlines():
        digest, name = row.split("  ", 1)
        listed[name] = digest
    with zipfile.ZipFile(package.with_suffix(".zip")) as archive:
        assert archive.testzip() is None
        names = {name.split("/", 1)[1] for name in archive.namelist()}
        assert names == set(listed) | {"SHA256SUMS.txt"}
        for name, digest in listed.items():
            assert hashlib.sha256(archive.read(f"{SPEC['name']}/{name}")).hexdigest() == digest


def test_kraken_report_must_belong_to_the_same_files(package, tmp_path):
    report = {"kraken": "7.0.2", "torch": "x", "python": "3.10", "system": "Linux", "passed": True,
              "samples": check_kraken.sample_hashes(package),
              "compile": {"alto": {"lines": 10, "text_identical": True}}}
    path = tmp_path / "report.json"
    path.write_text(json.dumps(report), encoding="utf-8")
    assert build_format_samples.main(["--out", str(tmp_path / "ok"), "--kraken-check", str(path)]) == 0
    report["samples"]["alto/page_001.xml"] = "0" * 64
    path.write_text(json.dumps(report), encoding="utf-8")
    assert build_format_samples.main(["--out", str(tmp_path / "bad"), "--kraken-check", str(path)]) == 1
