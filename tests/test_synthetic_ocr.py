"""
Tests for src/synthetic_ocr (rendering infrastructure only, no training data).

Font-dependent tests need an Arabic font with joining, lam-alef and the
Ottoman letters. They use SYNTHETIC_OCR_TEST_FONT if set, else the first
suitable system font found; without one they are skipped.
"""

import json
import os
from types import SimpleNamespace
from pathlib import Path

import pytest

SYNTHETIC_OCR_DEPS = ("numpy", "PIL", "yaml", "uharfbuzz", "freetype", "fontTools")
# Skip (not error) when the synthetic OCR dependencies are not installed.
for _module in SYNTHETIC_OCR_DEPS:
    pytest.importorskip(_module, reason=f"synthetic OCR dependency '{_module}' is not installed "
                                       "(pip install -r requirements/synthetic_ocr.txt)")

import numpy as np  # noqa: E402


from src.synthetic_ocr import (  # noqa: E402
    FontSpec,
    LineRenderer,
    LineSampler,
    LoadedFont,
    NormalizationConfig,
    RenderConfig,
    RenderError,
    SyntheticOCRConfig,
    inspect_text,
    load_config,
    normalize_text,
)


@pytest.mark.parametrize("source, expected", [
    ("\u064a\u0649\u0643", "\u06cc\u06cc\u06a9"),
    ("\u0627\u0653\u0622", "\u0627\u0653\u0622"),
    (" \tي\u200cك  ـَ۱۲۳!\n", " \tی\u200cک  ـَ۱۲۳!\n"),
])
def test_ottoman_training_profile(source, expected):
    path = Path(__file__).resolve().parents[1] / "configs/synthetic_ocr_ottoman_training.yaml"
    profile = load_config(path).normalization
    assert normalize_text(source, profile) == expected
    assert normalize_text(expected, profile) == expected
    assert normalize_text(source) == source.strip()
from src.synthetic_ocr.bidi import BidiError, resolve_levels, split_runs, visual_runs  # noqa: E402

OTTOMAN_LETTERS = "\u067e\u0686\u0698\u06af\u06ad\u06a9\u06cc"  # پ چ ژ گ ڭ ک ی
DEVLET = "\u062f\u0648\u0644\u062a"                             # دولت
SELAM = "\u0633\u0644\u0627\u0645"                              # سلام
DUNYA = "\u062f\u0646\u06cc\u0627"                              # دنیا

ROOT = Path(__file__).resolve().parents[1]

FONT_CANDIDATES = [
    # OFL fonts from scripts/synthetic_ocr/fetch_fonts.py, when fetched
    str(ROOT / "data" / "raw" / "fonts" / "amiri" / "Amiri-Regular.ttf"),
    str(ROOT / "data" / "raw" / "fonts" / "scheherazade_new" / "ScheherazadeNew-Regular.ttf"),
    "C:/Windows/Fonts/arial.ttf",
    "C:/Windows/Fonts/segoeui.ttf",
    "C:/Windows/Fonts/tahoma.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/noto/NotoNaskhArabic-Regular.ttf",
    "/usr/share/fonts/opentype/noto/NotoNaskhArabic-Regular.ttf",
    "/Library/Fonts/Arial Unicode.ttf",
    "/System/Library/Fonts/Supplemental/Arial Unicode.ttf",
]


def _suitable(path):
    try:
        font = LoadedFont(path)
    except Exception:
        return None
    if font.covers(OTTOMAN_LETTERS + DEVLET + "\u0644\u0627") and font.joins_arabic and font.forms_lam_alef:
        return font
    return None


@pytest.fixture(scope="module")
def font():
    paths = [os.environ["SYNTHETIC_OCR_TEST_FONT"]] if os.environ.get("SYNTHETIC_OCR_TEST_FONT") else FONT_CANDIDATES
    for path in paths:
        if Path(path).is_file():
            loaded = _suitable(path)
            if loaded is not None:
                return loaded
    pytest.skip("no Arabic font with joining, lam-alef and Ottoman letters found")


