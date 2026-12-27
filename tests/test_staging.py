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
    iso = stage.pack(build, build, out, all_visible=True)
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
