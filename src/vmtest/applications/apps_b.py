"""Python ports of the N–Z application checks from ahk_tests e204194bfb3c.

Original scenarios copyright (C) 2012–2014 Edijs Kolesnikovics.
SPDX-License-Identifier: LGPL-2.1-or-later

All paths are guest paths. Network cases require local fixtures on the
isolated guest. Never use the historical endpoints or accounts.
"""
from ntpath import basename, dirname, join, splitext
from urllib.parse import urlsplit


def _close(app, title):
    app.close()
    app.gone(title)


def _copy(app, keys="^a^c"):
    app.set_clipboard("")
    app.keys(keys)
    return app.until(app.clipboard, "No text copied")


def _enter(app, text):
    app.type(text)
    assert _copy(app) == text


def _edit(app, control, text):
    app.set_text(control, text)
    assert app.text(control) == text


def _url(app, key):
    url = app.value(key)
    parts = urlsplit(url)
    if (parts.scheme not in ("http", "https") or parts.hostname != "127.0.0.1"
            or parts.username is not None or "\\" in url or not url.isprintable()):
        raise ValueError(f"{key} must use the guest's loopback HTTP fixture")
    return url


def _profile(app, folder):
    path = join(app.value("appdata"), folder)
    if not app.exists(path):
        app.mkdir(path)
    return path


def run_net_app(app):
    exe = app.media("HelloWorldNET.exe")
    assert app.exists(exe)
    app.run(f'"{exe}"')
    app.wait("Hello from .NET", ".NET apps work")
    _close(app, "Hello from .NET")
    app.until(lambda: not app.running(basename(exe)), ".NET sample did not exit")


def _replace(app, scite):
    path = app.temp("TextFile.dat")
    original = "My name is Egijs Kolesnikovics"
    app.write(path, original)
    app.launch(f'"{path}"')
    title = "TextFile.dat - SciTE" if scite else f"GridinSoft Notepad Lite - [{path}]"
    app.wait(title)
    if scite:
        app.keys("^h")
        app.wait("Replace", "Fi&nd what")
        _edit(app, "Edit1", "Egijs")
        _edit(app, "Edit2", "Edijs")
        app.click("Button8")
        app.until(lambda: app.text("Static4").strip() == "1", "Expected one replacement")
        _close(app, "Replace")
        app.wait("TextFile.dat * SciTE")
        app.keys("^s")
        app.wait(title)
        _close(app, title)
    else:
        app.keys("!sr")
        app.wait("GridinSoft Notepad - Replace")
        _edit(app, "Edit2", "Egijs")
        _edit(app, "Edit1", "Edijs")
        app.keys("!o")
        app.gone("GridinSoft Notepad - Replace")
        app.wait("Confirm replace")
        app.click("TButton1")
        app.wait(title)
        app.close()
        app.wait("*TextFile.dat - GridinSoft Notepad")
        app.click("Button1")
        app.gone(title)
    assert app.read(path).rstrip("\r\n") == original.replace("Egijs", "Edijs")


def lite_replace(app):
    _replace(app, False)


def scite_replace(app):
    _replace(app, True)


def _notepad(app, path="", content=""):
    config = _profile(app, "Notepad++")
    app.copy(app.media("Notepadpp_config.xml"), join(config, "config.xml"))
    if path:
        app.write(path, content)
    app.launch(f'"{path}"' if path else "")
    app.wait((path or "new  1") + " - Notepad++")


def _save_as(app, path):
    app.keys("^s")
    app.wait("Save As")
    _edit(app, "Edit1", path)
    app.keys("!s")
    app.gone("Save As")
    app.wait(path + " - Notepad++")
    assert app.exists(path)


def save_as_desktop(app):
    path = app.desktop("new  1.txt")
    assert not app.exists(path)
    _notepad(app)
    lines = ["Line 1", "Line two with @", "Line 3 with question mark?", "",
             "This is line 5. Line 4 was empty."]
    for index, line in enumerate(lines):
        if index:
            app.keys("{Enter}")
        if line:
            app.type(line)
    app.wait("*new  1 - Notepad++")
    _save_as(app, path)
    _close(app, path + " - Notepad++")
    assert app.read(path).splitlines() == lines


def open_document(app):
    path = app.desktop("Notepad++Test.txt")
    _notepad(app, path, "One line.\r\nLine two\r\nLine 3")
    app.keys("^a{Backspace}")
    app.type("New text.")
    app.wait("*" + path + " - Notepad++")
    app.keys("^s")
    app.until(lambda: app.title() == path + " - Notepad++", "Save did not clear dirty state")
    _close(app, path + " - Notepad++")
    assert app.read(path).splitlines() == ["New text."]


