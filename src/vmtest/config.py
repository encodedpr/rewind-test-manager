"""Load VM target definitions from targets.toml.

Env overrides:
    VMTEST_TARGETS  path to a targets file (default: <repo>/targets.toml)
    VMTEST_TARGET   which [vm.<name>] target to use (default: file's `default`)
"""

import math
import os
import re
import tomllib
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]


def native_settings():
    """Apply private overrides to the checked-in native VM settings."""
    cfg = tomllib.loads((REPO_ROOT / "rostests.toml").read_text(encoding="utf-8"))["rostests"]
    if override := os.getenv("VMTEST_ROSTESTS_CONFIG"):
        local = tomllib.loads(Path(override).read_text(encoding="utf-8"))
        if set(local) != {"rostests"} or not isinstance(local["rostests"], dict):
            raise ValueError("Expected a [rostests] table")
        unknown = local["rostests"].keys() - cfg.keys()
        if unknown:
            raise ValueError(f"Unknown rostests settings: {sorted(unknown)}")
        cfg.update(local["rostests"])
    for env, key in (("VMTEST_QEMU", "qemu"), ("VMTEST_ROSTESTS_ISO", "iso")):
        if env in os.environ:
            cfg[key] = os.environ[env]
    for key, value in cfg.items():
        if key == "native_dirs":
            valid = isinstance(value, list) and all(isinstance(p, str) and p.strip() for p in value)
        elif key == "scratch_mib":
            valid = type(value) is int and 512 <= value <= 32768
        elif key in ("max_parallel", "memory_mb", "cpus", "baud", "guest_timeout_s"):
            valid = type(value) is int and value > 0
        elif key.endswith("_s"):
            valid = type(value) in (float, int) and math.isfinite(value) and value > 0
        elif key == "screenshot_on_failure":
            valid = type(value) is bool
        elif key in ("qemu", "qemu_img", "vboxmanage", "iso"):
            valid = isinstance(value, str) and (key != "qemu" or value)
        else:
            valid = isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_.+-]+", value)
        if not valid:
            raise ValueError(f"Invalid rostests setting {key}")
    if cfg["case_timeout_s"] <= cfg["guest_timeout_s"] or cfg["guest_timeout_s"] * 1000 >= 2**32:
        raise ValueError("Invalid guest timeout or host deadline")
    # Accept the old profile key without enabling native screenshots.
    cfg["screenshot_on_failure"] = False
    return cfg


def router_selected(*names):
    """Require a deliberate target and a dedicated router profile before VM tests."""
    path = os.getenv("VMTEST_TARGETS")
    name = os.getenv("VMTEST_TARGET")
    if not path or name not in names:
        return False
    data = tomllib.loads(Path(path).read_text(encoding="utf-8"))
    return data.get("isolated_router") is True and data.get("vm", {}).get(name, {}).get("hypervisor") == "qemu"


def load_target(targets_file=None, target=None):
    """Return (name, config_dict) for the selected VM target."""
    path = Path(
        targets_file
        or os.environ.get("VMTEST_TARGETS")
        or (REPO_ROOT / "targets.toml")
    )
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    name = target or os.environ.get("VMTEST_TARGET") or data.get("default")
    vms = data.get("vm", {})
    if name not in vms:
        raise SystemExit(
            f"unknown target {name!r} in {path}; available: {', '.join(vms) or '(none)'}"
        )
    cfg = vms[name]
    if data.get("isolated_router") is True:
        for key in ("iso", "source"):
            if key in cfg:
                cfg[key] = str((path.parent / cfg[key]).resolve())
    return name, cfg
