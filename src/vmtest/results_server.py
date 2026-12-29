"""Private results viewer, with an optional signed GitHub push receiver."""

import argparse
import gzip
import hashlib
import hmac
import json
import os
import re
import shutil
import tempfile
from datetime import datetime, timezone
from functools import lru_cache
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Lock
from urllib.parse import unquote

from . import admin, html_report, live, run_index, worker_view
from .config import results_dir
from .live import BatchProgress
from .history import _local, outcome_changes, visible_parts
from .html_report import PRODUCT, WORDMARK, _markdown, _page, _summary, batch_links, case_groups, guest_summary


_RUN = r"run-[a-zA-Z0-9_-]+"
_REPORT = re.compile(_RUN + r"/(?:progress\.html|part-[0-9]{3,}\.html|summary\.(?:html|json|md)|case-[0-9]{4,}\.(?:html|json)|workers\.json|"
                     r"(?:guest(?:-[0-9]{2})?|desktop/guest)/boot\.log|"
                     r"collection-[0-9]+\.txt|[0-9]{4,}-(?:debug|detail|stdout|stderr)\.txt|"
                     r"evidence-[0-9]{4,}/(?:steps\.log|com1-[\w-]+\.log|[\w -]+\.(?:png|bmp)|"
                     r"(?:native|list)/(?:stdout\.log|stderr\.log|capture\.json)))")
_GUEST = re.compile(_RUN + r"/evidence-[0-9]{4,}/guest")
_NETWORK = re.compile(r"[0-9]{8}-[0-9]{6}-(?:[a-zA-Z0-9_]{8}-)?[a-zA-Z0-9_-]+(?:/installed)?")
_LOGS = ("serial.log", "probe.txt", "routes.txt", "peer-0.log", "peer-1.log", "iphlpapi.txt", "windows-udp.txt")
_TYPES = {".html": "text/html; charset=utf-8", ".json": "application/json",
          ".png": "image/png", ".bmp": "image/bmp"}


def _legacy_batch(folder, prefix):
    before, marker, rest = prefix.partition(b'<p class="details"><b>Runs in this batch</b>')
    _, end, after = rest.partition(b"</p>")
    path = folder / "summary.json"
    try:
        if marker and end and _local(path):
            data = json.loads(path.read_text(encoding="utf8"))
            parts = [part for _, part, _ in visible_parts(data)]
            if len(parts) != len(data["runs"]):
                return before + batch_links(parts).encode() + after
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError):
        pass  # Still serve the original report if its metadata is unavailable.
    return prefix


def _read_json(path):
    try:
        if _local(path):
            return json.loads(path.read_text(encoding="utf8"))
    except (OSError, ValueError, RecursionError):
        return None


def _guest_comparison(folder, data):
    previous = (data.get("comparison") or {}).get("previous", "")
    if not re.fullmatch(_RUN, previous):
        return
    try:
        prior = _read_json(_directory(folder.parent, previous) / "summary.json")
    except OSError:
        return
    if prior:
        def outcomes(report):
            return {(r["target"], r["nodeid"]): r["outcome"] for r in report["cases"] if r["target"] != "host"}
        before, after = outcomes(prior), outcomes(data)
        if before.keys() == after.keys():
            return outcome_changes(previous, before, after)


def _site_report(folder, name):
    data = _read_json(folder / "summary.json")
    if not data or not data.get("cases"):
        return
    if name.startswith("part-"):
        part = next((p for p in data.get("runs", []) if p["page"] == name), None)
        if not part:
            return
        if part["target"] == "host":
            raise FileNotFoundError
        ids = set(part["case_ids"])
        data = dict(part, cases=[c for c in data["cases"] if c["id"] in ids])
    site = guest_summary(data)
    if site is None:
        raise FileNotFoundError
    if site is data:
        if name.endswith(".html") and "assertions" in site and "totals" in site:
            # Older reports get the current navigation without rewriting the archive.
            with (folder / name).open("rb") as stream:
                if b'aria-label="Breadcrumb"' in stream.read(32768):
                    return
            if site.get("runs"):
                site = dict(site, runs=[p for _, p, _ in visible_parts(site) if p["target"] != "host"])
            return _summary(folder, site, case_groups(site))
        return
    if data.get("runs"):
        site["runs"] = [part for _, part, _ in visible_parts(data) if part["target"] != "host"]
    if data.get("sessions"):
        sources = {row["source_run"] for row in site["cases"]}
        site["sessions"] = {k: v for k, v in data["sessions"].items() if k in sources}
        site["sources"] = [p for p in data.get("sources", []) if Path(p).parent.name in sources]
    site["comparison"] = _guest_comparison(folder, site)
    if name == "summary.json":
        return json.dumps(site, indent=2)
    if name == "summary.md":
        return _markdown(site)
    return _summary(folder, site, case_groups(site))


