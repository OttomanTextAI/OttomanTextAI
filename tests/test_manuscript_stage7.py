"""Synthetic mutations test direction and magnitude, not production thresholds."""
import hashlib
import json

import cv2
import numpy as np
import pytest

from image_enhancement_manuscript import FEATURES, SEEDS, page, specs
from image_enhancement_ink_metrics import measure, fidelity
from scripts.image_enhancement.external_benchmarks import evaluate, read_sample

IDENTITY = np.eye(3)


def example(case="all"):
    return page(next(s for s in specs() if s["split"] == "development" and s["case"] == case))


def test_manifest_split_and_reproducibility():
    records = list(specs())
    assert len(set(s["source"] for s in records)) == len(records)
    assert len(set(s["seed"] for s in records)) == len(records)
    for split in SEEDS:
        assert set(FEATURES) <= {s["case"] for s in records if s["split"] == split}
    a, b, t = example()
    c, d, u = example()
    assert np.array_equal(a, c) and np.array_equal(b, d) and not np.array_equal(a, b)
    assert all(np.array_equal(t[k], u[k]) for k in t)


@pytest.mark.parametrize("case", FEATURES + ["all", "ink", "book", "paper"])
def test_perfect(case):
    _, clean, t = example(case)
    r = measure(clean, t, IDENTITY)
    for key in ("f1", "ink_recall", "historical_score", "dot_recall", "diacritic_recall",
                "thin_recall", "faint_recall", "thick_fill", "kashida"):
        assert r[key] is None or r[key] == 1
    for key in ("width_error_px", "false_connection", "broken", "fragmentation",
                "false_ink", "leakage"):
        assert r[key] is None or r[key] == 0


@pytest.mark.parametrize("mutation,key", [
    ("erase_dot", "dot_recall"), ("add_dot", "dot_precision"),
    ("marks", "diacritic_recall"), ("faint", "faint_recall"),
    ("thin", "thin_recall"), ("hollow", "thick_fill"),
    ("cut", "broken"), ("cut", "fragmentation"), ("bridge", "false_connection"),
    ("bleed", "leakage"), ("bleed", "false_ink"), ("dilate", "width_error_px"),
    ("kashida", "kashida"), ("erase_dot", "dot_pixels"), ("marks", "mark_pixels"),
])
def test_controlled_mutation(mutation, key):
    _, clean, t = example()
    pred = t["ink"].astype(np.uint8)
    if mutation == "erase_dot":
        x, y, radius = t["centers"][0]
        cv2.circle(pred, (x, y), radius, 0, -1)
    elif mutation == "add_dot":
        cv2.circle(pred, (12, 12), 3, 1, -1)
    elif mutation == "hollow":
        pred[cv2.erode(t["thick"].astype(np.uint8), np.ones((5, 5), np.uint8)) > 0] = 0
    elif mutation == "cut":
        x, y = t["joins"][0][0]
        pred[y-14:y+15, x+20:x+24] = 0
    elif mutation == "bridge":
        cv2.line(pred, *t["gaps"][0], 1, 2)
    elif mutation == "bleed":
        pred[t["bleed"]] = 1
    elif mutation == "dilate":
        pred = cv2.dilate(pred, np.ones((3, 3), np.uint8))
    else:
        pred[t[mutation]] = 0
    r = measure(clean, t, IDENTITY, pred.astype(bool))
    if key in ("broken", "fragmentation", "false_connection"):
        assert r[key] == pytest.approx(1/len(t["gaps" if mutation == "bridge" else "words"]))
    elif key in ("leakage", "false_ink", "width_error_px"):
        assert r[key] > 0
    elif key == "dot_recall":
        assert r[key] == pytest.approx(1-1/len(t["centers"]))
        assert r["historical_score"] > r[key]
    else:
        assert r[key] < 1


@pytest.mark.parametrize("key", ["contrast", "faint_contrast", "background_sd", "halo"])
def test_continuous_signal(key):
    _, clean, t = example()
    original = measure(clean, t, IDENTITY)
    if key == "halo":
        ring = cv2.dilate(t["ink"].astype(np.uint8), np.ones((5, 5), np.uint8))
        clean[(ring > 0) & ~t["ink"]] = 255
    elif key == "background_sd":
        clean[:, :350] //= 2
    else:
        clean[t["faint"]] = 242
    changed = measure(clean, t, IDENTITY)
    if "contrast" in key:
        assert changed[key] < original[key]
    else:
        assert changed[key] > original[key]


@pytest.mark.parametrize("tone", [0, 255])
def test_constant_output(tone):
    _, clean, t = example()
    r = measure(np.full_like(clean, tone), t, IDENTITY)
    assert r["dot_recall"] == r["diacritic_recall"] == 0
    assert r["dot_precision"] is None
    assert r["false_ink"] == r["false_connection"] == int(tone == 0)
    assert r["ink_recall"] == int(tone == 0)
    assert abs(r["contrast"]) < 1e-5


@pytest.mark.parametrize("fault", ["mask_size", "dtype", "outside", "shift", "resize", "empty"])
def test_invalid_input(fault):
    _, clean, t = example()
    matrix = IDENTITY.copy()
    if fault == "mask_size":
        t["dots"] = t["dots"][1:]
    elif fault == "dtype":
        t["marks"] = t["marks"].astype(np.uint8)
    elif fault == "outside":
        t["faint"][0, 0] = True
    elif fault == "shift":
        matrix[0, 2] = 1
    elif fault == "resize":
        clean = clean[1:]
    else:
        t["ink"][:] = False
    with pytest.raises(ValueError):
        measure(clean, t, matrix)


def test_fidelity_requires_registered_pair():
    image, clean, _ = example()
    ref = fidelity(clean, clean, IDENTITY)
    assert ref["ssim"] == pytest.approx(1) and np.isinf(ref["psnr"])
    actual = fidelity(image, clean, IDENTITY)
    assert actual["ssim"] < 1 and np.isfinite(actual["psnr"])
    with pytest.raises(ValueError):
        fidelity(clean, image, np.zeros((3, 3)))
    with pytest.raises(ValueError):
        fidelity(clean[:, :, 0], image, IDENTITY)


@pytest.mark.parametrize("dataset", ["H-DIBCO", "PHIBD", "BADAM"])
def test_local_benchmark_contract(tmp_path, dataset):
    def put(key, data):
        (tmp_path / key).write_bytes(data)
        return dict(path=key, sha256=hashlib.sha256(data).hexdigest())

    png = cv2.imencode(".png", np.eye(15, dtype=np.uint8)*255)[1].tobytes()
    target = json.dumps([[[1, 2], [5, 2]]]).encode() if dataset == "BADAM" else png
    record = dict(dataset=dataset, source_id="mock", split="development", version="1",
                  source_url="local", license="synthetic", terms="test", ink_value=0,
                  image=put("image", png), target=put("truth", target))
    with pytest.raises(ValueError, match="rights"):
        read_sample(tmp_path, record)
    record["rights_verified"] = True
    if dataset == "BADAM":
        with pytest.raises(ValueError, match="baseline"):
            evaluate(tmp_path, record, lambda a: a)
        assert evaluate(tmp_path, record, lambda a: [], lambda p, t: len(t)) == 1
    else:
        assert evaluate(tmp_path, record, lambda a: a == 0)["f1"] == 1
    (tmp_path / "truth").write_bytes(b"changed")
    with pytest.raises(ValueError, match="checksum"):
        read_sample(tmp_path, record)