@pytest.fixture
def renderer():
    return LineRenderer(RenderConfig(), NormalizationConfig())


def levels(text, direction="rtl"):
    return resolve_levels(text, direction)


# ----------------------------------------------------------------------
# Bidi
# ----------------------------------------------------------------------

def test_pure_arabic_is_one_rtl_run():
    text = f"{DEVLET} {SELAM}"
    runs = visual_runs(text)
    assert [(r.level, r.text) for r in runs] == [(1, text)]


def test_latin_inside_rtl_line_is_ltr_and_placed_by_logical_order():
    text = f"{SELAM} Osman {DUNYA}"
    assert [(r.level, r.text) for r in split_runs(text, levels(text))] == [
        (1, f"{SELAM} "), (2, "Osman"), (1, f" {DUNYA}"),
    ]
    # Left to right on screen: the last logical run comes first.
    assert [r.text for r in visual_runs(text)] == [f" {DUNYA}", "Osman", f"{SELAM} "]


def test_neutral_between_latin_words_stays_ltr():
    text = f"{SELAM} Osman Bey {DUNYA}"
    assert "Osman Bey" in [r.text for r in visual_runs(text)]


@pytest.mark.parametrize("digits", ["1876", "\u0661\u0668\u0667\u0666", "\u06f1\u06f8\u06f7\u06f6"])
def test_numbers_in_rtl_text_are_level_two(digits):
    text = f"\u0633\u0646\u0647 {digits}"
    assert levels(text)[-len(digits):] == [2] * len(digits)
    assert levels(text)[:4] == [1, 1, 1, 1]


def test_number_separators_join_numbers():
    text = f"{SELAM} 12.5 1,000 {DUNYA}"
    runs = [r for r in visual_runs(text) if r.level == 2]
    assert [r.text for r in runs] == ["1,000", "12.5"]


def test_european_number_after_arabic_letter_becomes_arabic_number_rule_w2():
    # Level stays 2 either way; W2 only changes how separators resolve.
    text = f"{SELAM}12"
    assert levels(text) == [1, 1, 1, 1, 2, 2]


def test_number_after_latin_joins_the_latin_run():
    text = f"Osman 1876 {SELAM}"
    first = split_runs(text, levels(text))[0]
    assert first.text == "Osman 1876" and first.level == 2


def test_punctuation_and_brackets_resolve_to_rtl():
    text = f"({SELAM})\u060c {DUNYA}\u061f"
    assert set(levels(text)) == {1}


def test_trailing_whitespace_returns_to_paragraph_level():
    text = f"{SELAM} Osman   "
    assert levels(text)[-3:] == [1, 1, 1]


def test_combining_mark_follows_its_base():
    text = f"{SELAM} e\u0301"
    assert levels(text)[-2:] == [2, 2]


def test_zwnj_stays_in_the_arabic_run():
    text = "\u0633\u0646\u0647\u200c\u0633\u0646\u062f\u0647"
    assert [(r.level, r.text) for r in visual_runs(text)] == [(1, text)]


def test_ltr_base_direction():
    text = f"Osman {SELAM}"
    assert [r.text for r in visual_runs(text, "ltr")] == ["Osman ", SELAM]
    assert levels(text, "ltr") == [0] * 6 + [1] * 4


@pytest.mark.parametrize("control", ["\u202b", "\u2067", "\u202c"])
def test_explicit_embeddings_are_rejected(control):
    with pytest.raises(BidiError):
        resolve_levels(f"{SELAM}{control}x")


# ----------------------------------------------------------------------
# Normalisation (configurable; defaults map nothing)
# ----------------------------------------------------------------------

def test_default_normalisation_changes_nothing_but_outer_whitespace():
    text = "  \u0643\u062a\u0627\u0628 \u06a9\u062a\u0627\u0628  \u064a\u06cc \u0640 "
    assert normalize_text(text) == text.strip()


