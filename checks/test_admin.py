"""Exercise the private settings API on loopback, without a worker or guest."""
import json
import threading
from http.client import HTTPConnection

import pytest

from vmtest.results_server import make_server


def test_settings_access(tmp_path, monkeypatch):
    from vmtest import admin

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("VMTEST_WORKERS", "4")
    monkeypatch.setenv("VMTEST_ARCH", "i386")
    monkeypatch.setenv("VMTEST_KEY_FILE", "private-secret-path")
    for name in ("queue", "results", "status", "reactos.git"):
        (tmp_path / name).mkdir()
    (tmp_path / "reactos.git/HEAD").touch()
    key = "c" * 64
    (tmp_path / "queue" / (key + ".json")).write_text(json.dumps(dict(
        repository="sample/os", sha="b"*40, branch="main", received="2026-12-28")))
    (tmp_path / "logs").mkdir()
    (tmp_path / "logs" / (key + ".log")).write_text("started\ntoken=private-string\n")
    import os
    for i, name in enumerate("bacdef0"):
        folder = tmp_path / "build/jobs" / (name*40)
        folder.mkdir(parents=True)
        os.utime(folder, (100+i, 100+i))
    (tmp_path / "status/installed.sha256").write_text("test")
    password = "example with a long random passphrase"
    admin.setup(password)
    with make_server(tmp_path / "results", 0, queue=tmp_path / "queue",
                     key=b"x"*32, repository="sample/os") as server:
        thread = threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True)
        thread.start()

        def request(path, data=None, **headers):
            conn = HTTPConnection(*server.server_address, timeout=8)
            try:
                if data is None:
                    conn.request("GET", path)
                else:
                    conn.request("POST", path, json.dumps(data), {"Content-Type": "application/json", **headers})
                response = conn.getresponse()
                assert response.getheader("Cache-Control") == "no-store"
                return response.status, response.read().decode()
            finally:
                conn.close()

        try:
            assert 'href="/admin/"' in request("/")[1] and 'href="/admin/"' in request("/workers")[1]
            code, page = request("/admin/")
            assert code == 200 and 'type="password"' in page and "reactos.git" not in page
            assert '<fieldset id="options" disabled hidden>' in page
            for label in ("Move up", "Move down", "Stop job", "Delete past run", "Review report"):
                assert label in page
            url = "/admin/settings"
            headers = {"X-Rewind-Admin": "1"}
            login = dict(password=password)
            assert request(url)[0] == 404
            assert request(url, login)[0] == 403
            assert request(url, login, **headers, **{"Sec-Fetch-Site": "cross-site"})[0] == 403
            assert request(url, dict(password="wrong", settings={}), **headers)[0] == 403
            code, body = request(url, login, **headers)
            assert code == 200 and password not in body and "sample/os" in body
            assert "private-secret-path" not in body
            runtime = json.loads(body)["runtime"]
            assert runtime["rostests"]["max_parallel"] == 4 and "slow_cases" in runtime["rostests"]
            assert runtime["mirrors"] == ["reactos.git"]
            assert "private-string" not in body
            assert "started" in json.loads(body)["logs"][0]["text"]
            preview = json.loads(body)["cleanup"]
            assert preview["total"] == 7
            assert [x["path"] for x in preview["candidates"]] == ["build/jobs/"+"a"*40]
            assert json.loads(body)["history"] == []
            assert json.loads(body)["jobs"][0]["position"] == 1
            current = json.loads(body)["settings"]
            start = dict(action="start", job=key, target="reactos", selection="all")
            assert request(url, dict(password="wrong", command=start), **headers)[0] == 403
            assert request(url, dict(login, command=start), **headers)[0] == 200
            receipt, = [f for f in (tmp_path / "queue").glob("*.json") if f.stem != key]
            assert json.loads(receipt.read_text())["sha"] == "b"*40
            assert request(url, dict(login, command=dict(action="cancel", job=receipt.stem)), **headers)[0] == 200
            assert receipt.with_suffix(".cancel").is_file()
            assert current["targets"]["reactos"]["enabled"]
            assert not current["targets"]["ros-amd64"]["enabled"]
            assert current["notify"] == "off"
            changed = dict(current, workers=3, case_timeout_s=125, workspace="build/jobs-new")
            changed["targets"] = {"small": dict(current["targets"]["reactos"], memory_mb=512)}
            changed["push_target"] = "small"
            windows = json.loads(body)["catalogs"]["systems"]["win7-x86"]
            windows["modules"]["wine"] = True
            changed["targets"]["legacy"] = dict(os="win7-x86", tests=windows, enabled=False)
            changed["targets"]["small"]["tests"] = dict(current["targets"]["reactos"]["tests"],
                suites={f"demo{i}_apitest.exe":False for i in range(200)})
            edit = dict(login, settings=changed, previous=current)
            assert request(url, dict(edit, password="wrong"), **headers)[0] == 403
            assert request(url, dict(edit, settings=dict(changed, mirror="../private")), **headers)[0] == 400
            enabled_windows = dict(current["targets"]["w2k3"], enabled=True)
            invalid = dict(changed, targets=dict(changed["targets"], server=enabled_windows))
            assert request(url, dict(edit, settings=invalid), **headers)[0] == 400
            assert admin.load() == current
            assert request(url, edit, **headers)[0] == 200
            assert admin.load() == changed
            assert len(list((tmp_path / "build/jobs").iterdir())) == 7
            assert request(url, edit, **headers)[0] == 409
            admin.setup("a different private password for rotation")
            assert admin.load() == changed
            assert request(url, login, **headers)[0] == 403
        finally:
            server.shutdown()
            thread.join(timeout=3)


