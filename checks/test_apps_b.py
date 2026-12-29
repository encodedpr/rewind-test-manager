"""Offline behavioral checks for Python application cases. No guest is started."""
import io
import os
import secrets
from unittest.mock import Mock

import pytest

from vmtest.applications import CATALOG, apps_b, preflight
from vmtest.applications.desktop import Application


@pytest.mark.parametrize("suite,case,variable", [
    ("TeamViewer/7.0", "2.demo_partner", "VMTEST_TEAMVIEWER_PASSWORD"),
    ("UltraVNC/1.0.9.6.2", "2.view_vnc", "VMTEST_VNC_PASSWORD"),
    ("WinRAR/3.80", "2.ExtractPwdProtected", "VMTEST_WINRAR_PASSWORD"),
])
def test_private_inputs_required_only_for_authentication(monkeypatch, suite, case, variable):
    monkeypatch.setenv("VMTEST_AHK_ISO", "ui.iso")
    monkeypatch.delenv("VMTEST_AHK_CONFIG", raising=False)
    package = CATALOG["suites"][suite]["package"]
    manifest = {"sha256": {"ui.iso": "digest"}, "assets": {"Apps/" + package: {}}}
    monkeypatch.setattr("vmtest.applications.media_manifest", lambda path: manifest)
    monkeypatch.delenv(variable, raising=False)
    before = preflight(suite, "1.install")
    with pytest.raises(pytest.skip.Exception, match=variable):
        preflight(suite, case)
    monkeypatch.setenv(variable, "")
    with pytest.raises(pytest.skip.Exception, match=variable):
        preflight(suite, case)
    monkeypatch.setenv(variable, secrets.token_hex(4))
    assert preflight(suite, case) == before


def test_private_control_input_sends_value_without_logging_it(monkeypatch, tmp_path):
    from vmtest.hv.ahk import Desktop
    variable = "VMTEST_VNC_PASSWORD"
    monkeypatch.setenv(variable, secrets.token_hex(4))
    wire = io.BytesIO()
    secret = os.environ[variable].encode().hex()
    echoes = f"appcmd probe\nOK 31\nappcmd set 4564697431 {secret}\nOK -\n"
    guest = Desktop(None, Mock(sendall=wire.write), io.BytesIO(echoes.encode()), tmp_path)
    app = Application(guest, {}, {})
    app.set_private_text("Edit1", variable)
    field = wire.getvalue().splitlines()[-1].split()[-1]
    assert bytes.fromhex(field.decode()) == os.environ[variable].encode()
    assert [line.split()[2:4] for line in (tmp_path / "steps.log").read_text().splitlines()] == [
        ["probe", "OK"], ["set", "OK"],
    ]


def test_private_control_input_masks_serial_failures(monkeypatch):
    variable = "VMTEST_VNC_PASSWORD"
    monkeypatch.setenv(variable, secrets.token_hex(4))

    def guest(command):
        if command == "appcmd probe":
            return "31"
        raise RuntimeError(command)

    app = Application(guest, {}, {})
    with pytest.raises(RuntimeError, match="^Failed to set private control$") as failure:
        app.set_private_text("Edit1", variable)
    assert failure.value.__context__ is None


@pytest.mark.parametrize("label,expected", [
    ("1.space", "Hello, World "),
    ("2.space_lite", "Hello, World | this is a space -> "),
])
def test_window_titles_preserve_trailing_space(label, expected):
    run = apps_b.CASES["Window title space", label]
    app = Mock()
    app.value.return_value = r"D:\Apps"
    app.title.return_value = expected
    run(app)
    app.title.return_value = expected.rstrip()
    with pytest.raises(AssertionError):
        run(app)


@pytest.mark.parametrize("endpoint", [
    "https://example.invalid/", "http://127.0.0.1@example.invalid/",
    "http://127.0.0.1/\r\n", "file:///C:/notes", "http://127.0.0.1\\@example.invalid/",
])
def test_offline_browser_rejects_nonlocal_or_malformed_fixture(endpoint):
    app = Mock()
    app.value.return_value = endpoint
    with pytest.raises(ValueError):
        apps_b.opera_address(app)
    app.launch.assert_not_called()


def test_local_service_boundary():
    app = Mock()
    app.value.return_value = "example.invalid"
    for run in (apps_b.telnet, apps_b.connect_irc, apps_b.demo_partner, apps_b.send_mail,
                apps_b.ftp_connect, apps_b.view_vnc):
        with pytest.raises(ValueError):
            run(app)
    app.launch.assert_not_called()


def test_mail_profile_targets_local_fixture_only():
    app = Mock()
    app.value.side_effect = {"smtp_host": "127.0.0.1", "appdata": r"C:\AppData"}.__getitem__
    app.clipboard.return_value = "test@example.invalid"
    app.until.side_effect = lambda predicate, message: predicate()
    apps_b.send_mail(app)
    app.media.assert_not_called()
    prefs = next(c.args[1] for c in app.write.call_args_list if c.args[0].endswith("prefs.js"))
    assert 'mail.smtpserver.smtp1.hostname", "127.0.0.1"' in prefs
    assert 'mail.server.server2.hostname", "127.0.0.1"' in prefs
    assert "password" not in prefs.lower()
    app.gone.assert_called_with("Compose:")


