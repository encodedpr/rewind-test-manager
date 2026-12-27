# SPDX-License-Identifier: LGPL-2.1-or-later
# Copyright (C) 2012-2013 Edijs Kolesnikovics
# Copyright (C) 2016 Sylvain Petreolle
"""Python ports of the 7-Zip through Mono application cases in ahk_tests e204194bfb3c.

Each scenario runs after installation in its own disposable guest. HTTP and IRC
fixtures must run inside that guest. No request is made by the host.
"""
import ntpath
from urllib.parse import urlsplit
from xml.sax.saxutils import escape


def _local_url(app, key):
    value = app.value(key)
    url = urlsplit(value)
    if (url.scheme not in ("http", "https") or url.hostname != "127.0.0.1"
            or url.username is not None or "\\" in value or not value.isprintable()):
        raise ValueError(f"{key} must be a guest loopback URL")
    return value


def _open(app, title, path=None):
    app.launch(f'"{path}"' if path else "")
    app.wait(title)


def _close(app, title):
    app.close()
    app.gone(title)


def _file_dialog(app, title, path):
    app.wait(title)
    app.set_text("Edit1", path)
    app.click("Button2")
    app.gone(title)


def _copied(app, expected):
    app.set_clipboard("")
    app.keys("^a^c")
    app.until(lambda: app.clipboard().strip() == expected, "Copied text differs from expected text")


def _extract(app, archive, folder, expected):
    path = app.media(archive)
    dest = app.temp(folder)
    app.mkdir(dest)
    if archive.endswith(".7z"):
        _open(app, archive, path)
        app.keys("{F5}")
        app.wait("Copy", "Copy to")
        app.set_text("Edit1", dest)
        app.click("Button2")
        app.gone("Copy", "Copy to")
    else:
        app.launch(f'"{path}"')
        app.until(lambda: app.exists_window("Registration") or app.exists_window("Associate with Filzip")
                  or app.exists_window("Filzip - " + archive),
                  "Filzip did not open the archive")
        if app.exists_window("Registration"):
            app.wait("Registration", "Continue")
            app.keys("!c")
            app.gone("Registration")
            app.until(lambda: app.exists_window("Associate with Filzip") or app.exists_window("Filzip - " + archive),
                      "Filzip did not continue after registration")
        if app.exists_window("Associate with Filzip"):
            app.wait("Associate with Filzip")
            app.click("TButton2")
            app.gone("Associate with Filzip")
        app.wait("Filzip - " + archive)
        app.click("TArcListView1")
        app.keys("^a^!e")
        app.wait("Extract files")
        app.set_text("Edit1", dest)
        app.click("TButton3")
        app.gone("Extract files")
    output = ntpath.join(dest, "TestFile.txt")
    app.until(lambda: app.exists(output), f"{output} was not extracted")
    assert app.read(output).splitlines()[0] == expected


def extract_7z(app):
    _extract(app, "7Zip_TestFile.7z", "7-Zip", "If you can read this, then test works.")


def extract_filzip(app):
    _extract(app, "Filzip_TestFile.zip", "Filzip_Test", "Test was successfull.")


def benchmark(app):
    _open(app, "7-Zip File Manager")
    app.keys("!tb")
    app.wait("Benchmark", "Dictionary size")
    app.click("ComboBox1")
    app.keys("{Home}{Down 8}{Enter}")
    app.until(lambda: "32" in app.text("ComboBox1"), "32 MB dictionary was not selected")
    app.until(lambda: any(c.isdigit() for c in app.text("Static30")), "No benchmark result", timeout=90)


def add_archive(app):
    folder = app.temp("AHK_Test")
    app.mkdir(folder)
    app.write(ntpath.join(folder, "SampleFile.txt"), "One line.\r\nLine two\r\nLine 3")
    result = ntpath.join(folder, "SampleFile.7z")
    assert not app.exists(result)
    _open(app, folder, folder)
    app.keys("{Down}")
    if app.text("msctls_statusbar321") == "0 object(s) selected":
        app.rpc("focuscontrol", "SysListView321")
        app.keys("^a")
    app.until(lambda: app.text("msctls_statusbar321") == "1 object(s) selected",
              "7-Zip did not select the sample file")
    app.keys("!f{Right}{Enter}")
    app.wait("Add to Archive")
    app.click("Button8")
    app.until(lambda: app.exists(result) and app.size(result) > 0, "Missing 7-Zip archive")


