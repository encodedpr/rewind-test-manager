"""One self-contained navigation and comparison page for saved pytest runs."""

import json
import math
import re
import tempfile
from html import escape
from datetime import datetime, timezone
from pathlib import Path

from .history import _local, has_results, summaries, visible_parts
from .html_report import _page, case_name, case_seconds, check_rate, guest_summary, report_group, _target
from .live import BatchProgress
from .runners import runner_info, runner_label

_MARKER = "<!-- ros-vm-tests run index -->\n"


def _seconds(value):
    if not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
        raise ValueError("Invalid duration")
    return round(value, 6)


def _metadata(folder, name):
    try:
        path = folder / name
        if _local(folder, directory=True) and _local(path):
            data = json.loads(path.read_bytes())
            if isinstance(data, dict):
                return data
    except (OSError, ValueError):
        pass
    return {}


def _record(folder, data):
    started = datetime.fromisoformat(data["started_utc"])
    if not started.tzinfo or not _local(folder / "summary.html"):
        return None
    if not isinstance(data["cases"], list) or not isinstance(data["status"], str):
        return None
    rows, seen, media = [], set(), {}
    for row in data["cases"]:
        target, node, suite = row["target"], row["nodeid"], row["suite"]
        if target == "router (unresolved)":
            target = "unselected"
        # Older reports stored only the pytest node ID and a suite name.
        module, _, name = node.partition("::")
        module = row.get("module", module)
        name = row.get("test", name)
        if not all(isinstance(s, str) and s for s in (target, node, module, suite, name)):
            return None
        if (target, node) in seen or not re.fullmatch(r"case-[0-9]{4,}\.html", row["html"]):
            return None
        seen.add((target, node))
        if row["outcome"] not in ("passed", "failed", "error", "skipped", "not_run", "xfailed", "xpassed"):
            return None
        runner = runner_info(folder, row, media)
        worker = runner.get("worker")
        if worker:
            runner = {k: v for k, v in runner.items() if k != "worker"}
        elif re.fullmatch(r"desktop-[0-9]+|live|guest-[0-9]+", str(row.get("worker"))):
            worker = str(row["worker"])
        description = runner_label(dict(row, runner=runner, module=module))
        normalized = dict(row, module=module, test=name)
        module, suite = report_group(normalized)
        rows.append(dict(target=target, node=node, module=module, suite=suite, name=case_name(normalized),
                         runner=runner.get("name", description), config=description,
                         outcome=row["outcome"], time=case_seconds(row), page=row["html"]))
        if worker:
            rows[-1]["worker"] = worker
        native = row.get("native") or {}
        if native.get("counted") and isinstance(native.get("assertions"), dict):
            counts = native["assertions"]
            rows[-1]["checks"] = {k:counts[k] for k in ("passed", "executed", "failed", "todo", "skipped")
                                  if type(counts.get(k)) is int}
        if native.get("counted") and (rate := check_rate(native.get("assertions"))):
            rows[-1]["rate"] = rate
            if native.get("category") == "earlier_failure":
                rows[-1]["earlierFailure"] = True
    commits = data.get("reactos_commits", [])
    jobs = {r["job_id"] for r in data["cases"] if isinstance(r.get("job_id"), str)}
    # An early startup error has no guest banner. Only attribute the staged build
    # when the worker independently recorded the same CD.
    staged = False
    if not commits and re.fullmatch("run-global-isolated-[a-zA-Z0-9_-]+", folder.name):
        sources = {r.get("source_run") for r in data["cases"]}
        if len(sources) == 1 and re.fullmatch("run-[a-zA-Z0-9_-]+", source := sources.pop() or ""):
            build = _metadata(folder.parent / folder.name.removeprefix("run-global-"), "stage.json")
            vm = _metadata(folder.parent / source, "workers.json")
            digest = build.get("iso_sha256", "")
            if (re.fullmatch("[a-f0-9]{64}", digest) and digest == vm.get("iso_sha256")
                    and re.fullmatch("[a-f0-9]{40}", build.get("reactos_commit", ""))):
                staged = True
                commits = [build["reactos_commit"]]
                if isinstance(vm.get("job_id"), str):
                    jobs.add(vm["job_id"])
    return dict(id=folder.name, staged=staged, job=next(iter(jobs)) if len(jobs) == 1 else None, start=started.astimezone(timezone.utc).isoformat(timespec="microseconds"),
                status=data["status"], time=_seconds(data["duration_s"]), cases=rows, rate=check_rate(data.get("assertions")),
                revision=", ".join(c for c in commits if re.fullmatch("[0-9a-f]{40}", c)))


