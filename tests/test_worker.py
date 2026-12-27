import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import push_worker


def example_install():
    import hashlib
    Path("ci/scripts").mkdir(parents=True)
    Path("ci/scripts/demo.py").write_bytes(b"original")
    Path("status/installed.sha256").write_text(hashlib.sha256(b"original").hexdigest() + "  scripts/demo.py\n")


@pytest.mark.parametrize("arch", ["i386", "amd64"])
def test_run_once(tmp_path, monkeypatch, arch):
    monkeypatch.setenv("VMTEST_ARCH", arch)
    monkeypatch.chdir(tmp_path)
    for directory in ("queue", "status", "logs", "tmp"):
        Path(directory).mkdir()
    example_install()
    calls = []
    monkeypatch.setenv("VMTEST_REPOSITORY", "sample/testing-os")
    monkeypatch.setenv("VMTEST_WORKERS", "10")
    monkeypatch.setattr(push_worker.os, "getuid", lambda: 2345, raising=False)
    monkeypatch.setattr(push_worker.os, "getgid", lambda: 6789, raising=False)
    monkeypatch.setattr(push_worker, "stop_containers", lambda _: None)
    monkeypatch.setattr(push_worker, "running_vms", lambda *_: 2)
    def simulate(args, **kw):
        if args[0] == "docker":
            Path("ci/scripts/demo.py").write_bytes(b"changed")
            source = Path(next(v[:-7] for v in args if v.endswith(":/ci:ro")))
            assert (source / "scripts/demo.py").read_bytes() == b"original"
        calls.append(args)
        kw["stdout"].write(args[0].encode() + b" output\n")
        assert kw["stderr"] == push_worker.subprocess.STDOUT
    monkeypatch.setattr(push_worker.subprocess, "run", simulate)
    sha = "1" * 40
    for name, revision in [("a", sha), ("b", "../invalid")]:
        Path("queue", name * 64 + ".json").write_text(json.dumps(
            dict(repository="sample/testing-os", sha=revision, branch="a;exit 1")))
    Path("queue", "c" * 64 + ".json").write_text(json.dumps(dict(repository="other/test", sha=sha)))
    push_worker.main()
    push_worker.main()
    assert len(calls) == 3
    assert Path("status", "a"*64 + ".build.log").read_bytes() == b"bash output\n"
    assert calls[0][-1] == calls[1][2] == sha
    assert "https://github.com/sample/testing-os.git" in calls[0]
    assert calls[2][-1] == "8" and "--network=none" in calls[2]
    assert "--user=2345:6789" in calls[2]
    assert "VMTEST_JOB_ID=" + "a"*64 in calls[2]
    phases = Path("status", "a"*64 + ".jsonl").read_text(encoding="utf8").splitlines()
    assert [json.loads(s)["stage"] for s in phases][:2] == ["Fetching", f"Building {arch}"]
    if arch == "amd64":
        assert f"{tmp_path / 'build/jobs/amd64'}/{sha}:/job:ro" in calls[2]
    assert not any("a;exit" in str(args) for args in calls)
    assert sorted(p.read_text(encoding="utf8") for p in Path("status").glob("*.txt")) == [
        "Finished · partial coverage", "Invalid push", "Invalid push"]


def test_prepared_run_cleans_only_its_media_on_abort(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    for directory in ("status/manual", "logs", "tmp", "queue"):
        Path(directory).mkdir(parents=True)
    example_install()
    job, sha = "d"*64, "1"*40
    monkeypatch.setenv("VMTEST_REPOSITORY", "sample/os")
    monkeypatch.setattr(push_worker.os, "getuid", lambda: 1000, raising=False)
    monkeypatch.setattr(push_worker.os, "getgid", lambda: 1000, raising=False)
    monkeypatch.setattr(push_worker, "running_vms", lambda *_: 0)
    Path("status/manual", job+".json").write_text(json.dumps(dict(sha=sha, repository="sample/os")))
    media = Path("build/jobs", sha)
    (media/"cd").mkdir(parents=True)
    (media/"output").mkdir()
    iso = media/"cd/rostests.iso"
    iso.touch()
    (media/"output/bootcd.iso").touch()
    keep = media/"output/keep.txt"
    keep.touch()
    guest = Path("ci/results/run-test/guest-01")
    guest.mkdir(parents=True)
    (guest/"live.jsonl").write_text(json.dumps(dict(job_id=job))+"\n")
    (guest/"scratch.qcow2").touch()
    def abort(args, **kw):
        assert args[:2] == ["docker", "run"] and iso.exists()
        raise KeyboardInterrupt
    monkeypatch.setattr(push_worker.subprocess, "run", abort)
    monkeypatch.setattr(push_worker, "stop_containers", lambda key: None, raising=False)
    with pytest.raises(KeyboardInterrupt):
        push_worker.main()
    assert not iso.exists() and not (media/"output/bootcd.iso").exists()
    assert not (guest/"scratch.qcow2").exists()
    assert keep.exists() and (guest/"live.jsonl").exists() and not list(Path("queue").iterdir())


def test_worker_recovers_interrupted_job_before_next_poll(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("VMTEST_REPOSITORY", "sample/os")
    monkeypatch.setattr(push_worker.os, "getuid", lambda: 1000, raising=False)
    monkeypatch.setattr(push_worker.os, "getgid", lambda: 1000, raising=False)
    stopped = []
    monkeypatch.setattr(push_worker, "stop_containers", stopped.append)
    key, revision = "e"*64, "d"*40
    Path("status").mkdir()
    Path("status/active").write_text(f"{key} {revision}")
    directory = Path("build/jobs", revision, "cd")
    directory.mkdir(parents=True)
    (directory/"rostests.iso").touch()
    push_worker.main()
    assert stopped == [key] and not directory.exists() and not Path("status/active").exists()
    assert Path("status", key + ".txt").read_text().endswith("failed")
