"""Stage 8 tests. Only synthetic development fixtures are eligible."""
from pathlib import Path

import cv2
import numpy as np
import pytest
import yaml

from image_enhancement_manuscript import page, specs
from image_enhancement_ink_metrics import measure, grey
from image_enhancement_quality import NO_GEOMETRY
from src.image_enhancement.manuscript_filters import correct_illumination, guided_filter
from src.image_enhancement.preprocess import preprocess_image

LIGHT = {"enabled": True, "method": "ink_illumination"}


def example(case):
    return page(next(s for s in specs() if s["split"] == "development" and s["case"] == case))


@pytest.mark.parametrize("shape", [(1, 1), (2, 5), (190, 300), (257, 1)])
@pytest.mark.parametrize("tone", [0, 32, 225, 255])
def test_flat(shape, tone):
    image = np.full(shape, tone, np.uint8)
    for func in (guided_filter, correct_illumination):
        result, _ = func(image)
        assert np.array_equal(result, image)
        assert not np.shares_memory(result, image)


@pytest.mark.parametrize("r", [1, 4, 19, 32])
@pytest.mark.parametrize("protected", [True, False])
def test_tiles_match_full_double_precision(r, protected):
    x = np.random.default_rng(7).integers(90, 250, (419, 203), dtype=np.uint8)
    y = x.astype(float)
    size = (2*r+1,)*2
    mu = cv2.blur(y, size)
    v = cv2.blur(y*y, size)-mu*mu
    a = v/(v+81)
    expected = cv2.blur(a, size)*y + cv2.blur(mu*(1-a), size)
    if protected:
        expected += np.clip((mu-y)/12, 0, 1)*(y-expected)
    actual, info = guided_filter(x, radius=r, epsilon=81, protected=protected)
    assert info["radius"] == r
    assert np.max(np.abs(expected-actual)) < 0.51


def test_adaptive_and_parameter_effects():
    x = grey(example("ink")[0])
    adaptive, info = guided_filter(x, adaptive_radius=True)
    assert 1 <= info["radius"] <= 16
    assert np.array_equal(adaptive, guided_filter(x, radius=info["radius"])[0])
    assert not np.array_equal(guided_filter(x, epsilon=2)[0], guided_filter(x, epsilon=200)[0])


@pytest.mark.parametrize("case", ["spine", "uneven"])
def test_shading_and_gain(case):
    image, _, truth = example(case)
    x = grey(image)
    before = x.copy()
    result, info = correct_illumination(x, max_gain=1.3)
    assert np.array_equal(before, x)
    assert max(info["grid"]) <= 640
    assert (x <= result).all() and (result <= x*1.3+0.51).all()
    assert measure(result, truth, np.eye(3))["background_sd"] < measure(x, truth, np.eye(3))["background_sd"]


def test_unsupported_region_and_colour():
    image = example("coloured")[0]
    image[:, :400] //= 2
    image[100:400, 60:310] = 12
    out, _ = correct_illumination(image)
    assert out.shape == image.shape
    assert np.all(out[190:300, 120:220] == 12)
    red = (image[..., 2] > image[..., 0]) & (np.indices(image.shape[:2])[1] < 400)
    assert red.any() and (out[..., 2][red] > out[..., 0][red]).all()
    assert np.array_equal(correct_illumination(image, max_gain=1)[0], image)


def test_binding_not_rejected_as_ink():
    gray = grey(example("spine")[0])
    out, _ = correct_illumination(gray)
    assert np.median(out[:, :5]) > np.median(gray[:, :5])
    with pytest.raises(TypeError):
        guided_filter(gray, protected="no")


def test_protection_and_texture():
    image = np.full((200, 300), 225, np.uint8)
    image[30:170, 90] = 210
    cv2.circle(image, (125, 65), 2, 205, -1)
    cv2.line(image, (160, 100), (178, 93), 205, 2)
    standard = guided_filter(image)[0]
    protected = guided_filter(image, protected=True)[0]
    mask = image < 225
    assert np.mean(protected[mask]) < np.mean(standard[mask])
    noisy = np.random.default_rng(9).integers(215, 236, (220, 400), dtype=np.uint8)
    assert guided_filter(noisy, protected=True)[0].std() < noisy.std()


@pytest.mark.parametrize("case", ["groups", "marks", "links", "faint", "bleed"])
def test_ink_guard(case):
    image, _, truth = example(case)
    x = grey(image)
    y = guided_filter(x, protected=True)[0]
    before, after = [measure(a, truth, np.eye(3)) for a in (x, y)]
    if case == "bleed":
        assert after["leakage"] <= before["leakage"]
    elif case == "faint":
        assert after["faint_contrast"] >= before["faint_contrast"] * .95
    else:
        for key in ("broken", "dot_recall", "diacritic_recall"):
            assert after[key] == before[key]


@pytest.mark.parametrize("stage,key,bad", [
    ("denoise", "method", "unknown"), ("denoise", "epsilon", 0),
    ("denoise", "radius", True), ("denoise", "adaptive_radius", 1),
    ("denoise", "radius", 33), ("denoise", "ink_delta", -1),
    ("background_normalization", "max_gain", float("nan")),
    ("background_normalization", "min_support", 1),
    ("background_normalization", "max_side", 0),
    ("background_normalization", "max_gain", float("inf")),
])
def test_invalid(stage, key, bad):
    with pytest.raises((ValueError, TypeError)):
        preprocess_image(np.zeros((64, 64), np.uint8), stage_overrides={stage: {key: bad}})


@pytest.mark.parametrize("method", ["guided", "guided_ink"])
def test_yaml_and_override(tmp_path, method):
    image = example("book")[0]
    config = yaml.safe_load((Path(__file__).parents[1] / "configs/image_enhancement.yaml").read_text("utf8"))
    config["enhancement"]["denoise"].update(method=method, radius=6)
    config["enhancement"]["background_normalization"].update(method="ink_illumination")
    config["profiles"]["manuscript"]["background_normalization_enabled"] = True
    path = tmp_path / "stage8.yaml"
    path.write_text(yaml.safe_dump(config), encoding="utf8")
    a = preprocess_image(image, profile="manuscript", config_path=path, stage_overrides=NO_GEOMETRY)
    overrides = dict(NO_GEOMETRY, denoise=dict(method=method, radius=6), background_normalization=LIGHT)
    b = preprocess_image(image, profile="manuscript", stage_overrides=overrides)
    assert a.ndim == 2 and a.dtype == np.uint8 and np.array_equal(a, b)
    assert not np.array_equal(a, preprocess_image(image, profile="manuscript", stage_overrides=NO_GEOMETRY))
    config["enhancement"]["denoise"]["epsilon"] = -1
    path.write_text(yaml.safe_dump(config), encoding="utf8")
    with pytest.raises(ValueError):
        preprocess_image(image, profile="manuscript", config_path=path)


@pytest.mark.parametrize("bad", [np.zeros((5, 5), float), np.empty((0, 1), np.uint8),
                                  np.zeros((2, 4, 4), np.uint8)])
def test_invalid_images(bad):
    for func in (guided_filter, correct_illumination):
        with pytest.raises(ValueError):
            func(bad)
