"""Exercise the TCP peers with an in-memory router."""

from struct import pack, unpack

import pytest

from vmtest.drivers.router import MAC, PEER, _checksum, _ipv4
from vmtest.drivers.router_tcp import TcpProbe

LINKS = [(None, None, bytes.fromhex(mac)) for mac in ("525400610001", "525400620001")]


def _forward(i, dst, ether_type, ip):
    assert dst == LINKS[i][2] and ether_type == 0x0800
    out = 1 - i
    assert ip[8:10] == b"\x40\x06" and ip[12:20] == PEER[i] + PEER[out]
    pseudo = ip[12:20] + pack("!BBH", 0, 6, len(ip) - 20)
    assert _checksum(ip[:20]) == _checksum(pseudo + ip[20:]) == bytes(2)
    frame = MAC[out] + LINKS[out][2] + b"\x08\x00" + _ipv4(PEER[i], PEER[out], 6, ip[20:], ttl=63)
    return out, frame.ljust(60, b"\0")


def test_tcp_closes_only_after_both_final_acks():
    sent = []
    probe = TcpProbe(lambda *args: sent.append(_forward(*args)), LINKS)
    probe.start()
    assert [i for i, _ in sent] == [1, 0]
    assert probe.result() == {"frames": [0, 0], "completed": [False, False]}
    next_seq = [[1000, 9000], [1000, 9000]]
    for step, flag in enumerate((2, 18, 16, 24, 24, 17, 16, 17, 16)):
        assert len(sent) == 2
        for client in range(2):
            i, frame = sent.pop(0)
            assert frame[47] == flag
            src, dst, seq, ack = unpack("!HHII", frame[34:46])
            ports = (41000 + client, 8080)
            assert (src, dst) == (ports[::-1] if i == client else ports)
            assert seq == next_seq[client][1 - i]
            assert ack == (next_seq[client][i] if step else 0)
            payload = frame[54:14 + int.from_bytes(frame[16:18], "big")]
            assert payload == {3: b"request", 4: b"response"}.get(step, b"")
            next_seq[client][1 - i] += len(payload) + (step in (0, 1, 5, 7))
            if step == 8:
                assert not probe.result()["completed"][client]
            probe.receive(i, frame)
    assert not sent
    assert probe.result() == {"frames": [9, 9], "completed": [True, True]}


@pytest.mark.parametrize("offset", [0, 6, 22, 24, 26, 30, 38, 42, 47, 50])
def test_invalid_forwarding_cannot_advance_tcp(offset):
    sent = []
    probe = TcpProbe(lambda *args: sent.append(_forward(*args)), LINKS)
    probe.start()
    i, frame = sent[0]
    damaged = bytearray(frame)
    damaged[offset] ^= 1
    with pytest.raises(AssertionError):
        probe.receive(i, bytes(damaged))
    assert len(sent) == 2


def test_replayed_syn_cannot_advance_tcp():
    sent = []
    probe = TcpProbe(lambda *args: sent.append(_forward(*args)), LINKS)
    probe.start()
    probe.receive(*sent[0])
    with pytest.raises(AssertionError):
        probe.receive(*sent[0])
    assert len(sent) == 3
