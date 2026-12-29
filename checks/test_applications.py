"""Host-only checks for the Python desktop scenarios."""
import json
from types import SimpleNamespace

import pytest


def test_snapshot_requires_matching_media_and_private_copy(tmp_path):
    import hashlib
    from vmtest.hv.rostests import copy_baseline
    src = tmp_path / "snapshot"
    src.mkdir()
    frozen = src / "scratch.qcow2"
    frozen.write_bytes(b"saved state")
    config = dict(sha256=hashlib.sha256(frozen.read_bytes()).hexdigest(), directory=str(src))
    record = dict(sha256="cd", base_sha256="base", target="ws2003", snapshot="ready")
    (src / "media.json").write_text(json.dumps(record))
    work = tmp_path / "work"
    work.mkdir()
    for key in record:
        with pytest.raises(ValueError, match="identity"):
            copy_baseline(config, work, {**record, key: "different"})
    assert not list(work.iterdir())
    copy_baseline(config, work, record)
    scratch = work / "scratch.qcow2"
    assert scratch.read_bytes() == frozen.read_bytes() and not scratch.samefile(frozen)
    scratch.write_bytes(b"installed an app")
    assert frozen.read_bytes() == b"saved state"
    with pytest.raises(FileExistsError):
        copy_baseline(config, work, record)
    frozen.write_bytes(b"modified")
    with pytest.raises(ValueError, match="digest"):
        copy_baseline(config, tmp_path, record)


def test_installed_target_includes_skips(monkeypatch, tmp_path):
    from vmtest.report import _target
    cfg = tmp_path / "local.toml"
    cfg.write_text('[installed]\ntarget="ws2003"\n')
    monkeypatch.setenv("VMTEST_AHK_CONFIG", str(cfg))
    assert _target(SimpleNamespace(fixturenames=["ahk_guest"])) == "ws2003"
    assert _target(SimpleNamespace(fixturenames=["rostests_guest"])) == "reactos"


def test_unfinished_cd_stops_once_before_running_desktop_cases(monkeypatch, tmp_path):
    import conftest
    image = tmp_path / "ui.iso"
    image.touch()
    monkeypatch.setenv("VMTEST_AHK_ISO", str(image))
    monkeypatch.delenv("VMTEST_AHK_CONFIG", raising=False)
    config = SimpleNamespace(option=SimpleNamespace(collectonly=False))
    cases = [SimpleNamespace(fixturenames=["ahk_guest"])] * 2
    with pytest.raises(pytest.UsageError, match="build.json"):
        conftest.pytest_collection_modifyitems(config, cases)
    conftest.pytest_collection_modifyitems(config, [SimpleNamespace(fixturenames=[])])
    config.option.collectonly = True
    conftest.pytest_collection_modifyitems(config, cases)


def test_builtin_cases_use_the_same_pinned_cd(monkeypatch, tmp_path):
    from vmtest.applications import preflight
    cfg = tmp_path / "desktop.toml"
    cfg.write_text('[desktop.baseline]\nsha256="expected"\ndirectory="frozen"\n')
    monkeypatch.setenv("VMTEST_AHK_CONFIG", str(cfg))
    monkeypatch.setenv("VMTEST_AHK_ISO", str(tmp_path / "ui.iso"))
    (tmp_path / "build.json").write_text(json.dumps({"sha256": {"ui.iso": "digest"}}))
    for key, label in (("ReactOS/Paint", "1.SaveScreenShot"), ("ReactOS/clipboard", "1.copy_file")):
        _, settings, digest = preflight(key, label)
        assert digest == "digest" and settings["baseline"]["sha256"] == "expected"
    cfg.write_text('[desktop.baseline]\nsha256="expected"\n[suite."ReactOS/Paint".baseline]\nsha256="other"\n')
    with pytest.raises(ValueError, match="session"):
        preflight("ReactOS/Paint", "1.SaveScreenShot")


