"""Limit concurrent guest launches across local test runners."""
import csv
import math
import os
import re
import socket
import threading
import subprocess
import time
from contextlib import contextmanager
from pathlib import Path

_WINDOWS = os.name == "nt"
# Use one path even when workers have separate checkout and temporary directories.
_LOCK = Path.home() / ".ros-vm-tests-launch.lock"


def running_vms(vboxmanage, timeout=10):
    """Count guest processes and use VirtualBox's own inventory without double counting."""
    deadline = time.monotonic() + timeout
    if _WINDOWS:
        data = subprocess.check_output(["tasklist.exe", "/FO", "CSV", "/NH"], timeout=timeout)
        rows = list(csv.reader(data.decode("latin1").splitlines(), strict=True))
        if not rows or any(len(row) != 5 or not row[1].isdigit() for row in rows):
            raise RuntimeError("Cannot verify Windows process list")
        names = [row[0].lower().removesuffix(".exe") for row in rows]
    else:
        data = subprocess.check_output(["ps", "-A", "-o", "comm="], timeout=timeout)
        names = [line.strip().lower() for line in data.decode("latin1").splitlines()]
        if not any(names):
            raise RuntimeError("Cannot verify process list")
    vbox = sum(name in ("virtualboxvm", "vboxheadless", "vboxsdl") for name in names)
    if vboxmanage:
        listing = subprocess.check_output([vboxmanage, "list", "runningvms"],
                                          timeout=deadline - time.monotonic())
        guests = listing.splitlines()
        record = rb'".*" \{[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\}'
        if any(not re.fullmatch(record, line, re.I) for line in guests):
            raise RuntimeError("Cannot verify VirtualBox guest list")
        vbox = max(vbox, len(guests))
    return vbox + sum(name.startswith(("qemu-system-", "vmware-vmx")) for name in names)


def _acquire(lock):
    if _WINDOWS:
        import msvcrt
        try:
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except PermissionError:
            return False
    else:
        import fcntl
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return False
    return True


def lab_capacity(count, vboxmanage, proc=Path("/proc")):
    """Guest RAM and process inventory must agree before adding a 1 GiB lab VM."""
    total = qemus = vboxes = 0
    for folder in proc.iterdir():
        if not folder.name.isdecimal():
            continue
        try:
            name = (folder / "comm").read_bytes().strip().lower()
            if name in (b"virtualboxvm", b"vboxheadless", b"vboxsdl"):
                vboxes += 1
            if not name.startswith(b"qemu-system-"):
                continue
            args = (folder / "cmdline").read_bytes().split(b"\0")
        except (FileNotFoundError, ProcessLookupError):
            continue
        if args.count(b"-m") != 1 or args.index(b"-m") + 1 >= len(args):
            return False
        size = re.fullmatch(rb"(?:size=)?(\d+)([gGmM]?)(?:,.*)?", args[args.index(b"-m")+1])
        if not size:
            return False
        total += int(size[1]) * (1024 if size[2].lower() == b"g" else 1)
        qemus += 1
    guests = []
    if vboxmanage:
        listing = subprocess.check_output([vboxmanage, "list", "runningvms"], timeout=5)
        for row in listing.splitlines():
            match = re.fullmatch(rb'".*" \{([0-9a-fA-F-]{36})\}', row)
            if not match:
                return False
            guests.append(match[1].decode())
        for uid in guests:
            info = subprocess.check_output([vboxmanage, "showvminfo", uid, "--machinereadable"], timeout=5)
            ram = re.search(rb"(?m)^memory=(\d+)$", info)
            if not ram:
                return False
            total += int(ram[1])
    return vboxes <= len(guests) and count == qemus + len(guests) and total + 1024 <= 12288


@contextmanager
def slot_server(path, limit, vboxmanage, *, lab=False):
    """Serialize host inventory and guest Popen without exposing Docker or host PIDs."""
    stop = threading.Event()

    def serve():
        while not stop.is_set():
            try:
                client, _ = listener.accept()
                with client, _LOCK.open("a+b") as lock:
                    client.settimeout(5)
                    count = running_vms(vboxmanage) if _acquire(lock) else limit
                    if count < limit and (not lab or lab_capacity(count, vboxmanage)):
                        client.sendall(b"1")
                        client.recv(1)  # caller closes after spawn, including on failure
                    else:
                        client.sendall(b"0")
            except (OSError, RuntimeError, subprocess.SubprocessError):
                continue  # no grant on inventory failure or disconnect

    with socket.socket(socket.AF_UNIX) as listener:
        listener.bind(os.path.relpath(path))
        try:
            listener.listen()
            listener.settimeout(0.25)
            thread = threading.Thread(target=serve, daemon=True)
            thread.start()
            try:
                yield
            finally:
                stop.set()
                thread.join()
        finally:
            path.unlink(missing_ok=True)


@contextmanager
def vm_slot(max_parallel, vboxmanage, wait_s, poll_s, pool=None):
    """Call the yielded function just after Popen to release the launch lock."""
    if type(max_parallel) is not int or max_parallel < 1:
        raise ValueError("max_parallel must be a positive integer")
    if not all(math.isfinite(n) and n > 0 for n in (wait_s, poll_s)):
        raise ValueError("Slot timing must be finite and positive")
    # The managed Linux lab also checks the job budget and guest RAM on the host.
    if os.getenv("VMTEST_SLOT_SOCKET") == "/lab-slots" and os.getenv("VMTEST_LAB_REVISION"):
        max_parallel = int(os.environ["VMTEST_MAX_WORKERS"])
    deadline = time.monotonic() + wait_s
    while time.monotonic() < deadline:
        if pool:
            ready, stop = pool
            if stop.is_set():
                raise TimeoutError("Pool finished")
            if ready.is_set():
                deadline = time.monotonic() + wait_s
        with _LOCK.open("a+b") as lock:
            if _acquire(lock):
                count = running_vms(vboxmanage, timeout=deadline - time.monotonic())
                if count < max_parallel and time.monotonic() < deadline:
                    endpoint = os.environ.get("VMTEST_SLOT_SOCKET")
                    if not endpoint:
                        yield lock.close
                        return
                    with socket.socket(socket.AF_UNIX) as client:
                        client.settimeout(15)
                        client.connect(endpoint)
                        if client.recv(1) == b"1":
                            def spawned():
                                client.close()
                                lock.close()
                            yield spawned
                            return
        time.sleep(min(poll_s, max(0, deadline - time.monotonic())))
    raise TimeoutError(f"No free VM slot within {wait_s}s (limit {max_parallel})")
