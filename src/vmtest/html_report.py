"""Offline test reports. All guest text is escaped before display."""

import base64
import hashlib
from collections import Counter, defaultdict
from html import escape
from math import isfinite
from pathlib import Path
import re
from urllib.parse import quote, urlencode

from .runners import runner_label


PRODUCT = "Rewind Test Manager"
WORDMARK = (
    '<strong style="display:inline-flex;align-items:center;gap:8px;white-space:nowrap;'
    'font:650 17px/1.3 system-ui,sans-serif;letter-spacing:-.5px">'
    '<svg aria-hidden="true" width="25" height="20" viewBox="0 0 25 20">'
    '<path fill="#117453" d="M13 1v18L0 10z"/><path fill="#16443b" d="M25 1v18L12 10z"/>'
    f'</svg>{PRODUCT}</strong>'
)


def wordmark(index="../index.html"):
    return f'<a class="home" href="{index}" aria-label="{PRODUCT} home">{WORDMARK}</a>'


_TRAIL_STYLE = """
.home{display:inline-flex;align-items:center;min-height:40px;text-decoration:none}
.home:hover strong{color:#117453}
nav.trail{display:flex;align-items:center;flex-wrap:wrap;gap:2px 0;margin:14px 0 0;font-size:14px;line-height:1.45}
.trail>*{display:inline-block;overflow-wrap:anywhere;min-width:0;padding:5px 0}
.trail>*+*::before{content:"/";display:inline-block;color:#777f79;margin:0 10px;font-weight:400}
.trail a{color:#245d88;text-underline-offset:3px}
nav [aria-current=page]{color:var(--ink);font-weight:650;text-decoration:none}
.trail+.head{margin-top:8px}
"""


_STYLE = _TRAIL_STYLE + """
tbody.folded tr[data-outcome],tbody.underFold{display:none!important}
.group .toggle{border:none;background:transparent;padding:2px 8px;color:inherit}
.toggle:before{content:"+"}.toggle[aria-expanded=true]:before{content:"\\2212"}
:root{--ink:#202420;--muted:#626762;--rule:#d7dad3;--paper:#fff;--wash:#f4f5f2;
 --green:#13744b;--red:#b1262b;--amber:#8b5800;--mono:Consolas,'Liberation Mono',monospace}
*{box-sizing:border-box}
body{margin:0;color:var(--ink);background:var(--paper);font:14px/1.45 'Segoe UI',system-ui,sans-serif;font-variant-numeric:tabular-nums}
body>header,main,footer{width:min(94%,1440px);margin:auto}
header,nav,.head,.filters,.details{display:flex;align-items:center;gap:16px;flex-wrap:wrap}
header{min-height:54px;border-bottom:2px solid var(--ink);padding:10px 0}
header time,footer,.quiet,small{color:var(--muted);font-size:13px}
nav{margin-left:auto;font-size:13px}
a{color:inherit;text-decoration-color:#9fa59f;text-underline-offset:3px}
a:hover{color:#005db0;text-decoration-color:currentColor}
:focus-visible{outline:2px solid #1464ba;outline-offset:2px}
h1,h2,p{margin:0}h1{font-size:clamp(23px,2.3vw,33px);line-height:1.22;font-weight:600;letter-spacing:-.035em;overflow-wrap:anywhere}
h2{font-size:16px;font-weight:600}
.head{margin:23px 0 14px;justify-content:space-between}
.head small,.num,.name,.elapsed,pre,code,footer{font-family:var(--mono)}
.elapsed{font-size:16px;white-space:nowrap}
.track{display:flex;gap:2px;height:5px}
.track i{background:currentColor}
.pass{color:var(--green)}.fail{color:var(--red)}.skip{color:var(--amber)}
.track .skip{color:#d89824}
.status{white-space:nowrap;font-weight:600;font-size:13px}
.compare{padding:12px 0;font-size:13px;color:var(--muted);overflow-wrap:anywhere}
.compare strong{color:var(--ink)}
.compare ul{margin:6px 0}
.summary{display:grid;grid-template-columns:205px minmax(0,1fr);gap:24px;border-top:1px solid var(--rule);padding-top:18px}
.summary>section{min-width:0}
aside{border-right:1px solid var(--rule);padding-right:16px}
fieldset{border:0;padding:0;margin:0 0 22px;min-width:0}
legend,th{font-size:12px;text-align:left;color:var(--muted);font-weight:600}
legend{padding:0 8px 7px}
input,select,button{color:inherit;background:white;font:inherit;font-size:13px;border:1px solid #bcc2bc;border-radius:3px;min-height:33px;padding:5px 9px}
button,select{cursor:pointer}
button:hover,tbody tr:hover{background:var(--wash)}
.facet{display:flex;width:100%;border:0;border-radius:0;border-left:3px solid transparent;justify-content:space-between;align-items:baseline;gap:7px;min-height:29px;text-align:left;padding:5px 8px;overflow-wrap:anywhere}
.facet[aria-pressed=true]{background:#eef1ed;border-left-color:var(--ink);font-weight:600}
.facet span{font:12px var(--mono);color:var(--muted);white-space:nowrap}
.facet small{display:block;font-size:12px;font-weight:400}
.filters{gap:8px;margin-bottom:12px}
.filters select{max-width:100%}
.group td{font-weight:600;background:#edf0eb;padding:7px 9px;overflow-wrap:anywhere}
.group.module td{background:#dce5df;border-top:1px solid #becdc3}
.group.suite td:first-child{padding-left:24px}
.group small{display:inline-block;min-width:56px;font-weight:400}
.summary .num{white-space:nowrap}
.summary td.metrics{white-space:normal;overflow-wrap:anywhere;font:12px var(--mono);text-align:right}
@media(min-width:741px){.summary td.checks.metrics{width:30%}}
.group span{color:var(--muted);font-weight:400}
.path{overflow-wrap:anywhere}
.path a{color:#245d88}
.group td:first-child{white-space:normal;width:auto}
input{min-width:110px;flex:1;max-width:460px}
output{margin-left:auto;color:var(--muted);font-size:13px}
table{border-collapse:collapse;width:100%;font-size:13px}
th,td{padding:8px 9px;border-bottom:1px solid #e4e6e1;text-align:left;vertical-align:baseline}
th{background:var(--wash);border-block:1px solid var(--rule);position:sticky;top:0;z-index:1}
td:not(.name){width:1%;white-space:nowrap}
.num{text-align:right}
.name{overflow-wrap:anywhere;font-size:14px;line-height:1.35}
.name a{text-decoration:none}.name a span{color:#5c645f}
.name a:hover{text-decoration:underline}
.name small{display:block;font:12px/1.5 'Segoe UI',system-ui,sans-serif}
td.data{font-size:12px;color:var(--muted)}
td.data a+a{margin-left:10px}
#empty{padding:20px 0}
footer{border-top:1px solid var(--rule);margin-top:32px;padding:15px 0 32px;overflow-wrap:anywhere;font-size:12px}
.section{margin:24px 0;border-top:1px solid var(--ink);padding-top:12px}
.section h2{margin-bottom:10px}
.shots{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,360px),1fr));gap:20px}
.shots img{display:block;width:100%;max-height:520px;object-fit:contain;border:1px solid var(--rule);margin-bottom:6px}
.shots a{font:13px var(--mono);overflow-wrap:anywhere}
pre{font-size:13px;line-height:1.6;background:var(--wash);border-left:3px solid #c2c9c0;padding:12px 16px;max-height:480px;overflow:auto;white-space:pre-wrap;overflow-wrap:anywhere}
summary{cursor:pointer;font-weight:600}
mark,.during{background:#ffedab;color:#382e0c}
.during{margin-left:12px;font-size:12px;padding:1px 5px}
details{padding:10px 0;border-bottom:1px solid var(--rule)}
details>a{font-size:13px}
.details{margin:14px 0;color:var(--muted);font-size:13px}
.details b{color:var(--ink)}
@media(max-width:980px){
 .summary{grid-template-columns:minmax(0,1fr);gap:12px}
 aside{border:0;padding:0;display:flex;gap:15px}
 fieldset{flex:1;margin:0}
 legend{padding:0 0 4px}
 aside select{width:100%}
 .facets{display:none}
}
@media(min-width:981px){
 aside select{display:none}
 aside{position:sticky;top:12px;align-self:start;max-height:calc(100vh - 24px);overflow:auto}
}
h1+details{margin-top:18px;border-top:1px solid var(--rule)}
@media(max-width:740px){
 body>header,main,footer{width:92%}
 header{gap:8px}header time{order:3;width:100%}
 .head{gap:7px;margin:16px 0 10px}
 th{position:static}
 thead{display:none}
 tr:not([hidden]){display:flex;flex-wrap:wrap;align-items:baseline;gap:3px 13px;padding:11px 0;border-top:1px solid var(--rule)}
 td,td:not(.name){width:auto;padding:0;border:none;white-space:normal}
 tr.group:not([hidden]){padding:6px 0;background:#edf0eb}
 .group td:first-child{padding:0 6px;flex:1}
 .group td.num{padding:0 6px}
 .group td:empty{display:none}
 .summary .checks:before{content:"Results "}
 .summary td.metrics:not(.checks):before{content:"Recorded metrics "}
 .summary td.original:before{content:"Original status "}
 .summary tr[data-outcome] .num:not(.checks):before{content:"Time taken "}
 .name{order:-1;flex:0 0 100%;margin-bottom:4px}
 td.data{margin-left:auto}
 input{flex-basis:100%;max-width:none}
 .filters{gap:6px}
}
@media print{nav,.filters,aside{display:none}.summary{display:block}th{position:static}pre{max-height:none;overflow:visible}tr,.shots a{break-inside:avoid}}
"""

