"""Disposable disk isolation and VirtualBox ownership, using only temporary files."""

import hashlib
from types import SimpleNamespace

import pytest

from vmtest.hv import vbox


def test_desktop_requires_its_own_iso(monkeypatch, tmp_path):
    import test_ahk
    monkeypatch.delenv("VMTEST_AHK_ISO", raising=False)
    monkeypatch.setenv("VMTEST_ROSTESTS_ISO", "native.iso")
    with pytest.raises(pytest.skip.Exception):
        next(test_ahk.ahk_guest.__wrapped__(tmp_path, None))
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("result", ["TEXT", "DROP 1", "DROP 2"])
def test_clipboard_port_rejects_wrong_payload(result):
    import test_ahk
    path = r"C:\clipboard_copy_file.txt"
    responses = iter(["31", "-", "-", "", "EMPTY", "", "TEXT " + path,
                      "", "DROP 1 " + path + ".other", "",
                      result + " " + path + (".other" if result == "DROP 1" else "")])
    with pytest.raises(AssertionError):
        test_ahk.TestClipboard().test_copy_file(lambda command: next(responses))


def test_ui_transport_waits_for_echo_before_sending_more(tmp_path):
    from io import BytesIO
    from vmtest.hv.ahk import Desktop
    sent = []
    guest = Desktop(None, SimpleNamespace(sendall=sent.append), BytesIO(b"cx"), tmp_path)
    with pytest.raises(ValueError, match="echo"):
        guest("clear")
    assert sent == [b"c", b"l"]
    log = (tmp_path / "steps.log").read_text()
    assert "COM2 clear ERROR ValueError" in log and "ms" in log
    guest.reader = BytesIO(b"clear\nOK\n")
    assert guest("clear") == ""


def test_installed_reactos_recovers_late_echo_without_replaying_input(tmp_path, monkeypatch):
    from io import BytesIO
    import select
    from vmtest.hv.ahk import Desktop
    proc = SimpleNamespace(stdin=BytesIO())
    sent = []
    conn = SimpleNamespace(sendall=sent.append, gettimeout=lambda: 15)
    config = {"target": "reactos", "com2_irq_retry_s": 0.008}
    guest = Desktop(proc, conn, BytesIO(b"clear\nOK\n"), tmp_path, installed=config)

    def ready(read, write, error, timeout):
        assert timeout == 0.008
        return (read if proc.stdin.tell() else [], [], [])

    monkeypatch.setattr(select, "select", ready)
    assert guest("clear") == ""
    assert b"".join(sent) == b"clear\n"
    assert proc.stdin.getvalue() == b"o /b 0x2f9 0\no /b 0x2f9 15\n"
    monkeypatch.setattr(select, "select", lambda *args: ([], [], []))
    conn.gettimeout = lambda: 0
    with pytest.raises(TimeoutError, match="COM2 echo"):
        guest("clear")
    assert b"".join(sent) == b"clear\nc"
    from vmtest.hv.rostests import GuestDebuggerStop
    guest.work.mkdir()
    log = guest.work / "boot.log"
    log.write_bytes(b"kdb:> ")
    guest.debug_offset = log.stat().st_size
    with pytest.raises(TimeoutError):
        guest._wait_for_echo()
    with log.open("ab") as output:
        output.write(b"Assertion failed at /drivers/filesystems/fastfat/allocsup.c(3007)\nkdb:> ")
    with pytest.raises(GuestDebuggerStop, match="kernel debugger"):
        guest._wait_for_echo()


def test_com2_recovery_requires_installed_reactos_and_bounded_delay(tmp_path):
    from vmtest.hv.ahk import Desktop
    config = {"target": "reactos", "com2_irq_retry_s": 0.008}
    for invalid in (True, -1, float("nan"), 10):
        with pytest.raises(ValueError):
            Desktop(None, None, None, tmp_path, installed=dict(config, com2_irq_retry_s=invalid))
    with pytest.raises(ValueError):
        Desktop(None, None, None, tmp_path, installed=dict(config, target="ws2003"))


