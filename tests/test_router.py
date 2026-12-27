"""Diskless forwarding qualification. Use an explicit isolated router target."""

import hashlib
import json
import os
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from vmtest.config import router_selected
from vmtest.drivers.router import probe_gateways, probe_links
from vmtest.hv.router import available_memory, configure_gateways, diskless_router, enable_forwarding, router_revisions

pytestmark = pytest.mark.skipif(
    not router_selected("stock", "router", "forwarding", "gateway", "load", "speed", "mtu"),
    reason="requires the isolated router targets file",
)


@pytest.fixture(scope="module")
def observed(target, run_dir):
    name, cfg = target
    assert name in ("router", "stock", "forwarding", "mtu", "gateway", "load", "speed")
    assert cfg["hypervisor"] == "qemu"
    iso = Path(cfg["iso"]).resolve(strict=True)
    revisions = router_revisions(cfg)
    with iso.open("rb") as image:
        base_sha = sha = hashlib.file_digest(image, "sha256").hexdigest()
    if cfg["forwarding"]:
        iso = enable_forwarding(iso, run_dir / "forwarding.iso")
        with iso.open("rb") as image:
            sha = hashlib.file_digest(image, "sha256").hexdigest()
    with diskless_router(cfg, iso, run_dir) as (guest, links):
        for _ in range(2):
            time.sleep(1.5)
            guest.send_keys("ENTER")
        result = probe_links(links, guest.proc, mixed_mtu=name == "mtu")
        if name == "gateway":
            configure_gateways(guest, run_dir / "routes.txt")
            result["gateway"] = probe_gateways(links)
        if name == "load":
            from vmtest.drivers.router_sockets import exercise_sockets
            path = run_dir / "routes.txt"
            memory = [available_memory(guest, path, first=True)]
            with ThreadPoolExecutor(max_workers=1) as pool:
                peers = pool.submit(exercise_sockets, links, run_dir, cfg=cfg, sustained=True)
                while not peers.done():
                    time.sleep(6)
                    memory.append(available_memory(guest, path))
                result["sockets"] = peers.result()
            time.sleep(5)
            memory.append(available_memory(guest, path))
            result["free_bytes"] = memory
        elif name == "speed":
            from vmtest.drivers.router_sockets import exercise_sockets
            result["speed"] = exercise_sockets(links, run_dir, cfg=cfg, full_speed=True)
        elif os.getenv("VMTEST_ROUTER_SOCKETS") == "1":
            from vmtest.drivers.router_sockets import exercise_sockets
            result["sockets"] = exercise_sockets(links, run_dir, cfg=cfg, remote_net=name == "gateway")
        if name == "gateway":
            configure_gateways(guest, run_dir / "routes.txt", remove=True)
            result["fallback"] = probe_gateways(links, fallback=True)
    result.update(iso=str(iso), sha256=sha, base_sha256=base_sha, worktree_heads=revisions,
                  qemu_exit=guest.proc.returncode,
                  expect_forwarding=cfg["forwarding"], mixed_mtu=name == "mtu")
    (run_dir / "result.json").write_text(json.dumps(result, indent=2))
    print(run_dir, result)
    assert result["qemu_exit"] == 0
    assert result["local_replies"] == result["final_replies"] == [True, True]
    return result


def test_interfaces(observed):
    assert observed["local_replies"] == [True, True]
    assert observed["probe_pairs"] == 5


def test_dhcp_stays_on_client_link(observed):
    assert all(n >= 2 for n in observed["dhcp_requests"])
    assert observed["dhcp_wrong_link"] == [0, 0]


def test_transit(observed):
    assert observed["probe_pairs"] == 5, "both interfaces must answer before testing transit"
    expected = [5, 5] if observed["expect_forwarding"] else [0, 0]
    assert observed["crossings"] == expected
    assert observed["forwarded"] == expected


def test_no_echo_to_group_or_external_loopback(observed):
    assert observed["unexpected_echo_replies"] == [0, 0]


