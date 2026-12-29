"""Exercise the reporting hooks in a small, isolated pytest project."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys


def report(tmp_path, code, *options, expected=0):
    root = Path(__file__).resolve().parents[1]
    previous = set((tmp_path / "results").glob("*/summary.json"))
    shutil.copyfile(root / "tests/conftest.py", tmp_path / "conftest.py")
    (tmp_path / "test_sample.py").write_text(code, encoding="utf-8")
    env = dict(os.environ, PYTHONPATH=str(root / "src"), PYTEST_DISABLE_PLUGIN_AUTOLOAD="1",
               PYTEST_ADDOPTS="")
    for key in ("VMTEST_RESULTS", "VMTEST_ARCH", "VMTEST_DISPOSABLE", "VMTEST_TARGETS", "VMTEST_TARGET", "VMTEST_ROSTESTS_CONFIG",
                "VMTEST_ROSTESTS_ISO"):
        env.pop(key, None)
    run = subprocess.run([sys.executable, "-B", "-m", "pytest", "-q", "-p", "no:cacheprovider",
                          *options], cwd=tmp_path, env=env, timeout=30, capture_output=True, text=True)
    assert run.returncode == expected, run.stdout + run.stderr
    files = list(set((tmp_path / "results").glob("*/summary.json")) - previous)
    if "--collect-only" in options:
        assert not files
        return
    assert len(files) == 1, run.stdout
    folder = files[0].parent
    assert "summary.md" in run.stdout
    assert (folder / "summary.md").is_file()
    return folder, json.loads(files[0].read_text(encoding="utf-8"))


def test_comparison_only_writes_the_new_run(tmp_path):
    first, _ = report(tmp_path, "def test_one(): pass")
    saved = {p.name: (p.stat().st_mtime_ns, p.read_bytes()) for p in first.iterdir()}
    second, data = report(tmp_path, "def test_one(): assert False", expected=1)
    assert first != second
    assert data["comparison"]["previous"] == first.name
    assert data["comparison"]["regressions"] == ["test_sample.py::test_one"]
    page = (second / "summary.html").read_text(encoding="utf-8")
    assert f"../{first.name}/summary.html" in page
    assert f"after={second.name}&amp;before={first.name}&amp;view=compare" in page
    assert "Regression" in page
    assert saved == {p.name: (p.stat().st_mtime_ns, p.read_bytes()) for p in first.iterdir()}


def test_run_index_includes_partial_selections_and_links_back(tmp_path):
    code = """
class TestShared:
    def test_a(self): pass
    def test_b(self): assert False
"""
    first, _ = report(tmp_path, code, expected=1)
    second, data = report(tmp_path, code.replace("assert False", "pass"), "-k", "test_b")
    assert data["comparison"] is None
    index = first.parent / "index.html"
    assert index.is_file()
    page = index.read_text(encoding="utf-8")
    for folder in (first, second):
        assert folder.name in page
        summary = (folder / "summary.html").read_text(encoding="utf-8")
        assert 'href="../index.html' in summary
    case = (second / "case-0001.html").read_text(encoding="utf-8")
    assert f'href="../index.html#after={second.name}&amp;target=host&amp;module=test_sample.py&amp;test=' in case
    assert "test_sample.py::TestShared::test_b" in page
    assert "test_sample.py::TestShared::test_a" in page


def test_run_index_skips_replays_and_keeps_logs_out(tmp_path):
    previous, data = report(tmp_path, "def test_log(): print('private log text')")
    results = previous.parent
    replay = results / "run-replay"
    replay.mkdir()
    (replay / "summary.json").write_text(json.dumps(dict(data, replay=True, run_id=replay.name)))
    (replay / "summary.html").touch()
    broken = results / "run-broken"
    broken.mkdir()
    (broken / "summary.json").write_text("{")
    (broken / "summary.html").touch()
    report(tmp_path, """
import pytest
@pytest.mark.parametrize('item', ['</script><script>alert(1)</script>'])
def test_label(item): pass
""")
    page = (results / "index.html").read_text(encoding="utf-8")
    assert previous.name in page and "test_label" in page
    assert "run-replay" not in page and "run-broken" not in page
    assert "private log text" not in page and "<script>alert(1)" not in page


def test_index_preserves_an_unrelated_file(tmp_path):
    import pytest
    from vmtest.run_index import write_index

    path = tmp_path / "index.html"
    path.write_text("custom page")
    with pytest.raises(FileExistsError):
        write_index(tmp_path)
    assert path.read_text() == "custom page"


def test_check_rates_omit_missing_totals_and_keep_rounding_honest():
    from vmtest.html_report import check_rate
    assert check_rate({"passed": 99999, "executed": 100000}) == "99,999/100,000 (<100%)"
    assert check_rate({"passed": 0, "executed": 10}) == "0/10 (0%)"
    assert check_rate({"passed": 0, "executed": 0}) is None
    assert check_rate({"passed": 4}) is None
    assert check_rate({"passed": 11, "executed": 10}) is None


def test_workers_are_separate_from_runner_configuration(tmp_path):
    from vmtest.run_index import _record
    (tmp_path / "summary.html").touch()
    cases = [
        dict(target="reactos", nodeid=f"tests/test_rostests.py::test_{i}", suite="Smoke",
             html=f"case-{i:04d}.html", duration_s=1, outcome="passed",
             runner=dict(hypervisor="QEMU", name="ReactOS-rostests", worker=f"guest-{i:02d}",
                         memory_mb=1024 if i < 5 else 2048))
        for i in range(1, 6)]
    data = dict(started_utc="2026-12-27T00:00:00+00:00", duration_s=5, cases=cases, status="passed")
    rows = _record(tmp_path, data)["cases"]
    assert len({c["config"] for c in rows[:4]}) == 1
    assert len({c["worker"] for c in rows[:4]}) == 4
    assert rows[-1]["config"] != rows[0]["config"]
    assert cases[0]["runner"]["worker"] == "guest-01"
    cases[0]["runner"].pop("worker")
    cases[0]["worker"] = "desktop-3"
    assert _record(tmp_path, data)["cases"][0]["worker"] == "desktop-3"


def test_index_comparison_matches_target_and_full_node_id():
    import pytest
    from vmtest.run_index import _SCRIPT

    node = shutil.which("node")
    if not node:
        pytest.skip("Optional JavaScript check requires Node.js")
    check = """