def test_desktop_startup_only_accepts_keys_and_bounded_waits(monkeypatch):
    from io import BytesIO
    from vmtest.hv import ahk
    proc = SimpleNamespace(stdin=BytesIO())
    monkeypatch.setattr(ahk.time, "sleep", lambda _: None)
    for step in ("ret\nquit", "loadvm other", -5, float("inf"), True):
        with pytest.raises(ValueError):
            ahk._startup(proc, [step])
    ahk._startup(proc, [1, "edge_irqs", "meta_l-r", "ret"])
    assert proc.stdin.getvalue() == b"o /b 0x4d0 0\nsendkey meta_l-r\nsendkey ret\n"


def test_ui_transport_rejects_invalid_frames(tmp_path):
    from io import BytesIO
    from vmtest.hv.ahk import Desktop
    fetch = b"appcmd fetch " + r"C:\frame.bmp".encode().hex().encode() + b"\n"
    replies = b"read\nERROR failed\n" + fetch + b"OK 5000000\n" + fetch + b"OK 5\nfoo"
    guest = Desktop(None, SimpleNamespace(sendall=lambda _: None), BytesIO(replies), tmp_path)
    with pytest.raises(ValueError):
        guest("clear\nread")
    with pytest.raises(RuntimeError, match="failed"):
        guest("read")
    with pytest.raises(ValueError, match="size"):
        guest.read_bytes(r"C:\frame.bmp")
    with pytest.raises(EOFError):
        guest.read_bytes(r"C:\frame.bmp")


def test_paint_port_rejects_wrong_images():
    import test_ahk
    Image = pytest.importorskip("PIL.Image")
    calc = Image.new("RGB", (9, 9), "white")
    calc.putpixel((4, 4), (0, 0, 0))
    assert test_ahk.window_image(calc, (1, 2, 6, 8)).size == (5, 6)
    for rect in ((0, 0, 9, 9), (-1, 0, 4, 4), (0, 0, 10**9, 10**9)):
        with pytest.raises(AssertionError):
            test_ahk.window_image(calc, rect)
    test_ahk.compare_bitmap(calc.copy(), calc)
    stale = calc.copy()
    stale.putpixel((5, 5), (0, 0, 0))
    for bad in (stale, Image.new("RGB", (9, 9)), Image.new("RGB", (800, 600))):
        with pytest.raises(AssertionError):
            test_ahk.compare_bitmap(bad, calc)
    # A pasted BI_BITFIELDS header can show up as three extra RGB pixels.
    raw = calc.tobytes("raw", "RGB", 0, -1)
    shifted = Image.frombytes("RGB", calc.size, bytes.fromhex("ff000000ff000000ff") + raw[:-9],
                              "raw", "RGB", 0, -1)
    with pytest.raises(pytest.fail.Exception, match="three pixels"):
        test_ahk.compare_bitmap(shifted, calc)


def test_serial_log_preserves_earlier_run(tmp_path, monkeypatch):
    previous = tmp_path / "reactos.log"
    previous.write_bytes(b"earlier output")
    hv = vbox.VBox(dict(name="guest", serial_log=str(previous)))
    actions = []
    monkeypatch.setattr(hv, "_vbm", lambda *args: actions.append(args))
    hv._configure_serial()
    assert previous.read_bytes() == b"earlier output"
    assert hv.serial_log.is_file() and hv.serial_log.parent == tmp_path
    assert actions[0][-1] == str(hv.serial_log)


@pytest.mark.parametrize("state", ["poweroff", "running"])
def test_serial_setup_waits_for_previous_session_only_while_off(tmp_path, monkeypatch, state):
    hv = vbox.VBox(dict(name="guest", serial_log=str(tmp_path / "guest.log")))
    attempts = []

    def configure(*args):
        attempts.append(args)
        if len(attempts) == 1:
            raise vbox.subprocess.CalledProcessError(1, args, stderr="VBOX_E_INVALID_OBJECT_STATE (0x80bb0007)")

    monkeypatch.setattr(hv, "_vbm", configure)
    monkeypatch.setattr(hv, "_state", lambda: state)
    monkeypatch.setattr(vbox.time, "sleep", lambda _: None)
    if state == "running":
        with pytest.raises(vbox.subprocess.CalledProcessError):
            hv._configure_serial()
        assert len(attempts) == 1
    else:
        hv._configure_serial()
        assert attempts[0] == attempts[1]
    assert list(tmp_path.iterdir()) == [hv.serial_log]


