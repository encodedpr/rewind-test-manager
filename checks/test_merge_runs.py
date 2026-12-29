"""Combine local run evidence without booting a VM."""
import json
from pathlib import Path
import re
import subprocess
import sys
from urllib.parse import unquote

from test_summary import report


def invoke(out, *runs):
    script = Path(__file__).resolve().parents[1] / "scripts/merge_runs.py"
    return subprocess.run([sys.executable, "-B", script, out, *runs],
                          capture_output=True, text=True, timeout=30)


def test_merge_links_and_recounts_cases(tmp_path):
    prior, _ = report(tmp_path, "def test_first(): pass\ndef test_second(): pass")
    first, a = report(tmp_path, "def test_first(): print('log contents')")
    second, b = report(tmp_path, """
def test_second(case_evidence, request):
    (case_evidence / "final image.png").write_bytes(b"screen")
    from vmtest.live import write_case_debug
    row = request.config.pluginmanager.get_plugin("vmtest-results").cases[request.node]
    write_case_debug(case_evidence, b"boot " * 7000, b"debug message", row)
    assert False
test_second.application_case = "ReactOS/Paint", "1.SaveScreenShot"
""", expected=1)
    for folder, data in ((first, a), (second, b)):
        data.update(started_utc=a["started_utc"], duration_s=5.0)
        (folder / "summary.json").write_text(json.dumps(data))
    out = first.parent / "run-global"
    (second / "scratch.qcow2").touch()
    result = invoke(out, first, second)
    assert result.returncode == 0, result.stderr
    assert not list(out.rglob("*.qcow2"))
    data = json.loads((out / "summary.json").read_text(encoding="utf8"))
    assert data["status"] == "failed" and data["totals"] == {"passed": 1, "failed": 1}
    assert data["duration_s"] == 5.0
    assert data["comparison"]["previous"] == prior.name
    assert data["comparison"]["regressions"] == ["test_sample.py::test_second"]
    assert [(out / p).resolve() for p in data["sources"]] == [first / "summary.html", second / "summary.html"]
    summary_page = (out / "summary.html").read_text(encoding="utf8")
    for path in data["sources"]:
        assert f'href="{path}"' in summary_page
    suites = data["modules"]["test_sample.py"]["suites"]
    assert suites["Functions"]["tests"] == [1] and suites["Paint"]["tests"] == [2]
    one, two = data["cases"]
    assert one["source_id"] == two["source_id"] == 1
    assert "log contents" in (out / one["stdout"]).read_text()
    assert (out / two["screenshots"][0]).read_bytes() == b"screen"
    assert (out / two["serial"]).read_bytes() == b"boot " * 7000 + b"debug message"
    assert two["during_test"]["serial"] == [35000, 35013]
    page = (out / two["html"]).read_text(encoding="utf8")
    assert 'boot <mark>debug message</mark>' in page
    assert f'href="{two["serial"]}">Open full file' in page
    assert 'final%20image.png' in (out / two["html"]).read_text(encoding="utf8")
    for file in out.glob("*.html"):
        for href in re.findall(r'(?:src|href)="([^"]+)"', file.read_text(encoding="utf8")):
            assert (out / unquote(href.partition("#")[0])).exists(), href
    assert invoke(out, first, second).returncode != 0


