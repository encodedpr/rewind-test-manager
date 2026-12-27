"""Real TCP/UDP peers. Each Linux process has one private TAP and no host NIC."""

import hashlib
import json
import os
import select
import socket
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, nullcontext
from pathlib import Path

IPS = ("192.168.50.20", "192.0.2.20")
GATEWAYS = ("192.168.50.1", "192.0.2.1")
PORT = 18080
PAYLOAD = bytes(range(256)) * 1024
LOAD_SECONDS = 32


def _datagram(seq):
    return seq.to_bytes(4, "big") + PAYLOAD[:508]


def _udp_counts(packets, count):
    seen = set()
    duplicates = 0
    for packet in packets:
        seq = int.from_bytes(packet[:4], "big")
        if seq >= count or packet != _datagram(seq):
            raise ValueError(f"Invalid UDP payload or sequence {seq}")
        if seq in seen:
            duplicates += 1
        seen.add(seq)
    return len(seen), count - len(seen), duplicates


def _load(tcp, udp, local, remote):
    """Pace two TCP streams and one UDP stream per direction in the same window."""
    started = time.monotonic()
    count = LOAD_SECONDS * 20

    def receive_tcp():
        conn, address = tcp.accept()
        with conn:
            if address[0] != remote:
                raise ValueError("Unexpected TCP sender")
            conn.settimeout(10)
            digest = hashlib.sha256()
            size = 0
            while chunk := conn.recv(65536):
                digest.update(chunk)
                size += len(chunk)
            conn.sendall(digest.digest())
            return size

    def send_tcp(stream):
        digest = hashlib.sha256()
        with socket.create_connection((remote, PORT), timeout=10, source_address=(local, 0)) as conn:
            for seq in range(LOAD_SECONDS * 16):
                time.sleep(max(0, started + (seq + 1) / 16 - time.monotonic()))
                chunk = bytes([stream]) + seq.to_bytes(4, "big") + PAYLOAD[:4091]
                conn.sendall(chunk)
                digest.update(chunk)
            conn.shutdown(socket.SHUT_WR)
            with conn.makefile("rb") as reader:
                return reader.read(32) == digest.digest()

    def send_udp():
        for seq in range(count):
            time.sleep(max(0, started + (seq + 1) / 20 - time.monotonic()))
            if udp.sendto(_datagram(seq), (remote, PORT)) != 512:
                raise IOError("Incomplete UDP datagram")

    def packets():
        # Allow the last datagrams to drain, including late duplicates.
        while (remaining := started + LOAD_SECONDS + .5 - time.monotonic()) > 0:
            udp.settimeout(remaining)
            try:
                packet, address = udp.recvfrom(2048)
            except TimeoutError:
                break
            if address != (remote, PORT):
                raise ValueError("Unexpected UDP sender")
            yield packet

    with ThreadPoolExecutor(max_workers=5) as pool:
        inbound = [pool.submit(receive_tcp) for _ in range(2)]
        outbound = [pool.submit(send_tcp, i) for i in range(2)]
        sender = pool.submit(send_udp)
        received, lost, duplicates = _udp_counts(packets(), count)
        sender.result()
        sizes = [f.result() for f in inbound]
        digests = [f.result() for f in outbound]
    seconds = time.monotonic() - started
    return dict(seconds=seconds, tcp_streams=len(sizes), tcp_bytes=sum(sizes),
                tcp_mbps=sum(sizes) * 8 / seconds / 1e6, digest_ok=all(digests),
                udp_sent=count, udp_received=received, udp_lost=lost, udp_duplicates=duplicates,
                udp_mbps=received * 512 * 8 / seconds / 1e6)


def _full_speed(index, listener, other):
    """Send 100 decimal megabits each way, timing payload through digest receipt."""
    size = 12_500_000
    payload = os.urandom(size)
    digest = hashlib.sha256(payload).digest()
    listener.settimeout(120)
    for sender in range(2):
        if index == sender:
            with socket.create_connection(other, timeout=120,
                                          source_address=(listener.getsockname()[0], 0)) as conn:
                started = time.perf_counter()
                conn.sendall(payload)
                conn.shutdown(socket.SHUT_WR)
                with conn.makefile("rb") as reader:
                    received = reader.read(32)
                elapsed = time.perf_counter() - started
                if received != digest:
                    raise ValueError("Invalid TCP transfer digest")
        else:
            conn, addr = listener.accept()
            with conn:
                if addr[0] != other[0]:
                    raise ValueError("Unexpected TCP sender")
                conn.settimeout(120)
                h = hashlib.sha256()
                total = 0
                while chunk := conn.recv(65536):
                    total += len(chunk)
                    h.update(chunk)
                if total != size:
                    raise ValueError(f"Received {total} bytes, expected {size}")
                conn.sendall(h.digest())
    return dict(bytes=size, seconds=elapsed, mbps=size * 8 / elapsed / 1e6,
                sent_sha256=digest.hex(), received_sha256=received.hex())


