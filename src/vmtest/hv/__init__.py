from .base import Hypervisor
from .qemu import QEMU
from .vbox import VBox


def create_hv(name, cfg):
    """Factory: build the Hypervisor implementation named by cfg['hypervisor']."""
    kind = cfg.get("hypervisor", "vbox")
    if kind == "vbox":
        return VBox(cfg)
    if kind == "qemu":
        return QEMU(cfg)
    raise ValueError(f"unknown hypervisor {kind!r} for target {name!r}")


__all__ = ["Hypervisor", "VBox", "QEMU", "create_hv"]
