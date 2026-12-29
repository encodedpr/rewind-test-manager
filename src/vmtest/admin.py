"""Private worker settings shared by the viewer and the push worker."""
import hashlib
import hmac
import json
import os
import re
import shutil
import tempfile
import tomllib
from datetime import datetime, timezone
from getpass import getpass
from pathlib import Path

from .config import REPO_ROOT
from .html_report import _page
from . import job_control, worker_view

AUTH = Path("web/auth/admin.hash")
CONFIG = Path("settings/worker.json")
WORKSPACE = r"build/jobs(?:-[a-z0-9][a-z0-9_-]{0,31})?"
MIRROR = r"(?:reactos\.git|mirrors/[a-z0-9][a-z0-9_-]{0,31}\.git)"
LIMITS = {
    "workers": ("Parallel VMs", 1, 99),
    "build_cpus": ("Build CPUs", 1, 64),
    "build_memory": ("Build RAM (GiB)", 2, 64),
    "test_cpus": ("Test CPUs", 1, 64),
    "test_memory": ("Test RAM (GiB)", 2, 64),
    "build_jobs": ("Compile jobs (0 = CPUs)", 0, 64),
    "fail_limit": ("Ninja failure limit", 1, 100),
    "retain_builds": ("Keep newest builds", 1, 999),
}
HARDWARE = ("cpus", "memory_mb", "scratch_mib")
SYSTEMS = {"reactos": "ReactOS i386", "ros-amd64": "ReactOS AMD64", **job_control.WINDOWS}
MAX_TARGETS = 8


NATIVE = {
    "cpus": ("vCPUs per VM", 1, 8),
    "memory_mb": ("RAM per VM (MiB)", 256, 3072),
    "scratch_mib": ("FAT32 scratch (MiB)", 512, 32768),
    "boot_timeout_s": ("Boot", 10, 1800),
    "guest_timeout_s": ("Guest", 1, 3600),
    "case_timeout_s": ("Host deadline", 2, 7200),
    "slow_guest_timeout_s": ("Slow guest", 1, 3600),
    "slow_case_timeout_s": ("Slow host deadline", 2, 7200),
}


def upgrade(cfg, arch):
    # The original flat worker file is migrated in memory until the first save.
    if isinstance(cfg, dict) and set(cfg) == (LIMITS.keys() - {"build_jobs", "fail_limit", "retain_builds"}
                                            | NATIVE.keys() | {"workspace", "mirror"}):
        cfg = cfg.copy()
        hardware = {k: cfg.pop(k) for k in HARDWARE}
        active = "ros-amd64" if arch == "amd64" else "reactos"
        cfg.update(build_jobs=0, fail_limit=12, retain_builds=5, notify="off", push_target=active,
                   targets={os_id: dict(os=os_id, enabled=os_id == active,
                                        **({} if os_id in job_control.WINDOWS else hardware)) for os_id in SYSTEMS})
    if isinstance(cfg, dict) and isinstance(cfg.get("targets"), dict):
        for target in cfg["targets"].values():
            if isinstance(target, dict) and target.get("os") in tuple(SYSTEMS):
                if target["os"] not in job_control.WINDOWS:
                    target.setdefault("snapshot_policy", "golden")
                if "tests" not in target:
                    apps = target.pop("apps", True) if target["os"] == "reactos" else True
                    target["tests"] = job_control.default_tests(target["os"], apps)
                elif target["os"] == "w2k3" and isinstance(target["tests"], dict):
                    modules = target["tests"].get("modules")
                    if isinstance(modules, dict):
                        modules.setdefault("wine", False)
                        modules.setdefault("api", False)
                elif target["os"] not in job_control.WINDOWS and isinstance(target["tests"], dict):
                    modules = target["tests"].get("modules")
                    if isinstance(modules, dict):
                        full = all(modules.get(k) for k in job_control.NATIVE_MODULES)
                        modules.setdefault("lab", full)
                        if target["os"] == "ros-amd64":
                            modules.setdefault("apps", full)
    return cfg


def profile():
    profiles = tomllib.loads((REPO_ROOT / "rostests.toml").read_text(encoding="utf8"))
    arch = os.getenv("VMTEST_ARCH", "i386")
    return profiles["rostests"] | profiles.get(arch, {}) | dict(arch=arch)


def defaults():
    native = profile()
    limits = dict(workers="4", build_cpus="4", build_memory="12g", test_cpus="6", test_memory="8g")
    values = {k: int(os.getenv("VMTEST_" + k.upper(), v).lower().removesuffix("g")) for k, v in limits.items()}
    return upgrade(dict(values, mirror="reactos.git", workspace="build/jobs",
                        **{k: native[k] for k in NATIVE}), native["arch"])


def _bounds(cfg, fields):
    for key in fields:
        label, low, high = (LIMITS | NATIVE)[key]
        if type(cfg[key]) is not int or not low <= cfg[key] <= high:
            raise ValueError(f"{label} must be a whole number from {low} to {high}.")