def abiword_save(app):
    target = ntpath.join(app.value("desktop"), "AbiWordTest.txt")
    assert not app.exists(target)
    _open(app, "Untitled1 - AbiWord")
    app.type("AbiWord 2.SaveAsDesktop test by Edijus")
    app.wait("*Untitled1 - AbiWord")
    app.keys("!{F4}")
    app.wait("AbiWord", "Save changes")
    assert app.text("Static2") == "Save changes to document Untitled1 before closing?"
    app.click("Button1")
    _file_dialog(app, "Save File As", target)
    app.gone("*Untitled1 - AbiWord")
    assert app.read_prefix(target).splitlines()[0] == '<?xml version="1.0" encoding="UTF-8"?>'


def abiword_replace(app):
    path = app.temp("AbiWordTest.txt")
    app.write(path, "AbiWordTezzt\r\n")
    title = "AbiWordTest.txt - AbiWord"
    _open(app, title, path)
    app.keys("^h")
    app.wait("Replace - AbiWordTest.txt")
    for shortcut, value, field in (("!n", "zz", "Edit1"), ("!p", "s", "Edit2")):
        app.keys(shortcut)
        app.type(value)
        assert app.text(field) == value
    app.keys("!a")
    app.wait("AbiWord", "1 replacements")
    app.click("Button1")
    app.wait("*" + title)
    app.keys("^s")
    app.until(lambda: app.title() == title, "AbiWord did not clear its dirty flag")
    _close(app, title)
    assert app.read(path).splitlines()[0] == "AbiWordTest"


def abyss_download(app):
    client = app.value("http_client")
    src = ntpath.join(ntpath.dirname(app.exe), "htdocs", "pwrabyss.gif")
    dest = app.temp("pwrabyss.gif")
    assert app.size(src) == 1895 and not app.exists(dest)
    app.launch()
    app.wait("Abyss Web Server", "A configuration file was created")
    assert app.running("abyssws.exe")
    app.run(f'"{client}" -O "{dest}" http://127.0.0.1/pwrabyss.gif')
    app.until(lambda: app.exists(dest) and app.size(dest) == 1895, "Abyss returned the wrong file size")


def _frame(app, label):
    x, y, w, h = app.rect()
    # Avoid captions, menus and status bars when comparing document content.
    assert w > 64 and h > 160
    return app.screen(label).crop((x + 20, y + 90, x + w - 20, y + h - 50)).convert("RGB")


def _changed(app, before, label):
    from PIL import ImageChops
    after = _frame(app, label)
    assert after.size == before.size, "Window geometry changed during comparison"
    delta = ImageChops.difference(after, before).convert("L").histogram()
    assert sum(delta[20:]) > sum(delta) // 100, "Document area did not change"


def _flash(app, source):
    title = "Adobe Flash Player 10"
    player = app.value("flash_player")
    assert app.exists(player)
    app.run(f'"{player}"')
    app.wait(title)
    before = _frame(app, "flash-empty")
    app.keys("!fo")
    app.wait("Open", "Enter the")
    app.type(source)
    app.keys("{Enter}")
    app.gone("Open", "Enter the")
    app.wait(title)
    app.keys("^{Enter}")
    app.sleep(2)
    app.wait(title)
    _changed(app, before, "flash-playing")


def flash_local(app):
    _flash(app, app.media("Shockwave_Flash_Object.swf"))


def flash_http(app):
    _flash(app, _local_url(app, "flash_url"))


def reader_search(app):
    title = "Adobe Reader - [Book.pdf]"
    _open(app, title, app.media("Book.pdf"))
    app.keys("^+f")
    app.until(lambda: app.text("Static34") == "Where would you like to search?", "Missing Search pane")
    app.set_text("Edit10", "phone during")
    app.click("Button17")
    app.until(lambda: app.text("Static20") == "1", "Expected exactly one search match")


def reader_fullscreen(app):
    _open(app, "Adobe Reader - [Book.pdf]", app.media("Book.pdf"))
    _, old_y, old_w, old_h = app.rect()
    app.keys("^l")

    def expanded():
        x, y, w, h = app.rect()
        return x == -4 and y < old_y and w > old_w and h > old_h

    app.until(expanded, "Adobe Reader did not enter full screen")


AIDA = "AIDA32 - Enterprise System Information"


