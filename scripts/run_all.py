"""Stage the compiled test build and run the isolated ReactOS suites."""

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import tomllib
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import UTC
from pathlib import Path
from threading import Event, Thread

import pytest
from pack_rostests import pack, sha256
from prepare_desktop import prepare

from vmtest import job_control
from vmtest.config import REPO_ROOT, iso_available, native_settings, results_dir
from vmtest.rostests import generate, plan, visible_cases


def read(path):
    return json.loads(path.read_text(encoding="utf8"))


def verified_snapshot(folder, digest):
    try:
        proof = read(folder / "isolation.json")
        if (
            proof["iso_sha256"] == digest
            and proof["marker_created"] is True
            and proof["marker_absent_after_restore"] is True
            and read(folder / "guest/media.json")["disk_filesystem"] == "FAT32"
            and (folder / "guest/snapshot-boot.log").is_file()
            and proof["sha256"] == sha256(folder / "guest/scratch.qcow2")
        ):
            return proof["sha256"]
    except (KeyError, TypeError, OSError, ValueError):
        pass
    return None


def partitions(nodes, count):
    return [nodes[i::count] for i in range(min(count, len(nodes)))]


def snapshot_key(digest, installed, cfg):
    hardware = {k: cfg[k] for k in ("cpu", "cpus", "memory_mb", "vga", "accel", "snapshot", "qemu")}
    hardware["qemu_sha256"] = sha256(Path(cfg["qemu"]))
    hardware["disk_filesystem"] = "FAT32"
    if not installed:
        hardware["scratch_mib"] = cfg["scratch_mib"]
    data = json.dumps([digest, installed, hardware], sort_keys=True)
    return hashlib.sha256(data.encode()).hexdigest()


def desktop_profile(image, profile, cache, dest, cfg):
    template = profile.read_text(encoding="utf8")
    data = tomllib.loads(template)
    if "baseline" in data["desktop"]:
        raise ValueError(f"Use a preparation profile without [desktop.baseline]: {profile}")
    installed = data.get("installed")
    if installed and (
        installed["target"] != "reactos" or sha256(Path(installed["base"])) != installed["sha256"].lower()
    ):
        raise ValueError("Expected the verified ReactOS base disk")
    manifest = read(image.with_name("build.json"))
    digest = manifest["sha256"][image.name]
    key = snapshot_key(digest, installed, cfg)
    pointer = cache / (key + ".ready")
    checksum = None
    if pointer.is_file():
        folder = Path(pointer.read_text(encoding="utf8"))
        checksum = verified_snapshot(folder, digest)
    if not checksum:
        folder = Path(tempfile.mkdtemp(dir=cache, prefix="snapshot-")) / "ready"
        os.environ["VMTEST_AHK_CONFIG"] = str(profile)
        prepare(image, folder)
        checksum = verified_snapshot(folder, digest)
        if not checksum:
            raise ValueError("Desktop isolation or digest verification failed")
        (folder / "guest/scratch.qcow2").chmod(0o444)
    guest = folder / "guest"
    media = read(guest / "media.json")
    if media["sha256"] != digest or media["reactos_commit"] != manifest["reactos_commit"]:
        raise ValueError("Installed OS and desktop CD revisions differ")
    if not pointer.exists() or pointer.read_text(encoding="utf8") != str(folder):
        pointer.write_text(str(folder), encoding="utf8")
    print("Verified desktop", guest, flush=True)
    dest.write_text(
        template + f'\n[desktop.baseline]\ndirectory={json.dumps(str(guest))}\nsha256="{checksum}"\n',
        encoding="utf8",
    )


def target_profile(lab, target):
    profile = lab.get("target", {}).get(target, {})
    if target != "reactos" and not profile:
        raise ValueError(f"Configure [target.{target}] in the lab file")
    options = {**lab, **profile, "selected": target}
    if target != "reactos":
        # A missing target-specific CD must never inherit another OS image.
        for key in ("iso", "catalog", "desktop_iso"):
            if key not in profile:
                options.pop(key, None)
    if target == "ros-amd64":
        options["arch"] = "amd64"
        if "qemu" not in profile:
            options.pop("qemu", None)
    elif target == "w2k3":
        options["arch"] = "i386"
    return options


