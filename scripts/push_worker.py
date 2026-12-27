"""Process signed push receipts sequentially from the deployment root."""
import hashlib
import json
import os
import re
import shutil
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path

from vmtest.hv.slots import running_vms
from vmtest.results_server import validate_repository


def stop_containers(job):
    ids = subprocess.check_output(["docker", "ps", "-aq", "--filter", "label=vmtest.job=" + job],
                                  text=True, timeout=30).split()
    if ids:
        subprocess.run(["docker", "rm", "-fv", *ids], check=True, timeout=90)


def build_root(arch):
    if arch not in ("i386", "amd64"):
        raise ValueError("VMTEST_ARCH must be i386 or amd64")
    return Path("build/jobs") / ("amd64" if arch == "amd64" else "")


def cleanup(marker):
    job, sha, *extra = marker.read_text(encoding="ascii").split()
    if len(extra) > 1:
        raise ValueError("Invalid worker marker")
    build = build_root(extra[0] if extra else "i386") / sha
    if not re.fullmatch("[a-f0-9]{64}", job) or not re.fullmatch("[a-f0-9]{40}", sha):
        raise ValueError("Invalid worker marker")
    stop_containers(job)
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
    marker.unlink()


def freeze_runner(root, scratch):
    """Keep the same verified runner tree for all subprocesses and the final merge."""
    tree = scratch / "runner"
    tree.mkdir()
    manifest = (root / "status/installed.sha256").read_bytes()
    for line in manifest.decode("utf8").splitlines():
        digest, name = line.split("  ", 1)
        path = root / "ci" / name
        if (not path.resolve().is_relative_to(root / "ci") or path.resolve() != path
                or Path(name).anchor or Path(name).parts[0] == "results"):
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


def main():
    root = Path.cwd()
    repository = validate_repository(os.getenv("VMTEST_REPOSITORY"))
    arch = os.getenv("VMTEST_ARCH", "i386")
    builds = root / build_root(arch)
    limit = int(os.getenv("VMTEST_WORKERS", "4"))
    if not 1 <= limit <= 99:
        raise ValueError("VMTEST_WORKERS must be between 1 and 99")
    uid, gid = os.getuid(), os.getgid()
    if not uid or not gid:
        raise ValueError("Run the worker under an unprivileged account")
    # The systemd oneshot serializes jobs. Recover a killed worker before accepting another.
    marker = Path("status/active")
    if marker.exists():
        key = marker.read_text(encoding="ascii").split()[0]
        cleanup(marker)
        Path("status", key + ".txt").write_text("Interrupted - run failed", encoding="utf8")
    manual = Path("status/manual")
    receipts = [*manual.glob("*.json"), *Path("queue").glob("*.json")]
    for receipt in sorted(receipts, key=lambda p: p.lstat().st_mtime_ns):
        if receipt.is_symlink() or not receipt.is_file() or not re.fullmatch("[0-9a-f]{64}", receipt.stem):
            continue
        status = Path("status", receipt.stem + ".txt")
        if status.exists():
            continue

        def update(message):
            with status.with_suffix(".jsonl").open("a", encoding="utf8") as events:
                events.write(json.dumps(dict(stage=message, utc=datetime.now(timezone.utc).isoformat())) + "\n")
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
        with Path("logs", receipt.stem + ".log").open("ab") as log:
            def run(*args):
                subprocess.run(list(args), stdout=log, stderr=subprocess.STDOUT, check=True)

            phase = "Preparation"
            key = receipt.stem
            with marker.open("x", encoding="ascii") as stream:
                stream.write(f"{key} {sha} {arch}")
            try:
                if receipt.parent != manual:
                    phase = "Fetch"
                    update("Fetching")
                    run("git", "-C", "reactos.git", "fetch", "--depth=1", "--no-tags",
                        f"https://github.com/{repository}.git", sha)
                    phase = "Build"
                    update(f"Building {arch}")
                    # Only the compiler/packaging phase belongs in the viewer.
                    with status.with_suffix(".build.log").open("xb") as output:
                        subprocess.run(["bash", "build/build.sh", sha, "full", key],
                                       stdout=output, stderr=subprocess.STDOUT, check=True)
                phase = "VM check"
                update("Waiting for a VM slot")
                while (slots := limit - running_vms(shutil.which("VBoxManage"))) < 1:
                    time.sleep(15)
                phase = "Tests"
                update("Testing · partial coverage")
                scratch = root / "tmp" / key
                scratch.mkdir(mode=0o700)
                try:
                    runner = freeze_runner(root, scratch)
                    work = scratch / "work"
                    work.mkdir()
                    memory = os.getenv("VMTEST_TEST_MEMORY", "8g")
                    run("docker", "run", "--rm", "--init", "--label", "vmtest.job=" + key, "--network=none", "--read-only",
                        f"--user={uid}:{gid}", "--security-opt=no-new-privileges", "--cap-drop=ALL",
                        "--cpus=" + os.getenv("VMTEST_TEST_CPUS", "6"), f"--memory={memory}",
                        f"--memory-swap={memory}", "--pids-limit=512",
                        "-v", f"{runner}:/ci:ro", "-v", f"{root}/ci/results:/ci/results",
                        "-v", f"{builds}/{sha}:/job:ro", "-v", f"{work}:/scratch",
                        "-e", "TMPDIR=/scratch", "-e", "HOME=/scratch", "-e", f"VMTEST_JOB_ID={receipt.stem}", "-w", "/ci",
                        os.getenv("VMTEST_BUILDER_IMAGE", "ros-vm-builder:i386"),
                        "python3", "-u", "-B", "scripts/run_isolated.py",
                        "/job/cd/rostests.iso", "--catalog", "/job/catalog.json", "--revision", sha,
                        "--max-workers", str(limit), "--workers", str(slots))
                except subprocess.CalledProcessError as exc:
                    # pytest returns 1 for completed runs with failures.
                    if exc.returncode != 1 or not (work / "reported").is_file():
                        raise
                    update("Finished with test failures")
                else:
                    update("Finished \u00b7 partial coverage")
            except KeyboardInterrupt:
                update("Interrupted - run failed")
                raise
            except (OSError, RuntimeError, subprocess.SubprocessError) as e:
                log.write(str(e).encode())
                update(phase + " failed")
            finally:
                cleanup(marker)


if __name__ == "__main__":
    main()