def view_license(app):
    _open(app, AIDA)
    app.keys("!ll")
    app.wait("License Agreement - AIDA32", "Registration Request")
    app.click("TListBox1")
    app.keys("{Down 15}")
    app.click("TButton2")
    app.gone("License Agreement - AIDA32")
    app.wait(AIDA)
    _close(app, AIDA)
    app.until(lambda: not app.running("aida32.bin"), "AIDA32 did not exit")
    assert not app.exists_window("aida32.bin - Application Error")


def report_all_pages(app):
    report = app.temp("report_all_pages.txt")
    assert not app.exists(report)
    _open(app, AIDA)
    app.keys("!r{Enter}")
    wizard = "Report Wizard - AIDA32"
    app.wait(wizard)
    app.click("TButton2")
    for label, key in (("All pages", "!a"), ("Plain &Text", "!t")):
        app.wait(wizard, label)
        app.keys(key)
        app.click("TButton2")
    app.wait("Report - AIDA32")
    app.until(lambda: app.visible("Internet Explorer_Server1"), "Report did not finish", timeout=90)
    app.mouse(142, 31)
    app.wait("Save Report")
    app.set_text("Edit1", report)
    app.keys("{Enter}")
    app.wait("Success", "Report saved")
    app.keys("{Enter}")
    app.gone("Success", "Report saved")
    lines = app.read_prefix(report).splitlines()
    assert len(lines) >= 8 and "Administrator" in lines[7]


def disk_benchmark(app):
    dest = app.temp("disk_benchmark.bmp")
    assert not app.exists(dest)
    _open(app, AIDA)
    app.keys("!p{Down}{Enter}")
    app.wait("Disk Benchmark - AIDA32")
    app.click("TTabControl1")
    app.keys("{Home}{Right 2}")
    assert app.enabled("TButton4")
    app.click("TButton4")
    app.until(lambda: app.enabled("TButton1"), "Disk benchmark did not start", timeout=30)
    app.keys("!s")
    app.wait("Save Screen Shot")
    app.set_text("Edit1", dest)
    app.keys("{Enter}")
    app.gone("Save Screen Shot")
    app.wait("Disk Benchmark - AIDA32")
    _, _, w, h = app.rect()
    assert app.exists(dest) and app.size(dest) >= w * h, "Missing or truncated benchmark bitmap"


def checksum(app):
    wav = app.media("chimpanzee.wav")
    app.write(ntpath.join(ntpath.dirname(app.exe), "audiograbber.ini"),
              "[MAIN]\r\nDisplayTipOfTheDay=False\r\n")
    _open(app, "Audiograbber")
    app.keys("!fc")
    app.wait("Calculate Checksum")
    app.click("TBitBtn3")
    _file_dialog(app, "Select a file for checksum calculation", wav)
    app.wait("Calculate Checksum")
    app.click("TBitBtn1")
    app.until(lambda: app.text("TEdit2") == "X2E1539D0X", "WAV checksum differs")
    _close(app, "Calculate Checksum")
    app.wait("Audiograbber")
    _close(app, "Audiograbber")


def player_walk(app):
    _open(app, "Diablo II")
    for _ in range(4):  # Two splash screens, single player, character selection.
        app.sleep(1.5)
        app.mouse(395, 205)
    app.sleep(1.5)
    app.type("DiabloPlayer")
    _copied(app, "DiabloPlayer")
    app.keys("{Enter}")
    app.until(lambda: app.rect()[2:] == (640, 480), "Game did not start", timeout=30)
    before = _frame(app, "before-walk")
    app.mouse(50, 50)
    app.sleep(1.5)
    _changed(app, before, "after-walk")
    app.keys("{Esc}{Up}{Enter}{Esc}")
    app.gone("Diablo II")
    app.until(lambda: not app.running("Diablo II.exe"), "Diablo II did not exit")


def dosbox_intro(app):
    app.launch()
    app.until(lambda: app.video_ready("DOSBox 0.") and app.title().endswith("DOSBOX"),
              "DOSBox did not reach the command prompt")
    # SDL consumes virtual keys rather than KEYEVENTF_UNICODE input.
    app.keys("intro{Enter}")
    app.wait("Program:    INTRO")
    app.keys("{Enter 3}")
    app.gone("Program:    INTRO")
    app.keys("exit{Enter}")
    app.until(lambda: not app.running("dosbox.exe"), "DOSBox did not exit")


