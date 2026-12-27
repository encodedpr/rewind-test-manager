"""Isolated functional regression peers for a guest-originated download and DHCP."""
import select
import time

from .core_http import Download
from .router import ARP, BROADCAST, MAC, PEER, _dhcp


def exercise(links, guest, run_dir, launch, cable):
    sockets = [link[0] for link in links]
    serial = run_dir / "serial.log"
    probe = run_dir / "probe.txt"
    leases = [0, 0]
    cuts = []
    status = {"leases": leases, "cuts": cuts}
    start = time.monotonic()

    def send(i, payload, dst=None):
        sock, addr, mac = links[i]
        sock.sendto(((dst or mac) + MAC[i] + payload).ljust(60, b"\0"), addr)

    http = Download(lambda ip: send(1, b"\x08\x00" + ip))
    deadline = start + 100
    down = False
    up_since = start
    previous = 0
    launched = False
    output = ""
    last = 0
    while time.monotonic() < deadline and guest.proc.poll() is None:
        now = time.monotonic()
        if now - last > .05:
            last = now
            log = serial.read_bytes()
            output = probe.read_bytes().replace(b"\0", b"").decode("ascii", "replace")
            if b"Fatal System Error" in log or b"Entered debugger" in log:
                time.sleep(1)
                status["crash"] = True
                break
            if "CORE_DONE" in output:
                break
            if not launched and all(leases):
                # Allow LiveCD setup to finish registering components before opening Run.
                time.sleep(14)
                launch()
                launched = True
                deadline = time.monotonic() + 120
                continue
            if down:
                if now - start - cuts[-1]["time"] >= 3 and output.count("DOWN") >= len(cuts):
                    cable(True)
                    up_since = now
                    down = False
            elif (not cuts and "CYCLE" in output) or (
                    cuts and http.connections == len(cuts) and http.acked - previous >= 32768):
                cable(False)
                down = True
                previous = http.acked
                cuts.append(dict(time=round(now - start, 3), acked=http.acked, leases=leases[1]))
                print("link down", cuts[-1], flush=True)
            if not down:
                http.tick()
        for sock in select.select(sockets, [], [], .025)[0]:
            i = sockets.index(sock)
            frame, addr = sock.recvfrom(65536)
            if i and down:
                continue
            if addr != links[i][1] or len(frame) < 42 or frame[6:12] != links[i][2]:
                continue
            if frame[12:22] == b"\x08\x06" + ARP + b"\0\1" and frame[38:42] == PEER[i]:
                send(i, b"\x08\x06" + ARP + b"\0\2" + MAC[i] + PEER[i] + frame[22:32])
            elif frame[12:15] == b"\x08\x00\x45":
                if frame[23] == 17 and frame[34:38] == b"\0D\0C":
                    reply = _dhcp(i, frame[42:], links[i][2])
                    if reply:
                        if reply[270] == 5:
                            leases[i] += 1
                            print("lease", i, leases[i], round(time.monotonic()-up_since, 3), flush=True)
                        send(i, b"\x08\x00" + reply, None if i else BROADCAST)
                elif i and frame[23] == 6:
                    http.receive(frame)
    status.update(done="CORE_DONE" in output, connections=http.connections, acked=http.acked)
    return status, output