def _archive_navigation(prefix, case):
    marker = b"<body><header>" + WORDMARK.encode()
    if marker not in prefix:
        return prefix
    prefix = prefix.replace(marker, b"<body><header>" + html_report.wordmark().encode(), 1)
    prefix = prefix.replace(b"<style>", b"<style>" + html_report._TRAIL_STYLE.encode(), 1)
    if not case or not {"test", "module", "suite", "run_id"} <= case.keys():
        return prefix
    head, start, rest = prefix.partition(b"<main>")
    parent = re.search(rb'href="(part-\d+|summary)\.html">All tests</a>', head)
    if not start or not parent:
        return prefix
    module, suite = html_report.report_group(case)
    trail = html_report._trail(case, row=dict(case, module=module, suite=suite),
                               page=parent[1].decode() + ".html")
    details, title, body = rest.partition(b"<h1>")
    if title:
        details = re.sub(rb'<span class="path">.*?</span>', b"", details, count=1)
    return head + start + trail.encode() + details + title + body


def _site_progress(folder, done):
    batch = BatchProgress(folder)
    stopped = (folder / "progress.stopped").exists()
    try:
        batch.read(stopped, guests_only=True)
        if not batch.total:
            if any(folder.glob("run-*.state")):
                raise FileNotFoundError
            return
        job = ""
        for key, entry in batch.entries.items():
            worker = entry["worker"]
            if not re.fullmatch(r"guest-[0-9]{2}", worker):
                continue
            session = key.rsplit("-", 1)[0]
            path = worker_view._safe(folder.parent, f"{session}/{worker}/live.jsonl")
            event = next(worker_view._events(path), {})
            if (event.get("run_id") == session and event.get("worker") == int(worker[6:])
                    and event.get("event") == "worker_start"):
                job = event.get("job_id", "")
            break
        status = "Batch stopped" if stopped else "Batch complete" if done else "Collected so far"
        return batch.render(done or stopped, status, job)
    except FileNotFoundError:
        raise
    except (OSError, ValueError, KeyError, TypeError):
        return


def _directory(root, name):
    if not _local(root, directory=True):
        raise FileNotFoundError
    for part in name.split("/"):
        root /= part
        if not _local(root, directory=True):
            raise FileNotFoundError
    return root


def _logs(name):
    if _GUEST.fullmatch(name):
        return ("boot.log", "qemu.log")
    if _NETWORK.fullmatch(name):
        return _LOGS
    return ()


def validate_repository(name):
    if not name or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9-]*/(?!\.{1,2}$)[a-zA-Z0-9_.-]+", name):
        raise ValueError("Expected a GitHub repository in owner/name form")
    return name


def _history_version(root):
    """Ignore progress writes until the report is published."""
    try:
        if not _local(root, directory=True):
            return
    except OSError:
        return
    for folder in root.glob("run-*"):
        try:
            if re.fullmatch(_RUN, folder.name) and _local(folder, directory=True):
                if (folder.name.startswith("run-global-isolated-") and not (folder / "summary.json").exists()
                        and (folder / "progress.html").is_file() and not (folder / "progress.stopped").exists()):
                    yield (folder.name, "live")
                    continue
                info = (folder / "summary.json").lstat()
                yield (folder.name, folder.lstat().st_mtime_ns, info.st_ino, info.st_size,
                       info.st_mtime_ns, info.st_ctime_ns, info.st_nlink)
        except OSError:
            continue


