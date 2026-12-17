"""
Golden-output regression tests for the image-enhancement pipeline.

The outputs of the four profiles and "auto" on the synthetic fixtures were
recorded before any change to the pipeline (scripts/image_enhancement/
record_golden.py, files in tests/golden/image_enhancement/).

Two levels of comparison:
  - exact: the SHA-256 of every output matches. Only checked with the
    OpenCV/NumPy versions the golden files were recorded with; other
    versions give slightly different pixels (interpolation, CLAHE).
  - tolerant: always checked. Same shape/dtype/binary-ness, at most
    MAX_PIXEL_MISMATCH of differing pixels, foreground ratio within
    MAX_FOREGROUND_DELTA, same profile chosen by auto. Across OpenCV 4.13
    and 5.0 the largest observed mismatch was 0.05 % of pixels.

Behaviour checks (output type, size, upscaling, determinism) do not depend
on golden files at all.
"""

import hashlib
import json
from pathlib import Path

import cv2
import numpy as np
import pytest

import image_enhancement_fixtures as fixtures
from src.image_enhancement.enhance import enhance_image
from src.image_enhancement.preprocess import AUTO_PROFILES, _select_auto_profile, preprocess_image

GOLDEN_DIR = Path(__file__).resolve().parent / "golden" / "image_enhancement"
GOLDEN = json.loads((GOLDEN_DIR / "golden.json").read_text(encoding="utf-8"))

MODES = AUTO_PROFILES + ("auto",)
MAX_PIXEL_MISMATCH = 0.005      # 0.5 % of pixels (10x the cross-version difference seen)
MAX_FOREGROUND_DELTA = 0.002    # absolute foreground-ratio difference
MAX_SMALL_MEAN_DIFF = 1.0       # grey outputs: mean |diff| of the 1/4-size image
MAX_SMALL_ABS_DIFF = 24         # grey outputs: largest |diff| of the 1/4-size image

CASES = [(name, mode) for name in GOLDEN["fixtures"] for mode in MODES]
SAME_VERSIONS = GOLDEN["opencv"] == cv2.__version__ and GOLDEN["numpy"] == np.__version__


def _sha256(image):
    return hashlib.sha256(np.ascontiguousarray(image).tobytes()).hexdigest()


def _read_png(name):
    return cv2.imdecode(np.frombuffer((GOLDEN_DIR / name).read_bytes(), np.uint8), cv2.IMREAD_UNCHANGED)


@pytest.fixture(scope="module")
def inputs():
    return fixtures.documents()


@pytest.fixture(scope="module")
def outputs(inputs):
    """Every (fixture, mode) output, computed once for the module."""
    return {(name, mode): preprocess_image(inputs[name], profile=mode) for name, mode in CASES}


def test_golden_files_match_the_fixture_version(inputs):
    assert GOLDEN["fixture_version"] == fixtures.FIXTURE_VERSION
    for name, image in inputs.items():
        # Fixture inputs are drawn in NumPy/OpenCV primitives and must be
        # identical on every version; otherwise the comparison is meaningless.
        assert _sha256(image) == GOLDEN["fixtures"][name]["input"]["sha256"], name


@pytest.mark.skipif(not SAME_VERSIONS, reason=(
    f"golden files recorded with OpenCV {GOLDEN['opencv']} / NumPy {GOLDEN['numpy']}, "
    f"running {cv2.__version__} / {np.__version__}: only tolerant comparison applies"))
@pytest.mark.parametrize("name,mode", CASES)
def test_output_is_bit_identical_to_golden(outputs, name, mode):
    assert _sha256(outputs[(name, mode)]) == GOLDEN["fixtures"][name]["outputs"][mode]["sha256"]


def _stored_reference(name, mode):
    item = GOLDEN["fixtures"][name]["outputs"][mode]
    if mode == "auto" and item["same_as_selected_profile"]:
        item = {**GOLDEN["fixtures"][name]["outputs"][item["selected_profile"]], "auto": item}
    return item


@pytest.mark.parametrize("name,mode", CASES)
def test_output_matches_golden_within_tolerance(outputs, name, mode):
    output = outputs[(name, mode)]
    expected = GOLDEN["fixtures"][name]["outputs"][mode]
    reference = _stored_reference(name, mode)

    assert list(output.shape) == expected["shape"]
    assert str(output.dtype) == expected["dtype"]
    assert bool(np.isin(output, (0, 255)).all()) == expected["binary"]
    foreground = float(np.mean(fixtures.ink_mask(output)))
    assert abs(foreground - expected["foreground_ratio"]) <= MAX_FOREGROUND_DELTA

    if expected["binary"]:
        golden = _read_png(reference["files"]["full"])
        mismatch = float(np.mean(golden != output))
        assert mismatch <= MAX_PIXEL_MISMATCH, f"{mismatch:.4%} of pixels differ"
    else:
        ink = np.where(fixtures.ink_mask(output), 0, 255).astype(np.uint8)
        mismatch = float(np.mean(_read_png(reference["files"]["ink"]) != ink))
        assert mismatch <= MAX_PIXEL_MISMATCH, f"{mismatch:.4%} of ink pixels differ"
        height, width = output.shape[:2]
        small = cv2.resize(output, (max(1, width // 4), max(1, height // 4)), interpolation=cv2.INTER_AREA)
        difference = np.abs(small.astype(int) - _read_png(reference["files"]["small"]).astype(int))
        assert difference.mean() <= MAX_SMALL_MEAN_DIFF
        assert difference.max() <= MAX_SMALL_ABS_DIFF


@pytest.mark.parametrize("name", list(GOLDEN["fixtures"]))
def test_auto_selects_the_recorded_profile(inputs, outputs, name):
    expected = GOLDEN["fixtures"][name]["outputs"]["auto"]["selected_profile"]
    assert _select_auto_profile(inputs[name]) == expected
    # auto returns exactly what the selected profile returns
    assert np.array_equal(outputs[(name, "auto")], outputs[(name, expected)])


# --- behaviour checks (independent of golden files) ---------------------------

@pytest.mark.parametrize("name,mode", CASES)
def test_output_type_and_size(inputs, outputs, name, mode):
    image, output = inputs[name], outputs[(name, mode)]
    profile = GOLDEN["fixtures"][name]["outputs"]["auto"]["selected_profile"] if mode == "auto" else mode
    assert output.dtype == np.uint8 and output.ndim == 2
    # delicate and manuscript upscale x2 below 1000 px width; the others keep the size
    factor = 2 if profile in ("delicate", "manuscript") else 1
    assert output.shape == (image.shape[0] * factor, image.shape[1] * factor)
    if profile == "manuscript":
        assert not np.isin(output, (0, 255)).all()      # no thresholding: grey output
    else:
        assert np.isin(output, (0, 255)).all()          # binary output
    ink = float(np.mean(fixtures.ink_mask(output)))
    assert 0.02 < ink < 0.35                            # text kept, page not blackened


@pytest.mark.parametrize("mode", MODES)
def test_pipeline_is_deterministic(inputs, outputs, mode):
    again = preprocess_image(inputs["printed_degraded"], profile=mode)
    assert np.array_equal(again, outputs[("printed_degraded", mode)])


def test_enhance_image_bytes_equals_preprocess_output(inputs, outputs):
    ok, encoded = cv2.imencode(".png", inputs["printed_clean"])
    assert ok
    for mode in ("printed", "auto"):
        decoded = cv2.imdecode(np.frombuffer(enhance_image(encoded.tobytes(), profile=mode), np.uint8),
                               cv2.IMREAD_UNCHANGED)
        assert np.array_equal(decoded, outputs[("printed_clean", mode)])
