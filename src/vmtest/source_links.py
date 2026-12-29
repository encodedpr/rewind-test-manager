"""Resolve ReactOS test entry points from a local Git object database."""
from collections import defaultdict
from io import BytesIO
import json
import os
from pathlib import Path
import posixpath
import re
import subprocess

from .config import REPO_ROOT


def _git(repo, *args, request=None):
    return subprocess.check_output(
        ["git", "--no-lazy-fetch", "--no-replace-objects", *args], cwd=repo, timeout=15,
        input=request, stderr=subprocess.DEVNULL)


def commit_subjects(repo, revisions):
    commits = {c for c in revisions if re.fullmatch("[0-9a-f]{40}", c)}
    if not commits:
        return {}
    result = _git(repo, "log", "--ignore-missing", "--no-walk", "--format=%H %s", *sorted(commits), "--")
    subjects = {}
    for line in result.decode("utf8", "replace").splitlines():
        sha, _, text = line.partition(" ")
        if sha in commits and text:
            subjects[sha] = text[:240]
    return subjects


def local_revisions(rows):
    repo = os.getenv("VMTEST_REACTOS_SOURCE") or REPO_ROOT.parent / "reactos"
    if not rows or not Path(repo).is_dir():
        return
    try:
        origin = _git(repo, "config", "--local", "--get", "remote.origin.url").decode().strip()
        owner = re.fullmatch(r"(?:https://github\.com/|git@github\.com:)([a-zA-Z0-9-]+/reactos)(?:\.git)?/?", origin)
        if owner:
            subjects = commit_subjects(repo, (r["revision"] for r in rows))
            for row in rows:
                sha = row["revision"]
                if sha in subjects:
                    row.update(commit_url=f"https://github.com/{owner[1]}/commit/{sha}", subject=subjects[sha])
    except (OSError, subprocess.SubprocessError, ValueError):
        pass


def _index(repo, commit):
    # Read the actual commit once, independent of the branch or local edits.
    lines = _git(repo, "grep", "--no-color", "-nE",
                 r'^[[:space:]]*(START_TEST|add_executable|add_library|target_link_libraries|#define Test_|[a-zA-Z0-9_./-]+\.c|#include "\.\./|[{].*Test_)',
                 commit, "--", "modules/rostests").decode("utf8", "replace")
    targets = {}
    methods = defaultdict(list)
    sources = defaultdict(set)
    libraries, linked = {}, defaultdict(list)
    kernel = {}
    loader = set()
    for record in lines.splitlines():
        _, path, line, text = record.split(":", 3)
        folder, filename = posixpath.split(path)
        text = text.strip()
        if filename == "CMakeLists.txt":
            if target := re.match(r"add_executable\((\w+)\b", text):
                targets[target[1] + ".exe"] = folder
            if "add_executable(delayimp_${testname}_apitest " in text:
                for variant in ("nohook", "globalhook", "runtimehook"):
                    targets[f"delayimp_{variant}_apitest.exe"] = folder
            if lib := re.match(r"add_library\((\w+_test_lib)\b", text):
                libraries[lib[1]] = folder
            if link := re.match(r"target_link_libraries\((\w+)\s+(.*)", text):
                linked[folder].extend(re.findall(r"\b\w+_test_lib\b", link[2]))
        if filename == "CMakeLists.txt" or text.startswith('#include "../'):
            if source := re.match(r'(?:#include ")?([\w./-]+\.(?:c|cpp))\b', text):
                sources[folder].add(posixpath.normpath(folder + "/" + source[1]))
        if filename.endswith((".c", ".cpp", ".h")):
            if name := re.match(r"START_TEST\s*\(\s*(\w+)\s*\)", text):
                methods[name[1]].append((path, int(line)))
            if alias := re.match(r"#define Test_\w+\s+Test_(\w+)$", text):
                methods[alias[1]].append((path, int(line)))
            if filename == "testlist.c" and "/kmtests/" in path:
                if alias := re.match(r'[{]\s*"-?(\w+)",\s*Test_(\w+)', text):
                    kernel[alias[1]] = alias[2]
                    if folder.endswith("/kmtest"):
                        loader.add(alias[2])
    for folder, deps in linked.items():
        for dep in deps:
            if dep in libraries:
                sources[folder].add(libraries[dep] + "/")
    return targets, methods, sources, kernel, loader


