"""Restore a disposable Windows target and capture diagnostic frames.

Usage: python scripts/capture_windows_setup.py <target> [budget_seconds]
Targets: xp-sp3 | ws2003 | win7-x86 (see targets.toml)
"""

import argparse
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from _diagnostics import output_dir, seconds

from vmtest.config import load_target
from vmtest.hv.vbox import disposable_guest


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("target", choices=("xp-sp3", "ws2003", "win7-x86"))
    ap.add_argument("budget_seconds", nargs="?", type=seconds, default=480)
    args = ap.parse_args()
    if not args.budget_seconds:
        ap.error("budget must be positive")
    name, cfg = load_target(target=args.target)
    with disposable_guest(name, cfg, restore=True) as hv:
        out_dir = output_dir("explore", name)
        deadline = time.monotonic() + args.budget_seconds
        n = 0
        while time.monotonic() < deadline:
            n += 1
            hv.screenshot(out_dir / f"{n:03d}.png")
            time.sleep(5)
    print(f"[{name}] saved {n} frames to {out_dir}", flush=True)


if __name__ == "__main__":
    main()