const runs=[];
""" + _SCRIPT.partition("function element(")[0] + """
const assert=require('node:assert/strict');
const run={start:'2026-12-27T02:47:01.123456+00:00',revision:'9425bc517909906e8299c99653e2558c618a48bd',id:'run-a'};
assert.ok(matchesRun(run,'9425BC51790990','2026-12-27T02:47','2026-12-27T02:47'));
assert.ok(!matchesRun(run,'ffff','',''));
assert.ok(!matchesRun(run,'','2026-12-27T02:48',''));
assert.ok(!matchesRun(run,'','','2026-12-27T02:46'));
assert.ok(search(run,{node:'test_a'},'2026-12-27 02:47'));
assert.ok(search(run,{node:'test_a'},'Test_A'));
assert.ok(search(run,{suite:'7-Zip'},'7zip'));
assert.ok(search(run,{worker:'guest-02'},'guest-02'));
const row=(name,outcome,target='router',suite='Functions')=>
  ({node:'tests/test_net.py::test_x['+name+']',outcome,target,suite});
const before=[row('a','failed'),row('b','passed'),row('c','passed'),row('a','passed','stock'),
              row('d','skipped'),row('e','passed')];
const after=[row('b','error'),row('c','not_run'),row('a','passed','router','Renamed'),
             row('d','skipped'),row('e','passed','stock')];
assert.deepEqual(compareRows(before,after).map(x=>x.status),
    ['Regression','Recovery','Changed','Added','Missing','Missing','Unchanged']);
