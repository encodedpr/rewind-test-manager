"""vmtest — platform-agnostic VM UI test harness."""

from pathlib import Path

# Allow a pinned suite to supply its own vmtest plugins without installing them.
__path__.append(str(Path(__file__).resolve().parents[2] / "tests/plugins"))

__version__ = "0.1.0"
