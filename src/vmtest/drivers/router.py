"""Two private Ethernet peers for the diskless router test. No host NIC access."""

import select
import socket
import time
from struct import pack, unpack

GATEWAY = (socket.inet_aton("192.168.50.1"), socket.inet_aton("192.0.2.1"))
PEER = tuple(ip[:3] + b"\x0a" for ip in GATEWAY)
MAC = (bytes.fromhex("020000610010"), bytes.fromhex("020000620010"))
BROADCAST = b"\xff" * 6
ARP = pack("!HHBB", 1, 0x0800, 6, 4)
COOKIE = b"\x63\x82\x53\x63"


def _checksum(data):
    data += bytes(len(data) % 2)
    total = sum(unpack(f"!{len(data) // 2}H", data))
    while total > 65535:
        total = (total & 65535) + (total >> 16)
    return pack("!H", total ^ 65535)


def _ipv4(src, dst, proto, payload, *, ttl=64, flags=0):
    header = pack("!BBHHHBBH4s4s", 0x45, 0, len(payload) + 20, 1, flags, ttl, proto, 0, src, dst)
    return header[:10] + _checksum(header) + header[12:] + payload


def _echo(src, dst, seq, *, ttl=64):
    data = pack("!BBHHH", 8, 0, 0, 0x7253, seq) + b"router-lab-" + dst
    return _ipv4(src, dst, 1, data[:2] + _checksum(data) + data[4:], ttl=ttl)


def probe_gateways(links, *, fallback=False):
    """Check the Ethernet next hop independently from the IPv4 destination."""
    remote = tuple(map(socket.inet_aton, ("203.0.113.40", "198.51.100.40")))
    hops = {PEER[1]: MAC[1], socket.inet_aton("192.0.2.20"): bytes.fromhex("020000001001")}
    expected = [MAC[1], MAC[1]] if fallback else list(hops.values())
    counts = {key: [0, 0] for key in ("out", "back", "ttl")}
    sockets = [link[0] for link in links]

    def send(i, src, packet):
        sock, addr, guest = links[i]
        sock.sendto((guest + src + packet).ljust(60, b"\0"), addr)

    for j, mac in enumerate(expected):
        send(0, MAC[0], b"\x08\x00" + _echo(PEER[0], remote[j], 21+j))
        send(1, mac, b"\x08\x00" + _echo(remote[j], PEER[0], 23+j))
        send(1, mac, b"\x08\x00" + _echo(remote[j], PEER[0], 25+j, ttl=1))
    end = time.monotonic() + 3
    while time.monotonic() < end:
        for sock in select.select(sockets, [], [], .1)[0]:
            i = sockets.index(sock)
            frame, addr = sock.recvfrom(65535)
            if addr != links[i][1] or frame[6:12] != links[i][2]:
                continue
            if frame[12:22] == b"\x08\x06" + ARP + b"\0\1":
                target = frame[38:42]
                assert target not in remote
                if i and target in hops:
                    mac = hops[target]
                    send(i, mac, b"\x08\x06" + ARP + b"\0\2" + mac + target + frame[22:32])
            if frame[12:14] != b"\x08\x00" or frame[23] != 1:
                continue
            for j, mac in enumerate(expected):
                if frame[14:57] == _echo(PEER[0], remote[j], 21+j, ttl=63):
                    assert i == 1 and frame[:6] == mac
                    counts["out"][j] += 1
                if frame[14:57] == _echo(remote[j], PEER[0], 23+j, ttl=63):
                    assert i == 0 and frame[:6] == MAC[0]
                    counts["back"][j] += 1
                if frame[42:85] == _echo(remote[j], PEER[0], 25+j, ttl=1):
                    assert i == 1 and frame[:6] == mac and frame[34:36] == b"\x0b\0"
                    assert frame[26:34] == GATEWAY[1] + remote[j]
                    assert _checksum(frame[14:34]) == _checksum(frame[34:85]) == bytes(2)
                    counts["ttl"][j] += 1
    return counts


