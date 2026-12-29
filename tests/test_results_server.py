"""Exercise the local results viewer with synthetic reports and no guests."""

import base64
import gzip
import hashlib
import json
import threading
from http.client import HTTPConnection

import pytest

from vmtest.results_server import make_server


@pytest.fixture
def viewer(tmp_path):
    with make_server(tmp_path, 0) as server:
        address, port = server.server_address
        assert address == "127.0.0.1"
        thread = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
        thread.start()

        def request(path, *, host=None, method="GET", encoding=None, fetch=None):
            conn = HTTPConnection(address, port, timeout=3)
            try:
                headers = {} if host is None else {"Host": host}
                if fetch:
                    headers.update(fetch)
                if encoding:
                    headers["Accept-Encoding"] = encoding
                conn.request(method, path, headers=headers)
                response = conn.getresponse()
                assert response.getheader("Access-Control-Allow-Origin") is None
                if response.getheader("Content-Type", "").startswith("text/html"):
                    policy = response.getheader("Content-Security-Policy")
                    scripts = policy.split("script-src ")[1].split(";")[0]
                    assert "'unsafe-inline'" not in scripts
                    assert response.getheader("X-Frame-Options") == "DENY"
                    page = response.read()
                    for block in page.split(b"<script>")[1:]:
                        script = block.split(b"</script>")[0].replace(b"\r\n", b"\n")
                        if script:
                            digest = base64.b64encode(hashlib.sha256(script).digest()).decode()
                            assert f"'sha256-{digest}'" in scripts
                    return response.status, page
                if response.getheader("Content-Encoding") == "gzip":
                    assert response.getheader("Vary") == "Accept-Encoding"
                return response.status, response.read()
            finally:
                conn.close()

        try:
            yield request
        finally:
            server.shutdown()
            thread.join(timeout=3)
            assert not thread.is_alive()


def test_dynamic_index_and_local_origin(viewer, tmp_path):
    assert viewer("/admin/")[0] == 404
    assert viewer("/admin/settings", method="POST")[0] == 404
    for path in ("/", "/index.html"):
        status, page = viewer(path)
        assert status == 200 and b"/api/runs" in page
        assert b"Rewind Test Manager</title>" in page and b"Rewind Test Manager</strong>" in page
        assert b"Private desktops" not in page and b"/api/live" in page
    assert json.loads(viewer("/api/runs")[1]) == []
    run = tmp_path / "run-new"
    run.mkdir()
    (run / "summary.html").touch()
    (run / "summary.json").write_text(json.dumps(dict(
        started_utc="2026-12-27T00:00:00Z", status="passed", duration_s=1,
        cases=[dict(target="reactos", nodeid="test_a.py::test_b", suite="Functions",
                    html="case-0001.html", outcome="passed", duration_s=1)])))
    assert [r["id"] for r in json.loads(viewer("/api/runs?refresh=1")[1])] == ["run-new"]
    for host in ("127.0.0.1", "127.0.0.1:0", "attacker.invalid"):
        assert viewer("/api/runs", host=host)[0] == 403
    assert viewer("/api/runs", method="POST")[0] in (405, 501)


def test_history_reuses_unchanged_results_and_refreshes_on_edit_or_removal(viewer, tmp_path, monkeypatch):
    from vmtest import run_index
    builds = []
    original = run_index.index_runs

    def counted(*args, **kwargs):
        builds.append(1)
        return original(*args, **kwargs)

    monkeypatch.setattr(run_index, "index_runs", counted)
    run = tmp_path / "run-example"
    run.mkdir()
    (run / "summary.html").touch()
    path = run / "summary.json"
    path.write_text(json.dumps(dict(started_utc="2026-12-27T00:00:00Z", status="passed", duration_s=1,
        cases=[dict(target="reactos", nodeid="a.py::test_x", suite="Guest", html="case-0001.html",
                    outcome="passed", duration_s=1)])))
    first = viewer("/api/runs")[1]
    assert json.loads(first)[0]["status"] == "passed"
    assert viewer("/api/runs", encoding="gzip;q=0, identity")[1] == first
    assert len(builds) == 1
    assert gzip.decompress(viewer("/api/runs", encoding="br, gzip, deflate")[1]) == first
    path.write_text(path.read_text().replace("passed", "failed"))
    assert json.loads(viewer("/api/runs")[1])[0]["status"] == "failed"
    path.rename(run / "removed.json")
    assert json.loads(viewer("/api/runs")[1]) == []


