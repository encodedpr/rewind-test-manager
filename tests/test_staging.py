"""Host-only staging checks using small media stand-ins."""
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import pack_rostests as stage


def test_linux_single_build_dispatch(tmp_path, monkeypatch):
    build = tmp_path / "output"
    tool = build / "host-tools/bin/mkisofs"
    tool.parent.mkdir(parents=True)
    tool.touch()
    (build / "CMakeCache.txt").write_text("ENABLE_ROSTESTS:BOOL=ON\n")
    boot = build / "boot"
    boot.mkdir()
    exe = build / "kmtest.exe"
    exe.write_bytes(b"guest")
    (boot / "livecd.Debug.lst").write_text(
        f"reactos/system32/userinit.exe=unused\nreactos/bin/kmtest.exe={exe}\n")
    (boot / "bootcd.Debug.lst").write_text("".join(
        f"loader/{name}={exe}\n" for name in ["isoboot.bin", "freeldr.sys", "rosload.exe"]))
    monkeypatch.setattr(stage, "build_identity", lambda _: ("build", "c" * 40))
    monkeypatch.setattr(stage, "catalog", lambda: dict(
        reactos_commit="c" * 40, suites={"kmtest.exe": ["Public", "-Hidden"]}, drops={}))
    calls = []

    def run(command, **kwargs):
        calls.append(command[0])
        Path(command[command.index("-o") + 1]).write_bytes(b"image")

    monkeypatch.setattr(stage.subprocess, "run", run)
    out = tmp_path / "cd"
    cfg = tmp_path / "slow.toml"
    cfg.write_text('[rostests]\nslow_cases=["kmtest.exe:Public"]\nslow_guest_timeout_s=180\nslow_case_timeout_s=210\n')
    monkeypatch.setenv("VMTEST_ROSTESTS_CONFIG", str(cfg))
    iso = stage.pack(build, build, out, all_visible=True)
    assert "180000UL" in (out / "cases.h").read_text()
    assert json.loads((out / "build.json").read_text())["slow_cases"] == ["kmtest.exe:Public"]
    assert calls == ["i686-w64-mingw32-gcc", tool]
    assert (out / "live.lst").read_text().count("reactos/bin/kmtest.exe=") == 1
    metadata = json.loads((out / "build.json").read_text())
    assert metadata["dispatch"] and metadata["cases"] == ["kmtest.exe:Public"]
    assert metadata["sha256"][iso.name] == stage.sha256(iso)


def test_stage_reuses_only_verified_media(tmp_path, monkeypatch):
    stock = tmp_path / "stock"
    boot = stock / "boot"
    boot.mkdir(parents=True)
    tool = stock / "host-tools/bin/mkisofs.exe"
    tool.parent.mkdir(parents=True)
    tool.write_bytes(b"tool")
    module = stock / "shell32.dll"
    module.write_bytes(b"OS")
    (boot / "livecd.Debug.lst").write_text(
        f"reactos/system32/userinit.exe=unused\nreactos/system32/shell32.dll={module}\n")
    (boot / "bootcd.Debug.lst").write_text("".join(
        f"loader/{name}={module}\n" for name in ["isoboot.bin", "freeldr.sys", "rosload.exe"]))
    monkeypatch.setattr(stage, "build_identity", lambda _: ("build", "c" * 40))
    apps = tmp_path / "apps"
    apps.mkdir()
    calls = []

    def build(command, **kwargs):
        calls.append(command[0])
        Path(command[command.index("-o") + 1]).write_bytes(b"image")

    monkeypatch.setattr(stage.subprocess, "run", build)

    def prepare():
        return stage.pack(stock, stock, tmp_path / "cache", ahk=True, apps=apps, reuse=True)

    first = prepare()
    calls.clear()
    module.touch()
    assert prepare() == first and not calls
    module.write_bytes(b"changed OS")
    second = prepare()
    assert second != first and first.exists()
    (apps / "new.exe").write_bytes(b"package")
    third = prepare()
    assert third != second
    third.write_bytes(b"broken")
    fourth = prepare()
    assert fourth != third and fourth.read_bytes() == b"image"
    fourth.with_name("build.json").write_text("{}")
    assert prepare() != fourth


