"""Offline examples of the Wine and kernel test summary formats."""

import json

import pytest

from vmtest.drivers.native import classify_native


WINE = b"version: 8 tests executed (2 marked as todo, 0 failures), 3 skipped.\r\n"
KMT = b"KeEvent: 5 tests executed (0 marked as todo, 1 failures), 0 skipped.\n"


def test_guest_case_markers_do_not_include_adjacent_output():
    from vmtest.hv.rostests import case_debug
    log = b"boot\nVMTEST-BEGIN 2\r\nline\xff\r\nVMTEST-END 2\r\nVMTEST-BEGIN 3\n"
    assert case_debug(log, 2) == b"line\xff\r\n"
    assert case_debug(log, 1) is None
    assert case_debug(log, 3) is None
    assert case_debug(log.replace(b"END 2", b"END 20"), 2) is None


def test_serial_file_waits_for_guest_and_stops_on_exit(tmp_path, monkeypatch):
    from vmtest.hv import rostests
    from types import SimpleNamespace
    log = tmp_path / "COM2"
    log.touch()
    proc = SimpleNamespace(poll=lambda: None)
    with log.open("rb", buffering=0) as source:
        stream = rostests.SerialReader(proc, source, timeout=1)
        monkeypatch.setattr(rostests.time, "sleep", lambda _: log.write_bytes(b"OUT1"))
        assert stream.read(4) == b"OUT1"
        proc.poll = lambda: 0
        assert stream.read(4) == b""
        proc.poll = lambda: None
        with pytest.raises(TimeoutError):
            rostests.SerialReader(proc, source, timeout=0).read(1)


def test_guest_has_only_a_private_blank_disk(monkeypatch, tmp_path):
    import io
    from vmtest.hv import rostests
    from contextlib import nullcontext
    from types import SimpleNamespace
    image = tmp_path / "test.iso"
    image.write_bytes(b"test")
    work = tmp_path / "guest"
    commands = []
    monitor = io.BytesIO()
    monkeypatch.setattr(rostests.time, "sleep", lambda _: None)
    def convert(cmd, *, cwd, **kwargs):
        assert cwd == work
        with (cwd / cmd[-2]).open("rb") as disk:
            mbr = disk.read(512)
            start = int.from_bytes(mbr[454:458], "little")
            assert mbr[450] == 0x0c and mbr[510:] == b"\x55\xaa"
            disk.seek(start * 512)
            boot = disk.read(512)
            assert boot[82:90] == b"FAT32   " and boot[17:19] == boot[22:24] == b"\0\0"
            assert disk.read(4) == b"RRaA"
            disk.seek((start + 6) * 512)
            assert disk.read(512) == boot
            fat = int.from_bytes(boot[36:40], "little")
            for sector in (start + 32, start + 32 + fat):
                disk.seek(sector * 512 + 8)
                assert disk.read(4) == b"\xff\xff\xff\x0f"
        commands.append(cmd)
        (cwd / "scratch.qcow2").write_bytes(b"new disk")
    def start(cmd, **options):
        commands.append(cmd)
        return nullcontext(SimpleNamespace(poll=lambda: 0, stdin=monitor))
    monkeypatch.setattr(rostests.subprocess, "run", convert)
    monkeypatch.setattr(rostests, "verify_disk", lambda *a: "FAT32")
    monkeypatch.setattr(rostests.subprocess, "Popen", start)
    monkeypatch.setattr(rostests, "vm_slot", lambda *args: nullcontext(lambda: None))
    with rostests.boot_tests(image, work):
        (work / "boot.log").write_text("ReactOS dev (Build 20261223-aaaaaaa) (Commit " + "a"*40 + ")\n")
    import json
    assert json.loads((work / "media.json").read_text())["reactos_commit"] == "a"*40
    convert_cmd, cmd = commands
    assert b"sendkey spc\n" in monitor.getvalue()
    assert convert_cmd[-1] == "scratch.qcow2"
    assert json.loads((work / "media.json").read_text())["disk_filesystem"] == "FAT32"
    assert cmd[cmd.index("-nic")+1] == "none"
    assert cmd.count("-drive") == 1 and cmd[cmd.index("-drive")+1] == "file=scratch.qcow2,format=qcow2,if=ide,index=0"
    with pytest.raises(FileExistsError):
        with rostests.boot_tests(image, work):
            pytest.fail("reused a work directory")