def _peer(index, remote_net, mode):
    import fcntl
    import struct

    if socket.if_nameindex() != [(1, "lo")]:
        raise RuntimeError("Expected an empty network namespace")
    tap = os.open("/dev/net/tun", os.O_RDWR)
    # TUNSETIFF with IFF_TAP | IFF_NO_PI. Closing the fd destroys this link.
    fcntl.ioctl(tap, 0x400454ca, struct.pack("16sH", b"peer0", 0x1002))
    hosts = (IPS[0], "198.51.100.20") if remote_net else IPS
    local, remote = hosts[index], hosts[1-index]
    for args in ("link set lo up", f"link set peer0 address 02:00:00:00:10:0{index} up",
                 f"addr add {IPS[index]}/24 dev peer0", f"route add {remote}/32 via {GATEWAYS[index]}"):
        subprocess.run(["ip", *args.split()], check=True)
    if local != IPS[index]:
        subprocess.run(["ip", "addr", "add", local + "/32", "dev", "lo"], check=True)

    lock = threading.Lock()

    def emit(line):
        with lock:
            print(line, flush=True)

    def output():
        while True:
            emit(os.read(tap, 65536).hex())

    threading.Thread(target=output, daemon=True).start()
    tcp = socket.socket()
    udp = socket.socket(type=socket.SOCK_DGRAM)
    for sock in (tcp, udp):
        sock.bind((local, PORT))
        sock.settimeout(12)
    tcp.listen()
    result = dict(tcp_bytes=0, udp_reply=False, tcp_accepted=False, udp_received=False)

    def server():
        start.wait()
        data, address = udp.recvfrom(2048)
        assert address[0] == remote and data == b"router-udp-request"
        result["udp_received"] = True
        udp.sendto(b"router-udp-response", address)
        conn, address = tcp.accept()
        with conn:
            assert address[0] == remote
            result["tcp_accepted"] = True
            conn.settimeout(10)
            digest = hashlib.sha256()
            while chunk := conn.recv(65536):
                digest.update(chunk)
                result["tcp_bytes"] += len(chunk)
            conn.sendall(digest.digest())

    def client():
        with socket.socket(type=socket.SOCK_DGRAM) as probe:
            probe.settimeout(2)
            probe.bind((local, 0))
            probe.connect((remote, PORT))
            probe.send(b"router-udp-request")
            try:
                result["udp_reply"] = probe.recv(2048) == b"router-udp-response"
            except TimeoutError:
                pass
        try:
            stream = socket.create_connection((remote, PORT), timeout=4, source_address=(local, 0))
        except TimeoutError:
            return
        with stream:
            stream.settimeout(10)
            stream.sendall(PAYLOAD)
            stream.shutdown(socket.SHUT_WR)
            assert stream.recv(32, socket.MSG_WAITALL) == hashlib.sha256(PAYLOAD).digest()

    def run():
        try:
            subprocess.run(["ping", "-n", "-c", "1", "-W", "3", GATEWAYS[index]],
                           check=True, stdout=subprocess.DEVNULL)
            emit("ready")
            start.wait()
            if mode == "speed":
                transfer = _full_speed(index, tcp, (remote, PORT))
                emit(json.dumps(dict(gateway_ping=True, transfer=transfer)))
                return
            client()
            if result["udp_reply"]:
                serving.join(timeout=10)
            if mode == "load":
                if serving.is_alive() or result["tcp_bytes"] != len(PAYLOAD) or not result["udp_reply"]:
                    raise RuntimeError("Load requires successful bidirectional forwarding")
                result["load"] = _load(tcp, udp, local, remote)
            emit(json.dumps(dict(result, gateway_ping=True)))
        except Exception as exc:
            emit(json.dumps(dict(error=repr(exc))))

    start = threading.Event()
    serving = threading.Thread(target=server, daemon=True)
    if mode != "speed":
        serving.start()
    threading.Thread(target=run, daemon=True).start()
    for line in sys.stdin:
        if line.strip() == "start":
            start.set()
        else:
            os.write(tap, bytes.fromhex(line))