def validate(cfg):
    numbers = LIMITS.keys() | (NATIVE.keys() - set(HARDWARE))
    if not isinstance(cfg, dict) or set(cfg) != numbers | {"mirror", "workspace", "targets", "push_target", "notify"}:
        raise ValueError("Expected the complete worker settings")
    _bounds(cfg, numbers)
    if cfg["notify"] not in ("off", "all", "failures"):
        raise ValueError("Invalid notification policy.")
    profiles, active = cfg["targets"], cfg["push_target"]
    if not isinstance(profiles, dict) or len(profiles) > MAX_TARGETS:
        raise ValueError(f"Use at most {MAX_TARGETS} profiles.")
    for name, target in profiles.items():
        if not re.fullmatch("[a-z][a-z0-9_-]{0,23}", name) or not isinstance(target, dict):
            raise ValueError("Use a lowercase profile ID of up to 24 characters.")
        if type(target.get("enabled")) is not bool or target.get("os") not in tuple(SYSTEMS):
            raise ValueError("Invalid target or enabled state.")
        hardware = () if target["os"] in job_control.WINDOWS else HARDWARE
        if hardware and target.get("snapshot_policy") not in ("golden", "worker"):
            raise ValueError("Choose golden or per-worker snapshots.")
        options = {"os", "enabled", *hardware} | ({"snapshot_policy"} if hardware else set())
        options.add("tests")
        job_control.validate_tests(target.get("tests"), target["os"])
        if not hardware and target["enabled"]:
            tests = target["tests"]
            if (target["os"] != "w2k3" or tests["modules"]["wine"] or tests["modules"]["api"]
                    or any(on and name.endswith(".exe") for name, on in tests["suites"].items())):
                raise ValueError("This Windows profile needs a compatible runner and verified media.")
        if set(target) != options:
            raise ValueError("Unexpected target options.")
        _bounds(target, hardware)
        if hardware and target["enabled"] and cfg["workers"] * target["memory_mb"] >= cfg["test_memory"] * 1024:
            raise ValueError(f"Increase test RAM for {name} to leave room for QEMU and the runner.")
    if not isinstance(active, str) or active and (active not in profiles or not profiles[active]["enabled"]
                                                  or profiles[active]["os"] in job_control.WINDOWS):
        raise ValueError("Choose an enabled ReactOS profile for pushes or pause the queue.")
    for key, pattern in (("mirror", MIRROR), ("workspace", WORKSPACE)):
        if not isinstance(cfg[key], str) or not re.fullmatch(pattern, cfg[key]):
            raise ValueError(f"Invalid {key} path. Use the directory format shown.")
    for prefix in ("", "slow_"):
        if cfg[prefix + "case_timeout_s"] <= cfg[prefix + "guest_timeout_s"]:
            raise ValueError("Each host deadline must exceed its guest timeout.")
    return cfg


def load(root=Path("."), arch=None):
    data = json.loads((root / CONFIG).read_bytes())
    return validate(upgrade(data, arch or os.getenv("VMTEST_ARCH", "i386")))


def inventory():
    builds = []
    for folder in Path("build").glob("jobs*"):
        if not re.fullmatch(WORKSPACE, folder.as_posix()) or folder.resolve() != folder.absolute():
            continue
        for base in (folder, folder / "amd64"):
            if not base.is_dir() or base.is_symlink():
                continue
            for path in base.iterdir():
                if re.fullmatch("[0-9a-f]{40}", path.name) and not path.is_symlink() and path.is_dir():
                    builds.append(dict(path=path.as_posix(), modified=int(path.stat().st_mtime)))
    return sorted(builds, key=lambda b: b["modified"], reverse=True)


def write(path, data):
    with tempfile.TemporaryDirectory(dir=path.parent) as directory:
        draft = Path(directory, "new")
        draft.write_bytes(data)
        draft.chmod(0o600)
        draft.replace(path)


def publish_runtime():
    # Only the checked-in profile and named service options belong in the viewer.
    path = Path("status/runtime.json")
    mirrors = [Path("reactos.git"), *sorted(Path("mirrors").glob("*.git"))]
    runtime = dict(rostests=profile(), compiler_tmp_gib=int(os.getenv("VMTEST_COMPILER_TMP_GIB", "0")),
                   builds=inventory(), available_gib=shutil.disk_usage(".").free >> 30,
                   webhook_configured=Path("web/notify.json").is_file(),
                   mirrors=[p.as_posix() for p in mirrors if re.fullmatch(MIRROR, p.as_posix())
                            and p.resolve() == p.absolute() and (p / "HEAD").is_file()],
                   free_kib=int(os.getenv("VMTEST_FREE_KIB", "52428800")),
                   builder_image=os.getenv("VMTEST_BUILDER_IMAGE", "ros-vm-builder:i386"),
                   root=str(Path.cwd()), network="none")
    data = json.dumps(runtime, indent=2).encode()
    if not path.exists() or path.read_bytes() != data:
        write(path, data)
    path = Path("status/catalogs.json")
    data = json.dumps(job_control.catalogs(runtime["builds"]), separators=(",", ":")).encode()
    if not path.exists() or path.read_bytes() != data:
        write(path, data)


def verifier(password, salt):
    return salt + hashlib.scrypt(password.encode(), salt=salt, n=2**17, r=8, p=1, maxmem=192 << 20)


def setup(password):
    if not 16 <= len(password) <= 256:
        raise ValueError("Use a password of 16 to 256 characters")
    for path in (AUTH, CONFIG):
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not CONFIG.exists():
        write(CONFIG, json.dumps(validate(defaults()), indent=2).encode())
    publish_runtime()
    write(AUTH, verifier(password, os.urandom(16)))


