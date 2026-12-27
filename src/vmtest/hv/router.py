"""One disposable guest with two independent loopback Ethernet links."""

import json
import mmap
import re
import socket
import subprocess
import time
from contextlib import ExitStack, contextmanager
from pathlib import Path

from vmtest.config import REPO_ROOT
from .qemu import QEMU
from .slots import vm_slot


def router_revisions(cfg):
    """Build media and source repositories need not share a parent directory."""
    roots = {"harness": REPO_ROOT}
    if cfg.get("source"):
        roots["reactos"] = Path(cfg["source"])
    result = {}
    for label, root in roots.items():
        if (root / ".git").exists():
            result[label] = subprocess.check_output(
                ["git", "rev-parse", "HEAD"], cwd=root, text=True).strip()
    return result


def enable_forwarding(iso, output):
    # Live setup writes the service defaults before it starts tcpip.sys.
    inf = (iso.parent / "media/inf/nettcpip.inf").read_bytes()
    setting = 'HKR,"Parameters","IPEnableRouter",0x00010001,0x00000000'.encode("utf-16le")
    assert inf.count(setting) == 1, "expected the default IPEnableRouter DWORD"
    with iso.open("rb") as src, mmap.mmap(src.fileno(), 0, access=mmap.ACCESS_COPY) as image:
        start = image.find(inf)
        assert start >= 0 and start % 2048 == 0 and image.find(inf, start + 1) == -1
        image[start + inf.index(setting) + len(setting) - 2] = ord("1")
        with output.open("xb") as dst:
            written = dst.write(image)
            assert written == len(image)
    return output


def set_wan(guest, up):
    q = guest._qmp()
    try:
        q.cmd("set_link", {"name": "wan-nic", "up": up})
    finally:
        q.close()


def diskless_router(cfg, iso, run_dir, *, probe=False):
    return _isolated_router(cfg, iso, run_dir, probe=probe)


@contextmanager
def _isolated_router(cfg, iso, run_dir, *, probe, overlay=None):
    args = [
        "-name", cfg["name"], "-accel", "tcg", "-cpu", "qemu32", "-m", "1024",
        "-smp", "1", "-no-reboot", "-monitor", "none", "-boot", "c" if overlay else "d", "-cdrom", str(iso),
        "-serial", f"file:{run_dir / 'serial.log'}",
    ]
    if overlay:
        if overlay.resolve(strict=True) != run_dir.resolve() / "lease.qcow2":
            raise ValueError("Expected a disposable lease overlay in this run")
        args += ["-drive", f"file={overlay},format=qcow2,if=ide,index=0",
                 "-rtc", "base=2024-07-15T12:00:00,clock=vm"]
    if probe:
        args += ["-serial", f"file:{run_dir / 'probe.txt'}"]
    elif cfg.get("gateway_test") or cfg.get("load_test"):
        args += ["-serial", f"file:{run_dir / 'routes.txt'}"]
    with ExitStack() as handles:
        def reserve(kind):
            sock = handles.enter_context(socket.socket(socket.AF_INET, kind))
            sock.bind(("127.0.0.1", 0))
            return sock

        monitor = reserve(socket.SOCK_STREAM)
        qmp = f"tcp:127.0.0.1:{monitor.getsockname()[1]},server=on,wait=off"
        links = []
        ports = []
        for name, mac in [("lan", "52:54:00:61:00:01"), ("wan", "52:54:00:62:00:01")]:
            # Installed stock may send both adapters' DHCP requests on its first NIC.
            if overlay and name == "lan":
                continue
            nic = cfg.get("wan_nic", "e1000") if name == "wan" else "e1000"
            if nic not in ("e1000", "rtl8139"):
                raise ValueError("Unsupported router NIC")
            peer = reserve(socket.SOCK_DGRAM)
            port = reserve(socket.SOCK_DGRAM)
            ports.append(port)
            links.append((peer, port.getsockname(), bytes.fromhex(mac.replace(":", ""))))
            args += [
                "-netdev", f"socket,id={name},udp=127.0.0.1:{peer.getsockname()[1]},"
                           f"localaddr=127.0.0.1:{port.getsockname()[1]}",
                "-device", f"{nic},id={name}-nic,netdev={name},mac={mac}",
                "-object", f"filter-dump,id=d{name},netdev={name},file={run_dir / name}.pcap",
            ]
        guest = QEMU(dict(cfg, qmp=qmp, qemu_args=args))
        try:
            with vm_slot(4, cfg.get("vboxmanage"), 600, 5):
                for sock in [monitor, *ports]:
                    sock.close()
                guest.boot(gui=False)
            if guest.proc is None or guest.proc.poll() is not None:
                raise RuntimeError("No owned QEMU process")
            q = guest._qmp()
            try:
                blocks = q.cmd("query-block")
                net = q.cmd("human-monitor-command", {"command-line": "info network"})
            finally:
                q.close()
            (run_dir / "media.json").write_text(json.dumps(
                {"blocks": blocks, "network": net, "args": args}, indent=2
            ))
            media = [b["inserted"] for b in blocks if "inserted" in b]
            if overlay:
                disks = [m for m in media if not m["ro"]]
                if len(disks) != 1 or disks[0]["drv"] != "qcow2" or not Path(disks[0]["file"]).samefile(overlay):
                    raise RuntimeError("Expected only the disposable lease overlay")
                media.remove(disks[0])
            if len(media) != 1 or not media[0]["ro"] or not Path(media[0]["file"]).samefile(iso):
                raise RuntimeError("Expected only the designated read-only ISO")
            if any(mac.hex(":") not in net.lower() for _, _, mac in links):
                raise RuntimeError("Missing router NIC")
            yield guest, links
        finally:
            if guest.proc is not None and guest.proc.poll() is None:
                guest.poweroff()


