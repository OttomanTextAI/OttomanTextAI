"""
Debug safety of the image-enhancement pipeline.

- With debugging off (the default) no intermediate image is written to disk
  and nothing is printed, for every profile and auto.
- Debug output is produced only when explicitly enabled, into a new folder
  per run, so concurrent runs never share or overwrite files.
- Diagnostic log lines contain no pixel data.
"""

import threading
from pathlib import Path

import cv2
import numpy as np
import pytest

import image_enhancement_fixtures as fixtures
from src.image_enhancement import debug
from src.image_enhancement.enhance import enhance_image
from src.image_enhancement.preprocess import AUTO_PROFILES, preprocess_image

MODES = AUTO_PROFILES + ("auto",)


@pytest.fixture
def no_disk_writes(monkeypatch, tmp_path):
    """Fail on any image write; run in an empty working directory."""
    calls = []

    def forbidden_imwrite(*args, **kwargs):
        calls.append(args[0] if args else kwargs)
        raise AssertionError(f"cv2.imwrite called with debugging off: {args[0] if args else kwargs}")

    def forbidden_save(self, name, image):
        calls.append(name)
        raise AssertionError(f"debug image written with debugging off: {name}")

    monkeypatch.setattr(cv2, "imwrite", forbidden_imwrite)
    monkeypatch.setattr(debug.DebugRun, "save", forbidden_save)
    monkeypatch.delenv(debug.ENV_ENABLE, raising=False)
    monkeypatch.delenv(debug.ENV_DIR, raising=False)
    monkeypatch.chdir(tmp_path)
    return calls


@pytest.mark.parametrize("name", ["printed_degraded", "faint", "skewed"])
@pytest.mark.parametrize("mode", MODES)
def test_debug_off_writes_nothing_and_prints_nothing(no_disk_writes, tmp_path, capsys, name, mode):
    preprocess_image(getattr(fixtures, name)(), profile=mode)
    assert no_disk_writes == []
    assert list(tmp_path.rglob("*")) == []          # no folder, no file
    captured = capsys.readouterr()
    assert captured.out == "" and captured.err == ""


def test_enhance_image_writes_nothing_by_default(no_disk_writes, tmp_path, capsys):
    ok, data = cv2.imencode(".png", fixtures.printed_degraded())
    assert ok
    for mode in MODES:
        enhance_image(data.tobytes(), profile=mode)
    assert no_disk_writes == [] and list(tmp_path.rglob("*")) == []
    assert capsys.readouterr().out == ""


@pytest.mark.parametrize("value", ["", "0", "false", "no", "off", "debug-please"])
def test_only_explicit_true_values_enable_debugging(monkeypatch, value):
    monkeypatch.setenv(debug.ENV_ENABLE, value)
    assert debug.enabled_by_environment() is False
    with debug.debug_run() as run:
        assert run is None


@pytest.mark.parametrize("value", ["1", "true", "YES", " on "])
def test_environment_switch_enables_debugging(monkeypatch, tmp_path, value):
    monkeypatch.setenv(debug.ENV_ENABLE, value)
    monkeypatch.setenv(debug.ENV_DIR, str(tmp_path / "dbg"))
    preprocess_image(fixtures.printed_degraded(), profile="printed-degraded")
    runs = list((tmp_path / "dbg").iterdir())
    assert len(runs) == 1 and any(runs[0].glob("*.png"))


def test_enabled_run_writes_into_its_own_folder(tmp_path, capsys):
    with debug.debug_run(enabled=True, base_dir=tmp_path) as run:
        preprocess_image(fixtures.printed_degraded(), profile="auto")
    files = sorted(path.name for path in run.directory.iterdir())
    assert run.directory.parent == tmp_path
    assert files and len(files) == len(set(files)) == len(run.written)
    # auto runs every candidate profile; their images do not overwrite each other
    assert any("printed-degraded_" in name for name in files)
    assert any("line_removal_" in name for name in files)
    output = capsys.readouterr().out
    assert "[AUTO PROFILE]" in output
    # numbers and coordinates only: no array dumps of pixel data
    assert "array(" not in output and "[[" not in output
    assert max(len(line) for line in output.splitlines()) < 2000


def test_debug_run_never_overwrites_files(tmp_path):
    run = debug.DebugRun(tmp_path)
    image = np.zeros((4, 4), np.uint8)
    first = run.save("same", image)
    second = run.save("same", image)
    assert first != second and first.exists() and second.exists()
    run._counter = 0
    with pytest.raises(FileExistsError):
        run.save("same", image)


def test_debug_file_names_are_sanitised(tmp_path):
    run = debug.DebugRun(tmp_path)
    path = run.save("../../etc/passwd x", np.zeros((2, 2), np.uint8))
    assert path.parent == run.directory and ".." not in path.name and "/" not in path.name


def test_concurrent_runs_do_not_share_or_overwrite_files(tmp_path):
    images = {"a": fixtures.printed_degraded(), "b": fixtures.faint(), "c": fixtures.printed_clean()}
    runs, errors = {}, []
    barrier = threading.Barrier(len(images))

    def work(key):
        try:
            barrier.wait()
            with debug.debug_run(enabled=True, base_dir=tmp_path) as run:
                runs[key] = run
                preprocess_image(images[key], profile="printed-degraded")
                preprocess_image(images[key], profile="delicate")
        except Exception as error:  # pragma: no cover - reported below
            errors.append(error)

    threads = [threading.Thread(target=work, args=(key,)) for key in images]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    directories = {run.directory for run in runs.values()}
    assert len(directories) == len(images)               # one folder per run
    for run in runs.values():
        assert sorted(run.written) == sorted(run.directory.iterdir())   # only its own files
    # The final image of each run is that run's own result.
    for key, run in runs.items():
        final = [path for path in run.written if path.name.endswith("printed-degraded_03_final_output.png")]
        assert len(final) == 1
        written = cv2.imdecode(np.frombuffer(final[0].read_bytes(), np.uint8), cv2.IMREAD_UNCHANGED)
        assert np.array_equal(written, preprocess_image(images[key], profile="printed-degraded"))


def test_debug_does_not_change_the_output(tmp_path):
    image = fixtures.printed_degraded()
    plain = preprocess_image(image, profile="printed-degraded")
    with debug.debug_run(enabled=True, base_dir=tmp_path):
        debugged = preprocess_image(image, profile="printed-degraded")
    assert np.array_equal(plain, debugged)


def test_run_is_not_visible_to_other_threads(tmp_path):
    seen = []
    with debug.debug_run(enabled=True, base_dir=tmp_path):
        thread = threading.Thread(target=lambda: seen.append(debug.current_run()))
        thread.start()
        thread.join()
        assert debug.current_run() is not None
    assert seen == [None]
    assert debug.current_run() is None
