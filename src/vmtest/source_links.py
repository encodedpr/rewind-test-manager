"""Resolve ReactOS test entry points from a local Git object database."""
from collections import defaultdict
from io import BytesIO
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
                 r'^[[:space:]]*(START_TEST|add_executable|[a-zA-Z0-9_./-]+\.c|#include "\.\./|[{].*Test_)',
                 commit, "--", "modules/rostests").decode("utf8", "replace")
    targets = {}
    methods = defaultdict(list)
    sources = defaultdict(set)
    kernel = {}
    loader = set()
    for record in lines.splitlines():
        _, path, line, text = record.split(":", 3)
        folder, filename = posixpath.split(path)
        text = text.strip()
        if filename == "CMakeLists.txt":
            if target := re.match(r"add_executable\((\w+)\b", text):
                targets[target[1] + ".exe"] = folder
        if filename == "CMakeLists.txt" or text.startswith('#include "../'):
            if source := re.match(r'(?:#include ")?([\w./-]+\.(?:c|cpp))\b', text):
                sources[folder].add(posixpath.normpath(folder + "/" + source[1]))
        if filename.endswith((".c", ".cpp", ".h")):
            if name := re.match(r"START_TEST\s*\(\s*(\w+)\s*\)", text):
                methods[name[1]].append((path, int(line)))
            if filename == "testlist.c" and "/kmtests/" in path:
                if alias := re.match(r'[{]\s*"-?(\w+)",\s*Test_(\w+)', text):
                    kernel[alias[1]] = alias[2]
                    if folder.endswith("/kmtest"):
                        loader.add(alias[2])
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
                    if p.startswith(folder + "/") or p in sources[folder]]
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
