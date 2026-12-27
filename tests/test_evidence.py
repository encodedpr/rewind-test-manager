"""Offline screenshot retention checks without a VM, OCR models or image fixtures."""

from itertools import count
from pathlib import Path
from types import SimpleNamespace

import pytest

from vmtest.drivers import setup


@pytest.fixture
def display(monkeypatch):
    frames = []
    ticks = count()
    monkeypatch.setattr(setup, "time", SimpleNamespace(monotonic=lambda: next(ticks), sleep=lambda _: None))

    def screenshot(path):
        frames.append(b"\x89PNG\r\n\x1a\n\x00\xff" + bytes([len(frames)]))
        path.write_bytes(frames[-1])
        return path

    reader = object.__new__(setup.SetupReader)
    reader.cv2 = SimpleNamespace(imread=lambda path: Path(path).read_bytes())
    reader.reader = SimpleNamespace(readtext=lambda *a, **kw: [
        "ReactOS LiveCD Language Keyboard layout", "private guest text"
    ])
    return reader, SimpleNamespace(name="fake", screenshot=screenshot), frames


def test_installer_keeps_steps_without_frames(display, tmp_path, capsys, caplog):
    caplog.set_level("DEBUG", logger=setup.__name__)
    reader, hv, frames = display
    reader.evidence_dir = tmp_path / "shots"
    reader.wait(hv, "language", consecutive=2)
    with pytest.raises(AssertionError, match="Expected menu"):
        reader.wait(hv, "menu", timeout=4)
    assert len(frames) == 4
    assert not list(reader.evidence_dir.glob("*.png"))
    log = (reader.evidence_dir / "steps.log").read_text()
    assert "language  wait=" in log and "timeout-menu  wait=" in log
    assert "private guest text" not in log
    assert "private guest text" not in capsys.readouterr().out
    assert "private guest text" not in caplog.text
    assert caplog.text.count("Waiting for menu, observed language") == 1


def test_no_frame_without_opt_in_or_during_empty_wait(display, tmp_path):
    reader, hv, frames = display
    reader.wait(hv, "language")
    reader.evidence_dir = tmp_path
    with pytest.raises(AssertionError):
        reader.wait(hv, "menu", timeout=0)
    assert len(frames) == 1 and not list(tmp_path.iterdir())


def test_reject_unsafe_label_before_capture(display, tmp_path):
    reader, hv, frames = display
    reader.evidence_dir = tmp_path
    with pytest.raises(ValueError):
        reader.wait(hv, "../unsafe", timeout=1)
    assert not frames and not list(tmp_path.iterdir())


def test_preserve_previous_capture(display, tmp_path):
    reader, hv, frames = display
    reader.evidence_dir = tmp_path
    existing = tmp_path / "0001-language.png"
    existing.write_bytes(b"previous")
    reader.wait(hv, "language")
    assert existing.read_bytes() == b"previous"
    assert list(tmp_path.glob("*.png")) == [existing]
