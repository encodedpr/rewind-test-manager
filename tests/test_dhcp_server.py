"""Local socket and packet coverage for CORE-9574 and CORE-13077, without third-party servers."""
import json
import select
import time

import pytest

from vmtest.config import router_selected
from vmtest.drivers.dhcp_client import LeaseClient
from vmtest.drivers.router import MAC, probe_links
from vmtest.hv.network_probe import network_probe
from vmtest.hv.router import run_probe

pytestmark = pytest.mark.skipif(
    not router_selected("stock", "router"),
    reason="requires an isolated stock or router target",
)


def exchange(links, path, proc):
    sockets = [x[0] for x in links]
    clients = [LeaseClient(mac) for mac in MAC]
    lan = clients[0]
    replies, errors = [], []
    phase = log = None
    end = time.monotonic() + 25
    while time.monotonic() < end and proc.poll() is None:
        now = time.monotonic()
        log = path.read_text(errors="replace").replace("\0", "")
        if "CORE_DONE" in log:
            # The serial completion marker can arrive before the last Ethernet frame.
            end = min(end, now + .4)
            next_send = end
        current = "lan" if "LISTEN mode=lan" in log else "any" if "LISTEN mode=any" in log else None
        if current and phase != current:
            phase = current
            start = next_send = now
            # The negative control arrives before the LAN DISCOVER.
            sockets[1].sendto(clients[1].request(), links[1][1])
        if phase and now >= next_send and now - start > .5 and not lan.ack:
            sockets[0].sendto(lan.request(), links[0][1])
            next_send = now + 1
        for sock in select.select(sockets, [], [], .04)[0]:
            i = sockets.index(sock)
            frame, sender = sock.recvfrom(65536)
            if sender != links[i][1] or len(frame) < 42 or frame[6:12] != links[i][2]:
                continue
            if frame[12:15] != b"\x08\x00\x45" or frame[23] != 17 or frame[34:38] != b"\x00C\x00D":
                continue
            replies.append(dict(link=i, dst=frame[:6].hex(), ip=frame[30:34].hex()))
            if i == 0:
                try:
                    lan.receive(frame)
                except (AssertionError, ValueError) as exc:
                    errors.append(str(exc))
                if lan.offer:
                    next_send = 0
    assert log, "Guest exited before reporting DHCP results"
    return dict(log=log.splitlines(), replies=replies, errors=errors, offer=lan.offer, ack=lan.ack)


@pytest.fixture(scope="module")
def observed(target, run_dir):
    with network_probe(target, run_dir, ("dhcp",)) as (guest, links, evidence):
        warm = probe_links(links, guest.proc)
        assert all(warm["final_replies"]), warm
        path = run_dir / "probe.txt"
        run_probe(guest, path)
        result = exchange(links, path, guest.proc)
    result.update(evidence)
    (run_dir / "result.json").write_text(json.dumps(result, indent=2))
    print(result, flush=True)
    assert "CORE_DONE" in result["log"] and result["qemu_exit"] == 0
    return result


def test_core_9574_interfaces_and_bind(observed):
    log = observed["log"]
    for mode in ("any", "lan"):
        assert f"BIND mode={mode} error=0" in log
        assert f"RX mode={mode} link=1 type=1" in log
    assert "IFLIST error=0 links=3" in log


@pytest.mark.parametrize("flags", ["10", "14"])
def test_core_13077_adapter_addresses(observed, flags):
    assert f"GAA flags={flags} error=0 links=3" in observed["log"]


def test_lan_lease(observed):
    assert "TX type=2 bytes=300 error=0" in observed["log"]
    assert not observed["errors"], (observed["errors"], observed["replies"])
    assert observed["ack"] == observed["offer"] == "192.168.50.100"
    assert "TX type=5 bytes=300 error=0" in observed["log"]


def test_lan_listener_isolation(observed):
    assert "RX mode=any link=2 type=1" in observed["log"]
    assert "RX mode=lan link=1 type=1" in observed["log"]
    assert "RX mode=lan link=2 type=1" not in observed["log"]
    assert all(packet["link"] == 0 for packet in observed["replies"])