def stage(lab, work, cfg):
    """Resolve targets and package the selected build before starting any workers."""
    if lab.get("selected") == "w2k3":
        image = Path(lab["desktop_iso"]).resolve(strict=True)
        profile = Path(lab["installed"]).resolve(strict=True)
        data = tomllib.loads(profile.read_text(encoding="utf8"))
        disk = data["installed"]
        if disk["target"] != "ws2003" or sha256(Path(disk["base"])) != disk["sha256"].lower():
            raise ValueError("Expected the verified Server 2003 disk")
        baseline = data["desktop"]["baseline"]
        guest = Path(baseline["directory"])
        digest = read(image.with_name("build.json"))["sha256"][image.name]
        proof = read(guest.parent / "isolation.json")
        if (
            proof["iso_sha256"] != digest
            or sha256(image) != digest
            or not proof["marker_created"]
            or not proof["marker_absent_after_restore"]
            or proof["sha256"] != baseline["sha256"]
            or sha256(guest / "scratch.qcow2") != proof["sha256"]
        ):
            raise ValueError("Server 2003 baseline identity or isolation mismatch")
        (work / "installed.toml").write_bytes(profile.read_bytes())
        state = {"target": "ws2003", "desktop": str(image), "arch": "i386"}
        (work / "stage.json").write_text(json.dumps(state, indent=2), encoding="utf8")
        return state
    cache = Path(lab["cache"]).resolve()
    preparing = lab.get("stage_only")
    if preparing or not lab.get("catalog"):
        catalog = work / "catalog.json"
        catalog.write_text(json.dumps(generate(Path(lab["tests"]).resolve()), indent=2), encoding="utf8")
    else:
        catalog = Path(lab["catalog"]).resolve(strict=True)
    os.environ["VMTEST_ROSTESTS_CATALOG"] = str(catalog)
    if preparing:
        stock = Path(lab["stock"]).resolve()
        native = pack(stock, Path(lab["tests"]).resolve(), cache, all_visible=True, reuse=True)
    else:
        native = Path(lab["iso"]).resolve(strict=True)
    cases, expected, dispatch = plan(native, cfg)
    if not preparing and sha256(native) != expected:
        raise ValueError("Configured native CD does not match build.json")
    if not dispatch or cases != visible_cases():
        raise ValueError("Staging omitted registered native cases")
    state = {"arch": cfg["arch"], "native": str(native), "catalog": str(catalog), "native_cases": len(cases)}
    if cfg["arch"] == "i386" and lab.get("desktops", True):
        if preparing:
            desktop = pack(
                stock,
                stock,
                cache,
                ahk=True,
                reuse=True,
                apps=Path(lab["apps"]),
                media_dir=Path(lab["media"]),
            )
            state["desktop"] = str(desktop)
        elif iso_available(lab.get("desktop_iso")):
            desktop = Path(lab["desktop_iso"]).resolve()
            for name in ("installed", "live"):
                desktop_profile(desktop, Path(lab[name]).resolve(), cache, work / (name + ".toml"), cfg)
            state["desktop"] = str(desktop)
        else:
            print("Skipping Apps without a configured desktop_iso")
    (work / "stage.json").write_text(json.dumps(state, indent=2), encoding="utf8")
    return state


