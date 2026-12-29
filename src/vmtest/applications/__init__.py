"""Python ports of the ahk_tests desktop and installer cases.

Installer steps adapted from Edijs Kolesnikovics and the ReactOS contributors,
LGPL-2.1-or-later. The source revision and original runners are in catalog.json.
"""
import json
import ntpath
import os
from pathlib import Path
import tomllib

import pytest

from . import apps_a, apps_b
from .desktop import Application

CATALOG = json.loads(Path(__file__).with_name("catalog.json").read_text(encoding="utf8"))
SCENARIOS = {**apps_a.CASES, **apps_b.CASES}


def desktop_config():
    if config := os.getenv("VMTEST_AHK_CONFIG"):
        return tomllib.loads(Path(config).read_text(encoding="utf8"))
    return {}


def installed_settings():
    options = desktop_config().get("installed")
    if options is not None and (not isinstance(options, dict) or options.get("target") not in ("reactos", "ws2003")):
        raise ValueError("Expected installed target reactos or ws2003")
    return options


def media_manifest(image):
    return json.loads(Path(image).with_name("build.json").read_text(encoding="utf8"))


def preflight(key, label):
    image = os.getenv("VMTEST_AHK_ISO")
    if not image:
        pytest.skip("Select a private UI CD with VMTEST_AHK_ISO")
    variable = apps_b.PRIVATE_INPUTS.get(SCENARIOS.get((key, label)))
    if variable and not os.getenv(variable):
        pytest.skip(f"Missing private fixture input {variable}")
    suite = CATALOG["suites"][key].copy()
    data = desktop_config()
    overrides = data.get("suite", {}).get(key, {})
    if {"baseline", "reuse_snapshot"} & overrides.keys():
        raise ValueError("The desktop baseline is shared by the whole session")
    settings = {**data.get("desktop", {}), **overrides}
    timeout = settings.setdefault("install_timeout_s", 120)
    if type(timeout) is not int or timeout <= 0:
        raise ValueError("install_timeout_s must be a positive integer")
    path = Path(image)
    manifest = media_manifest(path)
    for name in _packages(suite, label, settings):
        if "Apps/" + name not in manifest.get("assets", {}):
            pytest.skip(f"Missing guest package Apps/{name}")
    media, inputs = INPUTS.get(SCENARIOS.get((key, label)), ([], []))
    for name in media:
        if "Media/" + name not in manifest.get("assets", {}):
            pytest.skip(f"Missing guest fixture Media/{name}")
    for name in inputs:
        if not settings.get(name):
            pytest.skip(f"Missing App setting {name}")
    return suite, settings, manifest["sha256"][path.name]


def _packages(suite, label, settings):
    if "exe" not in suite:
        return []
    if label == "2.space_lite":
        suite["exe"] = r"{apps}\HelloWorldSpaceLite.exe"
    if "package" in suite:
        suite["package"] = settings.get("package", suite["package"])
        required = suite["package"]
    else:
        required = ntpath.basename(suite["exe"])
    packages = [required]
    if label != "1.install" and "fixture_program" in settings:
        packages.append(settings["fixture_program"])
    for name in packages:
        if not name or ntpath.basename(name) != name or '"' in name:
            raise ValueError("Expected a guest package filename")
    return packages