def _failures(repo, commit, cases, directory):
    directory = Path(directory).resolve()
    pending = defaultdict(list)
    for row in cases:
        log = row.get("raw_stdout")
        if row.get("outcome") != "failed" or not isinstance(log, str):
            continue
        if not re.fullmatch(r"(?:\.\./run-[\w-]+/)?evidence-\d+/native/stdout\.log", log):
            continue
        try:
            path = (directory / log).resolve(strict=True)
            if not path.is_relative_to(directory.parent) or not path.is_file() or path.stat().st_nlink != 1:
                continue
            with path.open("rb") as stream:
                first = re.search(rb"^([\w.-]+):(\d{1,8}): Test failed:", stream.read(1048576), re.M)
        except (OSError, RuntimeError):
            continue
        source = row["test_source"]["path"]
        if first and first[1] == posixpath.basename(source).encode():
            pending[source].append((row, int(first[2])))
    if not pending:
        return
    # Batch-read the exact blobs. A diagnostic alone cannot establish a valid line.
    request = "".join(f"{commit}:{p}\n" for p in pending).encode()
    objects = BytesIO(_git(repo, "cat-file", "--batch", request=request))
    for source, entries in pending.items():
        _, kind, size = objects.readline().split()
        if kind != b"blob":
            return
        lines = objects.read(int(size)).split(b"\n")
        objects.read(1)
        for row, number in entries:
            if 0 < number <= len(lines) and lines[number - 1].strip():
                url = row["test_source"]["url"].partition("#")[0]
                row["failure_source"] = dict(path=source, line=number, url=f"{url}#L{number}")


def annotate_sources(rows, repo=None, *, directory=None):
    """Attach revision-pinned links only for unambiguous native entry points."""
    repo = repo or os.getenv("VMTEST_REACTOS_SOURCE") or REPO_ROOT.parent / "reactos"
    # The isolated runner has no Git metadata. The worker resolves its pinned catalog before launch.
    index = REPO_ROOT / "test-sources.json"
    if os.getenv("VMTEST_BATCH") and repo == REPO_ROOT.parent / "reactos" and index.is_file():
        lookup = json.loads(index.read_bytes())
        for row in rows:
            if row.get("target") != "host" and (source := lookup.get(row.get("nodeid", "").partition("[")[0])):
                if source.get("revision") or row.get("reactos_commit") in (None, source.get("commit")):
                    row["test_source"] = source
        return
    groups = defaultdict(list)
    for row in rows:
        if not row.get("native_selected") or not isinstance(row.get("command"), str):
            continue
        revision = row.get("reactos_commit")
        if isinstance(revision, str) and re.fullmatch("[a-f0-9]{40}", revision):
            groups[revision].append(row)
    for commit, cases in groups.items():
        try:
            origin = _git(repo, "config", "--local", "--get", "remote.origin.url").decode().strip()
            owner = re.fullmatch(r"(?:https://github\.com/|git@github\.com:)"
                                 r"([a-zA-Z0-9-]+/reactos)(?:\.git)?/?", origin)
            if not owner:
                continue
            targets, methods, sources, kernel, loader = _index(repo, commit)
        except (OSError, subprocess.SubprocessError, ValueError):
            continue
        linked = []
        for row in cases:
            exe, _, name = row["command"].partition(" ")
            folder = targets.get(exe)
            if not folder:
                continue
            if exe == "kmtest.exe":
                name = kernel.get(name, name)
            hits = [(p, n) for p, n in methods.get(name, ())
                    if p.startswith(folder + "/") or p in sources[folder]
                    or any(p.startswith(d) for d in sources[folder] if d.endswith("/"))]
            if row.get("target") in ("reactos", "reactos-amd64"):
                amd64 = row["target"] == "reactos-amd64"
                other = "/i386/" if amd64 else "/amd64/"
                hits = [(p, n) for p, n in hits if other not in p]
                # Wine ntdll supplies an empty i386 entry under the other preprocessor branch.
                if exe == "ntdll_winetest.exe" and name == "unwind" and len(hits) == 2 and hits[0][0] == hits[1][0]:
                    hits = [hits[0 if amd64 else 1]]
            if len(hits) > 1:
                hits = [(p, n) for p, n in hits if p in sources[folder]]
                # kmtest.exe checks its own table before passing a name to the driver.
                if len(hits) > 1 and exe == "kmtest.exe" and name in loader:
                    hits = [(p, n) for p, n in hits if p.endswith("_user.c")]
            if len(hits) == 1:
                path, line = hits[0]
                url = f"https://github.com/{owner[1]}/blob/{commit}/{path}#L{line}"
                row["test_source"] = dict(path=path, line=line, function=f"START_TEST({name})", url=url)
                linked.append(row)
        if directory:
            try:
                _failures(repo, commit, linked, directory)
            except (OSError, RuntimeError, subprocess.SubprocessError, ValueError):
                continue


