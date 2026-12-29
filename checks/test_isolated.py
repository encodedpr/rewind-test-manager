"""Exercise isolated Linux staging using stand-in media. No guest launches."""

import hashlib
import json
import os
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import run_isolated as job


@pytest.fixture
def image(tmp_path, monkeypatch):
    iso = tmp_path / "rostests.iso"
    iso.write_bytes(b"synthetic")
    registry = dict(arch="i386", reactos_commit="a" * 40,
                    suites={"sample.exe": ["one", "two", "-disabled"]})
    manifest = dict(reactos_commit=registry["reactos_commit"], dispatch=True,
                    cases=["sample.exe:one", "sample.exe:two"],
                    sha256={iso.name: hashlib.sha256(iso.read_bytes()).hexdigest()})
    iso.with_name("catalog.json").write_text(json.dumps(registry))
    iso.with_name("build.json").write_text(json.dumps(manifest))
    monkeypatch.setenv("VMTEST_ROSTESTS_CATALOG", str(iso.with_name("catalog.json")))
    monkeypatch.delenv("VMTEST_ROSTESTS_CONFIG", raising=False)
    return iso


@pytest.mark.parametrize("change", [
    {"dispatch": False}, {"cases": ["sample.exe:one"]}, {"reactos_commit": "b" * 40},
    {"sha256": {"rostests.iso": "0" * 64}}, {"cases": ["sample.exe:disabled"]},
])
def test_rejects_wrong_or_partial_media(image, change):
    record = image.with_name("build.json")
    record.write_text(json.dumps({**json.loads(record.read_text()), **change}))
    with pytest.raises(ValueError):
        job.verify(image, {})


def test_rejects_memory_filesystem(tmp_path, monkeypatch):
    monkeypatch.setattr(job.subprocess, "check_output", lambda *a, **kw: "tmpfs\n")
    with pytest.raises(ValueError, match="disk"):
        job.check_disk(tmp_path)


@pytest.fixture
def harness(tmp_path, monkeypatch):
    root = tmp_path / "harness"
    root.mkdir()
    monkeypatch.setattr(job, "REPO_ROOT", root)
    monkeypatch.setattr(job, "check_disk", lambda path: None)
    monkeypatch.setattr(job.shutil, "which", lambda name: str(tmp_path / "bin" / name))
    monkeypatch.setattr(os, "environ", dict(os.environ, TMPDIR=str(tmp_path),
                                            VMTEST_TARGET="stock", VMTEST_DISPOSABLE="reactos",
                                            VMTEST_AHK_ISO="private.iso", VMTEST_ROSTESTS_ISO="other.iso",
                                            PYTEST_ADDOPTS="-k one"))
    monkeypatch.chdir(tmp_path)
    return root


def test_reject_different_push(image, harness):
    with pytest.raises(ValueError, match="requested push"):
        job.main([str(image), "--revision", "b" * 40, "--preflight"])


def test_subset_checks_packed_cases_and_omits_host(image, harness, monkeypatch):
    from contextlib import nullcontext
    nodes = ["tests/test_rostests.py::Test_sample::test_two"]
    selection = image.with_name("nodes.json")
    calls = []
    monkeypatch.setattr(job, "pytest_run", lambda work, kind, chosen, **kw: calls.append((kind, chosen)))
    monkeypatch.setattr(job, "finish", lambda output, runs, **kw: 0)
    monkeypatch.setattr(job, "global_progress", lambda work: nullcontext(work))
    for chosen in [[], ["--version"], ["tests/test_rostests.py::Test_sample::test_disabled"], nodes*2]:
        selection.write_text(json.dumps(chosen))
        with pytest.raises(ValueError):
            job.main([str(image), "--selection", str(selection)])
    selection.write_text(json.dumps(nodes))
    assert job.main([str(image), "--selection", str(selection)]) == 0
    assert calls == [("native", nodes)]


def test_private_catalog_path(image, harness, monkeypatch):
    registry = image.with_name("catalog.json").rename(image.with_name("private.json"))
    monkeypatch.setenv("VMTEST_ROSTESTS_CATALOG", str(registry))
    assert job.main([str(image), "--preflight"]) == 0


