"""VM capacity checks using fake process inventories and a private lock."""
from threading import Event, Thread
import os
from pathlib import Path
import subprocess
import sys

import pytest


def test_mixed_vm_inventory(monkeypatch):
    from vmtest.hv import slots
    tasks = ["qemu-system-i386.exe", "QEMU-SYSTEM-X86_64.EXE", "vmware-vmx.exe",
             "qemu-img.exe", "VirtualBoxVM.exe", "vmware.exe"]
    rows = b"".join(f'"{name}","{i}","Console","1","123 K"\r\n'.encode()
                    for i, name in enumerate(tasks))
    inventory = b'"one guest" {12345678-1234-1234-1234-123456789abc}\r\n'
    def output(cmd, **kwargs):
        assert kwargs.get("timeout")
        return inventory if cmd == ["VBoxManage", "list", "runningvms"] else rows
    monkeypatch.setattr(slots.subprocess, "check_output", output)
    monkeypatch.setattr(slots, "_WINDOWS", True)
    assert slots.running_vms("VBoxManage") == 4
    assert slots.running_vms("") == 4
    inventory += b'"second" {12345678-1234-1234-1234-123456789abd}\r\n'
    assert slots.running_vms("VBoxManage") == 5
    inventory = b'"untrusted" {' + b'-'*36 + b'}\n'
    with pytest.raises(RuntimeError):
        slots.running_vms("VBoxManage")
    rows = b""
    with pytest.raises(RuntimeError):
        slots.running_vms("")


def test_probe_failure_never_grants_a_slot(monkeypatch, tmp_path):
    from vmtest.hv import slots
    monkeypatch.setattr(slots, "_LOCK", tmp_path / "launch.lock")
    def unavailable(*args, **kwargs):
        raise FileNotFoundError("process inventory unavailable")
    monkeypatch.setattr(slots, "running_vms", unavailable)
    with pytest.raises(FileNotFoundError):
        with slots.vm_slot(2, "", 1, 0.01):
            pytest.fail("launched with unknown external VM count")


def test_capacity_never_reopens_after_deadline(monkeypatch, tmp_path):
    from vmtest.hv import slots
    monkeypatch.setattr(slots, "_LOCK", tmp_path / "launch.lock")
    now = [0]
    monkeypatch.setattr(slots.time, "monotonic", lambda: now[0])
    def slow_inventory(*args, **kwargs):
        now[0] = 3
        return 0
    monkeypatch.setattr(slots, "running_vms", slow_inventory)
    with pytest.raises(TimeoutError):
        with slots.vm_slot(1, "", 1, 0.005):
            pytest.fail("late result allowed a launch")


def test_refuses_full_lab_and_releases_on_failure(monkeypatch, tmp_path):
    from vmtest.hv import slots
    monkeypatch.setattr(slots, "_LOCK", tmp_path / "launch.lock")
    monkeypatch.setattr(slots, "running_vms", lambda *args, **kwargs: 4)
    with pytest.raises(TimeoutError):
        with slots.vm_slot(4, "", 0.02, 0.005):
            pytest.fail("started above limit")
    with pytest.raises(OSError, match="launch failed"):
        with slots.vm_slot(5, "", 1, 0.01):
            raise OSError("launch failed")
    with slots.vm_slot(5, "", 1, 0.01) as spawned:
        spawned()


def test_count_and_spawn_are_serial_but_running_is_parallel(monkeypatch, tmp_path):
    from vmtest.hv import slots
    monkeypatch.setattr(slots, "_LOCK", tmp_path / "launch.lock")
    calls = []
    monkeypatch.setattr(slots, "running_vms", lambda *a, **k: calls.append(1) or 0)
    start, done = Event(), Event()
    def worker():
        start.set()
        with slots.vm_slot(2, "", 2, 0.005) as spawned:
            spawned()
            done.set()
    with slots.vm_slot(2, "", 2, 0.005) as spawned:
        thread = Thread(target=worker)
        thread.start()
        assert start.wait(1)
        assert not done.wait(0.05)
        assert len(calls) == 1
        spawned()
        assert done.wait(1)
    thread.join(1)
    assert len(calls) == 2


def test_slot_lock_spans_independent_python_processes(monkeypatch, tmp_path):
    from vmtest.hv import slots
    monkeypatch.setattr(slots, "_LOCK", tmp_path / "launch.lock")
    monkeypatch.setattr(slots, "running_vms", lambda *a, **k: 0)
    probe = """
from pathlib import Path
from vmtest.hv import slots
slots._LOCK = Path("launch.lock")
slots.running_vms = lambda *a, **k: 0
try:
    with slots.vm_slot(1, "", 0.05, 0.005) as spawned:
        spawned()
except TimeoutError:
    print("blocked")
else:
    print("free")
"""
    def state():
        env = dict(os.environ, PYTHONPATH=str(Path(slots.__file__).resolve().parents[2]))
        return subprocess.check_output([sys.executable, "-B", "-c", probe],
                                       cwd=tmp_path, env=env, timeout=5).strip()
    with slots.vm_slot(1, "", 2, 0.005) as spawned:
        assert state() == b"blocked"
        spawned()
        assert state() == b"free"