def public_entries(manifest, published):
    """Only link files with a verified checkout hash from the public index."""
    from .job_control import app_class, app_catalog
    from .rostests import NETWORK_CASES

    links = {}
    for line in manifest.splitlines():
        digest, _, name = line.partition("  ")
        record = published.get(name + ":" + digest)
        if not record:
            continue
        commit, lines = record["commit"], record["lines"]

        def add(node, function):
            number = lines.get(function)
            if type(number) is int:
                path = record["path"]
                url = f"https://github.com/encodedpr/{record['repo']}/blob/{commit}/{path}#L{number}"
                links[node] = dict(path=path, line=number, function=function, revision=commit, url=url)

        if name.startswith("tests/test_"):
            for func in lines:
                if func.startswith("test_"):
                    cls = {"test_copy_file": "TestClipboard::", "test_SaveScreenShot": "TestPaint::"}
                    add(f"{name}::{cls.get(func, '') if name == 'tests/test_ahk.py' else ''}{func}", func)
        elif name.endswith(".c"):
            for case in NETWORK_CASES:
                func = "rewind_connectex" if case.startswith("CORE_17174") else "rewind_udp"
                add(f"tests/test_rostests.py::Test_rewind_network::test_{case}", func)
        else:
            for key, func in lines.items():
                if isinstance(func, str) and "/" in key:
                    suite, label = key.rsplit("/", 1)
                    method = re.sub(r"\W+", "_", label)
                    add(f"tests/test_ahk.py::{app_class(suite)}::test_{method}", func)
            if "install" in lines:
                for suite, info in app_catalog().items():
                    if "1.install" in info["cases"]:
                        add(f"tests/test_ahk.py::{app_class(suite)}::test_1_install", "install")
    return links


def job_sources(root, mirror, build, job, sha, arch):
    """Build the per-job lookup on the worker. The viewer never runs Git."""
    from .job_control import node, catalogs

    status = root / "status"
    path = status / "public-tests.json"
    links = public_entries((status / (job + ".source.sha256")).read_text(),
                           json.loads(path.read_bytes()) if path.is_file() else {})
    index = catalogs([{"path": str(build)}])
    digest = index["versions"].get(sha + "/" + arch)
    target = "reactos-amd64" if arch == "amd64" else "reactos"
    rows = [dict(command=case.replace(":", " "), nodeid=node(case), reactos_commit=sha,
                 target=target, native_selected=True) for case in index["lists"].get(digest, [])]
    annotate_sources(rows, mirror)
    for row in rows:
        if src := row.get("test_source"):
            links[row["nodeid"]] = dict(src, commit=sha)
    return json.dumps(links, separators=(",", ":")).encode()
