"""Hypervisor abstraction — the platform-agnostic core of vmtest.

Every adapter implements the same small surface so tests never touch
VBoxManage/QMP details. Key names are AHK-style ("ENTER", "ESC", "F5",
"a".. "DOWN"...); the adapter maps them to its native transport.
"""

from abc import ABC, abstractmethod
from pathlib import Path


class Hypervisor(ABC):
    """Lifecycle + input + screen capture for one VM."""

    name: str = "?"

    @abstractmethod
    def is_running(self) -> bool:
        """True if the VM is currently powered on."""

    @abstractmethod
    def boot(self, gui: bool = True) -> None:
        """Start the VM; block until it reports running."""

    @abstractmethod
    def poweroff(self) -> None:
        """Hard poweroff; no-op if already off. Block until it reports off."""

    @abstractmethod
    def screenshot(self, path: Path) -> Path:
        """Capture the guest framebuffer to `path` (PNG); return the path."""

    @abstractmethod
    def send_keys(self, *keys: str) -> None:
        """Inject key presses (make+break) into the guest.

        Examples:
            vm.send_keys("ENTER")
            vm.send_keys("CTRL", "a")
        """

    # --- convenience -----------------------------------------------------

    def ensure_off(self) -> None:
        if self.is_running():
            self.poweroff()