def test_restored_desktop_slices_only_current_log(tmp_path):
    import io
    from unittest.mock import Mock
    from vmtest.hv.ahk import restored
    root = tmp_path / "guest"
    root.mkdir()
    (root / "media.json").write_text("{}")
    log = root / "boot.log"
    log.write_bytes(b"previous")
    guest = Mock(digest="cd", work=root)
    guest.dispatch.boot_debug = b"boot\n"
    guest.dispatch.cfg = {"connect_timeout_s": 3}
    guest.connection.makefile.side_effect = [io.BytesIO(), io.BytesIO()]
    for i in range(2):
        folder = tmp_path / str(i)
        folder.mkdir()
        row = {}
        with restored(guest, folder, "cd", row):
            with log.open("ab") as output:
                output.write(bytes([i]))
        assert guest.reader.closed and (folder / "com1-case.log").read_bytes() == b"boot\n" + bytes([i])
        assert row["during_test"]["serial"] == [5, 6]
    with pytest.raises(ValueError, match="media"):
        with restored(guest, tmp_path, "other"):
            pytest.fail("changed media must be rejected")
    assert guest.dispatch.restore.call_count == 2


@pytest.mark.parametrize("fmt", ["vdi", "raw"])
def test_installed_boot_uses_pinned_read_only_base(monkeypatch, tmp_path, fmt):
    from vmtest.hv import rostests
    import hashlib
    base = tmp_path / ("private." + fmt)
    base.write_bytes(b"baseline")
    iso = tmp_path / "test.iso"
    iso.write_bytes(b"test")
    installed = dict(base=str(base), sha256="a"*64, target="ws2003")
    def attempt():
        with rostests.boot_tests(iso, tmp_path / "guest", ui_port=123, installed=installed):
            pytest.fail("must not start a real VM")
    monkeypatch.setattr(rostests, "vm_slot", lambda *args: pytest.fail("unexpected launch"))
    commands = []
    def create(cmd, **kwargs):
        commands.append(cmd)
        raise InterruptedError
    monkeypatch.setattr(rostests.subprocess, "run", create)
    with pytest.raises(ValueError, match="digest"):
        attempt()
    assert not commands
    installed["sha256"] = hashlib.sha256(base.read_bytes()).hexdigest()
    with pytest.raises(InterruptedError):
        attempt()
    assert commands[0][1:] == ["create", "-f", "qcow2", "-F", fmt, "-b", str(base), "scratch.qcow2"]


def test_complete_applications_inventory():
    import test_ahk
    from vmtest.applications import CATALOG, SCENARIOS
    suites = CATALOG["suites"]
    assert len(suites) == 87
    assert sum(len(s["cases"]) for s in suites.values()) == 179
    expected = set()
    for key, suite in suites.items():
        if key in ("ReactOS/Paint", "ReactOS/clipboard"):
            continue
        for label in suite["cases"]:
            expected.add((key, label))
            if label == "1.install":
                assert suite["package"] and suite["exe"] and suite["pages"]
                assert any(len(page) > 2 for page in suite["pages"])
            else:
                assert callable(SCENARIOS[key, label])
    assert len(SCENARIOS) == 94
    nodes = [method.application_case for cls in vars(test_ahk).values()
             if isinstance(cls, type) for method in vars(cls).values() if hasattr(method, "application_case")]
    expected.update({("ReactOS/clipboard", "1.copy_file"), ("ReactOS/Paint", "1.SaveScreenShot")})
    assert len(nodes) == len(expected) == 179 and set(nodes) == expected


def test_applications_input_and_rpc_preserve_whitespace():
    from vmtest.applications.desktop import Application, key_events
    assert key_events("!{PrintScreen}") == [18, 44, -44, -18]
    assert key_events("^a{Down 2}") == [17, 65, -65, -17, 40, -40, 40, -40]
    with pytest.raises(ValueError):
        key_events("{UNKNOWN}")
    calls = []
    def guest(cmd):
        calls.append(cmd)
        return "31" if cmd == "appcmd probe" else "205820"
    app = Application(guest, {}, {})
    assert app.title() == " X "
    assert calls == ["appcmd probe", "appcmd title"]


def test_install_checks_wizard_and_result():
    from vmtest.applications import CATALOG, install
    for suite in CATALOG["suites"].values():
        if "pages" not in suite:
            continue
        calls = []
        def record(*args, **kwargs):
            calls.append(args)
            return 1
        app = SimpleNamespace(exe=r"C:\Example\done.exe", run=record, wait=record, gone=record,
                              settings=dict(programs=r"C:\Program Files", windows=r"C:\Windows", install_timeout_s=5),
                              keys=record, set_text=record, click=record, close=record,
                              visible=lambda c: False, check=record, copy=record, mkdir=record,
                              exists=lambda p: p.endswith("vbrun60sp6.exe"), reg=lambda *args: "installed",
                              until=lambda f, message, **kw: pytest.fail(message) if not f() else True)
        with pytest.raises(pytest.fail.Exception, match="installed file"):
            install(app, suite, r"X:\Apps\setup.exe")
        assert len(calls) >= len(suite["pages"]) + 1


