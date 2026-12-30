"""Small generated fixtures only. No model or dataset access."""
import json
import sys
from types import SimpleNamespace
from xml.etree import ElementTree as ET

import numpy as np
import pytest
from PIL import Image

from scripts.image_enhancement import evaluate_ocr_v5 as ev
from scripts.image_enhancement.v5_engine import mapped_boxes, prepare
from scripts.image_enhancement.v5_manifest import checked_lines, load_pages
from scripts.image_enhancement.v5_metrics import compare, normalizer, score
from src.image_enhancement.dewarp import Field


@pytest.fixture(autouse=True)
def optional_rss(monkeypatch):
    try:
        import psutil
    except ImportError:
        process = SimpleNamespace(memory_info=lambda: SimpleNamespace(rss=1024))
        monkeypatch.setitem(sys.modules, "psutil", SimpleNamespace(Process=lambda: process))


@pytest.fixture
def config():
    return ev.base.load_config(ev.base.ROOT/"configs/ocr_evaluation_v5.yaml")


@pytest.fixture
def manifest(tmp_path):
    image = np.full((100, 200, 3), 210, np.uint8)
    image[20:30, 110:165] = [44, 22, 11]
    Image.fromarray(image).save(tmp_path/"image.png")
    (tmp_path/"ref").write_bytes("ك\nي".encode())
    lines = [dict(id="right", box=[100, 15, 190, 40]), dict(id="left", box=[10, 2, 80, 42])]
    (tmp_path/"lines").write_text(json.dumps(lines))
    paths = dict(image="image.png", reference="ref", lines="lines")
    row = dict(document="d", page="p", source="book", split="development", kind="manuscript",
               leaves=2, sha256={k: ev.base.sha256_file(tmp_path/v) for k, v in paths.items()}, **paths)
    path = tmp_path/"manifest.json"
    path.write_text(json.dumps([row]))
    return path


@pytest.mark.parametrize("problem", ["id", "source", "document", "image", "sha", "missing", "empty", "split"])
def test_invalid_manifest(manifest, problem):
    row, = json.loads(manifest.read_text())
    rows = [row]
    if problem in ("id", "source", "document", "image"):
        other = dict(row, document="other", page="q", source="other", split="train")
        if problem == "id":
            other = row
        elif problem != "image":
            other[problem] = row[problem]
        rows.append(other)
    elif problem == "sha":
        row["sha256"]["reference"] = "bad"
    elif problem == "missing":
        row["reference"] = "missing"
    elif problem == "split":
        row["split"] = "unknown"
    else:
        ref = manifest.parent/"ref"
        ref.write_text(" ")
        row["sha256"]["reference"] = ev.base.sha256_file(ref)
    manifest.write_text(json.dumps(rows))
    with pytest.raises((ValueError, FileNotFoundError)):
        load_pages(manifest, "development", "A")


@pytest.mark.parametrize("box", [[-1, 0, 2, 3], [1, 3, 1, 4], [1, 3, 4, 101], [1.1, 2, 3, 4]])
def test_bad_coordinates(manifest, box):
    path = manifest.parent/"lines"
    path.write_text(json.dumps([dict(id="line", box=box)]))
    with pytest.raises(ValueError):
        checked_lines(path, (100, 200))


def test_alto(manifest):
    path = manifest.parent/"page.xml"
    path.write_text('<alto xmlns="urn:alto"><Page WIDTH="200" HEIGHT="100">'
                    '<TextLine ID="r" HPOS="102" VPOS="7" WIDTH="16" HEIGHT="20" '
                    'BASELINE="102 22 118 21"/></Page></alto>')
    line, = checked_lines(path, (100, 200))
    assert line["box"] == [102, 7, 118, 27] and line["baseline"][0] == (102, 22)


def test_mapping():
    field = Field((41, 20), np.array([0, 20, 40]), np.array([[0]*20, [4]*20, [0]*20]),
                  np.array([]), 1., "applied")
    assert mapped_boxes([dict(id="r", box=[1, 24, 20, 29])], field) == [
        dict(id="r", box=[1, 20, 20, 26])]


