"""Process signed push receipts sequentially from the deployment root."""

import hashlib
import hmac
import http.client
import json
import os
import re
import shutil
import signal
import subprocess
import time
from contextlib import nullcontext
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit

import delete_runs
from vmtest import admin, job_control
from vmtest.hv.slots import running_vms, slot_server
from vmtest.results_server import validate_repository


class Cancelled(Exception):
    pass


def execute(args, *, cancel, capacity=None, lab_socket=None, **options):
    """Only the child process group for this job can be stopped."""
    if cancel.exists():
        raise Cancelled
    gate = slot_server(*capacity) if capacity else nullcontext()
    lab_gate = slot_server(lab_socket, *capacity[1:], lab=True) if lab_socket else nullcontext()
    with gate, lab_gate, subprocess.Popen(args, start_new_session=True, **options) as process:
        while True:
            try:
                code = process.wait(timeout=1)
            except subprocess.TimeoutExpired:
                if not cancel.exists():
                    continue
                if process.poll() is None:
                    try:
                        os.killpg(process.pid, signal.SIGTERM)
                        process.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        os.killpg(process.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                raise Cancelled
            if code:
                raise subprocess.CalledProcessError(code, args)
            return


def stop_containers(job):
    ids = subprocess.check_output(
        ["docker", "ps", "-aq", "--filter", "label=vmtest.job=" + job], text=True, timeout=30
    ).split()
    if ids:
        subprocess.run(["docker", "rm", "-fv", *ids], check=True, timeout=90)


def build_root(arch="i386", workspace="build/jobs"):
    if arch not in ("i386", "amd64") or not re.fullmatch(admin.WORKSPACE, workspace):
        raise ValueError("Invalid architecture or workspace")
    return Path(workspace) / ("amd64" if arch == "amd64" else "")


def cleanup(marker):
    """Reclaim disposable job files described by the interrupted worker's marker."""
    job, sha, *extra = marker.read_text(encoding="ascii").split()
    if len(extra) > 2:
        raise ValueError("Invalid worker marker")
    build = build_root(*extra) / sha
    if not re.fullmatch("[a-f0-9]{64}", job) or not re.fullmatch("[a-f0-9]{40}", sha):
        raise ValueError("Invalid worker marker")
    stop_containers(job)
    batch = Path("tmp", job, "work/batch")
    if batch.resolve() == batch.absolute() and batch.is_file() and batch.stat().st_size < 128:
        name = batch.read_text(encoding="ascii", errors="replace")
        if re.fullmatch(r"run-global-isolated-[a-zA-Z0-9_-]+", name):
            folder = Path("ci/results", name)
            if (
                folder.is_dir()
                and folder.resolve() == folder.absolute()
                and not (folder / "summary.json").exists()
            ):
                stopped = folder / "progress.stopped"
                if not stopped.is_symlink():
                    stopped.touch(exist_ok=True)
    for path in (build / "cd", build / "output", Path("tmp", job)):
        if path.resolve() != path.absolute():
            raise ValueError("Refusing linked work directory")
        if path == build / "output":
            for image in path.glob("*.iso"):
                image.unlink()
        elif path.is_dir():
            shutil.rmtree(path)
    for trace in Path("ci/results").glob("run-*/guest-*/live.jsonl"):
        if trace.resolve() != trace.absolute():
            continue
        with trace.open("rb") as stream:
            first = stream.readline(4096)
        if not first.endswith(b"\n") or json.loads(first).get("job_id") != job:
            continue
        for name in ("scratch.qcow2", "frames.bin"):
            (trace.parent / name).unlink(missing_ok=True)
        for raw in trace.parent.glob("tmp*/scratch.raw"):
            if raw.resolve() == raw.absolute():
                raw.unlink()
    # A cancelled container may not have reached TemporaryDirectory.__exit__.
    for path in Path("snapshots").glob(f"*/*/{sha}/prepare-{job}-*"):
        if path.resolve() == path.absolute() and path.is_dir():
            shutil.rmtree(path)
    marker.unlink()


def freeze_runner(root, scratch):
    """Keep the same verified runner tree for all subprocesses and the final merge."""
    tree = scratch / "runner"
    tree.mkdir()
    manifest = (root / "status/installed.sha256").read_bytes()
    for line in manifest.decode("utf8").splitlines():
        digest, name = line.split("  ", 1)
        path = root / "ci" / name
        if (
            not path.resolve().is_relative_to(root / "ci")
            or path.resolve() != path
            or Path(name).anchor
            or Path(name).parts[0] == "results"
        ):
            raise ValueError("Invalid installed source path")
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() != digest:
            raise ValueError(f"Source changed during deployment: {name}")
        target = tree / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    (tree / "results").mkdir()
    (root / "status" / (scratch.name + ".source.sha256")).write_bytes(manifest)
    return tree


def notify(key, repository, sha, profile, stage, policy):
    """Send the configured completion event from the worker, outside the guest."""
    failed = "fail" in stage
    if policy == "off" or (policy == "failures" and not failed):
        return
    conn = None
    result = "Webhook delivery failed"
    try:
        # Only the worker can read the operator-provisioned destination and signing key.
        hook = json.loads(Path("web/notify.json").read_bytes())
        url = urlsplit(hook["url"])
        secret = hook["secret"].encode()
        if (
            url.scheme != "https"
            or not url.hostname
            or url.username is not None
            or url.fragment
            or len(secret) < 32
        ):
            raise ValueError("Invalid webhook configuration")
        body = json.dumps(
            {
                "event": "job.finished",
                "job": key,
                "repository": repository,
                "commit": sha,
                "profile": profile,
                "stage": stage,
                "failed": failed,
                "path": "/workers/" + key,
                "utc": datetime.now(UTC).isoformat(),
            },
            separators=(",", ":"),
        ).encode()
        signature = hmac.digest(secret, body, "sha256").hex()
        conn = http.client.HTTPSConnection(url.hostname, url.port, timeout=5)
        conn.request(
            "POST",
            (url.path or "/") + ("?" + url.query if url.query else ""),
            body,
            {"Content-Type": "application/json", "X-Rewind-Signature": "sha256=" + signature},
        )
        code = conn.getresponse().status
        result = ("Webhook delivered" if 200 <= code < 300 else "Webhook rejected") + f" (HTTP {code})"
    except (OSError, ValueError, KeyError, TypeError, AttributeError, http.client.HTTPException):
        pass
    finally:
        if conn:
            conn.close()
    try:
        Path("status", key + ".notify").write_text(result, encoding="utf8")
    except OSError:
        print("Could not record webhook status")


def publish_subjects(mirror, commits):
    """Read short subjects locally. Never invoke Git from a page request."""
    from vmtest.source_links import commit_subjects

    path = Path("status/subjects.json")
    if not (Path(mirror) / "HEAD").is_file() or Path(mirror).resolve() != Path(mirror).absolute():
        return
    try:
        subjects = json.loads(path.read_bytes()) if path.is_file() else {}
        new = commit_subjects(mirror, set(commits) - subjects.keys())
        if new:
            admin.write(path, json.dumps(subjects | new).encode())
    except (OSError, ValueError, subprocess.SubprocessError):
        pass  # A missing commit title must never block a test job.


def next_receipts(queue, manual):
    """Re-read priorities between jobs, even while draining an existing queue."""
    seen = set()
    while True:
        remaining = [
            p
            for folder in (queue, manual)
            for p in folder.glob("*.json")
            if p not in seen and not (queue.parent / "status" / (p.stem + ".txt")).exists()
        ]
        if not remaining:
            return
        receipt = job_control.ordered(queue, remaining)[0]
        seen.add(receipt)
        yield receipt


def main():
    root = Path.cwd()
    repository = validate_repository(os.getenv("VMTEST_REPOSITORY"))
    default_arch = os.getenv("VMTEST_ARCH", "i386")
    uid, gid = os.getuid(), os.getgid()
    if not uid or not gid:
        raise ValueError("Run the worker under an unprivileged account")
    # The systemd oneshot serializes jobs. Recover a killed worker before accepting another.
    marker = Path("status/active")
    if marker.exists():
        key = marker.read_text(encoding="ascii").split()[0]
        cleanup(marker)
        Path("status", key + ".txt").write_text("Interrupted - run failed", encoding="utf8")
    try:
        delete_runs.process(root, repository)
    except (OSError, ValueError, KeyError, TypeError) as error:
        print(f"Run deletion deferred: {type(error).__name__}", flush=True)
    manual = Path("status/manual")
    if admin.AUTH.exists() or admin.CONFIG.exists():
        admin.publish_runtime()
        publish_subjects(admin.load()["mirror"], [Path(b["path"]).name for b in admin.inventory()])
    for receipt in next_receipts(Path("queue"), manual):
        if receipt.is_symlink() or not receipt.is_file() or not re.fullmatch("[0-9a-f]{64}", receipt.stem):
            continue
        status = Path("status", receipt.stem + ".txt")
        if status.exists():
            continue

        def update(message, status=status):
            with status.with_suffix(".jsonl").open("a", encoding="utf8") as events:
                events.write(json.dumps({"stage": message, "utc": datetime.now(UTC).isoformat()}) + "\n")
            draft = status.with_suffix(".tmp")
            draft.write_text(message, encoding="utf-8")
            draft.replace(status)

        try:
            job = json.loads(receipt.read_text(encoding="utf-8"))
            sha = job["sha"]
            if job["repository"] != repository or not re.fullmatch("[0-9a-f]{40}", sha):
                raise ValueError
        except (ValueError, KeyError, TypeError):
            update("Invalid push")
            continue
        cancel = receipt.with_suffix(".cancel")
        if cancel.exists():
            update("Cancelled")
            continue
        cfg = admin.load() if admin.AUTH.exists() or admin.CONFIG.exists() else {}
        if cfg.get("push_target") == "":
            continue  # Still process cancellation markers while paused.
        selected = job.get("profile", cfg.get("push_target"))
        arch = default_arch
        if selected:
            target = cfg.get("targets", {}).get(selected)
            if not target or not target["enabled"] or target["os"] in job_control.WINDOWS:
                update("Target unavailable - run failed")
                continue
            arch = "amd64" if target["os"] == "ros-amd64" else "i386"
            if job.get("arch", arch) != arch:
                update("Target changed - run failed")
                continue
            cfg.update(target)
        apps_only = job.get("apps_only") is True
        policy = cfg.get("tests")
        if policy and job.get("tests"):
            try:
                policy = job_control.validate_tests(job["tests"], cfg["os"], policy)
            except ValueError:
                update("Test selection locked or unavailable - run failed")
                continue
        apps = bool(
            arch == "i386"
            and policy
            and receipt.parent != manual
            and (job.get("nodes") is None or job.get("app_nodes"))
            and job_control.app_suites(policy)
        )
        if (apps_only or job.get("app_nodes")) and not apps:
            update("Apps unavailable - run failed")
            continue
        workspace = cfg.get("workspace", "build/jobs")
        mirror = cfg.get("mirror", "reactos.git")
        builds = root / build_root(arch, workspace)
        limit = int(cfg.get("workers", os.getenv("VMTEST_WORKERS", "4")))
        if not 1 <= limit <= 99:
            raise ValueError("VMTEST_WORKERS must be between 1 and 99")
        if builds.resolve() != builds or (root / mirror).resolve() != root / mirror:
            raise ValueError("Refusing linked work directory")
        with Path("logs", receipt.stem + ".log").open("ab") as log:

            def run(*args, capacity=None, lab_socket=None, cancel=cancel):
                execute(
                    list(args),
                    cancel=cancel,
                    capacity=capacity,
                    lab_socket=lab_socket,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                )

            phase = "Preparation"
            key = receipt.stem
            admin.write(
                status.with_suffix(".profile.json"),
                json.dumps(
                    {
                        "profile": selected,
                        "arch": arch,
                        "tests": policy,
                        "apps": apps,
                        "snapshot_policy": cfg.get("snapshot_policy", "golden"),
                    }
                ).encode(),
            )
            with marker.open("x", encoding="ascii") as stream:
                stream.write(f"{key} {sha} {arch} {workspace}")
            try:
                scratch = root / "tmp" / key
                scratch.mkdir(mode=0o700)
                env = os.environ.copy()
                mounts = []
                if cfg:
                    profile = scratch / "native.toml"
                    profile.write_text(
                        "[rostests]\n" + "".join(f"{k} = {cfg[k]}\n" for k in admin.NATIVE), encoding="ascii"
                    )
                    env.update(
                        VMTEST_ARCH=arch,
                        VMTEST_BUILD_JOBS=str(cfg["build_jobs"] or cfg["build_cpus"]),
                        VMTEST_FAIL_LIMIT=str(cfg["fail_limit"]),
                        VMTEST_BUILD_CPUS=str(cfg["build_cpus"]),
                        VMTEST_BUILD_MEMORY=f"{cfg['build_memory']}g",
                        VMTEST_WORKSPACE=workspace,
                        VMTEST_MIRROR=mirror,
                        VMTEST_JOB_PROFILE=str(profile),
                    )
                    mounts = ["-v", f"{profile}:/native.toml:ro", "-e", "VMTEST_JOB_PROFILE=/native.toml"]
                selection = []
                if policy:
                    rules = scratch / "test-policy.json"
                    rules.write_text(json.dumps(policy), encoding="ascii")
                    mounts.extend(["-v", f"{rules}:/test-policy.json:ro"])
                    selection.extend(["--test-policy", "/test-policy.json"])
                if cfg.get("snapshot_policy", "golden") == "golden":
                    # The builder cannot write the private VM state. Mount only this build.
                    cache = root / "snapshots" / (selected or "default") / arch / sha
                    if cache.resolve() != cache:
                        raise OSError("Refusing linked snapshot directory")
                    cache.mkdir(mode=0o700, parents=True, exist_ok=True)
                    mounts.extend(["-v", f"{cache}:/golden"])
                    selection.extend(["--snapshot-cache", "/golden"])
                if job.get("nodes") is not None:
                    chosen = scratch / "selection.json"
                    chosen.write_text(json.dumps(job["nodes"]), encoding="ascii")
                    mounts.extend(["-v", f"{chosen}:/selection.json:ro"])
                    selection.extend(["--selection", "/selection.json"])
                if receipt.parent != manual:
                    phase = "Fetch"
                    update("Fetching")
                    run(
                        "git",
                        "-C",
                        mirror,
                        "fetch",
                        "--depth=1",
                        "--no-tags",
                        f"https://github.com/{repository}.git",
                        sha,
                    )
                    phase = "Build"
                    update(f"Building {arch}")
                    # Only the compiler/packaging phase belongs in the viewer.
                    with status.with_suffix(".build.log").open("xb") as output:
                        execute(
                            ["bash", "build/build.sh", sha, "full", key],
                            cancel=cancel,
                            stdout=output,
                            stderr=subprocess.STDOUT,
                            env=env,
                        )
                publish_subjects(mirror, [sha])
                runner = freeze_runner(root, scratch)
                from vmtest.source_links import job_sources

                sources = job_sources(root, Path(mirror), builds / sha, key, sha, arch)
                admin.write(status.with_suffix(".sources.json"), sources)
                (runner / "test-sources.json").write_bytes(sources)
                work = scratch / "work"
                work.mkdir()
                memory = f"{cfg['test_memory']}g" if cfg else os.getenv("VMTEST_TEST_MEMORY", "8g")
                cpus = str(cfg.get("test_cpus", os.getenv("VMTEST_TEST_CPUS", "6")))
                image = os.getenv("VMTEST_BUILDER_IMAGE", "ros-vm-builder:i386")
                sandbox = [
                    "docker",
                    "run",
                    "--rm",
                    "--init",
                    "--label",
                    "vmtest.job=" + key,
                    "--network=none",
                    "--read-only",
                    f"--user={uid}:{gid}",
                    "--security-opt=no-new-privileges",
                    "--cap-drop=ALL",
                    "--cpus=" + cpus,
                    f"--memory={memory}",
                    f"--memory-swap={memory}",
                    "--pids-limit=512",
                    "-v",
                    f"{runner}:/ci:ro",
                    "-v",
                    f"{work}:/scratch",
                    "-w",
                    "/ci",
                    "-e",
                    "TMPDIR=/scratch",
                    "-e",
                    "HOME=/scratch",
                ]
                iso = "/job/cd/rostests.iso"
                if apps:
                    phase = "App packaging"
                    update("Staging Python Apps")
                    if job.get("app_nodes"):
                        (work / "app-selection.json").write_text(
                            json.dumps(job["app_nodes"]), encoding="ascii"
                        )
                        selection.extend(["--app-selection", "/scratch/app-selection.json"])
                    options = root / os.getenv("VMTEST_APP_PROFILE", "private/apps.toml")
                    if options.is_file():
                        if options.resolve() != options or not options.is_relative_to(root / "private"):
                            raise OSError("Expected a private App profile")
                        mounts.extend(["-v", f"{options}:/apps.toml:ro"])
                        selection.extend(["--app-settings", "/apps.toml"])
                    volumes = []
                    for name in ("Apps", "Media"):
                        folder = root / os.getenv("VMTEST_" + name.upper() + "_DIR", "private/" + name)
                        if (
                            folder.resolve() != folder
                            or not folder.is_relative_to(root / "private")
                            or folder == root / "private"
                        ):
                            raise OSError("Expected a private App input directory")
                        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
                        volumes.extend(["-v", f"{folder}:/{name.lower()}:ro"])
                    build = builds / sha
                    run(
                        *sandbox,
                        *volumes,
                        "-v",
                        f"{build}:{build}:ro",
                        "-v",
                        f"{profile}:/native.toml:ro",
                        "-e",
                        "VMTEST_ROSTESTS_CONFIG=/native.toml",
                        image,
                        "python3",
                        "-B",
                        "scripts/pack_rostests.py",
                        "--ahk",
                        "--reproducible",
                        "--apps",
                        "/apps",
                        "--media",
                        "/media",
                        "--packages",
                        "/ci/tests/packages.txt",
                        str(build / "output"),
                        "/scratch/ui",
                    )
                    if apps_only:
                        iso = "/scratch/ui/ahk.iso"
                        selection.append("--apps-only")
                    else:
                        selection.extend(["--apps-iso", "/scratch/ui/ahk.iso"])
                lab_socket = None
                lab = root / os.getenv("VMTEST_LAB_DIR", "private/vmtests")
                if (
                    arch == "i386"
                    and not apps_only
                    and job.get("nodes") is None
                    and not job.get("app_nodes")
                    and lab.is_dir()
                    and (not policy or job_control.lab_suites(policy))
                ):
                    if (
                        lab.resolve() != lab
                        or not lab.is_relative_to(root / "private")
                        or lab == root / "private"
                    ):
                        raise OSError("Expected a private live test bundle")
                    phase = "Checking lab files"
                    for name in ("suite", "inputs"):
                        if (lab / name).resolve() != lab / name or not (lab / name).is_dir():
                            raise OSError("Invalid live test bundle")
                        subprocess.run(
                            ["sha256sum", "--quiet", "-c", name + ".sha256"],
                            cwd=lab,
                            check=True,
                            stdout=log,
                            stderr=subprocess.STDOUT,
                        )
                        mounts.extend(["-v", f"{lab / name}:/lab/{name}:ro"])
                    lab_socket = scratch / "lab"
                    build = builds / sha
                    mounts.extend(
                        [
                            "-v",
                            f"{lab_socket}:/lab-slots:ro",
                            "-v",
                            f"{build}:{build}:ro",
                            "-e",
                            f"VMTEST_LAB_BUILD={build}/output",
                        ]
                    )
                phase = "VM check"
                update("Waiting for a VM slot")
                vbox = shutil.which("VBoxManage")
                socket_path = scratch / "slots"
                while running_vms(vbox) >= limit:
                    for _ in range(15):
                        if cancel.exists():
                            raise Cancelled
                        time.sleep(1)
                if cancel.exists():
                    raise Cancelled
                phase = "Tests"
                update("Testing · partial coverage")
                try:
                    run(
                        *sandbox,
                        *mounts,
                        "-v",
                        f"{socket_path}:/vm-slots:ro",
                        "-v",
                        f"{root}/ci/results:/ci/results",
                        "-v",
                        f"{builds}/{sha}:/job:ro",
                        "-e",
                        f"VMTEST_JOB_ID={receipt.stem}",
                        image,
                        "python3",
                        "-u",
                        "-B",
                        "scripts/run_isolated.py",
                        iso,
                        "--catalog",
                        "/job/catalog.json",
                        "--revision",
                        sha,
                        *selection,
                        "--slot-socket",
                        "/vm-slots",
                        "--max-workers",
                        str(limit),
                        "--workers",
                        str(limit),
                        capacity=(socket_path, limit, vbox),
                        lab_socket=lab_socket,
                    )
                except subprocess.CalledProcessError as exc:
                    # pytest returns 1 for completed runs with failures.
                    if exc.returncode != 1 or not (work / "reported").is_file():
                        raise
                    update("Finished with test failures")
                else:
                    update("Finished \u00b7 partial coverage")
            except Cancelled:
                update("Cancelled")
            except KeyboardInterrupt:
                update("Interrupted - run failed")
                raise
            except (OSError, RuntimeError, subprocess.SubprocessError) as e:
                log.write(str(e).encode())
                update(phase + " failed")
            finally:
                cleanup(marker)
                if status.exists():
                    notify(
                        key,
                        repository,
                        sha,
                        selected,
                        status.read_text(encoding="utf8"),
                        cfg.get("notify", "off"),
                    )


if __name__ == "__main__":
    main()