def test_reject_fat16_even_if_partition_claims_fat32(tmp_path):
    from vmtest.hv.fat32 import create_disk, validate_volume
    path = tmp_path / "volume.raw"
    create_disk(path, 512)
    with path.open("rb") as f:
        mbr = f.read(512)
        f.seek(int.from_bytes(mbr[454:458], "little") * 512)
        boot = bytearray(f.read(512))
    validate_volume(mbr, boot)
    for offset, value in ((17, 1), (22, 1), (13, 32), (13, 0), (510, 0)):
        invalid = boot.copy()
        invalid[offset] = value
        with pytest.raises(ValueError, match="FAT32"):
            validate_volume(mbr, invalid)


def test_rostests_are_opt_in(monkeypatch, tmp_path):
    import test_rostests
    monkeypatch.delenv("VMTEST_ROSTESTS_ISO", raising=False)
    monkeypatch.delenv("VMTEST_ROSTESTS_CONFIG", raising=False)
    with pytest.raises(pytest.skip.Exception):
        next(test_rostests.rostests_guest.__wrapped__(None))
    assert not list(tmp_path.iterdir())


@pytest.fixture
def local_catalog(tmp_path, monkeypatch):
    path = tmp_path / "catalog.json"
    registry = dict(arch="i386", reactos_commit="a" * 40, suites={
        "kernel32_winetest.exe": ["version"], "kernel32_apitest.exe": ["GetCurrentDirectory"],
        "kmtest.exe": ["KeEvent", "-Example", "KeDeviceQueue"]})
    path.write_text(json.dumps(registry), encoding="utf-8")
    monkeypatch.setenv("VMTEST_ROSTESTS_CATALOG", str(path))
    return registry


@pytest.fixture
def native_drop(tmp_path, monkeypatch, local_catalog):
    from vmtest import rostests
    config = tmp_path / "local.toml"
    config.write_text(f"[rostests]\nnative_dirs=['{tmp_path}']\n")
    monkeypatch.setenv("VMTEST_ROSTESTS_CONFIG", str(config))
    monkeypatch.setattr(rostests, "linked_tests", lambda data, arch: ["alpha", "-hidden"])
    folder = tmp_path / "nested"
    folder.mkdir()
    return folder


def test_discover_native_drops_on_each_collection(native_drop):
    from vmtest.rostests import catalog, visible_cases
    original = catalog()["suites"]
    (native_drop / "ignored.dll").write_bytes(b"helper")
    (native_drop / "z_winetest.exe").write_bytes(b"wine")
    (native_drop / "custom.exe").write_bytes(b"other")
    assert list(catalog()["suites"]) == [*original, "custom.exe", "z_winetest.exe"]
    assert visible_cases()[-2:] == ["custom.exe:alpha", "z_winetest.exe:alpha"]
    (native_drop / "custom.exe").rename(native_drop / "custom.disabled")
    assert "custom.exe" not in catalog()["suites"]


@pytest.mark.parametrize("name", ["KMTEST.exe", "Kernel32_WineTest.exe", "bad name.exe", "a.exe"])
def test_reject_shadowed_or_invalid_drops(native_drop, name):
    from vmtest.rostests import catalog
    (native_drop.parent / "A.exe").touch()
    (native_drop / name).touch()
    with pytest.raises(ValueError, match=name):
        catalog()


def test_reject_bad_drop_tables(native_drop, monkeypatch):
    from vmtest import rostests
    (native_drop / "bad.exe").touch()
    for names in ([], ["a", "-a"], ["a b"], ["x" * 128]):
        monkeypatch.setattr(rostests, "linked_tests", lambda data, arch: names)
        with pytest.raises(ValueError, match="bad.exe"):
            rostests.catalog()


def test_native_drop_requires_current_media(native_drop, tmp_path):
    import hashlib
    from vmtest.rostests import plan, SMOKE
    exe = native_drop / "fresh.exe"
    exe.write_bytes(b"old")
    image = tmp_path / "rostests.iso"
    manifest = tmp_path / "build.json"
    selected = ["fresh.exe:alpha"]
    cd = dict(cases=SMOKE, dispatch=True, sha256={image.name: "a" * 64})
    manifest.write_text(json.dumps(cd))
    with pytest.raises(ValueError, match="fresh.exe"):
        plan(image, requested=selected)
    cd["cases"] = selected
    cd["sha256"][exe.name] = hashlib.sha256(exe.read_bytes()).hexdigest()
    manifest.write_text(json.dumps(cd))
    assert plan(image, requested=selected)[0] == selected
    exe.write_bytes(b"new")
    with pytest.raises(ValueError, match="fresh.exe"):
        plan(image, requested=selected)