def diagnostics(root, repository):
    rows, protected, jobs = [], set(), []
    receipts = sorted(worker_view._receipts(root / "queue", repository, None),
                      key=lambda row: row[0].stat().st_mtime_ns, reverse=True)
    for path, record in receipts:
        key = path.stem
        stage = worker_view._tail(worker_view._safe(root / "status", key + ".txt"))
        if not worker_view.terminal(stage):
            protected.add(record["sha"])
            if path.with_suffix(".cancel").is_file():
                stage = "Cancelling"
        if path.parent == root / "queue":
            pin = worker_view._safe(root / "status", key + ".profile.json")
            jobs.append(dict(id=key, sha=record["sha"], branch=record["branch"], stage=stage or "Queued",
                             received=record["received"], done=worker_view.terminal(stage),
                             legacy=bool(stage and not pin and not worker_view.terminal(stage)),
                             profile=json.loads(pin.read_bytes())["profile"] if pin else record.get("profile"),
                             selected=(len(record.get("nodes") or []) + len(record.get("app_nodes") or []))
                             or ("Apps" if record.get("apps_only") else "Custom" if record.get("custom") else 0),
                             push="source" not in record))
        if len(rows) >= 20:
            continue
        text = ""
        for directory, suffix in (("status", ".jsonl"), ("logs", ".log"), ("status", ".notify")):
            source = worker_view._safe(root / directory, key + suffix)
            if source and source.stat().st_size <= 2 << 20:
                with source.open("rb") as stream:
                    text += b"".join(worker_view.build_lines(stream))[-8192:].decode("utf8", "replace") + "\n"
            elif source:
                text += "Large log omitted. Inspect it on the server.\n"
        rows.append(dict(id=key, sha=record["sha"], stage=stage or "Queued", text=text,
                         build=bool(worker_view.build_log(root / "queue", repository, key))))
    positions = {p.stem: i for i, p in enumerate(job_control.waiting(root / "queue", repository), 1)}
    for job in jobs:
        job["position"] = positions.get(job["id"])
    return rows, protected, jobs


def settings(root, repository, data, results=None):
    stored = (root / AUTH).read_bytes()
    password = data.get("password") if isinstance(data, dict) else None
    if (not isinstance(password, str) or not 1 <= len(password) <= 256 or len(stored) != 80
            or not hmac.compare_digest(stored, verifier(password, stored[:16]))):
        return 403, {"error": "Admin password rejected."}
    status = root / "status"
    digest = hashlib.sha256((status / "installed.sha256").read_bytes()).hexdigest()
    runtime = json.loads((status / "runtime.json").read_bytes())
    current = load(root, runtime["rostests"]["arch"])
    index = json.loads((status / "catalogs.json").read_bytes())
    index["systems"] = {os_id: job_control.default_tests(os_id) for os_id in SYSTEMS}
    index["apps"] = {key: "exe" in row for key, row in job_control.app_catalog().items()}
    response = None
    if set(data) == {"password", "command"}:
        try:
            response = job_control.command(root, results, repository, current, index, data["command"], write)
        except ValueError as error:
            return 400, {"error": str(error)}
    logs, protected, jobs = diagnostics(root, repository)
    if set(data) == {"password", "settings", "previous"}:
        if current != data["previous"]:
            return 409, {"error": "Settings changed elsewhere. Lock and reopen to reload."}
        try:
            current = validate(data["settings"])
            if any(t["enabled"] and t["os"] in job_control.WINDOWS for t in current["targets"].values()):
                raise ValueError("Windows profiles are not provisioned on this server.")
        except ValueError as error:
            return 400, {"error": str(error)}
        if current["mirror"] not in runtime["mirrors"]:
            return 400, {"error": "Select an installed Git mirror."}
        if current["notify"] != "off" and not runtime.get("webhook_configured"):
            return 400, {"error": "Configure the worker webhook first."}
        if len(json.dumps(current)) > 60000:
            return 400, {"error": "Too many individual exceptions. Use module defaults."}
        write(root / CONFIG, json.dumps(current, indent=2).encode())
    elif not response and set(data) != {"password"}:
        return 400, {"error": "Invalid request."}
    builds = runtime.pop("builds", [])
    active = (status / "active").exists()
    candidates = [b for b in builds[current["retain_builds"]:] if b["path"].split("/")[-1] not in protected]
    selected = current["targets"].get(current["push_target"], {})
    native = current | selected
    runtime["rostests"].update({k: native[k] for k in NATIVE if k in native}, max_parallel=current["workers"],
                               native_dirs=[], screenshot_on_failure=False, accel="tcg", vboxmanage="")
    if selected:
        arch = "amd64" if selected["os"] == "ros-amd64" else "i386"
        runtime["rostests"].update(arch=arch, cpu="qemu64" if arch == "amd64" else "qemu32",
                                   qemu="qemu-system-x86_64" if arch == "amd64" else "qemu-system-i386")
    return 200, dict(settings=current, runtime=runtime, repository=repository, deployment=digest,
                     active=active, logs=logs, jobs=jobs, catalogs=index, response=response,
                     history=sorted(job_control.completed(results, root / "queue"),
                                    key=lambda r: int(r["version"]), reverse=True),
                     cleanup=dict(total=len(builds), candidates=[] if active else candidates))