def test_history_does_not_wait_for_worker_status(viewer):
    page = viewer("/")[1]
    assert b'class="home" href="index.html"' in page
    assert b"/api/jobs" not in page.split(b"const $=id=>")[0]
    assert b"fetch('/api/jobs'" in page


def test_site_excludes_host_checks_from_saved_reports_and_direct_links(viewer, tmp_path):
    from datetime import datetime, timezone
    from vmtest.report import RunSummary, write_reports

    folder = tmp_path / "run-global-mixed"
    folder.mkdir()
    start = datetime.now(timezone.utc)
    rows = [dict(id=i, module=f"tests/test_{name}.py", suite="Functions", test=f"test_{name}",
                 nodeid=f"tests/test_{name}.py::test_{name}", target=target, outcome=result,
                 duration_s=1, source_run="run-source", source_id=i)
            for i, (name, target, result) in enumerate([
                ("privatecheck", "host", "failed"), ("guestcheck", "reactos", "passed"),
                ("router", "unselected", "skipped")], 1)]
    data = RunSummary.summarize(rows, [], start, 3, 1)
    data["sessions"] = {"run-source": dict(started_utc=start.isoformat(), duration_s=3)}
    write_reports(folder, data)
    original = (folder / "summary.json").read_bytes()
    assert b"privatecheck" in original
    base = "/run-global-mixed/"
    history = json.loads(viewer("/api/runs")[1])
    assert [r["page"] for r in history] == ["part-002.html"]
    for ext in ("html", "md", "json"):
        status, page = viewer(base + "summary." + ext)
        assert status == 200 and b"privatecheck" not in page and b"guestcheck" in page
        assert b"Host checks" not in page and b"part-001.html" not in page
    public = json.loads(viewer(base + "summary.json")[1])
    assert public["totals"] == {"passed": 1, "skipped": 1}
    assert public["status"] == "passed_with_skips" and public["exit_code"] == 0
    assert [r["id"] for r in public["cases"]] == [2, 3]
    assert viewer(base + "case-0002.html")[0] == viewer(base + "part-002.html")[0] == 200
    skipped = viewer(base + "case-0003.html")[1]
    assert b'part-001.html' not in skipped and b'href="summary.html">All tests' in skipped
    for url in ("part-001.html", "case-0001.html", "case-0001.json"):
        assert viewer(base + url)[0] == 404
    assert (folder / "summary.json").read_bytes() == original


def test_archived_pages_gain_navigation_without_rewriting_evidence(viewer, tmp_path):
    from datetime import datetime, timezone
    from vmtest.html_report import WORDMARK
    from vmtest.report import RunSummary, write_reports

    folder = tmp_path / "run-global-archive"
    folder.mkdir()
    row = dict(id=1, module="Networking", suite="Winsock", test="test_bind",
               nodeid="test_socket.py::test_bind", target="reactos", outcome="failed",
               snapshot_kind="lab", duration_s=1, source_run="run-one", source_id=1)
    start = datetime.now(timezone.utc)
    data = RunSummary.summarize([row], [], start, 1, 1)
    data["sessions"] = {"run-one": dict(started_utc=start.isoformat(), duration_s=1)}
    write_reports(folder, data)
    for name in ("summary.html", "part-001.html", "case-0001.html"):
        archive = (f'<style></style><body><header>{WORDMARK}<nav><a href="part-001.html">All tests</a>'
                   '</nav></header><main><h1>bind</h1><pre>case evidence</pre></main>').encode()
        (folder / name).write_bytes(archive)
        status, page = viewer(f"/{folder.name}/{name}")
        assert status == 200 and (folder / name).read_bytes() == archive
        assert b'class="home" href="../index.html"' in page
        assert b'aria-label="Breadcrumb"' in page and b'aria-current="page"' in page
    assert b'part-001.html#module=Networking&amp;suite=Winsock' in page
    assert page.endswith(b'<pre>case evidence</pre></main>')