def multi_rename(app):
    settings = ntpath.join(app.value("appdata"), "doublecmd")
    folder = ntpath.join(settings, "TestPath")
    app.mkdir(settings)
    app.mkdir(folder)
    app.write(ntpath.join(settings, "doublecmd.xml"),
              '<?xml version="1.0" encoding="utf-8"?>\r\n'
              '<doublecmd DCVersion="0.5.4 beta" ConfigVersion="1"><Tabs><Options>785</Options>'
              '<CharacterLimit>32</CharacterLimit><Position>0</Position><OpenedTabs><Left>'
              '<ActiveTab>0</ActiveTab><Tab><FileView Type="columns"><History><Entry Active="True">'
              f'<FileSource Type="FileSystem"/><Paths><Path>{escape(folder)}</Path></Paths>'
              '</Entry></History></FileView></Tab></Left></OpenedTabs></Tabs></doublecmd>')
    for n in (1, 2):
        app.write(ntpath.join(folder, f"File{n}.txt"), f"Text file {n}")
    app.launch(f'"{folder}"')
    app.wait("Double Commander")
    app.click("Window25")
    # The panel paints its path itself. Verify the selection via CF_HDROP
    # before allowing a rename on a potentially unrelated directory.
    app.guest("clear")
    app.keys("^a^c")
    expected = {f"DROP 2 {folder}\\File{n}.txt".lower() for n in (1, 2)}
    def selected():
        try:
            return app.guest("read").lower() in expected
        except RuntimeError as exc:
            # The target can still own the clipboard while copying the selection.
            if str(exc) != "read: ERROR open":
                raise
            return False

    app.until(selected, "Unexpected multi-rename selection")
    app.keys("^m")
    app.wait("MultiRename")
    app.set_text("Edit6", "Fil")
    app.set_text("Edit5", "Nam")
    app.click("Button9")
    app.keys("!c")
    app.gone("MultiRename")
    for n in (1, 2):
        assert app.read(ntpath.join(folder, f"Name{n}.txt")) == f"Text file {n}"
        assert not app.exists(ntpath.join(folder, f"File{n}.txt"))


def open_folder(app):
    path = ntpath.dirname(app.exe)
    _open(app, "{" + path + "} - Far")
    app.keys("{Down 3}{Enter}")
    app.wait("{" + ntpath.join(path, "Plugins") + "} - Far")


FIREFOX = "Mozilla Firefox"


def _firefox(app, args=""):
    # Isolated profiles supply the version-specific home page, search provider and add-on mirror.
    profile = app.value("firefox_profile")
    app.launch(f'-no-remote -profile "{profile}" {args}')
    app.wait(FIREFOX, timeout=30)
    if app.exists_window("Default Browser"):
        app.wait("Default Browser")
        app.keys("{Enter}")
        app.gone("Default Browser")
    if not args:
        app.wait("Mozilla Firefox Start Page - Mozilla Firefox", timeout=30)


def _navigate(app, url):
    app.keys("^l")
    app.type(url)
    app.keys("{Enter}")


def address_bar(app):
    url = _local_url(app, "address_url")
    _firefox(app)
    app.keys("!d")
    _copied(app, app.value("start_address"))
    _navigate(app, url)
    app.wait("DSx86 by Patrick Aalto - Mozilla Firefox")


def firefox_download(app):
    url = _local_url(app, "download_url")
    filename = "50MiB.dat"
    assert urlsplit(url).path.endswith("/" + filename)
    dest = ntpath.join(app.value("desktop"), filename)
    assert not app.exists(dest)
    _firefox(app)
    _navigate(app, url)
    app.wait("Opening " + filename)
    app.keys("!s{Enter}")
    app.gone("Opening " + filename)
    app.wait("Downloads")
    app.until(lambda: app.exists(dest) and app.size(dest) == 52428800,
              "Expected a complete 50 MiB download", timeout=120)


def search_bar(app):
    _firefox(app)
    app.keys("^k!{Down}y{Enter}^k")
    app.type("edijus")
    _copied(app, "edijus")
    app.keys("{Enter}")
    app.wait("edijus - Yahoo Search Results - Mozilla Firefox")


def fullscreen(app):
    _firefox(app)
    screen = app.screen("desktop").size
    app.keys("{F11}")
    app.until(lambda: app.rect()[2:] == screen, "Firefox did not fill the screen")
    assert FIREFOX in app.title()


def _copy_image_location(app):
    app.set_clipboard("")
    app.mouse(130, 340, "right")
    app.keys("o")
    app.sleep(1)
    app.keys("{Esc}")
    return app.clipboard()