def find_dialog(app):
    path = app.temp("NotepadTestFile.ini")
    _notepad(app, path, "This text\r\nwill contain some\r\nlines. We will use\r\nit to test dialogs.")
    for keys in ("^f", "!sf"):
        app.wait(path + " - Notepad++")
        app.keys(keys)
        app.wait("Find")
        app.keys("!f^a")
        app.type("some")
        app.keys("!t")
        app.wait("Count", "1 match")
        app.keys("{Enter}")
        app.gone("Count")
        app.wait("Find")
        _close(app, "Find")


def send_input(app):
    _notepad(app)
    for chars in ("0123456789", "abcdefghijklmnopqrstuvwxyz", r"|\,.~$%&*()_[];:'@?/<>"):
        app.keys("^a")
        app.type(chars)
        app.wait("*new  1 - Notepad++")
        assert _copy(app) == chars


def new_document(app):
    path = app.temp("Notepad_New_Doc.txt")
    stem = splitext(path)[0]
    assert not app.exists(path) and not app.exists(stem)
    _notepad(app)
    _enter(app, "Extension test")
    app.keys("^s")
    app.wait("Save As", "File &name")
    assert "new  1" in app.text("Edit1")
    _edit(app, "Edit1", stem)
    app.keys("!s")
    app.gone("Save As")
    assert app.exists(path) and not app.exists(stem)
    assert app.read(path).splitlines() == ["Extension test"]


def off_by_one(app):
    url = _url(app, "address_url")
    expected = app.value("address_title")
    windows = app.value("windows")
    if windows.lower().startswith("c:\\"):
        app.write(join(windows, "ob1.ini"), "[Properties]\r\nStartPage=\r\n")
    app.launch()
    app.wait("The OffByOne Browser")
    app.keys("^w")
    app.wait("Open URL", "URL")
    _edit(app, "Edit1", url)
    app.keys("{Enter}")
    app.gone("Open URL")
    app.wait(expected)
    app.sleep(3.5)
    assert app.title() == expected
    _close(app, expected)


def debug_calc(app):
    calc = join(app.value("windows"), "System32", "calc.exe")
    app.write(join(dirname(app.exe), "ollydbg.ini"), "[Settings]\r\nCheck DLL versions=0\r\n")
    assert not app.running("calc.exe")
    app.launch(f'"{calc}"')
    app.wait("OllyDbg - calc.exe", "CPU - main thread")
    app.keys("{F9}")
    app.wait("Calculator")
    assert app.running("calc.exe")
    _close(app, "Calculator")
    app.wait("OllyDbg - calc.exe")
    _close(app, "OllyDbg - calc.exe")


def _opera(app):
    profile = _profile(app, r"Opera\Opera\profile")
    sessions = _profile(app, r"Opera\Opera\profile\sessions")
    for name in ("opera6.ini", "optrust.dat"):
        app.copy(app.media(name), join(profile, name))
    app.copy(app.media("autosave.win"), join(sessions, "autosave.win"))
    app.launch()
    app.wait("Speed Dial - Opera")


def _navigate(app, url):
    _opera(app)
    app.keys("^l")
    _enter(app, url)
    app.keys("{Enter}")


def opera_address(app):
    _navigate(app, _url(app, "address_url"))
    title = app.value("address_title")
    app.wait(title)
    app.sleep(4)
    assert app.title() == title


def _download(app, url, name):
    path = app.temp(name)
    assert not app.exists(path)
    _navigate(app, url)
    app.wait("Downloading file " + name, timeout=45)
    app.keys("{Enter}")
    app.wait("Save")
    app.keys("!n^a")
    app.type(path)
    app.keys("!s")
    app.gone("Save")
    app.wait("Blank page - Opera")
    return path


def opera_download(app):
    path = _download(app, _url(app, "download_url"), "RosDbg.msi")
    app.keys("^{Tab}")
    app.wait("Transfers - Opera", timeout=120)
    app.until(lambda: app.exists(path) and app.size(path) == 1574400, "Wrong RosDbg.msi size")


def close_download(app):
    path = _download(app, _url(app, "slow_download_url"), "50MiB.dat")
    app.until(lambda: app.exists(path) and 0 < app.size(path) < 50 * 1024**2, "No partial download")
    app.close()
    app.wait("Active")
    app.keys("{Enter}")
    app.gone("Blank page - Opera")


def opera_flash(app):
    assert app.exists(app.value("flash_plugin"))
    _navigate(app, _url(app, "flash_url"))
    title = "Beasty Bombs - Cats & Dogs Fights - Play - Opera"
    app.wait(title, timeout=30)
    app.sleep(4)
    assert app.title() == title