def pytest_run(work, name, nodes, **overrides):
    log = work / (name + ".log")
    print(f"Starting {name} · {log}", flush=True)
    with log.open("xb") as output:
        result = subprocess.run(
            [
                sys.executable,
                "-u",
                "-B",
                "-m",
                "pytest",
                "-v",
                "-s",
                "--tb=short",
                "-p",
                "no:cacheprovider",
                *nodes,
            ],
            check=False,  # A failing test still produces a valid report.
            env={**os.environ, **overrides},
            stdout=output,
            stderr=subprocess.STDOUT,
        )
    # Use the run announced by this specific pytest process, never the newest sibling.
    folder = None
    with log.open(encoding="utf8", errors="replace") as stream:
        for line in stream:
            if match := re.match(r"^Run summary: (.+?[/\\]summary\.html)  \(", line):
                folder = Path(match[1]).resolve().parent
    if not folder or folder.parent != results_dir(REPO_ROOT) or not (folder / "summary.json").is_file():
        raise RuntimeError(f"Missing report for {name} (pytest exit {result.returncode}), see {log}")
    print(f"Finished {name} · {folder}", flush=True)
    return folder


class DesktopSelection:
    def __init__(self, suites=None):
        self.suites = suites

    def pytest_collection_finish(self, session):
        from vmtest import applications

        self.installed, self.live = [], []
        for item in session.items:
            key, _ = item.obj.application_case
            if self.suites is not None and key not in self.suites:
                continue
            group = self.installed if "exe" in applications.CATALOG["suites"][key] else self.live
            group.append(item.nodeid)


def take_desktop_inputs():
    from vmtest.applications.apps_b import PRIVATE_INPUTS

    return {key: os.environ.pop(key) for key in PRIVATE_INPUTS.values() if key in os.environ}


def desktop_runs(work, state, workers, inputs):
    """Collect App cases once, then distribute whole tests over the desktop workers."""
    selection = DesktopSelection(state.get("app_suites"))
    status = pytest.main(
        ["--collect-only", "-qq", "-p", "no:cacheprovider", "tests/test_ahk.py"], plugins=[selection]
    )
    if status != pytest.ExitCode.OK:
        raise RuntimeError(f"Desktop collection failed (pytest exit {status})")
    if state.get("app_livecd"):
        # The dispatch LiveCD provides writable FAT32 folders for all App cases.
        selection.installed.extend(selection.live)
        selection.live.clear()
        if (wanted := state.get("app_nodes")) is not None:
            if (
                not isinstance(wanted, list)
                or not wanted
                or not all(isinstance(n, str) for n in wanted)
                or len(wanted) != len(set(wanted))
                or not set(wanted) <= set(selection.installed)
            ):
                raise ValueError("Unknown or duplicate Python App selection")
            selection.installed = wanted
    groups = partitions(selection.installed, workers)
    jobs = [(f"desktop-{i}", "installed", group) for i, group in enumerate(groups, 1)]
    if selection.live and state.get("target") != "ws2003":
        jobs.append(("live", "live", selection.live))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        results = [
            pool.submit(
                pytest_run,
                work,
                name,
                subset,
                VMTEST_WORKER=name,
                VMTEST_AHK_ISO=state["desktop"],
                VMTEST_AHK_CONFIG=str(work / (profile + ".toml")),
                **({"VMTEST_DESKTOP_WORK": str(Path(state["scratch"]) / name)} if "scratch" in state else {}),
                **inputs,
            )
            for name, profile, subset in jobs
        ]
    return [job.result() for job in results]


def host_paths():
    paths = ["tests", "--ignore=tests/test_rostests.py", "--ignore=tests/test_ahk.py"]
    if (REPO_ROOT / "checks").is_dir():
        paths.append("checks")
    return paths


def host_run(work):
    for key in ("VMTEST_ARCH", "VMTEST_ROSTESTS_CONFIG", "VMTEST_QEMU"):
        os.environ.pop(key, None)
    return pytest_run(work, "host", host_paths())


@contextmanager
def global_progress(work):
    """Keep the combined progress page current while independent pytest sessions run."""
    from vmtest.live import BatchProgress

    output = results_dir(REPO_ROOT) / ("run-global-" + work.name)
    output.mkdir(parents=True)
    batch = BatchProgress(output)
    batch.refresh()
    print("Global progress:", output / "progress.html", flush=True)
    stop = Event()

    def refresh():
        while not stop.wait(1):
            batch.refresh()

    watcher = Thread(target=refresh, daemon=True)
    watcher.start()
    previous = os.environ.get("VMTEST_BATCH")
    os.environ["VMTEST_BATCH"] = output.name
    try:
        yield output
    finally:
        if previous is None:
            os.environ.pop("VMTEST_BATCH", None)
        else:
            os.environ["VMTEST_BATCH"] = previous
        stop.set()
        watcher.join()
        complete = (output / "summary.json").is_file()
        batch.refresh(done=complete, stopped=not complete)


