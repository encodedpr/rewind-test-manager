"""Boot one isolated ReactOS test CD. COM1 is text, COM2 is binary."""
import hashlib
import json
import re
import shutil
import socket
import struct
import subprocess
from tempfile import TemporaryDirectory
import time
from contextlib import contextmanager
from pathlib import Path

from ..config import native_settings
from ..live import case_debug, worker_event
from ..rostests import boot_commit
from .fat32 import create_disk, verify_disk
from .slots import vm_slot


class GuestDebuggerStop(OSError):
    """COM1 reached the kernel debugger before COM2 finished."""


def _backtrace(proc, tail):
    # /DEBUGPORT=COM1 routes output only. Our CDs use KDB's keyboard input.
    deadline = time.monotonic() + proc.kdb_timeout
    requested = frames = False
    with proc.kdb_log.open("rb") as log:
        log.seek(0, 2)
        while time.monotonic() < deadline:
            if b"--- Press q to abort," in tail:
                keys = ("spc",)
            elif b"kdb:>" not in tail:
                time.sleep(proc.kdb_delay)
                tail += log.read(65536)
                frames |= requested and b"Frames:" in tail
                continue
            elif requested:
                return frames
            elif b"(boipt)?" in tail:
                keys = ("o", "ret")  # Break once at the assertion prompt.
            else:
                keys = ("b", "t", "ret")
                requested = True
            tail = b""
            for key in keys:
                time.sleep(proc.kdb_delay)
                proc.stdin.write(f"sendkey {key} 40\n".encode("ascii"))
                proc.stdin.flush()
    return False


def check_debugger(tail, proc=None):
    if b"kdb:>" in tail or b"--- Press q to abort," in tail:
        captured = False
        if getattr(proc, "kdb_log", None):
            try:
                captured = _backtrace(proc, tail)
            except OSError:
                pass  # A disconnected monitor must not mask the original guest fault.
        status = "backtrace captured" if captured else "backtrace unconfirmed"
        raise GuestDebuggerStop(f"Guest stopped in the ReactOS kernel debugger, {status}. See COM1.")


class SerialReader:
    """A regular file can have a temporary EOF while QEMU is running."""
    def __init__(self, proc, source, timeout, settings=None):
        self.proc = proc
        self.source = source
        self.deadline = time.monotonic() + timeout
        self.cfg = settings or native_settings()

    def read(self, size):
        while time.monotonic() < self.deadline:
            chunk = self.source.read(size)
            if chunk or self.proc.poll() is not None:
                return chunk
            log = Path(self.source.name).with_name("boot.log") if hasattr(self.source, "name") else None
            if log and log.is_file():
                with log.open("rb") as f:
                    f.seek(max(0, f.seek(0, 2) - 1024))
                    check_debugger(f.read(), self.proc)
            time.sleep(self.cfg["debug_poll_s"])
        raise TimeoutError("Timed out waiting for guest COM2 output")


def dispatch_request(number):
    if not 0 < number <= 65535 or number % 2:
        raise ValueError("Expected an even native case ID")
    return struct.pack("<HH", number, number ^ 0xffff)


class Dispatch:
    """One offline guest, restored to the same pre-command snapshot each time."""
    def __init__(self, root, proc, conn, settings=None):
        self.root, self.proc, self.conn = root, proc, conn
        self.cfg = settings or native_settings()
        self.first = True
        log = root / "boot.log"
        self.boot_debug = log.read_bytes() if log.is_file() else b""

    def monitor(self, command):
        with (self.root / "qemu.log").open("rb") as log:
            log.seek(0, 2)
            self.proc.stdin.write((command + "\n").encode("ascii"))
            self.proc.stdin.flush()
            reply = b""
            deadline = time.monotonic() + self.cfg["monitor_timeout_s"]
            while time.monotonic() < deadline and self.proc.poll() is None:
                reply += log.read()
                if reply.rstrip().endswith(b"(qemu)"):
                    if b"error" in reply.lower() or b"failed" in reply.lower():
                        raise OSError(reply[-400:])
                    return
                time.sleep(self.cfg["monitor_poll_s"])
            raise TimeoutError(f"QEMU did not finish {command}")

    def restore(self):
        if not self.first:
            self.monitor("loadvm " + self.cfg["snapshot"])
            self.monitor("cont")
        self.first = False
        self.conn.setblocking(False)
        try:
            while self.conn.recv(65536):
                pass
            raise EOFError("Guest disconnected")
        except BlockingIOError:
            pass

    def start(self, number, case=None):
        self.restore()
        self.conn.settimeout(self.cfg["serial_poll_s"])
        self.offset = (self.root / "boot.log").stat().st_size
        slow = case in self.cfg.get("slow_cases", ())
        self.deadline = time.monotonic() + self.cfg["slow_case_timeout_s" if slow else "case_timeout_s"]
        for byte in dispatch_request(number):
            self.conn.sendall(bytes([byte]))
            time.sleep(self.cfg["serial_byte_delay_s"])

    def read(self, size):
        while time.monotonic() < self.deadline:
            try:
                return self.conn.recv(size)
            except socket.timeout:
                with (self.root / "boot.log").open("rb") as log:
                    log.seek(max(self.offset, log.seek(0, 2) - 1024))
                    tail = log.read()
                if re.search(rb"VMTEST-ERROR \d+ process or pipe wait 1460\b", tail):
                    raise TimeoutError("Guest process or pipe wait exceeded its deadline")
                check_debugger(tail, self.proc)
                if b"VMTEST-ERROR" in tail:
                    raise OSError("Guest stopped: " + tail[-200:].decode("ascii", "replace"))
        raise TimeoutError("Native case deadline exceeded")


