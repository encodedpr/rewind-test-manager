"""Boot one isolated ReactOS test CD. COM1 is text, COM2 is binary."""
import hashlib
import json
import os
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
from .slots import _acquire, vm_slot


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

    def wait_ready(self):
        # Poll COM1 for early kernel stops while waiting for the first COM2 frame.
        self.conn.settimeout(self.cfg["serial_poll_s"])
        self.deadline = time.monotonic() + self.cfg["boot_timeout_s"]
        self.offset = 0
        expected = b"READY\n"
        while expected:
            chunk = self.read(len(expected))
            if not chunk or not expected.startswith(chunk):
                raise ValueError("Unexpected native guest handshake")
            expected = expected[len(chunk):]
        self.boot_debug = (self.root / "boot.log").read_bytes()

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
        raise TimeoutError("Guest boot deadline exceeded" if self.first else "Native case deadline exceeded")


@contextmanager
def dispatch_guest(image, root, expected, cfg, baseline=None, *, preparing=False):
    with socket.create_server(("127.0.0.1", 0), backlog=1) as server:
        server.settimeout(cfg["connect_timeout_s"])
        with boot_tests(image, root, ui_port=server.getsockname()[1],
                        expected_sha256=expected, dispatch=True, settings=cfg,
                        baseline=baseline, preparing=preparing) as (proc, digest):
            conn, _ = server.accept()
            with conn:
                conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                guest = Dispatch(root, proc, conn, cfg)
                if baseline is None:
                    guest.wait_ready()
                    guest.monitor("savevm " + cfg["snapshot"])
                else:
                    guest.first = False  # The first case also starts with loadvm.
                    guest.boot_debug = baseline["boot_debug"]
                yield guest, digest


def _digest(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def golden_snapshot(cache, image, expected, cfg, commit):
    """Publish only a closed, restorable guest. Never run tests on the master."""
    if _digest(image) != expected:
        raise ValueError("Native media changed before snapshot preparation")
    hardware = {key: cfg[key] for key in ("arch", "cpu", "cpus", "memory_mb", "vga", "accel",
                                         "scratch_mib", "snapshot")}
    hardware["qemu_sha256"] = _digest(shutil.which(cfg["qemu"]) or cfg["qemu"])
    identity = dict(version=1, hardware=hardware, sha256=expected, reactos_commit=commit)
    cache.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (cache / "prepare.lock").open("a+b") as lock:
        if not _acquire(lock):
            raise RuntimeError("Another runner is preparing this build's snapshot")
        disk = cache / "scratch.qcow2"
        log = cache / "snapshot-boot.log"
        manifest = cache / "media.json"
        try:
            saved = json.loads(manifest.read_bytes())
            if (saved["identity"] == identity and saved["disk_filesystem"] == "FAT32"
                    and saved["disk_sha256"] == _digest(disk) and saved["boot_sha256"] == _digest(log)):
                return dict(directory=cache, sha256=saved["disk_sha256"], boot_debug=log.read_bytes(), reused=True)
        except (KeyError, ValueError, OSError, TypeError):
            pass
        job = os.getenv("VMTEST_JOB_ID") or "local"
        if job != "local" and not re.fullmatch("[a-f0-9]{64}", job):
            raise ValueError("Invalid snapshot job ID")
        with TemporaryDirectory(dir=cache, prefix=f"prepare-{job}-") as tmp:
            root = Path(tmp) / "master"
            try:
                with dispatch_guest(image, root, expected, cfg, preparing=True) as (guest, _):
                    guest.monitor("loadvm " + cfg["snapshot"])
                    boot = guest.boot_debug
            except (OSError, ValueError):
                if (root / "boot.log").is_file():
                    (root / "boot.log").replace(cache / f"failed-boot-{job}.log")
                raise
            media = json.loads((root / "media.json").read_bytes())
            if media.get("reactos_commit", commit) != commit or media["disk_filesystem"] != "FAT32":
                raise ValueError("Unexpected native snapshot revision or filesystem")
            (root / log.name).write_bytes(boot)
            checksum = _digest(root / disk.name)
            media.update(identity=identity, reactos_commit=commit, disk_sha256=checksum,
                         boot_sha256=hashlib.sha256(boot).hexdigest())
            (root / manifest.name).write_text(json.dumps(media, indent=2), encoding="utf8")
            for dest in (disk, log, manifest):
                (root / dest.name).replace(dest)
            return dict(directory=cache, sha256=checksum, boot_debug=boot, reused=False)


def copy_baseline(config, directory, identity):
    """Use a private copy of the approved snapshot, never run its original."""
    source = Path(config["directory"]).resolve(strict=True)
    recorded = json.loads((source / "media.json").read_text(encoding="utf-8"))
    for key in ("sha256", "target", "base_sha256", "backing", "snapshot", "hardware", "scratch_mib"):
        if recorded.get(key) != identity.get(key):
            raise ValueError(f"Snapshot identity differs: {key}")
    path = directory / "scratch.qcow2"
    with (source / path.name).open("rb") as src, path.open("xb") as dst:
        shutil.copyfileobj(src, dst, 1024 * 1024)
    with path.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != config["sha256"].lower():
            raise ValueError("Snapshot digest mismatch")
    return recorded.get("reactos_commit")


@contextmanager
def boot_tests(iso, directory, *, ui_port=None, expected_sha256=None, dispatch=False, settings=None,
               installed=None, snapshot=False, baseline=None, preparing=False):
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
    if dispatch and not preparing:
        worker_event(directory, "worker_start")
    com2 = f"tcp:127.0.0.1:{ui_port}" if ui_port else "file:frames.bin"
    ports = ["-serial", "file:boot.log", "-serial", com2]
    if dispatch:
        if baseline is not None:
            (directory / "boot.log").write_bytes(baseline["boot_debug"])
            ports[:2] = ["-chardev", "file,id=debug,path=boot.log,append=on", "-serial", "chardev:debug"]
        ports[-2:] = ["-chardev", f"socket,id=tests,host=127.0.0.1,port={ui_port},logfile=frames.bin",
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
        if not ui_port or not (dispatch or snapshot):
            raise ValueError("Expected a snapshot session")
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
    slot = vm_slot(cfg["max_parallel"], cfg["vboxmanage"], cfg["slot_wait_s"], cfg["slot_poll_s"], cfg.get("pool_events"))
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
