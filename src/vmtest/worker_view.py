"""Authenticated job views. Keep host, fetch and test-runner logs private."""

import json
import re
from collections import Counter
from functools import lru_cache
from math import isfinite
from datetime import datetime, timezone

from .history import _local
from .html_report import _page, case_seconds
from .live import case_debug


ROUTE = re.compile(r"/(?:api/jobs|workers)(?:/([a-f0-9]{64})(?:/(guest-[0-9]{2})(?:/([1-9][0-9]{0,7}))?)?)?")


def _safe(root, relative):
    path = root / relative
    try:
        if _local(path) and all(_local(p, directory=True) for p in (path.parent, *path.parents)
                                if p == root or root in p.parents):
            return path
    except OSError:
        pass
    return None


def _events(path):
    if path:
        with path.open("rb") as stream:
            for line in stream:
                if not line.endswith(b"\n"):
                    continue
                try:
                    event = json.loads(line)
                    if isinstance(event, dict):
                        yield event
                except ValueError:
                    continue


def _tail(path, start=0, end=None):
    if not path:
        return ""
    with path.open("rb") as stream:
        stop = stream.seek(0, 2)
        if end is not None:
            stop = min(end, stop)
        first = max(0, start, stop - 65536)
        stream.seek(first)
        return stream.read(max(0, stop - first)).decode("utf8", "replace")


def _workers(root, job_id, worker, case):
    for path in root.glob("run-*/guest-??/live.jsonl"):
        run, name = path.parents[1].name, path.parent.name
        if (not re.fullmatch("run-[a-zA-Z0-9_-]+", run) or not re.fullmatch("guest-[0-9]{2}", name)
                or worker and name != worker):
            continue
        tests = {}
        started = None
        boot_end = None
        waiting_for_first_case = False
        for event in _events(_safe(root, path.relative_to(root))):
            if (event.get("job_id") != job_id or event.get("run_id") != run
                    or event.get("worker") != int(name[6:])):
                continue
            started = started or event.get("utc")
            if event["event"] == "worker_start":
                waiting_for_first_case = True
            if event["event"] == "case_start":
                if waiting_for_first_case:
                    boot_end = event["offset"]
                    waiting_for_first_case = False
                if case and int(case) in tests:
                    # A missing end event must never expose the next command's output.
                    tests[int(case)].setdefault("end", event["offset"])
            number = event.get("id")
            if type(number) is not int or case and str(number) != case:
                continue
            if event["event"] == "case_start":
                tests[number] = dict(id=number, name=event["command"], started=event["utc"], case_id=event.get("case_id"),
                                     outcome="Running", offset=event["offset"])
            if event["event"] == "case_end" and number in tests:
                tests[number].update(ended=event["utc"], outcome=event["outcome"], end=event["offset"])
        if not started:
            continue
        result = dict(worker=name, started=started, tests=list(tests.values()), run=run)
        if case:
            row = tests.get(int(case))
            if not row:
                continue
            prefix = f"{run}/evidence-{int(case):04}/native/"
            page = f"{run}/case-{int(case):04}.html"
            result.update(row, report="/"+page if _safe(root, page) else None)
            result["console"] = {k: _tail(_safe(root, prefix+k+".log")) for k in ("stdout", "stderr")}
            session = f"{run}/evidence-{int(case):04}/com1-case.log"
            saved = _safe(root, session)
            result["session_log"] = "/" + session if saved else None
            if saved:
                serial = _tail(saved)
            else:
                log = _safe(root, f"{run}/{name}/boot.log")
                serial = _tail(log, row["offset"], row.get("end"))
                if row["case_id"] is not None:
                    part = case_debug(serial.encode(), row["case_id"], partial=True)
                    if part is not None:
                        serial = part.decode()
                    elif "VMTEST-BEGIN" in serial:
                        serial = ""
                if boot_end and boot_end <= row["offset"]:
                    serial = _tail(log, 0, boot_end) + serial
            result["console"]["serial"] = serial
            capture = _safe(root, prefix+"capture.json")
            if capture:
                try:
                    result["exit_code"] = json.loads(capture.read_bytes()).get("exit_code")
                except ValueError:
                    pass
        yield result


def _receipts(queue, repository, job_id):
    pattern = job_id + ".json" if job_id else "*.json"
    manual = queue.parent / "status" / "manual"
    for path in (*queue.glob(pattern), *manual.glob(pattern)):
        if not re.fullmatch("[0-9a-f]{64}", path.stem) or not _safe(path.parent, path.name):
            continue
        record = json.loads(path.read_bytes())
        if record.get("repository") == repository:
            yield path, record