# Media filenames and configuration keys for the offline inventory. Values stay private.
INPUTS = {
    apps_a.extract_7z: (["7Zip_TestFile.7z"], []),
    apps_a.extract_filzip: (["Filzip_TestFile.zip"], []),
    apps_a.abyss_download: ([], ["http_client"]),
    apps_a.flash_local: (["Shockwave_Flash_Object.swf"], ["flash_player"]),
    apps_a.flash_http: ([], ["flash_player", "flash_url"]),
    apps_a.reader_search: (["Book.pdf"], []),
    apps_a.reader_fullscreen: (["Book.pdf"], []),
    apps_a.checksum: (["chimpanzee.wav"], []),
    apps_a.address_bar: ([], ["address_url", "firefox_profile", "start_address"]),
    apps_a.firefox_download: ([], ["download_url", "firefox_profile"]),
    apps_a.search_bar: ([], ["firefox_profile"]),
    apps_a.fullscreen: ([], ["firefox_profile"]),
    apps_a.prefbar: ([], ["firefox_profile", "static_html_url", "static_image_url"]),
    apps_a.goto_page: (["Book.pdf"], []),
    apps_a.compile_basic: (["Hanoi2.bas"], []),
    apps_a.irfanview_open: (["BookPage29Img.jpg"], []),
    apps_a.java_gui: (["HelloWorldGui.class"], []),
    apps_a.kmeleon_open: (["index.html"], []),
    apps_a.play_video: (["Foundry accident.mp4"], []),
    apps_a.copy_word_text: (["Microsoft Word 2003 Doc.doc"], []),
    apps_a.vb6_gui: ([], ["vb6_test_app"]),
    apps_a.miranda: ([], ["irc_profile"]),
    apps_a.mirc_635: ([], ["irc_port"]),
    apps_a.mirc_725: ([], ["irc_port"]),
    apps_a.mono_gui: (["HelloWorldNET.exe"], []),
    apps_b.run_net_app: (["HelloWorldNET.exe"], []),
    apps_b.save_as_desktop: (["Notepadpp_config.xml"], []),
    apps_b.open_document: (["Notepadpp_config.xml"], []),
    apps_b.find_dialog: (["Notepadpp_config.xml"], []),
    apps_b.send_input: (["Notepadpp_config.xml"], []),
    apps_b.new_document: (["Notepadpp_config.xml"], []),
    apps_b.off_by_one: ([], ["address_title", "address_url"]),
    apps_b.opera_address: (["autosave.win", "opera6.ini", "optrust.dat"], ["address_title", "address_url"]),
    apps_b.opera_download: (["autosave.win", "opera6.ini", "optrust.dat"], ["download_url"]),
    apps_b.close_download: (["autosave.win", "opera6.ini", "optrust.dat"], ["slow_download_url"]),
    apps_b.opera_flash: (["autosave.win", "opera6.ini", "optrust.dat"], ["flash_plugin", "flash_url"]),
    apps_b.speed_dial: (["autosave.win", "opera6.ini", "optrust.dat"], ["speed_dial_title"]),
    apps_b.launch_widget: (["autosave.win", "opera6.ini", "optrust.dat"], ["widget_url"]),
    apps_b.search_bar: (["autosave.win", "opera6.ini", "optrust.dat"], ["search_title"]),
    apps_b.connect_irc: (["autosave.win", "opera6.ini", "optrust.dat"], ["irc_host"]),
    apps_b.telnet: ([], ["telnet_host"]),
    apps_b.seamonkey_download: ([], ["download_url"]),
    apps_b.smplayer: (["Foundry accident.mp4"], []),
    apps_b.find_text: (["Book.pdf"], []),
    apps_b.demo_partner: ([], ["demo_partner_id", "teamviewer_fixture"]),
    apps_b.send_mail: ([], ["smtp_host"]),
    apps_b.ftp_connect: ([], ["ftp_host"]),
    apps_b.view_vnc: ([], ["vnc_host", "vnc_title"]),
    apps_b.go_to_page: (["Book.pdf"], []),
    apps_b.vlc_086i: (["Foundry accident.mp4"], []),
    apps_b.vlc_video: (["Foundry accident.mp4"], []),
    apps_b.take_snapshot: (["Foundry accident.mp4"], []),
    apps_b.codec_information: (["Foundry accident.mp4"], []),
    apps_b.extract_protected: (["PasswProtected.rar"], []),
    apps_b.add_archive: ([], ["archive_size"]),
}


def requirements(apps, media, config, live=None):
    cases = []
    missing = set()
    generated = {"HelloWorldSpace.exe", "HelloWorldSpaceLite.exe"}
    for key, spec in CATALOG["suites"].items():
        profile = config if "exe" in spec or live is None else live
        settings = {**profile.get("desktop", {}), **profile.get("suite", {}).get(key, {})}
        for label in spec["cases"]:
            fn = SCENARIOS.get((key, label))
            packages = [p for p in _packages(spec.copy(), label, settings) if p not in generated]
            files, keys = INPUTS.get(fn, ([], []))
            variable = apps_b.PRIVATE_INPUTS.get(fn)
            absent = [p for p in packages if not (apps / p).is_file() or not (apps / p).stat().st_size]
            missing.update(absent)
            cases.append(dict(suite=key, test=label, packages=packages, missing_packages=absent,
                              missing_media=[p for p in files if not (media / p).is_file()],
                              missing_settings=[k for k in keys if not settings.get(k)],
                              missing_env=[variable] if variable and not os.getenv(variable) else []))
    return dict(missing_packages=sorted(missing), cases=cases)


