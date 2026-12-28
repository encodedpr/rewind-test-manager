"""Offline i386 and AMD64 rostests catalog. Set VMTEST_ROSTESTS_CATALOG to use a private --output file."""
import argparse
import hashlib
import json
import os
import re
import struct
import subprocess
from pathlib import Path

INDEX = Path(__file__).with_name("rostests.json")
NETWORK_EXE = "rewind_network.exe"
NETWORK_CASES = ["CORE_17174", "CORE_17174_refusal", "CORE_17521", "CORE_17521_no_peer",
                 "CORE_17521_async", "CORE_17526_send", "CORE_17526_recv", "CORE_17526_short"]
SMOKE = ["kernel32_winetest.exe:version", "kernel32_apitest.exe:GetCurrentDirectory"]


def drop_files():
    """Find guest suites without executing any of them on the host."""
    from .config import REPO_ROOT, native_settings

    files = {}
    seen = {"kmtest.exe", "runner.exe"}
    for directory in native_settings()["native_dirs"]:
        root = REPO_ROOT / directory
        if not root.is_dir() or root.is_symlink():
            raise ValueError(f"Invalid native test directory: {root}")
        root = root.resolve()
        for path in sorted(root.rglob("*"), key=lambda p: p.as_posix()):
            if path.is_symlink() or not path.resolve().is_relative_to(root):
                raise ValueError(f"Unexpected link in native test directory: {path}")
            if path.suffix.lower() != ".exe" or not path.is_file():
                continue
            name = path.stem + ".exe"
            if name.lower() in seen or not re.fullmatch(r"[A-Za-z0-9_]{1,123}\.exe", name):
                raise ValueError(f"Duplicate or invalid native test: {path}")
            files[name] = path
            seen.add(name.lower())
    return dict(sorted(files.items()))


def _check_names(exe, names):
    if (not isinstance(names, list) or not names
            or not all(isinstance(n, str) and re.fullmatch(r"-?[A-Za-z0-9_]{1,127}", n) for n in names)
            or len({n.removeprefix("-") for n in names}) != len(names)):
        raise ValueError(f"Invalid case list for {exe}")


def catalog():
    if index := os.environ.get("VMTEST_ROSTESTS_CATALOG") or (INDEX if INDEX.is_file() else None):
        registry = json.loads(Path(index).read_text(encoding="utf-8"))
    else:
        # Keep the two original tests discoverable without claiming a build identity.
        registry = {"suites": {exe: [name] for exe, name in (case.split(":") for case in SMOKE)}}
    if not isinstance(registry, dict) or not isinstance(registry.get("suites"), dict):
        raise ValueError("Expected a native catalog with suites")
    suites = registry["suites"]
    reserved = {exe.lower() for exe in suites}
    if not suites or len(reserved) != len(suites):
        raise ValueError("Expected unique native suites")
    for exe, names in suites.items():
        if not re.fullmatch(r"[A-Za-z0-9_]{1,123}\.exe", exe):
            raise ValueError("Invalid native suite")
        _check_names(exe, names)
    registry["drops"] = {}
    for exe, path in drop_files().items():
        if exe.lower() in reserved:
            raise ValueError(f"Native test shadows a registered suite: {path}")
        data = path.read_bytes()
        try:
            names = linked_tests(data, registry.get("arch", "i386"))
        except (KeyError, ValueError, struct.error) as exc:
            raise ValueError(f"Expected a matching test executable with a .test table: {path}") from exc
        _check_names(path, names)
        suites[exe] = names
        registry["drops"][exe] = {"path": str(path), "sha256": hashlib.sha256(data).hexdigest()}
    return registry


