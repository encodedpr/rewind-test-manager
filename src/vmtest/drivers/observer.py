"""Decode one Win32 observer process's private stdout."""

import re
from typing import NamedTuple


class Window(NamedTuple):
    pid: int
    hwnd: int
    control_id: int
    enabled: bool
    focused: bool
    class_name: str


class Observation(NamedTuple):
    window: Window
    controls: tuple[Window, ...]


_RECORD = re.compile(
    rb"(WINDOW|CONTROL) ([1-9][0-9]{0,9}) ([1-9][0-9]{0,9}) "
    rb"(0|-?[1-9][0-9]{0,9}) ([01]) ([01]) ([!-~]{1,126})"
)
_END = b"\r\nEND\r\n"


def parse_observation(data: bytes, exit_code: int) -> Observation:
    """Accept only a complete, stable observation. Exit 4 includes focus changes."""
    if exit_code != 0:
        raise ValueError("Observer failed or foreground changed")
    if len(data) > 1024 * 1024 or not data.endswith(_END):
        raise ValueError("Oversized or incomplete observation")

    windows = []
    handles = set()
    has_focus = False
    for line in data[:-len(_END)].split(b"\r\n"):
        match = _RECORD.fullmatch(line)
        if not match or match[1] != (b"CONTROL" if windows else b"WINDOW"):
            raise ValueError("Invalid observer record or order")
        pid, hwnd, control_id = map(int, match.group(2, 3, 4))
        if pid > 0xffffffff or hwnd > 0xffffffff or not -(2**31) <= control_id < 2**31:
            raise ValueError("Observer identifier out of range")
        if (not windows and control_id != 0) or hwnd in handles:
            raise ValueError("Invalid window identifier or repeated handle")
        focused = match[6] == b"1"
        if focused and has_focus:
            raise ValueError("Multiple windows have focus")
        has_focus |= focused
        handles.add(hwnd)
        windows.append(Window(pid, hwnd, control_id, match[5] == b"1", focused,
                              match[7].decode("ascii")))
    return Observation(windows[0], tuple(windows[1:]))
