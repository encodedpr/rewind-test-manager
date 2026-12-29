"""Run isolated ReactOS tests and host checks on a Linux worker."""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from pathlib import Path

from pack_rostests import sha256
from run_all import amd64_blocked, desktop_profile, desktop_runs, finish, global_progress, host_paths, pytest_run, read

from vmtest.config import REPO_ROOT, native_settings
from vmtest.job_control import (
    LAB_SUITES,
    app_suites,
    lab_suites,
    native_nodes,
    selected_nodes,
    validate_tests,
)
from vmtest.rostests import catalog, plan, visible_cases


def verify(image, settings):
    """Check the packed suite list, revision and digest against the active test catalog."""
    cases, digest, dispatch = plan(image, settings)
    registry = catalog()
    if not dispatch or cases != visible_cases(registry):
        raise ValueError("Expected an all-visible dispatch CD")
    commit = registry["reactos_commit"]
    if (
        not re.fullmatch("[a-f0-9]{40}", commit)
        or read(image.with_name("build.json"))["reactos_commit"] != commit
    ):
        raise ValueError("Catalog and CD must share a revision")
    if image.suffix != ".iso" or not image.stat().st_size or sha256(image) != digest:
        raise ValueError("CD does not match its manifest")
    return {
        "arch": registry["arch"],
        "reactos_commit": commit,
        "native_cases": len(cases),
        "iso_sha256": digest,
    }


def check_disk(path):
    fs = subprocess.check_output(["findmnt", "-n", "-o", "FSTYPE", "-T", path], text=True).strip()
    if not fs or fs in ("tmpfs", "ramfs", "devtmpfs") or not os.access(path, os.W_OK):
        raise ValueError(f"Expected a writable disk-backed directory: {path}")


def failed_nodes(report, commit, arch):
    """Restrict replay to native failures for this revision and architecture."""
    target = "reactos-amd64" if arch == "amd64" else "reactos"
    nodes = []
    for row in read(report)["cases"]:
        if row["outcome"] != "failed" or not row.get("native_selected"):
            continue
        node = row["nodeid"]
        if (
            row.get("target") != target
            or row.get("reactos_commit") != commit
            or not re.fullmatch(r"tests/test_rostests\.py::\w+::test_\w+", node)
        ):
            raise ValueError(f"Unexpected failed test or revision in {report}")
        nodes.append(node)
    if not nodes or len(set(nodes)) != len(nodes):
        raise ValueError("Expected distinct failed native tests")
    return nodes


def run_apps(image, tmp, cache, workers, job, profile=None, selected=None, suites=None):
    if profile is None:
        profile = tmp / "live.toml"
        profile.write_text("[desktop]\n", encoding="utf8")
    config = tomllib.loads(profile.read_text(encoding="utf8"))
    if set(config) - {"desktop", "suite"} or "baseline" in config.get("desktop", {}):
        raise ValueError("Use only desktop and suite options for the App LiveCD")
    app_cache = (cache or tmp) / "apps"
    app_cache.mkdir(exist_ok=True)
    try:
        desktop_profile(image, profile, app_cache, tmp / "installed.toml", native_settings())
    finally:
        os.environ.pop("VMTEST_AHK_CONFIG", None)
    state = {
        "desktop": str(image),
        "app_livecd": True,
        "scratch": str(tmp),
        "app_nodes": selected,
        "app_suites": suites,
    }
    return desktop_runs(tmp, state, workers, {"VMTEST_JOB_ID": job or ""})


def lab_plan(suites):
    """Collect without booting guests so the scheduler knows each workload's VM count."""
    import pytest

    from vmtest.lab import workloads

    class Selection:
        def pytest_collection_finish(self, session):
            self.groups = workloads(
                item for item in session.items if "lab/" + item.path.stem.removeprefix("test_") in suites
            )

    selection = Selection()
    status = pytest.main(
        ["--collect-only", "-qq", "-c", "/lab/suite/pyproject.toml", "/lab/suite/vmtests"],
        plugins=[selection],
    )
    if status or not selection.groups:
        raise RuntimeError(f"Lab collection failed or empty (pytest exit {status})")
    return selection.groups