def test_normalization(config):
    text = "  يىك\u200cَ!\r\ne\u0301 "
    assert normalizer(config)(text) == text
    assert score("a\r\nb", "a\nb", normalizer(config))["deletions"] == 1
    config["policy"] = "nfc"
    assert normalizer(config)(text) == "يىك\u200cَ! é"
    config["policy"] = "custom"
    with pytest.raises(ValueError):
        normalizer(config)
    config["custom"].update(approved_by="fixture", remove_punctuation=True, remove_zwnj=True,
                            remove_harakat=True, character_map={"ي": "ی", "ى": "ی", "ك": "ک"})
    assert score("يىك\u200cَ!", "ییک", normalizer(config))["cer"] == 0


def test_edit_counts(config):
    norm = normalizer(config)
    a = score("abc def", "abc deg h", norm)
    assert (a["char_errors"], a["substitutions"], a["insertions"]) == (3, 1, 2)
    assert a["cer"] == 3/7 and a["wer"] == 1
    assert score("abc", "", norm)["deletions"] == 3


class MockEngine:
    def segment(self, image, leaves):
        assert leaves == 2
        return [dict(id="right", box=[100, 15, 190, 40]), dict(id="left", box=[10, 2, 80, 42])], 3

    def predict(self, image, lines, experiment):
        assert [r["id"] for r in lines] == ["right", "left"]
        return ["ك", "ي"]


@pytest.mark.parametrize("experiment", ["A", "B"])
def test_matrix(config, experiment, manifest, tmp_path):
    pages = load_pages(manifest, "development", experiment)
    assert [p["name"] for p in config["pipelines"]] == [
        "raw", "current_auto", "manuscript_gray", "illumination", "guided", "e5",
        "e5_multi", "e5_trust", "e5_regional", "dewarp", "dewarp_e5"]
    result = ev.run(pages, config, experiment, MockEngine(), tmp_path)
    for row in result["pages"]:
        if experiment == "A" and row["method"] == "current_auto":
            assert row["status"] == "unsupported"
        else:
            assert row["status"] == "ok", row
            assert row["cer"] == 0
    raw = result["pages"][0]
    assert np.array_equal(np.asarray(Image.open(tmp_path/raw["image"])),
                          np.asarray(Image.open(pages[0]["image"])))
    if experiment == "B":
        assert raw["segmentation"]["recall"] == 1 and raw["segmentation_delta"] == 1
        assert "segmentation" not in result["pages"][1]
    raw["reference"] = "<script>"
    ev.write_report(tmp_path, dict(result, status="mock"))
    for filename in ["index.html", "result.json", "pages.csv", "summary.csv", "documents.csv", "lines.csv"]:
        assert (tmp_path/filename).stat().st_size
    assert "<script>" not in (tmp_path/"index.html").read_text(encoding="utf8")


def test_raw_bypasses_pipeline(config):
    assert prepare(None, config["pipelines"][0]) == (None, None, "identity")


def test_failed_call(manifest, config, tmp_path):
    class Failure(MockEngine):
        def predict(self, *args):
            raise RuntimeError("fixture")
    config["pipelines"] = config["pipelines"][:1]
    result = ev.run(load_pages(manifest, "development", "B"), config, "B", Failure(), tmp_path)
    assert result["pages"][0]["status"] == "technical_error"
    assert "cer" not in result["summary"][0]


def test_pairing(config):
    config.update(bootstrap_min_documents=2, bootstrap_samples=100, pipelines=config["pipelines"][:2])
    rows = []
    for method in ("raw", "current_auto"):
        for doc, ref in enumerate(("a", "abc")):
            hyp = "" if doc == 0 and method == "raw" else ref
            rows.append(dict(score(ref, hyp, normalizer(config)), document=doc, method=method,
                             status="ok", peak_rss_mb=10, total_seconds=2, preprocess_seconds=1, ocr_seconds=1))
    stats, _ = compare(rows, config)
    assert stats[0]["cer"] == .25 and stats[0]["macro_cer"] == .5
    assert stats[1]["delta_cer"] == -.25 and stats[1]["cer_changes"]["improved"] == 1
    assert stats[1]["ci95_delta"] == compare(rows, config)[0][1]["ci95_delta"]
    rows[0]["status"] = "technical_error"
    assert compare(rows, config)[0][1]["paired_documents"] == 1


