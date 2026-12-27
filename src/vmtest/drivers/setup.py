"""Recognize English installer states from live frames, without stored templates."""

import logging
import re
import time
from pathlib import Path
from tempfile import TemporaryDirectory


def identify(text: str) -> str | None:
    """Match a unique page using its body as well as its heading."""
    words = re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()
    compact = words.replace(" ", "")
    if any(term in compact for term in ("abortinstallation", "endedprematurely", "error", "failed")):
        return None

    states = {
        "language": ("reactoslivecd", "language", "keyboardlayout"),
        "menu": ("runreactoslivecd", "installreactos"),
        "welcome": ("welcometothereactossetupwizard", "importantinformation"),
        "install_type": ("installationtype", "installanewcopyofreactos"),
        "devices": ("setupthebasicdevices", "computer", "display", "keyboard"),
        "partition": ("installationpartitionandsystemfolder", "harddisk0", "unpartitionedspace"),
        "summary": ("installationsummary", "newreactosinstallation", "harddisk0partition1",
                    "destinationdirectoryreactos", "pleaseconfirm"),
        "copying": ("setuppartitioncopyfilesandsetupsystem", "copyingfiles"),
        "xp-sp3": ("windowsxp", "setup", "pressenter", "repairwindows"),
        "ws2003": ("windowsserver2003", "setup", "pressenter", "repair", "recoveryconsole"),
        "win7-x86": ("windows7", "english", "inputmethod", "next"),
    }
    matches = [page for page, terms in states.items() if all(t in compact for t in terms)]
    if "quickformat" in compact or ("formatpartition" in compact and "copying" not in matches):
        # The partition page is still visible behind this modal.
        if ("createandformatpartition" in compact or "extendedpartition" in compact
                or "quickformat" not in compact or "formatpartition" not in compact
                or "ilesystem" not in compact or matches):
            return None
        if "fat32" in compact:
            if (compact.count("fat32") == 1 and "btrfs" not in compact
                    and re.search(r"\b[fe]ile\s*system\s+fat32\s+quick\s*format\b", words)):
                return "fat32"
            return None
        return "format"
    if "partition" in compact and any(page in matches for page in ("xp-sp3", "ws2003")):
        return None
    if "summary" in matches:
        if not re.search(r"harddisk\s*0\s*partition\s*1\s+destination\s*directory\s+reactos\s+",
                         words):
            return None
    return matches[0] if len(matches) == 1 else None


def summary_state(frame):
    """Check the classic Win32 checkbox independently of its identical OCR label."""
    import cv2

    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    height, width = gray.shape
    mask = cv2.threshold(gray, 160, 255, cv2.THRESH_BINARY_INV)[1]
    contours, _ = cv2.findContours(mask, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
    # shortcut: classic 96-DPI wizard only. Reject unfamiliar layouts until qualified.
    boxes = [(x, y) for x, y, w, h in map(cv2.boundingRect, contours)
             if w == h == 12 and x < width // 2 and height // 2 < y < height * .75]
    if len(boxes) != 1:
        return None
    x, y = boxes[0]
    interior = gray[y+2:y+11, x+2:x+11]
    if interior.min() > 220:
        return "summary"
    if 15 <= cv2.countNonZero(mask[y+2:y+11, x+2:x+11]) <= 28:
        return "confirmed"
    return None


class SetupReader:
    evidence_dir: Path | None = None

    def __init__(self):
        import cv2
        import easyocr

        self.cv2 = cv2
        self.reader = easyocr.Reader(["en"], gpu=False, verbose=False, download_enabled=False)

    def read(self, hv):
        # OCR uses a transient frame. Only application tests keep screenshots.
        with TemporaryDirectory() as folder:
            shot = hv.screenshot(Path(folder) / "frame.png")
            frame = self.cv2.imread(str(shot))
        if frame is None:
            raise RuntimeError("Unreadable guest display")
        text = self.reader.readtext(frame, mag_ratio=1.6, detail=0)
        page = identify(" ".join(text))
        return summary_state(frame) if page == "summary" else page

    def _log_step(self, label, elapsed):
        if self.evidence_dir is None:
            return
        self.evidence_dir.mkdir(parents=True, exist_ok=True)
        with (self.evidence_dir / "steps.log").open("a", encoding="utf-8") as log:
            log.write(f"{label}  wait={elapsed:.2f}s\n")

    def wait(self, hv, expected, timeout=60, *, consecutive=1):
        if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", expected):
            raise ValueError("Invalid installer state label")
        started = time.monotonic()
        deadline = started + timeout
        seen = 0
        last = ""
        while time.monotonic() < deadline:
            previous, last = last, self.read(hv)
            now = time.monotonic()
            if last != previous:
                logging.getLogger(__name__).debug("Waiting for %s, observed %s after %.2fs",
                                                  expected, last or "unknown", now - started)
            seen = seen + 1 if last == expected else 0
            if seen >= consecutive and now <= deadline:
                self._log_step(expected, now - started)
                print(f"{hv.name}: {expected} after {now - started:.1f}s ({seen} observations)")
                return
            time.sleep(min(0.5, max(0, deadline - now)))
        if last != "":  # A zero-length wait made no observation.
            self._log_step(f"timeout-{expected}", time.monotonic() - started)
        raise AssertionError(f"Expected {expected} within {timeout}s, last state: {last or 'unknown'}")
