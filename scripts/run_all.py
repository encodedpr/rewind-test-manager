"""Stage the compiled test build and run the isolated ReactOS suites."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from threading import Event, Thread
import tomllib

import pytest

from pack_rostests import pack, sha256
from prepare_desktop import prepare
from vmtest.config import REPO_ROOT, native_settings, results_dir, iso_available
from vmtest.rostests import generate, plan, visible_cases


def read(path):
    return json.loads(path.read_text(encoding="utf8"))


def verified_snapshot(folder, digest):
    try:
        proof = read(folder / "isolation.json")
        if (proof["iso_sha256"] == digest and proof["marker_created"] is True
                and proof["marker_absent_after_restore"] is True
                and read(folder / "guest/media.json")["disk_filesystem"] == "FAT32"
                and (folder / "guest/snapshot-boot.log").is_file()
                and proof["sha256"] == sha256(folder / "guest/scratch.qcow2")):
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
    if installed and (installed["target"] != "reactos" or
                      sha256(Path(installed["base"])) != installed["sha256"].lower()):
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
    dest.write_text(template + f'\n[desktop.baseline]\ndirectory={json.dumps(str(guest))}\n'
                    f'sha256="{checksum}"\n', encoding="utf8")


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
        if (proof["iso_sha256"] != digest or sha256(image) != digest
                or not proof["marker_created"] or not proof["marker_absent_after_restore"]
                or proof["sha256"] != baseline["sha256"] or sha256(guest / "scratch.qcow2") != proof["sha256"]):
            raise ValueError("Server 2003 baseline identity or isolation mismatch")
        (work / "installed.toml").write_bytes(profile.read_bytes())
        state = dict(target="ws2003", desktop=str(image), arch="i386")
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
    state = dict(arch=cfg["arch"], native=str(native), catalog=str(catalog), native_cases=len(cases))
    if cfg["arch"] == "i386" and lab.get("desktops", True):
        if preparing:
            desktop = pack(stock, stock, cache, ahk=True, reuse=True,
                           apps=Path(lab["apps"]), media_dir=Path(lab["media"]))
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
        result = subprocess.run([sys.executable, "-u", "-B", "-m", "pytest", "-v", "-s",
                                 "--tb=short", "-p", "no:cacheprovider", *nodes],
                                env={**os.environ, **overrides}, stdout=output, stderr=subprocess.STDOUT)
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
    def pytest_collection_finish(self, session):
        from vmtest import applications
        self.installed, self.live = [], []
        for item in session.items:
            key, _ = item.obj.application_case
            group = self.installed if "exe" in applications.CATALOG["suites"][key] else self.live
            group.append(item.nodeid)


def take_desktop_inputs():
    from vmtest.applications.apps_b import PRIVATE_INPUTS
    return {key: os.environ.pop(key) for key in PRIVATE_INPUTS.values() if key in os.environ}


def desktop_runs(work, state, workers, inputs):
    selection = DesktopSelection()
    status = pytest.main(["--collect-only", "-qq", "-p", "no:cacheprovider", "tests/test_ahk.py"],
                         plugins=[selection])
    if status != pytest.ExitCode.OK:
        raise RuntimeError(f"Desktop collection failed (pytest exit {status})")
    groups = partitions(selection.installed, workers)
    jobs = [(f"desktop-{i}", "installed", group) for i, group in enumerate(groups, 1)]
    if selection.live and state.get("target") != "ws2003":
        jobs.append(("live", "live", selection.live))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        results = [pool.submit(pytest_run, work, name, subset, VMTEST_WORKER=name,
                               VMTEST_AHK_ISO=state["desktop"], VMTEST_AHK_CONFIG=str(work / (profile + ".toml")),
                               **inputs)
                   for name, profile, subset in jobs]
    return [job.result() for job in results]


def host_run(work):
    for key in ("VMTEST_ARCH", "VMTEST_ROSTESTS_CONFIG", "VMTEST_QEMU"):
        os.environ.pop(key, None)
    return pytest_run(work, "host", ["tests", "--ignore=tests/test_rostests.py", "--ignore=tests/test_ahk.py"])


@contextmanager
def global_progress(work):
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


def finish(output, runs):
    from merge_runs import collect, write_reports
    write_reports(output, collect(output, runs))
    print("Global summary:", output / "summary.html", flush=True)
    return read(output / "summary.json")["exit_code"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path, help="Private lab TOML file")
    select = parser.add_mutually_exclusive_group()
    select.add_argument("--target", choices=("reactos", "ros-amd64", "w2k3"), default="reactos")
    select.add_argument("--profile", help="Use a named profile from settings/worker.json")
    parser.add_argument("--deployment", type=Path, default=REPO_ROOT.parent)
    parser.add_argument("--stage-only", action="store_true")
    parser.add_argument("--check-apps", action="store_true", help="Inventory local requirements without booting")
    args = parser.parse_args()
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
    os.chdir(REPO_ROOT)
    if args.check_apps:
        from vmtest.applications import requirements
        profiles = [tomllib.loads(Path(lab[k]).read_text(encoding="utf8")) if lab.get(k) else {}
                    for k in ("installed", "live")]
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
        path.write_text("[rostests]\n" + "".join(f"{k} = {json.dumps(v)}\n" for k, v in values.items()), encoding="utf8")
        os.environ["VMTEST_ROSTESTS_CONFIG"] = str(path)
    if "arch" in lab:
        os.environ["VMTEST_ARCH"] = lab["arch"]
    if args.target != "w2k3" and ("stock" in lab or "source" in lab):
        source = lab.get("source") or Path(lab["stock"]).resolve().parent
        os.environ["VMTEST_REACTOS_SOURCE"] = str(Path(source).resolve())
    os.environ.update(VMTEST_RESULTS=str(Path(lab.get("results", "results")).resolve()),
                      VMTEST_TARGETS=str(work / "no-targets.toml"),
                      PYTEST_DISABLE_PLUGIN_AUTOLOAD="1", PYTEST_ADDOPTS="", PYTHONIOENCODING="utf8",
                      PATH=os.pathsep.join([*lab.get("toolchain", []), os.environ["PATH"]]))
    cfg = native_settings()
    # Compiler temporaries belong on the build volume. Nested pytest projects
    # need their own system temp root outside this repository.
    previous = {k: os.environ.get(k) for k in ("TMP", "TEMP", "TMPDIR")}
    os.environ.update({k: str(work) for k in previous})
    try:
        state = stage(lab, work, cfg)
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
    with global_progress(work) as output:
        if args.target == "w2k3":
            return finish(output, desktop_runs(work, state, cfg["max_parallel"], inputs))
        golden = cache / "snapshots" / (args.profile or args.target) / cfg["arch"] / read(Path(state["catalog"]))["reactos_commit"]
        native = pytest_run(work, "native", ["tests/test_rostests.py"], VMTEST_ROSTESTS_ISO=state["native"],
                            VMTEST_ROSTESTS_CATALOG=state["catalog"],
                            VMTEST_SNAPSHOT_CACHE=str(golden) if policy == "golden" else "")
        desktops = desktop_runs(work, state, cfg["max_parallel"], inputs) if "desktop" in state else []
        return finish(output, [native, *desktops, host_run(work)])


if __name__ == "__main__":
    sys.exit(main())
