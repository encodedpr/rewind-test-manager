"""Read previous local pytest results with the same selection."""

import json
import re
import stat
from datetime import datetime
from pathlib import Path


def has_results(cases):
    """A guest may legitimately report a skip after it has started."""
    return any(row["outcome"] not in ("skipped", "not_run") or row.get("native")
               or row.get("snapshot_id") or row.get("serial") or row.get("capture")
               for row in cases)


def visible_parts(data):
    """Preserve original page numbers for links into older batches."""
    cases = {row["id"]: row for row in data["cases"]}
    for n, part in enumerate(data["runs"], 1):
        if part["page"] != f"part-{n:03d}.html":
            raise ValueError("Invalid batch page")
        rows = [cases[i] for i in part["case_ids"]]
        if has_results(rows):
            yield n, part, rows


def _session(data):
    if (not isinstance(data, dict) or data.get("collection_errors") != []
            or data.get("replay") or data.get("mode") == "replay"
            or data.get("status") == "incomplete" or data.get("exit_code", 0) not in (0, 1)
            or not isinstance(data.get("cases"), list) or not data["cases"]):
        return None
    try:
        start = datetime.fromisoformat(data["started_utc"])
        if start.tzinfo is None:
            return None
        outcomes = {}
        for row in data["cases"]:
            key = row["target"], row["nodeid"]
            if not all(isinstance(field, str) and field.strip() for field in key) or key in outcomes:
                return None
            if row["outcome"] not in ("passed", "failed", "error", "skipped", "xfailed", "xpassed"):
                return None
            outcomes[key] = row["outcome"]
        return (start, outcomes) if has_results(data["cases"]) else None
    except (KeyError, TypeError, ValueError):
        return None


def _local(path, directory=False):
    info = path.lstat()
    if getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        return False
    if directory:
        return stat.S_ISDIR(info.st_mode)
    return stat.S_ISREG(info.st_mode) and info.st_nlink == 1


def summaries(root: Path, *, members=None):
    """Read only direct, local run summaries, even while other runners are writing."""
    try:
        if not _local(root, directory=True):
            return
        folders = list(root.glob("run-*"))
        if members is not None:
            # The index adds each valid batch's source sessions as we go.
            folders.sort(key=lambda folder: not folder.name.startswith("run-global-"))
    except OSError:
        return
    for folder in folders:
        if members is not None and folder.name in members:
            continue
        if not re.fullmatch(r"run-[a-zA-Z0-9_-]+", folder.name):
            continue
        path = folder / "summary.json"
        try:
            if not _local(folder, directory=True) or not _local(path):
                continue
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, RecursionError):
            continue
        if isinstance(data, dict) and not data.get("replay") and data.get("mode") != "replay":
            yield folder, data


def compare_runs(directory: Path, data: dict) -> dict | None:
    """Use the latest earlier UTC start, independent of case order or file mtime."""
    current = _session(data)
    try:
        if not current or not _local(directory, directory=True):
            return None
    except OSError:
        return None
    start, cases = current
    latest = None
    for folder, summary in summaries(directory.parent):
        if folder == directory:
            continue
        prior = _session(summary)
        if prior and prior[0] < start and cases.keys() == prior[1].keys():
            if latest is None or prior[0] > latest:
                latest, previous = prior
                name = folder.name
    if latest is None:
        return None
    return outcome_changes(name, previous, cases)


def outcome_changes(name, previous, cases):
    result = dict(previous=name, regressions=[], recoveries=[], unchanged=0, other_changes=0)
    for key, outcome in cases.items():
        before = previous[key]
        if outcome == before:
            result["unchanged"] += 1
        elif before == "passed" and outcome in ("failed", "error"):
            result["regressions"].append(key[1])
        elif outcome == "passed" and before in ("failed", "error"):
            result["recoveries"].append(key[1])
        else:
            result["other_changes"] += 1
    return result