def test_unicode_form_and_char_map_are_applied_only_when_configured():
    decomposed = "\u0627\u0653"  # alef + madda above
    assert normalize_text(decomposed) == decomposed
    assert normalize_text(decomposed, NormalizationConfig(unicode_form="NFC")) == "\u0622"
    assert normalize_text("\u0622", NormalizationConfig(unicode_form="NFD")) == decomposed
    config = NormalizationConfig(char_map={"\u06cc": "\u064a", "\u0640": ""})
    assert normalize_text("\u0639\u0644\u06cc\u0640", config) == "\u0639\u0644\u064a"


def test_char_map_prefers_longer_sequences():
    config = NormalizationConfig(char_map={"\u0647\u0654": "\u06c0", "\u0647": "H"})
    assert normalize_text("\u0647\u0654\u0647", config) == "\u06c0H"


def test_whitespace_collapsing_is_optional():
    assert normalize_text("a  b") == "a  b"
    assert normalize_text("a \t b", NormalizationConfig(collapse_whitespace=True)) == "a b"


def test_presentation_forms_are_refused_by_default():
    with pytest.raises(RenderError) as error:
        normalize_text("\ufefb")  # LAM WITH ALEF ISOLATED FORM
    assert error.value.code == "presentation_form"
    assert normalize_text("\ufefb", NormalizationConfig(presentation_forms="allow")) == "\ufefb"


def test_bidi_controls_are_refused_or_stripped():
    with pytest.raises(RenderError) as error:
        normalize_text(f"{SELAM}\u200f")
    assert error.value.code == "unsupported_bidi_control"
    assert normalize_text(f"{SELAM}\u200f", NormalizationConfig(bidi_controls="strip")) == SELAM


def test_empty_text_is_refused():
    with pytest.raises(RenderError) as error:
        normalize_text("   ")
    assert error.value.code == "empty_text"


def test_inspection_reports_conventions_without_changing_text():
    text = "\u064a\u06cc \u0643\u06a9 \u06d5 1\u0661\u06f1 \u0640 \u200c\u0627\u0653"
    codes = {finding.code for finding in inspect_text(text)}
    assert {"mixed_yeh", "mixed_kaf", "ae_letter", "mixed_digits", "tatweel", "zwnj", "not_nfc"} <= codes
    assert inspect_text(DEVLET) == []


# ----------------------------------------------------------------------
# Configuration
# ----------------------------------------------------------------------

def test_config_defaults_and_point_size():
    config = SyntheticOCRConfig.from_dict({})
    assert config.render.size_px == 32.0 and config.normalization.char_map == {}
    assert RenderConfig(font_size_pt=12, dpi=300).size_px == pytest.approx(50.0)


@pytest.mark.parametrize("data", [
    {"unknown": 1},
    {"render": {"font_size": 10}},
    {"render": {"padding_px": [1, 2, 3]}},
    {"render": {"foreground": 200, "background": 100}},
    {"render": {"height_mode": "tight"}},
    {"normalization": {"unicode_form": "NFKC"}},
    {"normalization": {"char_map": {"": "x"}}},
    {"seed": -1},
    {"fonts": [{"path": "a.ttf", "weight": 0}]},
])
def test_invalid_config_is_rejected(data):
    with pytest.raises((ValueError, TypeError)):
        SyntheticOCRConfig.from_dict(data)


def test_yaml_config_resolves_relative_font_paths(tmp_path):
    (tmp_path / "cfg.yaml").write_text(
        "seed: 7\nfonts:\n  - fonts/a.ttf\n  - {path: b.ttf, weight: 2}\n"
        "render: {font_size_px: 40}\nnormalization: {unicode_form: NFC}\n",
        encoding="utf-8",
    )
    config = load_config(tmp_path / "cfg.yaml")
    assert config.seed == 7 and config.render.size_px == 40
    assert [Path(f.path) for f in config.fonts] == [tmp_path / "fonts" / "a.ttf", tmp_path / "b.ttf"]
    assert config.fonts[1].weight == 2 and config.fonts[0].name == "a"


