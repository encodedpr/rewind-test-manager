"""Job selection and replay with synthetic receipts, no network or guests."""
import json
import sys
from pathlib import Path

import pytest

from vmtest import admin, job_control as control, worker_view

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import push_worker


@pytest.fixture
def lab(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("VMTEST_ARCH", "i386")
    monkeypatch.setenv("VMTEST_WORKERS", "4")
    sha, key = "a"*40, "1"*64
    for folder in ["queue", "status", "results/run-test", "build/jobs/"+sha]:
        Path(folder).mkdir(parents=True)
    Path("queue", key+".json").write_text(json.dumps(dict(sha=sha, branch="main", received="today", repository="sample/os")))
    Path("build/jobs", sha, "catalog.json").write_text(json.dumps(dict(
        arch="i386", reactos_commit=sha, suites={"kernel32_apitest.exe":["one","two"], "kmtest.exe":["-hidden","ok"]})))
    cfg = admin.defaults()
    index = control.catalogs(admin.inventory())
    def action(mode, source=key, **kw):
        result = control.command(tmp_path, tmp_path/"results", "sample/os", cfg, index,
                                 dict(action=mode, job=source, **kw), admin.write)
        path = Path("queue",result["id"]+".json")
        return path, json.loads(path.read_bytes())
    return sha, key, index, action


def test_exact_selection_and_retry(lab):
    sha, key, index, action = lab
    digest = index["versions"][sha+"/i386"]
    assert index["lists"][digest] == ["kernel32_apitest.exe:one", "kernel32_apitest.exe:two", "kmtest.exe:ok"]
    path, record = action("start", target="reactos", selection=dict(digest=digest, mask="101"))
    assert record["nodes"] == ["tests/test_rostests.py::TestKernel32API::test_one",
                               "tests/test_rostests.py::Test_kmtest::test_ok"]
    assert record["sha"] == sha and record["source"] == key
    with pytest.raises(ValueError):
        action("retry", path.stem)
    Path("status", path.stem+".txt").write_text("Cancelled")
    again, retry = action("retry", path.stem)
    assert again != path and retry["nodes"] == record["nodes"] and retry["profile"] == "reactos"
    with pytest.raises(ValueError):
        action("cancel", path.stem)
    action("cancel", again.stem)
    assert again.with_suffix(".cancel").exists() and not path.with_suffix(".cancel").exists()
    assert worker_view.terminal("Cancelled")


def test_no_arbitrary_commits_or_tests(lab):
    sha, key, index, action = lab
    for choice in [[], "none", dict(mask="111", digest="stale"),
                   dict(mask="000", digest=index["versions"][sha+"/i386"])]:
        with pytest.raises(ValueError):
            action("start", selection=choice, target="reactos")
    for extra in [dict(source="../outside"), dict(source="3"*64), dict(sha="e"*40)]:
        with pytest.raises(ValueError):
            action("start", target="reactos", selection="all", **extra)
    for target in ["w2k3", "ros-amd64", "missing"]:
        with pytest.raises(ValueError):
            action("start", target=target, selection="all")
    assert len(list(Path("queue").glob("*"))) == 1


def test_failed_replay_bound_to_exact_job(lab):
    sha, key, index, action = lab
    Path("status", key+".txt").write_text("Finished with test failures")
    run = Path("results/run-test")
    (run/"workers.json").write_text(json.dumps(dict(job_id=key, arch="i386")))
    test = dict(job_id=key, reactos_commit=sha, native_selected=True, target="reactos",
                outcome="failed", nodeid="tests/test_rostests.py::TestKernel32API::test_two")
    for bad in [dict(job_id="0"*64), dict(reactos_commit="c"*40), dict(target="reactos-amd64"),
                dict(nodeid="tests/test_rostests.py::Test_kmtest::test_hidden"), dict(outcome="passed")]:
        (run/"summary.json").write_text(json.dumps(dict(cases=[dict(test, **bad)])))
        with pytest.raises(ValueError):
            action("failed")
    (run/"summary.json").write_text(json.dumps(dict(cases=[
        test, dict(test, native_selected=False, target="host"), dict(test, outcome="skipped")])))
    _, record = action("failed")
    assert record["sha"] == sha and record["nodes"] == [test["nodeid"]]


def test_app_failures_combined_and_alone(lab):
    sha, key, index, action = lab
    Path("status", key+".txt").write_text("Finished with test failures")
    run = Path("results/run-global-example")
    run.mkdir()
    (run/"app-job.json").write_text(json.dumps(dict(job_id=key, sha=sha)))
    test = dict(job_id=key, reactos_commit=sha, application={"suite":"7-Zip/9.20"}, target="reactos",
                outcome="failed", nodeid="tests/test_ahk.py::Test_7_Zip_9_20::test_1_install")
    (run/"summary.json").write_text(json.dumps(dict(cases=[test, dict(test, outcome="skipped")])))
    path, record = action("failed")
    assert record["app_nodes"] == [test["nodeid"]] and record["apps_only"] and record["nodes"] is None
    Path("status", path.stem+".txt").write_text("Finished with test failures")
    assert action("retry", path.stem)[1]["app_nodes"] == record["app_nodes"]
    native = Path("results/run-test")
    (native/"workers.json").write_text(json.dumps(dict(job_id=key, arch="i386")))
    (native/"summary.json").write_text(json.dumps(dict(cases=[dict(
        test, native_selected=True, application=None, nodeid=control.node("kmtest.exe:ok"))])))
    _, mixed = action("failed")
    assert mixed["app_nodes"] == record["app_nodes"] and mixed["nodes"] and not mixed.get("apps_only")
    (run/"summary.json").write_text(json.dumps(dict(cases=[dict(test, job_id="0"*64)])))
    with pytest.raises(ValueError):
        action("failed")


def test_running_cancel_only_stops_job_group(tmp_path, monkeypatch):
    cancel = tmp_path/"cancel"
    stopped = []
    class Process:
        pid = 4123
        def __enter__(self):
            return self
        def __exit__(self, *exc):
            pass
        def poll(self):
            return None
        def wait(self, timeout):
            if not stopped:
                cancel.touch()
                raise push_worker.subprocess.TimeoutExpired("test", timeout)
            return 0
    def start(args, start_new_session):
        assert start_new_session
        return Process()
    monkeypatch.setattr(push_worker.subprocess, "Popen", start)
    monkeypatch.setattr(push_worker.os, "killpg", lambda pid, sig: stopped.append(pid), raising=False)
    with pytest.raises(push_worker.Cancelled):
        push_worker.execute(["synthetic"], cancel=cancel)
    assert stopped == [4123]


def test_selected_job_mounts_only_requested_nodes_and_cleans_on_cancel(lab, monkeypatch):
    sha, key, index, action = lab
    Path("status", key+".txt").write_text("Finished")
    path, record = action("start", target="reactos", selection=dict(
        digest=index["versions"][sha+"/i386"], mask="010"))
    for directory in ("tmp", "logs", "settings", "ci/results/run-global-isolated-sample"):
        Path(directory).mkdir(parents=True)
    admin.CONFIG.write_text(json.dumps(admin.defaults()))
    monkeypatch.setenv("VMTEST_REPOSITORY", "sample/os")
    monkeypatch.setattr(push_worker.os, "getuid", lambda: 1000, raising=False)
    monkeypatch.setattr(push_worker.os, "getgid", lambda: 1000, raising=False)
    monkeypatch.setattr(push_worker, "running_vms", lambda _: 0)
    Path("status/installed.sha256").write_bytes(b"")
    stopped = []
    monkeypatch.setattr(push_worker, "stop_containers", stopped.append)
    def run(args, **kw):
        if args[0] == "docker":
            assert args[args.index("--selection")+1] == "/selection.json"
            assert any(s.endswith("selection.json:/selection.json:ro") for s in args)
            scratch = Path("tmp",path.stem)
            assert json.loads((scratch/"selection.json").read_bytes()) == record["nodes"]
            (scratch/"work/batch").write_text("run-global-isolated-sample")
            assert kw["cancel"] == path.with_suffix(".cancel")
            action("cancel", path.stem)
            raise push_worker.Cancelled
    monkeypatch.setattr(push_worker, "execute", run)
    push_worker.main()
    assert stopped == [path.stem]
    assert Path("status", path.stem+".txt").read_text() == "Cancelled"
    assert Path("ci/results/run-global-isolated-sample/progress.stopped").exists()
    assert not Path("tmp", path.stem).exists() and not Path("status/active").exists()
    row = worker_view.jobs(Path("results"), Path("queue"), "sample/os", path.stem)
    assert row["ended"] and row["stage"] == "Cancelled" and row["selected"] == 1


def test_apps_scope_persists_on_retry_and_requires_enabled_profile(lab):
    sha, key, _, action = lab
    path, record = action("start", target="reactos", selection="apps")
    assert record["apps_only"] and record["nodes"] is None
    Path("status", path.stem + ".txt").write_text("Finished")
    _, retry = action("retry", path.stem)
    assert retry["apps_only"] and retry["sha"] == sha
    cfg = admin.defaults()
    cfg["targets"]["reactos"]["tests"]["modules"]["apps"] = False
    with pytest.raises(ValueError, match="Enable Apps"):
        control.command(Path.cwd(), Path("results"), "sample/os", cfg, control.catalogs([]),
                        dict(action="start", job=key, target="reactos", selection="apps"), admin.write)


def test_module_override_and_retry_keep_original_selection(lab):
    sha, key, index, action = lab
    policy = dict(modules=dict(wine=True, api=False, kernel=False, other=False, apps=False),
                  suites={"kernel32_apitest.exe": True, "7-Zip/9.20": True})
    path, request = action("start", target="reactos", selection=policy)
    assert request["tests"] == policy and request["nodes"] is None
    assert action("start", target="reactos", selection="all")[1]["tests"]["modules"]["api"]
    assert control.app_suites(policy) == ["7-Zip/9.20"]
    assert control.native_nodes(policy, ["kernel32_apitest.exe:one", "kmtest.exe:ok", "new_winetest.exe:t"]) == [
        control.node("kernel32_apitest.exe:one"), control.node("new_winetest.exe:t")]
    Path("status", path.stem+".txt").write_text("Finished")
    assert action("retry", path.stem)[1]["tests"] == policy
    Path("status", key+".txt").write_text("Finished")
    Path("status", key+".profile.json").write_text(json.dumps(dict(profile="reactos", arch="i386", tests=policy)))
    assert action("retry")[1]["tests"] == policy


def test_module_validation_blocks_empty_unknown_and_wrong_arch(lab):
    _, _, _, action = lab
    modules = dict(wine=False, api=False, kernel=False, other=False, apps=False)
    for suites in ({}, {"../x.exe":True}, {"fake":True}, {"kmtest.exe":1}, {"kmtest.exe":False}):
        with pytest.raises(ValueError):
            action("start", target="reactos", selection=dict(modules=modules, suites=suites))
    cfg = admin.defaults()
    cfg["targets"]["ros-amd64"]["tests"]["suites"]["bogus/app"] = True
    with pytest.raises(ValueError):
        admin.validate(cfg)


def test_disabled_suites_locked_for_all_job_modes(lab):
    import copy
    sha,key,index,action = lab
    original, _ = action("start", target="reactos", selection="all")
    Path("status", original.stem+".txt").write_text("Finished")
    cfg = admin.defaults()
    base = cfg["targets"]["reactos"]["tests"]
    base["suites"] = {"kernel32_apitest.exe":False, "7-Zip/9.20":False}
    def submit(**kw):
        return control.command(Path.cwd(), Path("results"), "sample/os", cfg, index, kw, admin.write)
    with pytest.raises(ValueError, match="locked"):
        submit(action="retry", job=original.stem)
    for suite in base["suites"]:
        custom = copy.deepcopy(base)
        del custom["suites"][suite]
        with pytest.raises(ValueError, match="locked"):
            submit(action="start", job=key, target="reactos", selection=custom)
    with pytest.raises(ValueError, match="locked"):
        submit(action="start", job=key, target="reactos", selection=dict(
            digest=index["versions"][sha+"/i386"], mask="100"))
    assert len(list(Path("queue").glob("*.json"))) == 2


def test_live_labs_respect_profile_and_job_locks():
    import copy
    base = control.default_tests("reactos")
    assert set(control.lab_suites(base)) == set(control.LAB_SUITES)
    amd = control.default_tests("ros-amd64")
    assert set(control.lab_suites(amd)) == set(control.LAB_SUITES)
    assert control.app_suites(amd)
    assert control.validate_tests(dict(modules=dict.fromkeys(control.NATIVE_MODULES, True), suites={}), "ros-amd64")
    for key in control.NATIVE_MODULES:
        amd["modules"][key] = False
    with pytest.raises(ValueError, match="native"):
        control.validate_tests(amd, "ros-amd64")
    assert not control.lab_suites(control.default_tests("w2k3"))
    base["suites"]["lab/services"] = False
    with pytest.raises(ValueError, match="locked"):
        control.validate_tests(control.default_tests("reactos"), "reactos", base)
    job = copy.deepcopy(base)
    job["modules"] = dict.fromkeys(job["modules"], False)
    job["suites"]["lab/kernel"] = True
    assert control.lab_suites(control.validate_tests(job, "reactos", base)) == ["lab/kernel"]
    assert not control.native_nodes(job, ["kmtest.exe:KeEvent"])
    job["suites"]["lab/unknown"] = True
    with pytest.raises(ValueError):
        control.validate_tests(job, "reactos", base)


def test_queue_reorders_between_jobs(lab):
    _, key, _, action = lab
    a, _ = action("start", target="reactos", selection="all")
    Path("status", key + ".txt").write_text("Testing")
    b, _ = action("start", target="reactos", selection="all")
    # ZFS can give both synthetic receipts the same mtime. Set their intended order.
    import os
    os.utime(a, (1, 1))
    os.utime(b, (2, 2))
    action("up", b.stem)
    c, _ = action("start", target="reactos", selection="all")
    jobs = push_worker.next_receipts(Path("queue"), Path("status/manual"))
    assert next(jobs) == b
    Path("status", b.stem + ".txt").write_text("Testing")
    action("down", a.stem)
    assert list(jobs) == [c, a]
    action("cancel", c.stem)
    for job in [key, c.stem, a.stem]:
        with pytest.raises(ValueError):
            action("up", job)


@pytest.mark.parametrize("shared", [False, True])
def test_confirmed_deletion_preserves_shared_data(tmp_path, lab, shared):
    sha, key, index, _ = lab
    results = tmp_path / "ci/results"
    batch = results / "run-global-isolated-abcdefgh"
    work = results / "isolated-abcdefgh"
    source = results / "run-20261228-123456-abcdefgh"
    snapshot = tmp_path / "snapshots/reactos/i386" / sha
    for path in [work, batch, source, snapshot, tmp_path / "logs"]:
        path.mkdir(parents=True)
    (batch / (source.name + ".state")).touch()
    (batch / "summary.html").touch()
    (work / "stage.json").write_text(json.dumps(dict(reactos_commit=sha)))
    (source / "summary.json").write_text(json.dumps(dict(run_id=source.name)))
    data = dict(run_id=batch.name, sessions=[source.name], reactos_commit=sha if shared else None)
    (batch / "summary.json").write_text(json.dumps(data))
    if shared:
        other = results / "run-global-isolated-xyz12345"
        other.mkdir()
        (other / "summary.json").write_text(json.dumps(dict(data, run_id=other.name, reactos_commits=[sha])))
    log = Path("logs", key + ".log")
    page = "progress" if shared else "summary"
    log.write_text(f"Global {page}: /ci/results/{batch.name}/{page}.html\n")
    status = Path("status", key + ".txt")
    status.write_text("Finished")
    version = next(control.completed(results, tmp_path / "queue"))["version"]

    def remove(name, stamp):
        command = dict(action="delete", run=name, version=stamp)
        control.command(tmp_path, results, "sample/os", {}, index, command, admin.write)

    with pytest.raises(ValueError):
        remove("../" + batch.name, version)
    with pytest.raises(ValueError):
        remove(batch.name, "stale")
    remove(batch.name, version)
    index_file = results / "index.html"
    index_file.write_bytes((push_worker.delete_runs.run_index._MARKER + batch.name).encode())
    marker = Path("status/active")
    marker.touch()
    push_worker.delete_runs.process(tmp_path, "sample/os")
    assert batch.exists()
    marker.unlink()
    push_worker.delete_runs.process(tmp_path, "sample/os")
    assert not any(p.exists() for p in (batch, work, log, status, Path("queue", key + ".json")))
    assert not list(Path("queue").glob("*.delete"))
    assert batch.name not in index_file.read_text(encoding="utf8")
    for p in [source, snapshot, Path("build/jobs", sha)]:
        assert p.exists() == shared
