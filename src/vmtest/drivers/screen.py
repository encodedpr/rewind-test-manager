"""Screenshot assertions: pixel diff and template match with tolerance.

All comparisons are content-based (Pillow decodes both images), so they work
for any PNG source regardless of which adapter produced it (VBox screenshotpng
or QEMU screendump->PNG).

Tolerance rationale: guest screenshots vary slightly between boots (mouse
cursor position, rare anti-aliasing), so matches allow a small fraction of
differing pixels while real UI transitions change a large fraction.
"""

from pathlib import Path


# A pixel counts as "different" when any channel differs by more than this.
PIXEL_THRESHOLD = 16


def differing_fraction(
    a: Path,
    b: Path,
    threshold: int = PIXEL_THRESHOLD,
    box: tuple | None = None,
) -> float:
    """Fraction of pixels that differ between two images (0.0 identical .. 1.0).

    `box` (left, top, right, bottom) crops ONLY `a` (the live screenshot) to a
    region before comparing — lets a small pre-cropped header template (`b`)
    match against a full-frame capture while progress bars/cursors move.
    `b` must already be cropped to the same region.
    """
    from PIL import Image, ImageChops

    ia = Image.open(a).convert("RGB")
    ib = Image.open(b).convert("RGB")
    if box:
        ia = ia.crop(box)
    if ia.size != ib.size:
        return 1.0
    diff = ImageChops.difference(ia, ib)
    bands = [
        ch.point(lambda p: 255 if p > threshold else 0) for ch in diff.split()
    ]
    mask = ImageChops.lighter(ImageChops.lighter(bands[0], bands[1]), bands[2])
    changed = mask.histogram()[255]
    return changed / (ia.size[0] * ia.size[1])


def screens_differ(
    a: Path, b: Path, min_fraction: float = 0.01, box: tuple | None = None
) -> bool:
    """True when at least `min_fraction` of pixels changed (UI transition)."""
    return differing_fraction(a, b, box=box) > min_fraction


def screens_match(
    a: Path, b: Path, max_fraction: float = 0.02, box: tuple | None = None
) -> bool:
    """True when at most `max_fraction` of pixels differ (same screen state).

    `box` crops the live screenshot `a` to a region before comparing — lets a
    small pre-cropped header template `b` match against a full-frame capture.
    """
    return differing_fraction(a, b, box=box) <= max_fraction