def test_repository_config_loads():
    config = load_config(Path(__file__).resolve().parents[1] / "configs" / "synthetic_ocr.yaml")
    assert config.normalization.unicode_form is None and config.normalization.char_map == {}


# ----------------------------------------------------------------------
# Fonts and shaping
# ----------------------------------------------------------------------

def test_font_covers_ottoman_letters_and_joins(font):
    assert font.missing_codepoints(OTTOMAN_LETTERS) == []
    assert font.joins_arabic and font.forms_lam_alef


def test_missing_font_file():
    with pytest.raises(FileNotFoundError):
        LoadedFont("does/not/exist.ttf")


def test_uncovered_character_is_reported(font, renderer):
    candidates = ["\U0001EE00", "\u08be", "\U00010E60", "\uA9C1"]
    missing = next((ch for ch in candidates if ord(ch) not in font.cmap), None)
    if missing is None:
        pytest.skip("font covers all candidate characters")
    assert font.missing_codepoints(DEVLET + missing) == [missing]
    with pytest.raises(RenderError) as error:
        renderer.render(DEVLET + missing, font)
    assert error.value.code == "font_coverage"


def test_default_ignorables_need_no_glyph(font):
    assert font.missing_codepoints("\u0628\u200c\u0628\u200d") == []


def test_joining_forms_differ_from_isolated(font):
    # Whole clusters are compared: some fonts draw beh as a dotless body plus a dot.
    isolated = font.cluster_glyphs("\u0628")[0]
    clusters = font.cluster_glyphs("\u0628\u0628\u0628")
    forms = [clusters[i] for i in sorted(clusters)]
    assert forms[0] != isolated                      # initial form, not isolated
    assert len(set(forms)) >= 2                      # fonts may share medial/initial glyphs


def test_lam_alef_is_a_ligature_or_special_lam_form(font):
    infos, _ = font.shape("\u0644\u0627", 32, "rtl")
    if len(infos) == 1:
        assert font.has_lam_alef_ligature
    else:
        lam_before_alef = min(infos, key=lambda i: i.cluster).codepoint
        lam_before_beh = min(font.shape("\u0644\u0628", 32, "rtl")[0], key=lambda i: i.cluster).codepoint
        assert lam_before_alef != lam_before_beh


def test_rtl_glyphs_come_out_in_visual_order(font, renderer):
    result = renderer.render("\u0627\u0628", font)  # alef, beh
    by_cluster = {g.cluster: g.x for g in result.glyphs}
    assert by_cluster[0] > by_cluster[1]  # first logical letter is rightmost


def test_latin_run_is_placed_right_of_following_arabic(font, renderer):
    if not font.covers("Osman"):
        pytest.skip(f"{font.name} has no Latin letters")
    result = renderer.render(f"Osman {SELAM}", font)
    latin_x = min(g.x for g in result.glyphs if g.cluster < 5)
    arabic_x = max(g.x for g in result.glyphs if g.cluster >= 6)
    assert latin_x > arabic_x
    # The space between L and R resolves to the embedding (RTL) direction.
    assert [text for _, text in result.runs] == [f" {SELAM}", "Osman"]


def test_digits_keep_left_to_right_order(font, renderer):
    result = renderer.render("\u0633\u0646\u0647 1876", font)
    digits = sorted((g for g in result.glyphs if g.cluster >= 4), key=lambda g: g.x)
    assert [g.cluster for g in digits] == [4, 5, 6, 7]


# ----------------------------------------------------------------------
# Rendering and checks
# ----------------------------------------------------------------------

def test_render_produces_ink_inside_margins(font, renderer):
    result = renderer.render(f"{DEVLET} {OTTOMAN_LETTERS}", font)
    image = result.image
    assert image.dtype == np.uint8 and image.ndim == 2
    assert image.min() < 128 and image.max() == 255
    x0, y0, x1, y1 = result.ink_bbox
    assert 0 < x0 < x1 < result.width and 0 < y0 < y1 < result.height
    assert 0 < result.baseline_y < result.height
    assert result.text == f"{DEVLET} {OTTOMAN_LETTERS}"