def plan(image, settings=None, *, requested=()):
    image = Path(image)
    manifest = json.loads(image.with_name("build.json").read_text(encoding="utf-8"))
    for key in ("guest_timeout_s", "slow_guest_timeout_s", "slow_cases", "baud"):
        if settings and key in manifest and manifest[key] != settings[key]:
            raise ValueError(f"Rebuild the native CD to apply {key}")
    cases = manifest.get("cases", SMOKE)  # Original two-case CDs predate the cases field.
    digest = manifest["sha256"][image.name]
    registry = catalog()
    revision = registry.get("reactos_commit", "")
    arch = registry.get("arch")
    if (arch not in ("i386", "amd64") or arch != manifest.get("arch", "i386")
            or arch != (settings or {}).get("arch", arch)):
        raise ValueError("VMTEST_ROSTESTS_CATALOG, native CD and settings must use the same architecture")
    if (not isinstance(revision, str)
            or not re.fullmatch("[0-9a-f]{40}", revision)
            or manifest.get("reactos_commit", revision) != revision):
        raise ValueError("Set VMTEST_ROSTESTS_CATALOG to the matching catalog for this CD revision")
    packed = {case.partition(":")[0] for case in cases}
    for exe, drop in registry["drops"].items():
        if exe in packed and drop["sha256"] != manifest["sha256"].get(exe):
            raise ValueError(f"Rebuild the native CD for changed test {exe}")
    # Fixed batches intentionally deselect everything outside their packed list.
    if manifest.get("dispatch") or not set(cases).intersection(requested):
        for case in sorted(set(requested).difference(cases)):
            exe, _, name = case.partition(":")
            if exe in registry["drops"] and name in registry["suites"][exe]:
                raise ValueError(f"Rebuild the native CD to include {case}")
    if cases != select_cases(cases, registry) or not re.fullmatch("[0-9a-f]{64}", digest):
        raise ValueError("Invalid native test CD manifest")
    return cases, digest, manifest.get("dispatch") is True


def visible_cases(registry=None):
    suites = (registry or catalog())["suites"]
    return [f"{exe}:{name}" for exe, names in suites.items() for name in names
            if not name.startswith("-")]


def select_cases(requested, registry=None):
    """Order the CD exactly as pytest collects it. Never implicitly run hidden tests."""
    ordered = visible_cases(registry)
    wanted = set(requested)
    # These strings become C literals in the guest's fixed-size command buffers.
    if (not wanted or len(wanted) > 32767 or len(wanted) != len(requested) or not wanted.issubset(ordered)
            or any(not re.fullmatch(r"[A-Za-z0-9_]{1,123}\.exe:[A-Za-z0-9_]{1,127}", s)
                   for s in wanted)):
        raise ValueError("Expected unique registered, visible executable:case names")
    return [case for case in ordered if case in wanted]


def media(build):
    entries = (build / "boot/livecd.Debug.lst").read_text().splitlines()
    return {dest: Path(path) for line in entries if "=" in line
            for dest, path in [line.split("=", 1)] if dest.startswith("reactos/bin/")}


def _sections(data, coff):
    machine, count, _, _, _, optional, _ = struct.unpack_from("<HHIIIHH", data, coff)
    if machine not in (0x14c, 0x8664):
        raise ValueError("Expected i386 or AMD64 COFF")
    start = coff + 20 + optional
    for i in range(count):
        name, size, rva, raw, offset = struct.unpack_from("<8sIIII", data, start + i * 40)
        yield name.rstrip(b"\0"), rva, data[offset:offset + (size or raw)]


def pe_header(data):
    if len(data) < 64 or data[:2] != b"MZ":
        raise ValueError("Expected a PE image")
    pe, = struct.unpack_from("<I", data, 60)
    if data[pe:pe+4] != b"PE\0\0":
        raise ValueError("Invalid PE header")
    machine, = struct.unpack_from("<H", data, pe + 4)
    return pe, {0x14c: "i386", 0x8664: "amd64"}[machine]


def linked_tests(data, expected=None):
    """Read the START_TEST pointer pairs without executing the guest image."""
    pe, arch = pe_header(data)
    if expected and arch != expected:
        raise ValueError("Unexpected test executable architecture")
    wide = arch == "amd64"
    base, = struct.unpack_from("<Q" if wide else "<I", data, pe + (48 if wide else 52))
    sections = {name: (base + rva, raw) for name, rva, raw in _sections(data, pe + 4)}
    table = sections[b".test"][1]
    names = []
    for address, function in struct.iter_unpack("<QQ" if wide else "<II", table):
        if function:  # The first entry is the linker sentinel.
            for start, raw in sections.values():
                if start <= address < start + len(raw):
                    pos = address - start
                    names.append(raw[pos:raw.index(b"\0", pos)].decode("ascii"))
                    break
            else:
                raise ValueError("Unmapped test name")
    return names