def prefbar(app):
    url = _local_url(app, "static_html_url")
    image_url = _local_url(app, "static_image_url")
    _firefox(app)
    app.keys("^+a")
    app.wait("Add-ons Manager - Mozilla Firefox")
    app.keys("{Tab}")
    app.type("PrefBar")
    _copied(app, "PrefBar")
    app.keys("{Enter}")
    app.sleep(2)
    app.mouse(490, 213, "right")
    app.keys("{Down 3}{Enter}")
    app.wait("About PrefBar")
    app.keys("{Esc}")
    app.gone("About PrefBar")
    app.mouse(490, 213, "right")
    app.keys("{Down 2}{Enter}")
    app.sleep(2)
    _close(app, "Add-ons Manager - Mozilla Firefox")
    app.until(lambda: not app.running("firefox.exe"), "Firefox profile still locked")
    _firefox(app, f'"{url}"')
    app.wait("Static HTML - Mozilla Firefox")
    assert _copy_image_location(app) == image_url
    app.keys("^t")
    app.mouse(84, 124)
    _navigate(app, url)
    app.wait("Static HTML - Mozilla Firefox")
    app.sleep(2)
    assert image_url not in _copy_image_location(app)


def play_wav(app):
    path = ntpath.join(app.value("windows"), "Media", "ReactOS_LogOn.wav")
    assert app.exists(path)
    _open(app, "ReactOS_LogOn", path)
    app.until(lambda: app.pixel(115, 82) == 0x00E300, "Play indicator never turned green")
    app.until(lambda: app.pixel(115, 82) != 0x00E300, "Play indicator stayed green")
    _close(app, "ReactOS_LogOn")


def goto_page(app):
    title = "Book.pdf - Foxit Reader 2.1 - [Book.pdf]"
    _open(app, title, app.media("Book.pdf"))
    app.keys("^1")
    app.sleep(1)
    first = _frame(app, "book-first")
    app.keys("^g")
    app.wait("Go to  Page")
    app.set_text("Edit1", "29")
    app.click("Button1")
    app.gone("Go to  Page")
    app.wait(title)
    app.sleep(1)
    _changed(app, first, "book-29")
    app.keys("^g")
    app.wait("Go to  Page")
    assert app.text("Edit1").strip() == "29"
    app.keys("{Esc}")
    app.keys("^w")
    app.gone(title)


def compile_basic(app):
    source = app.temp("Hanoi2.bas")
    target = app.temp("Hanoi2.exe")
    assert not app.exists(target)
    app.copy(app.media("Hanoi2.bas"), source)
    # open-console.exe inherits the adapter's console and has no window of its own.
    compiler = ntpath.join(ntpath.dirname(app.exe), "fbc.exe")
    assert app.exists(compiler), f"Missing compiler {compiler}"
    app.run(f'"{compiler}" "{source}" -x "{target}"')
    app.until(lambda: not app.running("fbc.exe") and app.exists(target) and app.size(target) > 0,
              "FreeBASIC produced no program")
    app.run(f'"{target}"')
    app.wait("Hanoi2 by Mysoft")
    # AHK sampled BGR, whereas the guest protocol returns RGB.
    app.until(lambda: app.pixel(347, 343) == 0x102040, "Hanoi2 did not draw its background")


def irfanview_open(app):
    path = app.media("BookPage29Img.jpg")
    _open(app, "IrfanView")
    app.wait("IrfanView", "No file loaded")
    app.keys("^o")
    _file_dialog(app, "Open", path)
    app.wait("BookPage29Img.jpg - IrfanView")
    app.keys("^r")
    app.wait("Resize/Resample image")
    assert any(ch.isdigit() for ch in app.text()), "Missing image dimensions"
    app.keys("{Esc}")
    app.wait("BookPage29Img.jpg - IrfanView")
    _close(app, "BookPage29Img.jpg - IrfanView")


def java_gui(app):
    directory = ntpath.dirname(app.media("HelloWorldGui.class"))
    app.launch(f'-cp "{directory}" HelloWorldGui')
    app.wait("Java GUI app works")
    _close(app, "Java GUI app works")
    app.until(lambda: not app.running(ntpath.basename(app.exe)), "Java application did not exit")


def stop_jqs(app):
    assert app.running("jqs.exe"), "Java Quick Starter was not running before the stop request"
    app.run("sc.exe stop JavaQuickStarterService")
    app.until(lambda: not app.running("jqs.exe"), "Java Quick Starter did not stop", timeout=30)


