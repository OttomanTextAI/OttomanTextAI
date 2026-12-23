"""Stage 10 controls. No corpus required."""
import sys
from pathlib import Path

import numpy as np
import pytest
import yaml

from src.image_enhancement.ink_threshold import binarize, _surface
from src.image_enhancement import preprocess

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/"scripts/image_enhancement"))
import evaluate_binary as ex


def test_math():
    x = np.arange(121, dtype=np.uint8).reshape(11, 11)
    z = np.pad(x.astype(float), 2, mode="edge")
    w = np.lib.stride_tricks.sliding_window_view(z, (5, 5))
    m = w.mean((-1, -2))
    assert np.allclose(ex.nick_surface(x, 5), m-.15*np.sqrt(w.var((-1,-2))+(w*w).mean((-1,-2))))
    a, b = 0., 0.
    for i, radius in enumerate((1, 2, 4)):
        box = x[5-radius:6+radius, 5-radius:6+radius]
        weight = .25/(1+box.std()/60+.25*i)
        a += weight*(box.mean()+.29*box.std()-24)
        b += weight
    assert _surface(x, (3,5,9), 24)[5,5] == pytest.approx(a/b)


@pytest.mark.parametrize("tone", [0, 1, 127, 255])
def test_constant(tone):
    for shape in ((1,1), (2,7), (30,31)):
        x = np.full(shape, tone, np.uint8)
        assert (binarize(x)[0] == 255).all()


@pytest.mark.parametrize("trust", [False, True])
def test_strips(trust):
    rng = np.random.default_rng(55)
    x = rng.integers(0, 256, (317, 171), np.uint8)
    c = rng.integers(0, 256, x.shape, np.uint8) if trust else None
    a, sizes, surface = binarize(x, confidence=c, rows=500, diagnostics=True)
    b, _, other = binarize(x, confidence=c, rows=37, diagnostics=True)
    assert sizes[0] < sizes[1] < sizes[2]
    assert np.array_equal(a, b) and np.array_equal(surface, other)


@pytest.mark.parametrize("method", ["multi", "trust"])
def test_marks_links(method):
    x = np.full((150, 220), 235, np.uint8)
    x[65:85, 20:42] = x[65:85, 135:161] = 35
    x[73,42:135] = 186
    x[39:41,50:52] = x[39:41,55:57] = 181
    x[44,111:117] = 179
    c = ((x < 200)*255).astype(np.uint8)
    y = ex.threshold(x, method, c)[0]
    assert (y[x < 200] == 0).all()
    assert (y[39:41,52:55] == 255).all()
    if method == "trust":
        assert ex.threshold(x, method, c*0)[0][39,50] == 255


@pytest.mark.parametrize("method", ["multi", "trust"])
def test_pipeline(method, tmp_path, monkeypatch):
    x = ex.page(next(s for s in ex.specs() if s["split"] == "development" and s["case"] == "faint"))[0]
    config = yaml.safe_load((ROOT/"configs/image_enhancement.yaml").read_text("utf8"))
    opts = dict(method=method, ink_margin=25.)
    config["pipeline"]["local_threshold"].update(opts)
    path = tmp_path/"ink.yaml"
    path.write_text(yaml.safe_dump(config), encoding="utf8")
    def run(**extra):
        return preprocess.preprocess_image(x, profile="manuscript", config_path=path,
                                           stage_overrides=extra)
    gray = run()
    assert np.array_equal(gray, preprocess.preprocess_image(x, profile="manuscript"))
    calls = []
    def capture(*args, **kwargs):
        calls.append(ex.recover(*args, **kwargs))
        return calls[-1]
    monkeypatch.setattr(preprocess, "recover", capture)
    result = run(threshold={"enabled": True}, faint_ink={"method": "guarded"})
    assert len(calls) == 1
    enhanced, confidence = calls[0]
    assert (confidence is not None) == (method == "trust")
    assert np.array_equal(result, binarize(enhanced, confidence=confidence, margin=25.)[0])
    assert np.array_equal(result, preprocess.preprocess_image(x, profile="manuscript",
        stage_overrides=dict(threshold={"enabled": True}, faint_ink={"method":"guarded"},
                             local_threshold=opts)))


@pytest.mark.parametrize("value", [True, 7, 97, "24", float("nan")])
def test_invalid(value):
    with pytest.raises((TypeError, ValueError)):
        preprocess.preprocess_image(np.zeros((9,9),np.uint8),
            stage_overrides={"local_threshold": {"method":"multi", "ink_margin":value}})