def _active_batches(root, members):
    """Claim worker sessions before they can appear as standalone history rows."""
    for folder in root.glob("run-global-isolated-*"):
        if not re.fullmatch(r"run-global-isolated-[a-zA-Z0-9_-]+", folder.name):
            continue
        try:
            if (not _local(folder, directory=True) or (folder / "summary.json").exists()
                    or (folder / "progress.stopped").exists() or not _local(folder / "progress.html")):
                continue
            batch = BatchProgress(folder)
            batch.read(guests_only=True)
            stage = _metadata(root / folder.name.removeprefix("run-global-"), "stage.json")
            groups = {}
            for entry in batch.entries.values():
                job, target = entry.get("job"), entry.get("target")
                if not re.fullmatch("[a-f0-9]{64}", job or "") or target not in ("reactos", "reactos-amd64", "ws2003"):
                    continue
                groups.setdefault((job, target), []).append(entry)
            live = []
            for (job, target), entries in groups.items():
                start = datetime.fromtimestamp(min(e["start"] for e in entries), timezone.utc)
                cases = []
                for entry in entries:
                    module, suite, name, _ = entry["labels"]
                    cases.append(dict(target=target, node=entry["node"], module=module, suite=suite,
                                      name=name, outcome=entry["status"] if "end" in entry else "running",
                                      page="progress.html", time=None))
                live.append(dict(id=f"{folder.name}-{target}-{job}", folder=folder.name, page="progress.html",
                                 snapshot=_target(target), job=job, start=start.isoformat(), status="running",
                                 revision=stage["reactos_commit"], cases=cases, time=None))
            if live:
                members.update(p.stem for p in folder.glob("run-*.state") if _local(p))
                yield from live
        except (OSError, KeyError, ValueError, TypeError, OverflowError, AttributeError):
            continue


def _job_rows(folder, data, parts):
    """A job pins one profile. Preserve snapshot pages for standalone reports."""
    groups = {}
    for part in parts:
        job = part["job"]
        if not re.fullmatch("[a-f0-9]{64}", job or ""):
            yield part
            continue
        target = part["cases"][0]["target"]
        groups.setdefault((job, target, part["revision"]), []).append(part)
    for (job, target, revision), group in groups.items():
        cases = [case for part in group for case in part["cases"]]
        checks = {k: sum(c.get("checks", {}).get(k, 0) for c in cases) for k in ("passed", "executed")}
        outcomes = {case["outcome"] for case in cases}
        status = ("failed" if outcomes & {"failed", "error"} else "skipped" if outcomes == {"skipped"}
                  else "passed_with_skips" if "skipped" in outcomes else "passed")
        yield dict(group[0], id=f"{folder.name}-{target}-{job}", page="summary.html", cases=cases,
                   status=status, rate=check_rate(checks), start=data["started_utc"],
                   time=_seconds(data["duration_s"]))


def _runs(root, guests_only):
    records, members = [], set()
    if guests_only and root.is_dir() and not root.is_symlink():
        yield from _active_batches(root, members)
    for folder, data in summaries(root, members=members):
        try:
            if data.get("runs"):
                parts = []
                for n, part, rows in visible_parts(data):
                    if guests_only and part["target"] == "host":
                        continue
                    page = part["page"]
                    if not _local(folder / page):
                        raise ValueError("Invalid batch page")
                    item = _record(folder, dict(part, cases=rows))
                    item.update(id=f"{folder.name}-part-{n:03d}", folder=folder.name, page=page,
                                snapshot=_target(part["target"]))
                    parts.append(item)
                members.update(data["sessions"])
                records.extend(_job_rows(folder, data, parts) if guests_only else parts)
                continue
            if guests_only:
                data = guest_summary(data)
                if data is None:
                    continue
            if not data.get("collection_errors") and not has_results(data["cases"]):
                continue
            run = _record(folder, data)
        except (OSError, TypeError, ValueError, KeyError, AttributeError, OverflowError):
            continue
        if run:
            records.append(run)
    yield from (run for run in records if run["id"] not in members)


def index_runs(root: Path, *, guests_only=False):
    return sorted(_runs(root, guests_only), key=lambda r: (r["start"], r["id"]), reverse=True)


def annotate(rows, status, repository):
    """Join compact, private worker metadata once per history refresh."""
    subjects = _metadata(status, "subjects.json")
    for run in rows:
        sha = run["revision"]
        if re.fullmatch("[a-f0-9]{40}", sha):
            run["commit_url"] = f"https://github.com/{repository}/commit/{sha}"
            if isinstance(subjects.get(sha), str):
                run["subject"] = subjects[sha][:240]
        job = run.get("job")
        if job and re.fullmatch("[a-f0-9]{64}", job):
            profile = _metadata(status, job + ".profile.json").get("profile")
            if isinstance(profile, str) and re.fullmatch("[a-z][a-z0-9_-]{0,23}", profile):
                run["profile"] = profile


