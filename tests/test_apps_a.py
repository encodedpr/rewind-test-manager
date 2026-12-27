"""Host checks for the first group of application ports. No guest or media needed."""
from unittest.mock import Mock

import pytest


def test_application_coverage_a_to_m():
    from vmtest.applications.apps_a import CASES
    assert len(CASES) == 49
    assert all(label.partition(".")[0].isdigit() and callable(action)
               for (_, label), action in CASES.items())
    assert ("7-Zip/4.65", "2.ExtractArchive") in CASES
    assert ("Mono .net Development Framework/2.11.2", "4.compile_console") in CASES


def test_archive_fallback_focuses_list_and_waits_for_selection():
    from vmtest.applications.apps_a import add_archive
    app = Mock()
    app.temp.return_value = r"C:\Temp\AHK_Test"
    app.exists.side_effect = [False, True]
    app.size.return_value = 10
    app.text.side_effect = ["0 object(s) selected", "0 object(s) selected", "1 object(s) selected"]
    app.until.side_effect = lambda condition, *a, **kw: condition() or condition() or pytest.fail("no selection")
    add_archive(app)
    app.rpc.assert_called_once_with("focuscontrol", "SysListView321")
    app.keys.assert_any_call("^a")


def test_filzip_continues_past_first_run_registration_without_registering():
    from vmtest.applications.apps_a import extract_filzip
    app = Mock()
    app.media.return_value = r"D:\Media\Filzip_TestFile.zip"
    app.temp.return_value = r"C:\Temp\Filzip_Test"
    app.exists_window.side_effect = lambda title: title == (
        "Associate with Filzip" if app.gone.called else "Registration")
    app.until.side_effect = lambda condition, message: condition() or pytest.fail(message)
    app.read.return_value = "Test was successfull."
    extract_filzip(app)
    app.keys.assert_any_call("!c")
    app.gone.assert_any_call("Registration")
    app.gone.assert_any_call("Associate with Filzip")


def test_dosbox_uses_virtual_keys_after_sdl_is_ready():
    from vmtest.applications.apps_a import dosbox_intro
    app = Mock()
    app.running.return_value = False
    app.title.return_value = "DOSBox 0.74, Program:  DOSBOX"
    app.until.side_effect = lambda condition, message: condition() or pytest.fail(message)
    dosbox_intro(app)
    app.video_ready.assert_called_with("DOSBox 0.")
    app.keys.assert_any_call("intro{Enter}")
    app.keys.assert_any_call("exit{Enter}")


def test_multi_rename_never_selects_the_system_root():
    from vmtest.applications.apps_a import multi_rename
    app = Mock()
    app.value.return_value = r"C:\Users\Administrator\AppData"
    app.wait.side_effect = TimeoutError("wrong folder")
    with pytest.raises(TimeoutError):
        multi_rename(app)
    app.wait.assert_called_with("Double Commander")
    app.keys.assert_not_called()


def test_extract_archive_checks_real_output():
    from vmtest.applications.apps_a import CASES
    extract = CASES["7-Zip/4.65", "2.ExtractArchive"]
    app = Mock()
    app.media.return_value = r"D:\Media\7Zip_TestFile.7z"
    app.temp.return_value = r"C:\Temp\7-Zip"
    app.until.side_effect = lambda condition, *a, **kw: condition() or pytest.fail("condition failed")
    app.exists.return_value = True
    app.read.return_value = "If you can read this, then test works.\r\n"
    extract(app)
    assert app.read.call_args.args[0].endswith(r"\TestFile.txt")
    app.read.return_value = "wrong text"
    with pytest.raises(AssertionError):
        extract(app)


@pytest.mark.parametrize("url", ["https://example.invalid/game.swf", "http://127.0.0.1@host/game.swf"])
def test_flash_rejects_nonlocal_fixture_before_launch(url):
    from vmtest.applications.apps_a import CASES
    app = Mock()
    app.value.return_value = url
    with pytest.raises(ValueError):
        CASES["Adobe Flash Player/10.3.183.25", "3.SA_LoadOnlineFlash"](app)
    app.launch.assert_not_called()
    app.run.assert_not_called()


def test_flash_uses_standalone_player_and_checks_content():
    from vmtest.applications.apps_a import CASES
    image = pytest.importorskip("PIL.Image")
    app = Mock()
    app.value.return_value = r"X:\Apps\Standalone Flash Player 10.3.183.25.exe"
    app.rect.return_value = (0, 0, 260, 220)
    empty = image.new("RGB", (260, 220))
    content = image.new("RGB", (260, 220), "white")
    app.screen.side_effect = [empty, content, empty, empty]
    play = CASES["Adobe Flash Player/10.3.183.25", "2.SA_LoadLocalFlash"]
    play(app)
    app.run.assert_called_once_with(f'"{app.value.return_value}"')
    app.launch.assert_not_called()
    with pytest.raises(AssertionError, match="did not change"):
        play(app)


def test_java_waits_for_configured_runtime_to_exit():
    from vmtest.applications.apps_a import CASES
    app = Mock(exe=r"C:\Program Files\Java\bin\javaw.exe")
    app.media.return_value = r"X:\Media\HelloWorldGui.class"
    app.running.return_value = False
    app.until.side_effect = lambda condition, *a, **kw: condition() or pytest.fail("condition failed")
    CASES["Java/6.25", "2.run_java_gui_app"](app)
    app.running.assert_called_with("javaw.exe")
    app.launch.assert_called_with(r'-cp "X:\Media" HelloWorldGui')


def test_multi_rename_requires_selected_test_files():
    from vmtest.applications.apps_a import multi_rename
    app = Mock()
    app.value.return_value = r"C:\Users\Administrator\AppData"
    app.guest.return_value = r"DROP 2 C:\BOOTSECT.OLD"
    app.until.side_effect = lambda condition, message: condition() or pytest.fail(message)
    with pytest.raises(pytest.fail.Exception, match="selection"):
        multi_rename(app)
    app.set_text.assert_not_called()
    app.guest.return_value = r"DROP 2 C:\Users\Administrator\AppData\doublecmd\TestPath\File1.txt"
    app.read.side_effect = ["Text file 1", "Text file 2"]
    app.exists.return_value = False
    multi_rename(app)
    app.keys.assert_any_call("^m")
    app.guest.side_effect = [None, RuntimeError("read: ERROR open"), app.guest.return_value]
    app.until.side_effect = lambda test, message: test() or test() or pytest.fail(message)
    app.read.side_effect = ["Text file 1", "Text file 2"]
    multi_rename(app)


def test_basic_compiles_without_typing_into_the_adapter_console():
    from vmtest.applications.apps_a import compile_basic
    app = Mock(exe=r"C:\Program Files\FreeBASIC\open-console.exe")
    app.temp.side_effect = lambda name: "C:\\Temp\\" + name
    app.until.side_effect = lambda condition, message: condition() or pytest.fail(message)
    app.exists.side_effect = [False, True, True]
    app.size.return_value = 512
    app.pixel.return_value = 0x102040
    app.running.return_value = False
    compile_basic(app)
    app.launch.assert_not_called()
    app.type.assert_not_called()
    assert app.run.call_args_list[0].args[0] == (
        r'"C:\Program Files\FreeBASIC\fbc.exe" "C:\Temp\Hanoi2.bas" -x "C:\Temp\Hanoi2.exe"')
    app.wait.assert_called_with("Hanoi2 by Mysoft")
