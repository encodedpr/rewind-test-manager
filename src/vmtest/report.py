"""One local result per pytest session, independent of guest configuration."""

import json
import os
import re
import tempfile
import time
import warnings
from collections import Counter, defaultdict
from datetime import datetime, timezone
from functools import cached_property
from pathlib import Path
from urllib.parse import quote

import pytest

from .drivers.capture import capture_case
from .history import compare_runs, has_results
from .html_report import PRODUCT, report_group, test_kind
from .rostests import boot_commit
from .runners import runner_info, runner_label
from .run_index import write_index
from .config import results_dir, native_settings


def _target(item, native=None):
    if "ahk_guest" in item.fixturenames:
        from .applications import installed_settings
        return (installed_settings() or {}).get("target", "reactos")
    if "rostests_guest" in item.fixturenames:
        return native or ("reactos-amd64" if native_settings()["arch"] == "amd64" else "reactos")
    if "installer" in item.fixturenames:
        params = item.callspec.params if hasattr(item, "callspec") else {}
        return params.get("installer", "reactos")
    if "observed" in item.fixturenames or {"target", "run_dir"}.issubset(item.fixturenames):
        return os.getenv("VMTEST_TARGET") or "unselected"
    return "host"


def _file_size(path):
    try:
        return path.stat().st_size
    except OSError:
        return None


def _table(label, groups):
    columns = ["passed", "failed", "error", "skipped", "xfailed", "xpassed", "not_run"]
    headings = "Passed | Failed | Errors | Skipped | XFail | XPass | Not run"
    lines = [f"| {label} | {headings} |", "| --- |" + " ---: |" * len(columns)]
    for name, counts in groups.items():
        lines.append(f"| {name} | " + " | ".join(str(counts.get(key, 0)) for key in columns) + " |")
    return lines


def _markdown(data):
    mode = data.get("notice") or f"pytest exit {data['exit_code']}"
    lines = [f"# {PRODUCT} run summary", "", f"**{data['status'].replace('_', ' ').capitalize()}** · {data['started_utc']} · "
             f"{data['duration_s']:.2f} s · {mode}", "",
             f"{len(data['cases'])} selected cases. [Full results](summary.json)", "",
             *_table("Target", {**data["targets"], "Total": data["totals"]}), "",
             *_table("Module", {name: m["totals"] for name, m in data["modules"].items()}), "",
             *_table("Module / suite", data["suites"]), ""]
    if data.get("reactos_commits"):
        lines[4:4] = ["ReactOS commit " + ", ".join(f"`{c}`" for c in data["reactos_commits"]), ""]
    if native := data.get("native_summary"):
        coverage = f"{native['counted']} of {native['selected']} cases contributed counts"
        lines[4:4] = ["## Native results", "",
                      f"{coverage} · Cases with warnings {native['warning_cases']}", "",
                      " · ".join(f"{k.replace('_', ' ').capitalize()} {v}" for k, v in native["outcomes"].items()),
                      "", " · ".join(f"{v:,} {k}" for k, v in data["assertions"].items()), ""]
    details = [f"- [Collection error]({path})" for path in data["collection_errors"]]
    for row in sorted(data["cases"], key=lambda case: case["outcome"] == "passed"):
        links = [f"[{key}]({quote(row[key])})" for key in ("detail", "debug", "stdout", "stderr", "serial", "artifacts", "raw_stdout", "raw_stderr", "capture", "steps", "combined")
                 if key in row]
        links.extend(f"[frame {i}]({quote(p)})" for i, p in enumerate(row["screenshots"], 1))
        links.extend("Warning — " + message for message in row.get("native", {}).get("warnings", []))
        if links or row["outcome"] != "passed":
            details.append(f"- {row['id']} · {row['target']} · [`{row['nodeid']}`]({row['html']}) · "
                           f"{row['outcome']} · {runner_label(row)} " + " ".join(links))
    if details:
        lines.extend(["## Case details and evidence", "", *details])
    return "\n".join(lines) + "\n"