_FILTER = """
function updateTimes(rows,groups){
  const totals=new Map();
  for(const row of rows){
    if(row.hidden)continue;
    const {module,suite}=row.parentElement.dataset;
    for(const key of [module,suite]){
      if(!totals.has(key))totals.set(key,{time:null,passed:0,total:0});
      const sum=totals.get(key);
      sum.passed+=Number(row.dataset.passed||0);
      sum.total+=Number(row.dataset.total||0);
      if(row.dataset.seconds!==undefined)sum.time+=Number(row.dataset.seconds);
    }
  }
  for(const group of groups){
    const key=group.dataset.suite||group.dataset.module;
    group.hidden=!totals.has(key);
    if(group.hidden)continue;
    const {time:t,passed,total}=totals.get(key);
    let rate='—';
    if(total){
      let percent=Number((100*passed/total).toFixed(2));
      if(passed<total&&percent===100)percent='<100';
      if(passed&&percent===0)percent='<0.01';
      rate=passed.toLocaleString('en-US')+'/'+total.toLocaleString('en-US')+' ('+percent+'%)';
    }
    group.querySelector('.checks').textContent=rate;
    group.querySelector('.group .num:not(.checks)').textContent=t===null?'—':t>=1?t.toFixed(2)+' s':(t*1000).toFixed(1)+' ms';
  }
}
const form=document.querySelector('form'), rows=[...document.querySelectorAll('tr[data-outcome]')];
const search=form.querySelector('input'), facets=[...form.querySelectorAll('.facet')];
const groups=[...form.querySelectorAll('tbody')], suites=form.elements.suite;
const closed=new Set(), scope=document.getElementById('scope');
const filters=['q','target','outcome','kind','native','review'];
function selection(){
  const params=new URLSearchParams();
  for(const name of filters){
    const value=form.elements[name]?.value;
    if(value)params.set(name,value);
  }
  return params;
}
function trail(){
  const params=selection(), module=form.elements.module;
  scope.removeAttribute('aria-current');
  while(scope.nextElementSibling)scope.nextElementSibling.remove();
  let current=scope;
  for(const field of [module,suites]){
    if(!field.value)break;
    const link=document.createElement('a');
    link.textContent=field.selectedOptions[0].textContent.replace(/ [(][0-9]+[)]$/,'');
    params.set(field.name,field===module?field.value:field.value.slice(module.value.length+2));
    link.href='#'+params;
    scope.parentElement.append(link);
    current=link;
  }
  current.setAttribute('aria-current','page');
  return params.toString();
}
const key=g=>g.dataset.suite||g.dataset.module;
function fold(){
  for(const g of groups){
    const shut=closed.has(key(g));
    g.classList.toggle('folded',shut);
    g.classList.toggle('underFold',!!g.dataset.suite&&closed.has(g.dataset.module));
    g.querySelector('.toggle').setAttribute('aria-expanded',String(!shut));
  }
}
for(const g of groups)g.querySelector('.toggle').onclick=()=>{
  if(closed.has(key(g)))closed.delete(key(g));else closed.add(key(g));
  fold();
};
document.getElementById('collapse').onclick=()=>{groups.forEach(g=>closed.add(key(g)));fold()};
document.getElementById('expand').onclick=()=>{closed.clear();fold()};
function reveal(){
  closed.delete(form.elements.module.value);
  closed.delete(suites.value);
  fold();
}
function filter(){
  const m=form.elements.module.value;
  if(!m)suites.value='';
  for(const group of suites.querySelectorAll('optgroup')){
    group.hidden=!!m&&group.dataset.module!==m;
    if(group.hidden&&group.contains(suites.selectedOptions[0]))suites.value='';
  }
  const {target:t,suite:s,outcome:o,native,review,kind}=Object.fromEntries(new FormData(form));
  const term=search.value.trim().toLowerCase();
  let n=0;
  for(const row of rows){
    const group=row.parentElement.dataset;
    const matchNative=native==='warnings' ? row.dataset.warning : !native||native===row.dataset.native;
    row.hidden=!!((kind&&kind!==row.dataset.kind)||(review&&review!==row.dataset.review)||(t&&t!==row.dataset.target)||(m&&m!==group.module)||(s&&s!==group.suite)||
      (o&&o!==row.dataset.outcome)||!matchNative||!(group.suite+' '+row.dataset.node+' '+row.textContent).toLowerCase().includes(term));
    if(!row.hidden)n++;
  }
  updateTimes(rows,groups);
  for(const btn of facets)btn.setAttribute('aria-pressed',form.elements[btn.dataset.key].value===btn.value);
  document.getElementById('count').textContent=n+' of '+rows.length;
  document.getElementById('empty').hidden=n!==0;
}
function navigate(){
  const params=new URLSearchParams(location.hash.slice(1));
  for(const name of filters){
    const field=form.elements[name];
    if(field)field.value=params.get(name)||'';
  }
  const module=params.get('module')||'', suite=params.get('suite');
  form.elements.module.value=module;
  suites.value=suite ? module+'::'+suite : '';
  if(!form.elements.module.value)form.elements.module.value='';
  if(!suites.value)suites.value='';
  reveal();
  filter();
  trail();
}
function update(){
  filter();
  reveal();
  const hash=trail();
  history.replaceState(null,'',location.href.split('#')[0]+(hash?'#'+hash:''));
}
for(const btn of facets)btn.onclick=()=>{form.elements[btn.dataset.key].value=btn.value;update()};
form.oninput=e=>{
  if(e.target===suites&&suites.value)form.elements.module.value=suites.selectedOptions[0].parentElement.dataset.module;
  update();
};
form.onreset=()=>setTimeout(update,0);
form.onsubmit=e=>e.preventDefault();
window.onpageshow=window.onhashchange=navigate;
navigate();
"""

