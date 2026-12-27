"""Limit concurrent guest launches across local test runners."""
import csv
import math
import os
import re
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


@contextmanager
def vm_slot(max_parallel, vboxmanage, wait_s, poll_s):
    """Call the yielded function just after Popen to release the launch lock."""
    if type(max_parallel) is not int or max_parallel < 1:
        raise ValueError("max_parallel must be a positive integer")
    if not all(math.isfinite(n) and n > 0 for n in (wait_s, poll_s)):
        raise ValueError("Slot timing must be finite and positive")
    deadline = time.monotonic() + wait_s
    while time.monotonic() < deadline:
        with _LOCK.open("a+b") as lock:
            if _acquire(lock):
                count = running_vms(vboxmanage, timeout=deadline - time.monotonic())
                if count < max_parallel and time.monotonic() < deadline:
                    yield lock.close
                    return
        time.sleep(min(poll_s, max(0, deadline - time.monotonic())))
    raise TimeoutError(f"No free VM slot within {wait_s}s (limit {max_parallel})")