"""
    subprocess.run([node, "-e", check], check=True, timeout=10)


def test_index_and_case_report_recorded_vm(tmp_path):
    folder, data = report(tmp_path, '''
import json, pytest
@pytest.fixture
def target():
    return "recovery", {"name":"Different-VM"}
@pytest.fixture
def run_dir(request, target):
    directory = request.config.rootpath / "results/20261227-041739-abcdefgh-recovery"
    directory.mkdir(parents=True)
    return directory
@pytest.fixture
def recovery(run_dir):
    args = ["-name","Test-Router","-smp","2","-m","512","-cpu","qemu32",
            "-device","e1000,netdev=lan","-cdrom","private-disk-path"]
    (run_dir / "media.json").write_text(json.dumps({"args":args}))
def test_network(recovery): pass
''')
    row, = data["cases"]
    assert row["target"] == "recovery"
    assert row["runner"] == dict(hypervisor="QEMU", name="Test-Router", cpus="2",
                                 memory_mb="512", cpu="qemu32", nics="LAN e1000")
    assert json.loads((folder / row["json"]).read_text())["runner"] == row["runner"]
    for path in (folder / row["html"], folder / "summary.html", folder.parent / "index.html"):
        text = path.read_text(encoding="utf-8")
        assert "Test-Router" in text and "QEMU" in text and "private-disk-path" not in text


def test_existing_report_is_never_overwritten(tmp_path):
    from vmtest.report import write_reports
    import pytest

    partial = tmp_path / "case-0001.json"
    partial.write_bytes(b"existing")
    with pytest.raises(FileExistsError):
        write_reports(tmp_path, {"cases": [{"id": 1}], "started_utc": "2026-12-26T00:00:00Z"})
    assert partial.read_bytes() == b"existing"
    assert list(tmp_path.iterdir()) == [partial]


def test_mixed_run(tmp_path):
    folder, data = report(tmp_path, '''
import sys, pytest

def test_pass():
    print("one line")
    print("warning", file=sys.stderr)

def test_failure():
    assert False, "deliberate failure"

@pytest.fixture
def broken():
    yield
    raise ValueError("teardown error")

def test_cleanup(broken):
    pass

@pytest.mark.parametrize("installer", ["ws2003"], indirect=True)
def test_skipped(installer):
    pytest.fail("unexpected access")

def test_reactos(installer):
    pytest.fail("unexpected access")
''', expected=1)
    assert data["exit_code"] == 1 and data["status"] == "failed"
    assert data["totals"] == {"passed": 1, "failed": 1, "error": 1, "skipped": 2}
    assert data["targets"]["ws2003"] == data["targets"]["reactos"] == {"skipped": 1}
    assert data["targets"]["host"]["passed"] == 1
    assert data["modules"]["test_sample.py"]["totals"] == data["totals"]
    passed, failed, error, skipped, _ = data["cases"]
    assert (folder / passed["stdout"]).read_text().strip() == "one line"
    assert (folder / passed["stderr"]).read_text().strip() == "warning"
    assert "deliberate failure" in (folder / failed["detail"]).read_text()
    assert "teardown error" in (folder / error["detail"]).read_text()
    assert "VMTEST_DISPOSABLE" in (folder / skipped["detail"]).read_text()
    assert skipped["reason"] == "requires explicit VMTEST_DISPOSABLE=ws2003"
    assert skipped["reason"] in (folder / "summary.html").read_text(encoding="utf-8")
    md = (folder / "summary.md").read_text(encoding="utf-8")
    assert failed["detail"] in md and "ws2003" in md and "reactos" in md


def test_router_views_group_by_behavior_without_merging_peer_checks(tmp_path):
    from vmtest.html_report import render
    from vmtest.run_index import index_runs
    from vmtest.report import RunSummary
    from datetime import datetime, timezone
    folder = tmp_path / "run-router"
    folder.mkdir()
    rows = []
    for i, (module, name) in enumerate([("router", "transit"), ("router", "sustained"),
            ("router_recovery", "arp_expiry"), ("core_wan", "core_14028_fallback"),
            ("dhcp_server", "lan_lease"), ("router_load", "sustained_peer_on_loopback")], 1):
        path = f"tests/test_{module}.py"
        rows.append(dict(id=i, module=path, nodeid=f"{path}::test_{name}", test="test_"+name,
                         target="router", suite="Functions", duration_s=1, outcome="passed",
                         html=f"case-{i:04}.html", json=f"case-{i:04}.json", screenshots=[]))
    data = RunSummary.summarize(rows, [], datetime.now(timezone.utc), 6, 0)
    data.update(assertions={}, run_id=folder.name)
    (folder / "summary.json").write_text(json.dumps(data))
    render(folder, data)
    assert data["test_kinds"] == {"Router": {"passed": 4}, "CORE regressions": {"passed": 1},
                                  "Rewind integration": {"passed": 1}}
    assert rows[3]["test_kind"] == "CORE regressions"
    cases = index_runs(tmp_path)[0]["cases"]
    assert [c["module"] for c in cases] == ["Router"] * 5 + ["Test harness"]
    assert [c["suite"] for c in cases[:5]] == ["Forwarding", "Throughput", "Recovery", "DNS", "DHCP server"]
    page = (folder / "summary.html").read_text(encoding="utf8")
    assert 'name="kind"' in page and 'data-kind="CORE regressions"' in page
    assert ">Router (5)</option>" in page and ">DNS (1)</option>" in page
    assert "module=Router&amp;suite=DNS" in (folder / "case-0004.html").read_text(encoding="utf8")


def test_details_omit_capture_metadata_and_test_inventory(tmp_path):
    from vmtest.html_report import _case
    row = dict(nodeid="tests/test_rostests.py::Test_example::test_main", module="tests/test_rostests.py",
               suite="example", test="test_main", target="reactos", json="case-0001.json",
               duration_s=1, outcome="passed", screenshots=[], capture="capture.json",
               list_capture="list.json", list_stdout="inventory.log", raw_stdout="run.log")
    for name in ("capture.json", "list.json", "inventory.log", "run.log"):
        (tmp_path / name).write_text(name)
    page = _case(tmp_path, dict(run_id="run-example", started_utc="2026-12-27T01:06:00Z"), [row], 0)
    assert "run.log" in page and "case-0001.json" in page
    for key in ("capture", "list_capture", "list_stdout"):
        assert row[key] not in page and (tmp_path / row[key]).exists()


def test_named_suites_and_short_tests(tmp_path):
    from vmtest.run_index import index_runs
    folder, data = report(tmp_path, """
class TestKernel32Wine:
    def test_version(self): pass
TestKernel32Wine.test_version.rostest = "kernel32_winetest.exe:version"
class Test_7_Zip_9_20:
    def test_2_AddArchive(self): pass
Test_7_Zip_9_20.test_2_AddArchive.application_case = "7-Zip/9.20", "2.AddArchive"
class Test_7_Zip_4_65:
    def test_1_install(self): pass