def make_server(root: Path, port=8765, *, queue=None, key=None, repository=None, bind="127.0.0.1"):
    if not _local(root, directory=True):
        raise ValueError("Expected a local results directory")
    if queue is not None:
        validate_repository(repository)
        if not key or len(key) < 32 or not _local(queue, directory=True):
            raise ValueError("Expected a local queue and a webhook secret of at least 32 bytes")

    history_lock = Lock()
    admin_lock = Lock()
    deployment = queue.parent if queue is not None else None

    def admin_enabled():
        return deployment is not None and (deployment / admin.AUTH).is_file()
    # Trust only scripts from the viewer source, never code read from a report.
    scripts = (run_index.index_script(), worker_view._SCRIPT, html_report._FILTER,
               html_report._WORKER_LINK, live._SCRIPT, live._SCRIPT + live._REFRESH)
    allowed_scripts = " ".join(map(html_report.script_source, scripts))
    # Archived summary and progress scripts, including jobs running during deployment.
    allowed_scripts += (" 'sha256-efC6hzZhNqCrx4tVTuQmG3JqaAF8wDQ0dCAFTiSM7Pg='"
                        " 'sha256-UoRN9DeJC8nAG8SCxx8AqyOZBkjwTVdmswN+Ee5cpWU='"
                        " 'sha256-sQ3cromtwAsmZLu5d4GEG2ISCe1y2SY8ei5+vKLuHTE='"
                        " 'sha256-tJJ0gD1c+wJuwDaEZWaOGCeK+3yEvfrAVvVPnSYNzd4='"
                        " 'sha256-0Hf77iuO+x55h80B1qPpwKBRew5M5saQWrWyM7kkqFw='")

    @lru_cache(maxsize=1)
    def history(version):
        rows = run_index.index_runs(root, guests_only=True)
        if deployment:
            run_index.annotate(rows, deployment / "status", repository)
        content = json.dumps(rows, separators=(",", ":")).encode()
        return content, gzip.compress(content, compresslevel=3)

    class Viewer(BaseHTTPRequestHandler):
        def end_headers(self):
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("X-Frame-Options", "DENY")
            policy = html_report.script_source(admin.SCRIPT) if self.path == "/admin/" else allowed_scripts
            self.send_header("Content-Security-Policy", f"default-src 'none'; script-src {policy}; "
                             "style-src 'unsafe-inline'; connect-src 'self'; img-src 'self'; "
                             "base-uri 'none'; frame-ancestors 'none'; form-action 'none'")
            super().end_headers()

        def _text(self, text, kind="text/html; charset=utf-8", status=200):
            content = text.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            self.wfile.write(content)

        def _settings(self):
            if not admin_enabled():
                return self.send_error(404)
            if (self.headers.get_all("Host") != [f"127.0.0.1:{self.server.server_port}"]
                    or self.headers.get_all("X-Rewind-Admin") != ["1"]
                    or self.headers.get("Sec-Fetch-Site", "same-origin") != "same-origin"):
                return self.send_error(403)
            size = self.headers.get("Content-Length", "")
            if (self.headers.get_content_type() != "application/json" or self.headers.get("Transfer-Encoding")
                    or not re.fullmatch("[0-9]{1,6}", size) or int(size) > 128 * 1024):
                return self.send_error(400)
            try:
                data = json.loads(self.rfile.read(int(size)))
            except (ValueError, RecursionError):
                return self.send_error(400)
            if not admin_lock.acquire(blocking=False):
                return self.send_error(429)
            try:
                status, payload = admin.settings(deployment, repository, data, root)
            except (OSError, ValueError, KeyError, TypeError):
                return self.send_error(503)
            finally:
                admin_lock.release()
            return self._text(json.dumps(payload), "application/json", status)

        def do_POST(self):
            if self.path == "/admin/settings":
                return self._settings()
            if self.path != "/hooks/github" or not key or queue is None:
                return self.send_error(405)
            if self.headers.get_all("Host") != [f"127.0.0.1:{self.server.server_port}"]:
                return self.send_error(403)
            size = self.headers.get("Content-Length", "")
            if (self.headers.get_content_type() != "application/json" or self.headers.get("Transfer-Encoding")
                    or not re.fullmatch("[0-9]{1,8}", size) or int(size) > 25 * 1024 * 1024):
                return self.send_error(400)
            body = self.rfile.read(int(size))
            signature = "sha256=" + hmac.digest(key, body, "sha256").hex()
            if not hmac.compare_digest(signature.encode(), self.headers.get("X-Hub-Signature-256", "").encode()):
                return self.send_error(403)
            try:
                payload = json.loads(body)
                if payload["repository"]["full_name"] != repository:
                    return self.send_error(403)
                if self.headers.get("X-GitHub-Event") == "push" and not payload.get("deleted"):
                    ref, sha = payload["ref"], payload["after"]
                    if not re.fullmatch("[0-9a-f]{40}", sha) or not isinstance(ref, str):
                        return self.send_error(400)
                    if ref.startswith("refs/heads/") and sha != "0" * 40:
                        job = dict(repository=repository, branch=ref[11:], sha=sha,
                                   received=datetime.now(timezone.utc).isoformat())
                        path = queue / (hashlib.sha256(body).hexdigest() + ".json")
                        with tempfile.NamedTemporaryFile(dir=queue, mode="w") as f:
                            json.dump(job, f)
                            f.flush()
                            path.hardlink_to(f.name)
                        self.send_response(202)
                        self.end_headers()
                        return
            except FileExistsError:
                pass  # GitHub redelivery of the same signed payload.
            except (ValueError, TypeError, KeyError, RecursionError):
                return self.send_error(400)
            self.send_response(204)
            self.end_headers()

        def do_GET(self):
            if self.headers.get_all("Host") != [f"127.0.0.1:{self.server.server_port}"]:
                return self.send_error(403)
            path = unquote(self.path.partition("?")[0])
            if self.headers.get("Sec-Fetch-Site") == "cross-site":
                # External links may open public pages, never embeds, API data or settings.
                public = (path in ("/", "/index.html")
                          or path.startswith("/workers") and worker_view.ROUTE.fullmatch(path)
                          or path.endswith(".html") and _REPORT.fullmatch(path.removeprefix("/")))
                if (not public or self.headers.get("Sec-Fetch-Mode") != "navigate"
                        or self.headers.get("Sec-Fetch-Dest") != "document"):
                    return self.send_error(403)
            if self.path == "/admin/" and admin_enabled():
                return self._text(admin.page())
            if path in ("/", "/index.html"):
                return self._text(run_index.index_page(repository=repository, settings=admin_enabled()))
            if path == "/api/runs":
                with history_lock:
                    plain, compressed = history(frozenset(_history_version(root)))
                accepts = self.headers.get("Accept-Encoding", "").lower().split(",")
                use_gzip = any(item.strip() == "gzip" for item in accepts)
                content = compressed if use_gzip else plain
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Vary", "Accept-Encoding")
                if use_gzip:
                    self.send_header("Content-Encoding", "gzip")
                self.send_header("Content-Length", str(len(content)))
                self.end_headers()
                self.wfile.write(content)
                return
            if path == "/api/live":
                import time
                active, members = set(), set()
                for folder in root.glob("run-*"):
                    if not re.fullmatch(_RUN, folder.name) or (folder / "summary.json").exists():
                        continue
                    page = folder / "progress.html"
                    try:
                        if not _local(folder, directory=True) or not _local(page):
                            continue
                        if folder.name.startswith("run-global-"):
                            states = [p for p in folder.glob("run-*.state") if _local(p)]
                            members.update(p.stem for p in states)
                            if states and all((_read_json(p) or {}).get("guest_total") == 0 for p in states):
                                continue
                        if not (folder / "progress.stopped").exists() and time.time() - page.stat().st_mtime < 1800:
                            active.add(folder.name)
                    except (OSError, AttributeError):
                        continue
                return self._text(json.dumps(sorted(active - members)), "application/json")
            if match := re.fullmatch(r"/api/jobs/([0-9a-f]{64})/build\.log", path):
                try:
                    log = worker_view.build_log(queue, repository, match[1])
                    if not log:
                        return self.send_error(404)
                    source = log.open("rb")
                except (OSError, ValueError):
                    return self.send_error(404)
                with source:
                    self.send_response(200)
                    self.send_header("Content-Type", "text/plain; charset=utf-8")
                    self.end_headers()
                    self.wfile.writelines(worker_view.build_lines(source))
                return
            if match := worker_view.ROUTE.fullmatch(path):
                if path.startswith("/workers"):
                    if queue is None:
                        return self.send_error(404)
                    return self._text(worker_view.worker_page(settings=admin_enabled()))
                try:
                    jobs = worker_view.jobs(root, queue, repository, *match.groups())
                except (OSError, ValueError, KeyError, TypeError):
                    return self.send_error(404)
                return self._text(json.dumps(jobs), "application/json")
            try:
                self._report(path.removeprefix("/"))
            except (OSError, TypeError, KeyError, ValueError, AttributeError, IndexError, OverflowError):
                self.send_error(404)

        def _case_source(self, case, folder):
            if not deployment or case.get("test_source"):
                return
            key = case.get("job_id")
            if not key and re.fullmatch(_RUN, case.get("source_run", "")):
                state = _read_json(folder / (case["source_run"] + ".state"))
                key = (state or {}).get("job")
                if not key and folder.name.startswith("run-global-"):
                    jobs = {(s or {}).get("job") for p in folder.glob("run-*.state") if (s := _read_json(p))}
                    jobs.discard(None)
                    if len(jobs) == 1:
                        key = jobs.pop()
            if not isinstance(key, str) or not re.fullmatch("[a-f0-9]{64}", key):
                return
            lookup = worker_view._safe(deployment / "status", key + ".sources.json")
            if lookup:
                node = case.get("nodeid", "").partition("[")[0]
                source = (_read_json(lookup) or {}).get(node)
                if source and html_report._source_link(dict(case, test_source=source), "test_source", "Test entry"):
                    case["test_source"] = source
                    return source

        def _report(self, path):
            parent, _, name = path.rpartition("/")
            directory = path.removesuffix("/")
            if allowed := _logs(directory):
                folder = _directory(root, directory)
                links = []
                for file in allowed:
                    try:
                        if _local(folder / file):
                            links.append(f'<li><a href="/{directory}/{file}">{file}</a></li>')
                    except FileNotFoundError:
                        continue
                meta = dict(started_utc=datetime.now(timezone.utc).isoformat(), run_id=directory)
                return self._text(_page(meta, "Run artifacts", '<a href="/">All runs</a>',
                                        '<h1>Run artifacts</h1><ul>' + "".join(links) + "</ul>", index="/index.html"))
            if not _REPORT.fullmatch(path) and name not in _logs(parent):
                raise FileNotFoundError
            file = _directory(root, parent) / name
            if not _local(file):
                raise FileNotFoundError
            case = None
            if match := re.fullmatch(r"(run-[\w-]+)/(?:case-|evidence-)?(\d{4,})(?:[./-].*)", path):
                case = _read_json(root / match[1] / f"case-{match[2]}.json")
                if case and case.get("target") == "host":
                    raise FileNotFoundError
            extra = self._case_source(case, file.parent) if case and name.startswith("case-") else None
            if extra and name.endswith(".json"):
                return self._text(json.dumps(case), "application/json")
            if name.startswith(("summary.", "part-")) or (name == "progress.html" and not parent.startswith("run-global-")):
                if page := _site_report(file.parent, name):
                    return self._text(page, _TYPES.get(file.suffix, "text/plain; charset=utf-8"))
            if name == "progress.html" and parent.startswith("run-global-"):
                with file.open("rb") as stream:
                    done = b"Global summary" in stream.read(65536) or (file.parent / "summary.html").is_file()
                if page := _site_progress(file.parent, done):
                    return self._text(page)
            with file.open("rb") as source:
                self.send_response(200)
                self.send_header("Content-Type", _TYPES.get(file.suffix, "text/plain; charset=utf-8"))
                self.end_headers()
                if file.suffix == ".html":
                    # Already-running workers keep their original template in memory.
                    # Only adapt the generated header. Leave stored evidence untouched.
                    prefix = source.read(65536)
                    if case and case.get("target") in ("unselected", "router (unresolved)"):
                        # Older batches put unselected guest skips in the host part.
                        head, marker, rest = prefix.partition(b"<h1>")
                        head = re.sub(rb'href="part-\d+\.html', b'href="summary.html', head)
                        head = re.sub(rb'(#after=run-[\w-]+)-part-\d+&amp;', rb'\1&amp;', head)
                        prefix = head + marker + rest
                    if name == "summary.html":
                        prefix = _legacy_batch(file.parent, prefix)
                    old = b"<body><header><strong>ros-vm-tests</strong>"
                    head, marker, rest = prefix.partition(old)
                    if marker and b"<main>" not in head:
                        head = head.replace(b"ros-vm-tests</title>", PRODUCT.encode() + b"</title>", 1)
                        prefix = head + b"<body><header>" + WORDMARK.encode() + rest
                    if extra:
                        label = f"{extra['function']} {extra['path']}#L{extra['line']}"
                        link = html_report._source_link(case, "test_source", label)
                        prefix = prefix.replace(b"</h1>", f'</h1><p class="details">Test entry <code>{link}</code></p>'.encode(), 1)
                    self.wfile.write(_archive_navigation(prefix, case))
                shutil.copyfileobj(source, self.wfile)

        def log_message(self, *args):
            pass  # Keep private report paths out of request logs.

    return ThreadingHTTPServer((bind, port), Viewer)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--container", action="store_true", help="Use the reverse proxy and mounted queue")
    parser.add_argument("--results", type=Path, default=results_dir())
    parser.add_argument("--queue", type=Path)
    parser.add_argument("--key-file", type=Path)
    args = parser.parse_args()
    settings = {}
    if args.container:
        if not args.key_file or not args.queue or os.getuid() == 0 or os.getgid() == 0:
            parser.error("Container mode requires an unprivileged user, --key-file and --queue")
        settings = dict(bind="0.0.0.0", queue=args.queue, key=args.key_file.read_bytes().strip(),
                        repository=os.getenv("VMTEST_REPOSITORY"))
    with make_server(args.results, args.port, **settings) as viewer:
        viewer.serve_forever()