def index_script(runs=None):
    if runs is None:
        source = """document.getElementById('message').textContent='Loading test runs…';
        const response=await fetch('/api/runs',{cache:'no-store'});
        if(!response.ok)throw Error('Run history unavailable');
        const runs=await response.json();
        const pollJobs=true;"""
    else:
        source = "const pollJobs=false; const runs=" + json.dumps(runs, separators=(",", ":")).replace("<", r"\u003c") + ";"
    return "(async()=>{\n" + source + "\n" + _SCRIPT + """})().catch(error=>{
      document.getElementById('message').textContent='Could not load the run history. Refresh to retry.';
      console.error(error);
    });"""


def index_page(runs=None, *, repository=None, settings=False):
    meta = dict(started_utc=datetime.now(timezone.utc).isoformat(), run_id="Local run history" if runs is not None else "ReactOS test results")
    body = _BODY.replace("{repository}", escape(repository or ""))
    links = '<a href="index.html" aria-current="page">All runs</a>'
    if repository:
        links += '<a href="/workers">Workers</a>'
    if settings:
        links += '<a href="/admin/">Settings</a>'
    return _page(meta, "Test runs", links, body, index_script(runs), _CSS, api=runs is None, index="index.html")


def write_index(root: Path):
    """Publish a complete snapshot without touching the original reports."""
    if not _local(root, directory=True):
        raise ValueError("Expected a local results directory")
    path = root / "index.html"
    if path.exists() or path.is_symlink():
        if not _local(path):
            raise FileExistsError(f"Unsafe index: {path}")
        with path.open("rb") as previous:
            generated = previous.read(len(_MARKER)) == _MARKER.encode()
        if not generated:
            raise FileExistsError(f"Refusing to replace a different index: {path}")
    from .source_links import local_revisions
    rows = index_runs(root)
    local_revisions(rows)
    page = index_page(rows)
    with tempfile.TemporaryDirectory(dir=root, prefix=".index-") as tmp:
        draft = Path(tmp) / "index.html"
        draft.write_text(_MARKER + page, encoding="utf-8", newline="")
        draft.replace(path)
    return path