def page():
    def fields(keys):
        output = ""
        for key in keys:
            label, lo, hi = (LIMITS | NATIVE)[key]
            output += f'<label>{label}<input required type="number" min="{lo}" max="{hi}" name="{key}"></label>'
        return output

    systems = "".join(f'<option value="{k}">{v}</option>' for k, v in SYSTEMS.items())
    body = f"""
<div class="head"><h1>Administration</h1><button id="lock" hidden>Lock</button></div>
<details id="jobs" open hidden><summary>Jobs</summary>
<form id="manage" method="post">
<p id="queueInfo" class="quiet"></p>
<div class="grid"><label>Action<select id="action"><option value="start">Start job</option>
<option value="retry">Retry job</option><option value="failed">Rerun failed tests</option>
<option value="cancel">Stop job</option>
<option value="up">Move up</option><option value="down">Move down</option>
<option value="delete">Delete past run</option><option value="refresh">Refresh jobs</option></select></label>
<label id="profileLabel">Saved target<select id="jobTarget"></select></label></div>
<label id="commitLabel">Commit from a received push<select id="commit"></select></label>
<div id="removeRun" hidden>
<label>Completed run<select id="pastRun"></select></label>
<p><a id="reviewRun">Review report</a> <span id="removeNote"></span></p></div>
<div id="past" hidden><label>Job<select id="parentJob"></select></label>
<p><a id="jobDetails">Job details</a> <span id="jobNote"></span></p></div>
<div id="selection">
<label>Test scope<select id="scope"><option value="all">Target defaults</option>
<option value="pick">Select native suites or individual tests</option><option value="apps">Python Apps only</option>
<option value="custom">Choose modules and suites</option></select></label>
<div id="jobModules" class="modules" hidden></div>
<p id="coverage" class="quiet"></p>
<div id="picker" hidden><div class="grid paths">
<label>Suite<select id="suite"></select></label>
<label>Filter by suite or test<input id="filter" type="search" placeholder="kernel32, kmtest, CreateFile…"></label></div>
<div class="actions"><button type="button" id="include">Select matches</button>
<button type="button" id="exclude">Clear matches</button><span id="counts" role="status"></span></div>
<div id="testList"></div></div></div>
<div class="actions"><label>Confirm with admin password<input type="password" id="jobPass" required maxlength="256"
 autocomplete="current-password"></label><button type="submit" id="apply">Start job</button></div>
<p id="jobStatus" role="status"></p></form></details>
<form id="editor" method="post">
<fieldset id="options" disabled hidden>
<p id="origin"></p>
<details><summary>VM targets <span id="count"></span></summary>
<label>Automatic builds<select name="push_target" id="automatic"></select></label>
<p class="quiet">One ReactOS profile handles incoming pushes. Pausing keeps jobs queued.
Golden snapshots reuse one clean boot across workers and retries for the same build and VM settings.
Per-worker snapshots boot each VM independently. New suites inherit their module setting. Disabled suites stay locked for jobs until you edit this target. Windows profiles can save Wine, API and installed application selections. They require a provisioned guest before use.</p>
<div id="profiles"></div>
<template id="row"><div class="row">
<label>Profile ID<input name="id" required maxlength="24" pattern="[a-z][a-z0-9_\\-]{{0,23}}"></label>
<label>Operating system<select name="os">{systems}</select></label>
{fields(HARDWARE)}
<label>Snapshot<select name="snapshot_policy"><option value="golden">Golden</option><option value="worker">Per worker</option></select></label>
<span class="quiet snapshot" hidden>Not provisioned · selection only</span>
<label class="check"><input type="checkbox" name="enabled">Enabled</label>
<button type="button">Remove</button>
<details class="modules"><summary>Test modules and suites</summary><div class="rules"></div></details></div></template>
<button type="button" id="add">Add profile</button>
<span class="quiet">Removing a profile keeps its disk and snapshots.</span></details>
<details><summary>Build and source</summary>
<p class="quiet" id="root"></p>
<div class="grid paths"><label>Local Git mirror<select name="mirror" required></select></label>
<label>Checkout and output root<input name="workspace" required maxlength="50"></label></div>
<p class="quiet">Use build/jobs or build/jobs-name. Each revision has its own source and output.</p>
<div class="grid">{fields(("build_cpus","build_memory","build_jobs","fail_limit"))}</div>
<p id="compiler" class="quiet"></p></details>
<details><summary>Workers and timeouts</summary>
<div class="grid">{fields(("workers","test_cpus","test_memory"))}</div>
<h2>Native timeouts in seconds</h2>
<div class="grid">{fields(k for k in NATIVE if k not in HARDWARE)}</div></details>
<details><summary>Server logs</summary>
<label>Recent Rewind jobs<select id="job"></select></label>
<p><a id="build">Build log</a> <a id="worker">Job details</a></p>
<pre id="log" tabindex="0"></pre>
<p class="quiet">Latest 20 jobs at unlock or save. Sensitive lines are filtered.</p></details>
<details><summary>Cleanup preview</summary>
<p id="disk"></p>
<div class="grid">{fields(("retain_builds",))}</div>
<p>Preview only. The list excludes pending revisions and stays empty while a job is active.
Disks, snapshots, reports and installers are preserved.</p>
<pre id="preview" tabindex="0"></pre></details>
<details><summary>Completion webhook</summary>
<label>Send signed HTTPS notifications<select name="notify" id="notify"><option value="off">Off</option>
<option value="failures">Failures only</option><option value="all">Every completed job</option></select></label>
<p id="delivery" class="quiet"></p></details>
<details><summary>Saved configuration · JSON</summary><pre id="json" tabindex="0"></pre></details>
<p>Enter the admin password again to save. Changes apply to future jobs.</p>
</fieldset>
<div class="actions"><label>Admin password<input id="password" type="password" required
 autocomplete="current-password" maxlength="256"></label><button id="submit" type="submit">Unlock settings</button></div>
<p id="message" role="status"></p></form>"""
    meta = dict(started_utc=datetime.now(timezone.utc).isoformat(), run_id="Worker administration")
    return _page(meta, "Settings", '<a href="/">All runs</a><a href="/workers">Workers</a>'
                 '<span aria-current="page">Settings</span>', body, SCRIPT, STYLE, api=True, index="/index.html")