def test_private_rostests_catalog(tmp_path, monkeypatch):
    from vmtest.rostests import visible_cases

    private = tmp_path / "native.json"
    monkeypatch.setattr("vmtest.rostests.drop_files", lambda: {})
    private.write_text('{"suites":{"ws2_32_apitest.exe":["ConnectEx"]}}')
    monkeypatch.setenv("VMTEST_ROSTESTS_CATALOG", str(private))
    assert visible_cases() == ["ws2_32_apitest.exe:ConnectEx"]


@pytest.mark.parametrize("suites", [
    {"bad name.exe": ["valid"]}, {"tiny.exe": ["case", "-case"]},
    {"tiny.exe": ["case"], "Tiny.exe": ["other"]}, {"tiny.exe": [None]},
])
def test_reject_ambiguous_or_malformed_native_catalog(tmp_path, monkeypatch, suites):
    from vmtest.rostests import catalog
    path = tmp_path / "catalog.json"
    path.write_text(json.dumps({"suites": suites}))
    monkeypatch.setenv("VMTEST_ROSTESTS_CATALOG", str(path))
    with pytest.raises(ValueError):
        catalog()


def test_no_catalog_only_collects_smoke_tests(monkeypatch, tmp_path):
    from vmtest.rostests import catalog, visible_cases, plan, SMOKE
    monkeypatch.delenv("VMTEST_ROSTESTS_CATALOG", raising=False)
    monkeypatch.setattr("vmtest.rostests.drop_files", lambda: {})
    monkeypatch.setattr("vmtest.rostests.INDEX", tmp_path / "absent.json")
    assert visible_cases() == SMOKE
    assert "reactos_commit" not in catalog()
    (tmp_path / "build.json").write_text(json.dumps({"sha256": {"test.iso": "0" * 64}}))
    with pytest.raises(ValueError, match="VMTEST_ROSTESTS_CATALOG"):
        plan(tmp_path / "test.iso")
    monkeypatch.setenv("VMTEST_ROSTESTS_CATALOG", str(tmp_path / "missing.json"))
    with pytest.raises(FileNotFoundError):
        catalog()


def test_rostests_inventory(local_catalog, monkeypatch):
    import runpy
    from pathlib import Path
    monkeypatch.setattr("vmtest.rostests.drop_files", lambda: {})
    module = runpy.run_path(str(Path(__file__).resolve().parents[1] / "tests/test_rostests.py"))
    suites = local_catalog["suites"]
    registered = [method.rostest for suite in module.values()
                  if isinstance(suite, type) and suite.__name__.startswith("Test")
                  for method in vars(suite).values() if hasattr(method, "rostest")]
    expected = {f"{exe}:{name.lstrip('-')}" for exe, names in suites.items() for name in names}
    assert len(registered) == len(expected) == sum(map(len, suites.values()))
    assert set(registered) == expected
    assert module["TestKernel32Wine"].test_version.rostest == "kernel32_winetest.exe:version"
    assert module["TestKernel32API"].test_GetCurrentDirectory.rostest.endswith(":GetCurrentDirectory")
    assert any(mark.name == "skip" for mark in module["Test_kmtest"].test_Example.pytestmark)


def test_rostest_selection_is_exact_and_ordered(local_catalog):
    from vmtest.rostests import select_cases, SMOKE
    assert select_cases(list(reversed(SMOKE))) == SMOKE
    assert select_cases(["kmtest.exe:KeEvent"]) == ["kmtest.exe:KeEvent"]
    for cases in ([], [SMOKE[0]] * 2, ["other.exe:version"], ["kernel32_winetest.exe:VERSION"],
                  ["kernel32_winetest.exe:version\n"], ["kmtest.exe:Example"]):
        with pytest.raises(ValueError):
            select_cases(cases)


def test_full_cd_dispatches_only_visible_cases(local_catalog, monkeypatch):
    from vmtest.rostests import SMOKE, visible_cases, select_cases
    monkeypatch.setattr("vmtest.rostests.drop_files", lambda: {})
    cases = visible_cases()
    assert cases == [*SMOKE, "kmtest.exe:KeEvent", "kmtest.exe:KeDeviceQueue"]
    assert select_cases(cases) == cases


