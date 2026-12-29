"""Run the diagnostic CLIs with all guest operations replaced by fakes."""

import importlib.util
import sys
from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from vmtest import config, hv
from vmtest.drivers import disk, setup
from vmtest.hv import vbox


@pytest.fixture
def cli(monkeypatch, tmp_path):
    calls, frames, keys = [], [], []

    def screenshot(path):
        assert path.is_relative_to(tmp_path) and not path.exists()
        path.write_bytes(b"frame")
        frames.append(path)
        return path

    @contextmanager
    def disposable(name, cfg, **options):
        assert cfg == {"name": name, "disposable": True, "hypervisor": "vbox"}
        calls.append((name, options))
        yield SimpleNamespace(screenshot=screenshot, is_running=lambda: True,
                              send_keys=lambda *args: keys.append(args))

    def forbidden(*args, **kwargs):
        pytest.fail("bypassed disposable guest guard")

    def target(*, target=None):
        name = target or "reactos"
        return name, {"name": name, "disposable": True, "hypervisor": "vbox"}

    scripts = config.REPO_ROOT / "scripts"
    monkeypatch.syspath_prepend(str(scripts))
    monkeypatch.setattr(config, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(config, "load_target", target)
    monkeypatch.setattr(vbox, "disposable_guest", disposable)
    monkeypatch.setattr(hv, "create_hv", forbidden)
    monkeypatch.setattr(disk, "restore_vdi", forbidden)
    monkeypatch.setattr(setup, "SetupReader", lambda: SimpleNamespace(wait=lambda *a, **kw: None))
    for package in ("PIL", "numpy", "cv2", "torch", "easyocr"):
        monkeypatch.setitem(sys.modules, package, None)
    monkeypatch.setenv("VMTEST_DISPOSABLE", "reactos")

    def run(script, *args):
        monkeypatch.setattr(sys, "argv", [script, *args])
        spec = importlib.util.spec_from_file_location(script, scripts / f"{script}.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        clock = iter([0, 0, 10])
        monkeypatch.setattr(module, "time", SimpleNamespace(
            monotonic=lambda: next(clock), sleep=lambda _: None, strftime=lambda _: "120000"),
            raising=False)
        module.main()

    return SimpleNamespace(run=run, calls=calls, frames=frames, keys=keys)


@pytest.mark.parametrize("script, args, target, options", [
    ("replay_keys", ["reactos", "--pristine", "--keep-running", "--step", "ALT+i|menu|0"],
     "reactos", {"restore": True, "keep_running": True}),
    ("capture_windows_setup", ["ws2003", "1"], "ws2003", {"restore": True}),
    ("send_keys", ["ENTER", "welcome"], "ws2003", {"running": True}),
    ("watch_screen", ["ws2003", "--duration", "1", "--no-ocr"], "ws2003", {"running": True}),
    ("open_reactos_setup", [], "reactos", {"keep_running": True}),
])
def test_guard_and_fresh_artifacts(cli, monkeypatch, script, args, target, options):
    monkeypatch.setenv("VMTEST_DISPOSABLE", target)
    cli.run(script, *args)
    cli.run(script, *args)
    assert cli.calls == [(target, options)] * 2
    if script != "open_reactos_setup":
        assert len(cli.frames) == 2
        assert cli.frames[0].parent != cli.frames[1].parent
        assert all(list(path.parent.glob("*.png")) for path in cli.frames)


@pytest.mark.parametrize("script, args", [
    ("send_keys", ["ENTER", "../escape"]),
    ("send_keys", ["ENTER", "C:\\unsafe"]),
    ("send_keys", ["ENTER", "CON.txt"]),
    ("send_keys", ["ENTER", "ready", "--wait", "nan"]),
    ("replay_keys", ["reactos", "--step", "ENTER|ok|1", "--step", "DOWN|../escape|1"]),
    ("replay_keys", ["reactos", "--step", "ENTER|ok|1", "--step", "WRONG|bad|1"]),
    ("replay_keys", ["reactos", "--step", "ENTER|ok|inf"]),
    ("replay_keys", ["reactos", "--settle", "-1"]),
    ("capture_windows_setup", ["ws2003", "0"]),
    ("open_reactos_setup", ["ws2003"]),
    ("watch_screen", ["ws2003", "--duration", "inf"]),
    ("watch_screen", ["ws2003", "--interval", "0"]),
])
def test_reject_before_opening_guest(cli, script, args):
    with pytest.raises(SystemExit):
        cli.run(script, *args)
    assert not cli.calls and not cli.keys and not cli.frames
