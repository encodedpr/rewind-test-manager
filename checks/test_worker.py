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
    monkeypatch.setattr(push_worker, "execute", simulate)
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
    assert calls[2][-1] == "10" and "--slot-socket" in calls[2] and "--network=none" in calls[2]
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
    cache = Path("snapshots/default/i386") / sha
    staging = cache / ("prepare-" + job + "-partial")
    def abort(args, **kw):
        staging.mkdir()
        (staging/"scratch.qcow2").touch()
        (cache/"scratch.qcow2").touch()
        assert args[:2] == ["docker", "run"] and iso.exists()
        raise KeyboardInterrupt
    monkeypatch.setattr(push_worker, "execute", abort)
    monkeypatch.setattr(push_worker, "stop_containers", lambda key: None, raising=False)
    with pytest.raises(KeyboardInterrupt):
        push_worker.main()
    assert not iso.exists() and not (media/"output/bootcd.iso").exists()
    assert not (guest/"scratch.qcow2").exists()
    assert not staging.exists() and (cache/"scratch.qcow2").exists()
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


@pytest.mark.parametrize("managed,policy", [(False, "golden"), (True, "golden"), (True, "worker")])
def test_worker_pins_settings_through_pack_and_run(tmp_path, monkeypatch, managed, policy):
    monkeypatch.chdir(tmp_path)
    for directory in ("settings", "queue", "logs", "status", "tmp", "mirrors/demo.git"):
        Path(directory).mkdir(parents=True)
    example_install()
    monkeypatch.setenv("VMTEST_REPOSITORY", "sample/os")
    monkeypatch.setenv("VMTEST_ARCH", "i386")
    monkeypatch.setenv("VMTEST_WORKERS", "10")
    monkeypatch.setattr(push_worker.os, "getuid", lambda: 1000, raising=False)
    monkeypatch.setattr(push_worker.os, "getgid", lambda: 1000, raising=False)
    monkeypatch.setattr(push_worker, "stop_containers", lambda _: None)
    monkeypatch.setattr(push_worker, "running_vms", lambda *_: 0)
    cfg = dict(workers=3, build_cpus=5, build_memory=12, test_cpus=7, test_memory=9,
               mirror="mirrors/demo.git", workspace="build/jobs-demo", cpus=1, memory_mb=768,
               scratch_mib=1024, guest_timeout_s=112, case_timeout_s=125, slow_guest_timeout_s=170,
               slow_case_timeout_s=190, boot_timeout_s=99)
    settings = Path("settings/worker.json")
    if managed:
        cfg = push_worker.admin.upgrade(cfg, "i386")
        cfg.update(push_target="large", build_jobs=8, fail_limit=4)
        cfg["targets"]["large"] = dict(cfg["targets"]["ros-amd64"], enabled=True, snapshot_policy=policy)
    settings.write_text(json.dumps(cfg))
    for folder in ("inputs", "suite"):
        Path("private/vmtests", folder).mkdir(parents=True)
    checked = []
    original = push_worker.subprocess.run
    def verify(args, **kw):
        if args[0] == "sha256sum":
            checked.append(args[-1])
            return
        return original(args, **kw)
    monkeypatch.setattr(push_worker.subprocess, "run", verify)
    calls = []
    def simulate(args, **kw):
        calls.append((args, kw.get("env")))
        if args[0] == "bash":
            settings.write_text(json.dumps(dict(cfg, workers=6, guest_timeout_s=70)))
        if args[0] == "docker":
            profile = Path("tmp", "a"*64, "native.toml").read_text()
            assert "guest_timeout_s = 112" in profile and "memory_mb = 768" in profile
    monkeypatch.setattr(push_worker, "execute", simulate)
    Path("queue", "a"*64+".json").write_text(json.dumps(dict(repository="sample/os", sha="1"*40)))
    push_worker.main()
    assert calls[0][0][2] == cfg["mirror"]
    assert calls[1][1]["VMTEST_BUILD_CPUS"] == "5"
    assert calls[1][1]["VMTEST_WORKSPACE"] == cfg["workspace"]
    args = calls[-1][0]
    assert ("--apps-iso" in args) == (not managed)
    assert checked == ([] if managed else ["suite.sha256", "inputs.sha256"])
    assert any(str(arg).endswith(":/lab-slots:ro") for arg in args) == (not managed)
    assert any(str(arg).endswith(":/lab/inputs:ro") for arg in args) == (not managed)
    assert any(str(arg).startswith("VMTEST_LAB_BUILD=") for arg in args) == (not managed)
    assert args[args.index("--test-policy")+1] == "/test-policy.json"
    pinned = json.loads(Path("status", "a"*64 + ".profile.json").read_bytes())
    assert pinned["tests"]["modules"]["apps"] and pinned["tests"]["modules"]["lab"]
    if not managed:
        pack = calls[-2][0]
        assert "--ahk" in pack and "--reproducible" in pack and "--network=none" in pack
        assert any(p.endswith(":/apps:ro") for p in pack)
        assert not any(":/golden" in p or ":/ci/results" in p for p in pack)
    assert ("--snapshot-cache" in args) == (policy == "golden")
    assert any(arg.endswith(":/golden") and "1"*40 in arg for arg in args) == (policy == "golden")
    assert args[-1] == "3" and "--cpus=7" in args and "--memory=9g" in args
    assert any("native.toml:/native.toml:ro" in arg for arg in args)
    assert not Path("tmp", "a"*64).exists()
    assert calls[1][1]["VMTEST_FAIL_LIMIT"] == ("4" if managed else "12")
    assert calls[1][1]["VMTEST_BUILD_JOBS"] == ("8" if managed else "5")
    assert calls[1][1]["VMTEST_ARCH"] == ("amd64" if managed else "i386")
    assert any("jobs-demo/amd64/" in arg.replace("\\", "/") for arg in args) == managed