def test_stored_text_is_logical_order_and_not_presentation_forms(font, renderer):
    result = renderer.render("\u0644\u0627 \u0628\u0628", font)
    assert result.text == "\u0644\u0627 \u0628\u0628"
    assert not any(0xFB50 <= ord(ch) <= 0xFEFF for ch in result.text)


def test_font_metrics_height_is_constant_per_font_and_size(font, renderer):
    heights = {renderer.render(text, font).height for text in (DEVLET, "\u0627", "\u0628\u0650\u0633\u0652\u0645\u0650")}
    assert len(heights) == 1


def test_ink_height_mode_is_tight_but_keeps_the_baseline(font):
    renderer = LineRenderer(RenderConfig(height_mode="ink", padding_px=[3, 3, 3, 3]))
    result = renderer.render("\u0627", font)
    # The box is tight around the glyph bitmaps; a bitmap may carry one empty
    # or faint (below ink_coverage) edge row, so the ink can start a row lower.
    x0, y0, x1, y1 = result.ink_bbox
    assert (result.image[:3] == 255).all()
    assert 3 <= y0 <= 4
    assert 3 <= result.height - max(y1, result.baseline_y) <= 4


def test_rendering_is_deterministic(font, renderer):
    a = renderer.render(f"{DEVLET} 1876", font)
    b = renderer.render(f"{DEVLET} 1876", font)
    assert np.array_equal(a.image, b.image)


def test_missing_glyph_after_shaping_is_rejected(font, renderer, monkeypatch):
    # Simulate a font whose cmap claims a character but whose shaping yields .notdef.
    original = font.shape

    def notdef_for_beh(text, *args, **kwargs):
        infos, positions = original(text, *args, **kwargs)
        infos = [
            SimpleNamespace(codepoint=0 if text[info.cluster] == "\u0628" else info.codepoint,
                            cluster=info.cluster)
            for info in infos
        ]
        return infos, positions

    monkeypatch.setattr(font, "shape", notdef_for_beh)
    with pytest.raises(RenderError) as error:
        renderer.render("\u0627\u0628", font)
    assert error.value.code == "missing_glyph" and error.value.details["characters"] == ["\u0628"]


def test_invisible_text_is_blank(font, renderer):
    with pytest.raises(RenderError) as error:
        renderer.render("\u200c", font)
    assert error.value.code == "blank_image"


def test_too_little_ink_is_blank(font):
    renderer = LineRenderer(RenderConfig(min_ink_pixels=10_000))
    with pytest.raises(RenderError) as error:
        renderer.render(".", font)
    assert error.value.code == "blank_image"


def test_ink_touching_the_border_is_clipped(font):
    # A tight box with no padding puts ink on the top row in every font.
    renderer = LineRenderer(RenderConfig(height_mode="ink", padding_px=[0, 0, 0, 0]))
    with pytest.raises(RenderError) as error:
        renderer.render(DEVLET, font)
    assert error.value.code == "clipped"


def test_marks_above_the_line_box_are_clipped(font):
    # Stacked marks exceed the font ascender: with no top padding they leave the box.
    renderer = LineRenderer(RenderConfig(padding_px=[8, 0, 8, 8], min_margin_px=0))
    stacked = "\u0644" + "\u064e\u0651" * 6
    with pytest.raises(RenderError) as error:
        renderer.render(stacked, font)
    assert error.value.code == "clipped"


def test_too_wide_line_is_rejected(font):
    renderer = LineRenderer(RenderConfig(max_width_px=50))
    with pytest.raises(RenderError) as error:
        renderer.render(DEVLET * 10, font)
    assert error.value.code == "too_wide"


def test_non_joining_font_is_rejected_when_required(font, renderer, monkeypatch):
    monkeypatch.setattr(type(font), "joins_arabic", property(lambda self: False))
    with pytest.raises(RenderError) as error:
        renderer.render(DEVLET, font)
    assert error.value.code == "no_arabic_joining"
    if font.covers("Osman"):
        assert renderer.render("Osman", font).width > 0  # Latin-only lines are unaffected


