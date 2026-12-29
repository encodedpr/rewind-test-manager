# Rewind guest client

Python owns the test. The guest performs one operation at a time. Keep application names, menu IDs, fixtures, waits and assertions in the test that needs them. [The Paint and clipboard tests](../tests/test_ahk.py) show this split. The [desktop fixture](../tests/guest) and [network probes](../tests/rostests/network) live alongside their tests.

## Using the desktop

In an App test, use the existing `ahk_guest` fixture. Its name comes from the original test collection. No AutoHotkey interpreter runs in the guest.

```python
from vmtest.applications import Application

def check_desktop(ahk_guest):
    app = Application(ahk_guest, {}, {})
    assert int(app.system_info("screen_width")) > 0
    assert app.nt_list("\\")["Device"] == "Directory"

    speed = app.system_info("mouse_speed")
    try:
        app.set_system("mouse_speed", 10)
        assert app.system_info("mouse_speed") == "10"
    finally:
        app.set_system("mouse_speed", speed)

    result = app.shell("ver", timeout=5)
    assert result.returncode == 0 and not result.truncated
    app.screen("desktop")
```

| Operation | Python API |
| --- | --- |
| System | `system_info(key)` returns text. Keys include `computer_name`, `windows_dir`, `system_dir`, `processors`, `screen_width`, `screen_height`, `mouse_speed` and `double_click_ms`. |
| Settings | `set_system(key, value)` changes mouse speed (1–20) or double-click time (1–5000 ms) for the session. `set_env(name, value)` changes the client environment inherited by new processes. Read it with `env(name)`. |
| Windows | `window_class()` and `window_state()` inspect the foreground window. Pass a PID to inspect its first visible unowned window. `window_state(pid, class_name)` returns a set of state flags or an empty set when absent. |
| Controls | `window(pid, class_name, action, value)` supports focus, minimize, close and menu command. `dialog(pid, control_id, action, value)` supports has, get, set, edit, click and select. Use ID 0 with has to check for an owned dialog. |
| NT objects | `nt_list(r"\Device")` maps object names to types. This reads one Object Manager directory. |
| Files | `exists`, `size`, `listdir`, `read`, `read_prefix`, `read_bytes`, `write`, `copy`, `mkdir`, `move`, `remove`. Use absolute guest drive paths. Writes are limited to C:\. Use `create` for a new text file. Write and copy can replace files. Move refuses collisions. Remove accepts one file or empty directory. |
| Screenshots | `screen("label")` gets a QEMU frame, saves a PNG in the App case and returns a Pillow image. Use a simple filename stem. |
| Processes | `run(command)` returns a PID. `shell(command, timeout=10)` runs the guest's cmd.exe with no interactive input. It returns `returncode`, combined `output` (first 8192 bytes, OEM text) and `truncated`. Timeouts of 1–60 whole seconds raise `TimeoutError`. Use `run` for programs that should stay open. |

## Transport and evidence

- [ui.c](ui.c) checks for tagged test media and announces `READY vmtest-ui/4` on COM2. [The host](../src/vmtest/hv/ahk.py) waits for each byte to echo. Requests carry a verb and up to four hex-encoded UTF-8 fields. The request limit is 8190 ASCII bytes. Text responses fit one 64 KiB line. Binary reads carry a length followed by up to 4 MiB of data.
- [runner.c](runner.c) is a separate native-test launcher. It runs cases from the generated catalog and frames stdout, stderr and the exit record on COM2. It does not accept desktop commands.
- Each case's `steps.log` records host timing and COM2 errors. An OK entry means the transfer completed. Test assertions determine the outcome. COM1 contains the guest's debug stream.

Run only trusted test code on isolated, disposable guests. COM2 has no authentication. Shell commands have the guest user's permissions and can change files outside the file API. Never supply untrusted strings as commands.

Rebuild the desktop CD and its snapshot together when the client changes. From the repository root, use `python scripts/pack_rostests.py --ahk BUILD OUT` with an i386 Debug build and a fresh output directory. See the [runner guide](../README.md) for prerequisites and normal staging.

## Native test ports

The first QEMU UART carries kernel debug output at 115200 baud by default. KDBG receives keyboard commands from the QEMU monitor. The second UART carries the native test protocol. On AMD64, if the guest has no COM2 and maps COM1 to \Device\Serial0, the runner opens that alias for the second UART. The host waits for the same READY frame before taking the snapshot.
