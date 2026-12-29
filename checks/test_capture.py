"""Replay the proposed guest launcher protocol without a COM port or OS image."""

import io
import json
import struct

import pytest


def frame(tag, seq, payload, case=7):
    return struct.pack("<4sIII", tag, case, seq, len(payload)) + payload


def finish(seq, out_size, err_size, status=0):
    return frame(b"END1", seq, struct.pack("<IQQ", status, out_size, err_size))


class Fragmented(io.BytesIO):
    def read(self, n):
        return super().read(min(n, 37))


@pytest.mark.parametrize("status", [0, 3, 0xc0000005])
def test_interleaved_capture(tmp_path, status):
    from vmtest.drivers.capture import capture_case
    out, err = io.BytesIO(), io.BytesIO()
    a, b = b"test\r\nEND\r\n\x00\xff" * 4096, b"warning\n" * 8192
    wire = (frame(b"OUT1", 0, a) + frame(b"ERR1", 1, b)
            + frame(b"OUT1", 2, a) + frame(b"ERR1", 3, b)
            + finish(4, len(a)*2, len(b)*2, status))
    case = tmp_path / "case"
    assert capture_case(Fragmented(wire), 7, case, stdout=out, stderr=err) == status
    assert out.getvalue() == (case / "stdout.log").read_bytes() == a*2
    assert err.getvalue() == (case / "stderr.log").read_bytes() == b*2
    result = json.loads((case / "capture.json").read_text())
    assert result["complete"] and result["exit_code"] == status


def test_no_output_and_no_overwrite(tmp_path):
    from vmtest.drivers.capture import capture_case
    case = tmp_path / "case"
    wire = io.BytesIO(finish(0, 0, 0))
    assert capture_case(wire, 7, case) == 0
    assert (case / "stdout.log").read_bytes() == (case / "stderr.log").read_bytes() == b""
    with pytest.raises(FileExistsError):
        capture_case(wire, 7, case)


@pytest.mark.parametrize("tail", [
    b"", b"END", finish(1, 1, 0), finish(1, 2, 1), finish(2, 2, 0),
    frame(b"ERR1", 1, b"x", case=6), frame(b"OBS1", 1, b"END\r\n"),
    frame(b"OUT1", 1, b""), struct.pack("<4sIII", b"OUT1", 7, 1, 65537),
    frame(b"OUT1", 0, b"duplicate"), frame(b"END1", 1, b"\0"),
])
def test_incomplete_evidence(tmp_path, tail):
    from vmtest.drivers.capture import capture_case
    case = tmp_path / "case"
    with pytest.raises((ValueError, EOFError)):
        capture_case(io.BytesIO(frame(b"OUT1", 0, b"ok") + tail), 7, case,
                     stdout=io.BytesIO(), stderr=io.BytesIO())
    assert (case / "stdout.log").read_bytes() == b"ok"
    assert not json.loads((case / "capture.json").read_text())["complete"]


def test_partial_body_survives_disconnect(tmp_path):
    from vmtest.drivers.capture import capture_case
    case = tmp_path / "case"
    wire = io.BytesIO(frame(b"ERR1", 0, b"partial line")[:-5])
    with pytest.raises(EOFError):
        capture_case(wire, 7, case, stdout=io.BytesIO(), stderr=io.BytesIO())
    assert (case / "stderr.log").read_bytes() == b"partial"


def test_transport_timeout_preserves_output(tmp_path):
    from vmtest.drivers.capture import capture_case, com2_step

    class Timeout(io.BytesIO):
        def read(self, size):
            chunk = super().read(size)
            if not chunk:
                raise TimeoutError("no more bytes")
            return chunk

    case = tmp_path / "case"
    with pytest.raises(TimeoutError), com2_step(tmp_path, "native"):
        capture_case(Timeout(frame(b"OUT1", 0, b"before hang")), 7, case,
                     stdout=io.BytesIO(), stderr=io.BytesIO())
    assert (case / "stdout.log").read_bytes() == b"before hang"
    log = (tmp_path / "steps.log").read_text()
    assert "COM2 native ERROR TimeoutError" in log and "ms" in log
    assert "before hang" not in log
    result = json.loads((case / "capture.json").read_text())
    assert not result["complete"] and result["exit_code"] is None


def test_observer_transport():
    from vmtest.drivers.capture import receive_observation
    data = b"WINDOW 42 123 0 1 0 #32770\r\nCONTROL 42 124 9 1 1 Button\r\nEND\r\n"
    wire = frame(b"OBS1", 0, data[:14]) + frame(b"OBS1", 1, data[14:])
    assert receive_observation(Fragmented(wire + finish(2, len(data), 0)), 7).controls[0].focused
    with pytest.raises(ValueError):
        receive_observation(io.BytesIO(wire + finish(2, len(data), 0, 4)), 7)
    with pytest.raises(ValueError):
        receive_observation(io.BytesIO(frame(b"OUT1", 0, data) + finish(1, len(data), 0)), 7)
