"""Offline checks of the isolated DHCP peer, with no guest or host sockets."""
from struct import pack

import pytest

from vmtest.drivers.dhcp_client import BCAST, SERVER, LeaseClient
from vmtest.drivers.router import BROADCAST, COOKIE, MAC, _checksum, _ipv4


def reply(request, kind):
    boot = bytearray(request[42:282])
    boot[0] = 2
    boot[16:20] = b"\xc0\xa8\x32\x64"
    boot.extend(bytes([53, 1, kind, 54, 4]) + SERVER + bytes([51, 4, 0, 0, 14, 16, 255]))
    udp = pack("!HHHH", 67, 68, 308, 0) + boot.ljust(300, b"\0")
    check = _checksum(SERVER + BCAST + pack("!BBH", 0, 17, len(udp)) + udp)
    udp = udp[:6] + (check if check != bytes(2) else b"\xff\xff") + udp[8:]
    return BROADCAST + bytes.fromhex("5254006100010800") + _ipv4(SERVER, BCAST, 17, udp)


def test_exchange():
    client = LeaseClient()
    discover = client.request()
    assert discover[278:286] == COOKIE + bytes([53, 1, 1, 255])
    wan = LeaseClient(MAC[1]).request()
    assert wan[6:12] == wan[70:76] == MAC[1]
    client.receive(reply(wan, 2))
    assert client.offer is None
    with pytest.raises(AssertionError, match="before REQUEST"):
        client.receive(reply(discover, 5))
    client.receive(reply(discover, 2))
    request = client.request()
    assert request[46:50] == discover[46:50]
    assert request[282:298] == bytes([53, 1, 3, 50, 4, 192, 168, 50, 100, 54, 4]) + SERVER + b"\xff"
    client.receive(reply(request, 5))
    assert client.offer == client.ack == "192.168.50.100"


@pytest.mark.parametrize("offset,error", [(0, "addresses"), (22, "IPv4 checksum"), (300, "UDP checksum")])
def test_corrupt_offer(offset, error):
    client = LeaseClient()
    packet = bytearray(reply(client.request(), 2))
    packet[offset] ^= 1
    with pytest.raises(AssertionError, match=error):
        client.receive(bytes(packet))
    assert client.offer is None
