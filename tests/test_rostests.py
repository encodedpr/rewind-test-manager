"""One pytest suite per executable on the ReactOS test CD."""
from contextlib import contextmanager
from threading import Event, Lock
import json
import os
from pathlib import Path
import re
import time

import pytest

from vmtest.drivers.capture import capture_case, com2_step
from vmtest.config import native_settings
from vmtest.hv.pool import parallel_cases
from vmtest.hv.rostests import Dispatch, boot_tests, case_debug, dispatch_guest, golden_snapshot
from vmtest.hv.slots import running_vms
from vmtest.live import guest_description, worker_event, write_case_debug
from vmtest.rostests import catalog, plan
from vmtest.job_control import suite_id


@pytest.fixture(scope="module")
def rostests_guest(request):
    cfg = native_settings()
    image = cfg["iso"]
    if not image:
        pytest.skip("select a private test CD with VMTEST_ROSTESTS_ISO")
    cases, expected, dispatch = plan(image, cfg)
    items = [item for item in request.session.items if item.path == request.path]
    if not dispatch and [item.obj.rostest for item in items] != cases:
        pytest.fail("Selection does not match the CD")
    report = request.config.pluginmanager.get_plugin("vmtest-results")
    numbers = {case: 2*i for i, case in enumerate(cases, 1)}
    if not dispatch:
        root = report.directory / "guest"
        with boot_tests(image, root, expected_sha256=expected, settings=cfg) as (stream, digest):
            yield stream, digest, root, numbers
        return

    busy = running_vms(cfg["vboxmanage"], timeout=cfg["slot_wait_s"])
    limit = min(len(items), cfg["max_parallel"])
    settings = {k: v for k, v in cfg.items() if k not in ("iso", "compiler", "qemu", "qemu_img", "vboxmanage", "native_dirs")}
    settings["max_parallel"] = int(os.getenv("VMTEST_MAX_WORKERS", cfg["max_parallel"]))
    settings.update(job_id=os.getenv("VMTEST_JOB_ID"), workers=0, external_vms=busy, iso_sha256=expected)
    baseline = None
    if cache := os.getenv("VMTEST_SNAPSHOT_CACHE"):
        baseline = golden_snapshot(Path(cache), image, expected, cfg, catalog()["reactos_commit"])
        settings.update(snapshot_policy="golden", baseline_sha256=baseline["sha256"],
                        baseline_reused=baseline["reused"])
        print("Golden snapshot", "reused" if baseline["reused"] else "created", baseline["sha256"], flush=True)
    else:
        settings["snapshot_policy"] = "worker"
    (report.directory / "workers.json").write_text(json.dumps(settings, indent=2), encoding="utf-8")
    print(f"Starting {limit} ReactOS test workers ({busy} other guests, limit {cfg['max_parallel']})", flush=True)

    live = report.live
    machine = guest_description(cfg)

    ready, stop, lock = Event(), Event(), Lock()
    cfg["pool_events"] = (ready, stop)

    def record(index, error=None):
        with lock:
            if error:
                settings.setdefault("unavailable", {})[index] = str(error)
            else:
                settings["workers"] += 1
                ready.set()
            path = report.directory / "workers.json"
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(settings, indent=2), encoding="utf-8")
            tmp.replace(path)

    @contextmanager
    def start(index):
        with dispatch_guest(image, report.directory / f"guest-{index:02}", expected, cfg, baseline) as vm:
            record(index)
            yield vm

    def execute(vm, item):
        stream, digest = vm
        row = report.cases[item]
        row["worker"] = stream.root.name
        exe, name = item.obj.rostest.split(":")
        case = dict(row=row, case_id=numbers[item.obj.rostest], command=f"{exe} {name}")
        live.start(row, stream.root.name, machine)
        worker_event(stream.root, "case_start", **case)
        outcome = "failed"
        started = time.monotonic()
        try:
            run_case((stream, digest, stream.root, numbers), report.receiver_for(item),
                     report.evidence_dir(item), exe, name, row)
            outcome = "passed"
        except pytest.skip.Exception:
            outcome = "skipped"
            raise
        finally:
            row["worker_duration_s"] = time.monotonic() - started
            live.finish(row, outcome)
            worker_event(stream.root, "case_end", outcome=outcome, **case)

    def failed(index, exc):
        print(f"Guest {index} unavailable: {exc}", flush=True)
        record(index, exc)

    with parallel_cases(items, limit, start, execute, failed, stop) as tasks:
        yield tasks


def run_case(guest, native_case, evidence, exe, name, row=None):
    stream, digest, root, numbers = guest
    number = numbers[f"{exe}:{name}"]
    flag = "--list-all" if exe == "kmtest.exe" else "--list"
    controlled = isinstance(stream, Dispatch)
    if controlled:
        stream.console_label = f"{root.name} {exe}:{name}"
        try:
            with com2_step(evidence, "dispatch"):
                stream.start(number, f"{exe}:{name}")
        except Exception:
            write_case_debug(evidence, stream.boot_debug, b"", row)
            raise
    offset = stream.offset if controlled else 0
    print(exe, flag, flush=True)
    listing = evidence / "list"
    skipped = None
    try:
        with com2_step(evidence, "list"):
            status = capture_case(stream, number - 1, listing)
        names = (listing / "stdout.log").read_bytes().splitlines()
        print(exe, name, flush=True)
        target = "reactos-amd64" if stream.cfg.get("arch") == "amd64" else "reactos"
        native_case(stream, case_id=number, target=target, name=name,
                    build="ISO SHA-256 " + digest, command=f"{exe} {name}")
    except pytest.skip.Exception as exc:
        # A zero-check result still needs the expected listing and COM1 markers.
        skipped = exc
    finally:
        deadline = time.monotonic() + stream.cfg["debug_timeout_s"]
        while True:
            with (root / "boot.log").open("rb") as log:
                log.seek(offset)
                data = log.read()
            debug = case_debug(data, number)
            if debug is not None:
                break
            if time.monotonic() >= deadline:
                break
            time.sleep(stream.cfg["debug_poll_s"])
        if controlled:
            boot = stream.boot_debug
        else:
            # A fixed CD can already have run later commands when COM2 is read.
            first = re.search(rb"VMTEST-BEGIN \d+\r?\n", data)
            boot = data[:first.start()] if first else data
        body = debug if debug is not None else case_debug(data, number, partial=True)
        if body is None and controlled and b"VMTEST-BEGIN" not in data:
            body = data  # Dispatch offsets also isolate failures before the first marker.
        write_case_debug(evidence, boot, body or b"", row)
    assert status == 0 and name.encode() in [line.strip() for line in names], f"{name} missing from {flag}"
    assert debug is not None, "Missing COM1 test boundary"
    if skipped is not None:
        raise skipped


def case_method(exe, entry):
    name = entry.removeprefix("-")

    def test(self, request, rostests_guest, native_case, case_evidence):
        if isinstance(rostests_guest, dict):
            rostests_guest[request.node].result()
            return
        report = request.config.pluginmanager.get_plugin("vmtest-results")
        run_case(rostests_guest, native_case, case_evidence, exe, name, report.cases[request.node])

    test.rostest = f"{exe}:{name}"
    if entry.startswith("-"):
        return pytest.mark.skip(reason="Hidden kernel test, excluded from automatic execution")(test)
    return test


for exe, entries in catalog()["suites"].items():
    suite = suite_id(exe)
    methods = {"test_" + entry.removeprefix("-"): case_method(exe, entry) for entry in entries}
    globals()[suite] = type(suite, (), methods)