def test_udp_mtu_fragments_and_cold_arp(observed):
    enabled = observed["expect_forwarding"]
    assert [n > 0 for n in observed["arp_queries"]] == [enabled, enabled]
    expected = ["first", "last", "mtu"] if enabled else []
    assert observed["udp"] == [expected, expected]


def test_no_local_reply_to_transit(observed):
    assert observed["probe_pairs"] == 5
    assert observed["local_replies_to_transit"] == [0, 0]


def test_forwarding_errors(observed):
    expected = ["network", "ttl"] if observed["expect_forwarding"] else []
    lan = (["df"] if observed["mixed_mtu"] else []) + expected
    assert observed["icmp_errors"] == [lan, expected]


def test_tcp_exchange_both_ways(observed):
    enabled = observed["expect_forwarding"]
    assert observed["tcp"]["completed"] == [enabled, enabled]
    assert observed["tcp"]["frames"] == ([9, 9] if enabled else [0, 0])


def test_fragmentation(observed):
    assert observed["fragments"] == ([0, 185] if observed["mixed_mtu"] else [])


@pytest.mark.skipif(os.getenv("VMTEST_TARGET") != "gateway", reason="requires gateway target")
def test_gateway_routes(observed, run_dir):
    table = (run_dir / "routes.txt").read_text(errors="replace").replace("\0", "")
    for network, mask, via, metric in [("0.0.0.0", "0.0.0.0", "192.0.2.10", "1"),
                                       ("198.51.100.0", "255.255.255.0", "192.0.2.10", "15"),
                                       ("198.51.100.0", "255.255.255.0", "192.0.2.20", "9")]:
        assert any(row.split() == [network, mask, via, "192.0.2.1", metric]
                   for row in table.splitlines()), table
    assert observed["gateway"] == {"out": [1, 1], "back": [1, 1], "ttl": [1, 1]}
    assert observed["fallback"] == observed["gateway"]


@pytest.mark.skipif(os.getenv("VMTEST_TARGET") != "speed", reason="unpaced transfer target")
def test_full_speed(observed):
    for peer in observed["speed"]:
        assert peer["gateway_ping"] and peer["sent_tcp"]
        transfer = peer["transfer"]
        assert transfer["bytes"] == 12_500_000 and transfer["seconds"] > 0
        assert transfer["sent_sha256"] == transfer["received_sha256"]
        assert transfer["mbps"] == pytest.approx(100 / transfer["seconds"])


@pytest.mark.skipif(os.getenv("VMTEST_TARGET") != "load", reason="sustained traffic target")
def test_sustained(observed):
    for peer in observed["sockets"]:
        load = peer["load"]
        assert load["seconds"] >= 30 and load["tcp_streams"] == 2
        assert load["tcp_bytes"] == 4194304 and load["digest_ok"] and load["tcp_mbps"] >= .5
        assert load["udp_sent"] == load["udp_received"] + load["udp_lost"] == 640
        assert load["udp_lost"] <= 6 and not load["udp_duplicates"]
    free = observed["free_bytes"]
    assert len(free) >= 4 and min(free) > 0
    # Allow 1% of the 1 GiB guest for transient allocations and shell activity.
    assert free[0] - free[-1] < 10 * 1024 * 1024


@pytest.mark.skipif(os.getenv("VMTEST_TARGET") == "speed" or
                    (os.getenv("VMTEST_ROUTER_SOCKETS") != "1" and os.getenv("VMTEST_TARGET") != "load"),
                    reason="optional Linux socket peers")
def test_socket_apps(observed):
    enabled = observed["expect_forwarding"]
    for peer in observed["sockets"]:
        assert peer["gateway_ping"] and peer["sent_tcp"] and peer["sent_udp"]
        assert peer["tcp_bytes"] == (262144 if enabled else 0)
        assert peer["udp_reply"] == enabled
        assert peer["tcp_accepted"] == peer["udp_received"] == enabled
        assert peer["retransmitted"] == enabled