def _e(value):
    return escape(str(value))


def _link(path, label):
    return f'<a href="{quote(str(path))}">{_e(label)}</a>'


def _source_link(row, key, label):
    source = row.get(key)
    if not source:
        return ""
    url = source["url"]
    match = re.fullmatch(r"https://github\.com/[\w.-]+/[\w.-]+/blob/([0-9a-f]{40})/[\w./+-]+#L[1-9]\d*", url)
    rewind = url.startswith(("https://github.com/encodedpr/rewind-test-manager/blob/",
                             "https://github.com/encodedpr/reactos-rewind-tests/blob/"))
    revision = source.get("revision") if rewind else row.get("reactos_commit") or source.get("commit")
    if not match or match[1] != revision or "/../" in url:
        return ""
    return f'<a href="{_e(url)}" rel="noreferrer">{_e(label)}</a>'


def _duration(seconds):
    if seconds is None:
        return "—"
    return f"{seconds:.2f} s" if seconds >= 1 else f"{seconds*1000:.1f} ms"


def case_seconds(row):
    if row["outcome"] != "not_run":
        for key in ("worker_duration_s", "duration_s"):
            value = row.get(key)
            if type(value) in (int, float) and isfinite(value) and value >= 0:
                return value
    return None


def _checks(row):
    native = row.get("native") or {}
    counts = native.get("assertions")
    if native.get("counted") and check_rate(counts):
        return counts
    return {}


def _group_row(module, suite, rows, page="summary.html"):
    label = "Module" if suite is None else "Suite"
    title = _module(module) if suite is None else _suite(suite)
    url = quote(page) + "#module=" + quote(module)
    if suite is not None:
        url += "&amp;suite=" + quote(suite)
    rows = list(rows)
    counts = Counter()
    for row in rows:
        counts.update(_checks(row))
    rate = check_rate(counts) or "\u2014"
    times = [t for row in rows if (t := case_seconds(row)) is not None]
    total = _duration(sum(times) if times else None)
    return (f'<tr class="group {label.lower()}"><td colspan="3">'
            f'<button type="button" class="toggle" aria-expanded="true" aria-label="Toggle {_e(title)}"></button><small>{label}</small>'
            f'<a href="{url}">{_e(title)}</a></td><td class="num checks">{_e(rate)}</td>'
            f'<td class="num">{total}</td><td colspan="2"></td></tr>')


def _tone(status):
    if status in ("failed", "error", "crash", "timeout"):
        return "fail"
    if status == "passed":
        return "pass"
    return "skip"