def test_settings_bounds(monkeypatch):
    from vmtest import admin

    monkeypatch.setenv("VMTEST_ARCH", "i386")
    monkeypatch.setenv("VMTEST_WORKERS", "4")
    cfg = admin.defaults()
    admin.validate(cfg)
    for bad in [dict(workers=True), dict(workers=0), dict(arch="amd64"), dict(cpus=2.5),
                dict(guest_timeout_s=110), dict(slow_case_timeout_s=40), dict(test_memory=1),
                dict(workspace="build/jobs/../x"), dict(mirror="-foo.git"), dict(mirror="ci/.git"),
                dict(command="echo"), dict(build_cpus="3"), dict(scratch_mib=0)]:
        with pytest.raises(ValueError):
            admin.validate(dict(cfg, **bad))


def test_target_and_build_bounds(monkeypatch):
    from vmtest import admin
    monkeypatch.setenv("VMTEST_ARCH", "i386")
    cfg = admin.defaults()
    assert cfg["push_target"] == "reactos"
    for bad in [dict(push_target="ros-amd64"), dict(push_target="missing"), dict(build_jobs=-1),
                dict(fail_limit=0), dict(retain_builds=-1), dict(notify="https://example.org/"),
                dict(targets={"reactos":dict(os="w2k3", enabled=True)}),
                dict(targets={"reactos":dict(cfg["targets"]["reactos"], enabled=1)}),
                dict(targets={"reactos":dict(cfg["targets"]["reactos"], command="run")})]:
        with pytest.raises(ValueError):
            admin.validate(dict(cfg, **bad))
    admin.validate(dict(cfg, push_target="", targets={}))


def test_snapshot_policy_is_per_native_profile():
    from vmtest import admin
    cfg = admin.defaults()
    native = cfg["targets"]["reactos"]
    assert native["snapshot_policy"] == "golden"
    assert "snapshot_policy" not in cfg["targets"]["w2k3"]
    native["snapshot_policy"] = "worker"
    assert admin.validate(cfg)["targets"]["ros-amd64"]["snapshot_policy"] == "golden"
    native["snapshot_policy"] = "unsafe"
    with pytest.raises(ValueError):
        admin.validate(cfg)
    del native["snapshot_policy"]
    assert admin.upgrade(cfg, "i386")["targets"]["reactos"]["snapshot_policy"] == "golden"


def test_reactos_module_defaults_and_legacy_profiles():
    from vmtest import admin
    cfg = admin.defaults()
    target = cfg["targets"]["reactos"]
    assert target.pop("tests")["modules"]["apps"] is True
    target["apps"] = False
    admin.validate(admin.upgrade(cfg, "i386"))
    assert target["tests"]["modules"]["apps"] is False
    assert cfg["targets"]["w2k3"]["tests"]["modules"] == {"apps":True, "wine":False, "api":False}
    amd = cfg["targets"]["ros-amd64"]
    amd["enabled"] = True
    cfg["push_target"] = "ros-amd64"
    modules = amd["tests"]["modules"]
    assert all(modules[k] for k in ("wine", "api", "kernel", "other", "apps", "lab"))
    del modules["apps"], modules["lab"]
    admin.validate(admin.upgrade(cfg, "i386"))
    assert modules["apps"] and modules["lab"]


@pytest.mark.parametrize("system", ["w2k3", "xp-sp3", "win7-x86"])
def test_windows_profile_selection_and_provisioning(system):
    from vmtest import admin, job_control

    cfg = admin.defaults()
    profile = cfg["targets"][system]
    assert not profile["enabled"]
    tests = profile["tests"]
    assert set(tests["modules"]) == {"wine", "api", "apps"}
    tests["modules"].update(wine=True, api=True)
    assert "ReactOS/Paint" not in job_control.app_suites(tests)
    tests["suites"]["kernel32_winetest.exe"] = False
    assert admin.validate(cfg)
    for name in ("kmtest.exe", "lab/kernel", "ReactOS/Paint", "custom.exe"):
        tests["suites"][name] = True
        with pytest.raises(ValueError):
            admin.validate(cfg)
        del tests["suites"][name]
    profile["enabled"] = True
    with pytest.raises(ValueError):
        admin.validate(cfg)