@contextmanager
def dispatch_guest(image, root, expected, cfg):
    with socket.create_server(("127.0.0.1", 0), backlog=1) as server:
        server.settimeout(cfg["connect_timeout_s"])
        with boot_tests(image, root, ui_port=server.getsockname()[1],
                        expected_sha256=expected, dispatch=True, settings=cfg) as (proc, digest):
            conn, _ = server.accept()
            with conn:
                conn.settimeout(cfg["boot_timeout_s"])
                conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                with conn.makefile("rb", buffering=0) as reader:
                    if reader.readline(16) != b"READY\n":
                        raise ValueError("Unexpected native guest handshake")
                guest = Dispatch(root, proc, conn, cfg)
                guest.monitor("savevm " + cfg["snapshot"])
                yield guest, digest


def copy_baseline(config, directory, identity):
    """Use a private copy of the approved snapshot, never run its original."""
    source = Path(config["directory"]).resolve(strict=True)
    recorded = json.loads((source / "media.json").read_text(encoding="utf-8"))
    for key in ("sha256", "target", "base_sha256", "backing", "snapshot", "hardware", "scratch_mib"):
        if recorded.get(key) != identity.get(key):
            raise ValueError(f"Desktop baseline identity differs: {key}")
    path = directory / "scratch.qcow2"
    with (source / path.name).open("rb") as src, path.open("xb") as dst:
        shutil.copyfileobj(src, dst, 1024 * 1024)
    with path.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != config["sha256"].lower():
            raise ValueError("Desktop snapshot digest mismatch")
    return recorded.get("reactos_commit")