def test_missing_components(tmp_path, config):
    out = tmp_path/"check"
    import yaml
    config.update(reader=str(tmp_path/"no-model"), manifest=str(tmp_path/"no-data"))
    path = tmp_path/"config.yml"
    path.write_text(yaml.safe_dump(config))
    assert ev.main(["--config", str(path), "--experiment", "B", "--out", str(out), "--execute"]) == 2
    report = json.loads((out/"preflight.json").read_text(encoding="utf8"))
    assert len(report["errors"]) >= 4 and not (out/"result.json").exists()
    with pytest.raises(SystemExit):
        ev.main(["--experiment", "A", "--out", str(out), "--split", "test"])


def test_cleaner_contract_and_rtl(monkeypatch):
    engine = ev.KrakenEngine.__new__(ev.KrakenEngine)
    engine.reader, engine.segmenter = object(), object()
    image = Image.new("L", (200, 100))

    def segment(im, **kwargs):
        assert kwargs["text_direction"] == "horizontal-rl" and kwargs["model"] is engine.segmenter
        return SimpleNamespace(lines=[1, 2, 3])

    def clean(xml, png, options):
        assert png.exists() and len(ET.parse(xml).findall(".//TextLine")) == 3
        assert options["cift_sayfa_sira"] == "sag_once"
        root = ET.Element("alto")
        for key, x in [("r", 120), ("l", 15)]:
            line = ET.SubElement(root, "TextLine", ID=key, HPOS=str(x), VPOS="5",
                                 WIDTH="20", HEIGHT="10", BASELINE=f"{x} 12 {x+20} 12")
            ET.SubElement(ET.SubElement(line, "Shape"), "Polygon",
                          POINTS=f"{x} 5 {x+20} 5 {x+20} 15 {x} 15")
        return ET.ElementTree(root), dict(cift_sayfa=True, blok_adlari=["sag_sayfa", "sol_sayfa"], yeni=2)

    def predict(reader, im, bounds, bidi_reordering):
        assert reader is engine.reader and bidi_reordering == "R"
        assert bounds.type == "baselines" and bounds.text_direction == "horizontal-rl"
        return [SimpleNamespace(id=line.id, prediction=line.id) for line in bounds.lines]

    monkeypatch.setitem(sys.modules, "kraken", SimpleNamespace(blla=SimpleNamespace(segment=segment)))
    xml = "<alto><TextLine/><TextLine/><TextLine/></alto>"
    monkeypatch.setitem(sys.modules, "kraken.serialization", SimpleNamespace(serialize=lambda *a, **kw: xml))
    monkeypatch.setitem(sys.modules, "kraken.containers", SimpleNamespace(
        Segmentation=SimpleNamespace, BBoxLine=SimpleNamespace, BaselineLine=SimpleNamespace))
    monkeypatch.setitem(sys.modules, "kraken.rpred", SimpleNamespace(rpred=predict))
    engine.cleaner = SimpleNamespace(AYARLAR={}, sayfa_duzelt=clean)
    lines, count = engine.segment(image, 2)
    assert count == 3 and engine.predict(image, lines, "B") == ["r", "l"]
    with pytest.raises(ValueError, match="leaf mismatch"):
        engine.segment(image, 1)


def test_ambiguous_empty_prediction(manifest, config, tmp_path):
    import logging

    class WarningEngine(MockEngine):
        def predict(self, *args):
            logging.getLogger("kraken.rpred").warning("extraction failed")
            return ["", "ي"]

    config["pipelines"] = config["pipelines"][:1]
    result = ev.run(load_pages(manifest, "development", "A"), config, "A", WarningEngine(), tmp_path)
    row, = result["pages"]
    assert row["status"] == "technical_error"
    assert row["recognition_warnings"] == ["extraction failed"]
    assert "cer" not in row


