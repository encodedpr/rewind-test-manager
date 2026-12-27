"""Synthetic stdout from the one-shot Win32 observer. No guest required."""

import pytest

from vmtest.drivers.observer import parse_observation

WINDOW = b"WINDOW 42 123 0 1 0 #32770\r\n"
CONTROL = b"CONTROL 42 124 -1 1 1 Button\r\n"
END = b"END\r\n"


def test_observation():
    data = WINDOW + CONTROL + b"CONTROL 42 4294967295 -1 0 0 Static\r\n" + END
    observed = parse_observation(data, 0)
    assert observed.window.class_name == "#32770"
    assert observed.window.pid == 42 and observed.window.hwnd == 123
    button, label = observed.controls
    assert button.control_id == -1 and button.enabled and button.focused
    assert label.hwnd == 4294967295 and not label.enabled and not label.focused


def test_no_visible_controls_or_focus():
    assert parse_observation(WINDOW + END, 0).controls == ()


def test_valid_records_over_one_mib():
    controls = b"".join(
        b"CONTROL 42 %d 0 1 0 %s\r\n" % (n, b"x" * 126) for n in range(1000, 9000)
    )
    with pytest.raises(ValueError, match="Oversized"):
        parse_observation(WINDOW + controls + END, 0)


@pytest.mark.parametrize("code", [1, 2, 3, 4, 5])
def test_failed_observer_even_with_end(code):
    with pytest.raises(ValueError):
        parse_observation(WINDOW + END, code)


@pytest.mark.parametrize("data", [
    b"", END, CONTROL + END, WINDOW, WINDOW + END[:-1], WINDOW + END + END,
    WINDOW + WINDOW + END, WINDOW + b"test output\r\n" + END,
    WINDOW.replace(b"\r\n", b"\n") + END,
    WINDOW.replace(b" 0 1 0 ", b" 3 1 0 ") + END,
    WINDOW.replace(b" 0 1 0 ", b" 0 1 1 ") + CONTROL + END,
    WINDOW + CONTROL.replace(b"124", b"123") + END,
    WINDOW + CONTROL.replace(b"124", b"0") + END,
    WINDOW + CONTROL.replace(b"42", b"4294967296") + END,
    WINDOW + CONTROL.replace(b"-1", b"-2147483649") + END,
    WINDOW + CONTROL.replace(b"-1", b"2147483648") + END,
    WINDOW + CONTROL.replace(b" 1 1 ", b" 2 1 ") + END,
    WINDOW + CONTROL.replace(b"Button", b"Button extra") + END,
    WINDOW + CONTROL.replace(b"Button", b"\x00") + END,
    WINDOW + CONTROL.replace(b"Button", b"\x80") + END,
    WINDOW + CONTROL.replace(b"Button", b"x" * 127) + END,
])
def test_invalid_observation(data):
    with pytest.raises(ValueError):
        parse_observation(data, 0)
