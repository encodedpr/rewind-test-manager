"""Shared CLI validation and fresh output folders for guest diagnostics."""

import argparse
import ntpath
import re
import tempfile
from pathlib import Path, PureWindowsPath
from threading import TIMEOUT_MAX

from vmtest import config
from vmtest.drivers.keys import scancodes


def label(value):
    reserved = (
        ntpath.isreserved(value) if hasattr(ntpath, "isreserved") else PureWindowsPath(value).is_reserved()
    )
    if not re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_.-]{0,119}", value) or reserved:
        raise argparse.ArgumentTypeError(f"invalid diagnostic name: {value!r}")
    return value


def seconds(value):
    delay = float(value)
    if not 0 <= delay <= TIMEOUT_MAX:
        raise argparse.ArgumentTypeError("invalid wait duration")
    return delay


def validate_keys(keys):
    try:
        scancodes(keys)
    except KeyError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc
    return keys


def output_dir(tool, name):
    """Allocate a fresh folder even when two captures start in the same second."""
    root = config.results_dir(config.REPO_ROOT)
    root.mkdir(parents=True, exist_ok=True)
    return Path(tempfile.mkdtemp(prefix=f"{tool}-{name}-", dir=root))
