"""DHCP lease changes, gateway ARP and a WAN cable cycle on two private links."""
import select
import socket
import time
from struct import pack

from .router import ARP, BROADCAST, GATEWAY, MAC, PEER, _dhcp, _echo

REMOTE = socket.inet_aton("203.0.113.44")
A, B, C = [socket.inet_aton(f"192.0.2.{i}") for i in (30, 31, 32)]
HOPS = (A, A, B, None, C)
NEW_MAC = bytes.fromhex("02000062ff32")


def exercise_recovery(links, set_wan):
    sockets = [link[0] for link in links]
    neighbors = dict(zip(PEER, MAC))
    neighbors.update({ip: MAC[1][:5] + ip[-1:] for ip in (A, B, C)})
    acks = [0, 0]
    renewals = [0, 0]
    arp = []
    traffic = {}
    pings = set()
    missing = set()
    held = {C}
    reconnected = False
    start = time.monotonic()

    def send(i, payload, src=None, dst=None):
        sock, addr, guest = links[i]
        sock.sendto(((dst or guest) + (src or MAC[i]) + payload).ljust(60, b"\0"), addr)

    def probe(seq):
        send(0, b"\x08\x00" + _echo(PEER[0], REMOTE, seq))

    def ping(i, seq):
        send(i, b"\x08\x00" + _echo(PEER[i], GATEWAY[i], seq))

    def pump(seconds, done=None):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if done and done():
                return
            for sock in select.select(sockets, [], [], .1)[0]:
                i = sockets.index(sock)
                frame, sender = sock.recvfrom(65536)
                _, addr, mac = links[i]
                if sender != addr or frame[6:12] != mac or len(frame) < 42:
                    continue
                if frame[12:22] == b"\x08\x06" + ARP + b"\0\1":
                    ip = frame[38:42]
                    assert ip != REMOTE
                    if ip == C:
                        arp.append(round(time.monotonic() - start, 2))
                    if ip in neighbors and ip not in held:
                        hop = neighbors[ip]
                        send(i, b"\x08\x06" + ARP + b"\0\2" + hop + ip + frame[22:32], hop)
                    continue
                if frame[12:15] != b"\x08\x00\x45":
                    continue
                if frame[23] == 17 and frame[34:38] == pack("!HH", 68, 67):
                    assert frame[70:76] == mac, "DHCP used the wrong interface"
                    stage = min(acks[1], len(HOPS)-1)
                    router = (B if reconnected else HOPS[stage]) if i else None
                    t1 = (90 if stage == 4 or reconnected else 8) if i else 5
                    reply = _dhcp(i, frame[42:], mac, router=router, renewal=t1)
                    if not reply:
                        continue
                    if reply[270] == 5:
                        acks[i] += 1
                        if frame[54:58] == GATEWAY[i] and frame[30:34] == PEER[i]:
                            renewals[i] += 1
                        print("ACK", i, acks[i], "renewals", renewals, "via", router, flush=True)
                    send(i, b"\x08\x00" + reply, dst=mac if i else BROADCAST)
                if frame[23] != 1:
                    continue
                seq = int.from_bytes(frame[40:42], "big")
                if frame[34] == 0 and frame[26:34] == GATEWAY[i] + PEER[i]:
                    pings.add((i, seq))
                if frame[34] == 8 and frame[30:34] == REMOTE:
                    assert i == 1 and frame[14:57] == _echo(PEER[0], REMOTE, seq, ttl=63)
                    traffic.setdefault(seq, []).append(frame[:6].hex())
                if frame[34:36] == b"\x03\0" and frame[58:62] == REMOTE:
                    missing.add(int.from_bytes(frame[68:70], "big"))

    pump(100, lambda: all(acks))
    assert all(acks), ("initial DHCP", acks)
    for stage in range(len(HOPS)):
        pump(17, lambda: acks[1] > stage)
        if acks[1] <= stage:
            break
        pump(.7)
        probe(stage + 1)
        pump(1)
    # Let the unresolved queue expire, then resolve only a new datagram.
    pump(4)
    held.clear()
    probe(6)
    pump(1)
    for seq, sender in [(8, bytes(6)), (7, NEW_MAC)]:
        send(1, b"\x08\x06" + ARP + b"\0\1" + sender + C + bytes(6) + C,
             NEW_MAC, BROADCAST)
        pump(.3)
        probe(seq)
        pump(.3)
    pump(.5)
    set_wan(False)
    try:
        pump(2)
        lan_count = renewals[0]
        for seq in range(10, 18):
            ping(0, seq)
            ping(1, seq)
            probe(seq)
            pump(1)
        lan_renewed = renewals[0] > lan_count
    finally:
        set_wan(True)
    reconnected = True
    before = acks[1]
    up = time.monotonic()
    pump(45, lambda: acks[1] > before)
    pump(1)
    ping(1, 20)
    probe(20)
    pump(1)
    elapsed = round(time.monotonic() - up, 2)
    pump(36, lambda: sum(acks) >= 22)
    return dict(acks=acks, renewals=renewals, arp=arp, traffic=traffic, missing=sorted(missing),
                pings=sorted(pings), lan_renewed=lan_renewed, new_lease=acks[1] > before,
                recovery_seconds=elapsed)
