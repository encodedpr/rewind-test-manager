"""Synthetic on-link DNS/HTTP server and an off-link HTTP server behind a gateway."""
import select
import time
from socket import inet_aton, inet_ntoa
from struct import pack

from .core_http import CLIENT, RESPONSE, SERVER, Download
from .router import ARP, BROADCAST, MAC, _checksum, _dhcp, _ipv4

ROUTER = inet_aton("192.0.2.30")
REMOTE = inet_aton("198.51.100.20")
WITHDRAWN = inet_aton("198.51.100.21")
STATIC = inet_aton("203.0.113.20")
HOP = bytes.fromhex("020000620030")
MOVED = bytes.fromhex("02000062ff30")
SECONDARY = inet_aton("192.0.2.53")
QUESTIONS = {bytes([len(n)]) + n + b"\x04test\0\0\1\0\1": n.decode()
             for n in (b"direct", b"gateway", b"wrongid", b"question", b"fallback", b"configured")}


def dns_answers(frame):
    """Send a distinguishable negative control before the configured server's answer."""
    size = int.from_bytes(frame[38:40], "big")
    query = frame[42:34 + size]
    question = query[12:]
    case = QUESTIONS.get(question.lower())
    if not case or len(query) != size - 8 or query[2] & 128 or query[4:6] != b"\0\1":
        return
    server = frame[30:34]
    if server != {"fallback": SECONDARY, "configured": ROUTER}.get(case, SERVER):
        return
    ident = int.from_bytes(query[:2], "big")
    for control in ([True, False] if case in ("gateway", "wrongid", "question") else [False]):
        source = ROUTER if control and case == "gateway" else server
        q = question
        if control and case == "question":
            q = q[:1] + b"z" + q[2:]
        xid = ident ^ 1 if control and case == "wrongid" else ident
        answer = (pack("!6H", xid, 0x8180, 1, 1, 0, 0) + q
                  + pack("!HHHIH", 0xc00c, 1, 1, 0, 4)
                  + inet_aton("203.0.113.99" if control else "203.0.113.42"))
        length = len(answer) + 8
        udp = pack("!H", 53) + frame[34:36] + pack("!HH", length, 0) + answer
        check = _checksum(source + CLIENT + pack("!BBH", 0, 17, length) + udp)
        yield case, control, source, _ipv4(source, CLIENT, 17, udp[:6] + (check if check != bytes(2) else b"\xff\xff") + answer)


def exercise_wan(links, guest, path, launch, *, cable=None, relaunch=None):
    links = dict(enumerate(links, start=2 - len(links)))
    sockets = {link[0]: i for i, link in links.items()}
    leases = dict.fromkeys(links, 0)
    answers, arp, fallback = [], [], []
    neighbors = {SERVER: MAC[1], ROUTER: HOP, SECONDARY: bytes.fromhex("020000620053")}

    def send(i, payload, src, dst=None):
        sock, addr, mac = links[i]
        sock.sendto(((dst or mac) + src + payload).ljust(60, b"\0"), addr)

    local = Download(lambda ip: send(1, b"\x08\x00" + ip, MAC[1]))
    remote = Download(lambda ip: send(1, b"\x08\x00" + ip, HOP), REMOTE)
    static = Download(lambda ip: send(1, b"\x08\x00" + ip, MOVED), STATIC)
    servers = {SERVER: (local, MAC[1]), REMOTE: (remote, HOP), STATIC: (static, MOVED)}
    previous = None
    renewed = False
    withdrawn_packets = 0
    next_read = 0
    end = time.monotonic() + 120
    launched = False
    log = ""
    while time.monotonic() < end and guest.proc.poll() is None:
        if not launched and all(leases.values()):
            time.sleep(14)  # Allow LiveCD setup to finish, as in core_net.
            launch()
            launched = True
            end = time.monotonic() + 130
        if launched and time.monotonic() >= next_read:
            next_read = time.monotonic() + .05
            log = path.read_text(errors="replace").replace("\0", "")
            if "CORE_DONE" in log and previous is None:
                if not cable:
                    break
                previous = leases[1]
                cable(False)
                time.sleep(3)
                neighbors[ROUTER] = MOVED
                cable(True)
                end = time.monotonic() + 85
            if previous is not None and leases[1] > previous and not renewed:
                time.sleep(2)
                relaunch()
                renewed = True
            if log.count("CORE_DONE") == 2:
                # The last TCP acknowledgment may follow the COM2 marker.
                if static.acked == len(RESPONSE):
                    break
                end = min(end, time.monotonic() + .5)
        local.tick()
        remote.tick()
        static.tick()
        for sock in select.select(sockets, [], [], .025)[0]:
            i = sockets[sock]
            frame, addr = sock.recvfrom(65536)
            _, peer, mac = links[i]
            if addr != peer or len(frame) < 42 or frame[6:12] != mac:
                continue
            if frame[12:22] == b"\x08\x06" + ARP + b"\0\1":
                target = frame[38:42]
                if target in (*neighbors, REMOTE, STATIC, WITHDRAWN):
                    arp.append([i, inet_ntoa(target)])
                if i and target in neighbors:
                    src = neighbors[target]
                    send(i, b"\x08\x06" + ARP + b"\0\2" + src + target + frame[22:32], src)
                continue
            if frame[12:15] != b"\x08\x00\x45":
                continue
            if frame[23] == 17 and frame[34:38] == pack("!HH", 68, 67):
                dns = SERVER + SECONDARY if previous is None else ROUTER
                reply = _dhcp(i, frame[42:], mac, router=ROUTER if i and previous is None else None,
                              dns=dns if i else None)
                if reply:
                    leases[i] += reply[270] == 5
                    send(i, b"\x08\x00" + reply, MAC[i], None if i else BROADCAST)
            elif frame[23] == 6 and frame[30:34] == WITHDRAWN:
                withdrawn_packets += 1
            elif frame[23] == 6 and frame[30:34] in servers:
                http, hop = servers[frame[30:34]]
                assert i == 1 and frame[:6] == hop, "Incorrect TCP next hop"
                http.receive(frame)
            elif frame[23] == 17 and frame[36:38] == b"\0\x35" and frame[30:34] in neighbors:
                assert i == 1 and frame[:6] == neighbors[frame[30:34]] and frame[26:30] == CLIENT
                if frame[54:63].lower() == b"\x08fallback":
                    fallback.append(inet_ntoa(frame[30:34]))
                for case, control, source, packet in dns_answers(frame):
                    answers.append([case, control, inet_ntoa(source)])
                    send(i, b"\x08\x00" + packet, neighbors[source])
                    if control:
                        time.sleep(.25)
    first, marker, later = log.partition("CORE_DONE")
    return dict(log=(first + marker).splitlines(), later=later.splitlines(), renewed=renewed,
                withdrawn_packets=withdrawn_packets, leases=list(leases.values()), arp=arp, dns=answers,
                fallback=fallback, acked={inet_ntoa(p.server): p.acked for p in (local, remote, static)})