_CSS = """
.index-head{margin:26px 0 18px;display:flex;align-items:baseline;justify-content:space-between;gap:10px;flex-wrap:wrap}
.index-filters,.pair{display:grid;gap:12px;align-items:end}
.index-filters{grid-template-columns:repeat(5,minmax(0,1fr))}
.index-filters input{display:block;margin-top:5px;width:100%;min-width:0;max-width:none;color:var(--ink);font-weight:400}
.index-filters input,.index-filters select,.index-filters button,.pair button,.pair select{min-height:40px}
select:disabled{background:var(--wash);color:var(--muted);opacity:1;cursor:default}
:focus-visible{outline:3px solid #286f96;outline-offset:2px}
#jobs{background:var(--wash);padding:12px 16px;margin-bottom:20px;overflow-wrap:anywhere}
#jobs p{margin:6px 0}
#jobs a{color:#18567e;text-decoration:underline}
#active-runs a{display:block;margin:6px 0;color:#18567e}
#jobs small,.listing small{color:#545c55}
.listing td.runner{max-width:260px;white-space:normal;min-width:145px;overflow-wrap:anywhere}
#list td.runner{min-width:100px;width:14%}
#list td:first-child{white-space:normal;min-width:188px;max-width:320px}
#list .revision{font:13px var(--mono)}
#list .subject{display:block;line-height:1.35;overflow-wrap:anywhere}
#list .module-list{margin:0;padding:0;border:0}
#list .module-list summary{padding:0;font-weight:500}
#list .module-list small{display:flex;justify-content:space-between;gap:12px;font-variant-numeric:tabular-nums}
.listing .checks{max-width:230px;white-space:normal;overflow-wrap:anywhere}
details summary{cursor:pointer;color:#18567e}
@media(min-width:851px) and (max-width:1100px){.index-filters{grid-template-columns:repeat(3,minmax(0,1fr))}}
.pair{grid-template-columns:1fr auto 1fr auto;margin:16px 0 24px;padding:16px;background:var(--wash);border:1px solid var(--rule)}
.index-filters label,.pair label{min-width:0;color:var(--muted);font-size:12px;font-weight:600}
label select{display:block;width:100%;margin-top:5px;color:var(--ink);font-weight:400}
#compare{background:#175941;color:white;border-color:#175941;font-weight:600}
#compare:hover{background:#103d2e}
button:disabled{opacity:.5;cursor:default}
#outcomes{display:flex;align-items:center;gap:14px;flex-wrap:wrap;margin:12px 0}
#outcomes label{margin-left:auto}
#diff .better{background:#e3f3e8;box-shadow:inset 3px 0 #25754a}
#diff .worse{background:#fbe8e4;box-shadow:inset 3px 0 #b53827}
#diff .different{background:#fff2d3;box-shadow:inset 3px 0 #b47518}
#diff .delta{display:block;margin-top:4px;font-size:13px;font-variant-numeric:tabular-nums}
#changes{min-width:0;vertical-align:middle;min-height:0;accent-color:var(--green)}
.listing{overflow-x:auto}
.listing td{vertical-align:top;padding:11px 10px}
.listing .name a,.listing a{color:#18567e;text-decoration:underline}
.listing .name{min-width:160px}
.listing small,.listing td>a+small,.listing .status+a{display:block;margin-top:3px}
.listing .status+.status{margin-left:8px}
.listing .selected{background:#edf5f0}
.listing .selected td:first-child{box-shadow:inset 3px 0 var(--green)}
.listing button{min-height:26px;padding:2px 8px}
#message{padding:20px 0}
@media(max-width:850px){
 .index-filters,.pair{grid-template-columns:minmax(0,1fr) minmax(0,1fr)}
 .pair label{grid-column:span 2}
 .pair #swap{grid-row:3}
 .listing td{padding:4px 6px}
 .listing .selected td:first-child{box-shadow:none}
}
@media(max-width:540px){
 .index-filters{grid-template-columns:minmax(0,1fr) minmax(0,1fr)}
 .index-filters label:nth-child(3),.index-filters label:nth-child(4),.index-filters label:last-child,.index-filters button{grid-column:span 2}
 .listing td.runner{max-width:none}
 .listing button{min-height:40px}
}
@media(max-width:740px){
 #list tr{display:grid;grid-template-columns:minmax(0,1fr) auto auto;gap:3px 10px;align-items:center;padding:12px 6px}
 #list td{padding:0;min-width:0}
 #list .name{grid-area:1/1;margin:0}
 #list .num{grid-area:1/2}
 #list td:last-child{grid-area:1/3}
 #list td:first-child{grid-area:2/1/3/-1;max-width:none}
 #list td:nth-child(4){grid-area:3/1/4/-1;margin:4px 0}
 #list td.runner{grid-area:4/1/5/-1;width:auto;max-width:none;color:var(--muted);font-size:13px}
 #list td>a+small,#list .runner>small,#list .checks{display:inline;margin-left:10px}
 #list button{min-height:32px}
 #diff td:nth-child(4):before{content:"Baseline · "}
 #diff td:nth-child(5):before{content:"Compared · "}
 #diff td:nth-child(6):before{content:"Time change · "}
 #diff td:nth-child(n+4){flex-basis:100%}
 #diff td:nth-child(n+4) small{display:inline;margin-left:8px}
}
"""

_BODY = """
<div class="index-head"><h1>Test runs</h1><output id="count" aria-live="polite"></output></div>
<section id="jobs" hidden><h2><a href="/workers">Workers and queue</a></h2><div id="activity"></div>
<small>{repository} · All branches · Active tests update automatically.</small></section>
<section id="live" hidden><h2>Live progress</h2><div id="active-runs"></div></section>
<div class="index-filters">
<label>Search<input type="search" id="q" placeholder="Test, run ID or UTC time"></label>
<label>ReactOS commit<input type="search" id="commit" placeholder="Full or short SHA" spellcheck="false"></label>
<label>From (UTC)<input type="datetime-local" id="from"></label>
<label>Through (UTC)<input type="datetime-local" id="to"></label>
<button id="reset">Reset filters</button>
<label>OS<select id="target"></select></label>
<label>Profile<select id="runner"></select></label>
<label>Module<select id="module"></select></label>
<label>Suite<select id="suite"></select></label>
<label>Test<select id="test"></select></label>

</div>
<div class="pair">
<label>Baseline<select id="before"></select></label>
<button id="swap" title="Swap the two runs">Swap</button>
<label>Compare with<select id="after"></select></label>
<button id="compare">Compare runs</button>
</div>
<section id="history">
<h2>Run history</h2>
<p class="compare">Newest first, in UTC. Wall time excludes the queue. Total work sums guest test times and any new build, counting parallel work separately.</p>
<div class="listing"><table aria-label="Run history">
<thead><tr><th>Started (UTC) / Commit</th><th>OS / Profile</th><th>Modules</th><th>Results</th><th>Job timing</th><th>Compare</th></tr></thead>
<tbody id="list"></tbody></table></div>
</section>
<section id="comparison" hidden>
<h2>Test comparison</h2>
<div id="outcomes"><output id="totals" aria-live="polite"></output>
<label><input type="checkbox" id="changes"> Only changed results</label></div>
<div class="listing"><table aria-label="Compared tests">
<thead><tr><th>Change</th><th>Module / suite / test</th><th>OS</th><th>Baseline</th><th>Compared run</th><th>Time change</th></tr></thead>
<tbody id="diff"></tbody></table></div>
</section>
<p id="message" role="status"></p>
<noscript>Enable JavaScript for offline filtering and comparison.</noscript>
"""

