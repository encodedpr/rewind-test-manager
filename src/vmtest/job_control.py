"""Admin job requests. Only trusted receipts and matching native catalogs supply identities."""
import hashlib
import json
import re
import secrets
from datetime import datetime, timezone
from pathlib import Path

from . import worker_view


WINDOWS = {"w2k3": "Windows Server 2003", "xp-sp3": "Windows XP SP3", "win7-x86": "Windows 7 x86"}
NATIVE_MODULES = ("wine", "api", "kernel", "other")


LAB_SUITES = ("lab/kernel", "lab/links", "lab/native", "lab/performance", "lab/platform", "lab/services")


def lab_suites(tests):
    return [name for name in LAB_SUITES if enabled(tests, name)]


def default_tests(os_id, apps=True):
    if os_id in WINDOWS:
        return dict(modules=dict(wine=False, api=False, apps=apps), suites={})
    modules = dict.fromkeys(NATIVE_MODULES, True)
    modules.update(lab=True, apps=apps)
    return dict(modules=modules, suites={})


def app_catalog():
    return json.loads(Path(__file__).resolve().parents[2].joinpath("tests/plugins/applications/catalog.json").read_bytes())["suites"]


def module(name):
    if name in LAB_SUITES:
        return "lab"
    if name == "kmtest.exe":
        return "kernel"
    if name.endswith("_winetest.exe"):
        return "wine"
    if name.endswith("_apitest.exe"):
        return "api"
    return "other" if name.endswith(".exe") else "apps"


def enabled(tests, name):
    return tests["suites"].get(name, tests["modules"].get(module(name), False))


def app_suites(tests):
    if "apps" not in tests["modules"]:
        return []
    installed = "kernel" not in tests["modules"]
    return [name for name, spec in app_catalog().items()
            if (not installed or "exe" in spec) and enabled(tests, name)]


def native_nodes(tests, cases):
    return [node(case) for case in cases if enabled(tests, case.partition(":")[0])]


def validate_tests(tests, os_id, limit=None):
    if (not isinstance(tests, dict) or set(tests) != {"modules", "suites"}
            or not all(isinstance(v, dict) for v in tests.values())):
        raise ValueError("Expected module and suite settings.")
    modules, suites = tests["modules"], tests["suites"]
    expected = default_tests(os_id)["modules"]
    # Keep old explicit job selections byte-for-byte compatible on retry.
    if os_id == "ros-amd64" and modules.keys() == set(NATIVE_MODULES):
        expected.pop("apps")
    if "lab" not in modules:
        expected.pop("lab", None)
    if (modules.keys() != expected.keys() or len(suites) > 1024
            or any(type(v) is not bool for v in (*modules.values(), *suites.values()))):
        raise ValueError("Invalid test modules or suite switches.")
    apps = app_catalog() if "apps" in modules else {}
    for name in suites:
        if (module(name) not in modules or
                (name not in apps and name not in LAB_SUITES and not re.fullmatch(r"\w{1,123}\.exe", name, re.ASCII)) or
                (os_id in WINDOWS and name in apps and "exe" not in apps[name])):
            raise ValueError("Unsupported suite for this target.")
    if limit and (any(on and not limit["modules"].get(k, False) for k, on in modules.items()) or
                  any(enabled(tests, k) and not enabled(limit, k) for k in suites.keys() | limit["suites"].keys())):
        raise ValueError("Selection includes locked tests. Edit the target first.")
    native = any(modules.get(k) for k in NATIVE_MODULES) or any(
        on and module(name) in NATIVE_MODULES for name, on in suites.items())
    if os_id == "ros-amd64" and not native:
        raise ValueError("Select a native module or suite. Apps and live regressions require i386.")
    if not (native or app_suites(tests) or lab_suites(tests)):
        raise ValueError("Select at least one module or suite.")
    return tests


def app_class(name):
    if name in ("ReactOS/clipboard", "ReactOS/Paint"):
        return "TestClipboard" if name == "ReactOS/clipboard" else "TestPaint"
    return "Test_" + re.sub(r"\W+", "_", name.replace("+", "Plus"))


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