def kmeleon_open(app):
    path = app.media("index.html")
    profile = ntpath.join(app.value("appdata"), "K-Meleon")
    app.mkdir(profile)
    app.mkdir(ntpath.join(profile, "ReactOS.default"))
    app.write(ntpath.join(profile, "profiles.ini"),
              "[General]\r\nStartWithLastProfile=1\r\n[Profile0]\r\n"
              "Name=default\r\nDefault=1\r\nIsRelative=1\r\nPath=ReactOS.default\r\n")
    app.write(ntpath.join(profile, "ReactOS.default", "prefs.js"),
              'user_pref("kmeleon.plugins.update.load", false);\r\n')
    _open(app, "K-Meleon 1.5.2 (K-Meleon)")
    before = _frame(app, "kmeleon-start")
    app.keys("!fo")
    _file_dialog(app, "Open", path)
    app.wait("ReactOS HTML test (K-Meleon)")
    app.sleep(1)
    _changed(app, before, "kmeleon-document")


def breakout(app):
    _open(app, "LBreakout2")
    assert app.rect()[3] >= 450
    app.mouse(189, 301)
    app.sleep(1)
    app.mouse(188, 300)
    app.until(lambda: app.pixel(12, 300) == 0xB5B6B5, "No live game panel")
    app.until(lambda: app.pixel(323, 457) == 0x315131, "Ball missing before serve")
    app.mouse(323, 457)
    app.until(lambda: app.pixel(323, 457) != 0x315131, "Ball did not move after serve")
    _close(app, "LBreakout2")


def writer_replace(app):
    path = app.temp("LibreOffice_Writer_test.txt")
    title = "LibreOffice_Writer_test.txt - LibreOffice Writer"
    app.write(path, "Hello. My name is Earl")
    _open(app, "LibreOffice")
    app.keys("!fo")
    _file_dialog(app, "Open", path)
    app.wait(title)
    app.keys("^h")
    app.wait("Find & Replace")
    app.keys("!s")
    app.type("Earl")
    _copied(app, "Earl")
    app.keys("!p")
    app.type("Edijs")
    app.keys("!l")
    app.wait("LibreOffice 3.6")
    _close(app, "LibreOffice 3.6")
    app.wait("Find & Replace")
    _close(app, "Find & Replace")
    app.wait(title)
    expected = "Hello. My name is Edijs"
    _copied(app, expected)
    app.close()
    app.wait("LibreOffice 3.6")
    app.keys("!s")
    app.wait("Confirm File Format")
    app.keys("!u")
    app.gone("Confirm File Format")
    app.gone(title)
    assert app.read(path).splitlines()[0] == expected


def play_video(app):
    title = "Foundry accident.mp4"
    app.launch(f'"{app.media(title)}"')
    app.until(lambda: app.exists_window("Media Player Classic", "Do you want to check periodically")
              or app.exists_window(title), "Media Player Classic startup timed out")
    if app.exists_window("Media Player Classic", "Do you want to check periodically"):
        app.wait("Media Player Classic", "Do you want to check periodically")
        app.click("Button2")
    app.wait(title)
    app.until(lambda: app.text("Static2") == "00:04 / 00:46", "Playback position or duration is wrong")
    _, _, width, height = app.rect()
    assert width > 439 and height > 359
    _close(app, title)


def copy_word_text(app):
    doc = app.media("Microsoft Word 2003 Doc.doc")
    _open(app, "Microsoft Word Viewer", doc)
    assert "Microsoft Word 2003 Doc" in app.title()
    for context in (False, True):
        app.set_clipboard("")
        if context:
            app.mouse(70, 100, "right")
            app.keys("c")
        else:
            app.keys("^a^c")
        app.until(lambda: "Hello from Word document." in app.clipboard(), "Word did not copy selected text")
    _close(app, "Microsoft Word Viewer")


def vb6_gui(app):
    runtime = ntpath.join(app.value("windows"), "System32", "MSVBVM60.DLL")
    assert app.exists(runtime)
    exe = app.value("vb6_test_app")
    assert app.exists(exe)
    app.run(f'"{exe}"')
    app.wait("VB6 Hello World", "this is simple")
    _close(app, "VB6 Hello World")


def _choose(app, value):
    app.click("ComboBox1")
    app.type(value)
    app.keys("{Enter}")
    assert value in app.text("ComboBox1")