def test_build_identity_uses_full_kernel_commit(tmp_path):
    from vmtest.rostests import build_identity
    path = tmp_path / "sdk/include/reactos/buildno.h"
    path.parent.mkdir(parents=True)
    header = '#define KERNEL_VERSION_BUILD_STR "20261223-abcdef0"\n'
    path.write_text(header)
    with pytest.raises(ValueError):
        build_identity(tmp_path)
    revision = "abcdef01" * 5
    path.write_text(header + f'#define KERNEL_VERSION_COMMIT_HASH "{revision}"\n')
    assert build_identity(tmp_path) == ("20261223-abcdef0", revision)
    path.write_text(header + '#define KERNEL_VERSION_COMMIT_HASH "' + 'b' * 40 + '"\n')
    with pytest.raises(ValueError):
        build_identity(tmp_path)


def test_dispatch_rejects_invalid_case():
    from vmtest.hv.rostests import dispatch_request
    assert dispatch_request(2) != dispatch_request(2786)
    for number in (0, 1, 65536):
        with pytest.raises(ValueError):
            dispatch_request(number)


def test_restore_starts_after_previous_debug_and_discards_stale_bytes(tmp_path, monkeypatch):
    import socket
    import time
    from vmtest.hv.rostests import Dispatch, dispatch_request
    log = tmp_path / "boot.log"
    log.write_bytes(b"old log\n")
    host, guest = socket.socketpair()
    commands = []
    with host, guest:
        guest.settimeout(1)
        stream = Dispatch(tmp_path, None, host)
        monkeypatch.setattr(stream, "monitor", commands.append)
        stream.cfg.update(slow_cases=["demo.exe:slow"], slow_case_timeout_s=210, case_timeout_s=100)
        stream.start(2, "demo.exe:slow")
        assert 208 < stream.deadline - time.monotonic() <= 210
        assert not commands and guest.recv(4) == dispatch_request(2)
        log.write_bytes(b"old log\nkdb:>")
        guest.sendall(b"stale")
        stream.start(4, "demo.exe:fast")
        assert 98 < stream.deadline - time.monotonic() <= 100
        assert commands == ["loadvm ready", "cont"]
        assert stream.offset == log.stat().st_size
        assert guest.recv(4) == dispatch_request(4)
        guest.sendall(b"new")
        assert stream.read(3) == b"new"
        host.settimeout(0.01)
        with log.open("ab") as fp:
            fp.write(b"VMTEST-ERROR 4 process or pipe wait 1460\n")
        with pytest.raises(TimeoutError, match="process or pipe wait"):
            stream.read(4)
        stream.start(6)
        with log.open("ab") as fp:
            fp.write(b"--- Press q to abort, any other key to continue ---")
        stream.deadline = time.monotonic() + 0.2
        from vmtest.hv.rostests import GuestDebuggerStop
        with pytest.raises(GuestDebuggerStop, match="Guest stopped"):
            stream.read(4)


def test_incomplete_native_case_keeps_its_debug_bytes():
    from vmtest.hv.rostests import case_debug
    data = b"pre\nVMTEST-BEGIN 20\nbefore crash\n"
    assert case_debug(data, 20, partial=True) == b"before crash\n"
    assert case_debug(data, 2, partial=True) is None
    stuck = data + b"kdb:> VMTEST-BEGIN 21\r\nnext list\r\nVMTEST-END 21\r\n"
    assert case_debug(stuck, 20, partial=True) == b"before crash\nkdb:> "
    assert case_debug(stuck, 20) is None


@pytest.mark.parametrize("listed,ended", [(False, True), (True, False), (True, True)])
def test_skip_still_requires_listing_and_debug_boundary(tmp_path, monkeypatch, listed, ended):
    from types import SimpleNamespace
    import test_rostests

    def listing(stream, number, folder):
        folder.mkdir()
        (folder / "stdout.log").write_bytes(b"demo\n" if listed else b"other\n")
        return 0

    def no_checks(*args, **kwargs):
        pytest.skip("zero checks")

    monkeypatch.setattr(test_rostests, "capture_case", listing)
    (tmp_path / "boot.log").write_bytes(b"VMTEST-BEGIN 2\n" + (b"VMTEST-END 2\n" if ended else b""))
    stream = SimpleNamespace(cfg={"debug_timeout_s": 0})
    guest = (stream, "digest", tmp_path, {"tiny.exe:demo": 2})
    with pytest.raises((pytest.skip.Exception, AssertionError)) as caught:
        test_rostests.run_case(guest, no_checks, tmp_path, "tiny.exe", "demo")
    assert "COM2 list OK" in (tmp_path / "steps.log").read_text()
    assert isinstance(caught.value, pytest.skip.Exception) == (listed and ended)