@pytest.fixture
def guest(tmp_path, monkeypatch):
    disk, iso, template = [tmp_path / name for name in ("guest.vdi", "boot.iso", "blank")]
    for path in disk, iso, template:
        path.write_bytes(path.name.encode())
    state = SimpleNamespace(actions=[], power="poweroff", disk=disk)
    state.cfg = dict(hypervisor="vbox", name="sandbox", disposable=True, disk=str(disk),
                     iso=str(iso), disk_template=str(template))

    def command(self, op, *args, **kwargs):
        if op == "showvminfo":
            return SimpleNamespace(stdout=f'name="sandbox"\nVMState="{state.power}"\n'
                                   f'"IDE-0-0"="{disk}"\n"IDE-1-0"="{iso}"')
        state.actions.append(op)
        if op == "startvm":
            state.power = "running"

    def stop(self):
        state.actions.append("stop")
        state.power = "poweroff"

    monkeypatch.setenv("VMTEST_DISPOSABLE", "ws2003")
    monkeypatch.setattr(vbox.VBox, "_vbm", command)
    monkeypatch.setattr(vbox.VBox, "_state", lambda self: state.power)
    monkeypatch.setattr(vbox.VBox, "poweroff", stop)
    return state


def test_running_attachment_has_no_lifecycle_actions(guest):
    guest.power = "running"
    with vbox.disposable_guest("ws2003", guest.cfg, running=True):
        pass
    with pytest.raises(ValueError):
        with vbox.disposable_guest("ws2003", guest.cfg, restore=True):
            pytest.fail("reused running VM")
    assert not guest.actions and guest.disk.read_bytes() == b"guest.vdi"


def test_launch_cleanup_on_timeout(guest, monkeypatch):
    def timeout(*args):
        raise TimeoutError("startup")
    monkeypatch.setattr(vbox.VBox, "_wait_until", timeout)
    with pytest.raises(TimeoutError):
        with vbox.disposable_guest("ws2003", guest.cfg, restore=True, keep_running=True):
            pytest.fail("start should have timed out")
    assert guest.disk.read_bytes() == b"blank"
    assert guest.actions == ["startvm", "stop"]


@pytest.mark.parametrize("keep", [False, True])
def test_owned_launch(guest, keep):
    with vbox.disposable_guest("ws2003", guest.cfg, keep_running=keep):
        assert guest.power == "running"
    assert guest.actions == (["startvm"] if keep else ["startvm", "stop"])
    assert guest.disk.read_bytes() == b"guest.vdi"


def test_require_selected_target(guest):
    with pytest.raises(ValueError):
        with vbox.disposable_guest("reactos", guest.cfg, restore=True):
            pytest.fail("wrong target")
    assert not guest.actions and guest.disk.read_bytes() == b"guest.vdi"


@pytest.mark.parametrize("failure", [None, TimeoutError, KeyboardInterrupt])
def test_desktop_resets_between_cases(tmp_path, failure):
    from vmtest.drivers.disk import desktop_copy
    base = tmp_path / "sealed.vdi"
    base.write_bytes(b"baseline")
    digest = hashlib.sha256(base.read_bytes()).hexdigest()
    try:
        with desktop_copy(base, digest, tmp_path) as first:
            first.write_bytes(b"guest changes")
            (first.parent / "marker").touch()
            if failure:
                raise failure()
    except (KeyboardInterrupt, TimeoutError) as exc:
        assert type(exc) is failure
    else:
        assert failure is None
    assert not first.parent.exists()
    with desktop_copy(base, digest, tmp_path) as second:
        assert first.parent != second.parent
        assert not (second.parent / "marker").exists()
        assert second.read_bytes() == base.read_bytes() == b"baseline"


