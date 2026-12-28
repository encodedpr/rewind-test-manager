"""Append dispatch metadata beside each worker's original console."""
from collections import Counter
import json
import os
import re
from datetime import datetime, timezone

from html import escape
from threading import Lock
import time
import warnings

from .html_report import _page, check_rate, case_name, report_group, test_kind, _module, _suite
from .history import _local


def worker_event(root, event, *, row=None, case_id=None, command=None, outcome=None):
    job = os.getenv("VMTEST_JOB_ID")
    if not job:
        return
    if not re.fullmatch("[a-f0-9]{64}", job):
        raise ValueError("Expected a lowercase hexadecimal VMTEST_JOB_ID of length 64")
    if not re.fullmatch(r"guest-[0-9]{2,}", root.name) or not _local(root, directory=True):
        raise ValueError("Expected a native worker directory")
    path = root / "live.jsonl"
    if event != "worker_start" and not _local(path):
        raise ValueError("Expected a private worker event file")
    record = dict(job_id=job, run_id=root.parent.name, worker=int(root.name[6:]),
                  event=event, utc=datetime.now(timezone.utc).isoformat())
    if row is not None:
        console = root / "boot.log"
        record.update(id=row["id"], case_id=case_id, command=command, nodeid=row["nodeid"],
                      offset=console.stat().st_size if console.exists() else 0)
        if outcome:
            record["outcome"] = outcome
    # Each worker owns its new directory and executes one case at a time.
    with path.open("x" if event == "worker_start" else "a", encoding="utf8") as output:
        output.write(json.dumps(record, separators=(",", ":")) + "\n")


def case_debug(data, case_id, *, partial=False):
    begin = re.search(rb"(?m)^VMTEST-BEGIN %d\r*\n" % case_id, data)
    if not begin:
        return None
    rest = data[begin.end():]
    # The debugger prompt can run directly into the next dispatch marker.
    boundary = re.search(rb"VMTEST-(BEGIN|END) (\d+)\r*\n", rest)
    if boundary and boundary[1] == b"END" and boundary[2] == str(case_id).encode():
        return rest[:boundary.start()]
    if partial:
        return rest[:boundary.start()] if boundary else rest


def write_case_debug(evidence, boot, debug, row=None):
    """Save one boot prefix plus this case only. Offsets are bytes, including CRLF."""
    path = evidence / "com1-case.log"
    tmp = path.with_suffix(".tmp")
    with tmp.open("xb") as output:
        output.write(boot)
        output.write(debug)
    tmp.replace(path)
    if row is not None:
        row.setdefault("during_test", {})["serial"] = [len(boot), len(boot) + len(debug)]


def guest_description(cfg):
    return f"QEMU · {cfg['cpu']} · {cfg['accel']} · {cfg['cpus']} vCPU · {cfg['memory_mb']} MiB · No NIC"


def _labels(row):
    if "module" not in row:
        parts = row["nodeid"].split("::")
        row = dict(nodeid=row["nodeid"], module=parts[0], suite=parts[1] if len(parts) > 2 else "Functions",
                   test=parts[-1])
    module, suite = report_group(row)
    return _module(module), _suite(suite), case_name(row), test_kind(row)


