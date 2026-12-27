"""Separate disk lifecycles for disposable installers and offline desktops."""

import hashlib
import shutil
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory


def _check_baseline(path, sha256):
    with path.open("rb") as source:
        if hashlib.file_digest(source, "sha256").hexdigest() != sha256:
            raise ValueError(f"Unverified desktop baseline or copy: {path}")


@contextmanager
def desktop_copy(baseline: Path, sha256: str, run_dir: Path):
    """Yield an offline scratch VDI. Never register it alongside the original UUID."""
    baseline = Path(baseline).resolve(strict=True)
    _check_baseline(baseline, sha256)
    with TemporaryDirectory(prefix="desktop-", dir=run_dir) as folder:
        scratch = Path(folder) / "desktop.vdi"
        try:
            shutil.copyfile(baseline, scratch)
            _check_baseline(scratch, sha256)
            yield scratch
        finally:
            _check_baseline(baseline, sha256)


def restore_vdi(template: Path, disk: Path) -> None:
    """Overwrite `disk` with the pristine `template` image.

    Both are VirtualBox VDI files. The VM must be powered off and the
    medium may stay registered — VBox reads the file fresh on next boot.
    """
    template, disk = Path(template), Path(disk)
    if not template.exists():
        raise FileNotFoundError(f"clean disk template missing: {template}")
    shutil.copyfile(template, disk)
