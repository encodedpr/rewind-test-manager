"""Export line numbers from published Rewind Git objects without importing test code."""

import ast
import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path


def entries(path, blob):
    if path.endswith(".c"):
        for match in re.finditer(rb"^int (rewind_(?:udp|connectex))\(", blob, re.M):
            yield match[1].decode(), blob.count(b"\n", 0, match.start()) + 1
        return
    tree = ast.parse(blob)
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            yield node.name, node.lineno
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Dict):
            for key, func in zip(node.value.keys, node.value.values):
                if isinstance(key, ast.Tuple) and isinstance(func, ast.Name):
                    yield "/".join(ast.literal_eval(key)), func.id


def public_index(revisions, *, suite=False):
    index = {}
    git = ["git", "-C", "tests"] if suite else ["git"]
    for rev in revisions:
        commit = subprocess.check_output([*git, "rev-parse", "--verify", "--end-of-options",
                                          rev + "^{commit}"], text=True).strip()
        subprocess.run([*git, "merge-base", "--is-ancestor", commit, "origin/main"], check=True)
        names = subprocess.check_output([*git, "ls-tree", "-r", "--name-only", commit], text=True)
        for name in names.splitlines():
            if not re.fullmatch(r"(?:tests/)?test_\w+\.py|(?:src/vmtest|plugins)/applications/\w+\.py|"
                                r"(?:(?:tests/)?rostests/network|guest)/core_(?:connectex|udp)\.c", name):
                continue
            blob = subprocess.check_output([*git, "show", f"{commit}:{name}"])
            prefix = ("tests/" if suite else "") + name + ":"
            repo = "reactos-rewind-tests" if suite else "rewind-test-manager"
            record = dict(repo=repo, path=name, commit=commit, lines=dict(entries(name, blob)))
            # Older Windows deployments checked out these text files with CRLF.
            for checkout in (blob, blob.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")):
                index.setdefault(prefix + hashlib.sha256(checkout).hexdigest(), record)
    return index


if __name__ == "__main__":
    output, *refs = sys.argv[1:]
    index = public_index(refs or ["origin/main"]) | public_index(["HEAD"], suite=True)
    Path(output).write_text(json.dumps(index), encoding="utf8")