def test_desktop_cache_needs_isolation_and_correct_disk(tmp_path):
    from run_all import verified_snapshot
    guest = tmp_path / "guest"
    guest.mkdir()
    disk = guest / "scratch.qcow2"
    disk.write_bytes(b"snapshot")
    proof = dict(iso_sha256="cd", sha256=stage.sha256(disk),
                 marker_created=True, marker_absent_after_restore=False)
    path = tmp_path / "isolation.json"
    path.write_text(json.dumps(proof))
    assert not verified_snapshot(tmp_path, "cd")
    proof["marker_absent_after_restore"] = True
    path.write_text(json.dumps(proof))
    assert not verified_snapshot(tmp_path, "cd")
    (guest / "media.json").write_text(json.dumps({"disk_filesystem": "FAT16"}))
    assert not verified_snapshot(tmp_path, "cd")
    (guest / "media.json").write_text(json.dumps({"disk_filesystem": "FAT32"}))
    assert not verified_snapshot(tmp_path, "cd")
    (guest / "snapshot-boot.log").write_bytes(b"fresh desktop boot")
    assert verified_snapshot(tmp_path, "cd") == proof["sha256"]
    assert not verified_snapshot(tmp_path, "new")
    disk.write_bytes(b"bad")
    assert not verified_snapshot(tmp_path, "cd")


def test_partition_restores_in_desktop_workers():
    from run_all import partitions
    cases = ["a", "b", "c", "d", "e", "f", "g"]
    groups = partitions(cases, 4)
    assert len(groups) == 4
    assert sorted(node for group in groups for node in group) == cases
    assert partitions(["a"], 4) == [["a"]]
    assert partitions([], 4) == []


def test_desktop_routing_uses_case_metadata(monkeypatch):
    from types import SimpleNamespace
    import run_all
    from vmtest import applications
    monkeypatch.setitem(applications.CATALOG, "suites", {"app": {"exe": "setup.exe"}, "builtin": {}})
    items = [SimpleNamespace(nodeid=node, obj=SimpleNamespace(application_case=(key, "check")))
             for node, key in [("TestNew::test_x", "builtin"), ("TestClipboard::test_y", "app")]]
    selection = run_all.DesktopSelection()
    selection.pytest_collection_finish(SimpleNamespace(items=items))
    assert selection.live == ["TestNew::test_x"]
    assert selection.installed == ["TestClipboard::test_y"]
    selection = run_all.DesktopSelection(["builtin"])
    selection.pytest_collection_finish(SimpleNamespace(items=items))
    assert selection.installed == [] and selection.live == ["TestNew::test_x"]


def test_batch_passes_private_inputs_only_to_desktop_workers(monkeypatch, tmp_path):
    import run_all
    import secrets
    import os
    variable = "VMTEST_VNC_PASSWORD"
    secret = secrets.token_hex()
    monkeypatch.setenv(variable, secret)
    monkeypatch.setenv("VMTEST_OTHER_PASSWORD", secrets.token_hex())
    inputs = run_all.take_desktop_inputs()
    assert variable not in os.environ and list(inputs) == [variable]

    def select(args, plugins):
        plugins[0].installed, plugins[0].live = ["example"], []
        return 0

    monkeypatch.setattr(run_all.pytest, "main", select)
    monkeypatch.setattr(run_all, "pytest_run", lambda work, name, nodes, **env: env)
    env, = run_all.desktop_runs(tmp_path, {"desktop": "test.iso"}, 1, inputs)
    assert env["VMTEST_WORKER"] == "desktop-1" and env[variable] == secret


def test_download_only_pinned_missing_files(tmp_path, monkeypatch):
    import hashlib
    import io
    import download_apps as downloads
    url = "https://example.invalid/setup.exe"
    digest = hashlib.sha256(b"installer").hexdigest()
    manifest = tmp_path / "files.txt"
    manifest.write_text(f"{digest} | App 1.exe | {url}\n- | App 2.exe | -\n")
    folder = tmp_path / "apps"
    calls = []
    def fetch(url, timeout):
        calls.append(url)
        return io.BytesIO(b"installer")
    monkeypatch.setattr(downloads.CLIENT, "open", fetch)
    assert downloads.sync(manifest, folder) == {"App 1.exe": "downloaded", "App 2.exe": "manual"}
    assert downloads.sync(manifest, folder)["App 1.exe"] == "verified"
    assert calls == [url]
    manifest.write_text(f"{'0'*64} | Other.exe | {url}\n")
    assert downloads.sync(manifest, folder)["Other.exe"] == "hash mismatch"
    assert list(folder.iterdir()) == [folder / "App 1.exe"]
    for name in ("../bad", "a:stream", "bad\\path", "NUL.exe"):
        manifest.write_text(f"{digest} | {name} | {url}\n")
        with pytest.raises(ValueError):
            downloads.sync(manifest, folder)


