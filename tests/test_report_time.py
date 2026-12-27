"""Time columns, filtering and worker navigation in the per-run report."""
from datetime import datetime, timezone
import re
import shutil
import subprocess

import pytest

from vmtest.html_report import _FILTER, case_seconds, report_pages
from vmtest.report import RunSummary


def pages(tmp_path, **extra):
    rows = []
    for number, (module, suite, outcome, duration) in enumerate([
        ("alpha", "one", "passed", 99), ("beta", "one", "passed", 0),
        ("alpha", "two", "skipped", .25), ("alpha", "one", "passed", 2),
        ("gamma", "two", "not_run", 5),
    ], 1):
        rows.append(dict(id=number, module=module, suite=suite, test=f"test_{number}",
                         target="reactos", nodeid=f"{module}::{suite}::test_{number}",
                         duration_s=duration, outcome=outcome, json=f"case-{number:04}.json",
                         html=f"case-{number:04}.html", screenshots=[]))
    rows[0].update(worker_duration_s=1.25, **extra)
    data = RunSummary.summarize(rows, [], datetime.now(timezone.utc), 3, 0)
    data.update(assertions={}, run_id="run-example")
    return dict(report_pages(tmp_path, data))


def test_elapsed_and_nested_time_totals(tmp_path):
    report = pages(tmp_path)
    html = report["summary.html"]
    assert "Elapsed 3.00 s" in html and ">Time taken</th>" in html
    assert re.findall('<td class="num">([^<]+)</td>', html) == [
        "3.50 s", "250.0 ms", "250.0 ms", "3.25 s", "1.25 s", "2.00 s",
        "—", "—", "—", "0.0 ms", "0.0 ms", "0.0 ms"]
    assert "Time taken 1.25 s" in report["case-0001.html"]
    assert "Time taken —" in report["case-0005.html"]


def test_missing_and_bad_worker_timing():
    assert case_seconds({"outcome": "passed"}) is None
    for missing in (None, -1, float("nan"), float("inf"), False, "2"):
        assert case_seconds(dict(outcome="failed", worker_duration_s=missing, duration_s=3)) == 3
    assert case_seconds(dict(outcome="passed", worker_duration_s=0, duration_s=3)) == 0


def test_worker_link_uses_original_id_and_only_validated_components(tmp_path):
    job = "b" * 64
    fields = dict(job_id=job, worker="guest-01", live_id=14)
    page = pages(tmp_path, **fields)["case-0001.html"]
    assert f'href="/workers/{job}/guest-01/14"' in page and "location.protocol" in page
    for bad in (dict(job_id="a/b"), dict(worker="guest-01/../2"), dict(live_id="../3")):
        assert "/workers/" not in pages(tmp_path, **(fields | bad))["case-0001.html"]


def test_filtered_totals_keep_untimed_cases_and_hide_empty_groups():
    node = shutil.which("node")
    if not node:
        pytest.skip("Optional JavaScript check requires Node.js")
    script = _FILTER.partition("const form=")[0] + """
const assert=require('node:assert/strict');
const group=(module,suite)=>({dataset:{module,suite},checks:{},querySelector(s){return s==='.checks'?this.checks:this}});
const a=group('a'), one=group('a','a::one'), two=group('a','a::two'), b=group('b');
const rows=[{parentElement:one,dataset:{seconds:'1.25',passed:'1',total:'2'}},{parentElement:two,dataset:{}},
            {parentElement:one,dataset:{seconds:'20',passed:'2',total:'2'},hidden:true}];
updateTimes(rows,[a,one,two,b]);
assert.deepEqual([a.textContent,one.textContent,two.textContent,b.hidden],['1.25 s','1.25 s','—',true]);
assert.equal(a.checks.textContent,'1/2 (50%)');
rows[0].hidden=true;
updateTimes(rows,[a,one,two,b]);
assert.equal(a.checks.textContent,'\u2014');
assert.deepEqual([a.textContent,one.hidden,two.hidden],['—',true,false]);
"""
    subprocess.run([node, "-e", script], check=True, timeout=10)


def test_native_modules_and_expandable_groups(tmp_path):
    from vmtest.html_report import report_group
    for suite, expected in [("kmtest", "kmtests"), ("crt_apitest", "apitests"),
                            ("crt_winetest", "winetests"), ("rtl_unittest", "rostests")]:
        assert report_group(dict(module="tests/test_rostests.py", suite=suite, test="test_a")) == (expected, suite)
    page = pages(tmp_path)["summary.html"]
    assert page.count('class="toggle"') == 7
    assert "aria-expanded" in page and "Collapse all" in page and "Expand all" in page


def test_router_skips_have_no_invented_target(monkeypatch):
    from types import SimpleNamespace
    from vmtest.report import _target
    item = SimpleNamespace(fixturenames=("target", "run_dir", "observed"))
    monkeypatch.delenv("VMTEST_TARGET", raising=False)
    assert _target(item) == "unselected"
    monkeypatch.setenv("VMTEST_TARGET", "stock")
    assert _target(item) == "stock"


def test_custom_results_directory_and_native_totals(tmp_path, monkeypatch):
    monkeypatch.setenv("VMTEST_RESULTS", str(tmp_path / "custom" / "runs"))
    run = RunSummary(tmp_path)
    assert run.directory.parent == tmp_path / "custom" / "runs"
    cases = [dict(id=i, target="reactos-amd64", outcome="passed", module="tests/test_rostests.py",
                  suite=s, test="test_main") for i, s in enumerate(["foo_apitest", "kmtest", "foo_winetest", "foo"])]
    result = run.summarize(cases, [], run.started, 1, 0)
    assert set(result["modules"]) == {"apitests", "kmtests", "winetests", "rostests"}
    assert all(m["totals"]["passed"] == 1 for m in result["modules"].values())
