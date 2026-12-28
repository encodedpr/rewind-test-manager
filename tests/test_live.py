"""Exercise native worker metadata without launching guests."""
import json
import shutil
import subprocess
from contextlib import nullcontext
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest


def test_progress_preserves_visible_suite_when_rows_are_inserted(tmp_path):
    from vmtest.live import LiveProgress

    node = shutil.which("node")
    chrome = shutil.which("chrome") or shutil.which("google-chrome")
    if not node or not chrome or subprocess.run([node, "-e", "require.resolve('playwright')"],
                                               capture_output=True, timeout=10).returncode:
        pytest.skip("Optional layout check requires Node.js, Playwright and Chrome")
    progress = LiveProgress(tmp_path, 100)
    pages = []
    for first in (15, 0):
        for i in range(first, 80):
            progress.entries[i] = dict(node="case", labels=["API", f"suite{i:02}", "case", "API"],
                                       status="passed", worker="guest-01", machine="test", start=1, end=2)
        pages.append(progress.render())
    check = """
const pages=JSON.parse(require('node:fs').readFileSync(0,'utf8'));
const assert=require('node:assert/strict');
(async()=>{
  const browser=await require('playwright').chromium.launch({executablePath:process.argv[1]});
  try {
    const page=await browser.newPage({viewport:{width:390,height:700}});
    await page.route('**/*', r=>r.fulfill({contentType:'text/html',body:pages.shift()}));
    await page.goto('http://rewind.invalid/progress.html');
    await page.getByRole('button',{name:'suite50'}).click();
    const [delta, expanded, overflow]=await page.evaluate(async()=>{
      document.activeElement.scrollIntoView({block:'center'});
      const y=document.activeElement.getBoundingClientRect().top;
      await refresh();
      return [document.activeElement.getBoundingClientRect().top-y,document.activeElement.getAttribute('aria-expanded'),
              document.documentElement.scrollHeight-innerHeight];
    });
    assert.ok(Math.abs(delta)<=1);
    assert.equal(expanded,'true');
    assert.equal(overflow,0);
  } finally {await browser.close()}
})();
"""
    subprocess.run([node, "-e", check, chrome], input=json.dumps(pages).encode(), check=True, timeout=30)


def events(root):
    return [json.loads(line) for line in (root / "live.jsonl").read_text(encoding="utf8").splitlines()]


@pytest.mark.parametrize("job", [None, "a" * 64, "A" * 64, "../invalid"])
def test_dispatch_event_precedes_disk_preparation(tmp_path, monkeypatch, job):
    from vmtest.hv import rostests
    if job is None:
        monkeypatch.delenv("VMTEST_JOB_ID", raising=False)
    else:
        monkeypatch.setenv("VMTEST_JOB_ID", job)
    root = tmp_path / "guest-02"
    image = tmp_path / "native.iso"
    image.write_bytes(b"mock")

    def stop(*args, **kwargs):
        raise InterruptedError("disk preparation")

    monkeypatch.setattr(rostests.subprocess, "run", stop)
    invalid = job and job != "a" * 64
    with pytest.raises(ValueError if invalid else InterruptedError):
        with rostests.boot_tests(image, root, dispatch=True, ui_port=1):
            pytest.fail("unexpected guest launch")
    if job is None or invalid:
        assert not (root / "live.jsonl").exists()
        return
    event, = events(root)
    assert datetime.fromisoformat(event.pop("utc")).utcoffset() == timedelta(0)
    assert event == dict(event="worker_start", job_id=job, run_id=tmp_path.name, worker=2)


@pytest.mark.parametrize("outcome", ["passed", "failed", "skipped"])
def test_live_dispatch_case(tmp_path, monkeypatch, outcome):
    import test_rostests as native
    from vmtest.live import LiveProgress, worker_event
    monkeypatch.setattr(native, "guest_description", lambda cfg: "Test VM")
    monkeypatch.setenv("VMTEST_JOB_ID", "b" * 64)
    monkeypatch.setattr(native, "native_settings", lambda: dict(
        iso="native.iso", max_parallel=1, vboxmanage="", slot_wait_s=1))
    monkeypatch.setattr(native, "running_vms", lambda *a, **kw: 0)
    monkeypatch.setattr(native, "plan", lambda *args: (["a.exe:first", "b.exe:second"], "hash", True))
    root = tmp_path / "guest-01"
    root.mkdir()
    worker_event(root, "worker_start")
    console = root / "boot.log"
    console.write_bytes(b"boot\n")
    stream = SimpleNamespace(root=root)
    monkeypatch.setattr(native, "dispatch_guest", lambda *args: nullcontext((stream, "hash")))
    item = type("Item", (), dict(path="module", obj=SimpleNamespace(rostest="b.exe:second")))()
    row = dict(id=42, nodeid="module::second", private="do not record")
    report = SimpleNamespace(directory=tmp_path, live=LiveProgress(tmp_path, 1), cases={item: row}, receiver_for=lambda _: None,
                             evidence_dir=lambda _: tmp_path)
    manager = SimpleNamespace(get_plugin=lambda _: report)
    request = SimpleNamespace(path=item.path, session=SimpleNamespace(items=[item]),
                              config=SimpleNamespace(pluginmanager=manager))

    def run(*args):
        _, start = events(root)
        assert start["event"] == "case_start" and start["offset"] == 5
        with console.open("ab") as output:
            output.write(b"private console\n")
        if outcome == "failed":
            raise AssertionError("private exception")
        if outcome == "skipped":
            pytest.skip("private reason")

    monkeypatch.setattr(native, "run_case", run)
    fixture = native.rostests_guest.__wrapped__(request)
    task = next(fixture)[item]
    if outcome == "passed":
        task.result()
    else:
        with pytest.raises(AssertionError if outcome == "failed" else pytest.skip.Exception, match="private"):
            task.result()
    with pytest.raises(StopIteration):
        next(fixture)
    assert report.live.entries[42]["status"] == outcome
    _, start, end = events(root)
    assert end.pop("outcome") == outcome
    assert end.pop("offset") == console.stat().st_size and start.pop("offset") == 5
    assert start.pop("event") == "case_start" and end.pop("event") == "case_end"
    assert datetime.fromisoformat(start.pop("utc")) <= datetime.fromisoformat(end.pop("utc"))
    assert start == end == dict(id=42, case_id=4, worker=1, command="b.exe second",
                                nodeid=row["nodeid"], job_id="b" * 64, run_id=tmp_path.name)


def test_live_metadata_rejects_linked_file(tmp_path, monkeypatch):
    from vmtest.live import worker_event
    monkeypatch.setenv("VMTEST_JOB_ID", "a" * 64)
    root = tmp_path / "guest-01"
    root.mkdir()
    outside = tmp_path / "unrelated.jsonl"
    outside.write_text("unchanged")
    (root / "live.jsonl").hardlink_to(outside)
    with pytest.raises(ValueError):
        worker_event(root, "case_start", row=dict(id=1, nodeid="module::test"))
    assert outside.read_text() == "unchanged"


def test_reader_holding_state_does_not_drop_last_update(tmp_path, monkeypatch):
    from pathlib import Path
    from vmtest.live import LiveProgress
    child = tmp_path / "run-1"
    child.mkdir()
    progress = LiveProgress(child, 1, tmp_path)
    replace = Path.replace
    locked = [True]
    def contention(src, dst):
        if locked and dst.suffix == ".state":
            locked.pop()
            raise PermissionError("reader active")
        return replace(src, dst)
    monkeypatch.setattr(Path, "replace", contention)
    progress._publish(done=True)
    assert json.loads((tmp_path / "run-1.state").read_bytes())["done"]
