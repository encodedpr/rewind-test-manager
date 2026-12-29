"""Replay an input sequence on a powered-off disposable VM.

Usage:
    python scripts/replay_keys.py <target> [--pristine] [--keep-running] \
        [--settle SECONDS] [--step "KEYS|label|wait"] ...

KEYS are '+'-separated canonical key names (ENTER, DOWN, TAB, F6, a, ...).
Use an empty KEYS field to only wait and capture. Each run saves frames
in a fresh results/drive-<target>-*/ folder.
"""

import argparse
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from _diagnostics import label, output_dir, seconds, validate_keys

from vmtest.config import load_target
from vmtest.hv.vbox import disposable_guest


def parse_step(value):
    keys, frame, wait = value.split("|")
    return validate_keys(keys.split("+") if keys else []), label(frame), seconds(wait)


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("target", type=label, help="disposable target name")
    ap.add_argument("--pristine", action="store_true", help="restore disk template before boot")
    ap.add_argument("--keep-running", action="store_true", help="leave VM powered on at end")
    ap.add_argument("--settle", type=seconds, default=0.0, help="seconds after boot before step 1")
    ap.add_argument("--step", type=parse_step, action="append", default=[], help="KEYS|label|wait")
    args = ap.parse_args()

    name, cfg = load_target(target=args.target)
    with disposable_guest(name, cfg, restore=args.pristine, keep_running=args.keep_running) as hv:
        out = output_dir("drive", name)
        print(f"frames: {out}", flush=True)
        if args.settle:
            time.sleep(args.settle)
        for i, (keys, frame, wait) in enumerate(args.step, 1):
            if keys:
                hv.send_keys(*keys)
                print(f"[{i:02d}] sent {' '.join(keys)}", flush=True)
            time.sleep(wait)
            path = out / f"{i:02d}_{frame}.png"
            hv.screenshot(path)
            print(f"[{i:02d}] frame: {path.name}", flush=True)

    serial = getattr(hv, "serial_log", None)
    if serial:
        size = serial.stat().st_size if serial.exists() else 0
        print(f"serial: {serial} ({size} bytes)", flush=True)


if __name__ == "__main__":
    main()