def _label(status):
    return {"error": "errors", "not_run": "not run", "xfailed": "expected failures",
            "xpassed": "unexpected passes"}.get(status, status)


def _target(name):
    return {"host": "Host", "ws2003": "Server 2003", "reactos": "ReactOS",
            "reactos-amd64": "ReactOS AMD64", "unselected": "No target selected"}.get(name, name)


def _status(status):
    return f'<span class="status {_tone(status)}">{_e(status.replace("_", " ").capitalize())}</span>'


def script_source(script):
    digest = hashlib.sha256(script.encode("utf8")).digest()
    return "'sha256-" + base64.b64encode(digest).decode("ascii") + "'"


def _page(data, title, links, content, script="", style="", *, api=False, index="../index.html"):
    date = data["started_utc"][:19].replace("T", " ") + " UTC"
    connect = "connect-src 'self'; " if api else ""
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; {connect}style-src 'unsafe-inline'; script-src {script_source(script)}; img-src 'self' file:; base-uri 'none'; form-action 'none'">
<title>{_e(title)} · {PRODUCT}</title><style>{_STYLE}{style}</style></head>
<body><header>{wordmark(index)}<time>{_e(date)}</time><nav aria-label="Actions">{links}</nav></header>
<main>{content}</main><footer>{_e(data['run_id'])}</footer>
<script>{script}</script></body></html>"""


def check_rate(counts):
    if not isinstance(counts, dict):
        return None
    passed, total = counts.get("passed"), counts.get("executed")
    if not (type(passed) is int and type(total) is int and 0 <= passed <= total and total > 0):
        return None
    percent = f"{100 * passed / total:.2f}".rstrip("0").rstrip(".")
    if 0 < passed < total:
        percent = {"100": "<100", "0": "<0.01"}.get(percent, percent)
    return f"{passed:,}/{total:,} ({percent}%)"


def _assertions(counts, label="Native assertions", *, counted=True):
    if not counts:
        return ""
    rate = check_rate(counts) if counted else None
    numbers = f'<span><b>{_e(rate)}</b> passed</span>' if rate else ""
    keys = ("failed", "todo", "skipped") if rate else ("executed", "passed", "failed", "todo", "skipped")
    numbers += "".join(f'<span><b>{counts[key]:,}</b> {key}</span>' for key in keys)
    return f'<div class="details"><b>{_e(label)}</b>{numbers}</div>'


def _comparison(directory, compare):
    if not compare:
        return ""
    prior = compare["previous"]
    path = Path("..") / prior
    view = "summary.html" if (directory / path / "summary.html").is_file() else "summary.json"
    link = _link((path / view).as_posix(), prior)
    changes = [f'<li>{label} · <code>{_e(name)}</code></li>'
               for key, label in (("regressions", "Regression"), ("recoveries", "Recovery"))
               for name in compare[key]]
    if changes or compare["other_changes"]:
        text = (f'{len(compare["regressions"])} regressions, {len(compare["recoveries"])} recoveries, '
                f'{compare["other_changes"]} other changes')
    else:
        text = "No outcome changes"
    listing = "<ul>" + "".join(changes) + "</ul>" if changes else ""
    return f'<div class="compare"><strong>{text}</strong> since {link}{listing}</div>'


def _module(name):
    key = name.rsplit("/", 1)[-1].removesuffix(".py").removeprefix("test_")
    return "Applications" if key == "ahk" else key


def suite_name(row):
    if source := row.get("application") or row.get("legacy"):
        suite = source["suite"]
        if suite.startswith("ReactOS/"):
            return suite.split("/", 1)[1]
        return suite.rsplit("/", 1)[0]
    suite = row["suite"]
    if row["module"].endswith("test_ahk.py"):
        return {"TestClipboard": "clipboard", "TestPaint": "Paint"}.get(suite, suite)
    if row["module"].endswith("test_rostests.py"):
        return {"TestKernel32Wine": "kernel32_winetest", "TestKernel32API": "kernel32_apitest"}.get(
            suite, suite.removeprefix("Test_"))
    return suite.removeprefix("test_")


def case_name(row):
    name = row["test"].removeprefix("test_")
    if name.startswith("core_17526") and "test_core_wan.py::" in row["nodeid"]:
        return name + " (WAN)"
    if source := row.get("application") or row.get("legacy"):
        suite = source["suite"]
        if "/" in suite and not suite.startswith("ReactOS/"):
            return f'{name} [{suite.rsplit("/", 1)[1]}]'
    return name


def test_kind(row):
    """Keep the original pytest identity independent of the report grouping."""
    module = row.get("module", "").removeprefix("tests/test_").removesuffix(".py")
    if row.get("snapshot_kind") == "lab":
        return "Live regressions"
    if row.get("target") == "Historical replay":
        return "Offline replay"
    if module == "rostests" or row.get("native_selected"):
        suite = suite_name(row)
        if suite == "rewind_network":
            return "CORE regressions"
        if suite == "kmtest":
            return "Kernel tests"
        if suite.endswith("_winetest"):
            return "Wine tests"
        if suite.endswith("_apitest"):
            return "API tests"
        return "Other native"
    if module == "ahk" or row.get("application") or row.get("legacy"):
        return "Applications"
    if module in ("core_network", "core_wan") or re.match(r"test_core_[0-9]+", row.get("test", "")):
        return "CORE regressions"
    if module in ("router", "router_recovery", "dhcp_server"):
        return "Router"
    if module in ("install_wizard", "livedcd_wizard", "windows_smoke"):
        return "Installation"
    if module in ("router_load", "router_tcp", "wan_peers", "dhcp_client", "results_server",
                  "worker_view", "worker", "isolated", "merge_runs", "staging", "push", "live",
                  "summary", "case_links", "pool", "capture"):
        return "Rewind integration"
    if row.get("target", "host") != "host":
        return "Guest integration"
    return "Rewind unit"


def report_group(row):
    """Share one navigation hierarchy across current and archived pytest files."""
    module = row["module"]
    if module.startswith("results/"):
        return "Test harness", "Report fixtures"
    source = module.removeprefix("tests/test_").removesuffix(".py")
    if not module.startswith("tests/test_"):
        return module, row["suite"]
    name = row["test"].removeprefix("test_").partition("[")[0]
    if source == "rostests":
        if suite_name(row) == "rewind_network":
            return "Networking", "ConnectEx" if "17174" in name else "UDP"
        group = {"Kernel tests": "kmtests", "API tests": "apitests", "Wine tests": "winetests"}
        return group.get(test_kind(row), "rostests"), suite_name(row)
    if source == "ahk":
        return module, suite_name(row)
    if source == "router":
        if name in ("full_speed", "sustained"):
            return "Router", "Throughput"
        if name in ("fragmentation", "udp_mtu_fragments_and_cold_arp"):
            return "Router", "MTU and fragmentation"
        if name in ("tcp_exchange_both_ways", "socket_apps"):
            return "Router", "TCP and sockets"
        if name == "dhcp_stays_on_client_link":
            return "Router", "DHCP client"
        return "Router", "Forwarding"
    if source == "router_recovery":
        return "Router", "Recovery"
    if source == "dhcp_server":
        return "Router", "DHCP server"
    if source in ("core_wan", "core_network"):
        issue = name.split("_", 2)[1] if name.startswith("core_") else ""
        suite = {"10454": "Gateway routes", "14028": "DNS", "17174": "TCP and sockets",
                 "17521": "UDP", "17526": "UDP",
                 "18348": "DHCP client", "20130": "DHCP client", "20887": "Recovery"}
        return "Router", suite.get(issue, "Network regressions")
    if source in ("install_wizard", "livedcd_wizard", "windows_smoke"):
        return "Installation", source.replace("_", " ")
    peers = {"router_load": "Throughput peer", "router_tcp": "TCP peer",
             "dhcp_client": "DHCP peer", "wan_peers": "WAN peers"}
    return "Test harness", peers.get(source, source.replace("_", " "))


def _suite(suite):
    return "Standalone functions" if suite == "Functions" else suite.removeprefix("test_")


def _facet(key, label, groups):
    buttons, options = [], []
    all_label = f"All {label.lower()}"
    for name, counts in [("", {}), *groups.items()]:
        title = _target(name) if key == "target" else _module(name)
        title = _e(title or all_label)
        n = sum(counts.values()) if name else sum(sum(group.values()) for group in groups.values())
        options.append(f'<option value="{_e(name)}">{title} ({n})</option>')
        if key == "target" and name:
            breakdown = ", ".join(f'{v} {_label(k)}' for k, v in counts.items())
            title += f'<small>{_e(breakdown)}</small>'
        buttons.append(f'<button class="facet" type="button" data-key="{key}" value="{_e(name)}">'
                       f'<div>{title}</div><span>{n}</span></button>')
    return (f'<fieldset><legend>{label}</legend><div class="facets">{"".join(buttons)}</div>'
            f'<select name="{key}" aria-label="{label}">{"".join(options)}</select></fieldset>')


def _trail(data, *, row=None, page="summary.html"):
    part = page != "summary.html"
    batch = bool(data.get("runs")) or part or data["run_id"].startswith("run-global-")
    label = "Global summary" if batch else "Run summary"
    if data.get("mode") == "replay":
        label = "Historical replay"
    trail = f'<nav class="trail" aria-label="Breadcrumb"><a href="../index.html#after={quote(data["run_id"])}">All runs</a>'
    if part:
        trail += _link("summary.html", "Global summary")
        label = run_label(row or data) if (row or data).get("snapshot_kind") else "Run summary"
    if row is None:
        return trail + f'<a id="scope" href="{quote(page)}" aria-current="page">{_e(label)}</a></nav>'
    module, suite = row["module"], row["suite"]
    url = quote(page) + "#module=" + quote(module)
    return (trail + _link(page, label) + f'<a href="{url}">{_e(_module(module))}</a>'
            f'<a href="{url}&amp;suite={quote(suite)}">{_e(_suite(suite))}</a>'
            '<span aria-current="page">Test details</span></nav>')


def _history_link(data, row=None):
    scope = {"after": data["run_id"]}
    if row:
        for run in data.get("runs", []):
            if row["id"] in run["case_ids"]:
                scope["after"] = run["run_id"]
                break
        scope.update(target=row["target"], module=row["module"], test=row["nodeid"])
    links = f'<a href="../index.html#{_e(urlencode(scope))}">Test history</a>' if row else ""
    if not row and data.get("comparison"):
        scope.update(before=data["comparison"]["previous"], view="compare")
        links += f'<a href="../index.html#{_e(urlencode(scope))}">Compare with previous</a>'
    return links


def _table(label, groups):
    columns = ["passed", "failed", "error", "skipped", "xfailed", "xpassed", "not_run"]
    headings = "Passed | Failed | Errors | Skipped | XFail | XPass | Not run"
    lines = [f"| {label} | {headings} |", "| --- |" + " ---: |" * len(columns)]
    for name, counts in groups.items():
        lines.append(f"| {name} | " + " | ".join(str(counts.get(key, 0)) for key in columns) + " |")
    return lines


def _metrics(row):
    return " · ".join(f"{name} {value}" for name, value in row.get("metrics", {}).items())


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
        if "historical_status" in row:
            links.append("Original status " + row["historical_status"])
        if row.get("metrics"):
            links.append(_metrics(row))
        if links or row["outcome"] != "passed":
            details.append(f"- {row['id']} · {row['target']} · [`{row['nodeid']}`]({row['html']}) · "
                           f"{row['outcome']} · {runner_label(row)} " + " ".join(links))
    if details:
        lines.extend(["## Case details and evidence", "", *details])
    return "\n".join(lines) + "\n"


def summary_fields(cases, errors, exitstatus, *, empty=False):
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
    elif empty:
        status = "empty"
    elif exitstatus or totals["not_run"]:
        status = "incomplete"
    elif totals["skipped"] == len(cases):
        status = "skipped"
    elif set(totals) == {"passed", "skipped"}:
        status = "passed_with_skips"
    else:
        status = "passed" if set(totals) == {"passed"} else "mixed"
    return dict(status=status, exit_code=int(exitstatus), totals=totals, targets=targets,
                modules=modules, suites=suites, test_kinds=kinds, cases=cases, collection_errors=errors)


def guest_summary(data):
    """Recount a mixed session without changing the private report or its case IDs."""
    cases = [row for row in data["cases"] if row["target"] != "host"]
    if len(cases) == len(data["cases"]):
        return data
    if not cases:
        return None
    errors = data.get("collection_errors", [])
    code = data.get("exit_code", 0)
    if code == 1 and not errors and not any(r["outcome"] in ("error", "failed") for r in cases):
        code = 0
    return dict(data, **summary_fields(cases, errors, code))


def batch_links(runs):
    links = [_link(run["page"], f'{run_label(run)} · {len(run["case_ids"])} '
                   + ("test" if len(run["case_ids"]) == 1 else "tests")) for run in runs]
    return '<p class="details"><b>Runs in this batch</b>' + " ".join(links) + '</p>' if links else ""


def _summary(directory, data, groups):
    totals = data["totals"]
    keys = ("failed", "error", "passed", "skipped", "xfailed", "xpassed", "not_run")
    title = ", ".join(f"{totals[k]} {_label(k)}" for k in keys if totals.get(k)) or "No tests executed"
    if data["collection_errors"]:
        title = "Collection failed · " + title
    elif data["status"] == "incomplete":
        title = "Incomplete · " + title
    if data.get("mode") == "replay":
        title = "Historical replay · " + title
    content = [_trail(data, page=data.get("page", "summary.html")),
               f'<div class="head"><h1>{_e(title)}</h1><div class="elapsed">Elapsed {_duration(data.get("duration_s"))}</div></div>']
    for commit in data.get("reactos_commits", []):
        content.append(f'<p class="details">ReactOS commit <code>{_e(commit)}</code></p>')
    for name, reason in data.get("blocked_modules", {}).items():
        content.append(f'<p class="details"><b>Blocked · {_e(name)}</b> {_e(reason)}</p>')
    bars = "".join(f'<i class="{_tone(k)}" style="flex:{totals[k]}"></i>' for k in keys if totals.get(k))
    content.append(f'<div aria-hidden="true" class="track">{bars}</div>')
    content.append(_comparison(directory, data.get("comparison")))
    if data.get("runs"):
        content.append(batch_links(data["runs"]))
    if data.get("sources"):
        links = " · ".join(_link(path, Path(path).parent.name) for path in data["sources"])
        content.append(f'<details class="compare"><summary>Source reports</summary>{links}</details>')
    if data.get("review_baseline"):
        content.append('<p class="compare">Rerun of failed tests from ' +
                       _link(data["review_baseline"], "the original run") +
                       '. Filter by finding to inspect the evidence for each classification.</p>')
    content.append(_assertions(data["assertions"]))
    native = data.get("native_summary")
    if native:
        native_labels = {k: _e(k.replace("_", " ").capitalize()) for k in native["outcomes"]}
        breakdown = "".join(f'<span>{native_labels[k]} <b>{v:,}</b></span>'
                            for k, v in native["outcomes"].items())
        content.append(f'<div class="details"><b>Native cases</b>{breakdown}</div>')
        content.append(f'<p class="compare">{native["counted"]:,} of {native["selected"]:,} native cases '
                       f'contributed counts · Cases with warnings {native["warning_cases"]:,}</p>')
    for path in data["collection_errors"]:
        content.append('<p class="compare">' + _link(path, "Collection error") + '</p>')
    content.append('<form class="summary"><aside>')
    content.append(_facet("target", "Targets", data["targets"]))
    if kinds := data.get("test_kinds"):
        content.append('<label>Test type<select name="kind" style="display:block;width:100%;margin:4px 0 16px">'
                       '<option value="">All types</option>')
        for kind, outcomes in sorted(kinds.items()):
            content.append(f'<option value="{_e(kind)}">{_e(kind)} ({sum(outcomes.values())})</option>')
        content.append('</select></label>')
    modules = {}
    for (module, suite), rows in groups.items():
        modules.setdefault(module, {})[suite] = len(rows)
    content.append(_facet("module", "Modules", modules))
    content.append("""</aside><section><div class="filters">
