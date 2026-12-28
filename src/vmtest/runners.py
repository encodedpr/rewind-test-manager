"""Public runner fields from case records and saved local VM manifests."""

import json
import re

from .history import _local


_FIELDS = {
    "hypervisor": r"QEMU|VirtualBox", "name": r"[\w .()-]{1,120}",
    "cpu": r"[\w.+-]+", "accel": r"[\w-]+", "cpus": r"[1-9][0-9]*",
    "memory_mb": r"[1-9][0-9]*", "worker": r"guest-[0-9]{2}",
    "nics": r"none|(?:LAN|WAN) [\w-]+(?:, WAN [\w-]+)?",
}


def _fields(data):
    if not isinstance(data, dict):
        return {}
    info = {k: str(data[k]) for k, pattern in _FIELDS.items()
            if isinstance(data.get(k), (str, int)) and re.fullmatch(pattern, str(data[k]))}
    return info if "hypervisor" in info and "name" in info else {}


def _manifest(path, worker):
    media = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(media, dict):
        return {}
    args = media.get("options", media.get("args"))
    if not isinstance(args, list) or not all(isinstance(s, str) for s in args):
        return {}
    info = {"hypervisor": "QEMU", "worker": worker}
    keys = {"-name": "name", "-cpu": "cpu", "-smp": "cpus", "-m": "memory_mb", "-accel": "accel"}
    nics = []
    for option, value in zip(args, args[1:]):
        if option in keys:
            info[keys[option]] = value
        elif option == "-nic" and value == "none":
            nics.append("none")
        elif option == "-device":
            for net in ("lan", "wan"):
                if "netdev=" + net in value.split(","):
                    nics.append(net.upper() + " " + value.partition(",")[0])
    info["nics"] = ", ".join(nics)
    return _fields(info)


def runner_label(row):
    if row.get("target") == "Live guest":
        return "External VM suite"
    if row.get("target") == "Historical replay":
        return "Offline pytest"
    info = row.get("runner")
    if not info:
        if row["outcome"] in ("skipped", "not_run"):
            return "No runner recorded"
        if row["target"] == "host" and row.get("nodeid", row.get("module", "")).split("::")[0].split("/")[-1] not in (
                "test_core_wan.py", "test_router_recovery.py"):
            return "Host pytest"
        return "VM not recorded"
    details = [info["name"], info["hypervisor"], info.get("worker"), info.get("cpu"), info.get("accel")]
    if info.get("cpus"):
        details.append(f'{info["cpus"]} vCPU')
    if info.get("memory_mb"):
        details.append(f'{info["memory_mb"]} MB')
    if info.get("nics"):
        details.append("No NIC" if info["nics"] == "none" else info["nics"])
    return " · ".join(filter(None, details))


def runner_info(directory, row, cache):
    """Read only the recorded guest, never the current machine configuration."""
    saved = _fields(row.get("runner"))
    if saved or row.get("outcome") == "not_run":
        return saved
    worker = row.get("worker", "guest")
    artifacts = row.get("artifacts")
    root = directory.parent
    if row.get("native") and isinstance(worker, str) and re.fullmatch(r"guest(?:-[0-9]{2})?", worker):
        guest = directory / worker
    elif isinstance(row.get("id"), int) and artifacts == f'evidence-{row["id"]:04d}/guest':
        guest = directory / artifacts
    elif isinstance(artifacts, str) and re.fullmatch(
            r"\.\./[0-9]{8}-[0-9]{6}-[a-zA-Z0-9_]{8}-[a-zA-Z0-9_-]+(?:/installed)?", artifacts):
        guest = root / artifacts[3:]
    else:
        return {}

    path = guest / "media.json"
    if path not in cache:
        cache[path] = {}
        try:
            folder = root
            if not _local(folder, directory=True):
                return {}
            for part in guest.relative_to(root).parts:
                folder /= part
                if not _local(folder, directory=True):
                    return {}
            if _local(path):
                cache[path] = _manifest(path, guest.name)
        except (OSError, ValueError, RecursionError):
            pass
    return cache[path]