def test_rostest_manifest_cannot_add_command_text(monkeypatch):
    from vmtest import rostests
    monkeypatch.setattr(rostests, "catalog", lambda: {"suites": {"test.exe": ["case extra"]}})
    with pytest.raises(ValueError):
        rostests.select_cases(["test.exe:case extra"])


def test_rostest_inventory_rejects_non_pe():
    from vmtest.rostests import linked_tests
    with pytest.raises(ValueError):
        linked_tests(b"not a test image")


def test_rostest_media_must_match_selection_before_boot(tmp_path, local_catalog):
    import test_rostests
    from vmtest.hv.rostests import boot_tests
    from vmtest.rostests import SMOKE
    image = tmp_path / "rostests.iso"
    image.write_bytes(b"wrong CD")
    manifest = tmp_path / "build.json"
    manifest.write_text(json.dumps({"sha256": {image.name: "0" * 64}}))
    assert test_rostests.plan(image) == (SMOKE, "0" * 64, False)
    manifest.write_text(json.dumps({"sha256": {image.name: "0" * 64}, "reactos_commit": "b" * 40}))
    with pytest.raises(ValueError, match="revision"):
        test_rostests.plan(image)
    manifest.write_text(json.dumps({"sha256": {image.name: "0" * 64}, "guest_timeout_s": 1234}))
    with pytest.raises(ValueError, match="guest_timeout_s"):
        test_rostests.plan(image, {"guest_timeout_s": 5678})
    with pytest.raises(ValueError, match="digest"):
        with boot_tests(image, tmp_path / "guest", expected_sha256="0" * 64):
            pytest.fail("booted different media")
    assert not (tmp_path / "guest").exists()
    manifest.write_text(json.dumps({"cases": ["kmtest.exe:Example"], "sha256": {image.name: "0" * 64}}))
    with pytest.raises(ValueError):
        test_rostests.plan(image)


def test_wine_counts_exclude_todo_and_skips_from_passes():
    result = classify_native("version", b"trace\x00\xff\r\n" + WINE, 0, complete=True)
    assert result["outcome"] == "passed" and result["detail"]
    assert result["assertions"] == dict(executed=8, passed=6, failed=0, todo=2, skipped=3)


def test_kmt_failure_with_zero_exit():
    result = classify_native("KeEvent", KMT, 0, complete=True)
    assert result["outcome"] == "failed"
    assert "exit" in result["warnings"][0].lower()
    assert result["assertions"] == dict(executed=5, passed=4, failed=1, todo=0, skipped=0)


def test_wine_singular_failure():
    result = classify_native("version", WINE.replace(b"0 failures", b"1 failure"), 1,
                             complete=True)
    assert result["outcome"] == "failed"
    assert result["assertions"]["failed"] == 1


@pytest.mark.parametrize("skips, category", [(1, "skipped"), (0, "no_checks")])
def test_no_assertions(skips, category):
    data = b"version: 0 tests executed (0 marked as todo, 0 failures), %d skipped.\n" % skips
    result = classify_native("version", data, 0, complete=True)
    assert result["outcome"] == "skipped"
    assert result["category"] == category
    assert result["counted"] == bool(skips)
    assert result["assertions"]["skipped"] == skips
    assert classify_native("version", data, 1, complete=True)["outcome"] == "failed"
    assert classify_native("version", data, None, complete=False)["outcome"] == "incomplete"


def test_guest_debugger_does_not_look_like_a_lost_connection():
    result = classify_native("version", WINE, None, complete=False, debugger_stop=True)
    assert result["category"] == "guest_debugger" and result["outcome"] == "failed"
    assert not result["counted"] and result["summaries"]


@pytest.mark.parametrize("stdout", [
    b"", KMT, WINE[:-1], WINE + WINE, KMT + WINE, b"other_" + WINE,
    WINE.replace(b"version", b"Version"), WINE.replace(b"0 failures", b"7 failures"),
    WINE.replace(b"0 failures", b"0 failure"), WINE.replace(b"3 skipped", b"-1 skipped"),
    WINE.replace(b"8 tests", b"2147483648 tests"),
    WINE + WINE[:-1], WINE.replace(b"0 failures", b"1 failures"),
])
def test_missing_truncated_ambiguous_or_invalid_summary(stdout):
    result = classify_native("version", stdout, 0, complete=True)
    assert result["outcome"] == "incomplete" and result["detail"]
    assert result["assertions"] is None


