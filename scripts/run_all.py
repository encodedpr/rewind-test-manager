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
from vmtest.config import REPO_ROOT, native_settings
from vmtest.rostests import generate, plan, visible_cases


def read(path):
    return json.loads(path.read_text(encoding="utf8"))


def verified_snapshot(folder, digest):
    try:
        proof = read(folder / "isolation.json")
        if (proof["iso_sha256"] == digest and proof["marker_created"] is True
                and proof["marker_absent_after_restore"] is True
                and read(folder / "guest/media.json")["disk_filesystem"] == "FAT32"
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


def stage(lab, work, cfg):
    stock, tests, cache = (Path(lab[k]).resolve() for k in ("stock", "tests", "cache"))
    catalog = work / "catalog.json"
    catalog.write_text(json.dumps(generate(tests), indent=2), encoding="utf8")
    os.environ["VMTEST_ROSTESTS_CATALOG"] = str(catalog)
    native = pack(stock, tests, cache, all_visible=True, reuse=True)
    cases, _, dispatch = plan(native, cfg)
    if not dispatch or cases != visible_cases():
        raise ValueError("Staging omitted registered native cases")
    desktop = pack(stock, stock, cache, ahk=True, reuse=True,
                   apps=Path(lab["apps"]), media_dir=Path(lab["media"]))
    for name in ("installed", "live"):
        desktop_profile(desktop, Path(lab[name]).resolve(), cache, work / (name + ".toml"), cfg)
    state = dict(native=str(native), desktop=str(desktop), catalog=str(catalog), native_cases=len(cases))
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
    if not folder or folder.parent != REPO_ROOT / "results" or not (folder / "summary.json").is_file():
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
    if selection.live:
        jobs.append(("live", "live", selection.live))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        results = [pool.submit(pytest_run, work, name, subset, VMTEST_WORKER=name,
                               VMTEST_AHK_ISO=state["desktop"], VMTEST_AHK_CONFIG=str(work / (profile + ".toml")),
                               **inputs)
                   for name, profile, subset in jobs]
    return [job.result() for job in results]


def host_run(work):
    return pytest_run(work, "host", ["tests", "--ignore=tests/test_rostests.py", "--ignore=tests/test_ahk.py"])


@contextmanager
def global_progress(work):
    from vmtest.live import BatchProgress
    output = REPO_ROOT / "results" / ("run-global-" + work.name)
    output.mkdir()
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
    parser.add_argument("--stage-only", action="store_true")
    args = parser.parse_args()
    lab = tomllib.loads(args.config.read_text(encoding="utf8"))
    os.chdir(REPO_ROOT)
    cache = Path(lab["cache"]).resolve()
    cache.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="batch-", dir=cache))
    print("Batch:", work, flush=True)
    inputs = take_desktop_inputs()
    for key in list(os.environ):
        if key.startswith("VMTEST_"):
            del os.environ[key]
    os.environ.update(VMTEST_ROSTESTS_CONFIG=str(Path(lab["settings"]).resolve()),
                      VMTEST_REACTOS_SOURCE=str(Path(lab["stock"]).resolve().parent),
                      VMTEST_QEMU=lab["qemu"], VMTEST_TARGETS=str(work / "no-targets.toml"),
                      PYTEST_DISABLE_PLUGIN_AUTOLOAD="1", PYTEST_ADDOPTS="", PYTHONIOENCODING="utf8",
                      PATH=os.pathsep.join([*lab["toolchain"], os.environ["PATH"]]))
    cfg = native_settings()
    # Compiler temporaries belong on the build volume. Nested pytest projects
    # need their own system temp root outside this repository.
    previous = {k: os.environ.get(k) for k in ("TMP", "TEMP", "TMPDIR")}
    os.environ.update({k: str(work) for k in previous})
    state = stage(lab, work, cfg)
    for key, value in previous.items():
        if value is None:
            os.environ.pop(key)
        else:
            os.environ[key] = value
    os.environ.pop("VMTEST_AHK_CONFIG", None)
    os.environ.pop("VMTEST_ROSTESTS_CATALOG", None)
    if args.stage_only:
        return 0
    with global_progress(work) as output:
        native = pytest_run(work, "native", ["tests/test_rostests.py"], VMTEST_ROSTESTS_ISO=state["native"],
                            VMTEST_ROSTESTS_CATALOG=state["catalog"])
        desktops = desktop_runs(work, state, cfg["max_parallel"], inputs)
        return finish(output, [native, *desktops, host_run(work)])


if __name__ == "__main__":
    sys.exit(main())
