"""Deterministic TCP exchanges for the two isolated router links."""

from struct import pack

from .router import MAC, PEER, _checksum, _ipv4

SYN, FIN, ACK, PSH = 2, 1, 16, 8


def _exchange(client):
    server = 1 - client
    ports = [8080, 8080]
    ports[client] = 41000 + client
    seq = [1000, 9000]
    for i, flags, data in (
        (client, SYN, b""),
        (server, SYN | ACK, b""),
        (client, ACK, b""),
        (client, PSH | ACK, b"request"),
        (server, PSH | ACK, b"response"),
        (client, FIN | ACK, b""),
        (server, ACK, b""),
        (server, FIN | ACK, b""),
        (client, ACK, b""),
    ):
        other = 1 - i
        ack = seq[other] if flags & ACK else 0
        segment = pack("!HHIIBBHHH", ports[i], ports[other], seq[i], ack, 0x50, flags, 8192, 0, 0) + data
        pseudo = PEER[i] + PEER[other] + pack("!BBH", 0, 6, len(segment))
        yield i, segment[:16] + _checksum(pseudo + segment) + segment[18:]
        seq[i] += len(data) + bool(flags & (SYN | FIN))


class TcpProbe:
    def __init__(self, send, links):
        self.send = send
        self.links = links
        self.frames = [0, 0]
        self.completed = [False, False]
        self.flows = [_exchange(0), _exchange(1)]
        self.expected = [None, None]

    def start(self):
        for client in range(2):
            self._advance(client)

    def _advance(self, client):
        packet = next(self.flows[client], None)
        if packet is None:
            self.completed[client] = True
            self.expected[client] = None
            return
        i, segment = packet
        out = 1 - i
        ip = _ipv4(PEER[i], PEER[out], 6, segment, ttl=63)
        self.expected[client] = (out, MAC[out] + self.links[out][2] + b"\x08\x00" + ip)
        self.send(i, self.links[i][2], 0x0800, _ipv4(PEER[i], PEER[out], 6, segment))

    def receive(self, i, frame):
        if frame[23] != 6:
            return
        # Ignore Ethernet padding beyond the IPv4 total length.
        packet = frame[:14 + int.from_bytes(frame[16:18], "big")]
        assert (i, packet) in self.expected, f"unexpected TCP segment on link {i}"
        self.frames[i] += 1
        self._advance(self.expected.index((i, packet)))

    def result(self):
        return {"frames": self.frames, "completed": self.completed}
