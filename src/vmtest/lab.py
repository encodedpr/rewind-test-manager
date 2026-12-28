"""Rewind pytest plugin for private Linux guest runs of the external VM suite."""
import json
import os
from pathlib import Path
import re

import pytest

from .config import REPO_ROOT
from .report import RunSummary
from .rostests import build_arch, build_identity, visible_cases


def case_console(data, params, test_name=None):
    """Split a multi-command fixture at guest markers. Preserve the boot prefix."""
    if test_name == "test_listener_identity":
        command = "ports.exe"
    elif "executable" in params:
        command = f"{params['executable']}.exe {params['name']}"
    elif "test" in params:
        command = "kmtest.exe " + params["test"]
    elif "program" in params:
        command = f"{params['program']}.exe {params['case']}"
    else:
        return data, None
    first = data.find(b"VMQA BEGIN ")
    pos = data.find(b"VMQA BEGIN " + command.encode() + b"\n")
    if pos < 0:
        return data[:first] if first >= 0 else data, None
    block = data[pos:].split(b"VMQA BEGIN ", 1)[1].split(b"VMQA BEGIN ", 1)[0]
    match = re.search(rb"(?m)^VMQA END (\d+)\n", block)
    selected = data[:first] + b"VMQA BEGIN " + (block[:match.end()] if match else block)
    if not match or " " not in command:
        return selected, None
    from .drivers.native import classify_native
    result = classify_native(command.split()[-1], block[:match.start()], int(match[1]), complete=True)
    return selected, result["assertions"] if result["counted"] else None


def pytest_configure(config):
    build = Path(os.environ["VMTEST_LAB_BUILD"])
    revision = os.environ["VMTEST_LAB_REVISION"]
    if (os.environ.get("ROUTER_QA_LIVE") != "1" or os.environ.get("ROUTER_REPLAY")
            or not Path(os.environ["VMTEST_SLOT_SOCKET"]).is_socket()
            or build_arch(build) != "i386" or build_identity(build)[1] != revision):
        raise pytest.UsageError("Expected a managed, matching i386 live build")
    config.pluginmanager.register(LabReport(build, revision), "vmtest-results")


def peers(item):
    params = getattr(getattr(item, "callspec", None), "params", {})
    if group := params.get("transit"):
        return 4 if group == "eight" else 3
    if (item.originalname in ("test_router_client", "test_udp_125mb")
            or params.get("adapter") or params.get("reuse") == "lan"):
        return 2
    return 1


def workloads(items):
    """Keep a shared guest fixture and all consumers of its output together."""
    groups = {}
    shared = ("transit", "reuse", "sweep", "loopback", "kernel_log", "native", "sockets",
              "mask_run", "tls_run", "recovery_results", "client_result")
    for item in items:
        params = getattr(getattr(item, "callspec", None), "params", {})
        fixture = next((name for name in shared if name in item.fixturenames), None)
        key = (item.path, fixture, params.get("adapter"), params.get(fixture)) if fixture else item.nodeid
        groups.setdefault(key, (peers(item), []))[1].append(item.nodeid)
    return list(groups.values())


def prerequisite(item, build, visible, limit):
    if item.path.stem == "test_services":
        for service in ("dnsd", "dhcpd"):
            if not (build / "base/services" / service / (service + ".exe")).is_file():
                return f"Selected OS build lacks {service}.exe"
    params = getattr(getattr(item, "callspec", None), "params", {})
    if (params.get("transit") or params.get("router") is True or item.originalname == "test_reconnect"):
        driver = build / "drivers/network/tcpip/tcpip.sys"
        if "IPEnableRouter".encode("utf-16le") not in driver.read_bytes():
            return "Blocked: selected tcpip.sys lacks IPEnableRouter forwarding support"
    case = None
    if item.originalname == "test_native_batch":
        case = f"{params['executable']}.exe:{params['name']}"
    elif item.originalname == "test_udp_bound":
        case = "ws2_32_apitest.exe:udp_bound"
    if case and case not in visible:
        return f"Selected OS build lacks {case}"
    if peers(item) > limit:
        return f"Requires {peers(item)} workers for this topology"