def _udp(src, dst, length):
    data = pack("!HHHH", 40001, 40002, length, 0) + b"router-udp".ljust(length - 8, b".")
    pseudo = src + dst + pack("!BBH", 0, 17, length)
    return data[:6] + _checksum(pseudo + data) + data[8:]


def _dhcp(i, request, mac, *, router=None, renewal=None, dns=None):
    if request[28:34] != mac or request[236:240] != COOKIE:
        return
    pos = 240
    while pos < len(request):
        code = request[pos]
        pos += 1
        if code == 0:
            continue
        if code == 255 or pos >= len(request):
            return
        size = request[pos]
        pos += 1
        if code == 53 and size == 1 and pos < len(request):
            kind = {1: 2, 3: 5}.get(request[pos])
            if not kind:
                return
            break
        pos += size
    else:
        return
    options = b""
    if router:
        options += b"\x03\x04" + router
    if renewal:
        options += b"\x3a\x04" + pack("!I", renewal)
    if dns:
        if len(dns) not in (4, 8):
            raise ValueError("Expected one or two IPv4 DNS servers")
        options += bytes([6, len(dns)]) + dns
    # The gateway is always a simulated peer on this link.
    reply = (b"\x02\x01\x06\x00" + request[4:12] + bytes(4) + GATEWAY[i] + PEER[i]
             + bytes(4) + mac + bytes(202) + COOKIE + bytes([53, 1, kind, 54, 4])
             + PEER[i] + bytes([51, 4]) + pack("!I", 3600) + bytes([1, 4, 255, 255, 255, 0]) + options + b"\xff")
    udp = pack("!HHHH", 67, 68, 308, 0) + reply.ljust(300, b"\0")
    # Exercise both broadcast and pre-lease unicast replies.
    return _ipv4(PEER[i], GATEWAY[i] if i else BROADCAST[:4], 17, udp)


def _error_probes(i, mixed_mtu):
    src, dst = PEER[i], PEER[1-i]
    remote = socket.inet_aton("198.51.100.10")
    probes = {
        (11, 0): ("ttl", _ipv4(src, dst, 17, _udp(src, dst, 96), ttl=1)),
        (3, 0): ("network", _ipv4(src, remote, 17, _udp(src, remote, 96))),
    }
    if mixed_mtu and i == 0:
        probes[3, 4] = ("df", _ipv4(src, dst, 17, _udp(src, dst, 1484), flags=0x4000))
    return probes


def _check_error(i, frame, mixed_mtu):
    size = int.from_bytes(frame[16:18], "big")
    assert 56 <= size <= 576 and len(frame) >= 14 + size
    assert frame[:6] == MAC[i] and frame[26:34] == GATEWAY[i] + PEER[i]
    assert _checksum(frame[14:34]) == _checksum(frame[34:14+size]) == bytes(2)
    name, original = _error_probes(i, mixed_mtu)[frame[34], frame[35]]
    assert frame[38:42] == pack("!I", 1500 if name == "df" else 0)
    assert frame[42:14+size] == original[:size-28]
    return name