def test_site_progress_counts_guest_cases_even_when_pytest_drives_them(viewer, tmp_path):
    from vmtest.live import BatchProgress, LiveProgress
    batch, source = tmp_path / "run-global-demo", tmp_path / "run-demo"
    batch.mkdir()
    source.mkdir()
    live = LiveProgress(source, 2, batch, guest_total=1)
    for i, target in enumerate(("reactos", "host"), 1):
        row = dict(id=i, nodeid=f"tests/test_demo.py::test_{target}", target=target,
                   module="tests/test_demo.py", suite="Functions", test=f"test_{target}")
        live.start(row, "host", "Host pytest")
        if i == 1:
            batch_page = BatchProgress(batch)
            batch_page.refresh()
            assert b"0 / 1 finished" in viewer("/run-global-demo/progress.html")[1]
        live.finish(row, "passed")
    BatchProgress(batch).refresh()
    page = viewer("/run-global-demo/progress.html")[1]
    assert b"1 / 1 finished" in page and b"test_reactos" in page and b"test_host" not in page


def test_host_only_session_is_private_even_while_running(viewer, tmp_path):
    from vmtest.live import BatchProgress, LiveProgress
    batch, source = tmp_path / "run-global-private", tmp_path / "run-private"
    batch.mkdir()
    source.mkdir()
    row = dict(id=1, nodeid="test_example.py::test_private", target="host")
    live = LiveProgress(source, 1, batch, guest_total=0)
    live.start(row, "host", "Host pytest")
    BatchProgress(batch).refresh()
    assert json.loads(viewer("/api/live")[1]) == []
    assert viewer("/run-global-private/progress.html")[0] == 404
    (source / "summary.html").write_bytes(b"private")
    (source / "summary.json").write_text(json.dumps(dict(cases=[row])))
    assert viewer("/run-private/summary.html")[0] == viewer("/run-private/summary.json")[0] == 404


def test_preflight_skips_stay_in_reports_but_do_not_create_runs(viewer, tmp_path):
    batch = tmp_path / "run-global-test"
    batch.mkdir()
    meta = dict(started_utc="2026-12-27T00:00:00Z", status="skipped", duration_s=1)
    skip = dict(id=1, target="win7-x86", nodeid="test_win.py::test_setup", suite="Setup",
                html="case-0001.html", outcome="skipped", duration_s=0)
    alone = tmp_path / "run-alone"
    alone.mkdir()
    (alone / "summary.html").touch()
    (alone / "summary.json").write_text(json.dumps(dict(meta, cases=[skip])))
    native = dict(skip, id=2, target="reactos", html="case-0002.html", native={"counted": False})
    runs = [dict(meta, page=f"part-{row['id']:03d}.html", target=row["target"],
                 case_ids=[row["id"]], snapshot_kind="unverified") for row in (skip, native)]
    for run in runs:
        (batch / run["page"]).touch()
    raw = json.dumps(dict(runs=runs, cases=[skip, native], sessions={}))
    (batch / "summary.json").write_text(raw)
    page = (b'<p class="details"><b>Runs in this batch</b><a href="part-001.html">Windows</a> '
            b'<a href="part-002.html">ReactOS</a></p><a href="case-0001.html">Skipped</a>')
    (batch / "summary.html").write_bytes(page)
    assert [r["id"] for r in json.loads(viewer("/api/runs")[1])] == ["run-global-test-part-002"]
    body = viewer("/run-global-test/summary.html")[1]
    assert b"part-001.html" not in body and b"part-002.html" in body and b"case-0001.html" in body
    assert viewer("/run-global-test/part-001.html")[0] == 200
    assert (batch / "summary.html").read_bytes() == page
    assert viewer("/run-global-test/summary.json")[1] == raw.encode()