def test_target_profiles_are_separate():
    from run_all import target_profile
    config = {"stock": "x86", "qemu": "i386.exe", "target": {
        "ros-amd64": {"stock": "x64", "tests": "x64", "qemu": "x64.exe"},
        "w2k3": {"installed": "windows.toml", "desktop_iso": "apps.iso"}}}
    assert target_profile(config, "ros-amd64")["arch"] == "amd64"
    assert target_profile(config, "w2k3")["installed"] == "windows.toml"
    assert target_profile(config, "reactos")["stock"] == "x86"
    with pytest.raises(ValueError):
        target_profile({}, "w2k3")


@pytest.mark.parametrize("target", ["reactos", "ros-amd64", "w2k3"])
@pytest.mark.parametrize("path", ["", "absent.iso", "empty.iso", "disk.raw"])
def test_no_target_triggered_without_an_iso(tmp_path, monkeypatch, target, path, capsys):
    import run_all
    (tmp_path / "empty.iso").touch()
    (tmp_path / "disk.raw").write_bytes(b"not a CD")
    config = tmp_path / "lab.toml"
    key = "desktop_iso" if target == "w2k3" else "iso"
    config.write_text(f"[target.{target}]\n{key}='{path}'\ninstalled='profile.toml'\n")
    monkeypatch.setattr(run_all, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(sys, "argv", ["run_all.py", str(config), "--target", target])
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(run_all, "stage", lambda *a: pytest.fail("should not stage"))
    assert run_all.main() == 0
    assert "Skipping" in capsys.readouterr().out
    assert not (tmp_path / "results").exists()


def test_named_profile_honors_enabled_and_requires_own_media(tmp_path, monkeypatch, capsys):
    import json
    import sys
    import run_all
    from vmtest import admin
    monkeypatch.setenv("VMTEST_ARCH", "i386")
    cfg = admin.defaults()
    (tmp_path / "settings").mkdir()
    config = tmp_path / "lab.toml"
    config.write_text('iso="elsewhere.iso"\n[target.w2k3]\ninstalled="verified.toml"\n')
    monkeypatch.setattr(sys, "argv", ["run_all.py", str(config), "--deployment", str(tmp_path), "--profile", "w2k3"])
    monkeypatch.setattr(run_all, "stage", lambda *a: pytest.fail("missing media"))
    monkeypatch.chdir(tmp_path)
    for enabled in (False, True):
        cfg["targets"]["w2k3"]["enabled"] = enabled
        (tmp_path / admin.CONFIG).write_text(json.dumps(cfg))
        assert run_all.main() == 0
        assert ("desktop_iso" if enabled else "disabled") in capsys.readouterr().out


def test_retry_cd_normalizes_dates_without_changing_file_data(tmp_path):
    from datetime import datetime
    from struct import pack_into
    sector = 2048
    raw = bytearray(21 * sector)
    root = 19 * sector
    for index, kind in [(16, 1), (17, 255)]:
        raw[index * sector:index * sector + 6] = bytes([kind]) + b"CD001"
    pack_into("<I", raw, 16 * sector + 158, 19)
    pack_into("<I", raw, 16 * sector + 166, sector)
    raw[18 * sector:18 * sector + 4] = b"MKI "
    raw[root - 1] = 1
    raw[root] = 34
    raw[root + 25] = 2
    pack_into("<I", raw, root + 2, 19)
    pack_into("<I", raw, root + 10, sector)
    file = tmp_path / "test.iso"
    def pack(tick, payload):
        raw[16 * sector + 814] = raw[18 * sector + 6] = raw[root + 21] = tick
        raw[-1] = payload
        file.write_bytes(raw)
        stage.stamp_cd(file, datetime(2026, 12, 28))
        final = file.read_bytes()
        assert int.from_bytes(final[root-3:root], "big") == sum(final[16 * sector:17 * sector])
        return stage.sha256(file)
    assert pack(1, 10) == pack(2, 10) != pack(2, 11)


def test_managed_packages_require_pinned_hash(tmp_path):
    manifest = tmp_path / "packages.txt"
    exe = tmp_path / "sample.exe"
    exe.write_bytes(b"installer")
    manifest.write_text(stage.sha256(exe)+" | sample.exe | https://example.org/a\n- | manual.exe | -\n")
    (tmp_path / "manual.exe").touch()
    assert stage.verified_packages(tmp_path, manifest) == {"Apps/sample.exe": exe}
    exe.write_bytes(b"changed")
    assert not stage.verified_packages(tmp_path, manifest)


@pytest.mark.parametrize("paths", [["base/services/dnsd/service.c"], ["dns/a.c", "dhcp/b.c"]])
def test_network_replay_is_private_and_separate(tmp_path, monkeypatch, paths):
    import run_all
    from merge_runs import collect
    from vmtest.history import summaries
    suite = tmp_path / "external"
    (suite / "tests").mkdir(parents=True)
    (suite / "routerqa").mkdir()
    (tmp_path / "evidence").mkdir()
    (suite / "pyproject.toml").write_text('[tool.pytest.ini_options]\naddopts="-p no:cacheprovider"\n')
    (suite / "conftest.py").write_text("""
def pytest_addoption(parser):
    for key in ("source", "base", "replay"):
        parser.addoption("--router-" + key)
    parser.addoption("--router-changed", action="append")
""")
    (suite / "tests/test_live.py").write_text("def test_live_services(): raise AssertionError('live trial')")
    (suite / "tests/test_matrix.py").write_text("""
import os
from pathlib import Path
def test_safe(pytestconfig, request):
    request.node.user_properties.extend([
        ("rewind_module", "Platform"), ("rewind_suite", "Shell & UI"),
        ("rewind_status", "failed"), ("rewind_metrics", '{"latency_ms":2.5,"loss_pct":0}'),
        ("private_note", "fixture contents")])
    assert os.getenv("ROUTER_QA_LIVE") == "0" and not os.getenv("ROUTER_QA_IMAGE")
    assert Path(pytestconfig.getoption("--router-source")).name == 'external'
    assert Path(pytestconfig.getoption("--router-replay")).name == 'evidence'
    assert pytestconfig.getoption("--router-base") == 'HEAD'
    assert pytestconfig.getoption("--router-changed") == EXPECTED
def test_fails():
    assert False, 'fixture contents must stay private'
""".replace("EXPECTED", repr(paths)))
    config = tmp_path / "lab.toml"
    config.write_text('results="reports"\n[networking]\nsuite="external"\nreplay="evidence"\nsource="external"\n')
    monkeypatch.setenv("ROUTER_QA_LIVE", "1")
    monkeypatch.setenv("ROUTER_QA_IMAGE", "private.img")
    monkeypatch.setenv("PYTEST_ADDOPTS", "--help")
    monkeypatch.setattr(sys, "argv", ["run_all.py", str(config), "--networking-replay",
        "--router-base", "HEAD", *[arg for path in paths for arg in ("--router-changed", path)]])
    assert run_all.main() == 1
    folder, = (tmp_path / "reports").glob("replay-*")
    data = json.loads((folder / "summary.json").read_bytes())
    assert data["replay"] and data["mode"] == "replay" and data["comparison"] is None
    assert data["selection"]["changed_paths"] == len(paths)
    # A DNS edit still runs both the platform case and the networking case.
    assert data["totals"] == {"passed":1, "failed":1}
    assert "Matrix" in data["modules"]["Networking"]["suites"]
    assert data["modules"]["Platform"]["suites"]["Shell & UI"]["totals"] == {"passed":1}
    archived = json.loads((folder / "case-0001.json").read_bytes())
    assert archived["outcome"] == "passed" and archived["historical_status"] == "failed"
    assert archived["test_kind"] == "Offline replay"
    assert archived["metrics"] == {"latency_ms":2.5,"loss_pct":0}
    assert "historical_status" not in data["cases"][1]
    for report in ("summary.html", "case-0001.html", "summary.md"):
        text = (folder / report).read_text(encoding="utf8")
        assert "Original status" in text and "latency_ms" in text and "2.5" in text
    assert "reactos_commit" not in data and not list(summaries(folder.parent))
    for report in ("summary.html", "case-0001.html", "case-0002.html"):
        assert "Historical replay" in (folder / report).read_text(encoding="utf8")
    assert all(b"fixture contents" not in f.read_bytes() for f in folder.glob("*") if f.is_file())
    with pytest.raises(ValueError, match="replay"):
        collect(folder.parent / "other", [folder])


@pytest.mark.parametrize("key,value", [
    ("status", "green"), ("module", "tests/test_rostests.py"), ("suite", "one::two"),
    ("metrics", "[]"), ("metrics", '{"rate":NaN}'), ("metrics", '{"bytes":true}'),
    ("metrics", '{"delay":"private contents"}'), ("metrics", '{"rate":1e999}')])
def test_replay_rejects_invalid_metadata(key, value):
    from xml.etree import ElementTree as xml
    from run_all import replay_properties
    case = xml.Element("testcase")
    xml.SubElement(xml.SubElement(case, "properties"), "property", name="rewind_"+key, value=value)
    with pytest.raises(ValueError):
        replay_properties(case)


@pytest.mark.parametrize("comparison", [[], ["--router-changed","README.md"],
                                         ["--router-source",".","--router-base","HEAD"]])
def test_replay_respects_external_infrastructure_selection(tmp_path, monkeypatch, comparison):
    import run_all
    suite = tmp_path / "external"
    (suite / "tests").mkdir(parents=True)
    (suite / "routerqa").mkdir()
    (tmp_path / "evidence").mkdir()
    (suite / "pyproject.toml").write_text("[tool.pytest.ini_options]\n")
    (suite / "conftest.py").write_text("""
def pytest_addoption(parser):
    for key in ("source", "base", "replay", "changed"):
        parser.addoption("--router-" + key)

def pytest_collection_modifyitems(config, items):
    # Stand in for the external suite's clean diff and docs-only decisions.
    if config.getoption("--router-source") or config.getoption("--router-changed") == "README.md":
        items[:] = [item for item in items if item.name == "test_infrastructure"]
""")
    (suite / "tests/test_selection.py").write_text(
        "def test_infrastructure(): pass\ndef test_offline_case(): pass\n")
    config = tmp_path / "lab.toml"
    config.write_text('results="reports"\n[networking]\nsuite="external"\nreplay="evidence"\n')
    monkeypatch.setattr(sys, "argv", ["run_all.py", str(config), "--networking-replay", *comparison])
    assert run_all.main() == 0
    report, = (tmp_path / "reports").glob("replay-*/summary.json")
    cases = json.loads(report.read_bytes())["cases"]
    expected = {"test_infrastructure"} if comparison else {"test_infrastructure", "test_offline_case"}
    assert {case["test"] for case in cases} == expected


def test_networking_live_is_explicit_and_never_reads_replay(tmp_path, monkeypatch):
    import run_all
    suite = tmp_path / "external"
    (suite / "vmtests").mkdir(parents=True)
    (suite / "routerqa").mkdir()
    (suite / "pyproject.toml").touch()
    (suite / "vmtests/test_platform.py").write_text("""
import os, pytest
from pathlib import Path

def test_live(request):
    assert 'ROUTER_REPLAY' not in os.environ and os.environ['ROUTER_QA_LIVE'] == '1'
    assert Path(os.environ['ROUTER_QA_CONFIG']).is_file()
    assert not list(Path(os.environ['ROUTER_QA_OUTPUT']).iterdir())
    request.node.user_properties.extend([('rewind_module','Platform'), ('rewind_suite','Clock'),
                                         ('rewind_metrics','{"ticks":5}')])

def test_blocked():
    pytest.skip('missing guest')
""")
    config = tmp_path / "lab.toml"
    config.write_text('results="reports"\n[networking]\nsuite="external"\nlive_config="live.toml"')
    monkeypatch.setenv("ROUTER_REPLAY", "old")
    monkeypatch.setattr(sys, "argv", ["run_all.py", str(config), "--networking-live"])
    with pytest.raises(SystemExit):
        run_all.main()
    (tmp_path / "live.toml").touch()
    assert run_all.main() == 0
    report, = (tmp_path / "reports").glob("live-networking-*/summary.json")
    data = json.loads(report.read_bytes())
    assert data["mode"] == "live" and not data["replay"]
    assert data["cases"][0]["metrics"] == {"ticks":5}
    assert data["cases"][1]["outcome"] == "skipped"
    assert "Historical replay" not in report.with_suffix(".html").read_text(encoding="utf8")


def test_native_probe_sources_are_visible_inside_builder():
    root = stage.LAUNCHER.parents[1]
    mounts = (root / "deploy/build/build.sh").read_text()
    shipped = (root / "deploy/source-files.txt").read_text().splitlines()
    assert "$root/ci/tests/rostests:/ci/tests/rostests:ro" in mounts
    for path in stage.NETWORK_SOURCES:
        assert path.is_relative_to(root / "tests/rostests")
        assert path.is_file() and path.relative_to(root).as_posix() in shipped