def build_log(queue, repository, job_id):
    if queue is None or not re.fullmatch("[0-9a-f]{64}", job_id):
        return None
    status = queue.parent / "status"
    for path, record in _receipts(queue, repository, job_id):
        if path.parent == status / "manual" and not _attempts(status, job_id, record["sha"]):
            continue
        return _safe(status, job_id + ".build.log")


def _attempts(status, key, revision):
    source = _safe(status, key + ".build.json")
    if source:
        record = json.loads(source.read_bytes())
        if record.get("sha") == revision:
            return record["attempts"]
    return []


_SECRET = re.compile(rb"(?i)(?:authorization|cookie)\s*:|(?:password|passwd|token|secret|api[_-]?key)\s*[:=]|https?://[^/\s]+@")


def build_lines(stream):
    private_key = False
    for line in stream:
        if b"-----BEGIN " in line and b"PRIVATE KEY-----" in line:
            private_key = True
            yield b"[private key omitted]\n"
        if private_key:
            if b"-----END " in line and b"PRIVATE KEY-----" in line:
                private_key = False
        elif _SECRET.search(line):
            yield b"[sensitive line omitted]\n"
        else:
            yield line


@lru_cache(maxsize=512)
def _guest_seconds(path, version):
    """Keep only totals between polls. The file identity invalidates replaced reports."""
    data = json.loads(path.read_bytes())
    totals = Counter()
    if path.suffix == ".state":
        for entry in data["entries"].values():
            if entry.get("target") in (None, "host", "unselected") or "end" not in entry:
                continue
            duration = entry["end"] - entry["start"]
            if isfinite(duration) and duration >= 0:
                totals[data["job"]] += duration
    else:
        for case in data["cases"]:
            if case.get("job_id") and case.get("target") not in (None, "host", "unselected"):
                totals[case["job_id"]] += case_seconds(case) or 0
    return totals


def _guest_work(root):
    totals = Counter()
    for folder in root.glob("run-global-*"):
        if not re.fullmatch(r"run-global-[a-zA-Z0-9_-]+", folder.name):
            continue
        # Use the final case times instead of adding the live sessions a second time.
        report = _safe(root, folder.name + "/summary.json")
        for path in [report] if report else folder.glob("run-*.state"):
            if not _safe(root, path.relative_to(root)):
                continue
            try:
                s = path.stat()
                totals.update(_guest_seconds(path, (s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns)))
            except (OSError, TypeError, ValueError, KeyError, AttributeError, OverflowError):
                continue
    return totals


def _timing(job, timeline, status, manual, guest_s):
    now = datetime.now(timezone.utc).isoformat()
    def seconds(start, end):
        return max(0, (datetime.fromisoformat(end) - datetime.fromisoformat(start)).total_seconds())

    job["queue_s"] = seconds(job["received"], job["started"] or now)
    if job["started"]:
        job["elapsed_s"] = seconds(job["started"], job.get("ended", now))
        job["guest_s"] = job["work_s"] = guest_s
    key = job["id"]
    if manual:
        attempts = _attempts(status, key, job["sha"])
    else:
        attempts = [dict(started=p["utc"], ended=timeline[i+1]["utc"] if i+1 < len(timeline) else None)
                    for i, p in enumerate(timeline) if p["stage"] in ("Building i386", "Building amd64")]
    if not attempts:
        return
    duration = sum(seconds(a["started"], a["ended"] or now) for a in attempts)
    job["build"] = dict(duration_s=duration, reused=manual, attempts=attempts)
    if _safe(status, key + ".build.log"):
        job["build"]["log"] = f"/api/jobs/{key}/build.log"
    if not manual and job["started"]:
        job["work_s"] += duration