def amd64_blocked(policy, suites):
    """Explain missing coverage without adding synthetic tests to guest totals."""
    tests = policy or job_control.default_tests("ros-amd64")
    blocked = {}
    if job_control.app_suites(tests):
        blocked["Applications"] = "Desktop media and packages require i386."
    if job_control.lab_suites(tests):
        blocked["Live regressions"] = "Private lab probes and VM images require i386."
    if job_control.enabled(tests, "kmtest.exe") and "kmtest.exe" not in suites:
        blocked["kmtests"] = "This build did not supply kmtest and its driver."
    return blocked


def finish(output, runs, *, blocked=None):
    from merge_runs import collect, write_reports

    data = collect(output, runs)
    if blocked:
        data["blocked_modules"] = blocked
    write_reports(output, data)
    print("Global summary:", output / "summary.html", flush=True)
    return read(output / "summary.json")["exit_code"]


def replay_properties(item):
    """Read only the external suite's public reporting fields from this JUnit case."""
    from math import isfinite

    fields = {
        "rewind_module": "module",
        "rewind_suite": "suite",
        "rewind_status": "historical_status",
        "rewind_metrics": "metrics",
    }
    result = {}
    for prop in item.findall("properties/property"):
        key = fields.get(prop.get("name"))
        if not key:
            continue
        value = prop.get("value", "").strip()
        if key in result:
            raise ValueError(f"Duplicate replay property {key}")
        if key == "historical_status":
            if value not in ("passed", "failed", "unknown"):
                raise ValueError("Invalid historical status")
        elif key == "metrics":
            value = json.loads(value)
            if not isinstance(value, dict) or any(
                not re.fullmatch(r"[\w.%-]+", name)
                or type(n) not in (int, float)
                or (isinstance(n, float) and not isfinite(n))
                for name, n in value.items()
            ):
                raise ValueError("Expected named finite numeric replay metrics")
        elif not value or not value.isprintable() or "::" in value or "/" in value or "\\" in value:
            raise ValueError(f"Invalid replay {key} label")
        result[key] = value
    return result