class RunSummary:
    def __init__(self, root):
        self.root = root
        self.started = datetime.now(timezone.utc)
        self.clock = time.monotonic()
        self.cases = {}
        self.errors = []
        batch = os.environ.pop("VMTEST_BATCH", "")
        self.batch = None
        if re.fullmatch(r"run-global-[a-zA-Z0-9_-]+", batch):
            from .history import _local
            folder = results_dir(root) / batch
            if folder.is_dir() and _local(folder, directory=True):
                self.batch = folder

    @cached_property
    def directory(self):
        results = results_dir(self.root)
        results.mkdir(parents=True, exist_ok=True)
        return Path(tempfile.mkdtemp(prefix=self.started.strftime("run-%Y%m%d-%H%M%S-"), dir=results))

    @cached_property
    def live(self):
        from .live import LiveProgress
        print(f"Live progress: {self.directory / 'progress.html'}", flush=True)
        return LiveProgress(self.directory, len(self.cases), self.batch)

    def pytest_collection_finish(self, session):
        native_target = None
        for number, item in enumerate(session.items, 1):
            if native_target is None and "rostests_guest" in item.fixturenames:
                native_target = _target(item)
            suite = item.cls.__qualname__ if item.cls else (
                item.originalname if hasattr(item, "callspec") else "Functions")
            self.cases[item] = dict(id=number, nodeid=item.nodeid, module=item.nodeid.partition("::")[0],
                                    suite=suite, test=item.name,
                                    target=_target(item, native_target), outcome="not_run", duration_s=0.0)
            if "native_case" in item.fixturenames:
                self.cases[item]["native_selected"] = True
            if native := getattr(item.obj, "rostest", None):
                self.cases[item]["suite"] = native.partition(":")[0].removesuffix(".exe")
            if case := getattr(item.obj, "application_case", None):
                from .html_report import suite_name
                from .applications import CATALOG
                key, label = case
                self.cases[item]["application"] = dict(suite=key, case=label, revision=CATALOG["revision"],
                                                   runner=CATALOG["suites"][key]["runner"])
                self.cases[item]["suite"] = suite_name(self.cases[item])
        if self.batch:
            self.live._publish()

    def pytest_runtest_setup(self, item):
        if self.batch and not {"rostests_guest", "ahk_guest"}.intersection(item.fixturenames):
            self.live.start(self.cases[item], "host", "Host pytest")

    def pytest_collectreport(self, report):
        if report.failed:
            path = f"collection-{len(self.errors)+1}.txt"
            (self.directory / path).write_text(report.longreprtext, encoding="utf-8")
            self.errors.append(path)

    def evidence_dir(self, item):
        folder = self.directory / f"evidence-{self.cases[item]['id']:04d}"
        folder.mkdir(exist_ok=True)
        return folder

    @pytest.fixture
    def case_evidence(self, request):
        """Local directory for evidence produced by this test alone."""
        return self.evidence_dir(request.node)

    @pytest.fixture
    def native_case(self, request):
        """Receive one guest test from an already opened, deadline-bound stream."""
        return self.receiver_for(request.node)

    def receiver_for(self, item):
        from .drivers.native import classify_native
        from .hv.rostests import GuestDebuggerStop

        row = self.cases[item]

        def receive(stream, *, case_id, target, name, build, command=None):
            if target not in ("reactos", "reactos-amd64", "ws2003") or not name or not build:
                raise ValueError("Specify a supported target, test name and build")
            row["target"] = target
            if command:
                row["command"] = command
            folder = self.evidence_dir(item) / "native"
            timed_out = debugger_stop = False
            try:
                capture_case(stream, case_id, folder)
            except (EOFError, OSError, ValueError) as exc:
                if not (folder / "capture.json").is_file() or isinstance(exc, FileExistsError):
                    raise
                timed_out = isinstance(exc, TimeoutError)
                debugger_stop = isinstance(exc, GuestDebuggerStop)
                row["guest_stop" if debugger_stop else "transport_error"] = str(exc)
            for key, filename in (("capture", "capture.json"), ("raw_stdout", "stdout.log"),
                                  ("raw_stderr", "stderr.log")):
                self._evidence(row, key, folder / filename)
            capture = json.loads((folder / "capture.json").read_text(encoding="utf-8"))
            native = classify_native(name, (folder / "stdout.log").read_bytes(), capture["exit_code"],
                                     complete=capture["complete"], timed_out=timed_out,
                                     debugger_stop=debugger_stop)
            row["native"] = dict(native, name=name, build=build, **capture)
            if native["outcome"] == "skipped":
                pytest.skip(native["detail"])
            if native["outcome"] != "passed":
                pytest.fail(f"{name} {native['outcome']}: {native['detail']}", pytrace=False)
            return row["native"]

        return receive

    def _evidence(self, row, key, path):
        if path and Path(path).exists() and Path(path).resolve().is_relative_to(self.directory.parent.resolve()):
            row[key] = Path(os.path.relpath(path, self.directory)).as_posix()

    @pytest.hookimpl(hookwrapper=True)
    def pytest_runtest_call(self, item):
        row = self.cases[item]
        if "serial" not in row:
            yield
            return
        path = self.directory / row["serial"]
        # COM1 is append-only. Measure bytes visible to the host, even on test failure.
        start = _file_size(path)
        yield
        stop = _file_size(path)
        if start is not None and stop is not None and stop > start:
            row.setdefault("during_test", {})["serial"] = [start, stop]

    @pytest.hookimpl(hookwrapper=True)
    def pytest_runtest_makereport(self, item, call):
        report = (yield).get_result()
        row = self.cases[item]
        phase = report.when
        row["duration_s"] += report.duration
        if report.failed:
            row["outcome"] = "failed" if phase == "call" else "error"
        elif report.skipped and row["outcome"] not in ("failed", "error"):
            row["outcome"] = "xfailed" if hasattr(report, "wasxfail") else "skipped"
        elif phase == "call" and report.passed:
            row["outcome"] = "xpassed" if hasattr(report, "wasxfail") else "passed"

        if "installer" in item.funcargs:
            hv, _ = item.funcargs["installer"]
            if getattr(hv, "runner", None):
                row["runner"] = hv.runner
            self._evidence(row, "serial", hv.serial_log)
        if "ahk_guest" in item.fixturenames and "case_evidence" in item.funcargs:
            from .hv.rostests import GuestDebuggerStop
            if call.excinfo and isinstance(call.excinfo.value, GuestDebuggerStop):
                row["guest_stop"] = str(call.excinfo.value)
            root = item.funcargs["case_evidence"] / "guest"
            guest = item.funcargs.get("ahk_guest")
            if commit := getattr(guest, "commit", None):
                row["reactos_commit"] = commit
            self._evidence(row, "serial", root / "boot.log")
            self._evidence(row, "artifacts", root)
            if phase == "call" and guest is not None and row.get("application"):
                try:
                    guest.screen("failure" if report.failed else "final")
                except (OSError, ImportError, ValueError) as exc:
                    row["screenshot_error"] = str(exc)
        if "target" in item.funcargs and "run_dir" in item.funcargs:
            row["target"] = item.funcargs["target"][0]
            self._evidence(row, "artifacts", item.funcargs.get("installed_dir", item.funcargs["run_dir"]))

        # Pytest includes earlier phases again in the teardown report.
        self._append(row, "debug", f"[{phase}] {report.outcome} {report.duration:.3f}s\n")
        for name, body in report.sections:
            if name == f"Captured log {phase}" and body:
                offsets = self._append(row, "debug", body.rstrip("\n") + "\n")
                if phase == "call":
                    row.setdefault("during_test", {})["debug"] = offsets
            for channel in ("stdout", "stderr"):
                if name == f"Captured {channel} {phase}" and body:
                    self._append(row, channel, body)
        if report.skipped and isinstance(report.longrepr, tuple):
            row["reason"] = report.longrepr[2].removeprefix("Skipped: ")
            self._append(row, "detail", f"{phase} · {row['reason']}\n")
        elif report.failed or report.skipped:
            self._append(row, "detail", f"{phase}\n{report.longreprtext}\n")
        if phase == "teardown":
            boot = None
            if "rostests_guest" in item.fixturenames:
                boot = self.directory / row.get("worker", "guest") / "boot.log"
                if "worker_duration_s" in row:
                    row["duration_s"] = row["worker_duration_s"]
                    if job := os.environ.get("VMTEST_JOB_ID"):
                        row.update(job_id=job, live_id=row["id"])
            elif "serial" in row and row["target"] == "reactos":
                boot = self.directory / row["serial"]
            elif "run_dir" in item.fixturenames and "artifacts" in row:
                boot = self.directory / row["artifacts"] / "serial.log"
            if boot and (commit := boot_commit(boot)):
                row["reactos_commit"] = commit
        if phase == "teardown" and "rostests_guest" in item.fixturenames:
            with (self.directory / "progress.jsonl").open("a", encoding="utf-8") as log:
                log.write(json.dumps(row) + "\n")
        if phase == "teardown" and self.batch and row["id"] not in self.live.entries:
            self.live.start(row, "pytest", "No guest started")
        if phase == "teardown" and (self.batch or "ahk_guest" in item.fixturenames) and "live" in vars(self):
            if not self.batch or "end" not in self.live.entries[row["id"]]:
                self.live.finish(row, row["outcome"])

    def _append(self, row, key, text):
        path = row.setdefault(key, f"{row['id']:04d}-{key}.txt")
        with (self.directory / path).open("ab") as output:
            start = output.tell()
            output.write(text.encode("utf-8", "backslashreplace"))
            return [start, output.tell()]

    @staticmethod
    def summarize(cases, errors, started, duration_s, exitstatus):
        targets, modules, suites = defaultdict(Counter), {}, {}
        kinds = defaultdict(Counter)
        totals = Counter()
        for row in cases:
            outcome = row["outcome"]
            row["test_kind"] = test_kind(row)
            kinds[row["test_kind"]][outcome] += 1
            targets[row["target"]][outcome] += 1
            group, name = row["module"], row["suite"]
            if group == "tests/test_rostests.py":
                group, name = report_group(row)
            module = modules.setdefault(group, dict(totals=Counter(), suites={}))
            module["totals"][outcome] += 1
            suite = module["suites"].setdefault(name, dict(totals=Counter(), tests=[]))
            suite["totals"][outcome] += 1
            suite["tests"].append(row["id"])
            suites[f"{group}::{name}"] = suite["totals"]
            totals[outcome] += 1
        if errors or totals["error"] or totals["failed"]:
            status = "failed"
        elif exitstatus == pytest.ExitCode.NO_TESTS_COLLECTED:
            status = "empty"
        elif exitstatus or totals["not_run"]:
            status = "incomplete"
        elif totals["skipped"] == len(cases):
            status = "skipped"
        elif set(totals) == {"passed", "skipped"}:
            status = "passed_with_skips"
        else:
            status = "passed" if set(totals) == {"passed"} else "mixed"
        return dict(started_utc=started.isoformat(), duration_s=duration_s,
                    status=status, exit_code=int(exitstatus), totals=totals, targets=targets,
                    modules=modules, suites=suites, test_kinds=kinds, cases=cases, collection_errors=errors)

    @pytest.hookimpl(trylast=True)
    def pytest_sessionfinish(self, session, exitstatus):
        data = self.summarize(list(self.cases.values()), self.errors, self.started,
                              time.monotonic() - self.clock, exitstatus)
        write_reports(self.directory, data)
        if "live" in vars(self):
            self.live.close()
        terminal = session.config.pluginmanager.get_plugin("terminalreporter")
        if terminal:
            terminal.write_line(f"\nRun summary: {self.directory / 'summary.html'}  (summary.json, summary.md)")
            if (self.directory.parent / "index.html").is_file():
                terminal.write_line(f"Run history: {self.directory.parent / 'index.html'}")