STYLE = """
main{max-width:1040px}#options{padding:0;border:0;margin:0;min-width:0}
summary{font-weight:600;font-size:16px;cursor:pointer;padding:12px 0}
#count{font:13px var(--mono);color:var(--muted);margin-left:8px}
.grid,.row{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(160px,100%),1fr));gap:12px;margin:10px 0}
.paths{grid-template-columns:repeat(auto-fit,minmax(min(260px,100%),1fr))}
.row{grid-template-columns:1.15fr 1.45fr repeat(3,1fr) 1.25fr auto auto;align-items:end;gap:8px;border-top:1px solid var(--rule);padding:9px 0}
.row label{font-size:13px}.row .check{display:flex;align-items:center;gap:4px;height:34px}
#profiles input[type=checkbox]{width:16px;height:16px;padding:0;min-width:0}
.modules{grid-column:1/-1;min-width:0}
.modules .actions{align-items:center;margin:4px 0 10px;gap:8px}
.modules input[type=search]{max-width:260px;flex:1 1 145px}
.modules input[type=checkbox]{width:16px;height:16px;min-width:0;min-height:0;margin:0;accent-color:#12553f}
.testgroup{display:grid;grid-template-columns:20px 1fr;gap:8px;border-top:1px solid var(--rule);padding:0 6px}
.testgroup>input[type=checkbox]{margin-top:10px}
.testgroup details{border:0;min-width:0}.testgroup summary{padding:8px 0;font-size:14px}
.testgroup summary span{font-size:13px;font-weight:400;margin-left:5px}
.suites{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(245px,100%),1fr));gap:5px;max-height:240px;overflow:auto}
.suites label{display:grid;grid-template-columns:16px 1fr;align-items:center;font:13px var(--mono);padding:5px;background:var(--wash);overflow-wrap:anywhere}
.suites label:has(:disabled),#testList label:has(:disabled){color:var(--muted)}
.snapshot{grid-column:span 4;align-self:center}#profiles{margin-bottom:12px}
[hidden]{display:none!important}label{display:grid;gap:5px;min-width:0}input,select{width:100%;font:14px var(--mono);padding:7px;height:35px}
#automatic,#notify,#scope{max-width:420px}
#testList{max-height:340px;overflow:auto;border-block:1px solid var(--rule)}
#testList label{display:flex;align-items:center;gap:8px;font:13px var(--mono);padding:4px;overflow-wrap:anywhere}
#testList label:nth-child(odd){background:var(--wash)}
#testList input,#profiles input[type=checkbox]{width:16px;height:16px;min-height:0;min-width:0;flex:none;margin:0}
#apply{color:white;background:#12553f;padding:8px 16px}#apply.cancel{background:var(--red)}
.actions{display:flex;gap:12px;align-items:end;flex-wrap:wrap;margin:14px 0}
.actions label{width:min(320px,100%)}#submit{color:white;background:#12553f;padding:8px 16px}
details{border-top:1px solid var(--rule)}details[open]{padding-bottom:16px}
pre{max-height:45vh;overflow:auto;white-space:pre-wrap;overflow-wrap:anywhere;background:var(--wash);padding:10px}
#log{background:#14221e;color:#e3f2eb}p{overflow-wrap:anywhere;margin:8px 0}#message{min-height:22px}
@media(max-width:960px){.row{grid-template-columns:repeat(auto-fit,minmax(min(143px,100%),1fr))}.snapshot{grid-column:1/-1}}
"""


