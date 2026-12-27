"""Single-client HTTP fixture for the isolated ReactOS WAN."""

import time
from struct import pack, unpack_from

from .router import GATEWAY, PEER, _checksum, _ipv4
from .router_tcp import ACK, FIN, PSH, SYN

CLIENT, SERVER = GATEWAY[1], PEER[1]
RESPONSE = (b"HTTP/1.0 200 OK\r\nContent-Length: 1048576\r\nConnection: close\r\n\r\n"
            + b"x" * 1048576)
MSS = 536  # IPv4 default without negotiating TCP options.


class Download:
    def __init__(self, send, server=SERVER):
        self.send = send
        self.server = server
        self.acked = self.connections = 0
        self.flow = None
        self.base = 0
        self.active = False

    def _send(self, seq, flags, data=b""):
        tcp = pack("!HHIIBBHHH", 80, self.flow[0], seq, self.next_seq, 0x50, flags, 8192, 0, 0) + data
        check = _checksum(self.server + CLIENT + pack("!BBH", 0, 6, len(tcp)) + tcp)
        self.send(_ipv4(self.server, CLIENT, 6, tcp[:16] + check + tcp[18:]))

    def receive(self, frame):
        if (len(frame) < 54 or frame[12:15] != b"\x08\x00\x45" or frame[23] != 6
                or frame[26:34] != CLIENT + self.server):
            return
        size = int.from_bytes(frame[16:18], "big")
        if size < 40 or 14 + size > len(frame) or int.from_bytes(frame[20:22], "big") & 0x3fff:
            return
        tcp = frame[34:14 + size]
        port, dst, seq, ack, offset, flags, window = unpack_from("!HHIIBBH", tcp)
        header = (offset >> 4) * 4
        if dst != 80 or not 20 <= header <= len(tcp):
            return
        if (_checksum(frame[14:34]) != bytes(2)
                or _checksum(CLIENT + self.server + pack("!BBH", 0, 6, len(tcp)) + tcp) != bytes(2)):
            return
        if flags & SYN and not flags & ACK:
            if self.flow != (port, seq):
                self.flow = (port, seq)
                self.base += 2000000
                self.next_seq = (seq + 1) & 0xffffffff
                self.request = b""
                self.sent = self.done = 0
                self.active = False
            self._send(self.base - 1, SYN | ACK)
            return
        if not self.flow or port != self.flow[0]:
            return
        if flags & 4:  # RST
            self.active = False
            self.flow = None
            return
        progress = ack - self.base
        if not flags & ACK or not self.done <= progress <= self.sent + (self.sent == len(RESPONSE)):
            return
        self.window = window
        if progress > self.done:
            self.connections += self.done == 0
            self.acked += min(progress, len(RESPONSE)) - self.done
            self.done = progress
            self.retry = time.monotonic() + .5
            if progress > len(RESPONSE):
                self.active = False
        data = tcp[header:]
        if not data and not flags & FIN:
            return
        if seq == self.next_seq:
            self.next_seq = (seq + len(data) + bool(flags & FIN)) & 0xffffffff
            if data:
                self.request += data
                if len(self.request) > 8192:
                    raise ValueError("Oversized HTTP request")
                if b"\r\n\r\n" in self.request:
                    if not self.request.startswith(b"GET /file HTTP/1.0\r\n"):
                        raise ValueError("Expected GET /file HTTP/1.0")
                    self.active = True
        self._send(self.base + self.sent + (self.sent == len(RESPONSE)), ACK)

    def tick(self):
        if not self.active:
            return
        now = time.monotonic()
        limit = min(self.done + min(self.window, 8 * MSS), len(RESPONSE))
        if self.sent == self.done and self.sent < len(RESPONSE):
            self.retry = now + .5
        elif now >= self.retry:
            self.retry = now + .5
            if self.done == len(RESPONSE):
                self._send(self.base + self.done, FIN | ACK)
                return
            limit = min(limit, self.done + MSS)
            if self.done < limit:
                self._send(self.base + self.done, PSH | ACK, RESPONSE[self.done:limit])
            return
        while self.sent < limit:
            end = min(self.sent + MSS, limit)
            flags = PSH | ACK | (FIN if end == len(RESPONSE) else 0)
            self._send(self.base + self.sent, flags, RESPONSE[self.sent:end])
            self.sent = end