def summarize_commits(data):
    commits = sorted({row["reactos_commit"] for row in data["cases"] if row.get("reactos_commit")})
    if commits:
        data["reactos_commits"] = commits
    if len(commits) == 1:
        data["reactos_commit"] = commits[0]


def run_key(row):
    if row["target"] == "unselected" and row["outcome"] == "skipped":
        return "host", None, None, "host", None, ()
    kind = row.get("snapshot_kind", "host" if row["target"] == "host" else "unverified")
    snapshot = row.get("snapshot_id")
    config = ()
    if kind == "native":
        snapshot = row.get("iso_sha256")
        config = tuple(sorted((k, v) for k, v in row.get("runner", {}).items() if k != "worker"))
        config += (row.get("disk_filesystem"), row.get("scratch_mib"))
    if not snapshot and kind != "host":
        snapshot = row.get("source_run")
    return row["target"], row.get("os_version"), row.get("reactos_commit"), kind, snapshot, config


def snapshot_runs(data):
    """Group only sessions in this batch. Worker slots do not identify VM settings."""
    from datetime import timedelta
    sessions = data.get("sessions")
    if not sessions or not data["cases"] or data["collection_errors"]:
        return []
    # A preflight skip never touched a guest. Keep it with the worker's single
    # verified desktop in navigation without adding disk evidence to the case.
    desktops = defaultdict(set)
    for row in data["cases"]:
        if row.get("snapshot_kind") == "installed" and row.get("snapshot_id"):
            desktops[row["source_run"], row["target"]].add(run_key(row))
    groups = defaultdict(list)
    for row in data["cases"]:
        key = run_key(row)
        if (row["module"] == "tests/test_ahk.py" and row["outcome"] == "skipped"
                and key[3] == "unverified"):
            matches = desktops[row["source_run"], row["target"]]
            if len(matches) == 1:
                key, = matches
        groups[key].append(row)
    runs = []
    for (target, version, commit, kind, snapshot, _), rows in groups.items():
        if not has_results(rows):
            continue
        parts = [sessions[name] for name in sorted({r["source_run"] for r in rows})]
        times = [(datetime.fromisoformat(p["started_utc"]), p["duration_s"]) for p in parts]
        start = min(t for t, _ in times)
        end = max(t + timedelta(seconds=d) for t, d in times)
        counts, outcomes = Counter(), Counter()
        counted = warnings_seen = 0
        for row in rows:
            native = row.get("native", {})
            if native or row.get("native_selected"):
                outcomes[native.get("category", "no_result")] += 1
                warnings_seen += bool(native.get("warnings"))
            if native.get("counted"):
                counts.update(native["assertions"])
                counted += 1
        summary = RunSummary.summarize(rows, [], start, (end-start).total_seconds(), 0)
        if outcomes:
            summary["native_summary"] = dict(selected=sum(outcomes.values()), counted=counted,
                                              warning_cases=warnings_seen, outcomes=dict(outcomes))
        summary["case_ids"] = [r["id"] for r in summary.pop("cases")]
        summary.update(snapshot_kind=kind, snapshot_id=snapshot, target=target, os_version=version,
                       reactos_commits=[commit] if commit else [], assertions=dict(counts),
                       page=f"part-{len(runs)+1:03d}.html", run_id=f"{data['run_id']}-part-{len(runs)+1:03d}")
        summary["exit_code"] = int(summary["status"] == "failed")
        runs.append(summary)
    return runs


