"""Offline checks. No registered guest, local media or vision models needed."""

from contextlib import nullcontext
from types import SimpleNamespace

import pytest

import test_router


def test_router_without_display(tmp_path, monkeypatch):
    iso = tmp_path / "guest.iso"
    iso.write_bytes(b"test")
    guest = SimpleNamespace(proc=SimpleNamespace(returncode=0), send_keys=lambda *keys: None)
    monkeypatch.setattr(test_router, "router_revisions", lambda cfg: {"harness": "revision"})
    monkeypatch.setattr(test_router.time, "sleep", lambda _: None)
    monkeypatch.setattr(test_router, "diskless_router", lambda *a: nullcontext((guest, [])))
    def stock_probe(links, proc, *, mixed_mtu=False):
        assert not mixed_mtu
        return {
            "local_replies": [True, True], "final_replies": [True, True], "crossings": [1, 0],
            "probe_pairs": 5, "forwarded": [0, 0],
        }

    monkeypatch.setattr(test_router, "probe_links", stock_probe)
    cfg = dict(iso=str(iso), hypervisor="qemu", forwarding=False)
    observed = test_router.observed.__wrapped__(("stock", cfg), tmp_path)
    assert (tmp_path / "result.json").is_file()
    with pytest.raises(AssertionError):
        test_router.test_transit(observed)


@pytest.mark.parametrize("text, expected", [
    ("ReactOS LiveCD Language: English Keyboard layout", "language"),
    ("Run ReactOS Live CD Install ReactOS Previous", "menu"),
    ("Welcome to the ReactOS Setup Wizard Important Information", "welcome"),
    ("Installation Type Install a new copy of ReactOS", "install_type"),
    ("Setup the basic devices Computer: ACPI PC Display: VGA Keyboard: XT", "devices"),
    ("Setup the installation partition and system folder Harddisk 0 Unpartitioned space", "partition"),
    ("Format Partition File System: FAT Quick format Cancel", "format"),
    ("Format Partition File System: FAT32 Quick format Cancel", "fat32"),
    ("Format Partition Harddis Eile System: FAT32 Quick format Cancel", "fat32"),
    ("Format Partition Harddis Eile System: FAT Quick format Cancel FAT32", None),
    ("Format Partition File System: BTRFS Quick format Cancel FAT32", None),
    ("Format Partition File System: FAT Quick format Cancel FAT32", None),
    ("Installation Summary New ReactOS installation Harddisk 0, Partition 1 "
     "Destination directory ReactOSBackup Please confirm", None),
    ("Create and Format Partition File System: FAT32 Quick format Cancel", None),
    ("Installation Summary New ReactOS installation Harddisk 0, Partition 1 "
     "Destination directory ReactOS Please confirm", "summary"),
    ("Setup partition, copy files and setup system Preparing partitions Formatting volume", None),
    ("Setup partition, copy files and setup system Create and format partition, "
     "copy files, install and setup bootloader. Copying files... foo.dll", "copying"),
    ("Windows Server 2003 Setup Existing partitions press ENTER", None),
    ("Windows Server 2003 Setup press ENTER To repair Windows Recovery Console", "ws2003"),
    ("Windows Server 2003 Setup press ENTER To repair a Windows installation using Recovery Console", "ws2003"),
    ("Format Partition File System FAT32 Quick format ERROR", None),
    ("Installation Summary New ReactOS installation Harddisk 1, Partition 1 ReactOS", None),
    ("Run ReactOS Live CD Install ReactOS Previous ReactOS LiveCD Language Keyboard layout", None),
])
def test_page_evidence(text, expected):
    from vmtest.drivers.setup import identify
    assert identify(text) == expected


def test_installer_not_selected(monkeypatch):
    import conftest
    monkeypatch.delenv("VMTEST_DISPOSABLE", raising=False)
    monkeypatch.setattr(conftest, "load_target", lambda **kw: pytest.fail("read live config"))
    with pytest.raises(pytest.skip.Exception):
        next(conftest.installer.__wrapped__(SimpleNamespace(param="ws2003"), None))


def test_missing_models_before_guest_access(monkeypatch, tmp_path):
    import conftest
    monkeypatch.setenv("VMTEST_DISPOSABLE", "reactos")
    blank = tmp_path / "blank"
    blank.write_bytes(b"blank")
    disk = tmp_path / "disk"
    disk.write_bytes(b"existing")
    cfg = dict(disk_template=str(blank), disk=str(disk), disposable=True)
    monkeypatch.setattr(conftest, "load_target", lambda **kw: ("reactos", cfg))
    monkeypatch.setattr(conftest, "disposable_guest", lambda *a, **kw: pytest.fail("touched hypervisor"))
    def no_models():
        raise FileNotFoundError("missing model")
    monkeypatch.setattr(conftest, "SetupReader", no_models)
    with pytest.raises(pytest.fail.Exception, match="missing model"):
        next(conftest.installer.__wrapped__(SimpleNamespace(), tmp_path))
    assert disk.read_bytes() == b"existing"


def test_ambiguous_format_stops_before_confirmation():
    import test_install_wizard
    sent = []
    hv = SimpleNamespace(send_keys=lambda *keys: sent.append(keys))
    def wait(guest, page, **opts):
        if page == "fat32":
            raise AssertionError("unconfirmed FAT32")
    with pytest.raises(AssertionError, match="unconfirmed FAT32"):
        test_install_wizard.test_install_stage1_reaches_file_copy((hv, SimpleNamespace(wait=wait)))
    assert ("DOWN",) in sent
    assert ("ENTER",) not in sent[sent.index(("DOWN",)):]