def test_baseline_changed(tmp_path):
    from vmtest.drivers.disk import desktop_copy
    base = tmp_path / "sealed.vdi"
    base.write_bytes(b"baseline")
    digest = hashlib.sha256(base.read_bytes()).hexdigest()
    with pytest.raises(ValueError, match="baseline"):
        with desktop_copy(base, "0"*64, tmp_path):
            pytest.fail("accepted wrong hash")
    with pytest.raises(ValueError, match="baseline"):
        with desktop_copy(base, digest, tmp_path):
            base.write_bytes(b"external change")
    assert base.read_bytes() == b"external change"


def test_guest_shell_preserves_status_and_restores_transport_timeout(tmp_path):
    from io import BytesIO
    from unittest.mock import Mock
    from vmtest.applications import Application
    from vmtest.hv.ahk import Desktop

    command = "echo test & exit 7"
    request = f"appcmd shell {command.encode().hex()} 33\n".encode()
    result = b"7 1\ntest\r\n".hex().encode()
    replies = (b"appcmd probe\nOK 31\n" + request + b"OK " + result + b"\n" +
               request + b"ERROR application shell (1460)\n")
    conn = Mock()
    conn.gettimeout.return_value = 15
    app = Application(Desktop(None, conn, BytesIO(replies), tmp_path), {}, {})
    assert app.shell(command, 3) == (7, "test\r\n", True)
    with pytest.raises(TimeoutError):
        app.shell(command, 3)
    assert [c.args[0] for c in conn.settimeout.call_args_list] == [18, 15, 18, 15]
    for bad in (0, True, 61, 1.5):
        with pytest.raises(ValueError):
            app.shell(command, bad)
    log = (tmp_path / "steps.log").read_text()
    assert "COM2 shell OK" in log and "COM2 shell ERROR TimeoutError" in log
    assert command not in log and result.decode() not in log and command.encode().hex() not in log


def test_guest_queries_and_file_operations():
    from vmtest.applications import Application

    requests = []
    replies = iter(["1", "10", "", "Edit", "normal enabled active", "", "a.txt\nb\n",
                    "Device\tDirectory\nC:\tSymbolicLink\n", "", ""])

    def guest(command):
        _, verb, *fields = command.split()
        requests.append((verb, *("" if f == "-" else bytes.fromhex(f).decode() for f in fields)))
        return next(replies).encode().hex() or "-"

    app = Application(guest, {}, {})
    assert app.system_info("mouse_speed") == "10"
    app.set_system("mouse_speed", 12)
    assert app.window_class() == "Edit"
    assert app.window_state(35, "Edit") == {"active", "enabled", "normal"}
    assert app.window_state(42) == set()
    assert app.listdir("C:\\") == ["a.txt", "b"]
    assert app.nt_list("\\") == {"Device": "Directory", "C:": "SymbolicLink"}
    app.move(r"C:\a.txt", r"C:\b.txt")
    app.remove(r"C:\b.txt")
    assert requests == [
        ("probe",), ("system", "mouse_speed"), ("system", "mouse_speed", "12"),
        ("window", "0", "", "class", ""), ("window", "35", "Edit", "state", ""),
        ("window", "42", "", "state", ""), ("listdir", "C:\\"), ("objects", "\\"),
        ("move", r"C:\a.txt", r"C:\b.txt"), ("remove", r"C:\b.txt"),
    ]


def test_binary_read_keeps_the_next_reply_aligned(tmp_path):
    from io import BytesIO
    from vmtest.hv.ahk import Desktop

    path = r"C:\sample.bin"
    fetch = f"appcmd fetch {path.encode().hex()}\n".encode()
    replies = fetch + b"OK 3\n\x00\n\xff" + fetch + b"OK 0\nread\nOK EMPTY\n"
    guest = Desktop(None, SimpleNamespace(sendall=lambda _: None), BytesIO(replies), tmp_path)
    assert guest.read_bytes(path) == b"\x00\n\xff"
    assert guest.read_bytes(path) == b""
    assert guest("read") == "EMPTY"
    with pytest.raises(ValueError):
        guest.screen("../invalid")
