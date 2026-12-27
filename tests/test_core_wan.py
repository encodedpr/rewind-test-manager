"""Run from ros-vm-tests with an i386 Windows cross-compiler available.

    # Set VMTEST_TARGETS to your private isolated router profile.
    $env:VMTEST_TARGET = 'stock'  # repeat with 'router'
    python -B -m pytest -v -s -p no:cacheprovider tests/test_core_wan.py

For the stock installed check set VMTEST_LEASE_TEMPLATE to a private
.vdi.template file with an adjacent SHA256SUMS.
The live and installed runs are serial. Only the installed run needs a disk.
"""
import json
import os
from datetime import datetime, timezone

import pytest

from vmtest.config import router_selected
from vmtest.drivers.core_http import RESPONSE
from vmtest.drivers.core_wan import exercise_wan
from vmtest.hv.network_probe import network_probe
from vmtest.hv.router import run_probe, run_renewed_probe, set_wan

pytestmark = pytest.mark.skipif(
    not router_selected("stock", "router"),
    reason="requires isolated stock or router network target",
)


def run_suite(target, run_dir, template=None):
    with network_probe(target, run_dir, ("wan", "lease", "connectex", "udp"), template=template) as (guest, links, evidence):
        path = run_dir / "probe.txt"
        result = exercise_wan(links, guest, path, lambda: run_probe(guest, path, installed=bool(template)),
                              cable=None if template else lambda up: set_wan(guest, up),
                              relaunch=lambda: run_renewed_probe(guest, path))
    result.update(evidence)
    (run_dir / "result.json").write_text(json.dumps(result, indent=2))
    print(result, flush=True)
    assert result["qemu_exit"] == 0 and all(result["leases"]) and "CORE_START" in result["log"]
    return result


@pytest.fixture(scope="module")
def observed(target, run_dir):
    return run_suite(target, run_dir)


def fields(result, prefix):
    rows = [line for line in result["log"] if line.startswith(prefix)]
    assert len(rows) == 1, (prefix, rows)
    return dict(pair.split("=", 1) for pair in rows[0].split()[1:])


@pytest.mark.parametrize("ip", ["192.0.2.10", "198.51.100.20"])
def test_core_10454(observed, ip):
    tcp = fields(observed, "TCP ip=" + ip + " ")
    if ip == "198.51.100.20":
        assert fields(observed, "WAN ") == {"gateway": "192.0.2.30", "defaults": "1"}
        assert [1, "192.0.2.30"] in observed["arp"]
        assert not any(target == ip for _, target in observed["arp"])
    assert tcp["error"] == "0" and tcp["valid"] == "1", tcp
    assert int(tcp["bytes"]) == observed["acked"][ip] == len(RESPONSE)


@pytest.mark.parametrize("name", ["direct", "gateway", "wrongid", "question"])
def test_core_14028(observed, name):
    dns = fields(observed, "DNS name=" + name + ".test.")
    if name != "direct":
        assert [name, True, "192.0.2.30" if name == "gateway" else "192.0.2.10"] in observed["dns"]
    assert [name, False, "192.0.2.10"] in observed["dns"]
    # An unconfigured gateway must not silently replace the configured resolver.
    assert dns["error"] == "0" and dns["ip"] == "203.0.113.42", dns


def test_core_14028_fallback(observed):
    dns = fields(observed, "DNS name=fallback.test.")
    assert observed["fallback"][0] == "192.0.2.10"
    assert ["fallback", False, "192.0.2.53"] in observed["dns"]
    assert dns["error"] == "0" and dns["ip"] == "203.0.113.42"


@pytest.fixture(scope="module")
def renewed(observed):
    assert observed["renewed"] and "CORE_DONE" in observed["later"], observed["later"]
    return {"log": observed["later"]}


def test_core_10454_withdrawal(observed, renewed):
    row = fields(renewed, "TCP ip=198.51.100.21 ")
    assert fields(renewed, "WAN ") == {"gateway": "0.0.0.0", "defaults": "0"}
    assert row["bytes"] == "0" and row["stage"] == "connect", row
    assert row["exception"] == "1" or row["error"] in ("10051", "10065"), row
    assert observed["withdrawn_packets"] == 0
    assert not any(ip == "198.51.100.21" for _, ip in observed["arp"])