@pytest.mark.parametrize("code, complete, timed_out, expected", [
    (1, True, False, "failed"),
    (0xc0000005, True, False, "crash"),
    (0, False, False, "incomplete"),
    (None, True, False, "incomplete"),
    (None, False, True, "timeout"),
])
def test_clean_counts_do_not_mask_execution_errors(code, complete, timed_out, expected):
    result = classify_native("version", WINE, code, complete=complete, timed_out=timed_out)
    assert result["outcome"] == expected and result["detail"]
    assert result["summaries"][0]["assertions"]["executed"] == 8
    assert bool(result["assertions"]) == (expected == "failed")


def test_forwarded_cr_cr_lf():
    raw = WINE.replace(b"\r\n", b"\r\r\n")
    assert classify_native("version", raw, 0, complete=True)["outcome"] == "passed"
    assert classify_native("version", raw[:-1], 0, complete=True)["outcome"] == "incomplete"


def test_terminal_wine_summary_does_not_double_count_children():
    final = WINE.replace(b"8 tests", b"402 tests").replace(b"0 failures", b"300 failures")
    result = classify_native("version", WINE + WINE + final, 255, complete=True)
    assert result["outcome"] == "failed"
    assert result["assertions"]["executed"] == 402
    assert [s["assertions"]["executed"] for s in result["summaries"]] == [8, 8, 402]
    assert not result["warnings"]
    assert classify_native("version", WINE + final, 0, complete=True)["assertions"] is None
    assert classify_native("version", WINE + final, 255, complete=False)["assertions"] is None
    passed = classify_native("version", WINE + WINE.replace(b"8 tests", b"9 tests"), 0, complete=True)
    assert passed["outcome"] == "passed" and passed["assertions"]["executed"] == 9


def test_child_failure_cannot_be_hidden_by_clean_parent():
    child = WINE.replace(b"0 failures", b"1 failure")
    result = classify_native("version", child + WINE, 0, complete=True)
    assert result["outcome"] == "failed" and result["warnings"]
    assert "earlier" in result["detail"].lower()
    assert len(result["summaries"]) == 2


def test_console_failure_warns_even_with_clean_summary():
    result = classify_native("version", b"file.c:2: Test failed: error\n" + WINE, 0, complete=True)
    assert any("console" in message.lower() for message in result["warnings"])


@pytest.mark.parametrize("code, outcome", [(0, "incomplete"), (0xc000008f, "crash")])
def test_intermediate_summary_is_evidence_only(code, outcome):
    result = classify_native("version", WINE + b"test.c:19: Test failed: partial", code, complete=True)
    assert result["outcome"] == outcome and result["assertions"] is None
    assert result["summaries"][0]["name"] == "version"


def test_exception_before_summary():
    result = classify_native("KeEvent", b"last diagnostic", 0xc0000005, complete=True)
    assert result["outcome"] == "crash" and result["assertions"] is None


def test_native_failure_never_dumps_screen(tmp_path, monkeypatch):
    import test_rostests as native
    from unittest.mock import Mock
    stream = Mock(spec=native.Dispatch)
    stream.cfg = dict(screenshot_on_failure=True, debug_timeout_s=1)
    stream.offset = 0
    stream.boot_debug = b""
    (tmp_path / "boot.log").write_bytes(b"VMTEST-BEGIN 2\ntext\nVMTEST-END 2\n")
    monkeypatch.setattr(native, "capture_case", Mock(side_effect=EOFError("broken capture")))
    with pytest.raises(EOFError):
        native.run_case((stream, "build", tmp_path, {"n.exe:t": 2}), None, tmp_path, "n.exe", "t")
    stream.monitor.assert_not_called()
    assert (tmp_path / "com1-case.log").read_bytes() == b"text\n"


@pytest.mark.parametrize("arch", ["i386", "amd64"])
def test_build_discovery_uses_linked_table_for_new_suite_names(tmp_path, monkeypatch, arch):
    (tmp_path / "CMakeCache.txt").write_text(f"ARCH:STRING={arch}")
    from vmtest import rostests
    monkeypatch.setattr(rostests, "build_identity", lambda _: ("version", "a"*40))
    files = {}
    for exe in ("kernel32_winetest.exe", "kernel32_apitest.exe", "new_suite.exe", "helper.exe"):
        path = tmp_path / exe
        path.write_bytes(exe.encode())
        files["reactos/bin/" + exe] = path
    monkeypatch.setattr(rostests, "media", lambda _: files)
    def read(data, arch):
        if data == b"helper.exe":
            raise KeyError(b".test")
        return ["first", "next", "-hidden"]
    monkeypatch.setattr(rostests, "linked_tests", read)
    registry = rostests.generate(tmp_path)
    assert "helper.exe" not in registry["suites"]
    assert "CORE_17521" in registry["suites"]["rewind_network.exe"]
    assert "CORE_17174" in registry["suites"]["rewind_network.exe"]
    assert rostests.visible_cases(registry)[-2:] == ["new_suite.exe:first", "new_suite.exe:next"]


