"""Recognize each English Windows installer's first interactive page."""

import pytest


@pytest.mark.parametrize("installer", ["ws2003", "win7-x86", "xp-sp3"], indirect=True)
def test_first_install_screen(installer, request):
    hv, reader = installer
    name = request.node.callspec.params["installer"]
    reader.wait(hv, name, timeout=420 if name == "win7-x86" else 300)
