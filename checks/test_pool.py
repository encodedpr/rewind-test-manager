"""Offline checks for native guest scheduling."""
from contextlib import contextmanager
import threading

import pytest


def test_native_settings(tmp_path, monkeypatch):
    from vmtest.config import native_settings
    config = tmp_path / "lab.toml"
    monkeypatch.setenv("VMTEST_ROSTESTS_CONFIG", str(config))
    config.write_text('[rostests]\nmax_parallel=3\nmemory_mb=1536\n')
    assert native_settings()["max_parallel"] == 3
    assert native_settings()["memory_mb"] == 1536
    for bad in ("max_parallel=0", "max_parallel=true", "max_parallel=1.5", "slot_poll_s=0",
                "max_paralel=2", "case_timeout_s=1", "debug_poll_s=nan",
                "native_dirs='bad'", "native_dirs=['']", "native_dirs=[1]"):
        config.write_text("[rostests]\n" + bad)
        with pytest.raises(ValueError):
            native_settings()


def test_native_pool():
    from vmtest.hv.pool import parallel_cases
    barrier = threading.Barrier(2, timeout=3)
    closed = []

    @contextmanager
    def start(index):
        try:
            yield index
        finally:
            closed.append(index)

    def run(vm, case):
        if case < 2:
            barrier.wait()
        if case == 2:
            raise ValueError("guest error")
        return vm, case

    with parallel_cases(range(6), 2, start, run) as tasks:
        assert {tasks[n].result()[0] for n in (0, 1)} == {1, 2}
        with pytest.raises(ValueError, match="guest error"):
            tasks[2].result()
        assert [tasks[n].result()[1] for n in range(3, 6)] == [3, 4, 5]
    assert sorted(closed) == [1, 2]


def test_two_guest_consoles_do_not_mix_partial_lines():
    import io
    from vmtest.drivers.capture import ConsoleLines
    sink = io.BytesIO()
    a, b = ConsoleLines(sink, "one"), ConsoleLines(sink, "two")
    a.write(b"frag")
    b.write(b"other\n")
    b.flush()
    a.write(b"ment\r\nlast")
    a.flush()
    a.finish()
    assert sink.getvalue() == b"[two] other\n[one] fragment\r\n[one] last\n"


def test_unbootable_worker_does_not_discard_other_guests():
    from vmtest.hv.pool import parallel_cases
    failed = []

    @contextmanager
    def start(index):
        if index == 1:
            raise TimeoutError("boot timeout")
        yield index

    with parallel_cases(range(2), 2, start, lambda vm, item: vm,
                        on_failure=lambda i, e: failed.append(i)) as tasks:
        assert [t.result() for t in tasks.values()] == [2, 2]
    assert failed == [1]
    with pytest.raises(TimeoutError):
        with parallel_cases(range(1), 1, start, lambda vm, item: vm):
            pytest.fail("No guest started")


def test_busy_slot_joins_running_pool():
    from vmtest.hv.pool import parallel_cases
    first = threading.Event()
    both = threading.Barrier(2, timeout=2)

    @contextmanager
    def start(index):
        if index == 2 and not first.wait(1):
            raise TimeoutError("waiting on first case")
        yield index

    def run(vm, case):
        first.set()
        both.wait()
        return vm

    with parallel_cases([0, 1], 2, start, run) as tasks:
        assert {t.result() for t in tasks.values()} == {1, 2}
