import json
import secrets
import threading
from http.client import HTTPConnection

from vmtest.results_server import make_server


def test_worker_progress_and_partial_console(tmp_path):
    queue = tmp_path / "queue"
    queue.mkdir()
    status = tmp_path / "status"
    status.mkdir()
    job = "a" * 64
    (queue / (job + ".json")).write_text(json.dumps(dict(
        repository="example/test", sha="b"*40, branch="feature/build", received="2026-01-01T00:00:00Z")))
    with make_server(tmp_path, 0, queue=queue, repository="example/test", key=secrets.token_bytes(32)) as server:
        threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True).start()

        def get(path, code=200):
            client = HTTPConnection(*server.server_address, timeout=3)
            try:
                client.request("GET", path)
                response = client.getresponse()
                assert response.status == code
                return response.read()
            finally:
                client.close()

        try:
            assert b"Workers" in get("/workers")
            assert json.loads(get("/api/jobs"))[0]["id"] == job
            url = "/api/jobs/" + job
            assert json.loads(get(url))["workers"] == []
            build = status / (job + ".build.log")
            get(url + "/build.log", 404)
            build.write_text("Compiling foo.c\nAuthorization: Bearer private-value\n<script>bad()</script>\n"
                             "-----BEGIN PRIVATE KEY-----\nprivate-value\n-----END PRIVATE KEY-----\n"
                             "Cookie: session=private-value\nBuild complete\n")
            get("/api/jobs/" + "f"*64 + "/build.log", 404)
            get(url + "/../build.log", 404)
            raw = get(url + "/build.log")
            assert b"Compiling foo.c" in raw and b"private-value" not in raw
            assert b"Build complete" in raw
            (tmp_path / "linked").hardlink_to(build)
            get(url + "/build.log", 404)
            (tmp_path / "linked").unlink()
            assert b"Build log" in get("/workers/" + job)
            run = tmp_path / "run-example"
            guest = run / "guest-01"
            guest.mkdir(parents=True)
            (run / "workers.json").write_text(json.dumps(dict(arch="amd64", max_parallel=4, workers=3,
                cpu="qemu64", memory_mb=1536, cpus=2, accel="tcg", scratch_mib=512, snapshot_policy="golden",
                baseline_reused=True, secret="never share")))
            event = dict(job_id=job, worker=1, run_id=run.name, event="case_start",
                         id=33, utc="2026-01-01T00:00:01Z", offset=8,
                         nodeid="tests/test_rostests.py::Test_example::test_version", command="example.exe version")
            log = guest / "live.jsonl"
            log.write_text(json.dumps(event) + "\n{")
            (guest / "boot.log").write_bytes(b"previoushello")
            path = url + "/guest-01/33"
            data = json.loads(get(path))
            assert data["job"]["vm"]["max_parallel"] == 4
            assert data["job"]["vm"]["workers"] == 3
            assert data["job"]["vm"]["arch"] == "amd64"
            assert data["job"]["vm"]["baseline_reused"] is True
            assert data["job"]["vm"]["snapshot_policy"] == "golden"
            assert "never share" not in str(data)
            assert json.loads(get("/api/jobs"))[0]["vm"]["memory_mb"] == 1536
            assert b"Max workers" in get("/workers")
            assert data["console"]["serial"] == "hello"
            assert not data.get("session_log")
            assert data["outcome"] == "Running" and not data["report"]
            event['case_id'] = 66
            log.write_text(json.dumps(event) + "\n")
            (guest / "boot.log").write_bytes(b"previouslist\nVMTEST-BEGIN 66\nhello\nVMTEST-END 66\nother")
            assert json.loads(get(path))["console"]["serial"] == "hello\n"
            (status / (job + ".txt")).write_text("Testing")
            (status / (job + ".jsonl")).write_text(json.dumps(dict(stage="Testing", utc=event["utc"]))+"\n")
            assert json.loads(get("/api/jobs"))[0]["live"][0]["id"] == 33
            assert b"Live" in get("/")
            assert b"Console" in get("/workers/" + job + "/guest-01/33")
            native = run / "evidence-0033/native"
            native.mkdir(parents=True)
            (native / "stdout.log").write_bytes(b"<script>test</script>")
            (guest / "boot.log").write_bytes(b"previoushelloNEXT CASE")
            log.write_text(json.dumps(event)+"\n"+json.dumps(dict(event,event="case_end",offset=13,
                           outcome="passed",utc="2026-01-01T00:00:05Z"))+"\n")
            (run / "case-0033.html").touch()
            data = json.loads(get(path))
            assert data["console"] == {"serial": "hello", "stdout": "<script>test</script>", "stderr": ""}
            assert data["outcome"] == "passed" and data["report"] == "/run-example/case-0033.html"
            (native.parent / "com1-case.log").write_bytes(b"saved exact test")
            saved = json.loads(get(path))
            assert saved["console"]["serial"] == "saved exact test"
            assert get(saved["session_log"]) == b"saved exact test"
            assert not json.loads(get("/api/jobs"))[0]["live"]
            (native / "stderr.log").hardlink_to(log)
            assert json.loads(get(url))["workers"] == []
            get(url + "/guest-01/34", 404)
            get(url + "/guest-01/../../password", 404)
        finally:
            server.shutdown()