def miranda(app):
    # The offline profile provides an IRC server entry pointing to the guest's loopback listener.
    server = app.value("irc_profile")
    _open(app, "Miranda IM Profile Manager")
    app.type("TestProfile")
    assert app.text("Edit1") == "TestProfile"
    app.keys("!c")
    app.wait("Accounts", "Configure")
    app.keys("!a")
    app.wait("Create new account", "Enter")
    app.type("IRCTest")
    assert app.text("Edit1") == "IRCTest"
    _choose(app, "IRC")
    app.keys("{Enter}")
    app.wait("Accounts", "Configure")
    app.click("ListBox1")
    _choose(app, server)
    app.set_text("Edit5", "MirandaIMTest")
    app.set_text("Edit7", "test@localhost")
    app.keys("{Enter}")
    app.focus("Miranda IM")
    app.wait("Miranda IM")
    app.keys("{Alt}{Down}{Right}{Enter}")
    app.wait("Quick connect", "Please")
    _choose(app, server)
    app.keys("{Enter}")
    app.wait("Miranda IM")
    app.keys("{Alt}{Down}{Right}{Down}{Enter}")
    app.wait("Question", "Join channel")
    app.type("reactos-testers")
    assert app.text("Edit1") == "reactos-testers"
    app.keys("{Enter}")
    app.wait("#reactos-testers: Chat Room")
    message = "Miranda IM guest loopback check"
    app.type(message)
    app.keys("{Enter}")
    app.until(lambda: message in app.text("RichEdit20W2"), "No message in local IRC transcript")


def _mirc(app, version):
    port = int(app.value("irc_port"))
    assert 0 < port <= 65535
    profile = ntpath.join(app.value("appdata"), "mIRC")
    app.mkdir(profile)
    app.write(ntpath.join(profile, "mirc.ini"),
              "[Update]\r\nCheck=0\r\n[mirc]\r\nuser=ReactOS\r\nemail=test@localhost\r\n"
              "nick=mIRC_Test\r\nanick=ROS_mIRC\r\n"
              f"host=LocalSERVER:127.0.0.1:{port}\r\n[chanfolder]\r\n"
              "n0=#reactos-testers,,,,1\r\n[wizard]\r\nwarning=2\r\n")
    _open(app, "About mIRC")
    if version == "6.35":
        app.click("Button3")
    else:
        app.keys("{Tab}{Enter}")
    app.wait("mIRC Options", "Category")
    if version == "6.35":
        app.click("Button6")
    else:
        app.keys("!c")
    app.gone("mIRC Options")
    app.wait("mIRC")
    app.until(lambda: app.visible("Static2"), "No local IRC channel", timeout=30)
    field = "RichEdit20A1" if version == "6.35" else "RichEdit20W1"
    message = f"mIRC {version} guest loopback check"
    app.set_text(field, message)
    assert app.text(field) == message
    app.keys("{Enter}")
    app.close()
    app.wait("Confirm Exit", "Are you sure")
    if version == "6.35":
        app.click("Button1")
    else:
        app.keys("!y")
    app.gone("mIRC")


def mirc_635(app):
    _mirc(app, "6.35")


def mirc_725(app):
    _mirc(app, "7.25")


def mono_gui(app):
    app.launch(f'"{app.media("HelloWorldNET.exe")}"')
    app.wait("Hello from .NET", ".NET apps work")
    assert app.running("mono.exe")
    _close(app, "Hello from .NET")
    app.until(lambda: not app.running("mono.exe"), "Mono did not release the .NET sample")


def _compile(app, code, options=""):
    source = app.temp("hello.cs")
    target = app.temp("hello.exe")
    compiler = ntpath.join(ntpath.dirname(app.exe), "mcs.bat")
    assert app.exists(compiler) and not app.exists(target)
    app.write(source, code)
    app.run(f'cmd.exe /c call "{compiler}" {options} -out:"{target}" "{source}"')
    app.until(lambda: app.exists(target) and app.size(target) > 0, "mcs produced no executable", timeout=30)
    return target


def compile_winforms(app):
    program = _compile(app, 'using System.Windows.Forms; class HelloWorld : Form {'
                       ' static void Main() { Application.Run(new HelloWorld()); }'
                       ' HelloWorld() { Text = "Hello Mono World"; var label = new Label();'
                       ' label.Text = "This is Mono"; Controls.Add(label); } }', "-pkg:dotnet")
    app.launch(f'"{program}"')
    app.wait("Hello Mono World", "This is Mono")
    _close(app, "Hello Mono World")
    app.until(lambda: not app.running("mono.exe"), "WinForms application did not exit")


