"""Poll a running VM and record distinct screen milestones (with optional OCR).

Usage:
    python scripts/watch_screen.py <target> [--duration SECONDS] [--interval SECONDS] [--no-ocr]

Frames go to results/watch-<target>-*/NN_<hhmmss>.png. Skip near-duplicates
with Pillow and NumPy, or exact duplicates without them.
"""

import argparse
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from _diagnostics import label, output_dir, seconds

from vmtest.config import load_target
from vmtest.hv.vbox import disposable_guest


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("target", type=label)
    ap.add_argument("--duration", type=seconds, default=600)
    ap.add_argument("--interval", type=seconds, default=15)
    ap.add_argument("--no-ocr", action="store_true")
    args = ap.parse_args()

    if not args.duration or not args.interval:
        ap.error("duration and interval must be positive")

    name, cfg = load_target(target=args.target)
    reader = None
    if not args.no_ocr:
        try:
            import easyocr

            reader = easyocr.Reader(["en"], gpu=False, verbose=False, download_enabled=False)
        except (ImportError, OSError, RuntimeError, ValueError) as e:
            print(f"OCR unavailable: {e}", flush=True)

    with disposable_guest(name, cfg, running=True) as hv:
        watch(hv, output_dir("watch", name), args, reader)


def watch(hv, out, args, reader):
    try:
        import numpy as np
        from PIL import Image
    except ImportError:
        np = None
    if reader is not None:
        import cv2

    deadline = time.monotonic() + args.duration
    last = None
    n = 0
    while time.monotonic() < deadline:
        if not hv.is_running():
            raise SystemExit("VM is no longer running")
        probe = out / "_probe.png"
        try:
            hv.screenshot(probe)
        except (OSError, RuntimeError, subprocess.SubprocessError) as e:
            print(f"screenshot failed: {e}", flush=True)
            time.sleep(args.interval)
            continue
        if np is None:
            frame = probe.read_bytes()
            changed = frame != last
        else:
            # Close the file before renaming it on Windows. Signed channels avoid wraparound.
            with Image.open(probe) as image:
                frame = np.asarray(image.convert("RGB"), dtype=np.int16)
            changed = last is None or last.shape != frame.shape or np.abs(frame - last).mean() > 1.0
        if changed:
            n += 1
            path = out / f"{n:03d}_{time.strftime('%H%M%S')}.png"
            probe.replace(path)
            last = frame
            print(f"[{n:03d}] {time.strftime('%H:%M:%S')} {path.name}", flush=True)
            if reader is not None:
                up = cv2.resize(cv2.imread(str(path)), None, fx=3, fy=3, interpolation=cv2.INTER_CUBIC)
                for text in reader.readtext(up, detail=0, paragraph=True):
                    print("      " + text, flush=True)
        time.sleep(args.interval)
    print(f"done: {n} distinct frames in {out}", flush=True)


if __name__ == "__main__":
    main()