def _vm_settings(root):
    settings = {}
    for path in sorted(root.glob("run-*/workers.json")):
        run = path.parent.name
        if not re.fullmatch("run-[a-zA-Z0-9_-]+", run) or not _safe(root, path.relative_to(root)):
            continue
        try:
            cfg = json.loads(path.read_bytes())
        except (OSError, ValueError):
            continue
        if not isinstance(cfg, dict):
            continue
        job = cfg.get("job_id")
        if "job_id" not in cfg:
            for log in path.parent.glob("guest-??/live.jsonl"):
                event = next(_events(_safe(root, log.relative_to(root))), {})
                if event.get("run_id") == run and (job := event.get("job_id")):
                    break
        if not isinstance(job, str) or not re.fullmatch("[0-9a-f]{64}", job):
            continue
        vm = {k: cfg[k] for k in ("max_parallel", "workers", "memory_mb", "cpus", "scratch_mib", "external_vms")
              if type(cfg.get(k)) is int}
        for key in ("arch", "cpu", "accel", "vga"):
            if isinstance(cfg.get(key), str) and re.fullmatch("[A-Za-z0-9_.+-]+", cfg[key]):
                vm[key] = cfg[key]
        if cfg.get("snapshot_policy") in ("golden", "worker"):
            vm["snapshot_policy"] = cfg["snapshot_policy"]
            vm["baseline_reused"] = cfg.get("baseline_reused") is True
        settings[job] = vm
    return settings


def terminal(stage):
    return stage.startswith("Finished") or stage.endswith("failed") or stage in ("Invalid push", "Cancelled")


def jobs(root, queue, repository, job_id=None, worker=None, case=None):
    if queue is None:
        if job_id:
            raise FileNotFoundError
        return None
    rows = []
    settings = _vm_settings(root)
    work = _guest_work(root)
    for path, record in _receipts(queue, repository, job_id):
        job = {k: record[k] for k in ("received", "repository", "branch", "sha")}
        if path.stem in settings:
            job["vm"] = settings[path.stem]
        status = queue.parent / "status"
        timeline = list(_events(_safe(status, path.stem + ".jsonl")))
        stage = _tail(_safe(status, path.stem + ".txt")) or "Queued"
        job.update(id=path.stem, stage=stage, started=timeline[0]["utc"] if timeline else None)
        if timeline and terminal(stage):
            job["ended"] = timeline[-1]["utc"]
        elif not terminal(stage) and (queue / (path.stem + ".cancel")).is_file():
            job["stage"] = "Cancelling"
        if record.get("profile"):
            job.update(profile=record["profile"], selected=len(record.get("nodes") or []) + len(record.get("app_nodes") or []),
                       scope="Python Apps" if record.get("apps_only") else "Custom" if record.get("custom") else "Target defaults",
                       action=record["action"])
        _timing(job, timeline, status, path.parent == status / "manual", work[path.stem])
        if job_id:
            matches = sorted(_workers(root, job_id, worker, case), key=lambda w: w["started"], reverse=True)
            if worker:
                if not matches:
                    raise FileNotFoundError
                return dict(matches[0], job=job)
            return dict(job, workers=matches, timeline=timeline)
        if job["started"] and not job.get("ended"):
            job["live"] = [
                dict(worker=w["worker"], run=w["run"], id=t["id"], name=t["name"], started=t["started"])
                for w in _workers(root, path.stem, None, None)
                for t in w["tests"][-1:] if t["outcome"] == "Running"]
        rows.append(job)
    if job_id:
        raise FileNotFoundError
    return sorted(rows, key=lambda job: job["received"], reverse=True)


def worker_page(*, settings=False):
    meta = dict(started_utc=datetime.now(timezone.utc).isoformat(), run_id="Native worker history")
    links = '<a href="/">All runs</a><a href="/workers" aria-current="page">Workers</a>'
    if settings:
        links += '<a href="/admin/">Settings</a>'
    return _page(meta, "Workers", links,
                 _BODY, _SCRIPT, _STYLE, api=True, index="/index.html")

_BODY = """
<div class="line"><h1 id="heading">Workers</h1><span id="state" role="status">Connecting…</span></div>
<p id="origin"></p>
<div id="overview"></div>
<section id="terminal" hidden>
<div class="line"><h2>Console</h2><label><input type="checkbox" checked id="follow"> Follow output</label></div>
<small>Latest 64 KiB per stream. Output is grouped by stream.</small>
<pre id="output" tabindex="0" aria-label="Live test output"></pre>
</section>
<div id="rows"></div>
"""