def peer_command(cfg, platform):
    """Run this script only inside an empty Linux network namespace."""
    if platform == "win32":
        distro = cfg.get("wsl_distro")
        if not distro:
            raise ValueError("Set wsl_distro for the selected router target")
        return ["wsl.exe", "-d", distro, "-u", "root", "--cd", str(Path(__file__).parent),
                "--exec", "unshare", "--net", "python3", "-I", "-B", "-u", Path(__file__).name]
    if platform == "linux":
        return ["unshare", "--user", "--map-root-user", "--net", sys.executable,
                "-I", "-B", "-u", str(Path(__file__).resolve())]
    raise RuntimeError("Socket peers require Linux or Windows with WSL")


def exercise_sockets(links, run_dir, *, cfg, remote_net=False, sustained=False, full_speed=False):
    command = peer_command(cfg, sys.platform)
    peers = []
    ready = [False, False]
    results = [None, None]
    dropped = [None, None]
    stats = [dict(sent_tcp=False, sent_udp=False, retransmitted=False) for _ in links]

    def read_peer(i, proc):
        sock, addr, _ = links[i]
        for line in proc.stdout:
            if line.strip() == b"ready":
                ready[i] = True
            elif line.startswith(b"{"):
                results[i] = json.loads(line)
            else:
                frame = bytes.fromhex(line.decode("ascii"))
                if frame[12:14] == b"\x08\x00" and frame[23] in (6, 17):
                    stats[i]["sent_tcp" if frame[23] == 6 else "sent_udp"] = True
                sock.sendto(frame, addr)

    with ExitStack() as stack:
        for i in range(2):
            log = stack.enter_context((run_dir / f"peer-{i}.log").open("wb"))
            args = command + [str(i), "gateway" if remote_net else "direct",
                              "speed" if full_speed else "load" if sustained else "smoke"]
            slot = nullcontext()
            if sys.platform == "win32":
                from vmtest.hv.slots import vm_slot
                slot = vm_slot(4, cfg.get("vboxmanage"), 180, 3)
            with slot:
                proc = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log)
            peers.append(proc)
            stack.callback(proc.wait, timeout=5)
            stack.callback(proc.stdin.close)
            threading.Thread(target=read_peer, args=(i, proc), daemon=True).start()

        started = False
        deadline = time.monotonic() + (260 if full_speed else 35 + (LOAD_SECONDS + 10 if sustained else 0))
        sockets = [link[0] for link in links]
        while not all(results):
            if any(p.poll() is not None for p in peers) or time.monotonic() >= deadline:
                raise RuntimeError(f"Check peer logs in {run_dir}, ready={ready}, results={results}")
            if any(r and "error" in r for r in results):
                raise RuntimeError(results)
            if all(ready) and not started:
                for peer in peers:
                    peer.stdin.write(b"start\n")
                    peer.stdin.flush()
                started = True
            for sock in select.select(sockets, [], [], 0.05)[0]:
                i = sockets.index(sock)
                frame, src = sock.recvfrom(65536)
                if src != links[i][1] or frame[6:12] != links[i][2]:
                    continue
                # Lose one data segment per link and require its retransmission.
                if not full_speed and frame[12:15] == b"\x08\x00\x45" and frame[23] == 6:
                    size = int.from_bytes(frame[16:18], "big")
                    if size > 20 + (frame[46] >> 4) * 4 and size > 100:
                        if dropped[i] is None:
                            dropped[i] = frame[38:42]
                            continue
                        if frame[38:42] == dropped[i]:
                            stats[i]["retransmitted"] = True
                peers[i].stdin.write(frame.hex().encode("ascii") + b"\n")
                peers[i].stdin.flush()
        if any("error" in r for r in results):
            raise RuntimeError(results)
        return [dict(r, **s) for r, s in zip(results, stats)]


if __name__ == "__main__":
    _peer(int(sys.argv[1]), sys.argv[2] == "gateway", sys.argv[3])
