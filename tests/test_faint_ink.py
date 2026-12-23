"""Stage 9 controls and mathematical references. Development fixtures only."""
import sys
from pathlib import Path

import cv2
import numpy as np
import pytest
import yaml

from image_enhancement_manuscript import page, specs
from image_enhancement_faint_metrics import signal_metrics
from image_enhancement_ink_metrics import grey
from src.image_enhancement.faint_ink import recover
from src.image_enhancement.preprocess import preprocess_image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts/image_enhancement"))
import evaluate_faint as experiment


def example(case):
    return page(next(s for s in specs() if s["split"] == "development" and s["case"] == case))


def test_msr_reference():
    x = np.random.default_rng(19).integers(0, 256, (141, 171), np.uint8).astype(float)
    expected = np.mean([np.log((1+x)/(1+cv2.GaussianBlur(x, (6*s+1,)*2, s)))
                        for s in (3, 12, 36)], axis=0)
    assert np.allclose(experiment.msr(x), expected, atol=3e-6)


@pytest.mark.parametrize("tone", [0, 1, 120, 254, 255])
def test_constant(tone):
    x = np.full((19, 17), tone, np.uint8)
    assert np.max(np.abs(experiment.msr(x))) < 2e-6
    assert np.array_equal(experiment.retinex(x, True), x)
    assert np.max(np.abs(experiment.homomorphic(x).astype(float)-235)) <= 1
    for guard in (False, True):
        out, weights = recover(x, guard=guard, confidence_map=True)
        assert np.array_equal(out, x) and not weights.any()


def test_stripes_match_full():
    x = grey(example("all")[0])
    ref = np.clip(np.rint(235+100*experiment.msr(x)), 0, 255)
    assert np.max(np.abs(experiment.retinex(x, False)-ref)) <= 1


@pytest.mark.parametrize("guard", [False, True])
def test_existing_dark_evidence_only(guard):
    x = np.full((220, 320), 235, np.uint8)
    cv2.line(x, (10, 40), (10, 200), 200, 1)
    cv2.circle(x, (90, 120), 2, 204, -1)
    cv2.line(x, (70, 20), (260, 20), 22, 5)
    before = x.copy()
    out, weights = recover(x, guard=guard, confidence_map=True)
    assert np.array_equal(x, before)
    assert (out <= x).all() and np.max(x-out) <= 76
    assert np.array_equal(out[x == 235], x[x == 235])
    assert np.array_equal(out[x == 22], x[x == 22])
    assert out[120, 90] < 204 and np.all(out[40:200, 10] < 200)
    assert weights[120, 90] > 0
    assert np.array_equal(recover(x, gain=0)[0], x)


def test_soft_back_ink_gets_less_gain():
    x = np.full((192, 240), 240, np.uint8)
    cv2.line(x, (15, 65), (220, 65), 190, 4)
    x = cv2.GaussianBlur(x, (11, 11), 2)
    assert np.sum(x-recover(x, guard=True)[0]) < np.sum(x-recover(x, guard=False)[0])


@pytest.mark.parametrize("field", ["dots", "marks", "faint", "thin", "links"])
def test_erasure(field):
    _, clean, truth = example("all")
    x = grey(clean)
    ref, _ = signal_metrics(x, truth, np.eye(3))
    x[truth[field]] = 242
    now, _ = signal_metrics(x, truth, np.eye(3))
    assert now[field+"_signal"] < ref[field+"_signal"]
    if field == "faint":
        for k in ("cnr", "dprime", "recall_mean"):
            assert now[k] < ref[k]


def test_curves_and_precision():
    _, clean, t = example("faint")
    x = grey(clean)
    x[t["faint"]] = 215
    before, curve = signal_metrics(x, t, np.eye(3))
    assert curve[0]["recall"] == 1 and curve[-1]["recall"] == 0
    assert curve[0]["precision"] == 1
    x[5:12, 30:140] = 180
    after, changed = signal_metrics(x, t, np.eye(3))
    assert changed[0]["precision"] < curve[0]["precision"]
    assert after["cnr"] < before["cnr"]