def test_rewind_titles_and_running_worker_compatibility(viewer, tmp_path):
    from vmtest.html_report import _page
    from vmtest.worker_view import worker_page

    meta = dict(started_utc="2026-12-27T00:00:00Z", run_id="run-test")
    for page in (worker_page(), _page(meta, "Case <1>", "", "")):
        assert "Rewind Test Manager</title>" in page
        assert "Rewind Test Manager</strong>" in page
    root = tmp_path / "run-test"
    root.mkdir()
    legacy = (b"<title>Test status \xc2\xb7 ros-vm-tests</title><style>" + b" " * 12000
              + b"</style></head><body><header><strong>ros-vm-tests</strong></header>"
                b"<main>ros-vm-tests</main>" + b"x" * 70000)
    for name in ("progress.html", "summary.html", "part-001.html", "case-0001.html", "0001-debug.txt"):
        path = root / name
        path.write_bytes(legacy)
        status, body = viewer("/run-test/" + name)
        assert status == 200 and path.read_bytes() == legacy
        if name.endswith(".html"):
            assert b"Rewind Test Manager</title>" in body and b"Rewind Test Manager</strong>" in body
            assert body.endswith(legacy[legacy.index(b"<main>"):])
        else:
            assert body == legacy


def test_batch_tracks_parallel_sessions_with_overlapping_case_numbers(viewer, tmp_path):
    from vmtest.live import LiveProgress, BatchProgress
    root = tmp_path / "run-global-test"
    root.mkdir()
    batch = BatchProgress(root)
    row = dict(id=1, nodeid="tests/test.py::test_native", native=dict(category="assertion_failure",
        counted=True, assertions=dict(passed=40, executed=42)))
    desktop = dict(id=1, nodeid="tests/test.py::test_desktop[<x>]")
    a, b = tmp_path / "run-a", tmp_path / "run-b"
    a.mkdir()
    b.mkdir()
    one, two = LiveProgress(a, 1, root), LiveProgress(b, 1, root)
    one.start(row, "guest-01", "QEMU")
    one.finish(row, "failed")
    one.close()
    two.start(desktop, "desktop-1", "LiveCD", preparing=True)
    batch.refresh()
    assert json.loads(viewer("/api/live")[1]) == ["run-global-test"]
    page = viewer("/run-global-test/progress.html")[1]
    assert b"1 / 2 finished" in page and b"Preparing guest" in page
    assert b"guest-01" in page and b"desktop-1" in page and b"<x>" not in page
    assert b"40/42 (95.24%)" in page and b"../run-a/case-0001.html" in page
    assert b"../run-b/case-0001.html" not in page
    assert viewer("/run-global-test/run-a.state")[0] == 404
    two.finish(desktop, "passed")
    two.close()
    batch.refresh(done=True)
    page = viewer("/run-global-test/progress.html")[1]
    assert b"2 / 2 finished" in page and b"../run-b/case-0001.html" in page
    assert b"Global summary" in page and b"location.reload" not in page