def test_live_serial_stops_at_next_case_even_if_worker_lost_end_event(tmp_path):
    from vmtest.worker_view import _workers
    guest = tmp_path / "run-live/guest-01"
    guest.mkdir(parents=True)
    for boot in (b"", b"boot\n"):
        old = boot + b"VMTEST-BEGIN 2\nprevious\nVMTEST-END 2\n"
        current = old + b"VMTEST-BEGIN 4\nselected\n"
        (guest / "boot.log").write_bytes(current + b"VMTEST-BEGIN 6\nlater\n")
        base = dict(job_id="j", run_id="run-live", worker=1, utc="now")
        events = [dict(base, event="worker_start")]
        for i, pos in enumerate([len(boot), len(old), len(current)], 1):
            events.append(dict(base, event="case_start", id=i, case_id=i*2, offset=pos, command="demo"))
        (guest / "live.jsonl").write_text("".join(json.dumps(e)+"\n" for e in events))
        result, = _workers(tmp_path, "j", "guest-01", "2")
        assert result["console"]["serial"].encode() == boot + b"selected\n"


def test_manual_batch_visible_without_signed_push(tmp_path):
    from vmtest.worker_view import jobs
    queue = tmp_path / 'queue'
    queue.mkdir()
    manual = tmp_path / 'status/manual'
    manual.mkdir(parents=True)
    job = 'e'*64
    (manual/(job+'.json')).write_text(json.dumps(dict(
        repository='team/os', received='2026-12-27T04:00:00Z', branch='Manual', sha='b'*40)))
    assert jobs(tmp_path, queue, 'team/os', job)['branch'] == 'Manual'
    assert not list(queue.iterdir())


def test_job_wall_queue_and_parallel_work_exclude_reused_builds(tmp_path):
    from vmtest.worker_view import jobs, build_log
    queue = tmp_path / "queue"
    queue.mkdir()
    status = tmp_path / "status"
    manual = status / "manual"
    manual.mkdir(parents=True)
    sha = "c" * 40
    def at(minute):
        return f"2026-12-27T04:{minute:02d}:00Z"
    for folder, key in [(queue, "a"*64), (manual, "b"*64)]:
        (folder / (key + ".json")).write_text(json.dumps(dict(repository="org/os", sha=sha,
            branch="test", received=at(14))))
        events = [("Testing", 20), ("Finished", 25)]
        if folder == queue:
            events.insert(0, ("Building i386", 15))
        else:
            (status / (key + ".build.json")).write_text(json.dumps(dict(sha=sha, attempts=[
                dict(started=at(0), ended=at(1), outcome="failed"),
                dict(started=at(6), ended=at(10), outcome="packed")])))
        (status / (key + ".build.log")).write_text("compiler output")
        (status / (key + ".txt")).write_text("Finished")
        (status / (key + ".jsonl")).write_text("".join(
            json.dumps(dict(stage=stage, utc=at(t)))+"\n" for stage, t in events))
        batch = tmp_path / ("run-global-isolated-" + key[:8])
        batch.mkdir()
        state = batch / "run-worker.state"
        state.write_text(json.dumps(dict(job=key, entries={
            "1": dict(target="reactos", start=10, end=230),
            "2": dict(target="reactos", start=10, end=260),
            "3": dict(target="host", start=15, end=300),
            "4": dict(target="reactos", start=42)})))
        live = jobs(tmp_path, queue, "org/os", key)
        assert live["guest_s"] == 470
        (batch / "summary.json").write_text(json.dumps(dict(cases=[
            dict(job_id=key, target=target, duration_s=10, worker_duration_s=duration, outcome="passed")
            for target, duration in [("reactos", 220), ("reactos", 250), ("host", 900)]])))
        result = jobs(tmp_path, queue, "org/os", key)
        assert result["build"]["duration_s"] == 300
        assert result["build"]["reused"] == (folder == manual)
        assert result["build"]["log"] == f"/api/jobs/{key}/build.log"
        assert build_log(queue, "org/os", key).read_text() == "compiler output"
        assert build_log(queue, "other/os", key) is None
        assert result["elapsed_s"] == (300 if folder == manual else 600)
        assert result["queue_s"] == (360 if folder == manual else 60)
        assert result["guest_s"] == 470
        assert result["work_s"] == (470 if folder == manual else 770)
    (status / (key + ".build.json")).write_text(json.dumps(dict(sha="d"*40, attempts=[])))
    assert "build" not in jobs(tmp_path, queue, "org/os", key)
    assert build_log(queue, "org/os", key) is None