def test_paused_worker_keeps_receipts(tmp_path, monkeypatch):
    from vmtest import admin
    monkeypatch.chdir(tmp_path)
    for d in ("settings", "queue", "status", "logs", "tmp"):
        Path(d).mkdir()
    monkeypatch.setenv("VMTEST_REPOSITORY", "sample/os")
    monkeypatch.setattr(push_worker.os, "getuid", lambda: 1000, raising=False)
    monkeypatch.setattr(push_worker.os, "getgid", lambda: 1000, raising=False)
    monkeypatch.setattr(push_worker, "execute", lambda *args, **kw: pytest.fail("paused"))
    cfg = dict(admin.defaults(), targets={}, push_target="")
    admin.CONFIG.write_text(json.dumps(cfg))
    Path("queue", "a"*64+".json").write_text(json.dumps(dict(repository="sample/os", sha="1"*40)))
    push_worker.main()
    assert not list(Path("status").glob("*.txt")) and len(list(Path("queue").glob("*"))) == 1
    Path("queue", "a"*64+".cancel").touch()
    push_worker.main()
    assert Path("status", "a"*64+".txt").read_text() == "Cancelled"
    assert not Path("status/active").exists()


def test_signed_completion_uses_only_worker_destination(tmp_path, monkeypatch):
    import hmac
    monkeypatch.chdir(tmp_path)
    Path("web").mkdir()
    Path("status").mkdir()
    dest = Path("web/notify.json")
    key, secret = "a"*64, "s"*40
    sent = []

    class Receiver:
        def __init__(self, host, port, timeout):
            assert (host, port, timeout) == ("receiver.invalid", None, 5)

        def request(self, method, path, body, headers):
            assert (method, path) == ("POST", "/finished")
            assert headers["X-Rewind-Signature"] == "sha256=" + hmac.digest(secret.encode(), body, "sha256").hex()
            assert secret.encode() not in body
            sent.append(json.loads(body))

        def getresponse(self):
            self.status = 204
            return self

        def close(self):
            pass

    monkeypatch.setattr(push_worker.http.client, "HTTPSConnection", Receiver)
    args = key, "sample/os", "b"*40, "small"
    dest.write_text(json.dumps(dict(url="https://receiver.invalid/finished", secret=secret)))
    push_worker.notify(*args, "Finished", "off")
    push_worker.notify(*args, "Finished", "failures")
    assert not sent
    push_worker.notify(*args, "Build failed", "failures")
    assert sent[0]["failed"] and sent[0]["profile"] == "small"
    push_worker.notify(*args, "Finished", "all")
    assert not sent[1]["failed"] and sent[1]["path"] == "/workers/" + key
    dest.write_text(json.dumps(dict(url="http://receiver.invalid/finished", secret=secret)))
    push_worker.notify(*args, "Finished", "all")
    assert len(sent) == 2 and "failed" in Path("status", key+".notify").read_text()
