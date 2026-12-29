"""Portable lab configuration checks. No hypervisors or sockets."""
import hashlib
import subprocess
from pathlib import Path

import pytest

from vmtest import config
from vmtest.hv import network_probe
from vmtest.drivers import router_sockets


def test_router_opt_in(tmp_path, monkeypatch):
    file = tmp_path / "private.toml"
    file.write_text('default="stock"\n[vm.stock]\nhypervisor="qemu"\niso="build/disc.iso"\n')
    monkeypatch.setenv("VMTEST_TARGETS", str(file))
    monkeypatch.setenv("VMTEST_TARGET", "stock")
    assert not config.router_selected("stock")
    file.write_text("isolated_router=true\n" + file.read_text())
    assert not config.router_selected("stock")
    (tmp_path / "build").mkdir()
    (tmp_path / "build/disc.iso").write_bytes(b"media")
    assert config.router_selected("stock")
    assert not config.router_selected("recovery")
    assert Path(config.load_target()[1]["iso"]) == tmp_path / "build/disc.iso"
    monkeypatch.delenv("VMTEST_TARGET")
    assert not config.router_selected("stock")


def test_example_has_isolated_targets(monkeypatch):
    example = config.REPO_ROOT / "targets-router.example.toml"
    monkeypatch.setenv("VMTEST_TARGETS", str(example))
    for target in ("router", "stock", "gateway", "recovery", "mtu", "load", "speed", "forwarding"):
        monkeypatch.setenv("VMTEST_TARGET", target)
        assert not config.router_selected(target)  # Unconfigured example ISO
        _, cfg = config.load_target()
        assert cfg["hypervisor"] == "qemu" and cfg["forwarding"] == (target not in ("router", "stock"))
        assert "qemu_args" not in cfg


def test_external_template_needs_checksum(tmp_path):
    base = tmp_path / "Private disk.vdi.template"
    base.write_bytes(b"dummy")
    checks = tmp_path / "SHA256SUMS"
    checks.write_text("0" * 64 + "  " + base.name)
    with pytest.raises(ValueError):
        network_probe.verified_template(base)
    live = tmp_path / "guest.vdi"
    live.write_bytes(base.read_bytes())
    with pytest.raises(ValueError, match="template"):
        network_probe.verified_template(live)
    digest = hashlib.sha256(base.read_bytes()).hexdigest()
    checks.write_text(digest + "  " + base.name)
    assert network_probe.verified_template(base) == digest


def test_tool_overrides(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(subprocess, "run", lambda cmd, **kw: calls.append(cmd))
    monkeypatch.setattr(network_probe, "sha", lambda p: "digest")
    network_probe.build_probe(tmp_path, tmp_path, ["lease"], installed=True,
                              cfg={"gcc": "my-compiler", "mkisofs": "my-packager"})
    assert [cmd[0] for cmd in calls] == ["my-compiler", "my-packager"]


def test_peer_commands_are_isolated():
    posix = router_sockets.peer_command({}, "linux")
    assert posix[0] == "unshare" and "--net" in posix
    with pytest.raises(ValueError):
        router_sockets.peer_command({}, "win32")
    windows = router_sockets.peer_command({"wsl_distro": "Testing"}, "win32")
    assert windows[1:3] == ["-d", "Testing"]
    assert windows[windows.index("--exec") + 1:][:2] == ["unshare", "--net"]
