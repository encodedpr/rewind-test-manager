"""Assemble a private test CD without changing the stock ReactOS build."""

import argparse
import hashlib
import json
import mmap
import os
import subprocess
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from vmtest.config import native_settings
from vmtest.rostests import (
    NETWORK_CASES,
    NETWORK_EXE,
    SMOKE,
    build_arch,
    build_identity,
    catalog,
    media,
    pe_header,
    select_cases,
    visible_cases,
)

LAUNCHER = Path(__file__).resolve().parents[1] / "guest" / "runner.c"
TEST_GUEST = LAUNCHER.parents[1] / "tests" / "guest"
# Native packaging mounts tests/rostests read-only. Desktop packaging sees the full tree.
NETWORK_SOURCES = [
    LAUNCHER.parents[1] / "tests/rostests/network" / name
    for name in ("rewind_network.c", "core_udp.c", "core_connectex.c")
]
UI_SOURCES = [
    LAUNCHER.with_name(f)
    for f in ("ui.c", "clipboard.c", "windows.c", "applications.c", "system.c", "shell.c")
]
UI_LIBS = ["-lgdi32", "-lshell32", "-luser32", "-ladvapi32", "-lntdll"]


def sha256(path):
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def input_key(entries, files, recipe):
    # Keep guest destinations: some test data shares a basename with an OS DLL.
    inputs = list(files.items())
    for line in entries:
        if not line.strip():
            continue
        dest, _, source = line.rpartition("=")
        inputs.append((dest, Path(source)))
    hashes = {}
    for _, path in inputs:
        if path not in hashes:
            if path.is_dir():
                if any(path.iterdir()):
                    raise ValueError(f"Expected empty CD directory: {path}")
                hashes[path] = "empty directory"
            else:
                hashes[path] = sha256(path)
    data = [recipe, [(dest, hashes[path]) for dest, path in inputs]]
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


def cached_image(record):
    """Require both the manifest and the ISO to match before reusing cached media."""
    try:
        saved = json.loads(record.read_text(encoding="utf8"))
        image = Path(saved["image"])
        manifest = image.with_name("build.json")
        if sha256(manifest) == saved["manifest"] and image.stat().st_size:
            expected = json.loads(manifest.read_text(encoding="utf8"))["sha256"][image.name]
            if sha256(image) == expected:
                return image
    except (OSError, ValueError, TypeError, KeyError):
        pass
    return None


def remember(record, image):
    data = {"image": str(image.resolve()), "manifest": sha256(image.with_name("build.json"))}
    with tempfile.NamedTemporaryFile("w", dir=record.parent, delete=False) as handle:
        json.dump(data, handle)
    os.replace(handle.name, record)


def verified_packages(apps, manifest):
    files = {}
    for line in manifest.read_text(encoding="utf-8-sig").splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        digest, name, _ = map(str.strip, line.split("|"))
        path = apps / name
        if digest == "-" or not path.is_file():
            continue
        if path.is_symlink() or path.resolve().parent != apps.resolve() or "=" in name:
            raise ValueError("Invalid package path")
        if sha256(path) == digest:
            files["Apps/" + name] = path
        else:
            print("Skipping package with unexpected digest:", name)
    return files


def desktop_assets(apps, media_dir):
    assets = {}
    for name, root in (("Apps", apps), ("Media", media_dir)):
        if root is None:
            continue
        for path in sorted(root.iterdir()):
            if path.name.startswith(".") or not path.is_file():
                continue
            if path.is_symlink() or path.resolve().parent != root.resolve() or "=" in path.name:
                raise ValueError(f"Unsafe CD asset: {path.name}")
            assets[f"{name}/{path.name}"] = path.resolve()
    return assets


