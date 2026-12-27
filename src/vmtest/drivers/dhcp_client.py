"""One DHCP lease exchange on the router's isolated LAN."""

from ipaddress import IPv4Address
from os import urandom
from struct import pack, unpack

from .router import BROADCAST, COOKIE, GATEWAY, MAC, _checksum, _ipv4

SERVER = GATEWAY[0]
CLIENT = MAC[0]
BCAST = BROADCAST[:4]


def _options(data):
    options = {}
    pos = 0
    while pos < len(data):
        code = data[pos]
        pos += 1
        if code == 0:
            continue
        if code == 255:
            return options
        if pos == len(data) or pos + 1 + data[pos] > len(data):
            raise ValueError(f"Truncated DHCP option {code}")
        size = data[pos]
        pos += 1
        options[code] = options.get(code, b"") + data[pos:pos + size]
        pos += size
    raise ValueError("Missing DHCP end option")


class LeaseClient:
    def __init__(self, mac=CLIENT):
        self.mac = mac
        self.offer = self.ack = None
        self._requested = False
        self._xid = urandom(4)

    def request(self):
        """Broadcast DISCOVER or repeat REQUEST for the same offer."""
        options = bytes([53, 1, 1])
        if self.offer:
            self._requested = True
            options = bytes([53, 1, 3, 50, 4]) + IPv4Address(self.offer).packed + bytes([54, 4]) + SERVER
        boot = (bytes([1, 1, 6, 0]) + self._xid + pack("!HH", 0, 0x8000)
                + bytes(16) + self.mac + bytes(202) + COOKIE + options + b"\xff")
        udp = pack("!HHHH", 68, 67, 308, 0) + boot.ljust(300, b"\0")
        check = _checksum(bytes(4) + BCAST + pack("!BBH", 0, 17, len(udp)) + udp)
        udp = udp[:6] + (check if check != bytes(2) else b"\xff\xff") + udp[8:]
        return BROADCAST + self.mac + b"\x08\x00" + _ipv4(bytes(4), BCAST, 17, udp)

    def receive(self, frame):
        """Ignore unrelated traffic and validate replies to this transaction."""
        if len(frame) < 34 or frame[12:14] != b"\x08\x00" or frame[23] != 17:
            return
        ip = frame[14:]
        header = (ip[0] & 15) * 4
        udp = ip[header:]
        if udp[:4] != pack("!HH", 67, 68):
            return
        boot = udp[8:]
        if boot[4:8] != self._xid or boot[28:34] != self.mac:
            return
        size = int.from_bytes(ip[2:4], "big")
        assert ip[0] >> 4 == 4 and header >= 20 and size <= len(ip), "Invalid DHCP IPv4 length/version"
        assert not (int.from_bytes(ip[6:8], "big") & 0xbfff) and ip[8], "Invalid DHCP flags or TTL"
        assert _checksum(ip[:header]) == bytes(2), "Invalid DHCP IPv4 checksum"
        assert frame[:6] == BROADCAST and ip[12:20] == SERVER + BCAST, "Unexpected DHCP addresses"
        length, check = unpack("!HH", udp[4:8])
        assert length == size - header and length >= 248, "Invalid DHCP UDP length"
        if check:
            pseudo = ip[12:20] + pack("!BBH", 0, 17, length)
            assert _checksum(pseudo + udp[:length]) == bytes(2), "Invalid DHCP UDP checksum"
        assert boot[:4] == bytes([2, 1, 6, 0]) and boot[236:240] == COOKIE, "Invalid DHCP BOOTREPLY"
        options = _options(boot[240:length - 8])
        kind = options.get(53)
        assert kind in (b"\x02", b"\x05"), f"Expected DHCP OFFER or ACK, got {kind!r}"
        assert options.get(54) == SERVER, f"Unexpected DHCP server ID {options.get(54)!r}"
        lease = options.get(51, b"")
        assert len(lease) == 4 and lease != bytes(4), "Missing or invalid DHCP lease time"
        address = str(IPv4Address(boot[16:20]))
        assert boot[16:19] == SERVER[:3] and 100 <= boot[19] <= 109, f"Out-of-pool lease {address}"
        assert self.offer in (None, address), f"Lease changed from {self.offer} to {address}"
        if kind == b"\x02":
            self.offer = address
        else:
            assert self._requested, "DHCP ACK before REQUEST"
            self.ack = address