<input type="search" name="q" aria-label="Search tests" placeholder="Find a test" autocomplete="off">
<select name="suite" aria-label="Suite"><option value="">All suites</option>""")
    for module, group in sorted(modules.items(), key=lambda item: _module(item[0]).casefold()):
        content.append(f'<optgroup label="{_e(_module(module))}" data-module="{_e(module)}">')
        for suite, count in sorted(group.items(), key=lambda item: _suite(item[0]).casefold()):
            content.append(f'<option value="{_e(module)}::{_e(suite)}">{_e(_suite(suite))} ({count})</option>')
        content.append('</optgroup>')
    content.append('</select><select name="outcome" aria-label="Outcome"><option value="">All outcomes</option>')
    for key in keys:
        if totals.get(key):
            content.append(f'<option value="{key}">{_label(key).capitalize()} ({totals[key]})</option>')
    if native:
        content.append('</select><select name="native" aria-label="Native result"><option value="">All native results</option>')
        for key, count in native["outcomes"].items():
            content.append(f'<option value="{_e(key)}">{native_labels[key]} ({count})</option>')
        content.append(f'<option value="warnings">Warnings ({native["warning_cases"]})</option>')
    findings = Counter(r["review"]["group"] for r in data["cases"] if "review" in r)
    if findings:
        content.append('</select><select name="review" aria-label="Finding"><option value="">All findings</option>')
        for key, count in findings.most_common():
            content.append(f'<option value="{_e(key)}">{_e(key)} ({count})</option>')
    replay = data.get("mode") == "replay"
    if replay:
        note = "Replay checks validate saved evidence. Original status and measurements describe the earlier experiment."
        status, target, results, elapsed = "Replay check", "Original status", "Recorded metrics", "Replay time"
    else:
        note = "Results show passed checks / executed checks. Group totals follow filters. Parallel test times can overlap."
        status, target, results, elapsed = "Status", "Target", "Results", "Time taken"
    content.append(f"""</select><button type="reset">Reset</button><button type="button" id="collapse">Collapse all</button>