def speed_dial(app):
    title = app.value("speed_dial_title")
    _opera(app)
    assert app.pixel(251, 227) == 0xAAAAAA
    app.mouse(251, 227)
    app.wait("D_SPEED_DIAL_CONFIG_TITLE")
    app.keys("{Down 8}{Enter}")
    app.gone("D_SPEED_DIAL_CONFIG_TITLE")
    app.mouse(251, 227)
    app.wait(title)


def launch_widget(app):
    _navigate(app, _url(app, "widget_url"))
    app.wait("Widget Download")
    app.gone("Widget Download", timeout=20)
    app.wait("Save downloaded widget")
    app.keys("{Enter}")
    app.gone("Save downloaded widget")
    app.wait("Scientific Calculator")


def search_bar(app):
    title = app.value("search_title")
    _opera(app)
    app.keys("^e")
    _enter(app, "ReactOS")
    app.keys("{Enter}")
    app.wait(title)
    assert "ReactOS" in app.title()


def connect_irc(app):
    server = _local_host(app, "irc_host")
    _opera(app)
    app.keys("!t{Enter}")
    app.wait("Account Needed")
    app.keys("{Enter}")
    app.wait("New Account Wizard")
    app.keys("{Down 3}{Enter}")
    _enter(app, "Opera_Chat_Test")
    app.keys("{Tab}")
    _enter(app, "opera@example.invalid")
    app.keys("{Enter}")
    _enter(app, "Opera_IRC")
    app.keys("{Enter}")
    assert _copy(app, "^c") == "OperaNet, Europe"
    _enter(app, server)
    app.keys("{Enter}")
    app.gone("New Account Wizard")
    app.focus("Chat Rooms")
    app.wait("Chat Rooms")
    app.mouse(524, 117)
    app.wait("Join Chat Room")
    _enter(app, "reactos-testers")
    app.keys("{Enter}")
    app.gone("Join Chat Room")
    _close(app, "Chat Rooms")
    app.wait("reactos-testers - Opera")
    app.click("OperaWindowClass4")
    app.until(lambda: "Room topic is" in _copy(app), "Missing local IRC topic")
    app.keys("{Tab 2}")
    message = "ReactOS Opera 9.64 local fixture"
    _enter(app, message)
    app.keys("{Enter}")
    app.click("OperaWindowClass4")
    app.until(lambda: message in _copy(app), "Message absent from local chat log")


def process_properties(app):
    title = "Process Explorer - Sysinternals"
    app.launch()
    app.wait("Process Explorer License Agreement", "EULA")
    app.click("Button1")
    app.wait(title)
    app.mouse(400, 150, button="right")
    app.keys("p")
    app.wait("Properties", "Image File")
    path = app.text("Edit2")
    assert path and app.exists(path)
    _close(app, "Properties")
    app.wait(title)
    _close(app, title)


def _local_host(app, key):
    host = app.value(key)
    if host != "127.0.0.1":
        raise ValueError(f"{key} must point to the guest loopback fixture")
    return host


def telnet(app):
    host = _local_host(app, "telnet_host")
    title = host + " - PuTTY"
    app.launch()
    app.wait("PuTTY Configuration", "Specify the destination")
    _edit(app, "Edit1", host)
    app.click("Button6")
    assert app.text("Edit2") == "23"
    app.keys("!o")
    app.gone("PuTTY Configuration")
    app.wait(title, timeout=20)
    assert app.pixel(7, 35) == 0x00FF00
    app.until(lambda: app.pixel(7, 35) == 0, "Terminal cursor did not leave the first cell")
    app.sleep(2.5)
    app.wait(title)
    app.close()
    app.wait("PuTTY Exit Confirmation", "Are you sure")
    app.click("Button1")
    app.gone(title)


def tkinter_gui(app):
    path = app.temp("python_gui_app.py")
    pythonw = join(dirname(app.exe), "pythonw.exe")
    assert app.exists(pythonw)
    app.write(path, "import tkinter as tk\nroot = tk.Tk()\nroot.title('Python GUI App')\n"
              "root.minsize(220, 50)\ntk.Label(root, text='Ready').grid()\nroot.mainloop()\n")
    app.run(f'"{pythonw}" "{path}"')
    app.wait("Python GUI App")
    app.sleep(1)
    assert app.rect()[2] == 228
    _close(app, "Python GUI App")
    app.until(lambda: not app.running("pythonw.exe"), "Python did not exit")


