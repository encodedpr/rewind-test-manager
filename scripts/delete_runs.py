"""Worker-only removal of completed batches and data owned exclusively by them."""

import json
import re
import shutil
from pathlib import Path

from vmtest import admin, job_control, run_index, worker_view


def plan(root, repository, requests):
    """Validate every target before removing anything. A ticket never supplies a filesystem path."""
    queue, results = root / "queue", root / "ci/results"
    if not requests:
        return set()
    runs = {r["run"]: r for r in job_control.completed(results, queue)}
    targets, members, other_members = set(), set(), set()
    revisions = set()
    for name, version in requests.items():
        if name not in runs:
            raise ValueError("Unknown or incomplete batch")
        if version != runs[name]["version"]:
            raise ValueError("Batch changed after confirmation")
        revisions.add(runs[name]["sha"])

    for batch in results.glob("run-global-*"):
        # Live batches also claim their source folders before the final merge.
        states = {p.stem for p in batch.glob("*.state")}
        summary = worker_view._safe(results, batch.name + "/summary.json")
        if not summary:
            other_members.update(states)
            continue
        data = json.loads(summary.read_bytes())
        sources = set(data.get("sessions", {}))
        if batch.name not in requests:
            other_members.update(sources | states)
            revisions.difference_update(data.get("reactos_commits") or [])
            revisions.discard(data.get("reactos_commit"))
            if batch.name in runs:
                revisions.discard(runs[batch.name]["sha"])
            continue
        if (
            not sources
            or sources != states
            or data.get("run_id") != batch.name
            or data.get("reactos_commit") not in (None, runs[batch.name]["sha"])
        ):
            raise ValueError("Inconsistent batch membership")
        for name in sources:
            if not re.fullmatch(r"run-\d{8}-\d{6}-[a-zA-Z0-9_-]+", name):
                raise ValueError("Invalid session name")
            source = worker_view._safe(results, name + "/summary.json")
            if not source or json.loads(source.read_bytes()).get("run_id") != name:
                raise ValueError("Unverified source session")
        members.update(sources)
        targets.update((batch, results / batch.name.removeprefix("run-global-")))
    targets.update(results / name for name in members - other_members)

    # Only the worker log can bind a report to a job. A matching commit alone is insufficient.
    confirmed = set()
    for receipt, row in worker_view._receipts(queue, repository, None):
        key, sha = receipt.stem, row["sha"]
        log = worker_view._safe(root / "logs", key + ".log")
        stage = worker_view._tail(worker_view._safe(root / "status", key + ".txt"))
        batches = set(
            re.findall(
                r"^Global (?:summary|progress): /ci/results/(run-global-isolated-[\w-]+)/(?:summary|progress)\.html\r?$",
                worker_view._tail(log),
                re.M,
            )
        )
        if not (
            worker_view.terminal(stage)
            and batches
            and batches <= requests.keys()
            and all(runs[name]["sha"] == sha for name in batches)
        ):
            revisions.discard(sha)
            continue
        confirmed.add(sha)
        targets.update((receipt, receipt.with_suffix(".cancel"), log))
        targets.update((root / "status").glob(key + ".*"))

    for sha in revisions & confirmed:
        for workspace in (root / "build").glob("jobs*"):
            if not re.fullmatch(admin.WORKSPACE, workspace.relative_to(root).as_posix()):
                continue
            for base in (workspace, workspace / "amd64"):
                build = base / sha
                if build.is_dir():
                    catalog = worker_view._safe(base, sha + "/catalog.json")
                    if not catalog or json.loads(catalog.read_bytes()).get("reactos_commit") != sha:
                        raise ValueError("Build identity mismatch")
                    targets.add(build)
                    targets.update(base / (sha + ext) for ext in (".log", ".lock", ".provenance"))
        targets.update((root / "snapshots").glob("*/*/" + sha))

    if any(p.is_symlink() or p.resolve() != p.absolute() or not p.is_relative_to(root) for p in targets):
        raise ValueError("Refusing a linked cleanup target")
    return {p for p in targets if p.exists()}


def process(root, repository):
    if (root / "status/active").exists():
        return
    queue = root / "queue"
    tickets = [p for p in queue.glob("run-global-isolated-*.delete") if worker_view._safe(queue, p.name)]
    requests = {p.stem: p.read_text(encoding="ascii") for p in tickets}
    targets = plan(root, repository, requests) | set(tickets)
    # Keep confirmations until the last step. Retire receipts before their terminal markers.
    for path in sorted(targets, key=lambda p: (p.suffix == ".delete", p.parent != root / "queue", p)):
        if path.is_dir():
            shutil.rmtree(path)
        else:
            path.unlink()
    if tickets and (root / "ci/results/index.html").is_file():
        run_index.write_index(root / "ci/results")