class LabReport(RunSummary):
    def __init__(self, build, revision):
        super().__init__(REPO_ROOT)
        self.build = build
        self.revision = revision
        self.output = Path(os.environ["ROUTER_QA_OUTPUT"])
        self.groups = {}
        self.worker = os.environ.get("VMTEST_WORKER", "lab")

    def pytest_collection_modifyitems(self, config, items):
        suites = json.loads(os.environ["VMTEST_LAB_SUITES"])
        limit = int(os.environ["VMTEST_MAX_WORKERS"])
        visible = set(visible_cases())
        os.environ["ROUTER_QA_NATIVE_CASES"] = json.dumps(sorted(visible))
        kept, excluded = [], []
        for item in items:
            if "lab/" + item.path.stem.removeprefix("test_") not in suites:
                excluded.append(item)
                continue
            if reason := prerequisite(item, self.build, visible, limit):
                item.add_marker(pytest.mark.skip(reason=reason))
            kept.append(item)
        config.hook.pytest_deselected(items=excluded)
        items[:] = kept

    def pytest_collection_finish(self, session):
        super().pytest_collection_finish(session)
        for item, row in self.cases.items():
            marker = item.get_closest_marker("rewind")
            module, suite = marker.args if marker else ("Lab", item.path.stem)
            row.update(nodeid=item.path.relative_to(session.config.rootpath).as_posix() + "::" + item.nodeid.partition("::")[2],
                       module=module, suite=suite, target="reactos", reactos_commit=self.revision,
                       snapshot_kind="lab", snapshot_id=self.revision, job_id=os.getenv("VMTEST_JOB_ID"),
                       worker=self.worker, runner=dict(hypervisor="QEMU", name="ReactOS live lab",
                                                 cpu="qemu32", cpus=1, memory_mb=1024, accel="tcg"))

    def pytest_runtest_setup(self, item):
        self.before = set(self.output.iterdir())
        if self.batch:
            self.live.start(self.cases[item], self.worker, "QEMU · isolated VM lab")

    @pytest.hookimpl(hookwrapper=True)
    def pytest_fixture_setup(self, fixturedef, request):
        if fixturedef.scope == "function":
            yield
            return
        before = set(self.output.iterdir())
        yield
        self.groups[fixturedef.argname] = set(self.output.iterdir()) - before

    def pytest_runtest_teardown(self, item):
        row = self.cases[item]
        for key, value in item.user_properties:
            if key == "rewind_metrics":
                metrics = json.loads(value)
                if isinstance(metrics, dict) and all(type(x) in (int, float) for x in metrics.values()):
                    json.dumps(metrics, allow_nan=False)
                    row["metrics"] = metrics
        if row["outcome"] == "skipped":
            if row.get("reason", "").startswith("Blocked:"):
                row["blocked"] = True
            return
        folders = set(self.output.iterdir()) - self.before
        for name in item.fixturenames:
            folders.update(self.groups.get(name, ()))
        logs = [p / "com1.log" for p in sorted(folders) if (p / "com1.log").is_file()
                and (p / "com1.log").resolve() == p / "com1.log"]
        if logs:
            dest = self.evidence_dir(item) / "com1-lab.log"
            with dest.open("xb") as out:
                for path in logs:
                    out.write(f"\nGuest {path.parent.name} · fixture console\n".encode())
                    params = getattr(getattr(item, "callspec", None), "params", {})
                    data, counts = case_console(path.read_bytes().replace(b"\r", b""), params, item.originalname)
                    if stop := re.search(rb"Fatal System Error: (0x[0-9A-Fa-f]+)", data):
                        row["guest_stop"] = f"{path.parent.name} bugcheck {stop[1].decode()}"
                    start = out.tell() + data.find(b"VMQA BEGIN ")
                    out.write(data)
                    if counts:
                        row["metrics"] = {k: counts[k] for k in ("passed", "executed", "failed", "skipped")}
                        row.setdefault("during_test", {})["serial"] = [start, out.tell()]