def test_preflight_blocks_inherited_guests(image, harness, monkeypatch):
    monkeypatch.setattr(job, "pytest_run", lambda *a, **kw: pytest.fail("started a guest"))
    assert job.main([str(image), "--workers", "10", "--preflight"]) == 0
    assert not any(k in os.environ for k in ("VMTEST_TARGET", "VMTEST_DISPOSABLE",
                                            "VMTEST_AHK_ISO", "VMTEST_ROSTESTS_ISO"))
    assert not os.environ.get("PYTEST_ADDOPTS")
    cfg = job.native_settings()
    assert cfg["native_dirs"] == [] and cfg["max_parallel"] == 10 and cfg["screenshot_on_failure"] is False
    record, = (harness / "results").glob("isolated-*/stage.json")
    data = json.loads(record.read_text())
    assert data["native_cases"] == 2 and data["coverage"] == "incomplete"


@pytest.mark.parametrize("arch", ["i386", "amd64"])
def test_merge_keeps_native_inputs_out_of_host_run(image, harness, monkeypatch, arch):
    for file in ("catalog.json", "build.json"):
        path = image.with_name(file)
        path.write_text(json.dumps(dict(json.loads(path.read_text()), arch=arch)))
    import run_all
    monkeypatch.setattr(run_all, "REPO_ROOT", harness)
    monkeypatch.setenv("PYTHONPATH", str(Path(__file__).resolve().parents[1] / "src"))
    (harness / "conftest.py").write_text("""
from vmtest.report import RunSummary
def pytest_configure(config):
    config.pluginmanager.register(RunSummary(config.rootpath), "vmtest-results")
""")
    tests = harness / "tests"
    tests.mkdir()
    (tests / "test_rostests.py").write_text("""
import os
def test_native_env():
    assert os.environ["VMTEST_ROSTESTS_ISO"].endswith("rostests.iso")
    assert os.environ["VMTEST_ROSTESTS_CATALOG"].endswith("catalog.json")
""")
    (tests / "test_host.py").write_text("""
import os, pytest
def test_host_env():
    assert "VMTEST_ROSTESTS_ISO" not in os.environ
    assert "VMTEST_ROSTESTS_CATALOG" not in os.environ
def test_no_private_inputs():
    pytest.skip("desktop media unavailable")
""")
    assert job.main([str(image)]) == 0
    report, = (harness / "results").glob("run-global-isolated-*/summary.json")
    data = json.loads(report.read_text())
    assert data["totals"] == {"passed": 2, "skipped": 1}
    assert len(data["sources"]) == 2
    assert ("blocked_modules" in data) == (arch == "amd64")
    html = (report.parent / "summary.html").read_text(encoding="utf8")
    assert ("Blocked · Applications" in html) == (arch == "amd64")
    page = (report.parent / "progress.html").read_text(encoding="utf8")
    assert "3 / 3 finished" in page and "Global summary" in page
    assert "test_native_env" in page and "test_no_private_inputs" in page
    assert "location.reload" not in page
    assert all((report.parent / source).parent.name in page for source in data["sources"])


def test_amd64_preflight_and_cross_arch_rejection(image, harness):
    for file in ("catalog.json", "build.json"):
        path = image.with_name(file)
        path.write_text(json.dumps(dict(json.loads(path.read_text()), arch="amd64")))
    assert job.main([str(image), "--preflight", "--workers", "3"]) == 0
    cfg = job.native_settings()
    assert cfg["arch"] == "amd64" and cfg["cpu"] == "qemu64" and cfg["qemu"].endswith("qemu-system-x86_64")
    assert cfg["max_parallel"] == 3
    record, = (harness / "results").glob("isolated-*/stage.json")
    assert set(json.loads(record.read_text())["blocked_modules"]) == {"Applications", "Live regressions", "kmtests"}
    with pytest.raises(ValueError, match="arch"):
        job.verify(image, dict(cfg, arch="i386"))


def test_failed_only_is_pinned_to_native_revision(tmp_path):
    path = tmp_path / "summary.json"
    row = dict(nodeid="tests/test_rostests.py::Test_sample::test_one", outcome="failed",
               reactos_commit="a"*40, target="reactos", native_selected=True)
    path.write_text(json.dumps({"cases": [row, dict(row, outcome="passed"), dict(row, native_selected=False)]}))
    assert job.failed_nodes(path, "a"*40, "i386") == [row["nodeid"]]
    with pytest.raises(ValueError):
        job.failed_nodes(path, "b"*40, "i386")
    with pytest.raises(ValueError):
        job.failed_nodes(path, "a"*40, "amd64")
    path.write_text(json.dumps({"cases": [dict(row, nodeid="--help")]}))
    with pytest.raises(ValueError):
        job.failed_nodes(path, "a"*40, "i386")