_STYLE = r"""
@media screen{
 body,main{display:flex;flex-direction:column}
 body{height:100vh;height:100dvh}
 main{flex:1;min-height:0}
 body>header,main,footer{margin-block:0}
 footer{padding:5px 0}
 nav.trail{margin-top:4px}
 .matrix{flex:1;min-height:0;overflow:auto;overflow-anchor:none;scroll-padding-top:32px}
 #workers{max-height:36vh;max-height:36dvh;overflow:auto}
}
main{font-size:13px}
#active{border-bottom:2px solid #33564b}
#active h1{font-size:19px;letter-spacing:-.02em;margin-right:auto}
#active .head{margin:9px 0;gap:6px 14px;font-weight:600}
progress{width:100%;height:5px;display:block;accent-color:#197553;margin-bottom:5px;border:none}
progress::-webkit-progress-bar{background:#e2e7e3}
progress::-webkit-progress-value{background:#197553}
.running{display:grid;grid-template-columns:78px minmax(0,1fr) auto 70px;gap:8px;padding:4px 6px;border-top:1px solid #ebeeea;align-items:baseline}
.running a,td.name a{color:#155986;text-decoration:underline;text-decoration-color:#b6ccd9}
.running code{overflow-wrap:anywhere}
.running b{color:#185746}
#workers{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,510px),1fr));column-gap:18px}
.matrix thead{display:table-header-group}
.matrix tr:not([hidden]){display:table-row}
.matrix th,.matrix td{white-space:nowrap;padding:4px 9px;border-bottom:1px solid #e4e6e1}
.matrix th{position:sticky;top:0}
.matrix td.name{font-size:13px;width:auto;padding-left:34px}
.matrix .module td{background:#dce5df;font-weight:700}
.matrix .module td:first-child{width:auto;background:#dce5df}
.matrix button{background:none;padding:0 6px;border:0;min-height:20px;font:13px var(--mono)}
.matrix button:before{display:inline-block;width:17px;content:"\25b8";color:#57675d}
.matrix button[aria-expanded=true]:before{content:"\25be"}
.matrix tbody:has([aria-expanded=false]) tr.case{display:none}
.matrix .case{background:#f7f9f7}
.matrix .case:target,.matrix tr:hover{background:#eff4ec}
.matrix th:first-child,.matrix td:first-child{position:sticky;left:0;background:inherit}
.matrix tr{background:white}
.matrix th:first-child{background:var(--wash);z-index:2;min-width:min(44vw,220px)}
.matrix td:first-child{width:auto;max-width:50vw;white-space:normal;overflow-wrap:anywhere}
.matrix th:not(:first-child),.matrix td:not(:first-child){text-align:right}
.matrix tr:not(.case) td:not(:first-child),.num{font-family:var(--mono)}
.matrix small{font:12px 'Segoe UI',sans-serif}
@media(max-width:600px){.running{grid-template-columns:62px minmax(0,1fr) auto;gap:4px;font-size:12px}
.running b{display:none}.running code span{display:block}.matrix th,.matrix td{padding:4px 6px}
.matrix td.name{padding-left:15px}header time{display:none}}
@media screen and (max-height:520px){
 header{min-height:0;padding:0}header time,footer{display:none}
 #active .head{margin:3px 0}#workers{max-height:22dvh}
}
"""

_SCRIPT = """
const key='suites:'+location.pathname;
const matrix=document.querySelector('.matrix');
// New suites can sort above the reader. Keep a visible row at the same screen position.
function position(){
  const box=matrix.getBoundingClientRect();
  const row=matrix.scrollTop ? document.elementFromPoint(box.left+12,box.top+box.height/2)?.closest('tbody tr') : null;
  return {id:row?.id,group:row?.querySelector('button')?.value,y:row?.getBoundingClientRect().top,
          top:matrix.scrollTop,left:matrix.scrollLeft,workers:document.getElementById('workers').scrollTop};
}
function restore(pos){
  const row=pos.id?document.getElementById(pos.id):
    pos.group&&[...matrix.querySelectorAll('button')].find(b=>b.value===pos.group)?.closest('tr');
  matrix.scrollLeft=pos.left;
  matrix.scrollTop=row?.offsetHeight?matrix.scrollTop+row.getBoundingClientRect().top-pos.y:pos.top;
  document.getElementById('workers').scrollTop=pos.workers;
}
let open=new Set();
try{open=new Set(JSON.parse(sessionStorage.getItem(key)||'[]'))}catch{}
function expand(follow=true){
  let module;
  for(const b of document.querySelectorAll('.matrix [aria-expanded]')){
    const body=b.closest('tbody');
    if(b.closest('.module'))module=b;
    else if(follow&&body.querySelector(':target')){
      open.add(b.value);
      open.delete(module.value);
      module.setAttribute('aria-expanded','true');
    }
    if(b!==module)body.hidden=open.has(module.value);
    b.setAttribute('aria-expanded',String(b===module?!open.has(b.value):open.has(b.value)));
  }
}
expand();
if(location.protocol==='file:'){
  try{
    const saved=sessionStorage.getItem('scroll:'+key);
    sessionStorage.removeItem('scroll:'+key);
    if(saved)restore(JSON.parse(saved));
  }catch{}
}
addEventListener('hashchange',()=>expand());
document.addEventListener('click',e=>{
  const b=e.target.closest('button[aria-expanded]');
  if(!b)return;
  if(open.has(b.value))open.delete(b.value);else open.add(b.value);
  expand(false);
  try{sessionStorage.setItem(key,JSON.stringify([...open]))}catch{}
});
"""