def gcc_compile(app):
    source, exe, path = (app.temp(name) for name in ("C_code.c", "gcc_compile.exe", "file.txt"))
    assert not app.exists(exe) and not app.exists(path)
    expected = "Write this text to file"
    app.write(source, '#include <stdio.h>\nint main(void) {\n'
              f'FILE *f=fopen("{path.replace(chr(92), "/")}", "w+");\n'
              f'if(!f)return 1;\nfprintf(f,"{expected}\\n");\nfseek(f,0,SEEK_END);\n'
              f'fprintf(f,"{expected}\\n");\nreturn fclose(f);\n}}\n')
    shell = join(app.value("windows"), "system32", "cmd.exe")
    app.run(f'"{shell}" /t:0A /k "{app.exe}"')
    app.wait("ReactOS Build Environment 2.0")
    app.type(f'gcc "{source}" -o "{exe}"')
    app.keys("{Enter}")
    app.until(lambda: app.exists(exe) and app.size(exe) > 0, "GCC did not produce an executable", timeout=60)
    app.type(f'"{exe}"')
    app.keys("{Enter}")
    app.until(lambda: app.exists(path) and app.size(path) > 0, "Compiled program produced no file")
    assert app.read(path).splitlines() == [expected, expected]
    # Closing the shared console also stops the guest's COM2 adapter.
    app.wait("ReactOS Build Environment 2.0")
    app.type("exit")
    app.keys("{Enter}")
    app.until(lambda: not app.running("cmd.exe"), "RosBE shell did not exit")


def seamonkey_download(app):
    url = _url(app, "download_url")
    path = app.desktop("50MiB.dat")
    assert not app.exists(path)
    app.launch()
    app.wait("Welcome to SeaMonkey - SeaMonkey", timeout=20)
    app.keys("!d")
    app.type(url)
    app.keys("{Enter}")
    app.wait("Opening 50MiB.dat")
    app.keys("!s{Enter}")
    app.wait("Enter name of file to save to")
    _edit(app, "Edit1", path)
    app.click("Button2")
    app.wait("Download Manager")
    app.keys("!i")
    app.wait("100% of 50MiB.dat Saved", timeout=240)
    assert app.size(path) == 50 * 1024**2


def _video(app, title, width, height):
    app.launch(f'"{app.media("Foundry accident.mp4")}"')
    _wait_video(app, title, width, height)


def _wait_video(app, title, width, height):
    def ready():
        if not app.video_ready(title):
            return False
        _, _, w, h = app.rect()
        return w >= width and h >= height

    app.until(ready, f"{title} did not resize for the video")


def smplayer(app):
    title = "Foundry accident.mp4 - SMPlayer"
    _video(app, title, 440, 480)
    app.sleep(3.5)
    app.wait(title)
    _close(app, title)


def find_text(app):
    app.launch(f'"{app.media("Book.pdf")}"')
    app.wait("Book.pdf")
    app.click("Edit2")
    _edit(app, "Edit2", "divorced")
    app.keys("{Enter}")
    result = "SUMATRA_PDF_NOTIFICATION_WINDOW1"
    app.until(lambda: app.visible(result) and app.text(result) == "Found text at page 56",
              "Expected a match on page 56")
    _close(app, "Book.pdf")


def _mozilla_profile(app, name):
    base = _profile(app, name)
    profile = _profile(app, join(name, r"Profiles\ReactOS.default"))
    app.write(join(base, "profiles.ini"), "[General]\nStartWithLastProfile=1\n\n"
              "[Profile0]\nName=default\nIsRelative=1\nPath=Profiles/ReactOS.default\n")
    return profile


def new_event(app):
    profile = _mozilla_profile(app, r"Mozilla\Sunbird")
    app.write(join(profile, "prefs.js"), 'user_pref("app.update.enabled", false);\n'
              'user_pref("extensions.update.enabled", false);\n')
    app.launch()
    app.wait(" - Sunbird")
    calendar = app.title()
    app.keys("!fn")
    app.wait("New Event: New Event")
    app.keys("!t")
    app.type("Edijus birthday")
    event = "New Event: Edijus birthday"
    app.wait(event)
    app.keys("!l")
    app.type("Lithuania")
    app.keys("!yb!d!s{Tab}")
    app.type("10/6/2013")
    app.keys("!n!ry!m22!p")
    app.type("October 6th is Edijus birthday, don't forget to get something for him.")
    app.keys("^s^w")
    app.gone(event)
    app.wait(calendar)