def failures(results, key, sha, arch, *, apps=False):
    target = "reactos-amd64" if arch == "amd64" else "reactos"
    marker = "app-job.json" if apps else "workers.json"
    for path in results.glob("run-*/" + marker):
        if not worker_view._safe(results, path.relative_to(results)):
            continue
        vm = json.loads(path.read_bytes())
        if vm.get("job_id") != key or (vm.get("sha") != sha if apps else vm.get("arch") != arch):
            continue
        report = worker_view._safe(results, path.parent.name + "/summary.json")
        if not report:
            continue
        failed = []
        for case in json.loads(report.read_bytes())["cases"]:
            if not case.get("application" if apps else "native_selected") or case["outcome"] != "failed":
                continue
            if case.get("job_id") != key or case.get("target") != target or case.get("reactos_commit") != sha:
                raise ValueError("Failure report belongs to another job or commit.")
            if apps and not re.fullmatch(r"tests/test_ahk\.py::Test\w+::test_\w+", case["nodeid"]):
                raise ValueError("Invalid Python App test ID.")
            failed.append(case["nodeid"])
        if failed:
            return failed
    return []


def ordered(queue, paths):
    """Explicit priority first, then new arrivals in their original receipt order."""
    order = worker_view._safe(queue, "order")
    ids = order.read_text(encoding="ascii").splitlines() if order else []
    rank = {key: i for i, key in enumerate(ids)}
    return sorted(paths, key=lambda p: (rank.get(p.stem, len(ids)), p.lstat().st_mtime_ns, p.name))


def waiting(queue, repository):
    status = queue.parent / "status"
    return ordered(queue, [p for p, _ in worker_view._receipts(queue, repository, None)
                           if p.parent == queue and not (status / (p.stem + ".txt")).exists()
                           and not p.with_suffix(".cancel").exists()])


BATCH = re.compile(r"run-global-isolated-[a-zA-Z0-9_-]{8,64}")


