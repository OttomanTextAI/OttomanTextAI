"""
Tests for src/synthetic_ocr/augment.py: seeded, independent, mild operations,
correct geometry for baseline/polygon, and post-augmentation checks.

Most tests use a synthetic RenderResult (no font needed); one end-to-end test
uses a real font when one is available.
"""

import sys
from pathlib import Path

import pytest

SYNTHETIC_OCR_DEPS = ("numpy", "PIL", "yaml", "uharfbuzz", "freetype", "fontTools", "cv2")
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
    SyntheticOCRConfig,
)
from src.synthetic_ocr.augment import (  # noqa: E402
    LEVELS,
    OPERATIONS,
    AugmentationConfig,
    Augmenter,
    rotation_matrix,
)
from src.synthetic_ocr.render import RenderResult  # noqa: E402


def fake_line(width=240, height=60, baseline_y=40, fg=0, bg=255):
    """A line image with a few 'strokes' (rectangles) sitting on a baseline."""
    image = np.full((height, width), bg, np.uint8)
    x = 20
    rng = np.random.default_rng(0)
    while x < width - 30:
        w = int(rng.integers(6, 14))
        top = baseline_y - int(rng.integers(8, 22))
        image[top:baseline_y + 1, x:x + 3] = fg          # vertical stroke
        image[baseline_y - 2:baseline_y + 1, x:x + w] = fg  # connecting stroke
        x += w + 4
    ys, xs = np.nonzero(image < (fg + bg) / 2)
    x0, y0, x1, y1 = int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1
    return RenderResult(
        image=image, text="test", font_name="fake", font_path="fake.ttf", size_px=32.0,
        baseline_y=baseline_y, ink_bbox=(x0, y0, x1, y1), runs=[], glyphs=[], padding=(12, 8, 12, 8),
        foreground=fg, background=bg, warnings=[], params=None,
        baseline=[(float(x0), float(baseline_y)), (float(x1 - 1), float(baseline_y))],
        polygon=[(float(x0), float(y0)), (float(x1 - 1), float(y0)), (float(x1 - 1), float(y1 - 1)),
                 (float(x0), float(y1 - 1))],
    )


def only(op, level="low", **params):
    """Config with one operation forced on and all others off."""
    operations = {name: {"enabled": False} for name in OPERATIONS}
    operations[op] = {"enabled": True, "probability": 1.0, **params}
    return AugmentationConfig(enabled=True, level=level, operations=operations)


# --- configuration -----------------------------------------------------------

def test_disabled_by_default_and_low_level():
    config = AugmentationConfig()
    assert config.enabled is False and config.level == "low"
    assert SyntheticOCRConfig.from_dict({}).augmentation_config().enabled is False


def test_repository_config_has_valid_augmentation_section():
    from src.synthetic_ocr import load_config

    config = load_config(ROOT / "configs" / "synthetic_ocr.yaml")
    augmentation = config.augmentation_config()
    assert augmentation.enabled is False and augmentation.level == "low"


@pytest.mark.parametrize("data", [
    {"level": "high"},
    {"operations": {"warp": {}}},
    {"operations": {"skew": {"max_degrees": 5}}},
    {"operations": {"blur": {"sigma": [0.5, 3.0]}}},
    {"operations": {"noise": {"sigma": [0, 40]}}},
    {"operations": {"spots": {"strength": [0.1, 0.9]}}},
    {"operations": {"ink": {"kernel": [2, 5]}}},
    {"operations": {"ink": {"modes": ["smear"]}}},
    {"operations": {"blur": {"probability": 1.5}}},
    {"operations": {"blur": {"radius": 2}}},
    {"unknown": 1},
])
def test_excessive_or_unknown_settings_are_rejected(data):
    with pytest.raises(ValueError):
        AugmentationConfig.from_dict(data)
    with pytest.raises(ValueError):
        SyntheticOCRConfig.from_dict({"augmentation": data})


def test_level_presets_stay_within_hard_limits():
    for level in LEVELS:
        resolved = AugmentationConfig(level=level).resolved
        assert resolved["skew"]["max_degrees"] <= 2.0
        assert resolved["blur"]["sigma"][1] <= 1.5
    assert LEVELS["low"]["skew"]["max_degrees"] <= LEVELS["medium"]["skew"]["max_degrees"]
    assert LEVELS["low"]["noise"]["sigma"][1] <= LEVELS["medium"]["noise"]["sigma"][1]


# --- reproducibility and independence -----------------------------------------

def test_same_seed_and_index_give_identical_output():
    line = fake_line()
    config = AugmentationConfig(enabled=True, level="medium")
    a = Augmenter(config, seed=7).augment(line, 3)
    b = Augmenter(config, seed=7).augment(line, 3)
    assert np.array_equal(a.image, b.image)
    assert a.operations == b.operations and a.baseline == b.baseline