@pytest.mark.parametrize("ended", [True, False])
def test_case_log_includes_boot_and_only_selected_debug(tmp_path, monkeypatch, ended):
    import test_rostests as native
    from types import SimpleNamespace
    from unittest.mock import Mock
    boot = b"guest boot\r\n"
    data = boot + b"VMTEST-BEGIN 2\nprevious\nVMTEST-END 2\nVMTEST-BEGIN 3\nlisting\nVMTEST-END 3\n"
    data += b"VMTEST-BEGIN 4\nchosen\n" + (b"VMTEST-END 4\n" if ended else b"")
    data += b"VMTEST-BEGIN 5\nnext\nVMTEST-END 5\n"
    (tmp_path / "boot.log").write_bytes(data)
    stream = SimpleNamespace(cfg={"debug_timeout_s": 0})
    monkeypatch.setattr(native, "capture_case", Mock(side_effect=EOFError("broken capture")))
    with pytest.raises(EOFError):
        native.run_case((stream, "build", tmp_path, {"n.exe:t": 4}), None, tmp_path, "n.exe", "t")
    assert (tmp_path / "com1-case.log").read_bytes() == boot + b"chosen\n"


def test_allow_ntfs_only_on_server_2003(monkeypatch, tmp_path):
    from vmtest.hv import fat32
    boot = bytearray(512)
    boot[3:11] = b"NTFS    "
    mbr = bytearray(512)
    mbr[450] = 7
    mbr[454] = 63
    boot[510:] = mbr[510:] = b"\x55\xaa"
    def dd(args, **kwargs):
        from pathlib import Path
        Path(next(a[3:] for a in args if a.startswith("of="))).write_bytes(mbr if "skip=0" in args else boot)
    monkeypatch.setattr(fat32.subprocess, "run", dd)
    assert fat32.verify_disk(tmp_path, "tool", 10, "ws2003") == "NTFS"
    with pytest.raises(ValueError, match="FAT32"):
        fat32.verify_disk(tmp_path, "tool", 10, "reactos")
    boot[3] = 0
    with pytest.raises(ValueError):
        fat32.verify_disk(tmp_path, "tool", 10, "ws2003")


def test_kdb_backtrace_handles_paging_and_assertion(tmp_path):
    from types import SimpleNamespace
    from vmtest.hv.rostests import check_debugger, GuestDebuggerStop
    log = tmp_path / "boot.log"
    log.write_bytes(b"Break Once (boipt)? \r\nkdb:> ")
    commands = []
    def send(command):
        commands.append(command.split()[1])
        response = {2: b"Frames:\n<auto>\nkdb:> ", 5: b"bt\nFrames:\n<one>\n--- Press q to abort,",
                    6: b"<two>\nkdb:> "}.get(len(commands), b"")
        with log.open("ab") as f:
            f.write(response)
    proc = SimpleNamespace(stdin=SimpleNamespace(write=send, flush=lambda: None),
                           kdb_log=log, kdb_timeout=2, kdb_delay=0.001)
    with pytest.raises(GuestDebuggerStop, match="backtrace captured"):
        check_debugger(log.read_bytes(), proc)
    assert commands == [b"o", b"ret", b"b", b"t", b"ret", b"spc"]
    assert b"<two>" in log.read_bytes()


def test_boot_wait_checks_com1_and_accepts_fragmented_ready(tmp_path):
    from types import SimpleNamespace
    from vmtest.hv.rostests import Dispatch, GuestDebuggerStop

    log = tmp_path / "boot.log"
    replies = iter([b"RE", b"ADY\n"])
    conn = SimpleNamespace(settimeout=lambda seconds: None, recv=lambda size: next(replies))
    guest = Dispatch(tmp_path, None, conn, {"boot_timeout_s": 1, "serial_poll_s": 0.01})
    log.write_bytes(b"booted")
    guest.wait_ready()
    assert guest.boot_debug == b"booted"

    def silent(size):
        raise TimeoutError
    conn.recv = silent
    log.write_bytes(b"kdb:> ")
    with pytest.raises(GuestDebuggerStop):
        guest.wait_ready()
    log.write_bytes(b"VMTEST-ERROR 0 COM2 open 2\n")
    with pytest.raises(OSError, match="COM2 open"):
        guest.wait_ready()