SCRIPT = """
const $=id=>document.getElementById(id),form=$('editor'),pass=$('password'),message=$('message');
const field=(row,name)=>row.querySelector('[name="'+name+'"]'), rows=()=>$('profiles').children;
const automatic=$('automatic'), hardware=['cpus','memory_mb','scratch_mib'];
let previous=null;
$('lock').onclick=()=>location.replace('/admin/');
window.addEventListener('pagehide',()=>{form.reset();$('manage').reset();$('jobs').hidden=$('options').hidden=true;$('json').textContent='';$('log').textContent='';});
window.addEventListener('pageshow',e=>{if(e.persisted)location.reload();});
const windows=os=>!Object.hasOwn(index.systems[os].modules,'kernel');
const labels={wine:'Wine tests',api:'API tests',kernel:'Kernel tests',other:'Other native tests',lab:'Live regressions',apps:'Applications'};
const groupOf=name=>name.startsWith('lab/')?'lab':name==='kmtest.exe'?'kernel':name.endsWith('_winetest.exe')?'wine':
  name.endsWith('_apitest.exe')?'api':name.endsWith('.exe')?'other':'apps';
const on=(rules,name)=>rules.suites[name]??rules.modules[groupOf(name)]??false;
function modules(box,os,defaults,limit=null,native=null){
  const rules=structuredClone(defaults||index.systems[os]);
  const keys=Object.keys(rules.modules);
  box.replaceChildren();
  box.rules=rules;
  const arch=os==='ros-amd64'?'amd64':'i386';
  const names=new Set(native||Object.entries(index.versions).filter(([id])=>id.endsWith('/'+arch))
    .flatMap(([,hash])=>index.lists[hash].map(n=>n.split(':')[0])));
  if(!windows(os))for(const n of ['kernel','links','native','performance','platform','services'])names.add('lab/'+n);
  if(!limit)Object.keys(rules.suites).forEach(n=>names.add(n));
  for(const [name,installed] of Object.entries(index.apps))if(installed||!windows(os))names.add(name);
  const bar=document.createElement('div'), search=document.createElement('input');
  bar.className='actions';search.type='search';search.placeholder='Find a suite';search.setAttribute('aria-label','Find a suite');
  const groups=[];
  for(const [caption,value] of [['Select all',true],['Clear all',false]]){
    const button=document.createElement('button');button.type='button';button.textContent=caption;
    button.onclick=()=>groups.forEach(g=>g.set(value));bar.append(button);
  }
  bar.append(search);box.append(bar);
  for(const key of keys){
    const line=document.createElement('div'), toggle=document.createElement('input'), section=document.createElement('details');
    const title=document.createElement('summary'), count=document.createElement('span'), list=document.createElement('div');
    line.className='testgroup';list.className='suites';count.className='quiet';
    toggle.type='checkbox';toggle.setAttribute('aria-label',labels[key]);title.append(labels[key],' ',count);
    section.append(title,list);line.append(toggle,section);box.append(line);
    const options=[];
    const refresh=()=>{
      let n=0;
      for(const {name,check} of options){check.checked=on(rules,name);if(check.checked)n++}
      const selectable=options.filter(x=>!x.check.disabled);
      toggle.checked=limit&&!limit.modules[key]?n>0:rules.modules[key];
      toggle.indeterminate=selectable.some(x=>x.check.checked!==toggle.checked);
      toggle.disabled=!!limit&&!limit.modules[key]&&!selectable.length;
      count.textContent=options.length?n+' / '+options.length+' suites':'No known suites';
      if(arch==='amd64'&&['apps','lab'].includes(key))count.textContent+=' · Blocked (requires i386)';
      if(toggle.disabled)count.textContent+=' · Locked';
      else if(limit&&selectable.length<options.length)count.textContent+=' · '+(options.length-selectable.length)+' locked';
      else if(toggle.indeterminate)count.textContent+=rules.modules[key]?' · New suites on':' · New suites off';
    };
    const set=value=>{
      rules.modules[key]=value&&(!limit||limit.modules[key]);
      for(const name of new Set([...Object.keys(rules.suites),...options.map(x=>x.name)])){
        if(groupOf(name)!==key)continue;
        const wanted=value&&(!limit||on(limit,name));
        if(wanted===rules.modules[key])delete rules.suites[name];
        else rules.suites[name]=wanted;
      }
      refresh();
    };
    toggle.onchange=()=>set(toggle.checked);
    for(const name of [...names].sort()){
      if(groupOf(name)!==key)continue;
      const label=document.createElement('label'), check=document.createElement('input');
      check.type='checkbox';check.disabled=!!limit&&!on(limit,name);
      check.onchange=()=>{
        if(check.checked===rules.modules[key])delete rules.suites[name];
        else rules.suites[name]=check.checked;
        refresh();
      };
      label.append(check,name+(check.disabled?' · Locked':''));list.append(label);
      options.push({name,check,label});
    }
    groups.push({line,section,options,set});refresh();
  }
  search.oninput=()=>{
    const term=search.value.trim().toLowerCase();
    for(const g of groups){
      for(const x of g.options)x.label.hidden=!x.name.toLowerCase().includes(term);
      g.line.hidden=!!term&&!g.options.some(x=>!x.label.hidden);
      g.section.open=!!term&&!g.line.hidden;
    }
  };
}
function choices(selected=automatic.value){
  const list=[new Option('Pause queue','')];
  for(const row of rows()){
    const name=field(row,'id').value, os=field(row,'os'), manual=windows(os.value);
    field(row,'enabled').disabled=manual;
    if(manual)field(row,'enabled').checked=false;
    for(const key of [...hardware,'snapshot_policy']){
      const input=field(row,key);
      input.disabled=manual;
      input.parentElement.hidden=manual;
    }
    row.querySelector('.snapshot').hidden=!manual;
    if(name && !manual && field(row,'enabled').checked)
      list.push(new Option(name+' · '+os.selectedOptions[0].text,name));
  }
  automatic.replaceChildren(...list);
  automatic.value=list.some(o=>o.value===selected)?selected:'';
  $('count').textContent=rows().length+' profiles';
  $('add').disabled=rows().length>=MAX_TARGETS;
}
function add(name='',target={}){
  const row=$('row').content.firstElementChild.cloneNode(true);
  field(row,'id').value=name;
  field(row,'os').value=target.os||'reactos';
  field(row,'enabled').checked=Boolean(target.enabled);
  const box=row.querySelector('.rules'), os=field(row,'os');
  modules(box,os.value,target.tests);
  os.onchange=()=>modules(box,os.value);
  field(row,'snapshot_policy').value=target.snapshot_policy||'golden';
  for(const [key,value] of Object.entries({cpus:1,memory_mb:1024,scratch_mib:512}))
    field(row,key).value=target[key]??value;
  row.querySelector('button').onclick=()=>{row.remove();choices();};
  row.dataset.name=name;
  row.onchange=()=>{
    const id=field(row,'id').value;
    choices(automatic.value && automatic.value===row.dataset.name?id:automatic.value);
    row.dataset.name=id;
  };
  $('profiles').append(row);
  return row;
}
$('add').onclick=()=>{const row=add();choices();field(row,'id').focus();};
function readSettings(){
  const settings={};
  for(const key of Object.keys(previous)){
    if(key==='targets')continue;
    const input=form.elements.namedItem(key);
    settings[key]=input.type==='number'?input.valueAsNumber:input.value;
  }
  settings.targets=Object.create(null);
  for(const row of rows()){
    const name=field(row,'id').value, t={os:field(row,'os').value,enabled:field(row,'enabled').checked};
    if(Object.hasOwn(settings.targets,name))throw Error('Use a unique profile ID.');
    if(!windows(t.os)){
      t.snapshot_policy=field(row,'snapshot_policy').value;
      for(const key of hardware)t[key]=field(row,key).valueAsNumber;
    }
    t.tests=row.querySelector('.rules').rules;
    settings.targets[name]=t;
  }
  return settings;
}
function showLogs(logs){
  const menu=$('job');
  menu.replaceChildren(...logs.map((item,i)=>new Option(item.sha.slice(0,12)+' · '+item.stage+' · '+item.id.slice(0,8),i)));
  menu.onchange=()=>{
    const item=logs[menu.selectedIndex];
    $('log').textContent=item?.text||'No output yet.';
    $('build').hidden=!item?.build;
    $('worker').hidden=!item;
    if(item){
      $('worker').href='/workers/'+item.id;
      $('build').href='/api/jobs/'+item.id+'/build.log';
    }
  };
  menu.onchange();
}
async function request(data){
  const r=await fetch('/admin/settings',{method:'POST',cache:'no-store',redirect:'error',
    headers:{'Content-Type':'application/json','X-Rewind-Admin':'1'},body:JSON.stringify(data)});
  if(r.status===429)throw Error('Please wait a few seconds before retrying.');
  const result=await r.json();
  if(!r.ok)throw Error(result.error||'Settings unavailable.');
  return result;
}
const action=$('action'),commit=$('commit'),target=$('jobTarget'),parentJob=$('parentJob'),scope=$('scope');
let digest, tests=[], records=[], historyRows=[], index, profiles;
function filterTests(){
  const term=$('filter').value.toLowerCase().trim();
  let matches=0,selected=0;
  for(const input of tests){
    const show=(!$('suite').value||input.value.startsWith($('suite').value+':'))&&input.value.toLowerCase().includes(term);
    if(input.parentElement.hidden===show)input.parentElement.hidden=!show;
    if(show)matches++;
    if(input.checked)selected++;
  }
  $('counts').textContent=matches+' matching · '+selected+' selected';
}
$('filter').oninput=$('suite').onchange=$('testList').onchange=filterTests;
for(const id of ['include','exclude'])$(id).onclick=()=>{
  for(const input of tests)if(!input.parentElement.hidden&&!input.disabled)input.checked=id==='include';
  filterTests();
};
function catalog(){
  const sha=records.find(j=>j.id===commit.value)?.sha;
  const arch=profiles[target.value]?.os==='ros-amd64'?'amd64':'i386';
  digest=index.versions[sha+'/'+arch];
  const names=index.lists[digest]||[];
  const profile=profiles[target.value], rules=profile?.tests;
  const eligible=rules?names.filter(n=>on(rules,n.split(':')[0])).length:0;
  scope.options[1].disabled=!eligible;
  const apps=arch==='i386'&&rules&&Object.keys(index.apps).some(n=>on(rules,n));
  scope.options[2].disabled=!apps;
  scope.options[3].disabled=!profile;
  if(scope.selectedOptions[0]?.disabled)scope.value='all';
  $('coverage').textContent=names.length?eligible+' of '+names.length+' native cases enabled'+(apps?' · Apps enabled':''):
    'No catalog yet. Module defaults apply when the build discovers its suites.';
  if(arch==='amd64')$('coverage').textContent+=' Apps and live regressions require i386. Kernel tests require a built kmtest driver.';
  $('jobModules').hidden=scope.value!=='custom';
  if(scope.value==='custom'){
    modules($('jobModules'),profile.os,rules,rules,names.length?names.map(n=>n.split(':')[0]):null);
    $('coverage').textContent+=' Changes apply to this job only. Unlock suites in VM targets.';
  }
  $('filter').value='';
  $('testList').replaceChildren();
  tests=[];
  $('picker').hidden=scope.value!=='pick';
  if(scope.value==='apps')$('coverage').textContent='Run Python application cases on the matching offline ReactOS desktop.';
  if($('picker').hidden)return;
  const suites=Array.from(new Set(names.map(n=>n.split(':')[0]))).sort();
  $('suite').replaceChildren(new Option('All suites',''));
  const groups=new Map();
  for(const exe of suites){
    const label=labels[groupOf(exe)];
    if(!groups.has(label)){
      const group=document.createElement('optgroup');group.label=label;
      groups.set(label,group);$('suite').append(group);
    }
    groups.get(label).append(new Option(exe,exe));
  }
  const fragment=document.createDocumentFragment();
  for(const name of names){
    const row=document.createElement('label'),input=document.createElement('input');
    input.type='checkbox';input.value=name;input.disabled=!on(rules,name.split(':')[0]);
    row.append(input,name+(input.disabled?' · Locked':''));fragment.append(row);tests.push(input);
  }
  $('testList').append(fragment);
  filterTests();
}
commit.onchange=target.onchange=scope.onchange=catalog;
function showAction(){
  const mode=action.value,start=mode==='start',cancel=mode==='cancel',refresh=mode==='refresh';
  $('commitLabel').hidden=$('profileLabel').hidden=$('selection').hidden=!start;
  const move=mode==='up'||mode==='down',del=mode==='delete';
  $('past').hidden=start||refresh||del;
  $('removeRun').hidden=!del;
  const pending=records.filter(j=>j.position).sort((a,b)=>a.position-b.position);
  const prior=move?pending:records.filter(j=>cancel?!j.done&&!j.legacy&&j.stage!=='Cancelling':j.done);
  const past=$('pastRun');
  past.replaceChildren(...historyRows.map(r=>new Option(r.date+' · '+r.sha.slice(0,12)+' · '+r.run.slice(-8)+(r.pending?' · Deletion queued':''),r.run)));
  past.onchange=()=>{
    const row=historyRows[past.selectedIndex];
    $('reviewRun').hidden=!row;
    if(row)$('reviewRun').href='/'+row.run+'/summary.html';
    $('removeNote').textContent=!row?'No completed runs.':row.pending?'Deletion queued.':
      'Permanently deletes this report and its exclusive evidence, job records, logs, build and snapshots.';
    if(del)$('apply').disabled=!row||row.pending;
  };
  parentJob.replaceChildren(...prior.map(j=>new Option((j.position?'#'+j.position+' · ':'')+j.sha.slice(0,12)+' · '+j.branch+' · '+j.stage+
    ' · '+(j.profile||'reactos')+' · '+(j.selected||'Full')+' · '+j.id.slice(0,8),j.id)));
  parentJob.onchange=()=>{
    const j=prior[parentJob.selectedIndex];
    $('jobDetails').hidden=!j;
    if(j)$('jobDetails').href='/workers/'+j.id;
    if(move)$('apply').disabled=!j||(mode==='up'?j.position===1:j.position===pending.length);
    $('jobNote').textContent=!j?'No eligible jobs.':move?'Only waiting jobs can move. The current job keeps running.':cancel?'Stops only this job and releases its temporary media.':
      mode==='retry'?'Repeat the original commit, target and test selection.':'Run failed native and Python App cases from this job.';
  };
  if(mode==='up'&&pending.length>1)parentJob.selectedIndex=1;
  $('apply').className=cancel||del?'cancel':'';
  $('apply').textContent=action.selectedOptions[0].text;
  $('apply').disabled=!refresh && (start?!target.value||!commit.value:!prior.length);
  parentJob.onchange();past.onchange();
}
action.onchange=()=>{$('jobStatus').textContent='';showAction();};
function showJobs({settings,jobs,catalogs,history=[]}){
  historyRows=history;
  records=jobs;index=catalogs;profiles=settings.targets;
  const enabled=Object.keys(profiles).filter(k=>profiles[k].enabled && !windows(profiles[k].os));
  target.replaceChildren(...enabled.map(k=>new Option(k+' · ReactOS '+(profiles[k].os==='ros-amd64'?'AMD64':'i386'),k)));
  if(settings.push_target)target.value=settings.push_target;
  commit.replaceChildren(...jobs.filter(j=>j.push).map(j=>new Option(j.sha.slice(0,12)+' · '+j.branch+' · '+j.received.slice(0,16).replace('T',' '),j.id)));
  $('queueInfo').textContent=(settings.push_target?'Queue enabled':'Queue paused. New jobs will wait.')+
    ' · '+jobs.filter(j=>j.stage==='Queued').length+' queued · '+jobs.filter(j=>!j.done&&j.stage!=='Queued').length+' in progress';
  if(jobs.some(j=>j.legacy))$('queueInfo').textContent+=' · A running job predates cancellation support.';
  catalog();showAction();$('jobs').hidden=false;
}
$('manage').onsubmit=async e=>{
  e.preventDefault();
  const label=$('jobStatus'),data={password:$('jobPass').value};
  $('jobPass').value='';
  try{
    if(action.value==='start'){
      let selection=scope.value==='custom'?$('jobModules').rules:scope.value;
      if(scope.value==='pick'){
        const mask=tests.map(i=>i.checked?'1':'0').join('');
        if(!mask.includes('1'))throw Error('Select one or more tests.');
        selection={digest,mask};
      }
      data.command={action:'start',job:commit.value,target:target.value,selection};
    }else if(action.value==='delete'){
      const row=historyRows[$('pastRun').selectedIndex];
      if(!row||row.pending||!confirm('Permanently delete '+row.run+' at '+row.sha.slice(0,12)+' and all exclusive data?'))return;
      data.command={action:'delete',run:row.run,version:row.version};
    }else if(action.value!=='refresh')data.command={action:action.value,job:parentJob.value};
    $('apply').disabled=true;label.textContent='Checking job…';
    const result=await request(data);
    showJobs(result);showLogs(result.logs);
    label.className='pass';label.textContent=result.response?.message||'Jobs refreshed.';
    if(result.response?.id){
      const link=document.createElement('a');link.href='/workers/'+result.response.id;link.textContent='Open job';
      label.append(' ',link);
    }
  }catch(error){
    label.className='fail';label.textContent=error.name==='Error'?error.message:'Refresh jobs to confirm the last request.';
    $('apply').disabled=false;
  }
};
function render({settings,runtime,logs,cleanup,active,repository,deployment,catalogs}){
  index=catalogs;
  $('profiles').replaceChildren();
  for(const [name,target] of Object.entries(settings.targets))add(name,target);
  choices(settings.push_target);
  field(form,'mirror').replaceChildren(...runtime.mirrors.map(m=>new Option(m,m)));
  for(const [key,value] of Object.entries(settings))if(key!=='targets')form.elements.namedItem(key).value=value;
  $('origin').textContent=repository+' · '+(active?'Job in progress':'Idle')+' · Deployment '+deployment.slice(0,12);
  $('root').textContent='Paths relative to '+runtime.root;
  $('compiler').textContent=runtime.compiler_tmp_gib+' GiB compiler scratch · '+runtime.builder_image;
  $('delivery').textContent=runtime.webhook_configured?'Destination configured on worker. Delivery results appear in Server logs.':
    'No destination configured. Set the HTTPS endpoint and signing key on the worker first.';
  $('notify').disabled=!runtime.webhook_configured && settings.notify==='off';
  $('disk').textContent=cleanup.total+' build directories · '+runtime.available_gib+' GiB free';
  $('preview').textContent=cleanup.candidates.map(b=>new Date(b.modified*1000).toISOString().slice(0,10)+'  '+b.path).join('\\n')||
    (active?'Preview paused during active work.':'No candidates under the saved policy.');
  $('json').textContent=JSON.stringify({settings,runtime,repository,deployment,active},null,2);
  showLogs(logs);
}
form.onsubmit=async event=>{
  event.preventDefault();
  const data={password:pass.value};
  pass.value='';
  $('submit').disabled=true;
  message.textContent=previous?'Saving…':'Checking password…';
  try{
    if(previous){data.previous=previous;data.settings=readSettings();}
    const result=await request(data);
    const saved=Boolean(previous);
    render(result);
    showJobs(result);
    previous=result.settings;
    $('lock').hidden=$('options').disabled=$('options').hidden=false;
    $('submit').textContent='Save settings';
    message.className='pass';
    message.textContent=saved?'Saved for future jobs.':'';
    if(!saved)action.focus();
  }catch(error){
    message.className='fail';
    message.textContent=error.name==='Error'?error.message:'Settings unavailable. Check the connection and sign in again.';
    pass.focus();
  }finally{$('submit').disabled=false;}
};
""".replace("MAX_TARGETS", str(MAX_TARGETS))


if __name__ == "__main__":
    setup(getpass("New Rewind admin password: "))