def stamp_cd(iso, date):
    """Remove wall-clock dates from mkisofs ISO 9660 descriptors and synthetic directories."""
    sector = 2048
    stamp = date.strftime("%Y%m%d00000000").encode("ascii") + b"\0"
    short = bytes([date.year - 1900, date.month, date.day, 0, 0, 0, 0])
    with iso.open("r+b") as stream, mmap.mmap(stream.fileno(), 0) as cd:

        def number(pos):
            return int.from_bytes(cd[pos : pos + 4], "little")

        pos = 16 * sector
        roots = []
        while cd[pos + 1 : pos + 6] == b"CD001":
            kind = cd[pos]
            if kind in (1, 2):
                for offset in (813, 830, 864):
                    cd[pos + offset : pos + offset + 17] = stamp
                roots.append((number(pos + 158), number(pos + 166)))
            pos += sector
            if kind == 255:
                break
        if not roots or cd[pos : pos + 4] != b"MKI ":
            raise ValueError("Unexpected mkisofs volume layout")
        cd[pos + 4 : pos + 29] = b" " * 25  # mkisofs command record creation time
        # mkisofs fingerprints the primary descriptor when it records inode hints.
        if cd[pos + sector - 3 : pos + sector] != bytes(3):
            cd[pos + sector - 3 : pos + sector] = sum(cd[16 * sector : 17 * sector]).to_bytes(3, "big")
        seen = set()
        while roots:
            block, size = roots.pop()
            if block in seen:
                continue
            seen.add(block)
            pos = block * sector
            end = pos + size
            if pos < 16 * sector or end > len(cd):
                raise ValueError("Invalid CD directory")
            while pos < end:
                length = cd[pos]
                if not length:
                    pos = (pos // sector + 1) * sector
                    continue
                if length < 34 or pos + length > end:
                    raise ValueError("Invalid CD entry")
                if cd[pos + 25] & 2:
                    cd[pos + 18 : pos + 25] = short
                    roots.append((number(pos + 2), number(pos + 10)))
                pos += length


def pack(
    stock,
    tests,
    out,
    *,
    ahk=False,
    cases=None,
    all_visible=False,
    apps=None,
    media_dir=None,
    reuse=False,
    reproducible=False,
    packages=None,
):
    """Build either a native runner CD or a desktop CD from matching ReactOS revisions."""
    settings = native_settings()
    arch = settings["arch"]
    if arch != build_arch(stock) or arch != build_arch(tests):
        raise ValueError("ReactOS, tests and configuration must use the same architecture")
    if ahk and arch != "i386":
        raise ValueError("Application packages require an i386 desktop")
    os_id, commit = build_identity(stock)
    tests_id, test_commit = build_identity(tests)
    if commit != test_commit:
        raise ValueError("ReactOS and test revisions differ")
    if not ahk and "ENABLE_ROSTESTS:BOOL=ON" not in (tests / "CMakeCache.txt").read_text():
        raise ValueError("Configure the test build with ENABLE_ROSTESTS=ON")
    mkisofs = stock / "host-tools/bin/mkisofs"
    compiler = "x86_64-w64-mingw32-gcc" if arch == "amd64" else "i686-w64-mingw32-gcc"
    if not mkisofs.is_file():
        mkisofs = mkisofs.with_suffix(".exe")
        if arch == "i386":
            compiler = "gcc"
    compiler = settings["compiler"] or compiler
    entries = (stock / "boot/livecd.Debug.lst").read_text().splitlines()
    native = {}
    probes = []
    if not ahk:
        if stock == tests:
            # The stock list already contains the test files we select below.
            entries = [line for line in entries if not line.startswith("reactos/bin/")]
        registry = catalog()
        if registry.get("arch", "i386") != arch:
            raise ValueError("Unexpected catalog architecture")
        if registry.get("reactos_commit") != test_commit:
            raise ValueError("Set VMTEST_ROSTESTS_CATALOG to a catalog generated for this revision")
        if all_visible:
            cases = visible_cases(registry)
        selected = select_cases(SMOKE if cases is None else cases, registry)
        binaries = {case.split(":")[0] for case in selected}
        paths = media(tests)
        occupied = {dest.lower() for dest in paths}
        occupied.update(line.partition("=")[0].lower() for line in entries)
        for exe, drop in registry["drops"].items():
            dest = "reactos/bin/" + exe
            if dest.lower() in occupied:
                raise ValueError(f"Native test conflicts with CD file: {exe}")
            paths[dest] = Path(drop["path"])
        if NETWORK_EXE in binaries:
            if (
                registry["suites"][NETWORK_EXE] != NETWORK_CASES
                or "reactos/bin/" + NETWORK_EXE in occupied
                or NETWORK_EXE in registry["drops"]
            ):
                raise ValueError("Unexpected Rewind probe catalog or conflicting executable")
            probes = NETWORK_SOURCES
        for exe in sorted(binaries - {NETWORK_EXE}):
            native["reactos/bin/" + exe] = paths["reactos/bin/" + exe]
        if cases is not None:
            # The LiveCD also supplies helper DLLs, manifests and testdata.
            for dest, path in paths.items():
                if dest.startswith("reactos/bin/suppl/") or dest == "reactos/bin/regtest.cmd":
                    continue
                if dest.endswith(".sys") and "kmtest.exe" not in binaries:
                    continue
                if dest.removeprefix("reactos/bin/") not in registry["suites"]:
                    native[dest] = path
        for path in native.values():
            if not path.is_file():
                raise FileNotFoundError(f"Build modules/rostests/all first: {path}")
    (init,) = [line for line in entries if line.startswith("reactos/system32/userinit.exe=")]
    entries.remove(init)
    boot = (stock / "boot/bootcd.Debug.lst").read_text().splitlines()
    for file in ("isoboot.bin", "freeldr.sys", "rosload.exe"):
        (entry,) = [line for line in boot if line.startswith(f"loader/{file}=")]
        entries.append(entry)
    sources = UI_SOURCES.copy() if ahk else [LAUNCHER]
    assets = desktop_assets(None if packages else apps, media_dir) if ahk else {}
    if packages:
        assets.update(verified_packages(apps, packages))
    if reuse:
        out.mkdir(parents=True, exist_ok=True)
        inputs = {**native, **assets, "packer": Path(__file__), "mkisofs": mkisofs}
        inputs.update({p.name: p for p in sources + probes})
        if ahk:
            inputs["ui.h"] = LAUNCHER.with_name("ui.h")
            inputs["title.c"] = TEST_GUEST / "title.c"
        recipe = [arch, compiler, os_id, tests_id, commit, settings["baud"], ahk, all_visible]
        if not ahk:
            recipe.extend(
                [
                    settings["guest_timeout_s"],
                    settings["slow_guest_timeout_s"],
                    settings["slow_cases"],
                    selected,
                ]
            )
        base_entries = entries.copy()
        cache_key = input_key(base_entries, inputs, recipe)
        record_path = out / (cache_key + ".json")
        if existing := cached_image(record_path):
            print("Reusing", existing)
            return existing
        out = Path(tempfile.mkdtemp(prefix="desktop-" if ahk else "native-", dir=out))
    else:
        out.mkdir()
    if probes:
        header = "static const char *cases[] = {" + ", ".join(map(json.dumps, NETWORK_CASES)) + ", NULL};"
        (out / "network_cases.h").write_text(header, encoding="ascii")
        binary = out / NETWORK_EXE
        subprocess.run(
            [
                compiler,
                "-Os",
                "-static",
                "-Wall",
                "-Wextra",
                "-Wl,--no-insert-timestamp",
                "-I",
                out,
                "-o",
                binary,
                *probes,
                "-lws2_32",
            ],
            check=True,
        )
        if pe_header(binary.read_bytes())[1] != arch:
            raise ValueError("Wrong networking probe architecture")
        native["reactos/bin/" + NETWORK_EXE] = binary
    runner = out / "runner.exe"
    if reproducible and (not (all_visible or ahk) or reuse):
        raise ValueError("Reproducible packaging requires a fresh native dispatch CD")
    if not ahk:
        lines = [
            f"#define VMTEST_TIMEOUT_MS {settings['guest_timeout_s'] * 1000}UL",
            f"#define VMTEST_BAUD {settings['baud']}UL",
            "static struct { char exe[128], list[160], command[256]; DWORD timeout; } cases[] = {",
        ]
        for case in selected:
            exe, name = case.split(":")
            flag = "--list-all" if exe == "kmtest.exe" else "--list"
            slow = case in settings["slow_cases"]
            timeout = settings["slow_guest_timeout_s" if slow else "guest_timeout_s"]
            lines.append(f'    {{"{exe}", "{exe} {flag}", "{exe} {name}", {timeout * 1000}UL}},')
        if all_visible:
            lines.insert(0, "#define VMTEST_DISPATCH 1")
        (out / "cases.h").write_text("\n".join(lines + ["};", ""]), encoding="ascii")
    subprocess.run(
        [
            compiler,
            "-Os",
            "-static",
            "-Wall",
            "-Wextra",
            *(["-Wl,--no-insert-timestamp"] if reproducible else []),
            "-I",
            out,
            "-o",
            runner,
            *sources,
            *(UI_LIBS if ahk else []),
        ],
        check=True,
    )
    if arch == "amd64" and pe_header(runner.read_bytes())[1] != arch:
        raise ValueError("Wrong launcher architecture")
    (out / "freeldr.ini").write_text(
        rf"""[FREELOADER]
DefaultOS=LiveImg_Debug
TimeOut=0
[Display]
MinimalUI=Yes
[Operating Systems]
LiveImg_Debug="ReactOS native tests"
[LiveImg_Debug]
BootType=Windows2003
SystemPath=\reactos
Options=/DEBUG /DEBUGPORT=COM1 /BAUDRATE={settings["baud"]} /SOS /FASTDETECT /MININT
""",
        encoding="ascii",
    )
    tag = "ui.tag" if ahk else "vmtest.tag"
    (out / tag).write_text(tests_id, encoding="ascii")
    files = {
        "reactos/system32/userinit.exe": runner,
        "/freeldr.ini": out / "freeldr.ini",
        "reactos/bin/" + tag: out / tag,
    }
    if reproducible:
        date = datetime.strptime(os_id[:8], "%Y%m%d").replace(tzinfo=UTC)
        for path in [*files.values(), *([binary] if probes else [])]:
            os.utime(path, (date.timestamp(), date.timestamp()))
    files.update(native)
    if ahk:
        files["/ui.exe"] = runner
        title_source = TEST_GUEST / "title.c"
        sources.extend([title_source, LAUNCHER.with_name("ui.h")])
        for suffix in ("", "Lite"):
            name = f"HelloWorldSpace{suffix}.exe"
            key = "Apps/" + name
            if key not in assets:
                subprocess.run(
                    [
                        compiler,
                        "-Os",
                        "-mwindows",
                        "-Wall",
                        "-Wextra",
                        *(["-Wl,--no-insert-timestamp"] if reproducible else []),
                        *(["-DLITE"] if suffix else []),
                        "-o",
                        out / name,
                        title_source,
                    ],
                    check=True,
                )
                assets[key] = out / name
                if reproducible:
                    os.utime(assets[key], (date.timestamp(), date.timestamp()))
    entries.extend(f"reactos/{key}={path.as_posix()}" for key, path in assets.items())
    entries.extend(f"{key}={path.as_posix()}" for key, path in files.items())
    manifest = out / "live.lst"
    manifest.write_text("\n".join(entries) + "\n", encoding="utf-8")
    iso = out / ("ahk.iso" if ahk else "rostests.iso")
    subprocess.run(
        [
            mkisofs,
            "-quiet",
            "-o",
            iso,
            "-iso-level",
            "4",
            "-volid",
            "ReactOS",
            "-volset",
            "ReactOS",
            "-eltorito-platform",
            "x86",
            "-eltorito-boot",
            "loader/isoboot.bin",
            "-no-emul-boot",
            "-boot-load-size",
            "4",
            "-hide",
            "boot.catalog",
            "-duplicates-once",
            "-no-cache-inodes",
            "-graft-points",
            "-path-list",
            manifest,
        ],
        check=True,
    )
    if reproducible:
        stamp_cd(iso, date)
    hashes = {}
    for path in [*files.values(), *sources, *probes, iso, *([] if ahk else [out / "cases.h"])]:
        with path.open("rb") as f:
            hashes[path.name] = hashlib.file_digest(f, "sha256").hexdigest()
    record = {"arch": arch, "reactos": os_id, "tests": tests_id, "reactos_commit": commit, "sha256": hashes}
    if ahk:
        record["assets"] = {}
        for key, path in assets.items():
            with path.open("rb") as source:
                record["assets"][key] = hashlib.file_digest(source, "sha256").hexdigest()
    if not ahk:
        for exe in binaries.intersection(registry["drops"]):
            if hashes[paths["reactos/bin/" + exe].name] != registry["drops"][exe]["sha256"]:
                raise ValueError(f"Native test changed during packing: {exe}")
            hashes[exe] = registry["drops"][exe]["sha256"]
        record["cases"] = selected
        record["dispatch"] = all_visible
        for key in ("guest_timeout_s", "slow_guest_timeout_s", "slow_cases"):
            record[key] = settings[key]
        record["baud"] = settings["baud"]
    (out / "build.json").write_text(json.dumps(record, indent=2), encoding="utf-8")
    if reuse:
        if input_key(base_entries, inputs, recipe) != cache_key:
            raise ValueError("CD inputs changed during packaging")
        remember(record_path, iso)
    print(iso)
    return iso


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ahk", action="store_true", help="Build the Python-controlled desktop test CD")
    parser.add_argument("--apps", type=Path, help="Private directory of guest application packages")
    parser.add_argument("--packages", type=Path, help="Only include checksum-verified application installers")
    parser.add_argument("--media", type=Path, help="Private directory of guest test inputs")
    parser.add_argument(
        "--case", action="append", dest="cases", help="Select executable.exe:case (repeatable)"
    )
    parser.add_argument(
        "--all-visible", action="store_true", help="Wait for pytest to select visible cases by ID"
    )
    parser.add_argument("--reproducible", action="store_true", help="Use build dates for native retry media")
    parser.add_argument("--reuse", action="store_true", help="Use OUT as a verified image cache")
    parser.add_argument("stock", type=Path)
    parser.add_argument("tests", type=Path, nargs="?")
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    if args.packages and not args.apps:
        parser.error("--packages requires --apps")
    if (args.apps or args.media) and not args.ahk:
        parser.error("--apps and --media require --ahk")
    if args.ahk == bool(args.tests) or sum(map(bool, (args.ahk, args.cases, args.all_visible))) > 1:
        parser.error("use STOCK TESTS OUT for native tests or --ahk STOCK OUT for desktop tests")
    pack(
        args.stock.resolve(),
        (args.tests or args.stock).resolve(),
        args.out.resolve(),
        ahk=args.ahk,
        cases=args.cases,
        all_visible=args.all_visible,
        apps=args.apps,
        media_dir=args.media,
        reuse=args.reuse,
        reproducible=args.reproducible,
        packages=args.packages,
    )
