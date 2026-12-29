"""Python ports of all numbered ahk_tests cases, originally by Edijs Kolesnikovics et al."""
import io
import os
import re
from pathlib import Path

import pytest
from vmtest import applications, job_control
from vmtest.config import native_settings
from vmtest.live import guest_description


@pytest.fixture(scope="session")
def desktop_baseline(request):
    from vmtest.hv.ahk import desktop
    image = Path(os.environ["VMTEST_AHK_ISO"])
    digest = applications.media_manifest(image)["sha256"][image.name]
    frozen = applications.desktop_config().get("desktop", {}).get("baseline")
    root = request.config.pluginmanager.get_plugin("vmtest-results").directory / "desktop"
    if private := os.getenv("VMTEST_DESKTOP_WORK"):
        root = Path(private)
    root.mkdir()
    with desktop(image, root, digest, installed=applications.installed_settings(),
                 snapshot=True, baseline=frozen) as baseline:
        yield baseline


@pytest.fixture
def ahk_guest(case_evidence, request):
    image = os.getenv("VMTEST_AHK_ISO")
    if not image:
        pytest.skip("select the disposable UI test CD with VMTEST_AHK_ISO")
    from vmtest.hv.ahk import desktop, restored
    installed = applications.installed_settings()
    key, label = request.node.obj.application_case
    if installed and "exe" not in applications.CATALOG["suites"][key]:
        pytest.skip("ReactOS LiveCD-specific desktop scenario")
    suite, settings, expected = applications.preflight(key, label)
    request.node.application_inputs = suite, settings
    report = request.config.pluginmanager.get_plugin("vmtest-results")
    row = report.cases[request.node]
    row["worker"] = os.getenv("VMTEST_WORKER", "desktop")
    profile = "Installed desktop" if installed else "LiveCD"
    report.live.start(row, row["worker"], f"{profile} · {guest_description(native_settings())}", preparing=True)
    if "baseline" in settings or settings.get("reuse_snapshot"):
        baseline = request.getfixturevalue("desktop_baseline")
        manager = restored(baseline, case_evidence, expected, row)
    else:
        manager = desktop(image, case_evidence, expected, installed=installed)
    with manager as guest:
        report.live.running(row)
        yield guest


class TestClipboard:
    def test_copy_file(self, ahk_guest):
        """ReactOS/clipboard/1.copy_file — round trip one real CF_HDROP file."""
        guest = ahk_guest
        name = "clipboard_copy_file.txt"
        # Fixture from copy_file.ahk by Edijs Kolesnikovics (2014), LGPL-2.1-or-later.
        path = "C:\\" + name
        other = path + ".other"
        app = applications.Application(guest, {}, {})
        for file in (path, other):
            app.create(file, "file_contents\n")
        guest("clear")
        assert guest("read") == "EMPTY"
        guest("text " + name)
        assert guest("read") == "TEXT " + path
        guest("drop " + name + ".other")
        assert guest("read") == "DROP 1 " + other
        guest("drop " + name)
        assert guest("read") == "DROP 1 " + path
        guest("clear")


def window_image(screen, rect):
    left, top, right, bottom = rect
    assert 0 <= left < right <= screen.width and 0 <= top < bottom <= screen.height
    assert rect != (0, 0, screen.width, screen.height), "Expected a window, got the desktop"
    return screen.crop(rect)


def compare_bitmap(saved, expected):
    from PIL import ImageChops
    assert saved.size == expected.size, "Expected just the Calculator window"
    assert any(hi - lo > 15 for lo, hi in saved.getextrema()), "Blank bitmap"
    difference = ImageChops.difference(saved, expected)
    if any(hi > 15 for _, hi in difference.getextrema()):
        pixels = saved.tobytes("raw", "RGB", 0, -1)
        if (pixels.startswith(bytes.fromhex("ff000000ff000000ff")) and
                pixels[9:] == expected.tobytes("raw", "RGB", 0, -1)[:-9]):
            pytest.fail("Paint BMP starts with red, green and blue. Image shifted by three pixels.")
        raise AssertionError("Calculator pixels changed")


