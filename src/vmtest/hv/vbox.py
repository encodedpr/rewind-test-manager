"""VirtualBox adapter — drives any VM through the VBoxManage CLI.

Cross-platform: VBoxManage ships on Windows/Linux/macOS, and every call is
a plain subprocess. Key injection uses `controlvm keyboardputscancode`,
which needs no host window focus and works headless.
"""

import os
import re
import subprocess
import time
from contextlib import contextmanager
from pathlib import Path
from tempfile import NamedTemporaryFile

from ..config import REPO_ROOT
from ..drivers.disk import restore_vdi
from ..drivers.keys import scancodes
from .base import Hypervisor


class VBox(Hypervisor):
    def __init__(self, cfg):
        self.vbm = cfg.get("vboxmanage", "VBoxManage")
        self.vm = cfg["name"]
        self.window_title = cfg.get("window_title", self.vm)
        self.name = self.vm
        self.started_here = False
        # Optional COM1 raw-file log (ReactOS debug output goes to COM1 by default).
        serial = cfg.get("serial_log")
        self.serial_log = Path(serial).resolve() if serial else None

    # --- internals --------------------------------------------------------

    def _vbm(self, *args, timeout=60):
        return subprocess.run(
            [self.vbm, *args],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=True,
        )

    def _state(self) -> str:
        r = subprocess.run(
            [self.vbm, "showvminfo", self.vm, "--machinereadable"],
            capture_output=True,
            text=True,
            timeout=30,
        )
        if r.returncode != 0:
            return "unknown"
        for line in r.stdout.splitlines():
            if line.startswith("VMState="):
                return line.split("=", 1)[1].strip().strip('"')
        return "unknown"

    def _wait_until(self, predicate, timeout, what):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if predicate():
                return
            time.sleep(0.5)
        raise RuntimeError(f"timed out after {timeout}s waiting for {what}")

    def _configure_serial(self) -> None:
        """Reserve a fresh COM1 file beside the configured log for each boot."""
        if not self.serial_log:
            return
        self.serial_log.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(dir=self.serial_log.parent, prefix=self.serial_log.stem + "-",
                                suffix=".log", delete=False) as log:
            self.serial_log = Path(log.name)
        print(f"COM1: {self.serial_log}")
        # VBoxSVC can still hold the previous session lock after reporting poweroff.
        for attempt in range(5):
            try:
                self._vbm("modifyvm", self.vm, "--uart1", "0x3F8", "4", "--uartmode1", "file", str(self.serial_log))
                return
            except subprocess.CalledProcessError as exc:
                if (attempt == 4 or "VBOX_E_INVALID_OBJECT_STATE" not in (exc.stderr or "")
                        or self._state() != "poweroff"):
                    raise
                time.sleep(2)

    # --- Hypervisor API ----------------------------------------------------

    def verify_installer(self, disk: Path, iso: Path, template: Path | None = None,
                         *, running=False) -> None:
        """Require the expected power state, disk and installation media."""
        if disk.resolve().suffix.lower() != ".vdi" or iso.resolve().suffix.lower() != ".iso":
            raise ValueError("Refusing reset without a VDI destination and ISO source")
        if self.serial_log and self.serial_log.exists():
            if any(p and p.exists() and self.serial_log.samefile(p) for p in (template, disk, iso)):
                raise ValueError("Refusing to truncate installation media as a serial log")
        info = self._vbm("showvminfo", self.vm, "--machinereadable").stdout
        fields = {}
        for line in info.splitlines():
            key, sep, value = line.partition("=")
            if sep:
                fields[key.strip('"')] = value.strip('"')
        expected = "running" if running else "poweroff"
        if fields.get("name") != self.vm or fields.get("VMState") != expected:
            raise ValueError(f"Refusing mismatched guest or unexpected state (expected {expected})")
        attached = [Path(value) for key, value in fields.items()
                    if re.search(r"-\d+-\d+$", key) and Path(value).is_absolute()]
        if (not disk.is_file() or not iso.is_file() or disk.samefile(iso)
                or len(attached) != 2 or {p.resolve() for p in attached} != {disk.resolve(), iso.resolve()}):
            raise ValueError("Refusing reset with missing or unexpected disk or ISO attachments")
        self.runner = dict(hypervisor="VirtualBox", name=self.vm)
        for key, field in (("cpus", "cpus"), ("memory", "memory_mb")):
            if fields.get(key, "").isdigit():
                self.runner[field] = fields[key]

    def is_running(self) -> bool:
        return self._state() == "running"

    def boot(self, gui: bool = True) -> None:
        if self._state() != "poweroff":
            raise ValueError("Refusing to take over an active or unknown guest")
        # Wire COM1 to a host log file before start so boot/debug output is kept.
        self._configure_serial()
        # A hard poweroff can leave VBoxSVC still tearing the machine down for
        # a moment, making startvm fail transiently; retry before giving up.
        for attempt in range(5):
            try:
                self._vbm("startvm", self.vm, "--type", "gui" if gui else "headless")
                self.started_here = True
                break
            except subprocess.CalledProcessError:
                if attempt == 4 or self._state() != 'poweroff':
                    raise
                time.sleep(2)
        self._wait_until(self.is_running, 30, f"VM {self.vm!r} to start")

    def poweroff(self) -> None:
        if not self.is_running():
            return
        subprocess.run(
            [self.vbm, "controlvm", self.vm, "poweroff"],
            capture_output=True,
            text=True,
            timeout=60,
        )
        # Wait for a terminal powered-off state: `!= running` is also true
        # mid-teardown, which would let a following boot() race the release.
        self._wait_until(
            lambda: self._state() in ("poweroff", "aborted"),
            30,
            f"VM {self.vm!r} to power off",
        )

    def screenshot(self, path: Path) -> Path:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists():
            path.unlink()
        self._vbm("controlvm", self.vm, "screenshotpng", str(path))
        self._wait_until(
            lambda: path.exists() and path.stat().st_size > 0,
            15,
            f"screenshot {path.name}",
        )
        return path

    def send_keys(self, *keys: str) -> None:
        codes = scancodes(keys)
        if not codes:
            return
        self._vbm("controlvm", self.vm, "keyboardputscancode", *codes)


@contextmanager
def disposable_guest(name, cfg, *, restore=False, keep_running=False, running=False, serial_dir=None):
    """Check the selected installer VM before any input, power or disk action."""
    if (not name or os.getenv("VMTEST_DISPOSABLE") != name or cfg.get("disposable") is not True
            or cfg.get("hypervisor") != "vbox" or not cfg.get("iso") or not cfg.get("disk")):
        raise ValueError("Refusing to use an unselected or incomplete disposable VirtualBox target")
    if running and restore:
        raise ValueError("Refusing to restore a running VM")
    disk, iso = REPO_ROOT / cfg["disk"], REPO_ROOT / cfg["iso"]
    template = REPO_ROOT / cfg["disk_template"] if cfg.get("disk_template") else None
    if restore and (not template or not template.is_file() or not disk.is_file()
                    or template.samefile(disk) or (iso.is_file() and template.samefile(iso))):
        raise ValueError("Expected distinct existing template, ISO and disposable disk files")
    hv = VBox(cfg)
    hv.verify_installer(disk, iso, template, running=running)
    if running:
        yield hv
        return
    if serial_dir is not None:
        hv.serial_log = serial_dir / "com1.log"
    if restore:
        restore_vdi(template, disk)
    success = False
    try:
        hv.boot(gui=True)
        yield hv
        success = True
    finally:
        if hv.started_here and not (success and keep_running):
            hv.poweroff()
