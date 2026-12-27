"""Diskless two-NIC recovery tests. No desktop VM or host network access."""
import hashlib
import json
import time
from pathlib import Path

import pytest

from vmtest.config import router_selected
from vmtest.drivers.router_recovery import exercise_recovery, NEW_MAC
from vmtest.hv.router import diskless_router, enable_forwarding, set_wan

pytestmark = pytest.mark.skipif(
    not router_selected("recovery"),
    reason="requires isolated recovery target")


@pytest.fixture(scope="module")
def recovery(target, run_dir):
    name, cfg = target
    assert name == "recovery" and cfg["forwarding"] and cfg["hypervisor"] == "qemu"
    base = Path(cfg["iso"]).resolve(strict=True)
    iso = enable_forwarding(base, run_dir / "forwarding.iso")
    with base.open("rb") as image:
        base_sha = hashlib.file_digest(image, "sha256").hexdigest()
    with diskless_router(cfg, iso, run_dir) as (guest, links):
        for _ in range(2):
            time.sleep(1.5)
            guest.send_keys("ENTER")
        result = exercise_recovery(links, lambda up: set_wan(guest, up))
    with iso.open("rb") as image:
        result["sha256"] = hashlib.file_digest(image, "sha256").hexdigest()
    result["base_sha256"] = base_sha
    result["qemu_exit"] = guest.proc.returncode
    (run_dir / "result.json").write_text(json.dumps(result, indent=2))
    print(run_dir, result)
    assert result["qemu_exit"] == 0
    return result


def test_lease_changes(recovery):
    assert recovery["renewals"][1] >= 4
    assert recovery["traffic"][1] == recovery["traffic"][2] == ["02000062001e"]
    assert recovery["traffic"][3] == ["02000062001f"]


def test_withdraw_default(recovery):
    assert 4 in recovery["missing"] and 4 not in recovery["traffic"]


def test_arp_expiry(recovery):
    assert len(recovery["arp"]) >= 3
    assert 5 not in recovery["traffic"]
    assert recovery["traffic"][6] == ["020000620020"]


def test_gateway_moves(recovery):
    assert recovery["traffic"][8] == ["020000620020"]
    assert recovery["traffic"][7] == [NEW_MAC.hex()]


def test_lan_survives(recovery):
    for seq in range(10, 18):
        assert (0, seq) in recovery["pings"] and (1, seq) not in recovery["pings"]
        assert seq not in recovery["traffic"]
    assert recovery["lan_renewed"] and sum(recovery["acks"]) >= 22


def test_wan_recovers(recovery):
    assert recovery["new_lease"] and (1, 20) in recovery["pings"]
    assert recovery["traffic"][20] == ["02000062001f"]