<button type="button" id="expand">Expand all</button><output id="count"></output></div>
<p class="compare">{note}</p>
<table aria-label="Test results"><thead><tr><th>{status}</th><th>Test</th><th>{target}</th><th class="num">{results}</th>
<th class="num">{elapsed}</th><th>Evidence</th><th>Data</th></tr></thead>""")
    for module, suites in modules.items():
        content.append(f'<tbody data-module="{_e(module)}">')
        content.append(_group_row(module, None, (r for s in suites for r in groups[module, s]), data.get("page", "summary.html")))
        content.append('</tbody>')
        for suite in suites:
            rows = groups[module, suite]
            content.append(f'<tbody data-module="{_e(module)}" data-suite="{_e(module)}::{_e(suite)}">')
            content.append(_group_row(module, suite, rows, data.get("page", "summary.html")))
            content.extend(_test_rows(rows, replay=replay))
            content.append('</tbody>')
    content.append('</table><p id="empty" hidden>No matching tests.</p></section></form>')
    links = _history_link(data) + _link("summary.json", "Batch JSON" if data.get("case_ids") else "JSON")
    if not data.get("case_ids"):
        links += _link("summary.md", "Markdown")
    if (directory / "workers.json").is_file():
        links += _link("workers.json", "VM settings")
    return _page(data, title, links, "".join(content), _FILTER)


def _test_rows(rows, *, replay=False):
    for row in rows:
        attrs = " ".join(f'data-{k}="{_e(row[k])}"' for k in ("target", "outcome"))
        attrs += f' data-kind="{_e(row.get("test_kind", ""))}" data-node="{_e(row["nodeid"])}"'
        seconds = case_seconds(row)
        if seconds is not None:
            attrs += f' data-seconds="{seconds}"'
        name, bracket, params = case_name(row).partition("[")
        page = row["html"]
        label = _e(name) + (f'<span>[{_e(params)}</span>' if bracket else "")
        subtitle = _e(row.get("reason") or row.get("native", {}).get("name", ""))
        if native := row.get("native"):
            category = native["category"]
            attrs += f' data-native="{_e(category)}"'
            if category != row["outcome"]:
                subtitle = _e(category.replace("_", " ").capitalize())
            if native["warnings"]:
                attrs += ' data-warning="1"'
                subtitle += ' · <strong class="skip">Warning</strong>'
        elif row.get("native_selected"):
            attrs += ' data-native="no_result"'
        if review := row.get("review"):
            attrs += f' data-review="{_e(review["group"])}"'
            subtitle = _e(review["group"])
        counts = _checks(row)
        rate = check_rate(counts) or "\u2014"
        if counts:
            attrs += f' data-passed="{counts["passed"]}" data-total="{counts["executed"]}"'
            if category == "earlier_failure":
                subtitle += " \u00b7 Final summary"
        if replay:
            original = _status(row["historical_status"]) if "historical_status" in row else "—"
            target = f'<td class="original">{original}</td>'
            result = f'<td class="metrics">{_e(_metrics(row) or "—")}</td>'
        else:
            target = f'<td>{_e(_target(row["target"]))}</td>'
            metrics = _metrics(row) if row.get("metrics") else ""
            classes = "num checks metrics" if metrics else "num checks"
            result = f'<td class="{classes}">{_e(metrics or rate)}</td>'
        yield f"""<tr {attrs}><td>{_status(row['outcome'])}</td>