def test_curved_interior_and_neighbour():
    from scripts.image_enhancement.v5_engine import Unsupported
    # Both corners are stationary. Only the middle of the line moves up.
    curve = np.minimum(np.arange(21), np.arange(20, -1, -1)) * .4
    field = Field((41, 21), np.array([0, 20, 40]), np.stack([curve*0, curve, curve*0]),
                  np.array([]), 1., "applied")
    lines = [dict(id="a", box=[0, 10, 21, 22]), dict(id="b", box=[0, 24, 21, 30])]
    assert mapped_boxes(lines[1:], field)[0]["box"] == [0, 20, 21, 30]
    with pytest.raises(Unsupported, match="overlapping"):
        mapped_boxes(lines, field)


def test_coverage_common_and_escaping(config, manifest, tmp_path, monkeypatch):
    import csv
    import copy
    original = load_pages(manifest, "development", "A")[0]
    pages = [dict(copy.deepcopy(original), document=d, page=p)
             for d, p in [("a", "1"), ("a", "2"), ("b", "1"), ("c", "1"), ("d", "1")]]
    config["pipelines"] = config["pipelines"][:4]
    prepare_real = ev.prepare

    def no_auto(path, pipeline):
        if pipeline.get("profile") == "auto":
            pytest.fail("auto preprocessing must be blocked")
        return prepare_real(path, pipeline)

    monkeypatch.setattr(ev, "prepare", no_auto)
    result = ev.run(pages, config, "A", MockEngine(), tmp_path)
    for r in result["pages"]:
        if (r["document"], r["page"], r["method"]) in {
                ("a", "2", "raw"), ("b", "1", "illumination"), ("c", "1", "manuscript_gray")}:
            r.update(status="technical_error", error="<script>error</script>")
    result["pages"][0]["prediction"] = "<script>bad</script>"
    result["summary"], result["documents"] = compare(result["pages"], config)
    for r in result["summary"]:
        r.update(experiment="A", policy="raw", rules={})
    raw, auto, gray, light = result["summary"]
    assert raw["successful_documents"] == 3 and raw["successful_pages"] == 4
    assert auto["unsupported_pages"] == 5 and auto["paired_coverage"] == 0
    assert gray["technical_errors"] == 1 and gray["document_success_rate"] == .75
    assert gray["page_success_rate"] == .8 and gray["paired_coverage"] == .5
    assert gray["excluded_documents"]["a"][0]["method"] == "raw"
    assert light["paired_documents"] == 2 and light["common_documents"] == ["d"]
    assert raw["common_cer"] == gray["common_macro_wer"] == 0
    assert len([d for d in result["documents"] if d["method"] == "illumination"
                and d["document"] == "a"]) == 1
    ev.write_report(tmp_path, dict(result, status="mock"))
    with (tmp_path/"summary.csv").open(encoding="utf-8-sig") as f:
        assert list(csv.DictReader(f))[2]["paired_coverage"] == "0.5"
    html = (tmp_path/"index.html").read_text(encoding="utf8")
    assert "<script>" not in html and "&lt;script&gt;bad" in html and "50.0%" in html


def test_cleaner_error_and_successful_empty(config, manifest, tmp_path):
    class Broken(MockEngine):
        def segment(self, *args):
            raise ValueError("cleaner failure")

    class Empty(MockEngine):
        def segment(self, *args):
            return [], 0

        def predict(self, *args):
            return []

    config["pipelines"] = config["pipelines"][:1]
    pages = load_pages(manifest, "development", "B")
    bad = ev.run(pages, config, "B", Broken(), tmp_path)["summary"][0]
    assert bad["technical_errors"] == 1 and "cer" not in bad
    empty = ev.run(pages, config, "B", Empty(), tmp_path)["summary"][0]
    assert empty["deletions"] == 3 and empty["cer"] == empty["wer"] == 1
