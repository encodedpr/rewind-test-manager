"""Local-only checks for the paced peer, without TAP, WSL or a VM."""

import socket

import pytest

from vmtest.drivers import router_sockets as peers


@pytest.mark.parametrize("corrupt", [False, True])
def test_sustained_peer_on_loopback(monkeypatch, corrupt):
    address = "127.0.0.1"
    if corrupt:
        sendall = socket.socket.sendall

        def send_corrupted_digest(sock, data):
            sendall(sock, bytes(32) if len(data) == 32 else data)

        monkeypatch.setattr(socket.socket, "sendall", send_corrupted_digest)

    with socket.socket() as tcp, socket.socket(type=socket.SOCK_DGRAM) as udp:
        tcp.bind((address, 0))
        tcp.settimeout(3)
        tcp.listen()
        udp.bind(tcp.getsockname())
        monkeypatch.setattr(peers, "PORT", tcp.getsockname()[1])
        monkeypatch.setattr(peers, "LOAD_SECONDS", 1)
        load = peers._load(tcp, udp, address, address)
    assert load["tcp_streams"] == 2 and load["tcp_bytes"] == 131072
    assert load["digest_ok"] is not corrupt
    assert load["seconds"] >= .9
    assert load["udp_sent"] == load["udp_received"] == 20
    assert load["udp_lost"] == load["udp_duplicates"] == 0
    assert load["tcp_mbps"] == pytest.approx(1.048576 / load["seconds"], abs=.001)
    assert load["udp_mbps"] == pytest.approx(.08192 / load["seconds"], abs=.001)


def test_loss_cannot_be_hidden_by_duplicates_or_bad_payloads():
    first = peers._datagram(0)
    assert peers._udp_counts([first, first, peers._datagram(2)], 3) == (2, 1, 1)
    for invalid in (peers._datagram(3), first[:-1], first[:-1] + b"!"):
        with pytest.raises(ValueError):
            peers._udp_counts([invalid], 3)


def test_full_speed_transfer_on_loopback():
    from concurrent.futures import ThreadPoolExecutor

    with socket.socket() as lan, socket.socket() as wan:
        for sock in (lan, wan):
            sock.bind(("127.0.0.1", 0))
            sock.listen()
            sock.settimeout(5)
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = [pool.submit(peers._full_speed, i, listener, other.getsockname())
                       for i, (listener, other) in enumerate(((lan, wan), (wan, lan)))]
            for future in results:
                transfer = future.result(timeout=10)
                assert transfer["bytes"] == 12_500_000
                assert transfer["mbps"] == pytest.approx(100 / transfer["seconds"])
                assert transfer["sent_sha256"] == transfer["received_sha256"]