def test_pinned_batch_with_legacy_worker_and_group_results(viewer, tmp_path, monkeypatch):
    from vmtest.live import BatchProgress, LiveProgress, worker_event
    root, session = tmp_path / "run-global-now", tmp_path / "run-native"
    root.mkdir()
    guest = session / "guest-02"
    guest.mkdir(parents=True)
    job = "c" * 64
    monkeypatch.setenv("VMTEST_JOB_ID", job)
    worker_event(guest, "worker_start")
    live = LiveProgress(session, 3, root)
    for i, name in enumerate(("atom", "file", "input"), 1):
        row = dict(id=i, nodeid=f"tests/test_rostests.py::TestKernel32Wine::test_{name}",
                   native=dict(category="passed", counted=True, assertions=dict(passed=i, executed=2)))
        live.start(row, "guest-02", "QEMU")
        if i < 3:
            live.finish(row, "failed" if i == 1 else "passed")
    batch = BatchProgress(root)
    monkeypatch.delenv("VMTEST_JOB_ID")  # Only the child pytest process gets the job ID.
    batch.refresh()
    path = root / "progress.html"
    for legacy in (False, True):
        if legacy:
            state = root / "run-native.state"
            data = json.loads(state.read_text())
            data.pop("job")
            state.write_text(json.dumps(data))
            path.write_bytes(b"<body><header><strong>ros-vm-tests</strong></header>")
        original = path.read_bytes()
        page = viewer("/run-global-now/progress.html")[1].decode()
        assert path.read_bytes() == original
        assert 'position:sticky' in page and 'id="active"' in page
        assert page.index('>input</a>') < page.index('>winetests <small>Wine tests</small>') < page.index('>kernel32_winetest</button>')
        assert f'href="/workers/{job}/guest-02/3"' in page
        assert page.count("3/4 (75%)") >= 2 and "2 / 3 finished" in page
        assert "sessionStorage" in page and 'aria-expanded="false"' in page
    (root / "summary.html").touch()
    final = viewer("/run-global-now/progress.html")[1]
    assert b"Global summary" in final and b"location.reload" not in final


def test_stopped_batch_leaves_no_dead_summary_link(viewer, tmp_path):
    from vmtest.live import BatchProgress
    root = tmp_path / "run-global-interrupted"
    root.mkdir()
    batch = BatchProgress(root)
    batch.refresh(stopped=True)
    assert json.loads(viewer("/api/live")[1]) == []
    page = viewer("/run-global-interrupted/progress.html")[1]
    assert b"Stopped" in page and b"summary.html" not in page and b"location.reload" not in page


def test_live_worker_to_final_case(viewer, tmp_path):
    from vmtest.live import LiveProgress
    root = tmp_path / "run-worker"
    root.mkdir()
    live = LiveProgress(root, 2)
    row = dict(id=1, nodeid="tests/test.py::test_one[<x>]")
    live.start(row, "guest-03", "QEMU · 1 vCPU", preparing=True)
    assert b"Preparing guest" in viewer("/run-worker/progress.html")[1]
    live.running(row)
    assert json.loads(viewer("/api/live")[1]) == ["run-worker"]
    status, page = viewer("/run-worker/progress.html")
    assert status == 200 and b"guest-03" in page and b"QEMU" in page
    assert b"#test-1" in page and b"Running" in page and b"<x>" not in page
    live.finish(row, "failed")
    assert b"failed" in viewer("/run-worker/progress.html")[1]
    (root / "summary.json").write_text("{}")
    live.close()
    assert json.loads(viewer("/api/live")[1]) == []
    assert b"case-0001.html" in viewer("/run-worker/progress.html")[1]
    assert viewer("/run-worker/progress.tmp")[0] == 404


def test_report_links_and_private_artifacts(viewer, tmp_path):
    guest = "run-one/evidence-0001/guest"
    network = "20261227-024702-96yks4rs-router"
    public = ["run-one/summary.html", "run-one/summary.json", "run-one/summary.md",
              "run-one/case-0001.html", "run-one/case-0001.json", "run-one/0001-debug.txt",
              "run-one/evidence-0001/native/stdout.log", "run-one/evidence-0001/001-step.png",
              "run-one/guest-01/boot.log", "run-one/guest/boot.log", "run-one/desktop/guest/boot.log",
              f"{guest}/boot.log", f"{network}/probe.txt"]
    private = ["_archive/run-one/summary.html", "run-one/credentials.txt", "run-one/secret.json",
               "run-one/guest-01/qemu.log", "run-one/guest-01/frames.bin", "run-one/guest-01/scratch.qcow2",
               f"{guest}/media.json", f"{guest}/scratch.qcow2", f"{network}/media.json",
               f"{network}/probe.iso", f"{network}/core.exe", f"{network}/lan.pcap"]
    for name in public + private:
        file = tmp_path / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(b"sample")
        status, data = viewer("/" + name)
        if name in public:
            assert (status, data) == (200, b"sample")
        else:
            assert status == 404
    for path in (guest, network + "/"):
        status, body = viewer("/" + path)
        assert status == 200 and b"media.json" not in body and b".iso" not in body
        assert b"Rewind Test Manager</title>" in body
    for path in ("/run-one/", "/run-one/%2e%2e/run-one/summary.html",
                 "/run-one%5Csummary.html", "/run-one/summary.html%3Aprivate"):
        assert viewer(path)[0] == 404
    (tmp_path / "run-one/workers.json").hardlink_to(tmp_path / "run-one/secret.json")
    assert viewer("/run-one/workers.json")[0] == 404


