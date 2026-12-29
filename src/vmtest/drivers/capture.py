"""Read one case from a binary stream. The transport supplies a read deadline."""

import io
import json
import struct
import sys
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import BinaryIO

from .observer import Observation, parse_observation

_HEADER = struct.Struct("<4sIII")  # tag, host-assigned case, sequence, payload size
_FINISH = struct.Struct("<IQQ")  # process exit code, stdout bytes, stderr bytes


@contextmanager
def com2_step(evidence, label, started=None):
    """Record transport time, never request fields, replies or exception text."""
    start = time.monotonic()
    status = "OK"
    try:
        yield
    except Exception as error:
        status = f"ERROR {type(error).__name__}"
        if isinstance(code := getattr(error, "winerror", None), int):
            status += f" win32={code}"
        raise
    finally:
        elapsed = (time.monotonic() - start) * 1000
        offset = f"+{start - started:.3f}s " if started is not None else ""
        with (evidence / "steps.log").open("a", encoding="utf-8") as log:
            log.write(f"{offset}COM2 {label} {status}  {elapsed:.1f} ms\n")


def _parts(stream, size):
    while size:
        chunk = stream.read(size)
        if not chunk:
            raise EOFError("Guest stream ended before completion")
        size -= len(chunk)
        yield chunk


def _receive(stream, case_id, sinks):
    counts = [0, 0]
    sequence = 0
    while True:
        tag, case, seq, size = _HEADER.unpack(b"".join(_parts(stream, _HEADER.size)))
        if case != case_id or seq != sequence:
            raise ValueError("Stale case or missing or repeated frame")
        if tag == b"END1":
            if size != _FINISH.size:
                raise ValueError("Invalid completion record")
            status, out, err = _FINISH.unpack(b"".join(_parts(stream, size)))
            if [out, err] != counts:
                raise ValueError("Guest output byte counts disagree")
            return status
        if tag not in sinks or not 0 < size <= 65536:
            raise ValueError("Unexpected stream or invalid frame length")
        if tag == b"OBS1" and counts[0] + size > 1024 * 1024:
            raise ValueError("Oversized observation")
        for chunk in _parts(stream, size):
            for sink in sinks[tag]:
                if sink.write(chunk) != len(chunk):
                    raise OSError("Short output write")
                sink.flush()
            counts[int(tag == b"ERR1")] += len(chunk)
        sequence += 1


def receive_observation(stream: BinaryIO, case_id: int) -> Observation:
    """Accept only a dedicated observer response with successful exit status."""
    data = io.BytesIO()
    status = _receive(stream, case_id, {b"OBS1": (data,)})
    return parse_observation(data.getvalue(), status)


class ConsoleLines:
    """Keep fragmented serial writes together on the shared terminal."""
    lock = threading.Lock()

    def __init__(self, sink, label):
        self.sink = sink
        self.prefix = f"[{label}] ".encode("ascii")
        self.pending = bytearray()

    def write(self, data):
        self.pending.extend(data)
        return len(data)

    def flush(self):
        end = self.pending.rfind(b"\n") + 1
        if not end and len(self.pending) >= 65536:
            self.finish()
        elif end:
            block = self.pending[:end]
            del self.pending[:end]
            with self.lock:
                self.sink.write(self.prefix + block[:-1].replace(b"\n", b"\n" + self.prefix) + b"\n")
                self.sink.flush()

    def finish(self):
        if self.pending:
            self.pending.extend(b"\n")
            self.flush()


def capture_case(stream: BinaryIO, case_id: int, directory: Path, *,
                 stdout=None, stderr=None) -> int:
    """Mirror and archive a case. Complete capture does not imply passing assertions."""
    directory.mkdir(parents=True, exist_ok=False)
    result = {"case_id": case_id, "complete": False, "exit_code": None}
    if label := getattr(stream, "console_label", None):
        stdout = ConsoleLines(sys.stdout.buffer, label)
        stderr = ConsoleLines(sys.stderr.buffer, label)
    try:
        with (directory / "stdout.log").open("xb") as out, (directory / "stderr.log").open("xb") as err:
            status = _receive(stream, case_id, {
                b"OUT1": (out, sys.stdout.buffer if stdout is None else stdout),
                b"ERR1": (err, sys.stderr.buffer if stderr is None else stderr),
            })
        result.update(complete=True, exit_code=status)
        return status
    finally:
        if label:
            stdout.finish()
            stderr.finish()
        with (directory / "capture.json").open("x", encoding="utf-8") as record:
            json.dump(result, record)