def schedule_lab(groups, workers, execute):
    """Reserve a whole topology before scheduling it. Backfill with smaller boots."""
    free = set(range(1, workers + 1))
    pending = list(enumerate(groups, 1))
    active, results = {}, {}
    with ThreadPoolExecutor(max_workers=workers) as pool:
        while pending or active:
            for number, (size, nodes) in pending.copy():
                # Oversized topologies still need a pytest report for their prerequisite skips.
                slots = size if size <= workers else 1
                if slots > len(free):
                    continue
                assigned = sorted(free)[:slots]
                free.difference_update(assigned)
                pending.remove((number, (size, nodes)))
                future = pool.submit(execute, f"lab-{assigned[0]:02d}-{number:03d}", nodes)
                active[future] = number, assigned
            done, _ = wait(active, return_when=FIRST_COMPLETED)
            for future in done:
                number, assigned = active.pop(future)
                free.update(assigned)
                results[number] = future.result()
    return [results[n] for n in sorted(results)]


def retry_lab(groups, report, revision):
    """Only dispatch node IDs from current collection, never argv from a report."""
    if report.get("replay") or report.get("mode") == "replay":
        raise ValueError("Cannot retry historical observations")
    wanted = set()
    for case in report["cases"]:
        if case.get("snapshot_kind") != "lab" or case["outcome"] not in ("failed", "error"):
            continue
        node = case["nodeid"]
        if case.get("reactos_commit") != revision or node in wanted:
            raise ValueError("Mismatched or duplicate live regression")
        wanted.add(node)
    selected = [(size, [node for node in nodes if node in wanted]) for size, nodes in groups]
    if not wanted or {n for _, nodes in selected for n in nodes} != wanted:
        raise ValueError("No live failures or unavailable tests in this selection")
    return [(size, nodes) for size, nodes in selected if nodes]