def probe_links(links, proc, *, mixed_mtu=False):
    from .router_tcp import TcpProbe

    sockets = [sock for sock, _, _ in links]
    local = [False, False]
    final = [False, False]
    crossings = [0, 0]
    unexpected = [0, 0]
    forwarded = [set(), set()]
    cold = [ip[:3] + b"\x0b" for ip in PEER]
    datagrams = [[], []]
    errors = [[], []]
    fragments = []
    arp_queries = [0, 0]
    dhcp_requests = [0, 0]
    wrong_link = [0, 0]
    wrong = [set(), set()]
    pairs = 0

    def send(i, dst, ether_type, packet):
        sock, addr, _ = links[i]
        frame = dst + MAC[i] + pack("!H", ether_type) + packet
        sock.sendto(frame.ljust(60, b"\0"), addr)

    tcp = TcpProbe(send, links)
    deadline = time.monotonic() + 240
    next_probe = 0
    active = set()
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise RuntimeError("QEMU exited during the network test")
        if time.monotonic() >= next_probe:
            if pairs == 5 and all(final):
                break
            next_probe = time.monotonic() + 2
            if pairs == 5:
                for i in range(2):
                    send(i, links[i][2], 0x0800, _echo(PEER[i], GATEWAY[i], 6))
            elif all(local):
                pairs += 1
                if pairs == 2:
                    tcp.start()
                for i in range(2):
                    send(i, links[i][2], 0x0800, _echo(PEER[i], PEER[1-i], pairs))
                    if pairs == 1:
                        dst = cold[1-i]
                        data = _udp(PEER[i], dst, 1480)
                        send(i, links[i][2], 0x0800, _ipv4(PEER[i], dst, 17, data, flags=0x4000))
                        for dst in (GATEWAY[i][:3] + b"\xff", BROADCAST[:4],
                                    socket.inet_aton("224.0.0.1"), socket.inet_aton("127.0.0.1")):
                            send(i, links[i][2], 0x0800, _echo(PEER[i], dst, 7))
                    if pairs == 3:
                        dst = PEER[1-i]
                        data = _udp(PEER[i], dst, 96)
                        for flags, part in ((0x2000, data[:48]), (6, data[48:])):
                            send(i, links[i][2], 0x0800, _ipv4(PEER[i], dst, 17, part, flags=flags))
                        packet = _ipv4(PEER[i], dst, 17, data)
                        send(i, BROADCAST, 0x0800, packet)
                        for src, target in ((PEER[i], PEER[i]), (GATEWAY[i], dst),
                                            (PEER[i], dst[:3] + b"\xff")):
                            bad = _ipv4(src, target, 17, _udp(src, target, 96))
                            send(i, links[i][2], 0x0800, bad)
                        for _, probe in _error_probes(i, mixed_mtu).values():
                            send(i, links[i][2], 0x0800, probe)
                        if mixed_mtu and i == 0:
                            send(i, links[i][2], 0x0800, _ipv4(PEER[i], dst, 17, _udp(PEER[i], dst, 1484)))
                        # Never answer an error or a non-initial fragment with another error.
                        error = b"\x03\x00" + bytes(6) + packet[:28]
                        error = error[:2] + _checksum(error) + error[4:]
                        for bad in (_ipv4(PEER[i], dst, 1, error, ttl=1),
                                    _ipv4(PEER[i], dst, 17, data[48:], flags=6, ttl=1),
                                    packet[:8] + b"\x41" + packet[9:], packet[:-1]):
                            send(i, links[i][2], 0x0800, bad)
            else:
                for i in active:
                    send(i, BROADCAST, 0x0806, ARP + b"\0\1" + MAC[i] + PEER[i] + bytes(6) + GATEWAY[i])
                    send(i, links[i][2], 0x0800, _echo(PEER[i], GATEWAY[i], 0))

        for sock in select.select(sockets, [], [], 0.2)[0]:
            frame, src = sock.recvfrom(65536)
            i = sockets.index(sock)
            _, addr, mac = links[i]
            if src != addr or frame[6:12] != mac:
                continue
            active.add(i)
            if frame[12:22] == b"\x08\x06" + ARP + b"\0\1" and frame[38:42] in (PEER[i], cold[i]):
                if frame[38:42] == cold[i]:
                    arp_queries[i] += 1
                send(i, mac, 0x0806, ARP + b"\0\2" + MAC[i] + frame[38:42] + mac + frame[28:32])
            # shortcut: the lab emits IPv4 without options, extend for IP options tests.
            if frame[12:15] != b"\x08\x00\x45" or len(frame) < 42:
                continue
            tcp.receive(i, frame)
            if frame[23] == 1 and frame[34] in (3, 11):
                errors[i].append(_check_error(i, frame, mixed_mtu))
                continue
            if mixed_mtu and frame[23] == 17 and frame[26:34] == PEER[0] + PEER[1]:
                flags = int.from_bytes(frame[20:22], "big")
                if flags == 185 or len(frame) >= 1514:
                    data = _udp(PEER[0], PEER[1], 1484)
                    part = data[1480:] if flags == 185 else data[:1480]
                    expect = _ipv4(*PEER, 17, part, flags=185 if flags == 185 else 0x2000, ttl=63)
                    assert i == 1 and frame[:6] == MAC[1] and frame[14:14+len(expect)] == expect
                    fragments.append(flags & 0x1fff)
                    continue
            if frame[23] == 17 and frame[34:38] == pack("!HH", 68, 67):
                if frame[70:76] != mac:
                    wrong_link[i] += 1
                else:
                    dhcp_requests[i] += 1
                reply = _dhcp(i, frame[42:], mac)
                if reply:
                    send(i, mac if i else BROADCAST, 0x0800, reply)
            if frame[23] == 17 and (frame[42:52] == b"router-udp" or frame[34:44] == b"." * 10):
                assert frame[:6] == MAC[i]
                src = PEER[1-i]
                data = _udp(src, PEER[i], 96)
                expected = {
                    _ipv4(src, cold[i], 17, _udp(src, cold[i], 1480), flags=0x4000, ttl=63): "mtu",
                    _ipv4(src, PEER[i], 17, data[:48], flags=0x2000, ttl=63): "first",
                    _ipv4(src, PEER[i], 17, data[48:], flags=6, ttl=63): "last",
                }
                assert frame[14:] in expected, "incorrect or prohibited UDP forwarding"
                datagrams[i].append(expected[frame[14:]])
            if (len(frame) < 57 or frame[23] != 1 or frame[38:40] != pack("!H", 0x7253)
                    or frame[42:53] != b"router-lab-"):
                continue
            seq = int.from_bytes(frame[40:42], "big")
            if seq == 7:
                unexpected[i] += 1
                continue
            if frame[34] == 8 and frame[53:57] == PEER[i]:
                crossings[i] += 1
                assert frame[:6] == MAC[i]
                assert frame[14:57] == _echo(PEER[1-i], PEER[i], seq, ttl=63)
            if frame[:6] != MAC[i] or frame[30:34] != PEER[i]:
                continue
            assert int.from_bytes(frame[16:18], "big") == 43
            assert int.from_bytes(frame[20:22], "big") & 0x3FFF == 0
            assert frame[35] == 0
            assert _checksum(frame[14:34]) == _checksum(frame[34:57]) == bytes(2)
            if frame[34] == 0 and seq == 0 and frame[26:30] == frame[53:57] == GATEWAY[i]:
                local[i] = True
            elif frame[34] == 0 and seq == 6 and frame[26:30] == frame[53:57] == GATEWAY[i]:
                final[i] = True
            elif 1 <= seq <= pairs:
                if frame[34] == 0 and frame[53:57] == PEER[1-i]:
                    wrong[i].add(seq)
                if (frame[34] == 8 and frame[22] == 63 and frame[26:30] == PEER[1-i]
                        and frame[53:57] == PEER[i]):
                    forwarded[i].add(seq)
    return {"local_replies": local, "final_replies": final, "probe_pairs": pairs,
            "dhcp_requests": dhcp_requests, "dhcp_wrong_link": wrong_link,
            "tcp": tcp.result(),
            "icmp_errors": [sorted(items) for items in errors], "fragments": sorted(fragments),
            "udp": [sorted(items) for items in datagrams], "arp_queries": arp_queries,
            "crossings": crossings, "unexpected_echo_replies": unexpected,
            "forwarded": list(map(len, forwarded)), "local_replies_to_transit": list(map(len, wrong))}