@pytest.mark.parametrize("change", [
    "running", "unknown", "name", "disk", "iso", "extra", "alias", "flag", "missing", "swap", "serial",
])
def test_reject_unsafe_installer(monkeypatch, tmp_path, change):
    import conftest
    from vmtest.hv.vbox import VBox

    disk, blank, iso = [tmp_path / f for f in ("test.vdi", "blank", "test.iso")]
    for path in (disk, blank, iso):
        path.write_text(path.name)
    cfg = dict(name="disposable", disk=str(disk), disk_template=str(blank), iso=str(iso),
               hypervisor="vbox", disposable=True)
    fields = {"name": cfg["name"], "VMState": "poweroff", "IDE-0-0": disk, "IDE-1-0": iso}
    if change in ("running", "unknown"):
        fields["VMState"] = change
    elif change == "alias":
        cfg["disk_template"] = str(disk)
    elif change == "flag":
        cfg["disposable"] = False
    elif change == "missing":
        cfg["disk_template"] = str(tmp_path / "absent")
    elif change == "swap":
        cfg["disk"], cfg["iso"] = cfg["iso"], cfg["disk"]
    elif change == "serial":
        cfg["serial_log"] = str(blank)
    else:
        field = {"name": "name", "disk": "IDE-0-0", "iso": "IDE-1-0", "extra": "IDE-0-1"}
        fields[field[change]] = tmp_path / "unexpected.vdi"
    info = "\n".join(f'"{k}"="{v}"' for k, v in fields.items())

    def query(self, *args):
        assert args == ("showvminfo", "disposable", "--machinereadable")
        return SimpleNamespace(stdout=info)

    monkeypatch.setenv("VMTEST_DISPOSABLE", "ws2003")
    monkeypatch.setattr(conftest, "load_target", lambda **kw: ("ws2003", cfg))
    monkeypatch.setattr(conftest, "SetupReader", object)
    monkeypatch.setattr(VBox, "_vbm", query)
    monkeypatch.setattr(VBox, "is_running", lambda self: False)
    monkeypatch.setattr(VBox, "boot", lambda *a, **kw: pytest.fail("unexpected power action"))
    monkeypatch.setattr("vmtest.hv.vbox.restore_vdi", lambda *a: pytest.fail("unexpected write"))
    with pytest.raises((ValueError, pytest.fail.Exception), match="Refusing|disposable|distinct"):
        next(conftest.installer.__wrapped__(SimpleNamespace(param="ws2003"), tmp_path))
    assert disk.read_text() == disk.name


def test_matching_media(tmp_path, monkeypatch):
    from vmtest.hv.vbox import VBox
    disk, iso = tmp_path / "test.vdi", tmp_path / "boot.iso"
    disk.touch()
    iso.touch()
    info = (f'name="Sandbox"\nVMState="poweroff"\ncpus=2\nmemory=512\n"IDE-0-0"="{disk}"\n'
            f'"IDE-ImageUUID-0-0"="uuid"\n"IDE-1-0"="{iso}"')
    hv = VBox({"name": "Sandbox"})
    monkeypatch.setattr(hv, "_vbm", lambda *args: SimpleNamespace(stdout=info))
    hv.verify_installer(disk, iso)
    assert hv.runner == dict(hypervisor="VirtualBox", name="Sandbox", cpus="2", memory_mb="512")


def test_offline_transient_frame(monkeypatch):
    import sys
    from vmtest.drivers.setup import SetupReader

    def reader(languages, **options):
        assert options["download_enabled"] is False
        return SimpleNamespace(readtext=lambda *a, **kw: ["ReactOS LiveCD", "Language", "Keyboard layout"])

    def capture(path):
        paths.append(path)
        path.write_bytes(b"temporary")
        return path

    paths = []
    monkeypatch.setitem(sys.modules, "easyocr", SimpleNamespace(Reader=reader))
    monkeypatch.setitem(sys.modules, "cv2", SimpleNamespace(imread=lambda path: object()))
    assert SetupReader().read(SimpleNamespace(screenshot=capture)) == "language"
    assert not paths[0].exists()


def test_confirmation_needs_consecutive_fresh_frames(monkeypatch):
    from vmtest.drivers import setup
    reader = object.__new__(setup.SetupReader)
    clock = iter(range(30))
    monkeypatch.setattr(setup.time, "monotonic", lambda: next(clock))
    monkeypatch.setattr(setup.time, "sleep", lambda _: None)
    pages = iter(["fat32", None, "fat32", "format"])
    monkeypatch.setattr(reader, "read", lambda hv: next(pages))
    with pytest.raises(AssertionError, match="Expected fat32"):
        reader.wait(None, "fat32", timeout=8, consecutive=2)


def test_server_2003_smoke_does_not_send_input():
    import test_windows_smoke
    request = SimpleNamespace(node=SimpleNamespace(callspec=SimpleNamespace(params={"installer": "ws2003"})))
    waits = []
    reader = SimpleNamespace(wait=lambda guest, page, timeout: waits.append((page, timeout)))
    test_windows_smoke.test_first_install_screen((object(), reader), request)
    assert waits == [("ws2003", 300)]
