"""Populate a private Apps directory from an operator-reviewed SHA-256 list."""

import argparse
import hashlib
import ntpath
import os
import re
import shutil
import tempfile
import tomllib
from collections import Counter
from pathlib import Path, PureWindowsPath
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, build_opener


class PublisherRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        old, new = urlsplit(req.full_url), urlsplit(newurl)
        hosts = {old.hostname}
        if old.hostname == "github.com":
            hosts.add("release-assets.githubusercontent.com")
        if old.hostname == "downloads.sourceforge.net" and old.query.startswith("use_mirror="):
            hosts.add(old.query.split("=")[1] + ".dl.sourceforge.net")
        if new.scheme == "https" and new.hostname in hosts and not new.username:
            return super().redirect_request(req, fp, code, msg, headers, newurl)


CLIENT = build_opener(PublisherRedirect())


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def sync(manifest, folder, timeout=60):
    """Verify existing files first and publish new downloads only after the digest matches."""
    folder.mkdir(parents=True, exist_ok=True)
    states = {}
    seen = set()
    for i, line in enumerate(manifest.read_text(encoding="utf-8-sig").splitlines(), 1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        sha, name, url = map(str.strip, line.split("|"))
        path = folder / name
        parsed = urlsplit(url)
        manual = sha == url == "-"
        if (
            not re.fullmatch(r'[^.<>:"/\\|?*\x00-\x1f][^<>:"/\\|?*\x00-\x1f]*', name)
            or name.endswith(".")
            or name.casefold() in seen
            or (
                ntpath.isreserved(name)
                if hasattr(ntpath, "isreserved")
                else PureWindowsPath(name).is_reserved()
            )
            or path.is_symlink()
            or path.resolve().parent != folder.resolve()
            or not manual
            and (
                not re.fullmatch("[0-9a-f]{64}", sha)
                or parsed.scheme != "https"
                or not parsed.hostname
                or parsed.username is not None
            )
        ):
            raise ValueError(f"Invalid package entry at line {i}")
        seen.add(name.casefold())
        try:
            if manual:
                states[name] = "unverified" if path.is_file() else "manual"
            elif path.exists():
                states[name] = "verified" if digest(path) == sha else "hash mismatch"
            else:
                with tempfile.TemporaryDirectory(dir=folder) as temp:
                    file = Path(temp) / "partial"
                    with CLIENT.open(url, timeout=timeout) as response, file.open("xb") as target:
                        shutil.copyfileobj(response, target)
                    if digest(file) != sha:
                        states[name] = "hash mismatch"
                        continue
                    os.link(file, path)  # Atomic publication without replacing another download.
                    states[name] = "downloaded"
        except OSError as exc:
            states[name] = type(exc).__name__
    return states


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path)
    args = parser.parse_args()
    lab = tomllib.loads(args.config.read_text(encoding="utf8"))
    os.chdir(Path(__file__).resolve().parents[1])
    states = sync(
        Path(lab.get("packages", "tests/packages.txt")), Path(lab["apps"]), lab.get("download_timeout_s", 60)
    )
    for name, state in states.items():
        if state not in ("verified", "downloaded"):
            print(state, name)
    print(dict(Counter(states.values())))
    raise SystemExit(int(any(s not in ("verified", "downloaded") for s in states.values())))
