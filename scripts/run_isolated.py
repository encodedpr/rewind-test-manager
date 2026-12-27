"""Run isolated i386 ReactOS tests and host checks on a Linux worker."""

import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

from run_all import finish, global_progress, pytest_run, read
from pack_rostests import sha256
from vmtest.config import REPO_ROOT, native_settings
from vmtest.rostests import catalog, plan, visible_cases


def verify(image, settings):
    cases, digest, dispatch = plan(image, settings)
    registry = catalog()
    if not dispatch or cases != visible_cases(registry):
        raise ValueError("Expected an all-visible dispatch CD")
    commit = registry["reactos_commit"]
    if (registry["arch"] != "i386" or not re.fullmatch("[a-f0-9]{40}", commit)
            or read(image.with_name("build.json"))["reactos_commit"] != commit):
        raise ValueError("Catalog and CD must share an i386 revision")
    if image.suffix != ".iso" or not image.stat().st_size or sha256(image) != digest:
        raise ValueError("CD does not match its manifest")
    return dict(reactos_commit=commit, native_cases=len(cases), iso_sha256=digest)


def check_disk(path):
    fs = subprocess.check_output(["findmnt", "-n", "-o", "FSTYPE", "-T", path], text=True).strip()
    if not fs or fs in ("tmpfs", "ramfs", "devtmpfs") or not os.access(path, os.W_OK):
        raise ValueError(f"Expected a writable disk-backed directory: {path}")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("iso", type=Path)
    parser.add_argument("--revision", help="Require this exact ReactOS commit")
    parser.add_argument("--catalog", type=Path, default=os.getenv("VMTEST_ROSTESTS_CATALOG"),
                        help="Default: VMTEST_ROSTESTS_CATALOG or adjacent catalog.json")
    parser.add_argument("--workers", type=int, choices=range(1, 5), default=4)
    parser.add_argument("--accel", choices=("tcg", "kvm"), default="tcg")
    parser.add_argument("--preflight", action="store_true", help="Validate without starting any guests")
    args = parser.parse_args(argv)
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
    qemu, img = shutil.which("qemu-system-i386"), shutil.which("qemu-img")
    if not qemu or not img:
        parser.error("Both qemu-system-i386 and qemu-img must be on PATH")
    if args.accel == "kvm" and not os.access("/dev/kvm", os.R_OK | os.W_OK):
        parser.error("KVM was requested but /dev/kvm is unavailable")
    os.chdir(REPO_ROOT)
    work = Path(tempfile.mkdtemp(prefix="isolated-", dir=results))
    settings = work / "native.toml"
    settings.write_text(f"""[rostests]
native_dirs = []
max_parallel = {args.workers}
accel = "{args.accel}"
qemu = {json.dumps(qemu)}
qemu_img = {json.dumps(img)}
vboxmanage = ""
screenshot_on_failure = false
""", encoding="utf8")
    job = os.environ.get("VMTEST_JOB_ID")
    if job and not re.fullmatch("[0-9a-f]{64}", job):
        parser.error("Invalid job ID")
    for key in list(os.environ):
        if key.startswith(("VMTEST_", "PYTEST_")):
            del os.environ[key]
    os.environ.update(HOME=str(results), TMPDIR=str(tmp), TMP=str(tmp), TEMP=str(tmp),
                      PYTHONIOENCODING="utf8", PYTEST_DISABLE_PLUGIN_AUTOLOAD="1",
                      VMTEST_TARGETS=str(work / "no-targets.toml"),
                      VMTEST_ROSTESTS_CONFIG=str(settings), VMTEST_ROSTESTS_CATALOG=str(registry))
    state = verify(image, native_settings())
    if args.revision and state["reactos_commit"] != args.revision:
        raise ValueError("CD revision does not match the requested push")
    state.update(coverage="incomplete", unavailable=["private desktops", "installer VMs", "router lab"],
                 accel=args.accel, max_workers=args.workers, catalog_sha256=sha256(registry))
    (work / "stage.json").write_text(json.dumps(state, indent=2), encoding="utf8")
    print("Batch:", work, json.dumps(state), flush=True)
    if args.preflight:
        return 0
    with global_progress(work) as output:
        native = pytest_run(work, "native", ["tests/test_rostests.py"], VMTEST_ROSTESTS_ISO=str(image),
                            VMTEST_JOB_ID=job or "")
        os.environ.pop("VMTEST_ROSTESTS_CATALOG")
        host = pytest_run(work, "host", ["tests", "--ignore=tests/test_rostests.py"])
        code = finish(output, [native, host])
        if job:
            (tmp / "reported").touch(exist_ok=False)
        return code


if __name__ == "__main__":
    sys.exit(main())