Test_7_Zip_4_65.test_1_install.application_case = "7-Zip/4.65", "1.install"
""")
    assert set(data["modules"]["test_sample.py"]["suites"]) == {"kernel32_winetest", "7-Zip"}
    page = (folder / "summary.html").read_text(encoding="utf8")
    assert ">7-Zip (2)</option>" in page and ">version</a>" in page
    assert "9.20" in page and "4.65" in page and ">test_version</a>" not in page
    cases = index_runs(folder.parent)[0]["cases"]
    assert cases[0]["name"] == "version" and cases[0]["node"].endswith("::test_version")
    assert cases[1]["suite"] == cases[2]["suite"] == "7-Zip"
    assert "9.20" in cases[1]["name"]


def test_module_suite_test_breakdown(tmp_path):
    (tmp_path / "test_other.py").write_text("class TestUI:\n    def test_open(self): pass\n")
    folder, data = report(tmp_path, '''
import pytest
class TestUI:
    def test_open(self): pass

@pytest.mark.parametrize("n", [1, 2], ids=["a::b", "<two>"])
def test_number(n): pass
def test_plain(): pass
''')
    other, ui, first, second, plain = data["cases"]
    modules = data["modules"]
    assert modules["test_other.py"]["suites"]["TestUI"]["tests"] == [other["id"]]
    groups = modules["test_sample.py"]["suites"]
    assert groups["TestUI"]["tests"] == [ui["id"]]
    assert groups["test_number"] == {"tests": [first["id"], second["id"]], "totals": {"passed": 2}}
    assert groups["Functions"]["tests"] == [plain["id"]]
    single = json.loads((folder / first["json"]).read_text())
    assert (single["module"], single["suite"], single["test"]) == (
        "test_sample.py", "test_number", "test_number[a::b]")
    page = (folder / "summary.html").read_text(encoding="utf-8")
    assert 'name="module"' in page and 'name="suite"' in page
    assert "test_sample.py" in page and "&lt;two&gt;" in page and "<two>" not in page
    assert "TestUI" in (folder / ui["html"]).read_text(encoding="utf-8")


def test_early_stop(tmp_path):
    _, data = report(tmp_path, "def test_fail(): assert False\ndef test_later(): pass",
                     "-x", expected=1)
    assert data["totals"] == {"failed": 1, "not_run": 1}


def test_collect_only(tmp_path):
    report(tmp_path, "def test_case(): pass", "--collect-only")


def test_collection_error(tmp_path):
    folder, data = report(tmp_path, "raise RuntimeError('bad import')", expected=2)
    assert data["status"] == "failed"
    assert "bad import" in (folder / data["collection_errors"][0]).read_text()


def test_expected_outcomes(tmp_path):
    _, data = report(tmp_path, """