def completed(results, queue):
    """List completed batches without loading thousands of individual case records."""
    if not results:
        return
    for folder in results.glob("run-global-isolated-*"):
        if not BATCH.fullmatch(folder.name):
            continue
        work = folder.name.removeprefix("run-global-")
        stage = worker_view._safe(results, work + "/stage.json")
        summary = worker_view._safe(results, folder.name + "/summary.json")
        if not summary or not worker_view._safe(results, folder.name + "/summary.html"):
            continue
        try:
            sha = json.loads((stage or summary).read_bytes())["reactos_commit"]
            stat = summary.stat()
        except (OSError, KeyError, TypeError, ValueError):
            continue
        if not isinstance(sha, str) or not re.fullmatch("[a-f0-9]{40}", sha):
            continue
        yield dict(run=folder.name, sha=sha, version=str(stat.st_mtime_ns),
                   date=datetime.fromtimestamp(stat.st_mtime, timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
                   pending=(queue / (folder.name + ".delete")).exists())


def command(root, results, repository, cfg, index, request, write):
    if isinstance(request, dict) and request.get("action") == "delete":
        if set(request) != {"action", "run", "version"}:
            raise ValueError("Choose a completed run.")
        selected = next((r for r in completed(results, root / "queue") if r["run"] == request["run"]), None)
        if not selected or selected["pending"] or selected["version"] != request["version"]:
            raise ValueError("Run unavailable or changed. Refresh the list.")
        write(root / "queue" / (selected["run"] + ".delete"), selected["version"].encode())
        return dict(message="Deletion queued. The worker will remove the run when idle.")

    if not isinstance(request, dict) or not isinstance(request.get("job"), str):
        raise ValueError("Choose a job.")
    action, key = request.get("action"), request["job"]
    fields = {"action", "job", "selection", "target"} if action == "start" else {"action", "job"}
    if (action not in ("start", "retry", "failed", "cancel", "up", "down") or set(request) != fields
            or not re.fullmatch("[a-f0-9]{64}", key)):
        raise ValueError("Invalid job action.")
    queue, status = root / "queue", root / "status"
    source = worker_view._safe(queue, key + ".json")
    record = json.loads(source.read_bytes()) if source else {}
    if record.get("repository") != repository or not re.fullmatch("[a-f0-9]{40}", record.get("sha", "")):
        raise ValueError("Choose a received push for this repository.")
    sha = record["sha"]
    stage = worker_view._tail(worker_view._safe(status, key + ".txt"))
    if action in ("up", "down"):
        keys = [p.stem for p in waiting(queue, repository)]
        if key not in keys:
            raise ValueError("Only queued jobs can move. Refresh the list.")
        pos = keys.index(key)
        dest = pos + (-1 if action == "up" else 1)
        if not 0 <= dest < len(keys):
            raise ValueError("Job is already at the end in that direction.")
        keys[pos], keys[dest] = keys[dest], keys[pos]
        write(queue / "order", ("\n".join(keys) + "\n").encode("ascii"))
        return dict(id=key, message=f"Moved to queue position {dest + 1}.")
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
    if not target or not target["enabled"] or target["os"] in WINDOWS:
        raise ValueError("Select an enabled ReactOS target.")
    arch = "amd64" if target["os"] == "ros-amd64" else "i386"
    if action != "start" and original.get("arch", "i386") != arch:
        raise ValueError("The original target architecture is unavailable.")
    digest = index["versions"].get(sha + "/" + arch)
    visible = index["lists"].get(digest, [])
    apps_only = record.get("apps_only", False) if action == "retry" else False
    app_nodes = record.get("app_nodes") if action == "retry" else None
    limit = target["tests"]
    tests = limit
    if action == "start":
        choice = request["selection"]
        nodes = None
        if choice == "apps":
            apps_only = True
        elif isinstance(choice, dict) and "modules" in choice:
            tests = validate_tests(choice, target["os"], limit)
        elif choice != "all":
            if (not isinstance(choice, dict) or set(choice) != {"digest", "mask"}
                    or choice.get("digest") != digest or not digest):
                raise ValueError("Reload the test list for this commit.")
            mask = choice.get("mask")
            if not isinstance(mask, str) or len(mask) != len(visible) or not re.fullmatch("[01]+", mask):
                raise ValueError("Invalid test selection.")
            nodes = [node(c) for c, bit in zip(visible, mask) if bit == "1"]
    elif action == "failed":
        nodes = failures(results, key, sha, arch) or None
        app_nodes = failures(results, key, sha, arch, apps=True) if arch == "i386" else None
        if not nodes and not app_nodes:
            raise ValueError("No matching failed tests in this job.")
        apps_only = not nodes
    else:
        nodes = record.get("nodes")
        if not nodes and not app_nodes:
            tests = validate_tests(original.get("tests") or record.get("tests") or limit, target["os"], limit)
    if apps_only or app_nodes:
        allowed = {app_class(name) for name in app_suites(tests)}
        if arch != "i386" or not allowed:
            raise ValueError("Enable Apps on the i386 profile first.")
        if any(n.split("::")[1] not in allowed for n in app_nodes or []):
            raise ValueError("Selection includes locked App suites. Edit the target first.")
    if nodes is not None:
        nodes = selected_nodes(nodes, visible)
        if not set(nodes).issubset(native_nodes(tests, visible)):
            raise ValueError("Selection includes locked native suites. Edit the target first.")
    elif visible and not native_nodes(tests, visible) and (arch == "amd64" or not (app_suites(tests) or lab_suites(tests))):
        raise ValueError("No matching suites in this build.")
    queued = dict(repository=repository, branch=record["branch"], sha=sha, profile=profile, arch=arch,
                  received=datetime.now(timezone.utc).isoformat(), source=key, action=action, nodes=nodes, tests=tests)
    if apps_only:
        queued["apps_only"] = True
    if app_nodes:
        queued["app_nodes"] = app_nodes
    if ((action == "start" and isinstance(choice, dict) and "modules" in choice)
            or (action == "retry" and (record.get("custom") or tests != limit))):
        queued["custom"] = True
    job = secrets.token_hex(32)
    write(queue / (job + ".json"), json.dumps(queued).encode())
    size = len(nodes or []) + len(app_nodes or [])
    count = "custom run" if queued.get("custom") else "target defaults"
    if size or apps_only:
        count = f"{size} tests" if size else "Python Apps"
    return dict(id=job, message=f"Queued {count} on {profile} at {sha[:12]}.")
