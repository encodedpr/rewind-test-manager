"""Host-side UI control over an isolated QEMU COM2 endpoint."""
import json
import re
import select
import shutil
import socket
import time
from contextlib import contextmanager
from pathlib import Path

from .rostests import boot_tests, check_debugger, Dispatch
from ..rostests import boot_commit
from ..live import write_case_debug


class Desktop:
    def __init__(self, proc, connection, reader, evidence, *, installed=None):
        self.proc = proc
        self.connection = connection
        self.reader = reader
        self.evidence = evidence
        self.work = evidence / "guest"
        self.debug_offset = 0
        self.started = time.monotonic()
        self.echo = False
        self.protocol = "READY vmtest-ui/3"
        self.irq_retry = (installed or {}).get("com2_irq_retry_s")
        if self.irq_retry is not None and (
            installed.get("target") != "reactos" or type(self.irq_retry) not in (int, float)
            or not 0.001 <= self.irq_retry <= 1
        ):
            raise ValueError("com2_irq_retry_s requires installed ReactOS and 0.001 to 1 second")

    def _wait_for_echo(self):
        deadline = time.monotonic() + self.connection.gettimeout()
        while not select.select([self.connection], [], [], self.irq_retry)[0]:
            if time.monotonic() >= deadline:
                log = self.work / "boot.log"
                if log.is_file():
                    with log.open("rb") as stream:
                        stream.seek(max(self.debug_offset, stream.seek(0, 2) - 1024))
                        check_debugger(stream.read(), self.proc)
                raise TimeoutError("Timed out waiting for COM2 echo")
            # QEMU ISA COM2 can retain a byte after ReactOS misses the IRQ3 edge.
            # Re-arm the UART interrupts without sending the input byte twice.
            self.proc.stdin.write(b"o /b 0x2f9 0\no /b 0x2f9 15\n")
            self.proc.stdin.flush()

    def line(self, limit=512):
        data = self.reader.readline(limit)
        if not data.endswith(b"\n"):
            raise EOFError("Missing or oversized COM2 reply")
        return data.decode("ascii").rstrip("\r\n")

    def __call__(self, command):
        application_rpc = command.startswith("appcmd ")
        if application_rpc and self.protocol == "READY vmtest-ui/2":
            command = "legacy " + command[7:]
        if not command.isprintable() or len(command) > (8190 if application_rpc else 126):
            raise ValueError("Invalid UI command")
        # Older adapters only support pacing the non-FIFO 8250 by time.
        for byte in command.encode("ascii") + b"\n":
            packet = bytes((byte,))
            self.connection.sendall(packet)
            if self.echo:
                if self.irq_retry is not None:
                    self._wait_for_echo()
                if self.reader.read(1) != packet:
                    raise ValueError("Unexpected UI serial echo")
            else:
                time.sleep(self.byte_delay if application_rpc else 0.01)
        reply = self.line(65536 if application_rpc else 512)
        label = command.split(" ", 2)[1] if application_rpc else command
        status = reply.split(" ", 1)[0] if application_rpc else reply
        with (self.evidence / "steps.log").open("a", encoding="utf-8") as log:
            log.write(f"{time.monotonic()-self.started:7.2f}s  {label}  {status}\n")
        if reply.partition(" ")[0] != "OK":
            raise RuntimeError(f"{label}: {reply}")
        return reply.partition(" ")[2]

    def wait(self, command, expected, timeout=10):
        deadline = time.monotonic() + timeout
        while True:
            actual = self(command)
            if actual == expected:
                return
            if time.monotonic() >= deadline:
                raise TimeoutError(f"{command}: expected {expected}, got {actual}")
            time.sleep(0.2)

    def foreground(self, app):
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            reply = self("window " + app)
            if reply != "NONE":
                x, y, w, h, active = map(int, reply.split())
                if active and w > 0 and h > 0:
                    time.sleep(0.4)
                    return x, y, x+w, y+h
                self("focus " + app)
            time.sleep(0.2)
        raise TimeoutError(f"{app} did not reach the foreground")

    def bitmap(self):
        size = int(self("bitmap"))
        if not 0 < size <= 4194304:
            raise ValueError("Invalid BMP size")
        data = self.reader.read(size)
        if len(data) != size:
            raise EOFError("Incomplete Paint output")
        return data

    def screen(self, label):
        from PIL import Image
        path = self.work / (self.evidence.name + "-" + label + ".ppm")
        self.proc.stdin.write(f"screendump {path.name}\n".encode("ascii"))
        self.proc.stdin.flush()
        for _ in range(60):
            time.sleep(0.05)
            try:
                with Image.open(path, formats=["PPM"]) as frame:
                    image = frame.convert("RGB")
            except OSError:
                continue
            path.unlink(missing_ok=True)
            image.save(self.evidence / (label + ".png"))
            return image
        path.unlink(missing_ok=True)
        raise TimeoutError("QEMU screenshot unavailable")