class TestPaint:
    def test_SaveScreenShot(self, ahk_guest, case_evidence):
        """ReactOS/Paint/1.SaveScreenShot — CORE-6093."""
        from PIL import Image

        guest = ahk_guest
        app = applications.Application(guest, {}, {})
        system = app.system_info("system_dir")
        path = r"C:\ActiveWnd.bmp"
        assert not app.exists(path)

        def foreground(pid, cls):
            app.until(lambda: app.window_state(pid, cls), f"Missing {cls} window")
            app.window(pid, cls, "focus")
            app.until(lambda: "active" in app.window_state(pid, cls), f"Cannot focus {cls}")
            app.sleep(0.4)  # Let the guest finish painting before QEMU captures the frame.
            x, y, w, h = app.rect()
            return x, y, x + w, y + h

        def calculator():
            pid = app.run(f'"{system}\\calc.exe"')
            return pid, foreground(pid, "#32770")

        paint = app.run(f'"{system}\\mspaint.exe"')
        cls = "MSPaintApp"
        foreground(paint, cls)
        app.window(paint, cls, "minimize")
        app.until(lambda: "minimized" in app.window_state(paint, cls), "Paint did not minimize")
        calc, original = calculator()
        guest("clear")
        assert guest("read") == "EMPTY"
        expected = window_image(guest.screen("01-calculator"), original)
        app.keys("!{PrintScreen}")
        guest.wait("read", "BITMAP %d %d" % expected.size)
        app.window(calc, "#32770", "close")
        foreground(paint, cls)

        def has(control):
            return app.dialog(paint, control, "has") == "1"

        def accept():
            app.dialog(paint, 1, "click")  # IDOK
            app.until(lambda: not has(0), "Paint dialog did not close")

        def attributes():
            app.window(paint, cls, "command", 254)
            app.until(lambda: has(711) and has(712), "Missing Image Attributes controls")

        attributes()
        for control in (711, 712):
            app.dialog(paint, control, "edit", "10")
        accept()
        attributes()
        assert app.dialog(paint, 711, "get") == app.dialog(paint, 712, "get") == "10"
        accept()
        app.window(paint, cls, "command", 224)  # Edit > Paste
        app.window(paint, cls, "command", 204)  # File > Save As
        file_type, combo, edit = 0x470, 0x47C, 0x480  # Win32 cmb1, cmb13 and edt1
        app.until(lambda: has(file_type) and (has(combo) or has(edit)), "Missing Save As controls")
        app.dialog(paint, file_type, "select", "*.bmp")
        assert not app.exists(path)
        app.dialog(paint, combo if has(combo) else edit, "set", path)
        accept()
        app.until(lambda: app.exists(path), "Paint did not save the bitmap")
        guest.screen("02-paint")
        app.window(paint, cls, "close")

        data = app.read_bytes(path)
        (case_evidence / "ActiveWnd.bmp").write_bytes(data)
        with Image.open(io.BytesIO(data), formats=["BMP"]) as image:
            assert image.size == expected.size, "Expected just the Calculator window"
            saved = image.convert("RGB")
        calc, reopened = calculator()
        current = window_image(guest.screen("03-relaunched"), reopened)
        app.window(calc, "#32770", "close")
        compare_bitmap(saved, current)
        compare_bitmap(saved, expected)


TestClipboard.test_copy_file.application_case = "ReactOS/clipboard", "1.copy_file"
TestPaint.test_SaveScreenShot.application_case = "ReactOS/Paint", "1.SaveScreenShot"


def _port(key, label):
    def test(self, request, ahk_guest):
        applications.exercise(ahk_guest, key, label, *request.node.application_inputs)

    test.application_case = key, label
    test.__doc__ = f"{key} / {label}"
    return test


for _key, _suite in applications.CATALOG["suites"].items():
    if _key in ("ReactOS/clipboard", "ReactOS/Paint"):
        continue
    _name = job_control.app_class(_key)
    _methods = {"test_" + re.sub(r"\W+", "_", label): _port(_key, label)
                for label in _suite["cases"]}
    globals()[_name] = type(_name, (), _methods)
