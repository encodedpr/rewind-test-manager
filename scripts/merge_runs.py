"""Render disjoint pytest sessions as one run without copying guest disks or evidence."""

import argparse
import json
import os
import sys
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from vmtest.report import RunSummary, run_key, write_reports

EVIDENCE = (
    "detail",
    "steps",
    "raw_stdout",
    "raw_stderr",
    "capture",
    "serial",
    "debug",
    "list_stdout",
    "list_stderr",
    "list_capture",
    "stdout",
    "stderr",
    "artifacts",
    "combined",
)


def collect(out, runs):
    out = out.resolve()
    cases, errors, starts, ends, sources = {}, [], [], [], []
    exit_code = 0
    sessions = {}
    for source in runs:
        run = source.resolve(strict=True)

        def link(name, run=run):
            if Path(name).anchor:
                raise ValueError(f"Expected relative evidence path: {name}")
            path = (run / name).resolve(strict=True)
            if not path.is_relative_to(run.parent):
                raise ValueError(f"Evidence outside results: {path}")
            return Path(os.path.relpath(path, out)).as_posix()

        data = json.loads((run / "summary.json").read_text(encoding="utf-8"))
        if data.get("replay") or data.get("mode") == "replay":
            raise ValueError(f"Cannot include a replay: {run}")
        start = datetime.fromisoformat(data["started_utc"])
        starts.append(start)
        ends.append(start + timedelta(seconds=data["duration_s"]))
        sessions[run.name] = {"started_utc": data["started_utc"], "duration_s": data["duration_s"]}
        exit_code = max(exit_code, data["exit_code"])
        sources.append(link("summary.html"))
        errors.extend(link(name) for name in data["collection_errors"])
        for row in data["cases"]:
            node = row["nodeid"]
            identity = (run_key(row), node)
            if identity in cases:
                raise ValueError(f"Duplicate test: {node}")
            for key in EVIDENCE:
                if key in row:
                    row[key] = link(row[key])
            row["screenshots"] = [link(path) for path in row["screenshots"]]
            row.update(source_run=run.name, source_id=row["id"], id=len(cases) + 1)
            cases[identity] = row

    # Parallel workers overlap. Measure elapsed time across the entire run.
    duration = (max(ends) - min(starts)).total_seconds()
    summary = RunSummary.summarize(list(cases.values()), errors, min(starts), duration, exit_code)
    summary["sources"] = sources
    summary["sessions"] = sessions
    return summary


def merge(out, runs):
    summary = collect(out, runs)
    out.mkdir()
    write_reports(out, summary)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    parser.add_argument("runs", type=Path, nargs="+")
    args = parser.parse_args()
    merge(args.out, args.runs)
    print((args.out / "summary.html").resolve())
