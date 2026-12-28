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
    monkeypatch.setattr(job, "finish", lambda output, runs: 0)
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


def test_merge_keeps_native_inputs_out_of_host_run(image, harness, monkeypatch):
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
