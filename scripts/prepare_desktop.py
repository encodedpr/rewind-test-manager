"""Freeze a private UI desktop after boot and prove disk isolation."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from vmtest.hv.ahk import desktop, restored
from vmtest.applications import Application, installed_settings, media_manifest


def prepare(image, root):
    build = media_manifest(image)
    digest = build["sha256"][image.name]
    root.mkdir()
    with desktop(image, root, digest, installed=installed_settings(), snapshot=True) as guest:
        if not guest.echo:
            raise ValueError("A vmtest-ui/2 or /3 CD is required for a reusable desktop")
        (root / "guest" / "ui-protocol").write_text(guest.protocol, encoding="ascii")
        for number in (1, 2):
            folder = root / str(number)
            folder.mkdir()
            with restored(guest, folder, digest):
                app = Application(guest, {}, {})
                marker = r"C:\vmtest-isolation.txt"
                if app.exists(marker):
                    raise RuntimeError("Isolation marker exists on the clean desktop")
                if number == 1:
                    if guest("create vmtest-isolation.txt") != marker or not app.exists(marker):
                        raise RuntimeError("Failed to create the isolation marker")
    with (root / "guest/scratch.qcow2").open("rb") as source:
        checksum = hashlib.file_digest(source, "sha256").hexdigest()
    proof = dict(sha256=checksum, iso_sha256=digest, marker_created=True, marker_absent_after_restore=True)
    (root / "isolation.json").write_text(json.dumps(proof, indent=2), encoding="utf8")
    print(f"[desktop.baseline]\ndirectory = '{root / 'guest'}'\nsha256 = '{checksum}'")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    prepare(Path(os.environ["VMTEST_AHK_ISO"]).resolve(strict=True), args.output.resolve())
