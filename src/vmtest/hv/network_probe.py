"""Build an isolated probe CD from the selected i386 Debug manifest."""
import hashlib
import os
import subprocess
import time
from contextlib import contextmanager
from pathlib import Path

from vmtest.config import REPO_ROOT as ROOT
from .router import _isolated_router, router_revisions


def sha(path):
    with path.open("rb") as src:
        return hashlib.file_digest(src, "sha256").hexdigest()


def verified_template(base):
    if not base.is_file() or not base.name.lower().endswith(".vdi.template"):
        raise ValueError("Expected a private VDI template")
    digest = sha(base)
    for line in base.with_name("SHA256SUMS").read_text(encoding="utf-8").splitlines():
        fields = line.split(maxsplit=1)
        if len(fields) == 2 and fields[0].lower() == digest and fields[1].removeprefix("*") == base.name:
            return digest
    raise ValueError("Unverified ReactOS template")


def build_probe(directory, build, names, *, cfg, installed=False):
    sources = [ROOT / "tests/rostests/network" / f"core_{name}.c" for name in names]
    gcc = cfg.get("gcc", "i686-w64-mingw32-gcc")
    tool = "mkisofs.exe" if os.name == "nt" else "mkisofs"
    mkisofs = cfg.get("mkisofs", build / "host-tools" / "bin" / tool)
    exe, cd = directory / "core.exe", directory / "probe.iso"
    subprocess.run([gcc, "-Os", "-Wall", "-Wextra", "-static", "-o", exe, *sources,
                    "-lws2_32", "-liphlpapi", "-lole32", "-luuid", "-lshell32", "-luser32",
                    "-ldnsapi", "-ladvapi32"],
                   check=True, env=dict(os.environ, TEMP=str(directory), TMP=str(directory), TMPDIR=str(directory)))
    if installed:
        subprocess.run([mkisofs, "-quiet", "-o", cd,
                        "-graft-points", "core.exe=" + exe.as_posix()], cwd=directory, check=True)
        return cd, {p.name: sha(p) for p in [*sources, exe, cd]}
    base = build / "boot/bootcd.Debug.lst"
    manifest = directory / "probe.lst"
    manifest.write_bytes(base.read_bytes().rstrip() + f"\nreactos/system32/core.exe={exe.as_posix()}\n".encode())
    subprocess.run([mkisofs, "-quiet", "-o", cd, "-iso-level", "4",
                    "-volid", "ReactOS", "-volset", "ReactOS", "-eltorito-platform", "x86",
                    "-eltorito-boot", "loader/isoboot.bin", "-no-emul-boot", "-boot-load-size", "4",
                    "-hide", "boot.catalog", "-duplicates-once", "-no-cache-inodes", "-graft-points",
                    "-path-list", manifest], cwd=base.parent, check=True)
    modules = [build / path for path in ("dll/win32/iphlpapi/iphlpapi.dll", "dll/win32/wshtcpip/wshtcpip.dll",
               "dll/win32/msafd/msafd.dll", "dll/win32/dnsapi/dnsapi.dll", "drivers/network/afd/afd.sys",
               "base/services/dhcpcsvc/dhcpcsvc.dll", "base/services/dnsrslvr/dnsrslvr.dll",
               "drivers/network/tcpip/tcpip.sys", "dll/shellext/netshell/netshell.dll")]
    return cd, {p.name: sha(p) for p in [*sources, *modules, exe, cd, manifest]}


@contextmanager
def network_probe(target, run_dir, names, *, template=None):
    name, cfg = target
    if name not in ("stock", "router") or cfg["forwarding"] is not False or cfg["hypervisor"] != "qemu":
        raise ValueError("Network probes require an isolated, non-forwarding QEMU target")
    iso = Path(cfg["iso"]).resolve(strict=True)
    print(run_dir, flush=True)
    cd, hashes = build_probe(run_dir, iso.parent, names, cfg=cfg, installed=bool(template))
    overlay = None
    if template:
        base = Path(template).resolve(strict=True)
        if name != "stock":
            raise ValueError("Installed media requires the stock target")
        digest = verified_template(base)
        hashes[base.name] = digest
        overlay = run_dir / "lease.qcow2"
        if overlay.exists() or overlay.is_symlink():
            raise FileExistsError(overlay)
        subprocess.run([cfg.get("qemu_img", "qemu-img"), "create", "-f", "qcow2",
                        "-F", "vdi", "-b", base, overlay], check=True)
    revisions = router_revisions(cfg)
    with _isolated_router(cfg, cd, run_dir, probe=True, overlay=overlay) as (guest, links):
        for _ in range(1 if template else 2):
            time.sleep(1.5)
            guest.send_keys("ENTER")
        evidence = dict(hashes=hashes, revisions=revisions)
        yield guest, links, evidence
    evidence["qemu_exit"] = guest.proc.returncode
    if template:
        assert sha(base) == digest