def test_different_index_or_seed_changes_output():
    line = fake_line()
    config = AugmentationConfig(enabled=True, level="medium",
                                operations={op: {"probability": 1.0} for op in OPERATIONS})
    base = Augmenter(config, seed=7).augment(line, 3).image
    assert not np.array_equal(base, Augmenter(config, seed=7).augment(line, 4).image)
    assert not np.array_equal(base, Augmenter(config, seed=8).augment(line, 3).image)


def test_operation_parameters_do_not_depend_on_other_operations():
    everything = AugmentationConfig(enabled=True, level="medium",
                                    operations={op: {"probability": 1.0} for op in OPERATIONS})
    no_skew = AugmentationConfig(enabled=True, level="medium",
                                 operations={**{op: {"probability": 1.0} for op in OPERATIONS},
                                             "skew": {"enabled": False}})
    with_all = dict(Augmenter(everything, seed=5).plan(11))
    without = dict(Augmenter(no_skew, seed=5).plan(11))
    assert "skew" in with_all and "skew" not in without
    for op in OPERATIONS:
        if op != "skew":
            assert with_all[op] == without[op]


def test_disabling_an_operation_keeps_the_others_identical():
    line = fake_line()
    noise_only = Augmenter(only("noise"), seed=3).augment(line, 1).image
    operations = {name: {"enabled": False} for name in OPERATIONS}
    operations["noise"] = {"probability": 1.0}
    operations["blur"] = {"enabled": False, "probability": 1.0, "sigma": [1.0, 1.4]}
    same = Augmenter(AugmentationConfig(enabled=True, operations=operations), seed=3).augment(line, 1).image
    assert np.array_equal(noise_only, same)


# --- each operation ------------------------------------------------------------

@pytest.mark.parametrize("op", OPERATIONS)
@pytest.mark.parametrize("level", ["low", "medium"])
def test_each_operation_alone_is_mild_and_recorded(op, level):
    line = fake_line()
    result = Augmenter(only(op, level), seed=1).augment(line, 2)
    assert [item["op"] for item in result.operations] == [op]
    assert result.operations[0]["params"]
    meta = result.metadata()
    assert meta["augmentation"]["operations"][0]["op"] == op
    assert meta["augmentation"]["level"] == level and meta["augmentation"]["seed"] == 1
    if op != "skew":
        assert result.image.shape == line.image.shape
        # Still close to the original: no heavy distortion.
        diff = np.abs(result.image.astype(int) - line.image.astype(int))
        assert diff.mean() < 25


def test_no_operation_means_no_change():
    line = fake_line()
    operations = {name: {"enabled": False} for name in OPERATIONS}
    result = Augmenter(AugmentationConfig(enabled=True, operations=operations), seed=1).augment(line, 0)
    assert result.operations == [] and np.array_equal(result.image, line.image)
    assert result.baseline == line.baseline and result.polygon == line.polygon


def test_ink_thicken_darkens_and_thin_lightens():
    line = fake_line()
    thick = Augmenter(only("ink", modes=["thicken"]), seed=1).augment(line, 0).image
    thin = Augmenter(only("ink", modes=["thin"]), seed=1).augment(line, 0).image
    assert thick.astype(int).sum() < line.image.astype(int).sum() < thin.astype(int).sum()


def test_spots_stay_lighter_than_the_ink_threshold():
    line = fake_line()
    config = only("spots", "medium", count=[6, 6], strength=[0.45, 0.45])
    result = Augmenter(config, seed=2).augment(line, 0)
    paper = line.image > 128
    assert result.image[paper].min() > (line.foreground + line.background) / 2


# --- geometry --------------------------------------------------------------------

@pytest.mark.parametrize("degrees", [-2.0, -0.7, 1.3, 2.0])
def test_skew_moves_ink_and_coordinates_with_the_same_matrix(degrees):
    line = fake_line()
    point = (120, 30)
    line.image[point[1], point[0]] = 0
    augmenter = Augmenter(only("skew", "medium"), seed=1)
    # The matrix maps a single dark pixel to where warpAffine puts it.
    matrix, w, h = rotation_matrix(line.width, line.height, degrees)
    x = matrix[0, 0] * point[0] + matrix[0, 1] * point[1] + matrix[0, 2]
    y = matrix[1, 0] * point[0] + matrix[1, 1] * point[1] + matrix[1, 2]
    import cv2

    dot = np.zeros(line.image.shape, np.float32)
    dot[point[1], point[0]] = 1.0
    warped = cv2.warpAffine(dot, matrix, (w, h))
    peak_y, peak_x = np.unravel_index(np.argmax(warped), warped.shape)
    assert abs(peak_x - x) <= 1 and abs(peak_y - y) <= 1

    result = augmenter.augment(line, 0)
    angle = result.operations[0]["params"]["degrees"]
    assert abs(angle) <= 2.0
    matrix, w, h = rotation_matrix(line.width, line.height, angle)
    assert result.image.shape == (h, w)
    for (bx, by), (ox, oy) in zip(result.baseline, line.baseline):
        assert bx == pytest.approx(matrix[0, 0] * ox + matrix[0, 1] * oy + matrix[0, 2])
        assert by == pytest.approx(matrix[1, 0] * ox + matrix[1, 1] * oy + matrix[1, 2])