def test_external_navigation_to_public_html(viewer, tmp_path):
    folder = tmp_path / "run-sample"
    folder.mkdir()
    (folder / "case-0001.html").write_text("<p>Result</p>")
    navigation = {"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "navigate", "Sec-Fetch-Dest": "document"}
    for path in ("/", "/index.html?view=runs", "/run-sample/case-0001.html"):
        assert viewer(path, fetch=navigation)[0] == 200
    for path in ("/admin/", "/api/runs", "/api/jobs", "/run-sample/summary.json"):
        assert viewer(path, fetch=navigation)[0] == 403
    for field, value in (("Sec-Fetch-Mode", "cors"), ("Sec-Fetch-Dest", "iframe")):
        assert viewer("/", fetch={**navigation, field: value})[0] == 403
    assert viewer("/", host="other.invalid", fetch=navigation)[0] == 403


def test_history_one_job_from_live_sessions_through_merge(viewer, tmp_path):
    job, sha = "a" * 64, "1" * 40
    folder = tmp_path / "run-global-isolated-abcdefgh"
    folder.mkdir()
    (folder / "progress.html").touch()
    stage = tmp_path / "isolated-abcdefgh"
    stage.mkdir()
    (stage / "stage.json").write_text(json.dumps(dict(reactos_commit=sha)))
    meta = dict(started_utc="2026-12-27T00:00:00Z", duration_s=12, status="passed", reactos_commits=[sha])
    cases, sessions, parts = [], [], []
    for i, (module, target) in enumerate([("wine", "reactos"), ("Apps", "reactos"), ("unit", "host")], 1):
        name = f"run-worker-{i}"
        entry = dict(target=target, worker="pytest", status="passed", start=1798329600, end=1798329601,
                     node=f"test_{i}.py::test_a", labels=[module, "suite", "test_a", "unit"])
        state = dict(job=job, done=True, total=1, guest_total=int(target != "host"), entries={"1": entry})
        (folder / (name + ".state")).write_text(json.dumps(state))
        row = dict(id=i, job_id=job, target=target, nodeid=entry["node"], outcome="passed", module=module,
                   suite="suite", test="test_a", duration_s=1, html=f"case-{i:04}.html")
        cases.append(row)
        sessions.append(name)
        path = tmp_path / name
        path.mkdir()
        (path / "summary.html").touch()
        (path / "summary.json").write_text(json.dumps(dict(meta, cases=[row])))
        page = f"part-{i:03}.html"
        (folder / page).touch()
        parts.append(dict(meta, target=target, case_ids=[i], page=page))

    def single_row():
        rows = json.loads(viewer("/api/runs")[1])
        assert len(rows) == 1
        run = rows[0]
        assert run["job"] == job and run["revision"] == sha and run["folder"] == folder.name
        assert sorted(c["module"] for c in run["cases"]) == ["Apps", "wine"]
        return run

    live = single_row()
    assert live["page"] == "progress.html" and live["status"] == "running"
    (folder / "summary.html").touch()
    (folder / "summary.json").write_text(json.dumps(dict(meta, runs=parts, sessions=sessions, cases=cases)))
    done = single_row()
    assert done["page"] == "summary.html" and done["id"] == live["id"] and done["time"] == 12
    assert [c["page"] for c in done["cases"]] == ["case-0001.html", "case-0002.html"]