@contextmanager
def boot_tests(iso, directory, *, ui_port=None, expected_sha256=None, dispatch=False, settings=None,
               installed=None, snapshot=False, baseline=None):
    cfg = settings or native_settings()
    iso = Path(iso).resolve(strict=True)
    if iso.suffix.lower() != ".iso" or not iso.is_file():
        raise ValueError("Expected a test ISO")
    with iso.open("rb") as media:
        digest = hashlib.file_digest(media, "sha256").hexdigest()
    if expected_sha256 is not None and expected_sha256 != digest:
        raise ValueError("Test ISO digest differs from build.json")
    qemu = Path(cfg["qemu"])
    if installed is not None:
        base = Path(installed["base"]).resolve(strict=True)
        fmt = base.suffix.lower()[1:]
        if not ui_port or dispatch or fmt not in ("vdi", "raw") or not base.is_file():
            raise ValueError("Expected a private desktop VDI or raw copy")
        if snapshot and fmt != "raw":
            raise ValueError("QEMU session snapshots require a raw desktop copy")
        with base.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != installed["sha256"].lower():
                raise ValueError("Desktop base digest mismatch")
        args = ["create", "-f", "qcow2", "-F", fmt, "-b", str(base)]
    image_tool = cfg["qemu_img"] or str(qemu.with_name("qemu-img" + qemu.suffix))
    directory.mkdir()
    if dispatch:
        worker_event(directory, "worker_start")
    com2 = f"tcp:127.0.0.1:{ui_port}" if ui_port else "file:frames.bin"
    ports = ["-serial", "file:boot.log", "-serial", com2]
    if dispatch:
        ports[2:] = ["-chardev", f"socket,id=tests,host=127.0.0.1,port={ui_port},logfile=frames.bin",
                     "-serial", "chardev:tests"]
    if installed and installed.get("com2_only"):
        ports = ["-chardev", f"socket,id=tests,host=127.0.0.1,port={ui_port}",
                 "-device", "isa-serial,index=1,chardev=tests"]
    cmd = [str(qemu), "-name", "Desktop-UI" if ui_port and not dispatch else "ReactOS-rostests",
           *(["-machine", installed["machine"]] if installed and "machine" in installed else []),
           *(["-no-shutdown"] if dispatch or snapshot else []),
           *(["-nodefaults", "-vga", cfg["vga"]] if ui_port else []),
           "-accel", cfg["accel"], "-cpu", cfg["cpu"], "-m", str(cfg["memory_mb"]), "-smp", str(cfg["cpus"]),
           "-nic", "none", "-display", "none", "-no-reboot", "-monitor", "stdio",
           "-drive", "file=scratch.qcow2,format=qcow2,if=ide,index=0",
           *ports,
           "-boot", "c" if installed else "d", "-cdrom", str(iso)]
    identity = {"iso": iso.name, "sha256": digest, "options": cmd[1:-1]}
    if dispatch:
        identity["snapshot"] = cfg["snapshot"]
    if installed:
        identity.update(target=installed["target"], base_sha256=installed["sha256"], backing=str(base))
    else:
        identity["scratch_mib"] = cfg["scratch_mib"]
    if snapshot:
        identity.update(snapshot=cfg["snapshot"], hardware=cmd[0:cmd.index("-drive")] + [bool(installed and installed.get("com2_only"))])
    if baseline is not None:
        if not snapshot or not ui_port or dispatch:
            raise ValueError("Only desktop snapshot sessions may reuse a baseline")
        identity["reactos_commit"] = copy_baseline(baseline, directory, identity)
        identity["baseline_sha256"] = baseline["sha256"]
        cmd.append("-S")
    else:
        with TemporaryDirectory(dir=directory) as temp:
            if installed is None:
                raw = Path(temp).resolve() / "scratch.raw"
                create_disk(raw, cfg["scratch_mib"])
                args = ["convert", "-f", "raw", "-O", "qcow2", str(raw)]
            subprocess.run([image_tool, *args, "scratch.qcow2"], cwd=directory,
                           check=True, timeout=cfg["disk_timeout_s"])
    identity["disk_filesystem"] = verify_disk(directory, image_tool, cfg["disk_timeout_s"],
                                              identity.get("target", "reactos"))
    manifest = directory / "media.json"
    manifest.write_text(json.dumps(identity, indent=2), encoding="utf-8")
    frames = directory / "frames.bin"
    if not ui_port:
        frames.touch(exist_ok=False)
    slot = vm_slot(cfg["max_parallel"], cfg["vboxmanage"], cfg["slot_wait_s"], cfg["slot_poll_s"])
    with slot as spawned, (directory / "qemu.log").open("xb") as log, subprocess.Popen(
            cmd, cwd=directory, stdin=subprocess.PIPE, stdout=log, stderr=subprocess.STDOUT,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as proc:
        try:
            spawned()
            proc.kdb_log = directory / "boot.log"
            proc.kdb_delay = cfg["debug_key_s"]
            proc.kdb_timeout = cfg["trace_timeout_s"]
            # With a valid MBR the CD loader waits five seconds for a key.
            if not installed and baseline is None:
                time.sleep(cfg["boot_delay_s"])
                proc.stdin.write(f"sendkey {cfg['boot_key']}\n".encode("ascii"))
                proc.stdin.flush()
            if ui_port:
                yield proc, digest
            else:
                with frames.open("rb", buffering=0) as stream:
                    yield SerialReader(proc, stream, cfg["batch_timeout_s"], cfg), digest
        finally:
            if proc.poll() is None:
                try:
                    proc.stdin.write(b"quit\n")
                    proc.stdin.flush()
                    proc.wait(timeout=cfg["shutdown_timeout_s"])
                except (OSError, subprocess.TimeoutExpired):
                    proc.kill()
                    proc.wait(timeout=cfg["kill_timeout_s"])
            if commit := boot_commit(directory / "boot.log"):
                identity["reactos_commit"] = commit
                manifest.write_text(json.dumps(identity, indent=2), encoding="utf-8")
