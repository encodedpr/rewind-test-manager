"""Offline checks of the two-link WAN fixtures."""
from struct import pack

import pytest

from vmtest.drivers.core_wan import CLIENT, QUESTIONS, ROUTER, SECONDARY, SERVER, dns_answers
from vmtest.drivers.router import _checksum, _ipv4


def query(name, server=SERVER):
    question = next(wire for wire, label in QUESTIONS.items() if label == name)
    dns = pack("!6H", 781, 0x100, 1, 0, 0, 0) + question
    return bytes(14) + _ipv4(CLIENT, server, 17, pack("!4H", 32123, 53, len(dns) + 8, 0) + dns)


@pytest.mark.parametrize("name", ["gateway", "wrongid", "question"])
def test_dns_controls(name):
    request = query(name)
    control, valid = dns_answers(request)
    assert control[:3] == (name, True, ROUTER if name == "gateway" else SERVER)
    assert valid[:3] == (name, False, SERVER)
    for _, negative, source, ip in (control, valid):
        assert ip[12:20] == source + CLIENT
        assert _checksum(ip[:20]) == bytes(2)
        assert _checksum(ip[12:20] + b"\0\x11" + ip[24:26] + ip[20:]) == bytes(2)
        assert ip[20:24] == pack("!HH", 53, 32123)
        assert (ip[28:30] != request[42:44]) == (negative and name == "wrongid")
        assert (ip[40:-16] != request[54:]) == (negative and name == "question")
        assert ip[-1] == (99 if negative else 42)
    assert not list(dns_answers(request[:-1]))


def test_fallback_only_on_secondary():
    assert not list(dns_answers(query("fallback")))
    assert len(list(dns_answers(query("fallback", SECONDARY)))) == 1
    assert not list(dns_answers(query("direct", SECONDARY)))