def test_disconnection_and_bleed():
    _, clean, t = example("all")
    x = grey(clean)
    before, _ = signal_metrics(x, t, np.eye(3))
    a, y = t["joins"][0][0]
    x[y, a+20] = 242
    x[t["bleed"] & ~t["ink"]] = 145
    after, _ = signal_metrics(x, t, np.eye(3))
    assert after["continuity"] < before["continuity"]
    assert after["bleed_signal"] > before["bleed_signal"]


@pytest.mark.parametrize("tone", [0, 255])
def test_empty_signal(tone):
    _, image, t = example("faint")
    out, curve = signal_metrics(np.full_like(image, tone), t, np.eye(3))
    assert out["recall_mean"] == 0 and all(r["precision"] is None for r in curve)
    assert out["marks_signal"] is None
    with pytest.raises(ValueError):
        signal_metrics(image, t, np.zeros((3, 3)))
    with pytest.raises(ValueError):
        signal_metrics(image, dict(t, faint=t["faint"][1:]), np.eye(3))


@pytest.mark.parametrize("invalid", [np.empty((0, 10), np.uint8), np.zeros((9, 8, 3), np.uint8),
                                     np.zeros((9, 8), float)])
def test_bad_input(invalid):
    with pytest.raises(ValueError):
        recover(invalid)


def test_yaml_pipeline_and_original(tmp_path):
    x = example("faint")[0]
    config = yaml.safe_load((ROOT/"configs/image_enhancement.yaml").read_text("utf8"))
    options = {"method": "guarded", "gain": 1.2}
    config["pipeline"]["faint_ink"] = options
    path = tmp_path/"filters.yaml"
    path.write_text(yaml.safe_dump(config), encoding="utf8")
    before = preprocess_image(x, profile="manuscript")
    result = preprocess_image(x, profile="manuscript", config_path=path)
    assert np.array_equal(result, preprocess_image(x, profile="manuscript",
                          stage_overrides={"faint_ink": options}))
    assert (result < before).any()
    assert np.array_equal(before, preprocess_image(x, profile="manuscript", config_path=path,
                          stage_overrides={"faint_ink": {"enabled": False}}))
    config["pipeline"]["faint_ink"]["gain"] = -1
    path.write_text(yaml.safe_dump(config), encoding="utf8")
    with pytest.raises(ValueError):
        preprocess_image(x, profile="manuscript", config_path=path)


@pytest.mark.parametrize("bad", [{"gain": True}, {"gain": -1}, {"gain": 3},
                                 {"gain": float("nan")}, {"method": "msr"}, {"other": 1}])
def test_invalid_overrides(bad):
    with pytest.raises((TypeError, ValueError)):
        preprocess_image(np.zeros((10, 10), np.uint8), stage_overrides={"faint_ink": bad})


def test_synthetic_bleed_and_faint():
    for case, key in (("bleed", "bleed_signal"), ("faint", "faint_signal")):
        image, _, truth = example(case)
        ref, unguarded, guarded = [signal_metrics(experiment.run(image, name)[0], truth,
                                  np.eye(3))[0][key] for name in ("B1", "E1", "E5")]
        if case == "bleed":
            assert abs(guarded-ref) < abs(unguarded-ref)
        else:
            assert guarded > ref


def test_colour_and_source_registration():
    x = np.full((155, 180), 240, np.uint8)
    x[80:112, 20:150] = 210
    x[90:95, 164] = 210
    source = cv2.cvtColor(x, cv2.COLOR_GRAY2BGR)
    source[x < 240] = (166, 208, 237)
    assert np.sum(x-recover(x, source=source)[0]) <= np.sum(x-recover(x)[0])
    with pytest.raises(ValueError):
        recover(x, source=source[1:])