def super_finder(app):
    path = app.desktop("XT_TestFile.txt")
    content = "This is Super Finder XT 1.6.3.2 test"
    app.write(path, content)
    app.launch()
    app.wait("ahk_class TLangForm")
    app.keys("{Enter}")
    app.wait("ahk_class TWizardForm")
    app.keys("!c")
    app.wait("ahk_class TMainForm")
    _edit(app, "Edit4", "XT_T*.txt")
    _edit(app, "Edit1", dirname(path))
    app.keys("!s")
    app.sleep(1.5)
    app.click("TListView1")
    app.keys("{Down}{Enter}")
    app.wait("ahk_class Notepad")
    assert app.text("Edit1") == content
    _close(app, "ahk_class Notepad")
    app.wait("ahk_class TMainForm")


def demo_partner(app):
    # The local simulator must expose a synthetic, non-routable demo session.
    _local_host(app, "teamviewer_fixture")
    partner = app.value("demo_partner_id")
    app.launch()
    app.wait("TeamViewer", "Ready to connect")
    _edit(app, "Edit1", partner)
    app.click("Button2")
    app.wait("TeamViewer Authentication", "Please enter")
    app.set_private_text("Edit1", PRIVATE_INPUTS[demo_partner])
    app.click("Button1")
    app.gone("TeamViewer Authentication")
    app.wait("- TeamViewer", "TV_CClientToolBar")
    assert app.visible("TV_REMOTEDESKTOP_CLASS1")
    _, _, width, height = app.rect()
    app.mouse(width // 2, height // 2)
    assert "Have fun with testing TeamViewer" in _copy(app)
    _close(app, "- TeamViewer")
    app.wait("TeamViewer", "The session with")
    app.close()


def send_mail(app):
    host = _local_host(app, "smtp_host")
    profile = _mozilla_profile(app, "Thunderbird")
    address = "test@example.invalid"
    # Build only the test account. The historical profile used public servers.
    app.write(join(profile, "prefs.js"), f'''user_pref("mail.account.account1.server", "server1");
user_pref("mail.account.account2.identities", "id1");
user_pref("mail.account.account2.server", "server2");
user_pref("mail.accountmanager.accounts", "account2,account1");
user_pref("mail.accountmanager.defaultaccount", "account2");
user_pref("mail.accountmanager.localfoldersserver", "server1");
user_pref("mail.identity.id1.fullName", "Test");
user_pref("mail.identity.id1.smtpServer", "smtp1");
user_pref("mail.identity.id1.useremail", "{address}");
user_pref("mail.identity.id1.valid", true);
user_pref("mail.server.server1.hostname", "Local Folders");
user_pref("mail.server.server1.type", "none");
user_pref("mail.server.server2.hostname", "{host}");
user_pref("mail.server.server2.name", "{address}");
user_pref("mail.server.server2.type", "pop3");
user_pref("mail.server.server2.userName", "test");
user_pref("mail.server.server2.login_at_startup", false);
user_pref("mail.smtp.defaultserver", "smtp1");
user_pref("mail.smtpserver.smtp1.hostname", "{host}");
user_pref("mail.smtpserver.smtp1.port", 25);
user_pref("mail.smtpserver.smtp1.auth_method", 0);
user_pref("mail.smtpservers", "smtp1");
user_pref("mail.warn_on_send_accel_key", false);
user_pref("mail.shell.checkDefaultClient", false);
''')
    inbox = f"Inbox for {address} - Thunderbird"
    app.launch()
    app.wait(inbox)
    app.keys("!mn")
    app.wait("Compose: (no subject)")
    _enter(app, address)
    app.keys("!s")
    app.type("ReactOS Thunderbird local test")
    app.keys("{Tab}")
    app.type("Thunderbird is working on ReactOS")
    app.keys("^{Enter}")
    app.gone("Compose:")
    app.wait(inbox)


def move_tanks(app):
    title = "Tile World - A Fleeting Memory"
    # Tile World looks up .\sets relative to its process working directory.
    folder = dirname(app.exe)
    if basename(app.exe).lower() != "tworld.exe" or any(c in folder for c in '"%&|<>^!\r\n'):
        raise ValueError("Expected a local Tile World installation")
    app.run(f'cmd.exe /c cd /d "{folder}" && tworld.exe')
    app.until(lambda: app.video_ready("Tile World") and app.rect()[3] >= 450, "Missing game window")
    app.keys("{Enter}")
    app.until(lambda: app.video_ready("Tile World") and app.title().startswith("Tile World - "),
              "Tile World did not open a level")
    level = app.title()
    if level != title:
        raise RuntimeError(f"Expected level {title!r}, loaded {level!r}. Check the installed level set.")
    for _ in range(6):
        app.keys("{Down}")
        app.sleep(0.2)
    app.until(lambda: app.pixel(225, 300) == 0xB3B3B3, "Tank did not leave an empty tile")
    _close(app, title)


def _commander(app):
    app.launch()
    app.wait("Total Commander", "Program &information")
    button = app.text("TPanel2").strip()
    assert button in ("1", "2", "3")
    app.keys(button)
    app.wait("Configuration", "Layout")
    app.click("TButton30")
    app.wait("Total Commander 8.0 - NOT REGISTERED")


def find_files(app):
    _commander(app)
    app.keys("!{F7}")
    app.wait("Find Files", "&Start search")
    _edit(app, "Edit3", "calc.exe")
    app.keys("!i^a")
    app.type(app.value("windows"))
    app.click("TButton16")
    app.until(lambda: app.text("TMyPanel1").strip() == "[1 files and 0 directories found]",
              "Expected one Calculator executable", timeout=20)


def ftp_connect(app):
    host = _local_host(app, "ftp_host")
    path = app.desktop("welcome.txt")
    assert not app.exists(path)
    _commander(app)
    app.keys("^f")
    app.wait("Connect to ftp server")
    app.click("TButton9")
    app.wait("FTP: connection details")
    for control, value in (("TAltEdit6", "Session_name"), ("TAltEdit5", host + ":21"),
                           ("TAltEdit4", "anonymous"), ("TAltEdit2", dirname(path))):
        _edit(app, control, value)
    app.click("TButton8")
    app.wait("Connect to ftp server")
    app.click("TButton10")
    app.wait("ftp - Session_name")
    app.click("TButton3")
    app.wait("Total Commander 8.0 - NOT REGISTERED")
    app.click("Edit1")
    _edit(app, "Edit1", "get welcome.txt")
    app.keys("{Enter}")
    app.until(lambda: app.exists(path) and app.size(path) == 1349, "FTP fixture size mismatch")


def paint(app):
    app.launch()
    app.wait("Tux Paint")
    app.mouse(369, 358)
    app.until(lambda: app.pixel(273, 516) == 0xff0000 and app.pixel(300, 100) == 0xffffff,
              "Tux Paint palette and blank canvas did not appear", timeout=30)
    # Leave the brush cursor clear of the pixel being checked.
    app.drag(290, 100, 320, 100)
    app.until(lambda: app.pixel(300, 100) == 0, "Paintbrush did not change the canvas")
    app.close()
    app.sleep(0.5)
    app.keys("{Enter}")
    app.sleep(0.5)
    app.keys("{Esc}")
    app.gone("Tux Paint")


def view_vnc(app):
    host = _local_host(app, "vnc_host")
    viewer = join(dirname(app.exe), "vncviewer.exe")
    assert app.exists(viewer)
    app.run(f'"{viewer}"')
    app.wait("UltraVNC Viewer - Win32 1.0.9.6.2", "Quick Options")
    _edit(app, "Edit1", host + "::1337")
    app.click("Button17")
    app.wait("VNC Viewer Status for " + host, "Traffic", active=False)
    app.wait("VNC Authentication", "Password")
    app.set_private_text("Edit1", PRIVATE_INPUTS[view_vnc])
    app.click("Button1")
    app.gone("VNC Authentication")
    app.gone("VNC Viewer Status for " + host)
    title = app.value("vnc_title")
    app.wait(title)
    _close(app, title)


def go_to_page(app):
    profile = _profile(app, "ATViewer")
    app.write(join(profile, "Viewer.ini"), "[Options]\r\nSingle=1\r\n")
    app.launch(f'"{app.media("Book.pdf")}"')
    app.wait("Book.pdf - Universal Viewer (slister)")
    app.click("Edit1")
    _edit(app, "Edit1", "29")
    assert _copy(app) == "29"
    before = app.screen("before-page-29")
    app.keys("{Enter}")
    app.sleep(1)
    after = app.screen("page-29")
    x, y, w, h = app.rect()
    area = (x + w // 4, y + h // 4, x + 3 * w // 4, y + 3 * h // 4)
    assert app.text("Edit1") == "29"
    assert before.crop(area).tobytes() != after.crop(area).tobytes(), "Document did not change pages"
    app.keys("!fc")
    app.wait("Universal Viewer", "File not loaded")
    _close(app, "Universal Viewer")


def vlc_086i(app):
    path = app.media("Foundry accident.mp4")
    app.launch()
    app.wait("VLC media player")
    app.keys("^o")
    app.wait("Open File", "Look")
    _edit(app, "Edit1", path)
    app.click("Button2")
    app.gone("Open File")
    _wait_video(app, "VLC media player", 440, 360)
    _close(app, "VLC media player")


def _vlc(app):
    profile = _profile(app, "vlc")
    app.write(join(profile, "vlc-qt-interface.ini"), "[General]\r\nIsFirstRun=0\r\n")
    title = "Foundry accident.mp4 - VLC media player"
    _video(app, title, 440, 360)
    # ReactOS can display the DirectX warning just after VLC resizes.
    app.sleep(1)
    app.until(lambda: app.video_ready(title), "VLC lost focus as playback started")


def vlc_video(app):
    _vlc(app)
    _close(app, "VLC media player")


def take_snapshot(app):
    folder = app.temp("vlc-snapshots")
    app.mkdir(folder)
    # Sequential names let us verify this run's new file without deleting existing pictures.
    path = join(folder, "vlcsnap-00001.png")
    assert not app.exists(path)
    profile = _profile(app, "vlc")
    app.write(join(profile, "vlcrc"), "[core]\r\nsnapshot-sequential=1\r\nsnapshot-format=png\r\n"
              f"snapshot-path={folder}\r\nsnapshot-prefix=vlcsnap-\r\n")
    _vlc(app)
    app.sleep(2)
    app.keys("{Space}")
    app.keys("!v")
    app.sleep(0.5)
    app.keys("{Down 12}{Enter}")
    app.until(lambda: app.exists(path) and app.size(path) >= 200000, "Missing or undersized VLC snapshot")


def codec_information(app):
    _vlc(app)
    app.keys("^j")
    app.wait("Media Information")
    fields = ("Stream 0", "Type: Video", "Codec: H264 - MPEG-4 AVC (part 10) (avc1)",
              "Resolution: 440x360", "Frame rate: 6", "Decoded format: Planar 4:2:0 YUV",
              "Stream 1", "Type: Audio", "Codec: MPEG AAC Audio (mp4a)", "Channels: Stereo",
              "Sample rate: 44100 Hz")
    for index, field in enumerate(fields):
        app.keys("{Down}" if index else "{Tab}")
        assert field in _copy(app, "^c"), field


def play_gnuchess(app):
    app.launch()
    app.wait("WinBoard Startup", "Play against")
    app.click("Button5")
    app.gone("WinBoard Startup")
    app.wait("WinBoard: GNUChess")
    app.sleep(1.5)
    app.mouse(40, 490)
    app.mouse(40, 425)
    app.wait("Administrator vs. GNUChess")
    _close(app, "Administrator vs. GNUChess")


def title_space(app):
    app.launch()
    app.wait("Hello, World")
    assert app.title() == "Hello, World "


def title_space_lite(app):
    exe = join(app.value("apps"), "HelloWorldSpaceLite.exe")
    assert app.exists(exe)
    app.run(f'"{exe}"')
    app.wait("Hello, World")
    assert app.title() == "Hello, World | this is a space -> "


def extract_protected(app):
    path = app.desktop("TestFile.txt")
    assert not app.exists(path)
    app.launch(f'"{app.media("PasswProtected.rar")}"')
    title = "PasswProtected.rar - WinRAR (evaluation copy)"
    app.wait(title)
    app.keys("!e")
    app.wait("Extraction path and options")
    _edit(app, "Edit1", dirname(path))
    app.click("Button16")
    app.wait("Enter password", "&Enter password")
    app.set_private_text("Edit1", PRIVATE_INPUTS[extract_protected])
    app.click("Button1")
    app.wait(title)
    _close(app, title)
    assert app.read(path).splitlines()[0] == "If you can read this, then test works."


def add_archive(app):
    path = app.temp("WinRAR_Tests")
    app.mkdir(path)
    archive = join(path, "WinRAR.rar")
    assert not app.exists(archive)
    app.copy(app.exe, join(path, "WinRAR.exe"))
    app.launch()
    app.wait("- WinRAR (evaluation copy)")
    app.click("Edit1")
    _edit(app, "Edit1", path)
    app.keys("{Enter}")
    app.wait("WinRAR_Tests - WinRAR (evaluation copy)")
    app.click("SysListView321")
    app.keys("^a!a")
    app.wait("Archive name and parameters", "Archive name")
    app.click("Button14")
    app.gone("Archive name and parameters")
    app.until(lambda: app.exists(archive) and app.size(archive) > 0, "Missing WinRAR archive")
    app.until(lambda: app.size(archive) == int(app.value("archive_size")), "Unexpected WinRAR archive size")


def drag_and_drop(app):
    name = "WinRAR_drag_and_drop.txt"
    source, archive, target = app.temp(name), app.temp("MyArchive.rar"), app.desktop(name)
    assert not app.exists(archive) and not app.exists(target)
    content = "drag_and_drop_test"
    app.write(source, content)
    app.launch(f'a -ep "{archive}" "{source}"')
    app.until(lambda: app.exists(archive) and not app.running(basename(app.exe)), "Archive did not finish")
    app.launch(f'"{archive}"')
    app.wait("MyArchive.rar - WinRAR (evaluation copy)")
    app.keys("!{Space}r")
    app.sleep(0.5)
    x, y, w, h = app.rect()
    screen = app.screen("before-drop")
    assert x + w < screen.width - 1 or y > 1, "Desktop corner is occluded"
    # drag already presses the button. A separate click opens the file in Notepad.
    app.drag(35, 181, screen.width - 1 - x, 1 - y)
    app.until(lambda: app.exists(target), "Desktop did not receive the dragged file")
    assert app.read(target).splitlines() == [content]


PRIVATE_INPUTS = {
    demo_partner: "VMTEST_TEAMVIEWER_PASSWORD",
    view_vnc: "VMTEST_VNC_PASSWORD",
    extract_protected: "VMTEST_WINRAR_PASSWORD",
}

CASES = {
    ("NET Framework/2.0.50727", "2.run_net_app"): run_net_app,
    ("Notepad Lite/3.3.1.0", "2.replace"): lite_replace,
    ("Notepad++/6.1.2", "2.SaveAsDesktop"): save_as_desktop,
    ("Notepad++/6.1.2", "3.OpenDocument"): open_document,
    ("Notepad++/6.1.2", "4.Ctrl-F.FindDialog"): find_dialog,
    ("Notepad++/6.1.2", "5.Send_Input"): send_input,
    ("Notepad++/6.1.2", "6.new_document"): new_document,
    ("Off By One Browser/3.5.d", "2.address_bar"): off_by_one,
    ("OllyDbg/1.10", "2.debug_run"): debug_calc,
    ("Opera/9.64", "2.AddressBar"): opera_address,
    ("Opera/9.64", "3.Download"): opera_download,
    ("Opera/9.64", "4.FlashPlayer"): opera_flash,
    ("Opera/9.64", "5.CloseDownload"): close_download,
    ("Opera/9.64", "6.speed_dial"): speed_dial,
    ("Opera/9.64", "7.launch_widget"): launch_widget,
    ("Opera/9.64", "8.search_bar"): search_bar,
    ("Opera/9.64", "9.connect_irc"): connect_irc,
    ("Process Explorer/15.3", "1.view_properties"): process_properties,
    ("PuTTY/0.62", "2.telnet"): telnet,
    ("Python/3.2.3", "2.tkinter_gui"): tkinter_gui,
    ("ReactOS Build Environment/2.0", "2.gcc_compile"): gcc_compile,
    ("SciTE/1.77", "2.replace"): scite_replace,
    ("SeaMonkey/1.1.17", "2.download"): seamonkey_download,
    ("SMPlayer/0.6.9", "2.play_file"): smplayer,
    ("SumatraPDF/2.1.1", "2.find_text"): find_text,
    ("Sunbird/0.9", "2.new_event"): new_event,
    ("Super Finder XT/1.6.3.2", "2.find_file"): super_finder,
    ("TeamViewer/7.0", "2.demo_partner"): demo_partner,
    ("Thunderbird/2.0.0.18", "2.SendMail"): send_mail,
    ("Tile World/1.3.0", "2.move_tanks"): move_tanks,
    ("Total Commander/8.0", "2.find_files"): find_files,
    ("Total Commander/8.0", "3.ftp_connect"): ftp_connect,
    ("TuxPaint/0.9.21c", "2.paint"): paint,
    ("UltraVNC/1.0.9.6.2", "2.view_vnc"): view_vnc,
    ("Universal Viewer/5.7.2.0", "2.GoToPage"): go_to_page,
    ("VLC Media Player/0.8.6i", "2.PlayVideo"): vlc_086i,
    ("VLC Media Player/2.0.3", "2.PlayVideo"): vlc_video,
    ("VLC Media Player/2.0.3", "3.take_snapshot"): take_snapshot,
    ("VLC Media Player/2.0.3", "4.codec_information"): codec_information,
    ("WinBoard/4.2.7", "2.play_gnuchess"): play_gnuchess,
    ("Window title space", "1.space"): title_space,
    ("Window title space", "2.space_lite"): title_space_lite,
    ("WinRAR/3.80", "2.ExtractPwdProtected"): extract_protected,
    ("WinRAR/3.80", "3.add_archive"): add_archive,
    ("WinRAR/3.80", "4.drag_and_drop"): drag_and_drop,
}