_REFRESH = """
function tick(){
  for(const c of document.querySelectorAll('[data-start]')){
    c.textContent=Math.max(0,Date.now()/1000-Number(c.dataset.start)).toFixed(1);
  }
}
tick();
const timer=setInterval(tick,1000);
async function refresh(){
  if(location.protocol==='file:'){
    try{sessionStorage.setItem('scroll:'+key,JSON.stringify(position()))}catch{}
    return location.reload();
  }
  try{
    const response=await fetch(location.pathname,{cache:'no-store'});
    if(!response.ok)throw Error();
    const doc=new DOMParser().parseFromString(await response.text(),'text/html');
    if(!doc.querySelector('#workers')||!doc.querySelector('.matrix table'))throw Error();
    const pos=position();
    const focus=document.activeElement;
    for(const selector of ['header time','header nav','#active','.matrix table','main>small']){
      const next=doc.querySelector(selector);
      if(next)document.querySelector(selector)?.replaceWith(next);
    }
    expand(false);
    tick();
    restore(pos);
    if(!focus.isConnected&&focus.matches('button,a')){
      const next=[...document.querySelectorAll('button,a')].find(b=>focus.href?b.href===focus.href:b.value===focus.value);
      if(next)next.focus({preventScroll:true});
    }
    if(!document.querySelector('progress')){
      clearInterval(timer);
      return;
    }
  }catch{document.querySelector('header nav').textContent='Update failed · retrying'}
  setTimeout(refresh,4000);
}
setTimeout(refresh,4000);
"""


def _totals(rows):
    counts = Counter(e["status"] for e in rows if "end" in e)
    passed = total = 0
    for e in rows:
        if rate := re.search(r"([\d,]+)/([\d,]+) \(", e.get("checks", "")):
            passed += int(rate[1].replace(",", ""))
            total += int(rate[2].replace(",", ""))
    rate = check_rate(dict(passed=passed, executed=total))
    seconds = sum(e["end"] - e["start"] for e in rows if "end" in e)
    return (f'<td>{sum(counts.values())}</td><td class="pass">{counts["passed"]}</td>'
            f'<td class="fail">{counts["failed"]}</td><td class="skip">{counts["skipped"]}</td>'
            f'<td>{escape(rate) if rate else "—"}</td><td>{seconds:,.1f} s</td>')


def _publish_file(tmp, path):
    # Windows can deny replacement while the viewer has the previous file open.
    for delay in (0.01, 0.03, 0.1):
        try:
            return tmp.replace(path)
        except PermissionError:
            time.sleep(delay)
    return tmp.replace(path)


