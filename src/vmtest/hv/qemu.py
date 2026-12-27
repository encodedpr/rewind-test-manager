"""QEMU adapter — drives any VM through the QMP protocol over TCP or unix socket.

Why QMP and not the HMP monitor: QMP is a stable JSON protocol available on
every QEMU build and works identically on Windows (tcp:) and Linux/macOS
(unix: or tcp:). Human-monitor passthrough covers the two commands QMP lacks
for our purposes (`sendkey`, and screendump's plain-file output).

Lifecycle: if the VM is not running, boot() spawns `qemu-system-*` with the
configured args, injecting `-qmp <addr>,server=nowait` when the args don't
already contain a -qmp option. poweroff() issues QMP `quit` (hard poweroff,
parity with the VBox adapter).
"""

import json
import socket
import subprocess
import time
from pathlib import Path

from ..drivers.keys import chord_groups, qemu_combo
from .base import Hypervisor


class QMPError(RuntimeError):
    pass


class QMP:
    """Minimal QMP client: connect -> qmp_capabilities -> cmd()."""

    def __init__(self, addr: str):
        # strip QEMU server options: "tcp:127.0.0.1:4444,server=nowait" -> connect addr
        self.addr = addr.split(",")[0]
        self.sock = None
        self._buf = b""

    def connect(self, timeout: float = 10.0) -> "QMP":
        if self.addr.startswith("unix:"):
            sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            sock.settimeout(timeout)
            sock.connect(self.addr[5:])
        elif self.addr.startswith("tcp:"):
            hostport = self.addr[4:]
            host, _, port = hostport.rpartition(":")
            sock = socket.create_connection((host or "127.0.0.1", int(port)), timeout)
        else:
            raise QMPError(f"unsupported QMP address {self.addr!r}")
        self.sock = sock
        greeting = self._read_obj()
        if "QMP" not in greeting:
            raise QMPError(f"bad QMP greeting: {greeting!r}")
        self.cmd("qmp_capabilities")
        return self

    def _read_obj(self) -> dict:
        while b"\n" not in self._buf:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise QMPError("QMP connection closed")
            self._buf += chunk
        line, self._buf = self._buf.split(b"\n", 1)
        return json.loads(line)

    def cmd(self, execute: str, arguments: dict | None = None):
        msg = {"execute": execute}
        if arguments:
            msg["arguments"] = arguments
        self.sock.sendall(json.dumps(msg).encode() + b"\n")
        while True:
            obj = self._read_obj()
            if "error" in obj:
                err = obj["error"]
                raise QMPError(f"{execute}: {err.get('class')}: {err.get('desc')}")
            if "return" in obj:
                return obj["return"]
            # else: async event (SHUTDOWN etc.) — keep reading

    def close(self):
        if self.sock:
            try:
                self.sock.close()
            finally:
                self.sock = None


class QEMU(Hypervisor):
    def __init__(self, cfg):
        self.qemu = cfg.get("qemu", "qemu-system-i386")
        self.qmp_addr = cfg["qmp"]  # e.g. "tcp:127.0.0.1:4444" or "unix:/tmp/qmp.sock"
        self.args = list(cfg.get("qemu_args", []))
        self.name = cfg["name"]
        self.proc: subprocess.Popen | None = None

    # --- internals --------------------------------------------------------

    def _qmp(self, timeout: float = 10.0) -> QMP:
        return QMP(self.qmp_addr).connect(timeout)

    def _try_qmp(self) -> QMP | None:
        try:
            return self._qmp(timeout=3)
        except (OSError, QMPError, json.JSONDecodeError, ValueError):
            return None

    # --- Hypervisor API ----------------------------------------------------

    def is_running(self) -> bool:
        q = self._try_qmp()
        if q is None:
            return False
        try:
            status = q.cmd("query-status").get("status", "")
            return status in ("running", "paused", "inmigrate", "postmigrate")
        except QMPError:
            return False
        finally:
            q.close()

    def boot(self, gui: bool = True) -> None:
        if self.is_running():
            return
        args = list(self.args)
        if not any(a == "-qmp" or a.startswith("-qmp=") for a in args):
            server = self.qmp_addr
            if "," not in server:
                server += ",server=nowait"
            args = ["-qmp", server] + args
        if not gui and "-display" not in args:
            args = ["-display", "none"] + args
        self.proc = subprocess.Popen([self.qemu, *args])
        deadline = time.time() + 30
        while time.time() < deadline:
            if self._try_qmp() is not None:
                return
            if self.proc.poll() is not None:
                raise RuntimeError(
                    f"{self.qemu} exited early with code {self.proc.returncode}"
                )
            time.sleep(0.5)
        raise RuntimeError("timed out waiting for QMP socket")

    def poweroff(self) -> None:
        q = self._try_qmp()
        if q is not None:
            try:
                q.cmd("quit")
            except QMPError:
                pass
            finally:
                q.close()
        deadline = time.time() + 15
        while time.time() < deadline:
            if not self.is_running():
                break
            time.sleep(0.5)
        if self.proc is not None and self.proc.poll() is None:
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=5)

    def screenshot(self, path: Path) -> Path:
        from PIL import Image

        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        ppm = path.with_suffix(".ppm")
        if ppm.exists():
            ppm.unlink()
        q = self._qmp()
        try:
            q.cmd("screendump", {"filename": str(ppm)})
        finally:
            q.close()
        deadline = time.time() + 10
        while time.time() < deadline:
            if ppm.exists() and ppm.stat().st_size > 0:
                break
            time.sleep(0.2)
        else:
            raise RuntimeError(f"QEMU screendump did not write {ppm}")
        # QEMU screendump always writes PPM; normalize to the requested PNG path.
        Image.open(ppm).save(path, "PNG")
        ppm.unlink()
        return path

    def send_keys(self, *keys: str) -> None:
        if not keys:
            return
        q = self._qmp()
        try:
            for group in chord_groups(keys):
                q.cmd(
                    "human-monitor-command",
                    {"command-line": f"sendkey {qemu_combo(group)}"},
                )
                # sendkey holds the key ~100ms by default; small gap between keys
                time.sleep(0.05)
        finally:
            q.close()