def test_colors_are_applied(font, renderer):
    result = renderer.render(DEVLET, font, foreground=40, background=220)
    assert result.image.max() == 220 and result.image.min() >= 40


def test_save_png_and_metadata(font, renderer, tmp_path):
    result = renderer.render(DEVLET, font)
    result.save_png(tmp_path / "a.png")
    from PIL import Image

    with Image.open(tmp_path / "a.png") as image:
        assert image.size == (result.width, result.height) and image.mode == "L"
    meta = json.loads(json.dumps(result.metadata(), ensure_ascii=False))
    assert meta["text"] == DEVLET and meta["runs"] == [[1, DEVLET]]


# ----------------------------------------------------------------------
# Seeded sampling
# ----------------------------------------------------------------------

def _sampler(font, seed, **render):
    render = {"size_jitter": 0.2, "padding_jitter_px": 4, "foreground_jitter": 30,
              "background_jitter": 20, "background": 230, **render}
    config = SyntheticOCRConfig(
        fonts=[FontSpec(path=font.spec.path)],
        render=RenderConfig(**render),
        seed=seed,
    )
    return LineSampler(config, fonts=[font])


def test_same_seed_gives_identical_samples(font):
    a, b = _sampler(font, 3), _sampler(font, 3)
    assert [a.params(i) for i in range(5)] == [b.params(i) for i in range(5)]
    assert np.array_equal(a.render(DEVLET, 2).image, b.render(DEVLET, 2).image)


def test_different_seeds_differ(font):
    a, b = _sampler(font, 3), _sampler(font, 4)
    assert [a.params(i) for i in range(5)] != [b.params(i) for i in range(5)]


def test_sample_params_do_not_depend_on_call_order(font):
    sampler = _sampler(font, 9)
    later = sampler.params(7)
    for i in range(7):
        sampler.params(i)
    assert sampler.params(7) == later


def test_sampled_values_stay_in_range(font):
    sampler = _sampler(font, 1)
    for i in range(50):
        p = sampler.params(i)
        assert 32 * 0.8 <= p.size_px <= 32 * 1.2
        assert all(0 <= v <= 16 for v in p.padding)
        assert 0 <= p.foreground < p.background <= 255


def test_font_weights_are_respected(font):
    config = SyntheticOCRConfig(
        fonts=[FontSpec(path=font.spec.path, name="a", weight=1), FontSpec(path=font.spec.path, name="b", weight=9)],
        seed=5,
    )
    sampler = LineSampler(config, fonts=[LoadedFont(spec) for spec in config.fonts])
    picks = [sampler.params(i).font_index for i in range(400)]
    assert 0.8 < picks.count(1) / len(picks) < 0.97


def test_sampler_needs_fonts():
    with pytest.raises(ValueError):
        LineSampler(SyntheticOCRConfig(), fonts=[])


def test_sample_script_writes_images_and_manifest(font, tmp_path):
    from scripts.synthetic_ocr import render_samples

    out = tmp_path / "samples"
    assert render_samples.main(["--font", font.spec.path, "--out", str(out), "--seed", "1"]) == 0
    rows = [json.loads(line) for line in (out / "samples.jsonl").read_text(encoding="utf-8").splitlines()]
    rejected = [json.loads(line) for line in (out / "rejected.jsonl").read_text(encoding="utf-8").splitlines()]
    # Lines with characters the font lacks are rejected, never drawn with a substitute.
    assert len(rows) + len(rejected) == len(render_samples.TEST_LINES)
    assert all(row["code"] == "font_coverage" for row in rejected)
    assert all((out / row["file"]).is_file() for row in rows)
    assert (out / "preview.png").is_file()
    expected = [text for _, text in render_samples.TEST_LINES if font.covers(text.replace("\u200c", ""))]
    assert [row["text"] for row in rows] == expected