def test_batch_history_groups_by_os_build_and_snapshot(tmp_path, monkeypatch):
    from vmtest.run_index import index_runs
    first, data = report(tmp_path, "\n".join(f"def test_case_{i}(): pass" for i in range(7)))
    for i, row in enumerate(data["cases"]):
        row.update(target="reactos", reactos_commit="a"*40, worker=f"guest-{i:02d}",
                   runner=dict(name="Native", hypervisor="QEMU", memory_mb="1024", worker=f"guest-{i:02d}"))
        if i < 4:
            row.update(native_selected=True, snapshot_kind="native", snapshot_id=f"guest-{i}/ready",
                       iso_sha256="b"*64, disk_filesystem="FAT32")
        else:
            row.update(snapshot_kind="installed", snapshot_id="c"*64)
    data["cases"][2]["runner"]["memory_mb"] = "2048"
    data["cases"][3]["reactos_commit"] = "d"*40
    data["cases"][6].update(target="ws2003", os_version="Server 2003 SP2")
    del data["cases"][6]["reactos_commit"]
    (first / "summary.json").write_text(json.dumps(data))
    out = first.parent / "run-global-grouped"
    result = invoke(out, first)
    assert result.returncode == 0, result.stderr
    read = Path.read_text

    def read_once(path, *args, **kwargs):
        assert path != first / "summary.json", "Already included in the merged report"
        return read(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read_once)
    history = index_runs(out.parent)
    assert sorted(len(r["cases"]) for r in history) == [1, 1, 1, 2, 2]
    assert len({r["id"] for r in history}) == 5
    assert {r["revision"] for r in history} == {"a"*40, "d"*40, ""}
    for run in history:
        assert run["folder"] == out.name
        html = (out / run["page"]).read_text(encoding="utf8")
        assert all(c["page"] in html for c in run["cases"])
        assert html.count('data-outcome="passed"') == len(run["cases"])
    assert "Server 2003 SP2" in (out / "summary.html").read_text(encoding="utf8")


def test_merge_rejects_repeated_cases_and_escaped_evidence(tmp_path):
    folder, data = report(tmp_path, "def test_once(): pass")
    out = folder.parent / "run-global"
    assert "Duplicate test" in invoke(out, folder, folder).stderr
    assert not out.exists()
    data["cases"][0]["debug"] = "../../test_sample.py"
    (folder / "summary.json").write_text(json.dumps(data))
    assert "Evidence outside results" in invoke(out, folder).stderr
    assert not out.exists()


def test_same_node_can_run_on_two_desktop_snapshots(tmp_path):
    code = """
import json, pytest
@pytest.fixture
def ahk_guest(case_evidence):
    root = case_evidence / 'guest'
    root.mkdir()
    (root / 'media.json').write_text(json.dumps({'baseline_sha256': 'TOKEN'*64,
        'base_sha256': 'c'*64, 'sha256': 'a'*64, 'disk_filesystem': 'FAT32'}))
def test_same(ahk_guest): pass
"""
    first, a = report(tmp_path, code.replace("TOKEN", "a"))
    second, b = report(tmp_path, code.replace("TOKEN", "b"))
    assert a["cases"][0]["snapshot_id"] != b["cases"][0]["snapshot_id"]
    out = first.parent / "run-global-test"
    result = invoke(out, first, second)
    assert result.returncode == 0, result.stderr
    data = json.loads((out / "summary.json").read_text(encoding="utf8"))
    assert [run["snapshot_id"] for run in data["runs"]] == ["a"*64, "b"*64]


def test_merge_preserves_collection_errors(tmp_path):
    failed, _ = report(tmp_path, "raise RuntimeError('collection issue')", expected=2)
    out = failed.parent / "run-global"
    result = invoke(out, failed)
    assert result.returncode == 0, result.stderr
    data = json.loads((out / "summary.json").read_text(encoding="utf8"))
    assert data["status"] == "failed" and data["exit_code"] == 2
    assert "collection issue" in (out / data["collection_errors"][0]).read_text(encoding="utf8")


def test_missing_apps_stay_with_their_workers_single_baseline():
    from vmtest.report import snapshot_runs
    base = dict(module="tests/test_ahk.py", suite="Demo", test="test_setup", target="ws2003", source_run="a")
    cases = [dict(base, id=1, outcome="skipped"), dict(base, id=2, outcome="passed",
                 snapshot_kind="installed", snapshot_id="f"*64)]
    data = dict(run_id="combined", cases=cases, collection_errors=[],
                sessions={"a": dict(started_utc="2026-01-01T00:00:00+00:00", duration_s=1)})
    assert [part["case_ids"] for part in snapshot_runs(data)] == [[1, 2]]
    assert "snapshot_id" not in cases[0]
    cases.append(dict(cases[1], id=3, snapshot_id="a"*64))
    assert [part["case_ids"] for part in snapshot_runs(data)] == [[2], [3]]
    assert data["cases"][0]["outcome"] == "skipped"
    cases[1]["outcome"] = "skipped"
    assert [part["case_ids"] for part in snapshot_runs(data)] == [[2], [3]]
