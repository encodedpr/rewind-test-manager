"""Python UI operations over the disposable guest's existing COM2 connection."""
import ntpath
import os
import re
import time

import pytest


_VK = dict(backspace=8, bs=8, tab=9, enter=13, shift=16, ctrl=17, alt=18,
           esc=27, escape=27, space=32, pgup=33, pgdn=34, end=35, home=36,
           left=37, up=38, right=39, down=40, insert=45, ins=45, delete=46, delkey=46,
           lwin=91, appskey=93, add=107, subtract=109, multiply=106, divide=111)
_VK.update({f"f{i}": 111 + i for i in range(1, 25)})
_VK["del"] = 46


def key_events(sequence):
    """Expand shortcuts into balanced Win32 virtual key presses and releases."""
    events = []
    pos = 0
    while pos < len(sequence):
        token = re.compile(r"([!^+#]*)(?:\{(\w+)(?: (\d+))?\}|([A-Za-z0-9 ]))").match(sequence, pos)
        if not token:
            raise ValueError(f"Invalid shortcut {sequence!r}")
        mods, name, count, char = token.groups()
        vk = _VK.get(name.lower()) if name else ord(char.upper())
        if vk is None or not 1 <= int(count or 1) <= 100:
            raise ValueError(f"Unknown key or repeat count in {sequence!r}")
        held = [{"!": 18, "^": 17, "+": 16, "#": 91}[m] for m in mods]
        events.extend(held + [vk, -vk] * int(count or 1) + [-k for k in reversed(held)])
        pos = token.end()
    return events


class Application:
    def __init__(self, guest, suite, settings):
        self.guest = guest
        self.settings = settings
        self.suite = suite
        self.exe = ""
        if self.rpc("probe") != "1":
            raise RuntimeError("Rebuild the Python desktop CD with application controls")

    def rpc(self, verb, *fields):
        args = [str(field).encode("utf8").hex() or "-" for field in fields]
        answer = self.guest(" ".join(["appcmd", verb, *args]))
        return "" if answer == "-" else bytes.fromhex(answer).decode("utf8")

    def value(self, key):
        if not self.settings.get(key):
            pytest.skip(f"Missing guest fixture {key}")
        return str(self.settings[key])

    def media(self, filename):
        path = ntpath.join(self.value("media"), filename)
        if not self.exists(path):
            pytest.skip(f"Missing media file {filename}")
        return path

    def temp(self, filename):
        return ntpath.join(self.value("temp"), filename)

    def desktop(self, filename):
        return ntpath.join(self.value("desktop"), filename)

    def launch(self, args=""):
        return self.run(f'"{self.exe}" {args}'.rstrip())

    def run(self, command):
        return int(self.rpc("run", command))

    def until(self, predicate, message, timeout=15):
        end = time.monotonic() + timeout
        while True:
            result = predicate()
            if result:
                return result
            if time.monotonic() >= end:
                raise TimeoutError(message)
            time.sleep(0.15)

    def wait(self, title="", text="", timeout=15, *, active=True):
        verb = "active" if active else "find"

        def ready():
            if self.rpc(verb, title, text) == "1":
                return True
            blocker = self.suite.get("blocked_by")
            if blocker and self.rpc("active", *blocker) == "1":
                raise RuntimeError(f"{blocker[0]}: {blocker[1]}")
            return False

        self.until(ready, f"Missing window {title!r} {text!r}", timeout)

    def video_ready(self, title):
        if self.rpc("active", title, "") == "1":
            return True
        warning = "ReactOS - no 3D acceleration"
        if self.rpc("active", warning, "ReactOS DirectX needs") == "1":
            self.click("Button1")
            self.gone(warning)
            if self.exists_window(title):
                self.focus(title)
        return False

    def gone(self, title="", text="", timeout=15):
        self.until(lambda: not self.exists_window(title, text), f"Window still open {title!r} {text!r}", timeout)

    def exists_window(self, title="", text=""):
        return self.rpc("find", title, text) == "1"

    def focus(self, title, text=""):
        self.rpc("focus", title, text)
        self.wait(title, text)

    def title(self):
        return self.rpc("title")

    def text(self, control=""):
        return self.rpc("text", control)

    def click(self, control):
        self.rpc("click", control)

    def check(self, control, selected):
        if (self.rpc("checked", control) == "1") != selected:
            self.click(control)
            self.until(lambda: (self.rpc("checked", control) == "1") == selected,
                       f"Checkbox {control} did not change")

    def visible(self, control):
        return self.rpc("visible", control) == "1"

    def enabled(self, control):
        return self.rpc("enabled", control) == "1"

    def set_text(self, control, text):
        self.rpc("set", control, text)

    def set_private_text(self, control, variable):
        if not os.getenv(variable):
            pytest.skip(f"Missing private fixture input {variable}")
        try:
            self.set_text(control, os.environ[variable])
            return
        except Exception:
            # Discard the RPC traceback and its arguments, even with pytest --showlocals.
            pass
        raise RuntimeError("Failed to set private control")

    def keys(self, sequence):
        self.rpc("keys", " ".join(map(str, key_events(sequence))))

    def type(self, text):
        self.rpc("type", text)

    def clipboard(self):
        return self.rpc("getclip")

    def set_clipboard(self, text):
        self.rpc("setclip", text)

    def mouse(self, x, y, button="left", count=1):
        self.rpc("mouse", x, y, button, count)

    def drag(self, x1, y1, x2, y2):
        self.rpc("drag", x1, y1, x2, y2)

    def pixel(self, x, y):
        return int(self.rpc("pixel", x, y))

    def rect(self):
        x, y, width, height = map(int, self.rpc("rect").split())
        return x, y, width, height

    def exists(self, path):
        return self.rpc("exists", path) == "1"

    def read(self, path):
        return self.rpc("read", path)

    def read_prefix(self, path):
        return self.rpc("prefix", path)

    def size(self, path):
        return int(self.rpc("size", path))

    def write(self, path, text):
        self.rpc("write", path, text)

    def copy(self, src, dst):
        self.rpc("copy", src, dst)

    def mkdir(self, path):
        if not self.exists(path):
            parent = ntpath.dirname(path)
            if parent and parent != path:
                self.mkdir(parent)
            self.rpc("mkdir", path)

    def reg(self, hive, subkey, value):
        return self.rpc("reg", hive, subkey, value)

    def running(self, exe_name):
        return self.rpc("running", exe_name) == "1"

    sleep = staticmethod(time.sleep)

    def screen(self, label):
        return self.guest.screen(label)

    def close(self):
        self.rpc("close")
