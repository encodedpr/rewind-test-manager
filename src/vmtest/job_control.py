"""Admin job requests. Only trusted receipts and matching native catalogs supply identities."""
import hashlib
import json
import re
import secrets
from datetime import datetime, timezone
from pathlib import Path

from . import worker_view


def suite_id(exe):
    # Preserve pytest IDs from the first two suites.
    stable = {"kernel32_winetest.exe": "TestKernel32Wine", "kernel32_apitest.exe": "TestKernel32API"}
    return stable.get(exe, "Test_" + exe.removesuffix(".exe"))


def node(case):
    exe, name = case.split(":")
    return f"tests/test_rostests.py::{suite_id(exe)}::test_{name}"


def selected_nodes(nodes, visible):
    if not isinstance(nodes, list) or not nodes or not all(isinstance(n, str) for n in nodes):
        raise ValueError("Select at least one native test.")
    wanted = set(nodes)
    ordered = [node(case) for case in visible if node(case) in wanted]
    if len(wanted) != len(nodes) or len(ordered) != len(nodes):
        raise ValueError("Selected tests do not match this build.")
    return ordered


def catalogs(builds):
    """Publish names only. Revisions with the same tests share one index."""
    versions, lists = {}, {}
    for build in builds:
        folder = Path(build["path"])
        arch = "amd64" if folder.parent.name == "amd64" else "i386"
        path = worker_view._safe(folder, "catalog.json")
        if not path or path.stat().st_size > 4 << 20:
            continue
        try:
            data = json.loads(path.read_bytes())
            if data["reactos_commit"] != folder.name or data["arch"] != arch:
                continue
            names = [f"{exe}:{name}" for exe, tests in data["suites"].items()
                     for name in tests if not name.startswith("-")]
            if not names or any(not re.fullmatch(r"\w{1,123}\.exe:\w{1,127}", n, re.ASCII) for n in names):
                continue
            digest = hashlib.sha256("\n".join(names).encode()).hexdigest()
            versions.setdefault(folder.name + "/" + arch, digest)
            lists[digest] = names
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            continue
    return dict(versions=versions, lists=lists)


def failures(results, key, sha, arch):
    target = "reactos-amd64" if arch == "amd64" else "reactos"
    for path in results.glob("run-*/workers.json"):
        if not worker_view._safe(results, path.relative_to(results)):
            continue
        vm = json.loads(path.read_bytes())
        if vm.get("job_id") != key or vm.get("arch") != arch:
            continue
        report = worker_view._safe(results, path.parent.name + "/summary.json")
        if not report:
            continue
        failed = []
        for case in json.loads(report.read_bytes())["cases"]:
            if not case.get("native_selected") or case["outcome"] != "failed":
                continue
            if case.get("job_id") != key or case.get("target") != target or case.get("reactos_commit") != sha:
                raise ValueError("Failure report belongs to another job or commit.")
            failed.append(case["nodeid"])
        if failed:
            return failed
    raise ValueError("No matching failed native tests in this job.")


def command(root, results, repository, cfg, index, request, write):
    if not isinstance(request, dict) or not isinstance(request.get("job"), str):
        raise ValueError("Choose a job.")
    action, key = request.get("action"), request["job"]
    fields = {"action", "job", "selection", "target"} if action == "start" else {"action", "job"}
    if (action not in ("start", "retry", "failed", "cancel") or set(request) != fields
            or not re.fullmatch("[a-f0-9]{64}", key)):
        raise ValueError("Invalid job action.")
    queue, status = root / "queue", root / "status"
    source = worker_view._safe(queue, key + ".json")
    record = json.loads(source.read_bytes()) if source else {}
    if record.get("repository") != repository or not re.fullmatch("[a-f0-9]{40}", record.get("sha", "")):
        raise ValueError("Choose a received push for this repository.")
    sha = record["sha"]
    stage = worker_view._tail(worker_view._safe(status, key + ".txt"))
    if action == "cancel":
        if worker_view.terminal(stage):
            raise ValueError("This job has already ended.")
        if stage and not worker_view._safe(status, key + ".profile.json"):
            raise ValueError("This job started before cancellation was installed.")
        write(queue / (key + ".cancel"), b"")
        return dict(id=key, message="Cancellation requested.")
    if action != "start" and not worker_view.terminal(stage):
        raise ValueError("Wait for the original job to finish.")
    pinned = worker_view._safe(status, key + ".profile.json")
    original = json.loads(pinned.read_bytes()) if pinned else record
    # Older automated jobs predate named profiles and ran on the default i386 target.
    profile = request["target"] if action == "start" else original.get("profile", "reactos")
    target = cfg["targets"].get(profile) if isinstance(profile, str) else None
    if not target or not target["enabled"] or target["os"] == "w2k3":
        raise ValueError("Select an enabled ReactOS target.")
    arch = "amd64" if target["os"] == "ros-amd64" else "i386"
    if action != "start" and original.get("arch", "i386") != arch:
        raise ValueError("The original target architecture is unavailable.")
    digest = index["versions"].get(sha + "/" + arch)
    visible = index["lists"].get(digest, [])
    if action == "start":
        choice = request["selection"]
        nodes = None
        if choice != "all":
            if not isinstance(choice, dict) or choice.get("digest") != digest or not digest:
                raise ValueError("Reload the test list for this commit.")
            mask = choice.get("mask")
            if not isinstance(mask, str) or len(mask) != len(visible) or not re.fullmatch("[01]+", mask):
                raise ValueError("Invalid test selection.")
            nodes = [node(c) for c, bit in zip(visible, mask) if bit == "1"]
    elif action == "failed":
        nodes = failures(results, key, sha, arch)
    else:
        nodes = record.get("nodes")
    if nodes is not None:
        nodes = selected_nodes(nodes, visible)
    queued = dict(repository=repository, branch=record["branch"], sha=sha, profile=profile, arch=arch,
                  received=datetime.now(timezone.utc).isoformat(), source=key, action=action, nodes=nodes)
    job = secrets.token_hex(32)
    write(queue / (job + ".json"), json.dumps(queued).encode())
    count = f"{len(nodes)} tests" if nodes else "full run"
    return dict(id=job, message=f"Queued {count} on {profile} at {sha[:12]}.")