_SCRIPT = r"""
const $=id=>document.getElementById(id);

const byId=new Map();
function indexRuns(){
  byId.clear();
  for(const run of runs){
    byId.set(run.id,run);
    for(const c of run.cases)c.profile=run.profile||'Not recorded';
  }
}
indexRuns();
const jobTimes=new Map();
function clock(t){
  if(t==null)return '—';
  if(t<60)return fmt(t);
  return (t>=3600?Math.floor(t/3600)+'h ':'')+Math.floor(t%3600/60)+'m '+Math.floor(t%60)+'s';
}
function showTimes(td){
  const job=jobTimes.get(td.dataset.job);
  if(!job||job.elapsed_s==null)return;
  td.replaceChildren('Wall time '+clock(job.elapsed_s),element('small','Total work '+clock(job.work_s)),
                     element('small','Queue wait '+clock(job.queue_s)));
  if(td.dataset.filtered)td.append(element('small','Selected tests '+td.dataset.filtered));
}
const fmt=t=>t==null?'—':t>=1?t.toFixed(2)+' s':(1000*t).toFixed(1)+' ms';
const started=r=>r.start.slice(0,19).replace('T',' ');
const unique=items=>[...new Set(items)];
const osName=id=>({'reactos':'ReactOS','reactos-amd64':'ReactOS AMD64','ws2003':'Server 2003','unselected':'No target selected'})[id]||id;
const targets=rows=>unique(rows.map(c=>osName(c.target))).join(', ')||'—';
const moduleName=m=>m==='tests/test_ahk.py'?'Applications':m.split('/').pop().replace(/\.py$/,'').replace(/^test_/,'');
const matchId=c=>JSON.stringify([c.target,c.node]);
function label(r){
  const modules=unique(r.cases.map(c=>moduleName(c.module)));
  return started(r)+' · '+(r.snapshot||targets(r.cases))+' · '+(modules.length===1?modules[0]:modules.length+' modules')+' · '+r.status+' · '+r.id.slice(-8);
}
function matchesRun(run,commit,from,to){
  const minute=run.start.slice(0,16);
  return (!commit||run.revision.split(', ').some(s=>s.startsWith(commit.toLowerCase())))&&
         (!from||minute>=from)&&(!to||minute<=to);
}
function search(run,c,q){
  return !q||[run.id,started(run),run.start,run.revision,run.subject,run.snapshot,c.profile,c.node,c.suite,c.name,c.config,c.worker].some(s=>
    s&&s.toLowerCase().includes(q.toLowerCase()))||
    c.suite?.toLowerCase().replaceAll('-','').includes(q.toLowerCase());
}
const bad=s=>s==='failed'||s==='error';
const metrics=['passed','executed','failed','todo','skipped'];
function resultDelta(a,b){
  if(!a||!b)return '';
  const parts=[];
  for(const k of metrics){
    const n=b.checks?.[k]-a.checks?.[k];
    if(n)parts.push((n>0?'+':'−')+Math.abs(n).toLocaleString()+' '+k);
  }
  if(!a.checks && b.checks)return 'Checks reported';
  if(a.checks && !b.checks)return 'No check totals';
  return parts.join(' · ');
}
function change(a,b){
  if(!a)return 'Added';
  if(!b)return 'Missing';
  if(a.outcome===b.outcome){
    if(a.rate!==b.rate||!!a.earlierFailure!==!!b.earlierFailure||
       metrics.some(k=>a.checks?.[k]!==b.checks?.[k]))return 'Results changed';
    return 'Unchanged';
  }
  if(a.outcome==='passed'&&bad(b.outcome))return 'Regression';
  if(b.outcome==='passed'&&bad(a.outcome))return 'Recovery';
  return 'Changed';
}
function compareRows(before,after){
  const a=new Map(before.map(c=>[matchId(c),c])), b=new Map(after.map(c=>[matchId(c),c]));
  const order=['Regression','Recovery','Results changed','Changed','Added','Missing','Unchanged'];
  return unique([...a.keys(),...b.keys()]).map(key=>{
    const old=a.get(key), now=b.get(key);
    return {old,now,status:change(old,now)};
  }).sort((a,b)=>order.indexOf(a.status)-order.indexOf(b.status));
}
function element(tag,text,cls=''){
  const el=document.createElement(tag);
  el.className=cls; el.textContent=text; return el;
}
function link(url,text){
  const a=element('a',text); a.href=url; return a;
}
function cell(tr,text,cls=''){
  const td=element('td','',cls);
  td.append(text); tr.append(td); return td;
}
function choices(id,options,value,empty){
  const select=$(id);
  const items=empty?[new Option(empty,'')]:[];
  for(const [key,text] of options)items.push(new Option(text,key));
  select.replaceChildren(...items);
  select.value=value||'';
  if(select.selectedIndex<0&&items.length)select.selectedIndex=0;
  select.disabled=!options.size;
  return select.value;
}
function options(rows,key,title){
  const distinct=new Map(rows.map(c=>[key(c),title(c)]));
  return new Map([...distinct].sort((a,b)=>a[1].localeCompare(b[1])));
}
function scope(p){
  for(const k of ['q','commit','from','to'])if($(k).value!==(p.get(k)||''))$(k).value=p.get(k)||'';
  const q=$('q').value.trim();
  const group=runs.filter(r=>matchesRun(r,$('commit').value.trim(),$('from').value,$('to').value));
  let rows=group.flatMap(r=>r.cases.filter(c=>search(r,c,q)));
  function pick(id,key,title,empty,enabled=true){
    const opts=enabled?options(rows,key,title):new Map();
    const v=choices(id,opts,p.get(id),empty);
    if(v)rows=rows.filter(c=>key(c)===v);
    return v;
  }
  pick('target',c=>c.target,c=>osName(c.target),'All operating systems');
  pick('runner',c=>c.profile,c=>c.profile,'All profiles');
  const source=p.get('module');
  if(source&&source.startsWith('tests/')){
    const old=rows.find(c=>c.node.startsWith(source+'::'));
    if(old)p.set('module',old.module);
  }
  const module=pick('module',c=>c.module,c=>moduleName(c.module),'All modules');
  const suite=pick('suite',c=>c.suite,c=>c.suite==='Functions'?'Standalone functions':c.suite,
                   module?'All suites':'Choose a module',!!module);
  const enable=module&&(suite||p.has('test')||new Set(rows.map(c=>c.node)).size<=100);
  pick('test',c=>c.node,c=>suite||c.suite==='Functions'||c.name.startsWith(c.suite+'[')?c.name:c.suite+' / '+c.name,
       enable?'All tests':module?'Choose a suite':'Choose a module',!!enable);
  const matched=new Set(rows), match=c=>matched.has(c);
  const visible=group.map(r=>[r,r.cases.filter(match)]).filter(([r,a])=>
    a.length||(!r.cases.length&&!['target','runner','module','suite','test'].some(k=>$(k).value)&&search(r,{},q)));
  return {match,visible,group};
}
function renderList(visible){
  const list=$('list');
  list.replaceChildren();
  for(const [run,rows] of visible){
    const tr=element('tr','',run.id===$('after').value?'selected':'');
    const folder=run.folder||run.id;
    const first=cell(tr,link(folder+'/'+(run.page||'summary.html'),started(run)));
    const rev=run.revision.split(', ').map(s=>s.slice(0,12)).join(', ');
    first.firstChild.title=run.id;
    if(rev){
      const meta=element('small','','revision');
      if(run.staged)meta.append('Staged · ');
      meta.append(run.commit_url?link(run.commit_url,rev):rev);
      meta.title=run.revision; first.append(meta);
      if(run.subject){
        const text=element('small',run.subject.length>68?run.subject.slice(0,67)+'…':run.subject,'subject');
        text.title=run.subject; first.append(text);
      }
    }
    const target=cell(tr,run.snapshot||targets(rows),'runner');
    target.append(element('small',run.profile||'Not recorded'));
    const modules=new Map();
    for(const c of rows)modules.set(c.module,(modules.get(c.module)||0)+1);
    const info=cell(tr,'','name');
    const details=element('details','','module-list');
    if(modules.size>1){
      details.append(element('summary',modules.size+' modules'));
      info.append(details);
    }
    for(const [m,count] of modules){
      const a=link(folder+'/'+(run.page||'summary.html')+'#module='+encodeURIComponent(m),moduleName(m));
      if(modules.size===1)info.append(a);
      else{
        const line=element('small','');
        line.append(a,count.toLocaleString());details.append(line);
      }
    }
    const single=rows.length===1&&run.status!=='running'?rows[0]:null;
    if(single){
      const test=element('small','');
      test.append(link(folder+'/'+single.page,single.name),' · '+fmt(single.time));
      info.append(test);
    }
    const counts=new Map();
    for(const c of rows)counts.set(c.outcome,(counts.get(c.outcome)||0)+1);
    const result=cell(tr,'');
    for(const [key,n] of counts){
      const color=bad(key)?'fail':key==='passed'?'pass':'skip';
      result.append(element('span',n+' '+key.replace('_',' '),'status '+color));
    }
    if(!rows.length||run.status==='incomplete')result.append(element('small',run.status));
    const rate=single?single.rate:rows.length===run.cases.length?run.rate:null;
    if(rate)result.append(element('small',checksLabel(single,rate),'checks'));
    const measured=rows.filter(c=>c.time!=null);
    const sum=measured.length?clock(measured.reduce((n,c)=>n+c.time,0)):'—';
    const elapsed=cell(tr,run.status==='running'?'In progress':'Test wall time '+clock(run.time),'num');
    if(measured.length)elapsed.append(element('small','Test work '+sum));
    if(run.job){
      elapsed.dataset.job=run.job;
      if(rows.length!==run.cases.length&&measured.length)elapsed.dataset.filtered=sum;
      showTimes(elapsed);
    }
    if(run.status==='running'){
      cell(tr,link(folder+'/progress.html','Live progress'));
      list.append(tr);
      continue;
    }
    const pick=element('button','Use run');
    pick.onclick=()=>{ $('after').value=run.id; $('before').value=''; save(false); $('after').focus() };
    cell(tr,pick);
    list.append(tr);
  }
}
function checksLabel(row,rate){
  return (row?.earlierFailure?'Final summary · earlier failure':'Checks passed')+' '+rate;
}
function renderDiff(a,b,match){
  const changes=compareRows(a.cases.filter(match),b.cases.filter(match));
  const totals=new Map(), body=$('diff');
  body.replaceChildren();
  for(const {old,now,status} of changes){
    totals.set(status,(totals.get(status)||0)+1);
    if($('changes').checked&&status==='Unchanged')continue;
    const tr=element('tr',''), c=now||old;
    cell(tr,status,'status '+(status==='Regression'?'fail':status==='Recovery'?'pass':''));
    const info=cell(tr,c.name,'name');
    info.append(element('small',moduleName(c.module)+' / '+c.suite));
    cell(tr,c.target==="unselected"?"No target selected":c.target);
    for(const [run,row] of [[a,old],[b,now]]){
      const td=cell(tr,row?link((run.folder||run.id)+'/'+row.page,row.outcome.replace('_',' ')):'Absent');
      if(run===b&&status!=='Unchanged'){
        const failures=now?.checks?.failed-old?.checks?.failed;
        const tone=status==='Regression'?'worse':status==='Recovery'?'better':
          failures>0?'worse':failures<0?'better':'different';
        td.classList.add(tone);
        const delta=resultDelta(old,now);
        if(delta)td.append(element('strong',delta,'delta'));
      }
      if(row){
        td.classList.add('runner');
        if(row.rate)td.append(element('small',checksLabel(row,row.rate),'checks'));
        td.append(element('small',[row.outcome==='not_run'?'':fmt(row.time),run.profile].filter(Boolean).join(' · ')));
      }
    }
    const measured=old&&now&&old.time!=null&&now.time!=null;
    const delta=measured?now.time-old.time:0;
    cell(tr,measured?(delta>0?'+':delta<0?'−':'')+fmt(Math.abs(delta)):'—','num');
    body.append(tr);
  }
  $('totals').textContent=[...totals].map(([key,n])=>key+' '+n).join(' · ');
  $('message').textContent=!changes.length?'No tests match these filters in either run.':
    !body.children.length?'No changes in matching tests.':'';
}
function draw(){
  const p=new URLSearchParams(location.hash.slice(1)), {match,visible,group}=scope(p);
  const completed=visible.filter(([r])=>r.status!=='running');
  const comparing=p.get('view')==='compare'&&['before','after'].every(k=>group.includes(byId.get(p.get(k)))&&byId.get(p.get(k)).status!=='running');
  const menu=new Map(completed.map(([r])=>[r.id,label(r)]));
  if(comparing)for(const k of ['before','after']){
    const r=byId.get(p.get(k)); menu.set(r.id,label(r));
  }
  const after=choices('after',menu,p.get('after'));
  const ids=new Set((byId.get(after)?.cases||[]).filter(match).map(matchId));
  const previous=completed.find(([r,rows])=>r.start<byId.get(after).start&&rows.some(c=>ids.has(matchId(c))));
  const other=completed.find(([r])=>r.id!==after);
  const requested=p.get('before');
  const before=choices('before',menu.size>1?menu:new Map(),menu.has(requested)&&requested!==after?requested:(previous||other)?.[0].id,
                       menu.size>1?'':'No baseline available');
  $('before').dataset.selected=before;
  $('after').dataset.selected=after;
  const show=comparing&&before&&before!==after;
  $('history').hidden=show;
  $('comparison').hidden=!show;
  $('compare').textContent=show?'Run history':'Compare runs';
  $('compare').disabled=$('swap').disabled=menu.size<2;
  $('changes').checked=p.has('changes');
  $('count').textContent=visible.length+' of '+runs.length+' runs · '+
    visible.reduce((n,[,rows])=>n+rows.length,0).toLocaleString()+' results';
  $('message').textContent=!runs.length?'No runs yet. Completed reports will appear here.':
    $('to').value&&$('from').value>$('to').value?'Choose an end time after the start time.':
    !visible.length?'No matching runs. Try clearing a filter.':visible.length===1?'Comparison needs two matching runs.':'';
  if(show)renderDiff(byId.get(before),byId.get(after),match);
  else renderList(visible);
}
function save(compare){
  const p=new URLSearchParams();
  for(const k of ['q','commit','from','to','target','runner','module','suite','test','before','after']){
    if($(k).value)p.set(k,$(k).value);
  }
  if(compare)p.set('view','compare');
  if($('changes').checked)p.set('changes','1');
  const hash=p.toString();
  if(location.hash.slice(1)===hash)draw();
  else location.hash=hash;
}
$('module').onchange=()=>{ $('suite').value=$('test').value=''; save(!$('comparison').hidden) };
$('suite').onchange=()=>{ $('test').value=''; save(!$('comparison').hidden) };
for(const k of ['target','runner','test','q','commit','from','to','changes','before','after'])$(k).onchange=()=>{
  if((k==='before'||k==='after')&&$('before').value===$('after').value)
    $(k==='before'?'after':'before').value=$(k).dataset.selected;
  save(!$('comparison').hidden);
};
$('compare').onclick=()=>save($('comparison').hidden);
$('swap').onclick=()=>{
  const previous=$('before').value;
  $('before').value=$('after').value; $('after').value=previous;
  save(!$('comparison').hidden);
};
$('reset').onclick=()=>{location.hash=''; draw()};
window.onhashchange=draw;
if(location.protocol==='http:'||location.protocol==='https:'){
  async function refreshLive(){
    try {
      const response=await fetch('/api/live',{cache:'no-store'});
      if(!response.ok)return;
      const active=await response.json();
      $('active-runs').replaceChildren(...active.map(id=>link(id+'/progress.html',id)));
      $('live').hidden=!active.length;
    } catch { /* Keep the last view while the local viewer reconnects. */ }
    finally {setTimeout(refreshLive,5000)}
  }
  refreshLive();
}
function activity(items){
  jobTimes.clear();
  for(const job of items)jobTimes.set(job.id,job);
  $('list').querySelectorAll('td[data-job]').forEach(showTimes);
  $('jobs').hidden=false;
  const box=$('activity');
  if(box.contains(document.activeElement))return;
  box.replaceChildren();
  if(!items.length)box.textContent='Waiting for the first branch push.';
  for(const job of items.filter((j,i)=>i<3||j.live?.length)){
    const row=element('p',job.received.slice(0,19).replace('T',' ')+' UTC · '+job.branch+' · ');
    row.append(link('#commit='+job.sha,job.sha.slice(0,12)),' · ',link('/workers/'+job.id,job.stage));
    if(job.build){
      row.append(' · '+(job.build.reused?'Reused build ':'Build ')+clock(job.build.duration_s));
      if(job.build.log)row.append(' · ',link(job.build.log,'Build log'));
    }
    row.append(' · Queue wait '+clock(job.queue_s));
    if(job.started)row.append(' · Wall time '+clock(job.elapsed_s)+' · Total work '+clock(job.work_s));
    box.append(row);
    for(const test of job.live||[]){
      const line=element('p','');
      const url='/workers/'+job.id+'/'+test.worker+'/'+test.id;
      line.append(element('strong','● Live ','pass'),link(url,test.name),
        ' · '+test.worker+' · '+test.run+' · '+fmt(Math.max(0,(Date.now()-Date.parse(test.started))/1000)));
      box.append(line);
    }
  }
}
if(pollJobs){
  let current=null;
  async function refresh(){
    try{
      const res=await fetch('/api/jobs',{cache:'no-store'});
      if(!res.ok)throw Error();
      const next=await res.json();
      if(current && next.some(j=>j.ended&&!current.some(old=>old.id===j.id&&old.ended))){
        const complete=await fetch('/api/runs',{cache:'no-store'});
        if(!complete.ok)throw Error();
        runs.splice(0,runs.length,...await complete.json());
        indexRuns();
        draw();
      }
      current=next;activity(next);
    }catch{$('activity').textContent='Live status unavailable. Retrying…'}
    setTimeout(refresh,document.hidden?20000:4000);
  }
  refresh();
}
draw();
"""


if __name__ == "__main__":
    from .config import results_dir

    print(write_index(results_dir()))