class LiveProgress:
    def __init__(self, root, total, batch=None, *, guest_total=None):
        self.root, self.total = root, total
        self.guest_total = guest_total
        self.batch = batch
        self.lock = Lock()
        self.entries = {}

    def start(self, row, worker, machine, *, preparing=False):
        with self.lock:
            self.entries[row["id"]] = dict(node=row["nodeid"], target=row.get("target"), labels=_labels(row), worker=worker, machine=machine,
                                           start=time.time(), status="Preparing guest" if preparing else "Running")
            self._publish()

    def running(self, row):
        with self.lock:
            self.entries[row["id"]]["status"] = "Running"
            self._publish()

    def finish(self, row, outcome):
        with self.lock:
            entry = self.entries.get(row["id"])
            if entry:
                entry.update(status=outcome, end=time.time())
                native = row.get("native") or {}
                if native.get("counted") and (rate := check_rate(native.get("assertions"))):
                    prefix = "Final summary" if native["category"] == "earlier_failure" else "Checks passed"
                    entry["checks"] = f"{prefix} {rate}"
                self._publish()

    def close(self):
        with self.lock:
            if self.entries:
                self._publish(done=True)

    def render(self, done=False, batch_status="", job=""):
        now = time.time()
        job = job or os.getenv("VMTEST_JOB_ID", "")
        counts = Counter(e["status"] for e in self.entries.values() if "end" in e)
        finished = sum(counts.values())
        heading = f"{finished} / {self.total} finished" if self.total else "Collecting tests"
        header = f'<div id="active"><div class="head"><h1>{heading}</h1>'
        colors = {"passed": "pass", "failed": "fail", "skipped": "skip"}
        for status in (*colors, *sorted(counts.keys() - colors.keys())):
            header += f'<span class="{colors.get(status, "")}">{counts[status]} {escape(status)}</span>'
        header += '</div>'
        if not done:
            header += f'<progress aria-label="Tests finished" value="{finished}" max="{self.total or 1}"></progress>'
        groups, active = {}, []
        for key, data in self.entries.items():
            entry = data.copy()
            labels = entry.get("labels")
            if not labels or len(labels) != 4:
                labels = _labels(dict(nodeid=entry["node"]))
            module, suite, test, kind = labels
            groups.setdefault((module, kind), {}).setdefault(suite, []).append(entry)
            worker = entry["worker"]
            number = int(str(key).rsplit("-", 1)[-1])
            href = entry.get("result") if batch_status else (f"case-{number:04d}.html" if done else None)
            worker_job = entry.get("job") or job
            if not href and re.fullmatch("[a-f0-9]{64}", worker_job) and re.fullmatch(r"guest-[0-9]{2}", worker):
                href = f"/workers/{worker_job}/{worker}/{number}"
            title = escape(entry["node"] + " · " + entry["machine"])
            label = escape(test)
            if href:
                label = f'<a href="{escape(href)}">{label}</a>'
            state = escape(entry["status"])
            seconds = f'{entry["end"] - entry["start"]:.1f} s' if "end" in entry else "—"
            if "end" not in entry and not done:
                start = float(entry["start"])
                link = label if href else f'<a href="#test-{key}">{label}</a>'
                active.append((worker, f'<div class="running" title="{title}"><span>{escape(worker)}</span>'
                               f'<code><span>{escape(suite)} / </span>{link}</code><b>{state}</b>'
                               f'<span class="num"><span data-start="{start}">{now-start:.1f}</span> s</span></div>'))
            checks = escape(entry.get("checks", "—").removeprefix("Checks passed "))
            entry["row"] = (f'<tr class="case" id="test-{key}"><td class="name" title="{title}">{label}</td>'
                            f'<td colspan="2">{escape(worker)}</td><td colspan="2" class="{colors.get(state, "")}">{state}</td>'
                            f'<td class="num">{checks}</td><td class="num">{seconds}</td></tr>')
        header += '<div id="workers">' + "".join(row for _, row in sorted(active)) + "</div></div>"
        table = ['<div class="matrix" role="region" aria-label="Test results" tabindex="0">'
                 '<table><thead><tr><th>Module / suite / test</th><th>Done</th>'
                 '<th>Passed</th><th>Failed</th><th>Skipped</th><th>Checks passed</th>'
                 '<th title="Sum of completed test durations">Test time</th></tr></thead>']
        for (module, kind), suites in sorted(groups.items()):
            rows = [entry for items in suites.values() for entry in items]
            section = "" if module == kind else f" <small>{escape(kind)}</small>"
            group = escape(json.dumps([module, kind]))
            table.append(f'<tbody><tr class="module"><td><button value="{group}" aria-expanded="true">'
                         f'{escape(module)}{section}</button></td>{_totals(rows)}</tr></tbody>')
            for suite, items in sorted(suites.items()):
                value = escape(json.dumps([module, kind, suite]))
                table.append(f'<tbody><tr><td><button value="{value}" aria-expanded="false">'
                             f'{escape(suite)}</button></td>{_totals(items)}</tr>')
                table.extend(entry["row"] for entry in items)
                table.append('</tbody>')
        body = header + "".join(table) + '</table></div>'
        if batch_status:
            body += f'<small>{escape(batch_status)}</small>'
        links = '<span role="status">Live progress</span>'
        if done:
            title = "Global summary" if batch_status else "Run summary"
            links = f'<a href="summary.html">{title}</a>' if not (self.root / "progress.stopped").exists() else 'Stopped'
        meta = dict(run_id=self.root.name, started_utc=datetime.now(timezone.utc).isoformat())
        trail = ('<nav class="trail" aria-label="Breadcrumb"><a href="../index.html">All runs</a>'
                 '<span aria-current="page">Test progress</span></nav>')
        return _page(meta, "Test status", links, trail + body, _SCRIPT + ("" if done else _REFRESH), _STYLE, api=True)

    def _publish(self, done=False, *, batch_status=""):
        if self.batch:
            # One snapshot per pytest session. The parent alone writes the combined page.
            state = self.batch / (self.root.name + ".state")
            try:
                tmp = state.with_suffix(".tmp")
                tmp.write_text(json.dumps(dict(total=self.total, guest_total=self.guest_total, entries=self.entries, done=done,
                                               job=os.getenv("VMTEST_JOB_ID"))), encoding="utf8")
                _publish_file(tmp, state)
            except OSError as exc:
                warnings.warn(f"Could not publish batch status: {exc}", stacklevel=2)
            if not self.entries:
                return
        if self.batch and self.guest_total is not None and self.guest_total < self.total:
            guests = LiveProgress(self.root, self.guest_total)
            guests.entries = {i: e for i, e in self.entries.items() if e["target"] != "host"}
            page = guests.render(done)
        else:
            page = self.render(done, batch_status)
        tmp = self.root / "progress.tmp"
        try:
            tmp.write_text(page, encoding="utf8")
            _publish_file(tmp, self.root / "progress.html")
        except OSError as exc:
            warnings.warn(f"Could not update test status: {exc}", stacklevel=2)


