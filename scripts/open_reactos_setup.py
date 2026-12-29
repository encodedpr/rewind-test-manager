"""Inspect a disposable LiveCD wizard and leave the guest open for follow-up."""

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from vmtest.config import load_target
from vmtest.drivers.setup import SetupReader
from vmtest.hv.vbox import disposable_guest


def main():
    argparse.ArgumentParser(description=__doc__).parse_args()
    name, cfg = load_target(target="reactos")
    reader = SetupReader()
    with disposable_guest(name, cfg, keep_running=True) as hv:
        reader.wait(hv, "language", timeout=180)
        hv.send_keys("ENTER")
        reader.wait(hv, "menu")
        hv.send_keys("ALT", "i")
        reader.wait(hv, "welcome")
    print("VM left running for interactive follow-up.")


if __name__ == "__main__":
    main()