import pytest
@pytest.mark.xfail
def test_expected(): assert False
@pytest.mark.xfail
def test_surprise(): pass
""")
    assert data["totals"] == {"xfailed": 1, "xpassed": 1}


def test_no_cases(tmp_path):
    _, data = report(tmp_path, "", expected=5)
    assert data["status"] == "empty" and data["totals"] == {}


def test_commit_from_guest_boot_follows_native_case(tmp_path):
    folder, data = report(tmp_path, r'''
import pytest
@pytest.fixture
def rostests_guest(case_evidence):
    root = case_evidence.parent / "guest"
    root.mkdir()
    (root / "boot.log").write_bytes(b"ReactOS 0.4.17 (Build 20261223-abcdef0) (Commit " + b"abcdef01"*5 + b")\r\n")
def test_native(rostests_guest): pass
def test_host(): pass
''')
    commit = "abcdef01" * 5
    native, host = data["cases"]
    assert data["reactos_commit"] == native["reactos_commit"] == commit
    assert json.loads((folder / native["json"]).read_text())["reactos_commit"] == commit
    assert json.loads((folder / "progress.jsonl").read_text())["reactos_commit"] == commit
    for path in ("summary.html", "summary.md", native["html"]):
        assert commit in (folder / path).read_text(encoding="utf-8")
    assert "reactos_commit" not in host
    assert commit not in (folder / host["html"]).read_text(encoding="utf-8")


def test_parallel_report_links_guest_identity_and_settings(tmp_path):
    folder, data = report(tmp_path, '''
import pytest
@pytest.fixture
def rostests_guest(request, case_evidence):
    run = request.config.pluginmanager.get_plugin("vmtest-results")
    (case_evidence / "com1-case.log").write_text("selected case only")
    root = run.directory / "guest-03"
    root.mkdir()
    (root / "boot.log").write_text("ReactOS dev (Build 20261223-aaaaaaa) (Commit " + "a"*40 + ")")
    (run.directory / "workers.json").write_text('{"max_parallel":4,"workers":3}')
    run.cases[request.node]["worker"] = root.name
def test_native(rostests_guest): pass
''')
    row, = data["cases"]
    assert row["reactos_commit"] == "a" * 40 and row["worker"] == "guest-03"
    page = (folder / row["html"]).read_text(encoding="utf8")
    assert 'href="evidence-0001/com1-case.log">Open full file' in page
    assert "guest-03/boot.log" not in page
    assert 'selected case only' in page and 'ReactOS dev (Build' not in page
    assert row["serial"] == "evidence-0001/com1-case.log"
    assert 'href="workers.json"' in (folder / "summary.html").read_text(encoding="utf8")


def test_distinct_guest_revisions_are_kept_separate(tmp_path):
    folder, data = report(tmp_path, r'''
import pytest
@pytest.fixture
def ahk_guest(case_evidence, rev):
    root = case_evidence / "guest"
    root.mkdir()
    (root / "boot.log").write_text(f"ReactOS dev (Build 20261223-1234567) (Commit {rev})\n")
@pytest.mark.parametrize("rev", ["a"*40, "b"*40, "not-a-commit"])
def test_guest(ahk_guest): pass
''')
    assert "reactos_commit" not in data
    assert data["reactos_commits"] == ["a"*40, "b"*40]
    assert [r.get("reactos_commit") for r in data["cases"]] == ["a"*40, "b"*40, None]


def test_all_guests_skipped(tmp_path):
    _, data = report(tmp_path, "def test_gui(installer): assert False")
    assert data["status"] == "skipped"
    assert data["targets"] == {"reactos": {"skipped": 1}}


def test_host_only_with_unselected_guest(tmp_path):
    _, data = report(tmp_path, "def test_unit(): pass\ndef test_gui(installer): assert False")
    assert data["status"] == "passed_with_skips"
    assert data["targets"] == {"host": {"passed": 1}, "reactos": {"skipped": 1}}


def test_case_evidence_stays_with_its_test(tmp_path):
    folder, data = report(tmp_path, '''
def test_frame(case_evidence):
    (case_evidence / "001-confirm.png").write_bytes(b"example")
    (case_evidence / "ActiveWnd.bmp").write_bytes(b"BM")
    (case_evidence / "steps.log").write_text("stage evidence")
    print("log for the first case")
test_frame.application_case = "ReactOS/Paint", "1.SaveScreenShot"
def test_other(case_evidence):
    (case_evidence / "stray.png").write_bytes(b"other")
''')
    frame, other = data["cases"]
    shot, bitmap = frame["screenshots"]
    assert (folder / bitmap).read_bytes() == b"BM"
    assert (folder / shot).read_bytes() == b"example"
    assert not other["screenshots"] and "stdout" not in other
    html = (folder / frame["html"]).read_text(encoding="utf-8")
    assert shot in html and "log for the first case" in html and "stage evidence" in html
    single = json.loads((folder / frame["json"]).read_text())
    assert single["screenshots"] == [shot, bitmap] and bitmap in html and single["stdout"] == frame["stdout"]
    assert (folder / single["steps"]).read_text() == "stage evidence"


def test_html_and_json_for_every_case(tmp_path):
    folder, data = report(tmp_path, '''
import pytest
@pytest.mark.parametrize("value", ["<script>alert(1)</script>"])
def test_markup(value):
    print(value)
    assert False, value
def test_ok(): pass
def test_gui(installer): pass
''', expected=1)
    html = (folder / "summary.html").read_text(encoding="utf-8")
    assert "summary.json" in html and "summary.md" in html
    assert "<script>alert(1)" not in html
    for row in data["cases"]:
        assert row["html"] in html and row["json"] in html
        single = json.loads((folder / row["json"]).read_text())
        assert single["nodeid"] == row["nodeid"] and single["outcome"] == row["outcome"]
        assert single["run_id"] == folder.name
        page = (folder / row["html"]).read_text(encoding="utf-8")
        assert row["json"] in page and "summary.html" in page
        assert "<script>alert(1)" not in page
    assert "&lt;script&gt;alert(1)" in (folder / data["cases"][0]["html"]).read_text(encoding="utf-8")


def test_module_suite_and_test_navigation(tmp_path):
    (tmp_path / "test_other.py").write_text("class TestShared:\n    def test_other(self): pass\n")
    folder, data = report(tmp_path, '''
class TestShared:
    def test_first(self): pass
    def test_second(self): pass
def test_separate(): pass
''')
    summary = (folder / "summary.html").read_text(encoding="utf-8")
    pages = {row["test"]: (folder / row["html"]).read_text(encoding="utf-8") for row in data["cases"]}
    module = 'href="summary.html#module=test_sample.py"'
    suite = 'href="summary.html#module=test_sample.py&amp;suite=TestShared"'
    for page in (summary, pages["test_first"], pages["test_second"]):
        assert module in page and suite in page
        assert 'class="home" href="../index.html"' in page
        assert '<nav class="trail" aria-label="Breadcrumb">' in page
        assert page.count('aria-current="page"') == 1
    assert 'aria-current="page">Test details' in pages["test_first"]
    assert 'aria-current="page">Run summary' in summary
    assert suite not in pages["test_other"]
    paths = {row["test"]: row["html"] for row in data["cases"]}
    assert f'href="{paths["test_second"]}">Next test</a>' in pages["test_first"]
    assert f'href="{paths["test_first"]}">Previous test</a>' in pages["test_second"]
    assert "Next test" not in pages["test_second"] and "Previous test" not in pages["test_first"]
    assert "Next test" not in pages["test_other"] and "Previous test" not in pages["test_separate"]


def test_native_stream_results(tmp_path):
    folder, data = report(tmp_path, r'''
import io, struct, pytest

@pytest.mark.parametrize("mode", ["ok", "failure", "crash", "lost", "timeout"])
def test_kernel(mode, native_case):
    def frame(tag, seq, b):
        return struct.pack("<4sIII", tag, 7, seq, len(b)) + b
    bad = 2 if mode == "failure" else 0
    raw = f"KeEvent: 42 tests executed (0 marked as todo, {bad} failures), 0 skipped.\r\n".encode()
    err = b"partial\x00\xff"
    wire = frame(b"OUT1", 0, raw) + frame(b"ERR1", 1, err)
    if mode not in ("lost", "timeout"):
        code = 0xc0000005 if mode == "crash" else 0
        wire += frame(b"END1", 2, struct.pack("<IQQ", code, len(raw), len(err)))
    class Stream(io.BytesIO):
        def read(self, n):
            chunk = super().read(n)
            if not chunk and mode == "timeout":
                raise TimeoutError("guest timed out")
            return chunk
    native_case(Stream(wire), case_id=7, target="reactos", name="KeEvent", build="test")
''', expected=1)
    assert data["targets"] == {"reactos": {"passed": 1, "failed": 4}}
    assert [row["native"]["outcome"] for row in data["cases"]] == [
        "passed", "failed", "crash", "incomplete", "timeout"]
    assert data["cases"][1]["native"]["assertions"]["failed"] == 2
    assert data["assertions"]["executed"] == 84
    assert data["native_summary"] == dict(selected=5, counted=2, warning_cases=1,
        outcomes=dict(passed=1, assertion_failure=1, crash=1, incomplete=1, timeout=1))
    html = (folder / "summary.html").read_text(encoding="utf-8")
    md = (folder / "summary.md").read_text(encoding="utf-8")
    for text in (html, md):
        assert "2 of 5" in text and "Assertion failure" in text and "Timeout" in text
    assert "Assertion failure" in html.split('<form class="summary">')[0]
    assert "Warning" in html and 'data-native="crash"' in html
    bad, crash = data["cases"][1:3]
    assert "82/84 (97.62%)" in html and "40/42 (95.24%)" in html
    assert "40/42 (95.24%)" in (folder / bad["html"]).read_text(encoding="utf-8")
    assert "42/42 (100%)" not in (folder / crash["html"]).read_text(encoding="utf-8")
    from vmtest.run_index import _record
    indexed = _record(folder, data)
    assert indexed["rate"] == "82/84 (97.62%)"
    assert [r.get("rate") for r in indexed["cases"]] == ["42/42 (100%)", "40/42 (95.24%)", None, None, None]
    assert bad["native"]["warnings"][0] in (folder / bad["html"]).read_text(encoding="utf-8")
    assert "Excluded" in (folder / crash["html"]).read_text(encoding="utf-8")
    assert json.loads((folder / crash["json"]).read_text())["native"]["summaries"][0]["name"] == "KeEvent"
    for row in data["cases"]:
        assert (folder / row["raw_stderr"]).read_bytes() == b"partial\x00\xff"
        assert row["raw_stdout"] in (folder / row["html"]).read_text(encoding="utf-8")
        assert (folder / row["capture"]).exists()


def test_nested_summaries_and_unstarted_native_case(tmp_path):
    folder, data = report(tmp_path, r'''
import io, struct, pytest
def test_child(native_case):
    raw = (b"example: 4 tests executed (0 marked as todo, 1 failure), 0 skipped.\r\n"
           b"example: 8 tests executed (0 marked as todo, 0 failures), 0 skipped.\r\r\n")
    wire = struct.pack("<4sIII", b"OUT1", 1, 0, len(raw)) + raw
    wire += struct.pack("<4sIIIIQQ", b"END1", 1, 1, 20, 0, len(raw), 0)
    native_case(io.BytesIO(wire), case_id=1, target="reactos", name="example", build="local")
@pytest.mark.skip(reason="no media")
def test_not_started(native_case): pass
''', expected=1)
    assert data["native_summary"] == dict(selected=2, counted=1, warning_cases=1,
                                         outcomes=dict(earlier_failure=1, no_result=1))
    assert data["assertions"]["executed"] == 8
    case = data["cases"][0]
    assert case["outcome"] == "failed"
    assert (folder / case["raw_stdout"]).read_bytes().endswith(b"\r\r\n")
    html = (folder / case["html"]).read_text(encoding="utf-8")
    assert "1. example · Excluded" in html and "2. example · Counted" in html
    assert "Final summary" in html and "8/8 (100%)" in html
    assert "Earlier summary" in html


def test_debug_by_phase_and_case(tmp_path):
    folder, data = report(tmp_path, '''
import logging, pytest

@pytest.fixture
def trace():
    logging.debug("setup message")
    yield
    logging.debug("cleanup message")

def test_debug(trace):
    logging.debug("call <message>")

def test_other(): pass
''')
    case, other = data["cases"]
    log = (folder / case["debug"]).read_text(encoding="utf-8")
    for message in ("setup message", "call <message>", "cleanup message"):
        assert log.count(message) == 1
    assert "message" not in (folder / other["debug"]).read_text()
    page = (folder / case["html"]).read_text(encoding="utf-8")
    marked = page.split("<mark>")[-1].split("</mark>")[0]
    assert "call &lt;message&gt;" in marked and "setup message" not in marked and "cleanup message" not in marked
    start, stop = case["during_test"]["debug"]
    assert b"call <message>" in (folder / case["debug"]).read_bytes()[start:stop]
    assert "during_test" not in other
    assert case["debug"] == json.loads((folder / case["json"]).read_text())["debug"]
    assert case["debug"] in (folder / "summary.md").read_text(encoding="utf-8")


def test_installer_debug_including_startup_error(tmp_path):
    folder, data = report(tmp_path, r'''
from pathlib import Path
from types import SimpleNamespace
import conftest, pytest
from vmtest.hv import vbox

@pytest.fixture(autouse=True)
def fake_vm(monkeypatch, tmp_path, request):
    name = request.node.callspec.params["installer"]
    monkeypatch.setenv("VMTEST_DISPOSABLE", name)
    disk, blank = tmp_path / "test.vdi", tmp_path / "blank"
    disk.touch()
    blank.touch()
    (tmp_path / "test.iso").write_bytes(b"mock media")
    cfg = dict(name=name, disk=disk, disk_template=blank, iso=tmp_path / "test.iso",
               hypervisor="vbox", disposable=True)
    monkeypatch.setattr(conftest, "load_target", lambda target: (target, cfg))
    monkeypatch.setattr(conftest, "SetupReader", SimpleNamespace)
    monkeypatch.setattr(vbox, "restore_vdi", lambda *args: None)
    monkeypatch.setattr(vbox.VBox, "verify_installer", lambda *args, **kwargs: None)
    def command(self, op, *args):
        assert op == "modifyvm"
        Path(args[-1]).write_bytes(name.encode() + b"\x00\xff")
    def boot(self, gui):
        self._configure_serial()
        if name == "ws2003":
            raise TimeoutError("boot")
    monkeypatch.setattr(vbox.VBox, "_vbm", command)
    monkeypatch.setattr(vbox.VBox, "boot", boot)

@pytest.mark.parametrize("installer", ["reactos", "ws2003"], indirect=True)
def test_boot(installer): pass
''', expected=1)
    assert data["totals"] == {"passed": 1, "error": 1}
    for case in data["cases"]:
        path = folder / case["serial"]
        assert path.parent == folder / f"evidence-{case['id']:04d}"
        assert path.read_bytes() == case["target"].encode() + b"\x00\xff"
        assert "Guest debug (COM1)" in (folder / case["html"]).read_text(encoding="utf-8")
        assert "during_test" not in case


def test_debug_after_long_boot_on_failed_test(tmp_path):
    folder, data = report(tmp_path, r'''
from types import SimpleNamespace
import pytest

@pytest.fixture
def installer(case_evidence):
    path = case_evidence / "com1-fake.log"
    path.write_bytes(b"boot\n" * 5000)
    yield SimpleNamespace(serial_log=path), None
    with path.open("ab") as log:
        log.write(b"cleanup\n")

def test_ui(installer):
    with installer[0].serial_log.open("ab") as log:
        log.write(b"guest <trace>\r\n")
    assert False
''', expected=1)
    case, = data["cases"]
    start, stop = case["during_test"]["serial"]
    raw = (folder / case["serial"]).read_bytes()
    assert raw[start:stop] == b"guest <trace>\r\n" and raw[stop:] == b"cleanup\n"
    page = (folder / case["html"]).read_text(encoding="utf-8")
    assert "<mark>guest &lt;trace&gt;\n</mark>cleanup" in page
    assert "During test" in page and case["serial"] in page


def test_session_evidence(tmp_path):
    folder, data = report(tmp_path, '''
from types import SimpleNamespace
from pathlib import Path
import pytest

@pytest.fixture
def installer():
    log = Path("results/serial/guest.log")
    log.parent.mkdir(parents=True)
    log.write_text("COM1")
    print("setup output")
    yield SimpleNamespace(serial_log=log), None
    print("cleanup output")

def test_ui(installer):
    print("call output")
''')
    case, = data["cases"]
    assert data["targets"] == {"reactos": {"passed": 1}}
    assert (folder / case["serial"]).read_text() == "COM1"
    assert (folder / case["stdout"]).read_text().splitlines() == [
        "setup output", "call output", "cleanup output",
    ]
    assert case["serial"] in (folder / "summary.md").read_text(encoding="utf-8")


def test_live_metrics_wrap_without_changing_counts_or_replay():
    from vmtest.html_report import _test_rows
    row = dict(nodeid="vmtests/test_performance.py::test_sustained", test="test_sustained",
               target="reactos", outcome="failed", duration_s=1, html="case.html", json="case.json",
               metrics=dict(sent_packets=89324, short_sends=5738, throughput_mbps=0.018392815306520892))
    live, = _test_rows([row])
    replay, = _test_rows([row], replay=True)
    assert 'class="num checks metrics">sent_packets 89324' in live
    assert 'class="metrics">sent_packets 89324' in replay
    assert 'throughput_mbps 0.018392815306520892' in live
    plain, = _test_rows([dict(row, metrics={})])
    assert 'class="num checks">' in plain


def test_group_results_and_details(tmp_path):
    from vmtest.html_report import _summary
    from datetime import datetime, timezone
    from vmtest.report import RunSummary
    rows = []
    for i, (passed, total, counted) in enumerate([(1, 2, True), (8, 8, True), (7, 7, False), (0, 5, True)]):
        suite = "first" if i < 3 else "second"
        rows.append(dict(id=i, nodeid=f"module::{suite}::test_{i}", test=f"test_{i}", module="module",
                         suite=suite, target="reactos", outcome="failed", duration_s=1,
                         html=f"case-{i}.html", json=f"case-{i}.json", screenshots=["image.png"],
                         during_test={"serial": [0, 12]}, reactos_commit="b"*40,
                         test_source={"url": "https://github.com/org/repo/blob/" + "b"*40 + "/test.c#L1"},
                         native=dict(name="test", category="failed", outcome="failed", warnings=[],
                                     counted=counted, assertions=dict(passed=passed, executed=total))))
    data = RunSummary.summarize(rows, [], datetime.now(timezone.utc), 4, 1)
    data.update(run_id="run-example", page="part-001.html", assertions={})
    html = _summary(tmp_path, data, {("module", "first"): rows[:3], ("module", "second"): rows[3:]})
    assert ">Results</th>" in html
    assert "9/15 (60%)" in html and "9/10 (90%)" in html
    assert html.count("0/5 (0%)") == 2 and "1/2 (50%)" in html and "7/7" not in html
    assert html.count(">Details</a>") == 4 and 'href="case-0.html">Details</a>' in html
    assert all(label not in html for label in (">Source</a>", ">1 frame</a>", ">Debug</a>"))
    assert 'href="part-001.html#module=module&amp;suite=first"' in html
    assert 'href="summary.html">Global summary' in html


def test_categories_distinguish_guest_suites_and_offline_checks():
    from vmtest.html_report import test_kind
    for path, expected in [("ahk", "Applications"), ("core_network", "CORE regressions"),
                           ("apps_a", "Rewind unit"), ("results_server", "Rewind integration"),
                           ("install_wizard", "Installation"), ("router_recovery", "Router"),
                           ("native", "Rewind unit")]:
        assert test_kind(dict(module=f"tests/test_{path}.py", test="test_example")) == expected
    assert test_kind(dict(module="tests/new/test_future.py", target="reactos")) == "Guest integration"
    for suite, label in [("kmtest", "Kernel tests"), ("foo_winetest", "Wine tests"),
                         ("foo_apitest", "API tests"), ("new", "Other native")]:
        assert test_kind(dict(module="tests/test_rostests.py", suite=suite)) == label


def test_native_run_uses_golden_digest_or_groups_independent_boots_by_media():
    from vmtest.report import run_key
    row = dict(target="reactos", snapshot_kind="native", iso_sha256="a"*64)
    assert run_key(dict(row, snapshot_id="b"*64))[4] == "b"*64
    assert run_key(dict(row, snapshot_id="guest-01/ready"))[4] == "a"*64


def test_history_shows_profile_commit_and_expandable_modules(tmp_path):
    from vmtest import run_index
    status = tmp_path / "status"
    status.mkdir()
    sha, job = "d"*40, "e"*64
    (status / "subjects.json").write_text(json.dumps({sha: "Fix <test> " + "x"*130}))
    (status / (job + ".profile.json")).write_text(json.dumps({"profile": "small"}))
    rows = [dict(revision=sha, job=job), dict(revision="", job=None)]
    run_index.annotate(rows, status, "example/os")
    assert rows[0]["profile"] == "small"
    assert rows[0]["commit_url"] == f"https://github.com/example/os/commit/{sha}"
    assert rows[0]["subject"].startswith("Fix <test>")
    assert "profile" not in rows[1] and "subject" not in rows[1]
    page = run_index.index_page(rows)
    assert "Fix <test>" not in page
    assert "module-list" in page and "OS / VM settings" not in page
    assert "run.profile||'Not recorded'" in page
    assert "run.profile.toLowerCase()" not in page
    assert page.count("indexRuns();") == 2


def test_history_boot_error_uses_only_matching_staged_cd(tmp_path):
    from vmtest.run_index import _record
    run = tmp_path / "run-global-isolated-batch"
    work = tmp_path / "isolated-batch"
    source = tmp_path / "run-worker"
    for path in (run, work, source):
        path.mkdir()
    (run / "summary.html").touch()
    (work / "stage.json").write_text(json.dumps(dict(iso_sha256="a"*64, reactos_commit="b"*40)))
    case = dict(target="reactos", nodeid="tests/test_rostests.py::test_x", source_run=source.name,
                suite="Suite", html="case-0001.html", duration_s=0, outcome="error")
    data = dict(target="reactos", started_utc="2026-12-27T00:00:00Z", duration_s=1, cases=[case], status="error")
    for digest in ("c"*64, "a"*64):
        (source / "workers.json").write_text(json.dumps(dict(iso_sha256=digest, job_id="d"*64)))
        row = _record(run, data)
        assert row["revision"] == ("b"*40 if digest=="a"*64 else "")


def test_compare_assertion_changes_even_when_status_unchanged():
    from vmtest.run_index import _SCRIPT
    import pytest
    node = shutil.which("node")
    if not node:
        pytest.skip("Node unavailable")
    js = "const runs=[];" + _SCRIPT.partition("function element(")[0] + """
const assert=require('node:assert/strict');
const a={outcome:'failed',rate:'8/10 (80%)'}, b={...a,rate:'7/10 (70%)'};
assert.equal(change(a,b),'Results changed');
assert.equal(change(a,{...a}),'Unchanged');
assert.equal(change(a,{...a,outcome:'passed'}),'Recovery');
assert.equal(change(a,{...a,time:3.2}),'Unchanged');
"""
    subprocess.run([node,"-e",js],check=True,timeout=10)