def test_app_phase_uses_desktop_once_and_preserves_native_and_host(image, harness, monkeypatch):
    from contextlib import nullcontext
    ui = image.parent / "ui"
    ui.mkdir()
    cd = ui / "ahk.iso"
    cd.write_bytes(b"desktop")
    meta = dict(arch="i386", reactos_commit="a"*40, assets={}, sha256={cd.name:job.sha256(cd)})
    (ui/"build.json").write_text(json.dumps(meta))
    called = []
    monkeypatch.setattr(job, "global_progress", lambda work:nullcontext(work))
    monkeypatch.setattr(job, "pytest_run", lambda work, kind, nodes, **kw:called.append((kind,nodes)))
    monkeypatch.setattr(job, "finish", lambda output, runs, **kw:0)
    monkeypatch.setattr(job, "run_apps", lambda *a:called.append(("apps",a)) or [], raising=False)
    assert job.main([str(image), "--apps-iso", str(cd)]) == 0
    assert [name for name,_ in called] == ["native","apps","host"]
    assert "--ignore=tests/test_ahk.py" in called[-1][1]
    (ui/"build.json").write_text(json.dumps(dict(meta, reactos_commit="b"*40)))
    with pytest.raises(ValueError):
        job.main([str(image), "--apps-iso", str(cd), "--preflight"])


def test_policy_applied_to_fresh_build_before_pytest(image, harness, monkeypatch):
    from contextlib import nullcontext
    path = image.with_name("policy.json")
    modules = dict(wine=True, api=False, kernel=False, other=False, apps=False)
    calls = []
    monkeypatch.setattr(job, "pytest_run", lambda work, kind, chosen, **kw: calls.append((kind, chosen)))
    monkeypatch.setattr(job, "finish", lambda output, runs, **kw: 0)
    monkeypatch.setattr(job, "global_progress", lambda work: nullcontext(work))
    path.write_text(json.dumps(dict(modules=modules, suites={})))
    with pytest.raises(ValueError, match="No matching"):
        job.main([str(image), "--test-policy", str(path)])
    assert not calls
    path.write_text(json.dumps(dict(modules=modules, suites={"sample.exe":True})))
    assert job.main([str(image), "--test-policy", str(path)]) == 0
    assert [c[0] for c in calls] == ["native","host"]


def test_full_job_includes_fresh_lab_once(image, harness, monkeypatch):
    from contextlib import nullcontext
    calls = []
    monkeypatch.setattr(job, "pytest_run", lambda work, kind, chosen, **kw: calls.append((kind, kw)))
    monkeypatch.setattr(job, "finish", lambda output, runs, **kw: 0)
    monkeypatch.setattr(job, "global_progress", lambda work: nullcontext(work))
    monkeypatch.setattr(job, "lab_plan", lambda suites: [(1, ["vmtests/test_kernel.py::test_dispatcher"])])
    monkeypatch.setenv("VMTEST_LAB_BUILD", "/build/output")
    monkeypatch.setenv("ROUTER_REPLAY", "never")
    assert job.main([str(image)]) == 0
    assert [name for name, kw in calls] == ["native", "lab-01-001", "host"]
    lab = calls[1][1]
    assert lab["ROUTER_QA_LIVE"] == "1" and lab["VMTEST_LAB_REVISION"] == "a"*40
    assert "ROUTER_REPLAY" not in os.environ


def test_lab_console_splits_shared_guest_commands():
    from vmtest.lab import case_console
    log = b"boot\nVMQA BEGIN kmtest.exe First\none\nVMQA END 0\nVMQA BEGIN kmtest.exe Second\n" \
          b"Second: 69 tests executed (0 marked as todo, 0 failures), 0 skipped.\nVMQA END 0\nVMQA DONE\n"
    selected, counts = case_console(log, {"test":"Second"})
    assert selected.startswith(b"boot\nVMQA BEGIN kmtest.exe Second") and b"First" not in selected
    assert counts["passed"] == 69
    ports = b"boot\nVMQA BEGIN ports.exe\nPORTCHECK DONE\nVMQA END 0\n"
    assert case_console(ports + log, {}, "test_listener_identity") == (ports, None)
    assert case_console(log, {"test":"Missing"}) == (b"boot\n", None)