def test_qemu_windows_com1_framing():
    from vmtest.live import case_debug
    assert case_debug(b"VMTEST-BEGIN 2\r\r\nfault\r\r\nVMTEST-END 2\r\r\n", 2) == b"fault\r\r\n"


def test_amd64_pointer_table_keeps_high_address_bits():
    import struct
    from vmtest.rostests import linked_tests
    data = bytearray(800)
    data[:2] = b"MZ"
    struct.pack_into("<I", data, 60, 128)
    struct.pack_into("<4sHHIIIHH", data, 128, b"PE\0\0", 0x8664, 2, 0, 0, 0, 240, 0)
    base = 0x140000000
    struct.pack_into("<H", data, 152, 0x20b)
    struct.pack_into("<Q", data, 176, base)
    struct.pack_into("<8sIIII", data, 392, b".test", 32, 4096, 32, 512)
    struct.pack_into("<8sIIII", data, 432, b".rdata", 32, 8192, 32, 640)
    struct.pack_into("<QQ", data, 528, base + 8192, base + 128)
    data[640:646] = b"hello\0"
    assert linked_tests(data, "amd64") == ["hello"]
    with pytest.raises(ValueError, match="architecture"):
        linked_tests(data, "i386")


def test_one_golden_boot_across_workers_and_retry(tmp_path, monkeypatch):
    import hashlib
    from contextlib import contextmanager
    from types import SimpleNamespace
    from vmtest.hv import rostests as hv
    image = tmp_path / "test.iso"
    image.write_bytes(b"media")
    expected = hashlib.sha256(image.read_bytes()).hexdigest()
    cache = tmp_path / "golden"
    cfg = hv.native_settings()
    cfg["qemu"] = str(tmp_path / "qemu")
    (tmp_path / "qemu").write_bytes(b"qemu")
    boots = []

    @contextmanager
    def prepare(image, root, digest, settings, *, preparing):
        assert preparing
        root.mkdir()
        boots.append(root)
        (root / "scratch.qcow2").write_bytes(b"ready")
        (root / "media.json").write_text(json.dumps(dict(sha256=digest, snapshot=settings["snapshot"],
            scratch_mib=settings["scratch_mib"], disk_filesystem="FAT32")))
        yield SimpleNamespace(boot_debug=b"original boot", monitor=lambda cmd: None), digest

    monkeypatch.setattr(hv, "dispatch_guest", prepare)
    def get():
        return hv.golden_snapshot(cache, image, expected, cfg, "a"*40)
    base = get()
    for n in range(3):
        worker = tmp_path / str(n)
        worker.mkdir()
        hv.copy_baseline(base, worker, dict(sha256=expected, snapshot=cfg["snapshot"], scratch_mib=cfg["scratch_mib"]))
        disk = worker / "scratch.qcow2"
        assert disk.read_bytes() == b"ready"
        disk.write_bytes(b"changed")
    cfg["max_parallel"] += 1
    assert get()["sha256"] == base["sha256"] and len(boots) == 1
    (base["directory"] / "scratch.qcow2").write_bytes(b"bad")
    get()
    assert len(boots) == 2
    cfg["memory_mb"] += 128
    get()
    (tmp_path / "qemu").write_bytes(b"updated")
    get()
    assert len(boots) == 4
    image.write_bytes(b"changed")
    with pytest.raises(ValueError):
        get()


def test_live_network_regressions_follow_suite_policy():
    from vmtest.html_report import report_group, test_kind
    from vmtest.job_control import default_tests, native_nodes
    from vmtest.rostests import NETWORK_CASES, NETWORK_EXE
    cases = [NETWORK_EXE + ":" + name for name in NETWORK_CASES]
    policy = default_tests("reactos")
    assert len(native_nodes(policy, cases)) == 8
    policy["suites"][NETWORK_EXE] = False
    assert not native_nodes(policy, cases)
    for name in NETWORK_CASES:
        row = dict(module="tests/test_rostests.py", suite="rewind_network", test="test_" + name)
        assert test_kind(row) == "CORE regressions"
        assert report_group(row) == ("Networking", "ConnectEx" if "17174" in name else "UDP")
