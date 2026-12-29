"""Send keys to a running disposable VM and capture a named frame.

Usage:
    python scripts/send_keys.py <keys...> <frame_name> [--wait SECONDS]

Examples:
    python scripts/send_keys.py ENTER 05_welcome_next --wait 3
    python scripts/send_keys.py DOWN DOWN ENTER 06_partition --wait 4

Set VMTEST_DISPOSABLE to select the running guest. Keys use canonical names
(ENTER, DOWN, TAB, a, F5...). Each run prints the fresh frame path.
"""

import argparse
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from _diagnostics import label, output_dir, seconds, validate_keys

from vmtest.config import load_target
from vmtest.hv.vbox import disposable_guest


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("keys", nargs="*", help="keys to send")
    ap.add_argument("frame", type=label, help="frame name")
    ap.add_argument("--wait", type=seconds, default=2.0)
    args = ap.parse_args()

    try:
        target = label(os.getenv("VMTEST_DISPOSABLE", ""))
        validate_keys(args.keys)
    except argparse.ArgumentTypeError as exc:
        ap.error(str(exc))
    name, cfg = load_target(target=target)
    with disposable_guest(name, cfg, running=True) as hv:
        path = output_dir("poke", name) / f"{args.frame}.png"
        if args.keys:
            hv.send_keys(*args.keys)
            print(f"sent: {' '.join(args.keys)}")
        time.sleep(args.wait)
        hv.screenshot(path)
    print(f"frame: {path}")


if __name__ == "__main__":
    main()