def test_core_10454_static_after_mac_change(observed, renewed):
    ip = "203.0.113.20"
    row = fields(renewed, "TCP ip=" + ip + " ")
    assert row["error"] == "0" and row["valid"] == "1", row
    assert int(row["bytes"]) == observed["acked"][ip] == len(RESPONSE)
    assert not any(target == ip for _, target in observed["arp"])


def test_core_14028_configured_gateway(observed, renewed):
    row = fields(renewed, "DNS name=configured.test.")
    assert ["configured", False, "192.0.2.30"] in observed["dns"]
    assert row["error"] == "0" and row["ip"] == "203.0.113.42"


def check_lease(observed):
    row = fields(observed, "LEASE ")
    assert row["error"] == "0" and row["ip"] == "192.0.2.1", row
    assert int(row["expires"]) - int(row["obtained"]) == 3600
    assert 0 <= int(row["now"]) - int(row["obtained"]) < 180
    for name in ("obtained", "expires"):
        assert row[name] == row["reg_" + name]
        tz = fields(observed, "TZ sample=" + name)
        assert tz["utc"] == datetime.fromtimestamp(int(row[name]), timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
        assert tz["crt"] == tz["system"] != "-"


def test_core_18348_lease(observed):
    check_lease(observed)


def test_core_18348_reacquired(observed, renewed):
    check_lease(renewed)
    assert int(fields(renewed, "LEASE ")["obtained"]) > int(fields(observed, "LEASE ")["obtained"])


@pytest.fixture
def installed_dir(run_dir):
    directory = run_dir / "installed"
    directory.mkdir()
    return directory


@pytest.mark.skipif(os.getenv("VMTEST_TARGET") != "stock" or not os.getenv("VMTEST_LEASE_TEMPLATE"),
                    reason="requires verified installed stock template")
def test_core_18348_installed(target, installed_dir):
    result = run_suite(target, installed_dir, os.environ["VMTEST_LEASE_TEMPLATE"])
    assert "CORE_DONE" in result["log"]
    assert fields(result, "TZ sample=obtained")["utc"].startswith("2024-07-15")
    check_lease(result)
    output = result["log"][:result["log"].index("CORE_START")]
    position = 0
    for name in ("obtained", "expires"):
        expected, = [line.split(" ", 2)[2] for line in result["log"] if line.startswith("DISPLAY " + name + " ")]
        matches = [idx for idx, line in enumerate(output) if idx >= position and line.rstrip().endswith(expected)]
        assert matches, expected
        position = matches[0] + 1


def test_core_18348_clock_change(observed):
    before = fields(observed, "TZ sample=pre_jump")
    after = fields(observed, "TZ sample=post_jump")
    assert before["western"] == "2024-03-31T01:30:00"
    assert after["western"] == "2024-03-31T03:30:00"


@pytest.mark.parametrize("sample,expected", [("winter", "2024-01-15T13:00:00"), ("summer", "2024-07-15T14:00:00")])
def test_core_18348_seasons(observed, sample, expected):
    tz = fields(observed, "TZ sample=" + sample)
    assert tz["western"] == tz["controlled"] == expected, tz


def test_core_17174(observed):
    row = fields(observed, "CONNECTEX ")
    assert row["error"] == "0" and row["bytes"] == "8", row
    assert all(row[key] == "1" for key in ("extension", "connected", "data", "updated", "peer")), row
    assert "CORE_DONE" in observed["log"]


def test_core_17174_refusal(observed):
    row = fields(observed, "CONNECTEX ")
    assert row["refused"] == "1", row


@pytest.mark.parametrize("op", ["wsasendto", "wsarecvfrom"])
def test_core_17526(observed, op):
    for case in ("control", "multi"):
        row = fields(observed, "UDP case=" + op + "_" + case + " ")
        assert row["status"] == "PASS" and row["peer"] == "1", row
        assert row["data"] == "4142434445464748"
