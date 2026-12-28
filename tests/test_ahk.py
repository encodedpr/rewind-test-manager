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
        path = guest("create " + name)
        other = guest("create " + name + ".other")
        assert path == "C:\\" + name and other == path + ".other"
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
        guest("start paint")
        guest.foreground("paint")
        guest("minimize paint")
        guest("start calc")
        original = guest.foreground("calc")
        guest("clear")
        assert guest("read") == "EMPTY"
        assert guest("saved") == "MISSING"
        expected = window_image(guest.screen("01-calculator"), original)
        guest("alt-printscreen")
        guest.wait("read", "BITMAP %d %d" % expected.size)
        guest("close calc")
        guest("focus paint")
        guest.foreground("paint")

        guest("command 254")  # Image > Attributes
        guest.wait("dialog", "ATTRIBUTES")
        for control in (711, 712):
            guest(f"set {control} 10")
        guest("accept")
        guest.wait("dialog", "NONE")
        guest("command 254")
        guest.wait("dialog", "ATTRIBUTES")
        assert guest("get 711") == guest("get 712") == "10"
        guest("accept")
        guest.wait("dialog", "NONE")
        guest("command 224")  # Edit > Paste
        guest("command 204")  # File > Save As
        guest.wait("dialog", "SAVE")
        guest("bmp")
        guest("filename ActiveWnd.bmp")
        guest("accept")
        guest.wait("dialog", "NONE")
        guest.wait("saved", "PRESENT")
        guest.screen("02-paint")
        guest("close paint")

        data = guest.bitmap()
        (case_evidence / "ActiveWnd.bmp").write_bytes(data)
        with Image.open(io.BytesIO(data), formats=["BMP"]) as image:
            assert image.size == expected.size, "Expected just the Calculator window"
            saved = image.convert("RGB")
        guest("start calc")
        reopened = guest.foreground("calc")
        current = window_image(guest.screen("03-relaunched"), reopened)
        guest("close calc")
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
