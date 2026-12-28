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