def kernel_tests(build, arch="i386"):
    # In the two COFF objects TestList contains .rdata-relative name offsets.
    names = {}
    root = build / "modules/rostests/kmtests/CMakeFiles"
    for target in ("kmtest", "kmtest_drv"):
        obj = root / f"{target}.dir" / target / "testlist.c.obj"
        symbols = subprocess.check_output(["nm", obj], text=True)
        pos = int(re.search(r"^([0-9a-fA-F]+) R _?TestList$", symbols, re.M)[1], 16)
        blob = obj.read_bytes()
        wide = arch == "amd64"
        if struct.unpack_from("<H", blob)[0] != (0x8664 if wide else 0x14c):
            raise ValueError("Unexpected kmtest architecture")
        raw = next(data for name, _, data in _sections(blob, 0) if name == b".rdata")
        for i in range(pos, len(raw), 16 if wide else 8):
            offset, = struct.unpack_from("<Q" if wide else "<I", raw, i)
            if i != pos and not offset:
                break
            if offset >= pos:
                raise ValueError("Invalid kernel test name offset")
            name = raw[offset:raw.index(b"\0", offset, pos)].decode("ascii")
            # kmtest's user-mode table wins when a driver case has the same name.
            names.setdefault(name.removeprefix("-"), name)
    return [names[key] for key in sorted(names)]


def boot_commit(path):
    """Identify the kernel that actually booted, independently of the checkout."""
    try:
        with path.open("rb") as source:
            banner = source.read(65536)
    except OSError:
        return None
    match = re.search(rb"ReactOS [^\r\n]*\(Build [^)\r\n]+\) \(Commit ([0-9a-fA-F]{40})\)", banner)
    return match[1].decode("ascii").lower() if match else None


def build_identity(build):
    header = (build / "sdk/include/reactos/buildno.h").read_text()
    version = re.search(r'#define KERNEL_VERSION_BUILD_STR\s+"([^"]+)"', header)
    commit = re.search(r'#define KERNEL_VERSION_COMMIT_HASH\s+"([0-9a-f]{40})"', header)
    if not version or not commit or not commit[1].startswith(version[1].split("-")[-1]):
        raise ValueError(f"Missing or inconsistent ReactOS commit in {build}/sdk/include/reactos/buildno.h")
    return version[1], commit[1]


def build_arch(build):
    cache = build / "CMakeCache.txt"
    if cache.is_file():
        match = re.search(r"^ARCH:[^=]+=(.+)$", cache.read_text(), re.M)
        if match:
            if match[1] not in ("i386", "amd64"):
                raise ValueError("Unsupported ReactOS architecture")
            return match[1]
    return "i386"  # Older build fixtures predate the architecture field.


def generate(build):
    arch = build_arch(build)
    version, commit = build_identity(build)
    files = media(build)
    suites = {}
    for dest, path in sorted(files.items()):
        if not re.fullmatch(r"reactos/bin/[^/]+\.exe", dest, re.I):
            continue
        exe = path.name
        if exe == "kmtest.exe":
            if not path.is_file() or not files["reactos/bin/kmtest_drv.sys"].is_file():
                raise ValueError("Build kmtest and its driver first")
            names = kernel_tests(build, arch)
        else:
            try:
                names = linked_tests(path.read_bytes(), arch)
            except KeyError as exc:
                if exc.args != (b".test",) or exe.endswith("test.exe"):
                    raise ValueError(f"Missing test table in {dest}") from exc
                continue  # Ordinary guest helper, no linked test entries.
        if dest != "reactos/bin/" + exe or not re.fullmatch(r"[A-Za-z0-9_]{1,123}\.exe", exe):
            raise ValueError(f"Unexpected suite path {dest}")
        _check_names(exe, names)
        suites[exe] = names
    # Retain the order of the original two-case CD.
    first = {exe: suites[exe] for exe, _ in (case.split(":") for case in SMOKE)}
    if arch == "i386":
        if any(name.lower() == NETWORK_EXE for name in suites):
            raise ValueError("ReactOS suite conflicts with Rewind networking probes")
        first[NETWORK_EXE] = NETWORK_CASES
    return {"build": version, "reactos_commit": commit, "arch": arch, "suites": {**first, **suites}}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("build", type=Path)
    parser.add_argument("--output", type=Path, default=INDEX, help="Write a build-specific catalog")
    args = parser.parse_args()
    registry = generate(args.build)
    args.output.write_text(json.dumps(registry, indent=2) + "\n", encoding="utf-8")
    print(len(registry["suites"]), "suites,", sum(map(len, registry["suites"].values())), "cases")