<td class="name"><a href="{quote(page)}">{label}</a><small>{subtitle}</small><small>{_e(runner_label(row))}</small></td>
{target}{result}<td class="num">{_duration(seconds)}</td>
<td class="data">{_link(page, 'Details')}</td><td class="data">{_link(row['json'],'JSON')}</td></tr>"""


def _log_preview(path, offsets):
    def text(chunk):
        return _e(chunk.decode("utf-8", "backslashreplace").replace("\0", "\\0"))

    start, stop = offsets or (0, 0)
    # Keep the first test message visible even after a long boot.
    limit = 131072 if path.name == "com1-case.log" else 16384
    offset = start if start > 256 and path.stat().st_size > limit else 0
    with path.open("rb") as stream:
        stream.seek(offset)
        block = stream.read(limit + 1)
    more = f" · Preview limited to {limit // 1024} KiB" if len(block) > limit else ""
    block = block[:limit]
    if not offsets or start == stop:
        return more, text(block) or "(empty)"
    start, stop = start - offset, stop - offset
    note = '<span class="during">During test</span>' + (" · Earlier output omitted" if offset else "")
    marked = text(block[:start]) + "<mark>" + text(block[start:stop]) + "</mark>" + text(block[stop:])
    return note + more, marked


_WORKER_LINK = "if(['http:','https:'].includes(location.protocol))document.getElementById('worker').hidden=false;"


def _case(directory, data, rows, index):
    row = rows[index]
    name = case_name(row)
    page = next((run["page"] for run in data.get("runs", []) if row["id"] in run["case_ids"]), "summary.html")
    links = _history_link(data, row) + _link(page, "All tests")
    if index:
        links += _link(rows[index - 1]["html"], "Previous test")
    if index + 1 < len(rows):
        links += _link(rows[index + 1]["html"], "Next test")
    links += _link(row["json"], "JSON")
    script = ""
    job, worker = row.get("job_id"), row.get("worker")
    number = row.get("live_id", row.get("id"))
    if (isinstance(job, str) and re.fullmatch("[0-9a-f]{64}", job)
            and isinstance(worker, str) and re.fullmatch("guest-[0-9]{2}", worker)
            and type(number) is int and number > 0):
        links += f'<a hidden id="worker" href="/workers/{job}/{worker}/{number}">Worker console</a>'
        script = _WORKER_LINK
    content = _trail(data, row=row, page=page) + f"""<div class="details">{_status(row['outcome'])}<b>{_e(_target(row['target']))}</b>
    {_e(row.get("test_kind", ""))}<span>Time taken {_duration(case_seconds(row))}</span></div>
    <h1><code>{_e(name)}</code></h1>"""
    content += f'<p class="details">{"VM settings" if row.get("runner") else "Environment"} <b>{_e(runner_label(row))}</b></p>'
    if row.get("target") == "Live guest" and row.get("reason"):
        content += f'<p class="details">{_e(row["reason"])}</p>'
    if "historical_status" in row:
        content += f'<p class="details">Original status {_status(row["historical_status"])}</p>'
    if row.get("metrics"):
        content += f'<p class="details">Recorded metrics <code>{_e(_metrics(row))}</code></p>'
    if row.get("reactos_commit"):
        content += f'<p class="details">ReactOS commit <code>{_e(row["reactos_commit"])}</code></p>'
    for key, label in (("test_source", "Test entry"), ("failure_source", "Failed check"),
                       ("related_source", "Related code")):
        if src := row.get(key):
            desc = f'{src.get("function", "")} {src["path"]}#L{src["line"]}'.strip()
            if anchor := _source_link(row, key, desc):
                content += f'<p class="details">{label} <code>{anchor}</code></p>'
    if review := row.get("review"):
        previous = _link(review["previous"], "Original failure")
        content += (f'<div class="section"><h2>{_e(review["group"])}</h2>'
                    f'<p>{_e(review["note"])}</p>{previous}</div>')
    if row.get("worker"):
        content += f'<p class="details">Worker <code>{_e(row["worker"])}</code></p>'
    if row.get("guest_stop"):
        content += f'<p class="fail">{_e(row["guest_stop"])}</p>'
    if source := row.get("application") or row.get("legacy"):
        content += (f'<p class="details">Original case <code>{_e(source["suite"])} / {_e(source["case"])}</code>'
                    f'<span>ahk_tests <code>{_e(source["revision"])}</code></span></p>')
    native = row.get("native")
    if native:
        content += f'<div class="section"><h2>Native result · {_status(native["outcome"])}</h2>'
        if "command" in row:
            content += f'<code>{_e(row["command"])}</code>'
        content += f'<p>{_e(native["detail"])}</p><code>{_e(native["build"])} · exit {_e(native["exit_code"])}</code></div>'
        for message in native["warnings"]:
            content += f'<p class="skip"><b>Warning</b> · {_e(message)}</p>'
        counts = native["assertions"]
        if native["counted"]:
            label = "Final summary" if native["category"] == "earlier_failure" else "Native assertions"
            content += _assertions(counts, label)
        if native["summaries"] and (len(native["summaries"]) > 1 or not native["counted"]):
            content += '<details><summary>Observed summaries in output order</summary>'
            for i, observed in enumerate(native["summaries"], 1):
                label = "Counted" if i == len(native["summaries"]) and native["counted"] else "Excluded"
                content += _assertions(observed["assertions"], f'{i}. {observed["name"]} · {label}', counted=False)
            content += '</details>'
    if row["screenshots"]:
        content += '<section class="section"><h2>Screenshots</h2><div class="shots">'
        for path in row["screenshots"]:
            title = _e(Path(path).stem)
            url = quote(path)
            content += f'<a href="{url}"><img loading="lazy" src="{url}" alt="{title}">{title}</a>'
        content += '</div></section>'
    logs = {"detail": "Test details", "steps": "Test steps", "raw_stdout": "Guest stdout",
            "raw_stderr": "Guest stderr", "serial": "Guest debug (COM1)",
            "debug": "Host debug", "list_stderr": "Listing stderr",
            "stdout": "Pytest stdout", "stderr": "Pytest stderr"}
    if "artifacts" in row:
        content += '<p class="section">' + _link(row["artifacts"], "Run artifacts") + '</p>'
    for key, label in logs.items():
        if key not in row:
            continue
        path = row[key]
        if key in ("raw_stderr", "list_stderr") and not (directory / path).stat().st_size:
            continue
        note, preview = _log_preview(directory / path, row.get("during_test", {}).get(key))
        link = _link(path, "Open full file")
        content += f'<details open id="{key}"><summary>{label}</summary>{link}{note}<pre>{preview}</pre></details>'
    return _page(data, name, links, content, script)


def run_label(run):
    if run["target"] in ("unselected", "router (unresolved)"):
        return "No target selected"
    kind = run["snapshot_kind"]
    name = {"native": "Native", "installed": "Installed", "unverified": "Snapshot unknown", "host": "Host checks", "lab": "Lab"}.get(kind, kind)
    if kind == "host":
        return name
    snapshot = run.get("snapshot_id") or ""
    short = " · " + snapshot[:10] if re.fullmatch("[0-9a-f]{64}", snapshot) else ""
    return f'{run.get("os_version") or _target(run["target"])} · {name}{short}'


def case_groups(data):
    order = {"failed": 0, "error": 0, "passed": 2}
    groups = {}
    for row in sorted(data["cases"], key=lambda r: order.get(r["outcome"], 1)):
        module, suite = report_group(row)
        rows = groups.setdefault((module, suite), [])
        rows.append(dict(row, module=module, suite=suite))
    return groups


def report_pages(directory, data):
    groups = case_groups(data)
    for rows in groups.values():
        for index, row in enumerate(rows):
            yield row["html"], _case(directory, data, rows, index)
    for run in data.get("runs", []):
        ids = set(run["case_ids"])
        selected = {k: [r for r in rows if r["id"] in ids] for k, rows in groups.items()}
        scoped = dict(run, cases=[r for r in data["cases"] if r["id"] in ids])
        yield run["page"], _summary(directory, scoped, {k: v for k, v in selected.items() if v})
    yield "summary.html", _summary(directory, data, groups)


def render(directory, data):
    for name, page in report_pages(directory, data):
        with (directory / name).open("x", encoding="utf-8", newline="") as output:
            output.write(page)
