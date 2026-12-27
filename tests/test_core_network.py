"""Run from the host with an i386 Windows cross-compiler available.

    # Set VMTEST_TARGETS to your private isolated router profile.
    $env:VMTEST_TARGET = 'stock'  # repeat with 'router' for the candidate
    python -B -m pytest -v -s -p no:cacheprovider tests/test_core_network.py

The probe CD is made from the selected Debug build manifest. No installed OS,
external traffic or screenshots. Run core.exe udp on Windows for a loopback control.
"""
import json

import pytest

from vmtest.config import router_selected
from vmtest.drivers.core_net import exercise
from vmtest.hv.network_probe import network_probe
from vmtest.hv.router import run_probe, set_wan

pytestmark = pytest.mark.skipif(
    not router_selected("stock", "router"),
    reason="requires isolated stock or router network target",
)


@pytest.fixture(scope="module")
def observed(target, run_dir):
    with network_probe(target, run_dir, ("net", "udp", "status")) as (guest, links, evidence):
        result, output = exercise(links, guest, run_dir, lambda: run_probe(guest, run_dir / "probe.txt"),
                                  lambda up: set_wan(guest, up))
    result.update(evidence)
    (run_dir / "result.json").write_text(json.dumps(result, indent=2))
    print(output, result, flush=True)
    records = {}
    for line in output.splitlines():
        if line.startswith(("UDP ", "API ", "STATUS ")):
            kind, *values = line.split()
            fields = dict(v.split("=", 1) for v in values)
            records[kind, fields.get("case", fields.get("phase"))] = fields
    return records, result


def check_udp(observed, control, variant):
    records, _ = observed
    for key in (control, variant):
        record = records["UDP", key]
        assert record["status"] == "PASS", record
        assert record["sent"] == record["received"] == "8"
        assert record["peer"] == "1"
        assert record["data"] == "4142434445464748"


def test_core_17521(observed):
    check_udp(observed, "sendto_control", "sendto_null")
    peer = observed[0]["UDP", "no_peer"]
    assert (peer["sent"], peer["send_err"]) == ("-1", "10057")  # WSAENOTCONN
    check_udp(observed, "sendto_control", "async_null")


@pytest.mark.parametrize("op", ["wsasendto", "wsarecvfrom"])
def test_core_17526(observed, op):
    check_udp(observed, op + "_control", op + "_multi")
    if op == "wsarecvfrom":
        short = observed[0]["UDP", "wsarecvfrom_short"]
        assert short["status"] == "PASS" and short["recv_err"] == "10040" and short["peer"] == "1"


def test_core_20130(observed):
    records, result = observed
    assert result["cuts"] and result["leases"][1] > result["cuts"][0]["leases"]
    assigned = ("1", "192.0.2.1", "255.255.255.0")
    for phase in ("before", "later", "held"):
        ui = records["STATUS", phase]
        assert ui["error"] == "0", ui
        assert (ui["dhcp"], ui["ip"], ui["mask"]) == assigned, ui
    first = records["STATUS", "first"]
    assert first["error"] == "0"
    assert (first["dhcp"], first["ip"], first["mask"]) in (assigned, ("2", "-", "-")), first


def test_core_20887(observed, run_dir):
    _, result = observed
    assert not result.get("crash"), result
    assert result["done"] and result["qemu_exit"] == 0, result
    assert result["connections"] == 3 and len(result["cuts"]) == 4
    assert result["leases"][1] > result["cuts"][-1]["leases"]
    downloads = [int(line.split("bytes=")[1]) for line in (run_dir / "probe.txt").read_text().splitlines()
                 if line.startswith("HTTP trial=")]
    assert len(downloads) == 3 and all(0 < n < 1048576 for n in downloads)
    for a, b in zip(result["cuts"], result["cuts"][1:]):
        assert 32768 <= b["acked"] - a["acked"] < 1048576