def test_skewed_baseline_follows_the_ink():
    line = fake_line()
    for index in range(6):
        result = Augmenter(only("skew", "medium"), seed=4).augment(line, index)
        angle = result.operations[0]["params"]["degrees"]
        (x0, y0), (x1, y1) = result.baseline
        # Positive angle in OpenCV is counter-clockwise: the right end rises.
        slope = np.degrees(np.arctan2(-(y1 - y0), x1 - x0))
        assert slope == pytest.approx(angle, abs=1e-6)
        # Ink right at the baseline (the connecting strokes) lies on the line.
        for t in (0.25, 0.5, 0.75):
            x = x0 + t * (x1 - x0)
            y = y0 + t * (y1 - y0)
            column = result.image[:, int(round(x))]
            dark = np.nonzero(column < 128)[0]
            if dark.size:
                assert np.min(np.abs(dark - y)) <= 3


def test_polygon_still_encloses_the_ink_after_skew():
    import cv2

    line = fake_line()
    result = Augmenter(only("skew", "medium"), seed=9).augment(line, 1)
    polygon = np.array(result.polygon, np.float32)
    ys, xs = np.nonzero(result.image < 100)
    outside = [cv2.pointPolygonTest(polygon, (float(x), float(y)), True) for x, y in zip(xs, ys)]
    assert min(outside) >= -1.5


# --- post-augmentation checks ---------------------------------------------------

def test_check_rejects_blank_result():
    line = fake_line()
    line.image[:] = 255
    with pytest.raises(RenderError) as error:
        Augmenter(only("noise"), seed=1).augment(line, 0)
    assert error.value.code == "augment_blank"


def test_check_rejects_ink_at_the_border():
    line = fake_line()
    line.image[:, 0] = 0
    line.baseline = [(0.0, 40.0), (200.0, 40.0)]
    with pytest.raises(RenderError) as error:
        Augmenter(only("noise"), seed=1).augment(line, 0)
    assert error.value.code == "augment_clipped"


def test_check_rejects_baseline_outside_the_image():
    line = fake_line()
    line.baseline = [(20.0, 40.0), (900.0, 40.0)]
    with pytest.raises(RenderError) as error:
        Augmenter(only("noise"), seed=1).augment(line, 0)
    assert error.value.code == "augment_clipped"


def test_check_rejects_low_contrast():
    line = fake_line()
    config = only("illumination")
    config.min_contrast = 254.0
    with pytest.raises(RenderError) as error:
        Augmenter(config, seed=1).augment(line, 0)
    assert error.value.code == "augment_unreadable"


def test_check_rejects_washed_out_ink():
    # Hairline (1 px) strokes: the strongest allowed blur lifts them above
    # the ink threshold.
    line = fake_line()
    line.image[:] = 255
    line.image[20:41, 30:200:6] = 0
    line.image[40, 30:200] = 0
    with pytest.raises(RenderError) as error:
        Augmenter(only("blur", sigma=[1.5, 1.5]), seed=1).augment(line, 0)
    assert error.value.code in ("augment_unreadable", "augment_blank")


# --- end-to-end with a real font ------------------------------------------------

FONTS = [
    ROOT / "data" / "raw" / "fonts" / "amiri" / "Amiri-Regular.ttf",
    ROOT / "data" / "raw" / "fonts" / "noto_naskh_arabic" / "NotoNaskhArabic-Regular.ttf",
    Path("C:/Windows/Fonts/segoeui.ttf"),
    Path("C:/Windows/Fonts/arial.ttf"),
]


@pytest.fixture(scope="module")
def font():
    for path in FONTS:
        if path.is_file():
            return LoadedFont(str(path))
    pytest.skip("no Arabic font available")


def test_low_level_accepts_typical_lines(font):
    renderer = LineRenderer(RenderConfig(), NormalizationConfig())
    augmenter = Augmenter(AugmentationConfig(enabled=True, level="low"), seed=42)
    lines = ["\u062f\u0648\u0644\u062a \u0639\u0644\u06cc\u0647", "\u0644\u0627 \u0627\u0644\u0644\u0647 \u0627\u0644\u0627",
             "\u0633\u0646\u0647 \u0661\u0663\u0663\u0666"]
    accepted = 0
    for index in range(60):
        result = renderer.render(lines[index % len(lines)], font)
        try:
            out = augmenter.augment(result, index)
        except RenderError:
            continue
        accepted += 1
        meta = out.metadata()
        assert meta["text"] == result.text
        assert meta["width"] == out.image.shape[1] and meta["height"] == out.image.shape[0]
    assert accepted >= 55