def test_missing_applications_media_before_boot(monkeypatch, tmp_path):
    from vmtest.applications import preflight
    iso = tmp_path / "ahk.iso"
    iso.write_bytes(b"media")
    monkeypatch.setenv("VMTEST_AHK_ISO", str(iso))
    monkeypatch.delenv("VMTEST_AHK_CONFIG", raising=False)
    (tmp_path / "build.json").write_text(json.dumps({"assets": {}}))
    with pytest.raises(pytest.skip.Exception, match="7zip_9.20_Setup.exe"):
        preflight("7-Zip/9.20", "1.install")


def test_applications_media_preflight_and_local_settings(monkeypatch, tmp_path):
    from vmtest.applications import preflight
    iso = tmp_path / "ahk.iso"
    cfg = tmp_path / "local.toml"
    cfg.write_text('[desktop]\ninstall_timeout_s=30\n[suite."7-Zip/9.20"]\npackage="7z.exe"\n')
    monkeypatch.setenv("VMTEST_AHK_ISO", str(iso))
    monkeypatch.setenv("VMTEST_AHK_CONFIG", str(cfg))
    (tmp_path / "build.json").write_text(json.dumps({
        "assets": {"Apps/7z.exe": "a"*64}, "sha256": {"ahk.iso": "b"*64}}))
    suite, settings, digest = preflight("7-Zip/9.20", "2.AddArchive")
    assert suite["package"] == "7z.exe" and digest == "b"*64 and settings["install_timeout_s"] == 30
    cfg.write_text('[desktop]\ninstall_timeout_s=-1\n[suite."7-Zip/9.20"]\npackage="7z.exe"\n')
    with pytest.raises(ValueError, match="install_timeout_s"):
        preflight("7-Zip/9.20", "1.install")


def test_installer_cannot_pass_with_a_preexisting_target():
    from vmtest.applications import CATALOG, install
    app = SimpleNamespace(exe=r"C:\Program Files\7-Zip\7zFM.exe", exists=lambda path: True)
    with pytest.raises(AssertionError, match="already exists"):
        install(app, CATALOG["suites"]["7-Zip/9.20"], r"X:\Apps\7z.exe")


@pytest.mark.parametrize("key", ["Microsoft XML/3.0", "Microsoft Visual Basic/Common Controls 6.0"])
def test_inbox_dll_still_requires_completed_wizard(key):
    from unittest.mock import Mock
    from vmtest.applications import CATALOG, install
    suite = CATALOG["suites"][key]
    app = Mock(exe=suite["exe"].format(windows=r"C:\ReactOS"), settings={"install_timeout_s": 10})
    app.exists.return_value = True
    install(app, suite, suite["package"])
    app.run.assert_called_once()
    app.wait.assert_called_with(*suite["pages"][-1][:2], timeout=10)
    app.gone.assert_called_with(*suite["pages"][-1][:2], timeout=10)
    app.wait.side_effect = TimeoutError("missing wizard")
    with pytest.raises(TimeoutError, match="missing wizard"):
        install(app, suite, suite["package"])


def test_installed_shell_paths_override_synthetic_livecd_paths(monkeypatch):
    from unittest.mock import Mock
    from vmtest import applications
    app = Mock()
    app.env.return_value = r"C:\AppData"
    app.reg.side_effect = lambda hive, key, name: "C:\\Users\\Administrator\\" + name
    monkeypatch.setattr(applications, "Application", lambda *args: app)
    monkeypatch.setattr(applications, "installed_settings", lambda: {"target": "reactos"})
    applications.exercise(None, "test", "1.install", {"exe": "app.exe"}, {})
    app.rpc.assert_called_once_with("prepare")
    assert app.settings["appdata"] == r"C:\Users\Administrator\AppData"
    assert app.settings["desktop"] == r"C:\Users\Administrator\Desktop"
    applications.exercise(None, "test", "1.install", {"exe": "app.exe"}, {"desktop": r"C:\custom"})
    assert app.settings["desktop"] == r"C:\custom"