def test_codec_requires_both_streams():
    app = Mock()
    app.value.return_value = r"C:\AppData"
    app.media.return_value = r"D:\Media\Foundry accident.mp4"
    app.rect.return_value = (0, 0, 448, 384)
    app.until.side_effect = lambda predicate, message: predicate() or pytest.fail(message)
    lines = ["Stream 0", "Type: Video", "Codec: H264 - MPEG-4 AVC (part 10) (avc1)",
             "Resolution: 440x360", "Frame rate: 6", "Decoded format: Planar 4:2:0 YUV",
             "Stream 1", "Type: Audio", "Codec: MPEG AAC Audio (mp4a)", "Channels: Stereo",
             "Sample rate: 44100 Hz"]
    app.clipboard.side_effect = lines
    apps_b.codec_information(app)
    lines[-1] = "Sample rate: 22050 Hz"
    app.clipboard.side_effect = lines
    with pytest.raises(AssertionError, match="44100 Hz"):
        apps_b.codec_information(app)


def test_vnc_connects_with_viewer_only():
    app = Mock()
    app.value.side_effect = {"vnc_host": "127.0.0.1", "vnc_title": "Dummy screen"}.__getitem__
    app.exe = r"C:\Apps\UltraVNC\winvnc.exe"
    app.text.return_value = "127.0.0.1::1337"
    apps_b.view_vnc(app)
    app.set_private_text.assert_called_once_with("Edit1", "VMTEST_VNC_PASSWORD")
    app.run.assert_called_once_with(r'"C:\Apps\UltraVNC\vncviewer.exe"')
    app.launch.assert_not_called()
    app.gone.assert_called_with("Dummy screen")


def test_tile_world_uses_game_folder_for_relative_data():
    app = Mock(exe=r"C:\Program Files\Tile World\tworld.exe")
    app.title.return_value = "Tile World - A Fleeting Memory"
    apps_b.move_tanks(app)
    command = app.run.call_args.args[0]
    assert r'cd /d "C:\Program Files\Tile World"' in command and "tworld.exe" in command


def test_winrar_stores_a_file_instead_of_a_temp_directory():
    app = Mock(exe=r"C:\Program Files\WinRAR\WinRAR.exe")
    app.temp.side_effect = lambda name: "C:\\Temp\\" + name
    app.exists.return_value = False
    app.rect.return_value = (110, 110, 768, 555)
    app.screen.return_value.width = 1024
    app.read.return_value = "drag_and_drop_test"
    apps_b.drag_and_drop(app)
    assert app.launch.call_args_list[0].args[0].startswith("a -ep ")
    app.mouse.assert_not_called()
    app.drag.assert_called_once_with(35, 181, 913, -109)


def test_tux_paint_waits_for_canvas_and_validates_stroke():
    app = Mock()
    # The splash also has a white background. Its palette is not visible yet.
    app.pixel.side_effect = [0xffffff, 0xff0000, 0xffffff, 0xffffff, 0]
    app.until.side_effect = lambda check, message, **kw: check() or check() or pytest.fail(message)
    apps_b.paint(app)
    assert app.pixel.call_count == 5
    assert app.pixel.call_args_list[0].args == (273, 516)
    app.drag.assert_called_once()


def test_vlc_never_measures_an_unrelated_foreground_dialog():
    app = Mock()
    app.text.return_value = app.media.return_value = r"D:\Media\Foundry accident.mp4"
    app.video_ready.side_effect = [False, True]
    app.rect.return_value = (10, 20, 448, 485)
    app.until.side_effect = lambda check, message: check() or check() or pytest.fail(message)
    apps_b.vlc_086i(app)
    assert app.video_ready.call_count == 2
    app.rect.assert_called_once()


def test_gcc_exits_child_shell_without_closing_shared_console():
    app = Mock(exe=r"C:\RosBE\RosBE.cmd")
    app.temp.side_effect = lambda name: "C:\\Temp\\" + name
    app.value.return_value = r"C:\ReactOS"
    app.exists.side_effect = [False, False, True, True]
    app.size.return_value = 1
    app.read.return_value = "Write this text to file\n" * 2
    app.running.return_value = False
    app.until.side_effect = lambda test, *args, **kwargs: test() or pytest.fail("condition failed")
    apps_b.gcc_compile(app)
    app.close.assert_not_called()
    app.type.assert_called_with("exit")
    app.running.assert_called_with("cmd.exe")


def test_tile_world_rejects_intro_data_instead_of_testing_wrong_level():
    app = Mock(exe=r"C:\Program Files\Tile World\tworld.exe")
    app.title.return_value = "Tile World - KEYS AND CHIPS"
    app.rect.return_value = (10, 20, 650, 495)
    app.until.side_effect = lambda check, message: check() or pytest.fail(message)
    with pytest.raises(RuntimeError, match="A Fleeting Memory"):
        apps_b.move_tanks(app)
    app.pixel.assert_not_called()


def test_vlc_waits_for_video_menu_before_choosing_snapshot():
    from unittest.mock import call
    app = Mock()
    app.temp.return_value = r"C:\Temp\snap"
    app.exists.return_value = False
    app.value.return_value = r"C:\AppData"
    apps_b.take_snapshot(app)
    app.assert_has_calls([call.keys("!v"), call.sleep(0.5), call.keys("{Down 12}{Enter}")])


def test_vlc_checks_focus_again_after_the_player_resizes():
    app = Mock()
    app.value.return_value = r"C:\AppData"
    app.media.return_value = r"D:\Media\Foundry accident.mp4"
    app.video_ready.side_effect = [True, False, True]
    app.rect.return_value = (10, 20, 448, 485)
    app.until.side_effect = lambda check, message: check() or check() or pytest.fail(message)
    apps_b.vlc_video(app)
    assert app.video_ready.call_count == 3