def test_lab_skips_only_missing_prerequisites(tmp_path):
    from types import SimpleNamespace
    from vmtest.lab import prerequisite
    item = SimpleNamespace(path=Path("test_native.py"), originalname="test_native_batch",
                           callspec=SimpleNamespace(params={"executable":"kmtest","name":"KeEvent"}))
    assert not prerequisite(item, tmp_path, {"kmtest.exe:KeEvent"}, 1)
    assert "kmtest.exe:KeEvent" in prerequisite(item, tmp_path, set(), 1)
    item.path = Path("test_services.py")
    assert "dnsd" in prerequisite(item, tmp_path, set(), 1)


def test_lab_groups_shared_boot_cases_and_reserves_all_peers():
    from types import SimpleNamespace
    from vmtest import lab
    def item(name, fixture=None, **params):
        return SimpleNamespace(path=Path('test_performance.py'), originalname=name,
                               nodeid=f"{name}[{params}]", fixturenames=[fixture] if fixture else [],
                               callspec=SimpleNamespace(params=params))
    items = [item("test_delivery", "transit", transit="eight", case="one"),
             item("test_sender_options", "transit", transit="eight", case="one"),
             item("test_vector", "sweep", adapter="pcnet", buffers=4),
             item("test_large", "sweep", adapter="pcnet", size=16),
             item("test_large", "sweep", adapter="e1000", size=16),
             item("test_best_route", gateway=True), item("test_best_route", gateway=False)]
    groups = lab.workloads(items)
    assert sorted((w,len(nodes)) for w,nodes in groups) == [(1,1),(1,1),(2,1),(2,2),(4,2)]
    assert sorted(n for _,nodes in groups for n in nodes) == sorted(i.nodeid for i in items)


def test_lab_scheduler_fills_ten_and_reuses_slots():
    from threading import Barrier, Lock
    lock, barrier = Lock(), Barrier(10, timeout=5)
    active = peak = 0
    def execute(worker, nodes):
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(active, peak)
        if nodes[0] < 10:
            barrier.wait()
        with lock:
            active -= 1
        return nodes[0]
    runs = job.schedule_lab([(1,[i]) for i in range(13)], 10, execute)
    assert sorted(runs) == list(range(13)) and peak == 10


def test_lab_scheduler_fits_indivisible_groups():
    from threading import Barrier
    barrier = Barrier(3, timeout=5)
    def execute(worker, nodes):
        if nodes[0] != 3:
            barrier.wait()
        return nodes[0]
    assert sorted(job.schedule_lab([(4,[4]),(4,[5]),(3,[3]),(2,[2])],10,execute)) == [2,3,4,5]


def test_lab_routed_requires_forwarding_not_extra_services(tmp_path):
    from types import SimpleNamespace
    from vmtest.lab import prerequisite
    driver = tmp_path / "drivers/network/tcpip/tcpip.sys"
    driver.parent.mkdir(parents=True)
    driver.write_bytes(b"stock")
    item = SimpleNamespace(path=Path("test_performance.py"), originalname="test_delivery",
                           callspec=SimpleNamespace(params={"transit":"two"}))
    assert "IPEnableRouter" in prerequisite(item, tmp_path, set(), 10)
    driver.write_bytes("IPEnableRouter".encode("utf-16le"))
    assert prerequisite(item, tmp_path, set(), 10) is None
    assert "3 workers" in prerequisite(item, tmp_path, set(), 2)


def test_retry_lab_only_failed_or_error_from_same_live_build():
    def row(name, outcome):
        return dict(nodeid=name, outcome=outcome, reactos_commit="a"*40, snapshot_kind="lab")
    data = dict(cases=[row("a","passed"),row("b","error"),row("c","failed"),row("d","skipped"),
                       dict(row("e","failed"), snapshot_kind="native")])
    plan = [(1,["a","c"]), (4,["b","d"])]
    assert job.retry_lab(plan, data, "a"*40) == [(1,["c"]), (4,["b"])]
    for source, revision in [(data,"b"*40),(dict(data,replay=True),"a"*40),
                             (dict(cases=[row("removed","error")]),"a"*40)]:
        with pytest.raises(ValueError):
            job.retry_lab(plan, source, revision)
