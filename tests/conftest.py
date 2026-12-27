"""Shared configuration and opt-in installer fixtures."""

import os
import tempfile
import time
from pathlib import Path

import pytest

from vmtest.config import iso_available, load_target, native_settings, results_dir
from vmtest.drivers.setup import SetupReader
from vmtest.hv.vbox import disposable_guest
from vmtest.report import RunSummary

REPO_ROOT = Path(__file__).resolve().parents[1]


def pytest_configure(config):
    if not config.option.collectonly:
        if config.pluginmanager.hasplugin("logging") and not config.getoption("log_level") and not config.getini("log_level"):
            config.option.log_level = "DEBUG"
        config.pluginmanager.register(RunSummary(config.rootpath), "vmtest-results")


@pytest.hookimpl(trylast=True)
def pytest_collection_modifyitems(config, items):
    if config.option.collectonly:
        return
    if os.getenv("VMTEST_AHK_ISO") and any("ahk_guest" in item.fixturenames for item in items):
        from vmtest.applications import installed_settings, media_manifest
        try:
            cd = Path(os.environ["VMTEST_AHK_ISO"]).resolve(strict=True)
            digest = media_manifest(cd)["sha256"][cd.name]
            if not cd.is_file() or cd.suffix.lower() != ".iso" or not cd.stat().st_size or not digest:
                raise ValueError("Expected a completed desktop CD and build.json")
            installed_settings()
        except (OSError, KeyError, TypeError, ValueError) as exc:
            raise pytest.UsageError(f"Invalid desktop media or configuration: {exc}") from exc
    native = [item for item in items if "rostests_guest" in item.fixturenames]
    if native:
        from vmtest.rostests import plan
        try:
            settings = native_settings()
            image = settings["iso"]
            if not image:
                return
            cases, _, dispatch = plan(image, settings, requested=[item.obj.rostest for item in native])
        except (OSError, KeyError, TypeError, ValueError) as exc:
            raise pytest.UsageError(f"Invalid rostests media: {exc}") from exc
        wanted = set(cases)
        omitted = {item for item in native if item.obj.rostest not in wanted}
        if not dispatch and [item.obj.rostest for item in native if item not in omitted] != cases:
            raise pytest.UsageError("Selection must include every packed rostest in CD order")
        config.hook.pytest_deselected(items=list(omitted))
        items[:] = [item for item in items if item not in omitted]


@pytest.fixture(scope="session")
def target():
    return load_target()


@pytest.fixture(scope="session")
def run_dir(target):
    root = results_dir(REPO_ROOT)
    root.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S-", time.gmtime())
    return Path(tempfile.mkdtemp(prefix=stamp, suffix=f"-{target[0]}", dir=root))


@pytest.fixture
def installer(request, case_evidence):
    """Check local OCR and disk inputs before touching a disposable guest."""
    name = getattr(request, "param", "reactos")
    if os.getenv("VMTEST_DISPOSABLE") != name:
        pytest.skip(f"requires explicit VMTEST_DISPOSABLE={name}")
    _, cfg = load_target(target=name)
    if not iso_available(cfg.get("iso")):
        pytest.skip("Installer target has no readable ISO")
    try:
        reader = SetupReader()
    except (ImportError, OSError, RuntimeError) as exc:
        pytest.fail(f"Installer needs the vision extra and local English OCR models: {exc}")

    serial_dir = case_evidence if name in ("reactos", "ws2003") else None
    with disposable_guest(name, cfg, restore=True, serial_dir=serial_dir) as hv:
        reader.evidence_dir = case_evidence
        yield hv, reader