class BatchProgress(LiveProgress):
    def __init__(self, root):
        super().__init__(root, 0)

    def read(self, stopped=False, *, guests_only=False):
        entries, total = {}, 0
        for path in self.root.glob("run-*.state"):
            if not re.fullmatch(r"run-[a-zA-Z0-9_-]+", path.stem) or not _local(path):
                continue
            state = json.loads(path.read_text(encoding="utf8"))
            expected = state.get("guest_total") if guests_only else None
            total += state["total"] if expected is None else expected
            # Older state files lack targets. The host worker also ran guest setup.
            targets = {}
            if guests_only and "guest_total" not in state and state["done"]:
                source = self.root.parent / path.stem
                summary = source / "summary.json"
                if summary.is_file() and _local(source, directory=True) and _local(summary):
                    rows = json.loads(summary.read_text(encoding="utf8"))["cases"]
                    targets = {str(r["id"]): r["target"] for r in rows}
            for number, entry in state["entries"].items():
                target = entry.get("target", targets.get(number))
                if guests_only and target is None and "target" not in entry:
                    if (entry.get("labels") or [""])[-1] in ("Rewind unit", "Rewind integration"):
                        target = "host"
                if guests_only and target == "host":
                    if expected is None:
                        total -= 1
                    continue
                if guests_only and entry["worker"] == "host":
                    entry.update(worker="pytest", machine="Guest setup")
                key = f"{path.stem}-{int(number)}"
                entry["job"] = state.get("job")
                entry["result"] = f"../{path.stem}/case-{int(number):04d}.html" if state["done"] else None
                if stopped and "end" not in entry:
                    entry["status"] = "Interrupted"
                entries[key] = entry
        self.entries, self.total = entries, total

    def refresh(self, *, done=False, stopped=False):
        self.read(stopped)
        status = "Collected so far · totals update as each session starts"
        if stopped:
            (self.root / "progress.stopped").touch()
            status = "Batch stopped before the global report was ready"
        elif done:
            status = "Batch complete"
        self._publish(done=done or stopped, batch_status=status)