def compile_console(app):
    program = _compile(app, 'class X { static void Main() { System.Console.Write("4.compile_console"); } }')
    output = app.temp("hello.out")
    assert not app.exists(output)
    app.run(f'cmd.exe /c ""{app.exe}" "{program}" > "{output}""')
    app.until(lambda: app.exists(output) and app.size(output) > 0, "No console output")
    assert app.read(output).strip() == "4.compile_console"


CASES = {
    ("7-Zip/4.65", "2.ExtractArchive"): extract_7z,
    ("7-Zip/4.65", "3.Benchmark"): benchmark,
    ("7-Zip/9.20", "2.AddArchive"): add_archive,
    ("Abiword/2.6.4", "2.SaveAsDesktop"): abiword_save,
    ("Abiword/2.9.2", "2.load_document"): abiword_replace,
    ("Abyss Web Server X1/2.7", "2.download"): abyss_download,
    ("Adobe Flash Player/10.3.183.25", "2.SA_LoadLocalFlash"): flash_local,
    ("Adobe Flash Player/10.3.183.25", "3.SA_LoadOnlineFlash"): flash_http,
    ("Adobe Reader/7.1.0", "2.SearchCurrentDoc"): reader_search,
    ("Adobe Reader/7.1.0", "3.view_fulscreen"): reader_fullscreen,
    ("Aida32/3.94.2", "2.ViewLicense"): view_license,
    ("Aida32/3.94.2", "3.report_all_pages"): report_all_pages,
    ("Aida32/3.94.2", "4.disk_benchmark"): disk_benchmark,
    ("Audio Grabber/1.83 SE", "2.calculate_checksum"): checksum,
    ("Diablo II/1.4", "2.player_walk"): player_walk,
    ("DOSBox/0.72", "2.intro"): dosbox_intro,
    ("DOSBox/0.74", "2.intro"): dosbox_intro,
    ("Double Commander/0.5.4", "2.multi_rename"): multi_rename,
    ("FAR Manager/1.70.2087", "2.open_folder"): open_folder,
    ("Filzip/3.0.6", "2.ExtractArchive"): extract_filzip,
    ("Firefox/12.0", "2.address_bar"): address_bar,
    ("Firefox/12.0", "3.download"): firefox_download,
    ("Firefox/12.0", "4.search_bar"): search_bar,
    ("Firefox/12.0", "5.fullscreen"): fullscreen,
    ("Firefox/12.0", "6.prefbar_addon"): prefbar,
    ("Firefox/2.0.0.20", "2.address_bar"): address_bar,
    ("Firefox/2.0.0.20", "3.download"): firefox_download,
    ("Firefox/2.0.0.20", "4.search_bar"): search_bar,
    ("Firefox/3.0.11", "2.address_bar"): address_bar,
    ("Firefox/3.0.11", "3.download"): firefox_download,
    ("Firefox/3.0.11", "4.search_bar"): search_bar,
    ("Fox Audio Player/0.9.1", "2.play_wav"): play_wav,
    ("Foxit Reader/2.1.2023", "2.GoToPage"): goto_page,
    ("FreeBASIC/0.24.0", "2.compile_code"): compile_basic,
    ("IrfanView/4.23", "2.OpenDocument"): irfanview_open,
    ("Java/6.25", "2.run_java_gui_app"): java_gui,
    ("Java/6.25", "3.stop_jqs"): stop_jqs,
    ("K-Meleon/1.5.2", "2.OpenDocument"): kmeleon_open,
    ("LBreakout2/2.4.1", "2.local_game"): breakout,
    ("LibreOffice/3.6.2", "2.writer_replace"): writer_replace,
    ("Media Player Classic - Home Cinema/1.6.3.5626", "2.play_video"): play_video,
    ("Microsoft Office/Word Viewer 2003", "2.copy_text"): copy_word_text,
    ("Microsoft Visual Basic/Runtime 6.0", "2.run_vb6_app"): vb6_gui,
    ("Miranda IM/0.10.0", "2.irc_chat_test"): miranda,
    ("mIRC/6.35", "2.ChatTest"): mirc_635,
    ("mIRC/7.25", "2.ChatTest"): mirc_725,
    ("Mono .net Development Framework/2.11.2", "2.run_net_app"): mono_gui,
    ("Mono .net Development Framework/2.11.2", "3.compile_winforms"): compile_winforms,
    ("Mono .net Development Framework/2.11.2", "4.compile_console"): compile_console,
}