@pytest.mark.skipif(os.name != "posix", reason="Skynet host launch gate")
def test_slot_server_waits_for_capacity_and_release(tmp_path, monkeypatch):
    import socket
    from vmtest.hv import slots
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(slots, "_LOCK", tmp_path / "launch.lock")
    inventory = iter([10, 9, 10])
    monkeypatch.setattr(slots, "running_vms", lambda _: next(inventory))
    path = Path("slots")
    with slots.slot_server(path, 10, None):
        with socket.socket(socket.AF_UNIX) as client:
            client.settimeout(2)
            client.connect(str(path))
            assert client.recv(1) == b"0"
        with socket.socket(socket.AF_UNIX) as client:
            client.settimeout(2)
            client.connect(str(path))
            assert client.recv(1) == b"1"
            with slots._LOCK.open("a+b") as lock:
                assert not slots._acquire(lock)
        with socket.socket(socket.AF_UNIX) as client:
            client.settimeout(2)
            client.connect(str(path))
            assert client.recv(1) == b"0"
    assert not path.exists()


def test_pending_guests_stop_when_pool_finishes(tmp_path, monkeypatch):
    from vmtest.hv import slots
    monkeypatch.setattr(slots, "_LOCK", tmp_path / "launch.lock")
    ready, stop = Event(), Event()
    ready.set()
    stop.set()
    with pytest.raises(TimeoutError, match="Pool finished"):
        with slots.vm_slot(10, None, 1, .01, (ready, stop)):
            pytest.fail("no extra VM after last case")


def test_linux_lab_limits_include_external_guests(tmp_path, monkeypatch):
    from vmtest.hv import slots
    proc = tmp_path / "proc"
    def vm(n, name, memory):
        path = proc / str(n)
        path.mkdir(parents=True, exist_ok=True)
        (path / "comm").write_text(name)
        (path / "cmdline").write_bytes(b"qemu-system-i386\x00-m\x00" + memory + b"\x00")
    vm(1, "qemu-system-i38", b"size=10G")
    assert slots.lab_capacity(1, None, proc)
    vm(2, "qemu-system-i38", b"1024")
    assert slots.lab_capacity(2, None, proc)
    vm(2, "qemu-system-i38", b"1025")
    assert not slots.lab_capacity(2, None, proc)
    vm(2, "qemu-system-i38", b"unknown")
    assert not slots.lab_capacity(2, None, proc)
    vm(2, "VBoxHeadless", b"1024")
    assert not slots.lab_capacity(2, None, proc)
    assert not slots.lab_capacity(6, None, proc)


def test_linux_lab_admits_tenth_one_gib_guest(tmp_path):
    from vmtest.hv.slots import lab_capacity
    for pid in range(9):
        folder = tmp_path / str(pid)
        folder.mkdir()
        (folder / "comm").write_text("qemu-system-i38")
        (folder / "cmdline").write_bytes(b"qemu-system-i386\0-m\x001024\0")
    assert lab_capacity(9, None, tmp_path)


def test_lab_launcher_uses_managed_capacity_only_with_server(monkeypatch, tmp_path):
    from unittest.mock import MagicMock
    from vmtest.hv import slots
    monkeypatch.setattr(slots, "_LOCK", tmp_path / "launch.lock")
    monkeypatch.setattr(slots, "running_vms", lambda *a, **kw: 9)
    monkeypatch.setenv("VMTEST_MAX_WORKERS", "10")
    monkeypatch.setenv("VMTEST_LAB_REVISION", "a" * 40)
    monkeypatch.delenv("VMTEST_SLOT_SOCKET", raising=False)
    with pytest.raises(TimeoutError):
        with slots.vm_slot(6, None, .05, .01):
            pytest.fail("unmanaged launcher exceeded six")
    monkeypatch.setenv("VMTEST_SLOT_SOCKET", "/lab-slots")
    monkeypatch.setattr(slots.socket, "AF_UNIX", 1, raising=False)
    client = MagicMock()
    client.__enter__.return_value = client
    client.recv.return_value = b"1"
    monkeypatch.setattr(slots.socket, "socket", lambda *a: client)
    with slots.vm_slot(6, None, .2, .01) as spawned:
        spawned()
    client.connect.assert_called_once_with("/lab-slots")
    client.recv.return_value = b"0"
    with pytest.raises(TimeoutError):
        with slots.vm_slot(6, None, .05, .01):
            pytest.fail("launch denied by host")