def install(app, suite, package):
    """Exercise the wizard on a clean guest and verify installation independently."""
    # MSXML and VB controls also ship these DLLs with the OS. Their original
    # tests require the success page and a surviving DLL even on a clean guest.
    if not suite.get("inbox_dll"):
        assert not app.exists(app.exe), f"Installation target already exists on the baseline: {app.exe}"
    if package.lower().endswith(".msi"):
        app.run(f'msiexec.exe /i "{package}"')
    else:
        app.run(f'"{package}"')
    timeout = app.settings["install_timeout_s"]
    for title, text, *steps in suite["pages"]:
        app.wait(title, text, timeout=timeout)
        for step in steps:
            if isinstance(step, str):
                app.click(step)
                continue
            action, *args = step
            if action == "keys":
                app.keys(args[0])
            elif action == "set":
                app.set_text(args[0], args[1].format_map(app.settings))
            elif action == "optional_check":
                if app.visible(args[0]):
                    app.check(args[0], True)
            elif action in ("check", "uncheck"):
                app.check(args[0], action == "check")
            elif action == "close":
                app.close()
            elif action == "run":
                app.until(lambda: app.exists(args[0]), "Missing extracted runtime", timeout=timeout)
                app.run(args[0])
            else:
                raise ValueError(f"Unknown installer operation {action}")
    app.gone(title, text, timeout=timeout)
    if reg := suite.get("registry"):
        app.until(lambda: app.reg(*reg), f"Missing installation registry value {reg[-1]}", timeout=timeout)
    app.until(lambda: app.exists(app.exe), f"Missing installed file {app.exe}", timeout=timeout)


def exercise(guest, key, label, suite, settings):
    app = Application(guest, suite, settings)
    app.rpc("prepare")  # Installers need writable profile folders on the LiveCD.
    windows = app.env("SystemRoot")
    defaults = dict(windows=windows, apps=ntpath.join(windows, "Apps"),
                    media=ntpath.join(windows, "Media"), desktop=r"C:\Desktop",
                    programs=app.env("ProgramFiles"), temp=app.env("TEMP"),
                    appdata=app.env("APPDATA"))
    if installed_settings():
        # The adapter redirects APPDATA on the LiveCD. Installed shells and
        # applications using SHGetFolderPath still use the user's profile.
        folders = r"Software\Microsoft\Windows\CurrentVersion\Explorer\Shell Folders"
        for name in ("Desktop", "AppData"):
            path = app.reg("HKCU", folders, name)
            if path.lower().startswith("c:\\"):
                defaults[name.lower()] = path
    app.settings = {**defaults, **settings}
    app.exe = settings.get("exe", suite["exe"]).format_map(app.settings)
    app.mkdir(app.value("desktop"))
    if "package" in suite:
        package = ntpath.join(app.value("apps"), suite["package"])
        assert app.exists(package), f"CD manifest does not match {package}"
        if key == "Tile World/1.3.0":
            dest = ntpath.dirname(app.exe)
            app.mkdir(dest)
            target = ntpath.join(dest, suite["package"])
            app.copy(package, target)
            package = target
        install(app, suite, package)
    if label != "1.install":
        if program := settings.get("fixture_program"):
            helper = ntpath.join(app.value("apps"), program)
            assert app.exists(helper), f"Missing guest fixture {helper}"
            app.run(f'"{helper}"')
        if key == "WinRAR/3.80" and label == "4.drag_and_drop" and not app.running("explorer.exe"):
            app.run(f'"{windows}\\explorer.exe"')
            app.wait("ahk_class Progman", active=False)
        SCENARIOS[key, label](app)