def configure_gateways(guest, table, *, remove=False):
    """Use the LiveCD Run dialog and wait for route.exe output on COM2."""
    if remove:
        command = ("cmd /c route delete 198.51.100.0"
                   " & route add 203.0.113.55 192.0.2.1"
                   " & if errorlevel 1 echo rejected>com2")
        marker = b"rejected"
    else:
        command = ("cmd /c route add 0.0.0.0 mask 0.0.0.0 192.0.2.10 metric 1"
                   " & route add 198.51.100.0 mask 255.255.255.0 192.0.2.10 metric 15"
                   " & route add 198.51.100.0 mask 255.255.255.0 192.0.2.20 metric 9"
                   " & route print >com2")
        marker = b"Persistent Routes"
    _run_command(guest, table, command, marker, first=not remove)


def available_memory(guest, path, *, first=False):
    output = _run_command(guest, path, "cmd /c memory >com2",
                          b"bytes available virtual memory", first=first)
    match = re.search(rb"([0-9,]+) bytes available physical RAM", output)
    if not match:
        raise RuntimeError(f"Missing available memory in {output!r}")
    return int(match[1].replace(b",", b""))


def run_probe(guest, table, *, installed=False):
    command = "cmd /c ipconfig /all >com2 & d:core.exe lease >com2" if installed else "cmd /c core.exe >com2"
    return _run_command(guest, table, command, b"CORE_START", first=not installed)


def run_renewed_probe(guest, table):
    command = ("cmd /c route add 203.0.113.0 mask 255.255.255.0 192.0.2.30"
               " & core.exe renewed >com2")
    return _run_command(guest, table, command, b"CORE_START", first=False)


def _run_command(guest, table, command, marker, *, first):
    offset = table.stat().st_size
    q = guest._qmp()
    try:
        def key(k):
            q.cmd("human-monitor-command", {"command-line": f"sendkey {k} 30"})
            time.sleep(.10)

        if first:
            key("ret")
            time.sleep(1.8)
            key("ret")
            time.sleep(8)
        key("meta_l-r")
        time.sleep(1.4)
        keys = {" ": "spc", "/": "slash", ".": "dot", "&": "shift-7", ">": "shift-dot", ":": "shift-semicolon"}
        for char in command:
            key(keys.get(char, char))
        key("ret")
        end = time.monotonic() + 12
        while True:
            output = table.read_bytes()[offset:].replace(b"\0", b"")
            if marker in output:
                return output
            if time.monotonic() >= end:
                raise RuntimeError(f"Missing {marker!r} in {table}")
            time.sleep(.2)
    finally:
        q.close()