_STYLE = """
.line{display:flex;justify-content:space-between;gap:12px;align-items:center;flex-wrap:wrap;margin:22px 0 10px}
h2{margin:20px 0 8px}.line h2{margin:0}
#origin,#overview{color:var(--muted);overflow-wrap:anywhere}
#follow{min-width:0;min-height:auto;vertical-align:middle}
#output{background:#13221e;color:#e1f3e9;min-height:260px;max-height:58vh;overflow:auto;padding:16px;
font:13px/1.6 var(--mono);white-space:pre-wrap;overflow-wrap:anywhere;border-radius:5px}
#rows a,#overview a,#origin a{color:#175e80;text-decoration:underline}
#rows td{padding:12px 8px}#rows td:first-child{overflow-wrap:anywhere;white-space:normal;width:auto}
#state{font-size:13px;color:var(--muted)}.live{color:var(--green);font-weight:650}
#rows section{overflow:auto}#rows th{position:static}
@media(max-width:740px){#rows td{padding:6px}}
"""

_SCRIPT = r"""
const $=id=>document.getElementById(id), path=location.pathname;
const el=(tag,text,cls='')=>{const e=document.createElement(tag);e.textContent=text;e.className=cls;return e};
const link=(href,text)=>{const a=el('a',text);a.href=href;return a};
const stamp=t=>t.slice(0,19).replace('T',' ')+' UTC';
const duration=s=>{
  if(s==null||!(s>=0))return '—';
  if(s>=3600)return Math.floor(s/3600)+'h '+Math.floor(s%3600/60)+'m '+Math.floor(s%60)+'s';
  return s<60?s.toFixed(2)+' s':Math.floor(s/60)+'m '+Math.floor(s%60)+'s';
};
const age=r=>duration((Date.parse(r.ended||new Date().toISOString())-Date.parse(r.started||r.received))/1000);
const buildLog=j=>j.build?.log?link(j.build.log,'Build log'):'—';
const live=t=>el('span','● Live · '+t,'live');
const active=j=>j.stage!=='Queued'&&!j.ended&&!/failed|Finished|Invalid|Cancelled/.test(j.stage);
function table(root,title,columns,rows){
  const block=el('section',''), t=el('table','');
  block.append(el('h2',title));root.append(block);
  if(!rows.length){block.append(el('p','No '+title.toLowerCase()+'.'));return}
  const head=t.createTHead().insertRow(), body=t.createTBody();
  for(const name of columns)head.append(el('th',name));
  for(const cells of rows){const row=body.insertRow();for(const cell of cells)row.insertCell().append(cell)}
  block.append(t);
}
function hardware(v){
  if(!v)return '\u2014';
  return [v.arch,v.cpu,v.accel,v.cpus&&v.cpus+' vCPU',v.memory_mb&&v.memory_mb+' MiB RAM',
          v.vga,v.scratch_mib&&v.scratch_mib+' MiB FAT32',
          v.snapshot_policy==='golden'?(v.baseline_reused?'Golden reused':'Golden created'):
          v.snapshot_policy==='worker'?'Per worker':''].filter(Boolean).join(' \u00b7 ');
}
function render(data){
  const rows=el('div',''), info=el('div',''), origin=el('div','');
  if(Array.isArray(data)){
    const queued=data.filter(j=>j.stage==='Queued').reverse();
    for(const [label,list] of [['Active builds',data.filter(active)],['Queued builds',queued],
                              ['Completed builds',data.filter(j=>!active(j)&&j.stage!=='Queued')]]){
      table(rows,label,['Branch','Commit','Status','VM settings','Max workers','Received','Build','Log','Queue wait','Wall time','Total work'],list.map(j=>[
        link('/workers/'+j.id,j.branch),j.sha.slice(0,12),active(j)?live(j.stage):j.stage,
        hardware(j.vm),j.vm?.max_parallel??'\u2014',stamp(j.received),j.build?duration(j.build.duration_s)+(j.build.reused?' reused':''):'—',
        buildLog(j),duration(j.queue_s),duration(j.elapsed_s),duration(j.work_s)]));
    }
    info.textContent='Wall time runs from job start to finish. Total work adds a new build once and sums guest test times, including overlap. Queue wait is separate.';
  }else{
    const j=data.job||data, base='/workers/'+j.id;
    const worker=data.worker, current=data.console;
    $('heading').textContent=current?data.name:worker?'Worker '+worker.slice(6):j.branch;
    origin.append(link(base,j.repository+' / '+j.branch),' · ',
       link('https://github.com/'+j.repository+'/commit/'+j.sha,j.sha.slice(0,12)),
       ' · ',stamp(j.received),' · ',j.stage);
    if(j.profile)origin.append(el('div',j.profile+' · '+j.action+' · '+(j.selected?j.selected+' tests':j.scope)));
    if(j.vm)origin.append(el('div',hardware(j.vm)+' \u00b7 Max workers '+(j.vm.max_parallel??'\u2014')+
      ' \u00b7 Assigned '+(j.vm.workers??'\u2014')));
    if(worker)origin.append(' · ',link(base+'/'+worker,worker));
    if(current){
      $('terminal').hidden=false;
      info.append(data.outcome==='Running'&&active(j)?live('Running'):data.outcome==='Running'?'Interrupted':data.outcome,
                  ' · Time taken '+age(data));
      if(data.exit_code!=null)info.append(' · Exit '+data.exit_code);
      if(data.session_log)info.append(' · Guest debug (COM1) · ',link(data.session_log,'Open full file'));
      if(data.report)info.append(' · ',link(data.report,'Full test details'));
      const text=Object.entries(data.console).filter(([,v])=>v).map(([k,v])=>'['+k+']\n'+v).join('\n')||'Waiting for guest output…';
      if($('output').textContent!==text){
        $('output').textContent=text;
        if($('follow').checked)$('output').scrollTop=$('output').scrollHeight;
      }
    }else{
      info.append('Queue wait '+duration(j.queue_s));
      if(j.started)info.append(' · Wall time '+duration(j.elapsed_s)+' · Total work '+duration(j.work_s));
      if(j.build){
        info.append(' · '+(j.build.reused?'Reused build ':'Build included ')+duration(j.build.duration_s));
        if(j.build.log)info.append(' · ',buildLog(j));
      }
      info.append(' · ',link('/#commit='+j.sha,'Test runs for this commit'));
      if(!worker){
        table(rows,'VM workers',['Worker','Tests started','Latest test','Time taken'],data.workers.map(w=>{
          const c=w.tests.at(-1), url=base+'/'+w.worker;
          return [link(url,w.worker),String(w.tests.length),c?link(url+'/'+c.id,c.name):'Booting',age({...w,ended:j.ended})];
        }));
        const history=[];
        if(j.build?.reused)j.build.attempts.forEach((a,i)=>history.push([
          'Reused build · attempt '+(i+1)+' · '+a.outcome,stamp(a.started),age(a)]));
        data.timeline.forEach((p,i)=>{
          if(p.stage.startsWith('Finished')||p.stage.endsWith('failed'))return;
          history.push([p.stage,stamp(p.utc),age({started:p.utc,ended:data.timeline[i+1]?.utc||j.ended})]);
        });
        if(j.started)history.push(['Wall time',stamp(j.started),duration(j.elapsed_s)],
          ['Guest test times summed','',duration(j.guest_s)],['Total work',j.build?.log?buildLog(j):'',duration(j.work_s)]);
        table(rows,'Build history',['Stage','Started','Time taken'],history);
      }
      const tests=(worker?[data]:data.workers).flatMap(w=>w.tests.map(c=>({...c,worker:w.worker})));
      tests.sort((a,b)=>b.started.localeCompare(a.started));
      table(rows,'Tests',['Test','Worker','Status','Started','Time taken'],tests.map(c=>{
        const url=base+'/'+c.worker, running=c.outcome==='Running';
        return [link(url+'/'+c.id,c.name),link(url,c.worker),running&&active(j)?live('Running'):running?'Interrupted':c.outcome,
          stamp(c.started),age({...c,ended:c.ended||j.ended})];
      }));
    }
  }
  $('origin').replaceChildren(origin);$('overview').replaceChildren(info);
  const focus=$('rows').contains(document.activeElement)?document.activeElement.getAttribute('href'):null;
  $('rows').replaceChildren(rows);
  if(focus)[...rows.querySelectorAll('a')].find(a=>a.getAttribute('href')===focus)?.focus({preventScroll:true});
}
async function poll(){
  let delay=3000;
  try{
    const r=await fetch(path.replace(/^\/workers/,'/api/jobs'),{cache:'no-store'});
    if(!r.ok)throw Error();
    const data=await r.json();
    render(data);
    const j=data.job||data;
    const done=!Array.isArray(data)&&!!j.ended;
    $('state').textContent=done?'Completed':'Updating automatically';
    if(done)return;
    if(data.console)delay=1000;
  }catch{
    $('state').textContent='Disconnected · retrying';
  }
  setTimeout(poll,document.hidden?15000:delay);
}
poll();
"""