def networking_suite(args, parser):
    """Explicit external lab runs have their own evidence and never enter build history."""
    import time
    from datetime import datetime
    from xml.etree import ElementTree

    from vmtest.report import RunSummary, write_reports

    cfg = tomllib.loads(args.config.read_text(encoding="utf8"))
    net = cfg.get("networking", {})
    base = args.config.resolve().parent
    live = args.networking_live
    key, tests = ("live_config", "vmtests") if live else ("replay", "tests")
    if not net.get("suite") or not net.get(key):
        parser.error(f"Configure [networking] suite and {key}")
    suite = (base / net["suite"]).resolve()
    private = (base / net[key]).resolve()
    if not (
        (suite / "pyproject.toml").is_file()
        and (suite / "routerqa").is_dir()
        and (suite / tests).is_dir()
        and (private.is_file() if live else private.is_dir())
    ):
        parser.error(f"Expected external {tests} and private {key}")
    if live and (args.router_source or args.router_base or args.router_changed):
        parser.error("Router selection requires --networking-replay")
    if live:
        net = {}  # Offline change selection never scopes live guest trials.
    source = args.router_source or (base / net["source"] if net.get("source") else None)
    ref = args.router_base or net.get("base")
    changed = args.router_changed or net.get("changed", [])
    if ref and not source:
        parser.error("--router-base requires a ReactOS source directory")
    if not isinstance(changed, list) or not all(isinstance(p, str) and p for p in changed):
        parser.error("Expected a list of changed paths")
    options = ["--router-replay=" + str(private)]
    if source:
        options.append("--router-source=" + str(source.resolve(strict=True)))
    if ref:
        options.append("--router-base=" + ref)
    options.extend("--router-changed=" + name for name in changed)
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.upper().startswith(("VMTEST_", "PYTEST_", "ROUTER_", "PYTHONPATH"))
    }
    env.update(PYTEST_DISABLE_PLUGIN_AUTOLOAD="1", ROUTER_QA_LIVE="0")
    results = (base / cfg.get("results", REPO_ROOT / "results")).resolve()
    if results.is_relative_to(private) or results.is_relative_to(suite):
        parser.error("Keep reports outside the networking source and evidence directories")
    results.mkdir(exist_ok=True, parents=True)
    if live:
        folder = Path(tempfile.mkdtemp(dir=results, prefix="live-networking-"))
        output = folder / "evidence"
        output.mkdir(mode=0o700)
        env.update(ROUTER_QA_LIVE="1", ROUTER_QA_CONFIG=str(private), ROUTER_QA_OUTPUT=str(output))
        options = ["-k", args.live_filter] if args.live_filter else []
    else:
        options.extend(["--deselect=tests/test_live.py::test_live_services", "--ignore=tests/live"])
    started, clock = datetime.now(UTC), time.monotonic()
    with tempfile.TemporaryDirectory(dir=results) as tmp:
        xml = Path(tmp) / "cases.xml"
        cmd = [
            sys.executable,
            "-B",
            "-m",
            "pytest",
            "-q",
            "-p",
            "no:cacheprovider",
            "-c",
            "pyproject.toml",
            tests,
            "--tb=short",
            "--junitxml=" + str(xml),
            *options,
        ]
        status = subprocess.run(cmd, cwd=suite, env=env, check=False).returncode
        if status not in (0, 1, 5):
            return status
        cases = []
        for item in ElementTree.parse(xml).iter("testcase"):
            cls, name = item.attrib["classname"], item.attrib["name"]
            area = next((p[5:] for p in cls.split(".") if p.startswith("test_")), "other")
            label = {"live": "Live safeguards", "tcp": "TCP", "udp_bound": "UDP bound"}.get(
                area, area.replace("_", " ").title()
            )
            outcome = next(
                (
                    label
                    for tag, label in (("error", "error"), ("failure", "failed"), ("skipped", "skipped"))
                    if item.find(tag) is not None
                ),
                "passed",
            )
            row = {
                "id": len(cases) + 1,
                "nodeid": f"{cls}::{name}",
                "module": "Networking",
                "suite": label,
                "test": name,
                "target": "Live guest" if live else "Historical replay",
                "outcome": outcome,
                "duration_s": float(item.attrib["time"]),
            }
            row.update(replay_properties(item))
            if live:
                if "historical_status" in row:
                    raise ValueError("Historical status in live results")
                if (skip := item.find("skipped")) is not None:
                    row["reason"] = skip.get("message", "Skipped")
                for tag in ("failure", "error"):
                    if (problem := item.find(tag)) is not None:
                        row["reason"] = problem.get("message", tag)[:512]
            cases.append(row)
    data = RunSummary.summarize(cases, [], started, time.monotonic() - clock, status)
    if live:
        data.update(mode="live", replay=False)
        write_reports(folder, data)
        print("Live regressions:", folder / "summary.html")
        return status
    data.update(
        mode="replay",
        replay=True,
        notice="Historical replay and offline checks. No guest booted.",
        selection={
            "source_diff": bool(source),
            "base": (ref or "HEAD") if source else None,
            "changed_paths": len(changed),
        },
    )
    folder = Path(tempfile.mkdtemp(dir=results, prefix="replay-networking-"))
    write_reports(folder, data)
    print("Networking replay:", folder / "summary.html")
    return status


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path, help="Private lab TOML file")
    select = parser.add_mutually_exclusive_group()
    select.add_argument("--target", choices=("reactos", "ros-amd64", "w2k3"), default="reactos")
    select.add_argument("--profile", help="Use a named profile from settings/worker.json")
    select.add_argument(
        "--networking-replay", action="store_true", help="Run external networking tests offline only"
    )
    select.add_argument("--networking-live", action="store_true", help="Explicit private guest lab")
    parser.add_argument("--live-filter", help="pytest -k selection for --networking-live")
    parser.add_argument("--router-source", type=Path)
    parser.add_argument("--router-base")
    parser.add_argument("--router-changed", action="append", metavar="PATH")
    parser.add_argument("--deployment", type=Path, default=REPO_ROOT.parent)
    parser.add_argument("--stage-only", action="store_true")
    parser.add_argument(
        "--check-apps", action="store_true", help="Inventory local requirements without booting"
    )
    args = parser.parse_args()
    if args.live_filter and not args.networking_live:
        parser.error("--live-filter requires --networking-live")
    if args.networking_replay or args.networking_live:
        if args.stage_only or args.check_apps:
            parser.error("Networking suite runs separately from staging and App checks")
        return networking_suite(args, parser)
    if args.router_source or args.router_base or args.router_changed:
        parser.error("Router selection requires --networking-replay")
    profile = None
    if args.profile is not None:
        from vmtest import admin

        managed = admin.load(args.deployment)
        profile = managed["targets"].get(args.profile)
        if not profile or not profile["enabled"]:
            print("Skipping disabled or missing target profile")
            return 0
        args.target = profile["os"]
    config = tomllib.loads(args.config.read_text(encoding="utf8"))
    if args.target != "reactos" and not config.get("target", {}).get(args.target):
        print(f"Skipping {args.target} without a configured target")
        return 0
    lab = target_profile(config, args.target)
    test_policy = profile["tests"] if profile else None
    if test_policy and not job_control.app_suites(test_policy):
        lab["desktops"] = False
    os.chdir(REPO_ROOT)
    if args.check_apps:
        from vmtest.applications import requirements

        profiles = [
            tomllib.loads(Path(lab[k]).read_text(encoding="utf8")) if lab.get(k) else {}
            for k in ("installed", "live")
        ]
        data = requirements(Path(lab["apps"]), Path(lab["media"]), *profiles)
        report = Path(lab.get("app_report", Path(lab.get("results", "results")) / "app-requirements.json"))
        report.parent.mkdir(parents=True, exist_ok=True)
        report.write_text(json.dumps(data, indent=2), encoding="utf8")
        print(len(data["cases"]), "cases,", len(data["missing_packages"]), "missing packages", report)
        return 0
    policy = (profile or lab).get("snapshot_policy", "golden")
    if policy not in ("golden", "worker"):
        parser.error("snapshot_policy must be golden or worker")
    lab["stage_only"] = args.stage_only
    key = "desktop_iso" if args.target == "w2k3" else "iso"
    if not args.stage_only or args.target == "w2k3":
        if key == "iso" and key not in lab and lab.get("settings") and args.target == "reactos":
            settings = tomllib.loads(Path(lab["settings"]).read_text(encoding="utf8"))
            lab[key] = settings.get("rostests", {}).get("iso")
        if not iso_available(lab.get(key), REPO_ROOT):
            print(f"Skipping {args.target} without a readable configured {key}")
            return 0
    cache = Path(lab["cache"]).resolve()
    cache.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="batch-", dir=cache))
    print("Batch:", work, flush=True)
    inputs = take_desktop_inputs()
    for key in list(os.environ):
        if key.startswith("VMTEST_"):
            del os.environ[key]
    if "qemu" in lab:
        os.environ["VMTEST_QEMU"] = lab["qemu"]
    if "settings" in lab:
        os.environ["VMTEST_ROSTESTS_CONFIG"] = str(Path(lab["settings"]).resolve())
    if profile:
        values = {"max_parallel": managed["workers"]}
        if args.target != "w2k3":
            overrides = managed | profile
            values.update({k: overrides[k] for k in admin.NATIVE})
        if lab.get("settings"):
            values = tomllib.loads(Path(lab["settings"]).read_text(encoding="utf8"))["rostests"] | values
        path = work / "profile.toml"
        path.write_text(
            "[rostests]\n" + "".join(f"{k} = {json.dumps(v)}\n" for k, v in values.items()), encoding="utf8"
        )
        os.environ["VMTEST_ROSTESTS_CONFIG"] = str(path)
    if "arch" in lab:
        os.environ["VMTEST_ARCH"] = lab["arch"]
    if args.target != "w2k3" and ("stock" in lab or "source" in lab):
        source = lab.get("source") or Path(lab["stock"]).resolve().parent
        os.environ["VMTEST_REACTOS_SOURCE"] = str(Path(source).resolve())
    os.environ.update(
        VMTEST_RESULTS=str(Path(lab.get("results", "results")).resolve()),
        VMTEST_TARGETS=str(work / "no-targets.toml"),
        PYTEST_DISABLE_PLUGIN_AUTOLOAD="1",
        PYTEST_ADDOPTS="",
        PYTHONIOENCODING="utf8",
        PATH=os.pathsep.join([*lab.get("toolchain", []), os.environ["PATH"]]),
    )
    cfg = native_settings()
    # Compiler temporaries belong on the build volume. Nested pytest projects
    # need their own system temp root outside this repository.
    previous = {k: os.environ.get(k) for k in ("TMP", "TEMP", "TMPDIR")}
    os.environ.update({k: str(work) for k in previous})
    try:
        state = stage(lab, work, cfg)
        native_nodes = ["tests/test_rostests.py"]
        if cfg["arch"] == "amd64":
            state["blocked_modules"] = amd64_blocked(test_policy, read(Path(state["catalog"]))["suites"])
        if test_policy:
            state.update(tests=test_policy, app_suites=job_control.app_suites(test_policy))
            if args.target != "w2k3":
                visible = visible_cases(read(Path(state["catalog"])))
                native_nodes = job_control.native_nodes(test_policy, visible)
                state["selected_cases"] = len(native_nodes)
                # Suite selectors keep large Windows runs below the command-line limit.
                native_nodes = list(dict.fromkeys(n.rsplit("::", 1)[0] for n in native_nodes))
        if test_policy or "blocked_modules" in state:
            (work / "stage.json").write_text(json.dumps(state, indent=2), encoding="utf8")
    finally:
        for key, value in previous.items():
            if value is None:
                os.environ.pop(key)
            else:
                os.environ[key] = value
    os.environ.pop("VMTEST_AHK_CONFIG", None)
    os.environ.pop("VMTEST_ROSTESTS_CATALOG", None)
    if args.stage_only:
        for key in ("native", "catalog", "desktop"):
            if key in state:
                name = {"native": "iso", "desktop": "desktop_iso"}.get(key, key)
                print(f"{name} = {json.dumps(state[key])}")
        return 0
    if not native_nodes and "desktop" not in state:
        raise ValueError("No matching tests with available media")
    with global_progress(work) as output:
        if args.target == "w2k3":
            return finish(output, desktop_runs(work, state, cfg["max_parallel"], inputs))
        golden = (
            cache
            / "snapshots"
            / (args.profile or args.target)
            / cfg["arch"]
            / read(Path(state["catalog"]))["reactos_commit"]
        )
        runs = []
        if native_nodes:
            runs.append(
                pytest_run(
                    work,
                    "native",
                    native_nodes,
                    VMTEST_ROSTESTS_ISO=state["native"],
                    VMTEST_ROSTESTS_CATALOG=state["catalog"],
                    VMTEST_SNAPSHOT_CACHE=str(golden) if policy == "golden" else "",
                )
            )
        if "desktop" in state:
            runs.extend(desktop_runs(work, state, cfg["max_parallel"], inputs))
        return finish(output, [*runs, host_run(work)], blocked=state.get("blocked_modules"))


if __name__ == "__main__":
    sys.exit(main())