def write_reports(directory, data):
    from .html_report import render
    from .source_links import annotate_sources

    if any(directory.glob("summary.*")) or any(directory.glob("case-*.*")):
        raise FileExistsError(f"Run directory already contains report files: {directory}")
    data["run_id"] = directory.name
    summarize_commits(data)
    annotate_sources(data["cases"], directory=directory)
    data["comparison"] = compare_runs(directory, data)
    assertions = Counter()
    outcomes = Counter()
    counted = warning_cases = 0
    media = {}
    manifests = {}
    for row in data["cases"]:
        if runner := runner_info(directory, row, media):
            row["runner"] = runner
        base = f"case-{row['id']:04d}"
        row.update(html=base + ".html", json=base + ".json")
        evidence = directory / f"evidence-{row['id']:04d}"
        if "source_run" not in row and (row.get("native_selected") or row.get("application") or row.get("legacy")
                                        or row.get("artifacts") == f"{evidence.name}/guest"):
            guest = directory / row.get("worker", "guest") if row.get("native_selected") else evidence / "guest"
            manifest = guest / "media.json"
            if manifest not in manifests:
                manifests[manifest] = {}
                try:
                    if manifest.is_file() and manifest.resolve().is_relative_to(directory.resolve()):
                        contents = json.loads(manifest.read_text(encoding="utf8"))
                        if isinstance(contents, dict) and contents.get("sha256"):
                            manifests[manifest] = contents
                except (OSError, ValueError, RecursionError):
                    pass
            if disk := manifests[manifest]:
                row.update(iso_sha256=disk.get("sha256"), disk_filesystem=disk.get("disk_filesystem"),
                           scratch_mib=disk.get("scratch_mib"), snapshot_id=disk.get("baseline_sha256"))
                if row.get("native_selected"):
                    row["snapshot_kind"] = "native"
                    row["snapshot_id"] = f"{directory.name}/{guest.name}/{disk.get('snapshot', 'boot')}"
                else:
                    row["snapshot_kind"] = "installed" if disk.get("base_sha256") else "LiveCD"
        for key, filename in (("list_stdout", "list/stdout.log"), ("list_stderr", "list/stderr.log"),
                              ("list_capture", "list/capture.json")):
            path = evidence / filename
            if path.is_file() and path.resolve().is_relative_to(directory.resolve()):
                row[key] = path.relative_to(directory).as_posix()
        # A boot failure can leave COM1 output before the installer fixture yields.
        if "serial" not in row:
            serial = next(evidence.glob("com1-*.log"), None)
            if serial and serial.is_file() and serial.resolve().is_relative_to(directory.resolve()):
                row["serial"] = serial.relative_to(directory).as_posix()
                if serial.name == "com1-case.log" and serial.stat().st_size:
                    row.setdefault("during_test", {}).setdefault("serial", [0, serial.stat().st_size])
        steps = evidence / "steps.log"
        if steps.is_file() and steps.resolve().is_relative_to(directory.resolve()):
            row["steps"] = steps.relative_to(directory).as_posix()
        if not (row.get("application") or row.get("legacy")):
            row["screenshots"] = []
        elif "screenshots" not in row:
            row["screenshots"] = [p.relative_to(directory).as_posix() for p in sorted(evidence.glob("*"))
                                  if p.suffix.lower() in (".png", ".bmp")
                                  if p.is_file() and p.resolve().is_relative_to(directory.resolve())]
        if native := row.get("native"):
            outcomes[native["category"]] += 1
            warning_cases += bool(native["warnings"])
            if native["counted"]:
                assertions.update(native["assertions"])
                counted += 1
        elif row.get("native_selected"):
            outcomes["no_result"] += 1
        single = dict(row, run_id=directory.name, started_utc=data["started_utc"],
                      replay=data.get("replay", False))
        with (directory / row["json"]).open("x", encoding="utf-8") as output:
            json.dump(single, output, indent=2)
            output.write("\n")
    data["assertions"] = dict(assertions)
    if outcomes:
        data["native_summary"] = dict(selected=sum(outcomes.values()), counted=counted,
                                      warning_cases=warning_cases, outcomes=dict(outcomes))
    if runs := snapshot_runs(data):
        data["runs"] = runs
    render(directory, data)
    with (directory / "summary.md").open("x", encoding="utf-8") as output:
        output.write(_markdown(data))
    with (directory / "summary.json").open("x", encoding="utf-8") as output:
        json.dump(data, output, indent=2)
        output.write("\n")
    if directory.name.startswith("run-"):
        try:
            write_index(directory.parent)
        except (OSError, ValueError) as error:
            warnings.warn(f"Could not refresh the run index: {error}", stacklevel=2)