def _startup(proc, steps):
    for step in steps:
        if type(step) in (int, float) and 0 < step <= 180:
            time.sleep(step)
            continue
        if step == "edge_irqs":
            # PIIX4 on Server 2003 can leave the ISA UART IRQ level-triggered.
            command = "o /b 0x4d0 0"
        elif isinstance(step, str) and re.fullmatch(r"[a-z0-9_-]+", step):
            command = "sendkey " + step
        else:
            raise ValueError("Invalid desktop startup step")
        proc.stdin.write((command + "\n").encode("ascii"))
        proc.stdin.flush()
        time.sleep(0.17)


@contextmanager
def desktop(image, evidence, expected_sha256=None, *, installed=None, snapshot=False, baseline=None):
    from ..config import native_settings
    settings = native_settings()
    with socket.create_server(("127.0.0.1", 0), backlog=1) as server:
        server.settimeout(settings["connect_timeout_s"])
        with boot_tests(image, evidence / "guest", ui_port=server.getsockname()[1],
                        expected_sha256=expected_sha256, settings=settings,
                        installed=installed, snapshot=snapshot, baseline=baseline) as (proc, digest):
            print("UI test ISO SHA-256", digest)
            conn, _ = server.accept()
            with conn, conn.makefile("rb") as reader:
                guest = Desktop(proc, conn, reader, evidence, installed=installed)
                guest.byte_delay = settings["serial_byte_delay_s"]
                conn.settimeout(settings["boot_timeout_s"])
                if baseline is None:
                    if installed:
                        _startup(proc, installed["startup"])
                    protocol = guest.line()
                else:
                    marker = Path(baseline["directory"]) / "ui-protocol"
                    protocol = marker.read_text(encoding="ascii").strip() if marker.is_file() else "READY vmtest-ui/2"
                guest.protocol = protocol
                guest.echo = protocol in ("READY vmtest-ui/2", "READY vmtest-ui/3")
                if not guest.echo and protocol != "READY vmtest-ui/1":
                    raise RuntimeError("Unexpected guest protocol")
                conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                conn.settimeout(settings["connect_timeout_s"])
                if snapshot:
                    guest.dispatch = Dispatch(guest.work, proc, conn, settings)
                    if baseline is None:
                        guest.dispatch.monitor("savevm " + settings["snapshot"])
                        (guest.work / "snapshot-boot.log").write_bytes(guest.dispatch.boot_debug)
                    else:
                        guest.dispatch.first = False
                        # Older prepared snapshots have no trustworthy boot boundary.
                        saved = Path(baseline["directory"]) / "snapshot-boot.log"
                        guest.dispatch.boot_debug = saved.read_bytes() if saved.is_file() else b""
                    media = json.loads((guest.work / "media.json").read_text(encoding="utf8"))
                    guest.commit = media.get("reactos_commit") or boot_commit(guest.work / "boot.log")
                    guest.digest = digest
                yield guest


@contextmanager
def restored(guest, evidence, digest, row=None):
    if digest != guest.digest:
        raise ValueError("UI snapshot media changed")
    root = evidence / "guest"
    root.mkdir()
    shutil.copyfile(guest.work / "media.json", root / "media.json")
    guest.dispatch.restore()
    guest.connection.settimeout(guest.dispatch.cfg["connect_timeout_s"])
    guest.evidence = evidence
    guest.reader = guest.connection.makefile("rb")
    guest.started = time.monotonic()
    log = guest.work / "boot.log"
    offset = log.stat().st_size if log.exists() else None
    guest.debug_offset = offset or 0
    try:
        yield guest
    finally:
        guest.reader.close()
        if offset is not None:
            with log.open("rb") as source:
                source.seek(offset)
                write_case_debug(evidence, guest.dispatch.boot_debug, source.read(), row)