def run_lab(work, tmp, build, revision, suites, job, workers, failed_from=None):
    """One private media directory and pytest process per independent boot."""
    values = {
        "build": build,
        "workspace": "/lab/inputs",
        "gcc": shutil.which("i686-w64-mingw32-gcc"),
        "qemu": shutil.which("qemu-system-i386"),
    }
    if not all(values.values()):
        raise RuntimeError("Live lab requires i386 QEMU and MinGW")

    def execute(name, chosen):
        with tempfile.TemporaryDirectory(prefix="vmtests-", dir=tmp) as scratch:
            config = Path(scratch) / "live.toml"
            config.write_text(
                "[lab]\n" + "".join(f"{k}={json.dumps(v)}\n" for k, v in values.items()), encoding="utf8"
            )
            nodes = [
                "-p",
                "vmtest.lab",
                "-c",
                "/lab/suite/pyproject.toml",
                *("/lab/suite/" + node for node in chosen),
            ]
            return pytest_run(
                work,
                name,
                nodes,
                PYTHONPATH="/ci/src:/ci/scripts:/lab/suite",
                VMTEST_WORKER=name.rsplit("-", 1)[0],
                ROUTER_QA_LIVE="1",
                ROUTER_QA_CONFIG=str(config),
                ROUTER_QA_OUTPUT=scratch,
                VMTEST_SLOT_SOCKET="/lab-slots",
                VMTEST_LAB_BUILD=build,
                VMTEST_JOB_ID=job or "",
                VMTEST_LAB_REVISION=revision,
                VMTEST_LAB_SUITES=json.dumps(suites),
                VMTEST_MAX_WORKERS=str(workers),
            )

    groups = lab_plan(suites)
    if failed_from is not None:
        groups = retry_lab(groups, read(failed_from), revision)
    return schedule_lab(groups, workers, execute)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("iso", type=Path)
    selection = parser.add_mutually_exclusive_group()
    selection.add_argument(
        "--failed-from", type=Path, help="Retry only native failures from this summary.json"
    )
    selection.add_argument("--selection", type=Path, help="JSON array of exact native pytest node IDs")
    parser.add_argument("--test-policy", type=Path, help="Target module defaults and suite exceptions")
    parser.add_argument("--app-settings", type=Path, help="Private desktop and suite options")
    parser.add_argument("--app-selection", type=Path, help="Exact Python App node IDs")
    parser.add_argument("--apps-iso", type=Path, help="Run the matching i386 desktop CD after native tests")
    selection.add_argument("--apps-only", action="store_true", help="Use the positional ISO as an App CD")
    parser.add_argument("--snapshot-cache", type=Path, help="Private directory for this target and build")
    parser.add_argument("--revision", help="Require this exact ReactOS commit")
    parser.add_argument(
        "--catalog",
        type=Path,
        default=os.getenv("VMTEST_ROSTESTS_CATALOG"),
        help="Default: VMTEST_ROSTESTS_CATALOG or adjacent catalog.json",
    )
    parser.add_argument("--slot-socket", choices=["/vm-slots"])
    parser.add_argument("--workers", type=int, choices=range(1, 100), metavar="1..99", default=4)
    parser.add_argument("--max-workers", type=int, choices=range(1, 100), metavar="1..99")
    parser.add_argument("--accel", choices=("tcg", "kvm"), default="tcg")
    parser.add_argument("--preflight", action="store_true", help="Validate without starting any guests")
    args = parser.parse_args(argv)
    maximum = args.max_workers or args.workers
    if maximum < args.workers:
        parser.error("--workers exceeds --max-workers")
    previous = args.failed_from.resolve(strict=True) if args.failed_from else None
    image = args.iso.resolve(strict=True)
    adjacent = image.with_name("catalog.json")
    registry = (args.catalog or adjacent).resolve(strict=True)
    # Nested pytest projects must not discover this checkout's pytest configuration.
    if not os.getenv("TMPDIR"):
        parser.error("Set TMPDIR to a disk-backed directory outside the checkout")
    tmp = Path(os.environ["TMPDIR"]).resolve(strict=True)
    if tmp.is_relative_to(REPO_ROOT):
        parser.error("TMPDIR must be outside the checkout")
    results = REPO_ROOT / "results"
    results.mkdir(exist_ok=True)
    check_disk(tmp)
    check_disk(results)
    arch = read(registry).get("arch")
    if arch not in ("i386", "amd64"):
        parser.error("Unsupported catalog architecture")
    emulator = "qemu-system-x86_64" if arch == "amd64" else "qemu-system-i386"
    qemu, img = shutil.which(emulator), shutil.which("qemu-img")
    if not qemu or not img:
        parser.error(f"Both {emulator} and qemu-img must be on PATH")
    if args.accel == "kvm" and not os.access("/dev/kvm", os.R_OK | os.W_OK):
        parser.error("KVM was requested but /dev/kvm is unavailable")
    policy = (
        validate_tests(read(args.test_policy), "reactos" if arch == "i386" else "ros-amd64")
        if args.test_policy
        else None
    )
    profile_path = args.app_settings.resolve(strict=True) if args.app_settings else None
    app_nodes = read(args.app_selection) if args.app_selection else None
    if args.app_selection and not (args.apps_only or args.apps_iso):
        parser.error("App selection requires a desktop CD")
    cache = args.snapshot_cache.resolve() if args.snapshot_cache else None
    if cache:
        check_disk(cache)
    os.chdir(REPO_ROOT)
    work = Path(tempfile.mkdtemp(prefix="isolated-", dir=results))
    settings = work / "native.toml"
    job_profile = os.getenv("VMTEST_JOB_PROFILE")
    profile = Path(job_profile).read_text(encoding="ascii") if job_profile else "[rostests]"
    settings.write_text(
        f"""{profile}
arch = "{arch}"
native_dirs = []
max_parallel = {args.workers}
accel = "{args.accel}"
qemu = {json.dumps(qemu)}
qemu_img = {json.dumps(img)}
vboxmanage = ""
screenshot_on_failure = false
""",
        encoding="utf8",
    )
    lab_build = os.environ.get("VMTEST_LAB_BUILD")
    lab = (
        (lab_suites(policy) if policy else list(LAB_SUITES))
        if (
            lab_build
            and arch == "i386"
            and not previous
            and not args.selection
            and not args.apps_only
            and not args.app_selection
        )
        else []
    )
    job = os.environ.get("VMTEST_JOB_ID")
    if job and not re.fullmatch("[0-9a-f]{64}", job):
        parser.error("Invalid job ID")
    for key in list(os.environ):
        if key.startswith(("VMTEST_", "PYTEST_", "ROUTER_")):
            del os.environ[key]
    if args.slot_socket:
        os.environ["VMTEST_SLOT_SOCKET"] = args.slot_socket
    os.environ.update(
        HOME=str(results),
        TMPDIR=str(tmp),
        TMP=str(tmp),
        TEMP=str(tmp),
        PYTHONIOENCODING="utf8",
        PYTEST_DISABLE_PLUGIN_AUTOLOAD="1",
        VMTEST_TARGETS=str(work / "no-targets.toml"),
        VMTEST_ROSTESTS_CONFIG=str(settings),
        VMTEST_ROSTESTS_CATALOG=str(registry),
    )
    desktop = image if args.apps_only else args.apps_iso
    if desktop:
        desktop = desktop.resolve(strict=True)
        manifest = read(desktop.with_name("build.json"))
        if (
            arch != "i386"
            or manifest["arch"] != arch
            or "assets" not in manifest
            or manifest["reactos_commit"] != read(registry)["reactos_commit"]
            or not re.fullmatch("[0-9a-f]{40}", manifest["reactos_commit"])
            or sha256(desktop) != manifest["sha256"][desktop.name]
        ):
            raise ValueError("Desktop CD must match the i386 test revision and digest")
    state = (
        {"arch": arch, "reactos_commit": manifest["reactos_commit"], "native_cases": 0}
        if args.apps_only
        else verify(image, native_settings())
    )
    if desktop:
        state["apps_sha256"] = manifest["sha256"][desktop.name]
    if args.revision and state["reactos_commit"] != args.revision:
        raise ValueError("CD revision does not match the requested push")
    state.update(
        coverage="incomplete",
        unavailable=["private desktops", "installer VMs", "router lab"],
        accel=args.accel,
        max_workers=maximum,
        workers=args.workers,
        catalog_sha256=sha256(registry),
    )
    if lab:
        state["unavailable"].remove("router lab")
        state["lab_suites"] = lab
    if desktop:
        state["unavailable"].remove("private desktops")
        state["app_desktop"] = "ReactOS LiveCD"
    state["snapshot_policy"] = "golden" if cache else "worker"
    nodes = ["tests/test_rostests.py"]
    if previous:
        nodes = failed_nodes(previous, state["reactos_commit"], arch)
        state.update(failed_from=previous.parent.name, selected_cases=len(nodes))
    elif args.selection:
        nodes = selected_nodes(read(args.selection), visible_cases())
        state.update(selected_cases=len(nodes))
    suites = None
    if policy:
        state["tests"] = policy
        suites = app_suites(policy)
        if desktop and not suites:
            raise ValueError("App suites locked for this target")
        if not args.apps_only:
            visible = visible_cases()
            allowed = native_nodes(policy, visible)
            if previous or args.selection:
                if not set(nodes).issubset(allowed):
                    raise ValueError("Selection includes locked tests")
            elif len(allowed) != len(visible) or not allowed:
                nodes = allowed
                state["selected_cases"] = len(nodes)
            if not nodes and not desktop and not lab:
                raise ValueError("No matching suites in this build")
    if arch == "amd64" and not previous and not args.selection:
        state["blocked_modules"] = amd64_blocked(policy, read(registry)["suites"])
    (work / "stage.json").write_text(json.dumps(state, indent=2), encoding="utf8")
    print("Batch:", work, json.dumps(state), flush=True)
    if args.preflight:
        return 0
    with global_progress(work) as output:
        if job:
            (tmp / "batch").write_text(output.name, encoding="ascii")
        runs = []
        if not args.apps_only and nodes:
            runs.append(
                pytest_run(
                    work,
                    "native",
                    nodes,
                    VMTEST_ROSTESTS_ISO=str(image),
                    VMTEST_JOB_ID=job or "",
                    VMTEST_MAX_WORKERS=str(maximum),
                    VMTEST_SNAPSHOT_CACHE=str(cache) if cache else "",
                )
            )
        if desktop:
            runs.extend(run_apps(desktop, tmp, cache, args.workers, job, profile_path, app_nodes, suites))
            if job:
                (output / "app-job.json").write_text(
                    json.dumps({"job_id": job, "sha": state["reactos_commit"]})
                )
        if lab:
            runs.extend(run_lab(work, tmp, lab_build, state["reactos_commit"], lab, job, args.workers))
        os.environ.pop("VMTEST_SLOT_SOCKET", None)
        os.environ.pop("VMTEST_ROSTESTS_CATALOG")
        os.environ.pop("VMTEST_ROSTESTS_CONFIG")
        if not previous and not args.selection and not args.apps_only:
            runs.append(pytest_run(work, "host", host_paths()))
        code = finish(output, runs, blocked=state.get("blocked_modules"))
        if job:
            (tmp / "reported").touch(exist_ok=False)
        return code


if __name__ == "__main__":
    sys.exit(main())