def test_installer_matches_observed_screens_and_versioned_path():
    from vmtest.applications import CATALOG
    suites = CATALOG["suites"]
    assert suites["SMPlayer/0.6.9"]["pages"][1][1] in "Setup will guide you through the installation of SMPlayer"
    assert suites["DosBlaster/2.5"]["exe"].endswith(r"\DosBlaster\2.5\dosbox.exe")


@pytest.mark.parametrize("key,caption,warning", [
    ("OpenTTD/1.2.2", "OpenTTD 1.2.2", "Downloading of OpenGFX failed"),
    ("WinBoard/4.2.7", "NTVDM Subsystem", "WOW16 applications are not supported"),
])
def test_blocking_dialog_reported_instead_of_unrelated_missing_window(key, caption, warning):
    from vmtest.applications import Application, CATALOG
    app = Application(lambda cmd: "31", CATALOG["suites"][key], {})
    app.rpc = lambda verb, t, text: "1" if (t, text) == (caption, warning) else "0"
    with pytest.raises(RuntimeError, match=warning):
        app.wait("Installer", "Finish", timeout=0)


def test_video_ready_dismisses_only_known_directx_warning():
    from vmtest.applications import Application
    from unittest.mock import Mock
    app = Application(lambda cmd: "31", {}, {})
    app.rpc = Mock(return_value="0")
    app.click = Mock()
    app.gone = Mock()
    app.focus = Mock()
    assert not app.video_ready("VLC")
    app.click.assert_not_called()
    app.focus.assert_not_called()
    app.exists_window = Mock(return_value=True)
    app.rpc.side_effect = lambda verb, t, text: "1" if t == "ReactOS - no 3D acceleration" else "0"
    assert not app.video_ready("VLC")
    app.click.assert_called_once_with("Button1")
    app.gone.assert_called_once_with("ReactOS - no 3D acceleration")
    app.focus.assert_called_once_with("VLC")


def test_installer_requires_registry_and_output():
    from unittest.mock import Mock
    from vmtest.applications import CATALOG, install
    app = Mock(exe=r"C:\Program Files\7-Zip\7zFM.exe", settings={"install_timeout_s": 5})
    app.until.side_effect = lambda f, message, **kw: f() or pytest.fail(message)
    app.visible.return_value = False
    app.exists.side_effect = [False, True, False]
    app.reg.return_value = r"C:\Program Files\7-Zip\Uninstall.exe"
    suite = CATALOG["suites"]["7-Zip/9.20"]
    install(app, suite, r"X:\Apps\7z.exe")
    assert app.wait.call_count == app.click.call_count == 2
    app.reg.return_value = ""
    with pytest.raises(pytest.fail.Exception, match="registry"):
        install(app, suite, r"X:\Apps\7z.exe")


@pytest.mark.parametrize("key,text,button", [
    ("SMPlayer/0.6.9", "Choose Start Menu Folder", "Button2"),
    ("ReactOS Build Environment/2.0", "A REG-File was generated", "Button1"),
])
def test_installer_handles_intermediate_dialog_before_completion(key, text, button):
    from vmtest.applications import CATALOG
    pages = CATALOG["suites"][key]["pages"]
    assert pages[-2][1:] == [text, button]
    assert pages[-1][1] == "Completing"


def test_offline_app_requirements_respect_overrides_and_hide_inputs(tmp_path, monkeypatch):
    from vmtest import applications
    monkeypatch.setenv("VMTEST_VNC_PASSWORD", "private-value")
    key = "7-Zip/9.20"
    cfg = {"suite": {key: {"package": "custom.exe", "fixture_program": "service.exe"}}}
    data = applications.requirements(tmp_path, tmp_path, cfg)
    assert len(data["cases"]) == 179
    assert {"custom.exe", "service.exe"} <= set(data["missing_packages"])
    assert "private-value" not in str(data)
    (tmp_path / "custom.exe").write_bytes(b"offline")
    assert "custom.exe" not in applications.requirements(tmp_path, tmp_path, cfg)["missing_packages"]


def test_package_manifest_covers_all_external_guest_inputs(tmp_path):
    from pathlib import Path
    from vmtest import applications
    manifest = Path(__file__).resolve().parents[1] / "tests/packages.txt"
    names = [line.split(" | ")[1] for line in manifest.read_text(encoding="utf8").splitlines()
             if line and not line.startswith("#")]
    assert sorted(names) == applications.requirements(tmp_path, tmp_path, {})["missing_packages"]
