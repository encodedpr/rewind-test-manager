/* Win32 primitives for Python-controlled tests on the tagged, disposable UI CD.
 * Each application request is one verb and up to four UTF-8 hex fields. "-" is empty.
 * COM2 is a byte stream: reject malformed requests before dispatching any input. */
#define WIN32_LEAN_AND_MEAN
#include "ui.h"
#include <tlhelp32.h>
#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <wchar.h>

static WCHAR result[32766];
static char bytes[32766];
#define COUNT(a) (sizeof(a) / sizeof((a)[0]))

static int digit(char c)
{
    if (c >= '0' && c <= '9') return c - '0';
    if (c >= 'a' && c <= 'f') return c - 'a' + 10;
    if (c >= 'A' && c <= 'F') return c - 'A' + 10;
    return -1;
}

static int decode(char *token, WCHAR *out, int room)
{
    if (!strcmp(token, "-")) {
        if (room <= 0) return 0;
        *out = 0;
        return 1;
    }
    if (!*token || room <= 0) return 0;
    int n = 0;
    for (char *p = token; *p; p += 2) {
        int hi = digit(p[0]), lo = digit(p[1]);
        if (hi < 0 || lo < 0 || !(hi | lo)) return 0;
        token[n++] = (char)((hi << 4) | lo);
    }
    token[n] = 0;
    return MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, token, -1, out, room);
}

static BOOL encode(char *reply, size_t room)
{
    static const char hex[] = "0123456789abcdef";
    int written = WideCharToMultiByte(CP_UTF8, 0, result, -1, bytes, sizeof(bytes), NULL, NULL);
    if (!written || 2 * (size_t)(written - 1) + 4 > room) return FALSE;
    if (written == 1) {
        strcpy(reply, "OK -");
        return TRUE;
    }
    strcpy(reply, "OK ");
    char *p = reply + 3;
    for (int i = 0; i < written - 1; ++i) {
        unsigned char c = bytes[i];
        *p++ = hex[c >> 4];
        *p++ = hex[c & 15];
    }
    *p = 0;
    return TRUE;
}

BOOL number(const WCHAR *s, int min, int max, int *out)
{
    WCHAR *end;
    errno = 0;
    long value = wcstol(s, &end, 10);
    if (errno || end == s || *end || value < min || value > max) return FALSE;
    *out = value;
    return TRUE;
}

static BOOL boolean(BOOL value)
{
    wcscpy(result, value ? L"1" : L"0");
    return TRUE;
}

static BOOL directory(const WCHAR *path)
{
    if (CreateDirectoryW(path, NULL)) return TRUE;
    DWORD attr = GetFileAttributesW(path);
    return attr != INVALID_FILE_ATTRIBUTES && (attr & FILE_ATTRIBUTE_DIRECTORY);
}

static BOOL live_folders(void)
{
    /* On the LiveCD some installers use the shell's read-only X: default
       even when their ProgramFiles environment variable points to C:. */
    WCHAR path[MAX_PATH];
    UINT n = GetWindowsDirectoryW(path, COUNT(path));
    if (n < 3 || n >= COUNT(path)) return FALSE;
    path[3] = 0;
    if (GetDriveTypeW(path) != DRIVE_CDROM) return TRUE;
    static const WCHAR dest[] = L"C:\\Program Files";
    HKEY key;
    if (RegOpenKeyExW(HKEY_LOCAL_MACHINE, L"Software\\Microsoft\\Windows\\CurrentVersion",
                      0, KEY_SET_VALUE, &key) != ERROR_SUCCESS) return FALSE;
    LONG status = RegSetValueExW(key, L"ProgramFilesDir", 0, REG_SZ, (const BYTE *)dest, sizeof(dest));
    RegCloseKey(key);
    /* livecd.inf expands %SystemDrive% for both users' shortcut folders. */
    return status == ERROR_SUCCESS &&
           directory(L"C:\\Users") && directory(L"C:\\Users\\Default") &&
           directory(L"C:\\Users\\Default\\Desktop") && directory(L"C:\\Users\\Public") &&
           directory(L"C:\\Users\\Public\\Desktop") &&
           SetEnvironmentVariableW(L"SystemDrive", L"C:") &&
           SetEnvironmentVariableW(L"USERPROFILE", L"C:\\Users\\Default") &&
           SetEnvironmentVariableW(L"ALLUSERSPROFILE", L"C:\\Users\\Public");
}

static BOOL prepare(void)
{
    static BOOL ready;
    if (!ready)
        ready = directory(L"C:\\Temp") && directory(L"C:\\Program Files") &&
                directory(L"C:\\AppData") && live_folders() &&
                SetEnvironmentVariableW(L"APPDATA", L"C:\\AppData") &&
                SetEnvironmentVariableW(L"LOCALAPPDATA", L"C:\\AppData") &&
                SetEnvironmentVariableW(L"TEMP", L"C:\\Temp") &&
                SetEnvironmentVariableW(L"TMP", L"C:\\Temp") &&
                SetEnvironmentVariableW(L"ProgramFiles", L"C:\\Program Files");
    return ready;
}

static BOOL local_path(const WCHAR *path, BOOL writable)
{
    return ((path[0] >= L'A' && path[0] <= L'Z') || (path[0] >= L'a' && path[0] <= L'z')) &&
           path[1] == L':' && path[2] == L'\\' && !wcschr(path + 2, L':') &&
           (!writable || path[0] == L'c' || path[0] == L'C');
}

static BOOL launch(WCHAR *command)
{
    STARTUPINFOW si = {0};
    PROCESS_INFORMATION pi;
    si.cb = sizeof(si);
    const WCHAR *path = *command == L'"' ? command + 1 : command;
    if (!*path || *path == L'\\' || *path == L'/') return FALSE;
    if (!CreateProcessW(NULL, command, NULL, NULL, FALSE, 0, NULL, L"C:\\", &si, &pi))
        return FALSE;
    CloseHandle(pi.hThread);
    CloseHandle(pi.hProcess);
    swprintf(result, COUNT(result), L"%lu", pi.dwProcessId);
    return TRUE;
}

static BOOL running(const WCHAR *name)
{
    HANDLE snap = CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0);
    if (snap == INVALID_HANDLE_VALUE) return FALSE;
    PROCESSENTRY32W entry = {0};
    entry.dwSize = sizeof(entry);
    BOOL found = FALSE;
    for (BOOL more = Process32FirstW(snap, &entry); more; more = Process32NextW(snap, &entry)) {
        if (!_wcsicmp(name, entry.szExeFile)) {
            found = TRUE;
            break;
        }
    }
    DWORD status = GetLastError();
    CloseHandle(snap);
    return (found || status == ERROR_NO_MORE_FILES) && boolean(found);
}

static BOOL transfer(const WCHAR *path, const WCHAR *content, DWORD mode, BOOL prefix)
{
    BOOL write = content != NULL;
    if (!local_path(path, write)) return FALSE;
    DWORD n = 0, length = 0;
    if (write && *content) {
        length = WideCharToMultiByte(CP_UTF8, 0, content, -1, bytes, sizeof(bytes), NULL, NULL);
        if (!length) return FALSE;
        --length;
    }
    HANDLE file = CreateFileW(path, write ? GENERIC_WRITE : GENERIC_READ, FILE_SHARE_READ,
                              NULL, mode, FILE_ATTRIBUTE_NORMAL, NULL);
    if (file == INVALID_HANDLE_VALUE) return FALSE;
    BOOL ok = GetFileType(file) == FILE_TYPE_DISK;
    if (write) {
        ok = ok && WriteFile(file, bytes, length, &n, NULL) && n == length;
    } else {
        ok = ok && ReadFile(file, bytes, prefix ? 8192 : sizeof(bytes), &n, NULL) && n < sizeof(bytes);
        if (ok && n >= 2 && !memcmp(bytes, "\xff\xfe", 2)) {
            ok = !(n & 1);
            memcpy(result, bytes + 2, n - 2);
            result[n / 2 - 1] = 0;
            ok = ok && wcslen(result) == n / 2 - 1;
        } else if (ok && n) {
            bytes[n] = 0;
            const char *data = bytes + (n >= 3 && !memcmp(bytes, "\xef\xbb\xbf", 3) ? 3 : 0);
            ok = !memchr(bytes, 0, n) &&
                 (MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, data, -1, result, COUNT(result)) ||
                  MultiByteToWideChar(CP_ACP, 0, data, -1, result, COUNT(result)));
        }
    }
    return CloseHandle(file) && ok;
}

static BOOL registry(const WCHAR *hive, const WCHAR *path, const WCHAR *name)
{
    HKEY base;
    if (!_wcsicmp(hive, L"HKLM") || !_wcsicmp(hive, L"HKEY_LOCAL_MACHINE")) base = HKEY_LOCAL_MACHINE;
    else if (!_wcsicmp(hive, L"HKCU") || !_wcsicmp(hive, L"HKEY_CURRENT_USER")) base = HKEY_CURRENT_USER;
    else if (!_wcsicmp(hive, L"HKCR") || !_wcsicmp(hive, L"HKEY_CLASSES_ROOT")) base = HKEY_CLASSES_ROOT;
    else if (!_wcsicmp(hive, L"HKU") || !_wcsicmp(hive, L"HKEY_USERS")) base = HKEY_USERS;
    else return FALSE;
    HKEY key;
    LONG status = RegOpenKeyExW(base, path, 0, KEY_QUERY_VALUE, &key);
    if (status == ERROR_FILE_NOT_FOUND || status == ERROR_PATH_NOT_FOUND) return TRUE;
    if (status != ERROR_SUCCESS) return FALSE;
    DWORD type, size = sizeof(result) - sizeof(WCHAR);
    status = RegQueryValueExW(key, name, NULL, &type, (BYTE *)result, &size);
    RegCloseKey(key);
    if (status == ERROR_FILE_NOT_FOUND) {
        result[0] = 0;
        return TRUE;
    }
    if (status != ERROR_SUCCESS) return FALSE;
    if (type == REG_DWORD && size == sizeof(DWORD)) {
        DWORD value;
        memcpy(&value, result, sizeof(value));
        swprintf(result, COUNT(result), L"%lu", value);
        return TRUE;
    }
    if ((type != REG_SZ && type != REG_EXPAND_SZ) || size % sizeof(WCHAR)) return FALSE;
    result[size / sizeof(WCHAR)] = 0;
    return TRUE;
}

/* Match the visible windows and ClassNN controls used by the original tests. */
static BOOL contains(const WCHAR *value, const WCHAR *needle)
{
    if (!*needle) return TRUE;
    size_t n = wcslen(needle);
    for (; *value; ++value)
        if (!_wcsnicmp(value, needle, n)) return TRUE;
    return FALSE;
}

static BOOL get_text(HWND wnd, WCHAR *text, size_t n)
{
    DWORD_PTR length, count;
    if (n < 2 || !SendMessageTimeoutW(wnd, WM_GETTEXTLENGTH, 0, 0,
                                      SMTO_ABORTIFHUNG, 1000, &length) || length >= n - 1)
        return FALSE;
    *text = 0;
    if (!length) return TRUE;
    return SendMessageTimeoutW(wnd, WM_GETTEXT, length + 1, (LPARAM)text, SMTO_ABORTIFHUNG,
                               1000, &count) && count && count <= length && wcslen(text) == count;
}

typedef struct {
    const WCHAR *name;
    HWND control;
    int index;
    BOOL failed;
    size_t used;
} Children;

static BOOL CALLBACK child(HWND wnd, LPARAM param)
{
    Children *c = (Children *)param;
    if (!c->name) {
        if (!IsWindowVisible(wnd)) return TRUE;
        if (!get_text(wnd, result + c->used, COUNT(result) - c->used)) {
            c->failed = TRUE;
            return FALSE;
        }
        if (result[c->used]) {
            c->used += wcslen(result + c->used);
            result[c->used++] = L'\n';
            result[c->used] = 0;
        }
    } else {
        WCHAR title[512], cls[256];
        int len = GetClassNameW(wnd, cls, COUNT(cls));
        BOOL match = FALSE;
        if (len && !_wcsnicmp(cls, c->name, len)) {
            int nth;
            if (number(c->name + len, 1, 65535, &nth)) match = ++c->index == nth;
        }
        if (!match && get_text(wnd, title, COUNT(title))) match = !_wcsicmp(title, c->name);
        if (match) {
            c->control = wnd;
            return FALSE;
        }
    }
    return TRUE;
}

static BOOL window_text(HWND wnd)
{
    if (!get_text(wnd, result, COUNT(result))) return FALSE;
    Children children = {0};
    children.used = wcslen(result);
    if (children.used) {
        result[children.used++] = L'\n';
        result[children.used] = 0;
    }
    EnumChildWindows(wnd, child, (LPARAM)&children);
    if (children.failed) return FALSE;
    if (children.used) result[children.used - 1] = 0;
    return TRUE;
}

typedef struct { const WCHAR *needle; BOOL found; } TextSearch;

static BOOL CALLBACK find_text(HWND control, LPARAM param)
{
    /* A large RichEdit license must not hide an independent wizard heading. */
    TextSearch *search = (TextSearch *)param;
    if (IsWindowVisible(control) && get_text(control, result, COUNT(result)) &&
        contains(result, search->needle)) {
        search->found = TRUE;
        return FALSE;
    }
    return TRUE;
}

static BOOL matches(HWND wnd, const WCHAR *title, const WCHAR *text)
{
    if (!wnd || !IsWindowVisible(wnd)) return FALSE;
    WCHAR value[1024];
    if (!_wcsnicmp(title, L"ahk_class ", 10)) {
        if (!GetClassNameW(wnd, value, COUNT(value)) || _wcsicmp(value, title + 10)) return FALSE;
    } else if (*title) {
        if (!GetWindowTextW(wnd, value, COUNT(value)) || !contains(value, title)) return FALSE;
    }
    if (!*text || (GetWindowTextW(wnd, value, COUNT(value)) && contains(value, text))) return TRUE;
    TextSearch search = {text, FALSE};
    EnumChildWindows(wnd, find_text, (LPARAM)&search);
    return search.found;
}

BOOL activate(HWND wnd)
{
    if (IsIconic(wnd)) ShowWindow(wnd, SW_RESTORE);
    if (GetForegroundWindow() == wnd || SetForegroundWindow(wnd)) return TRUE;
    DWORD self = GetCurrentThreadId(), other = GetWindowThreadProcessId(wnd, NULL);
    if (!other || !AttachThreadInput(self, other, TRUE)) return FALSE;
    BOOL ok = SetForegroundWindow(wnd);
    AttachThreadInput(self, other, FALSE);
    return ok;
}

static BOOL control(HWND wnd, const char *op, const WCHAR *name, const WCHAR *text)
{
    if (!*name && !strcmp(op, "text")) return window_text(wnd);
    Children children = {.name = name};
    EnumChildWindows(wnd, child, (LPARAM)&children);
    HWND ctrl = children.control;
    if (!strcmp(op, "enabled")) return boolean(ctrl && IsWindowEnabled(ctrl));
    if (!strcmp(op, "visible")) return boolean(ctrl && IsWindowVisible(ctrl));
    if (!ctrl) return FALSE;
    if (!strcmp(op, "text")) return get_text(ctrl, result, COUNT(result));
    DWORD_PTR status;
    if (!strcmp(op, "checked")) {
        return SendMessageTimeoutW(ctrl, BM_GETCHECK, 0, 0, SMTO_ABORTIFHUNG, 1000, &status) &&
               boolean(status == BST_CHECKED);
    }
    if (!IsWindowEnabled(ctrl) || !IsWindowVisible(ctrl)) return FALSE;
    if (!strcmp(op, "focuscontrol")) {
        DWORD self = GetCurrentThreadId(), other = GetWindowThreadProcessId(ctrl, NULL);
        if (!other || !AttachThreadInput(self, other, TRUE)) return FALSE;
        SetFocus(ctrl);
        BOOL focused = GetFocus() == ctrl;
        AttachThreadInput(self, other, FALSE);
        return focused;
    }
    if (!strcmp(op, "set"))
        return SendMessageTimeoutW(ctrl, WM_SETTEXT, 0, (LPARAM)text, SMTO_ABORTIFHUNG, 2000, &status) && status;
    WCHAR cls[256];
    RECT area;
    if (!GetClassNameW(ctrl, cls, COUNT(cls))) return FALSE;
    if (!_wcsicmp(cls, L"Button")) return PostMessageW(ctrl, BM_CLICK, 0, 0);
    if (!GetClientRect(ctrl, &area)) return FALSE;
    LPARAM center = MAKELPARAM(area.right / 2, area.bottom / 2);
    return PostMessageW(ctrl, WM_LBUTTONDOWN, MK_LBUTTON, center) &&
           PostMessageW(ctrl, WM_LBUTTONUP, 0, center);
}

static BOOL clipboard(const WCHAR *value)
{
    static HWND owner;
    if (!owner)
        owner = CreateWindowW(L"STATIC", L"", WS_POPUP, 0, 0, 0, 0, NULL, NULL, GetModuleHandleW(NULL), NULL);
    if (!owner) return FALSE;
    // Another app emptying the clipboard waits for our WM_DESTROYCLIPBOARD.
    for (unsigned retry = 0; ; ++retry) {
        MSG msg;
        while (PeekMessageW(&msg, NULL, 0, 0, PM_REMOVE)) DispatchMessageW(&msg);
        if (OpenClipboard(owner)) break;
        if (retry == 50) return FALSE;
        Sleep(10);
    }
    BOOL ok = FALSE;
    if (value) {
        size_t len = (wcslen(value) + 1) * sizeof(WCHAR);
        HGLOBAL mem = GlobalAlloc(GMEM_MOVEABLE, len);
        void *data = mem ? GlobalLock(mem) : NULL;
        if (data) {
            memcpy(data, value, len);
            GlobalUnlock(mem);
            ok = EmptyClipboard() && SetClipboardData(CF_UNICODETEXT, mem);
        }
        if (!ok && mem) GlobalFree(mem);
    } else if (!IsClipboardFormatAvailable(CF_UNICODETEXT)) {
        ok = TRUE;
    } else {
        HANDLE mem = GetClipboardData(CF_UNICODETEXT);
        const WCHAR *data = mem ? GlobalLock(mem) : NULL;
        if (data) {
            SIZE_T max = GlobalSize(mem) / sizeof(WCHAR);
            if (wmemchr(data, 0, max < COUNT(result) ? max : COUNT(result))) {
                wcscpy(result, data);
                ok = TRUE;
            }
            GlobalUnlock(mem);
        }
    }
    return CloseClipboard() && ok;
}

static BOOL keyboard(const WCHAR *keys, BOOL literal)
{
    static INPUT events[8192];
    unsigned n = 0;
    if (!*keys) return FALSE;
    while (*keys) {
        if (n + 2 > COUNT(events)) return FALSE;
        INPUT event = {0};
        event.type = INPUT_KEYBOARD;
        if (literal) {
            event.ki.dwFlags = KEYEVENTF_UNICODE;
            event.ki.wScan = *keys++;
            events[n++] = event;
            event.ki.dwFlags |= KEYEVENTF_KEYUP;
        } else {
            WCHAR *end;
            long key = wcstol(keys, &end, 10);
            if (!key || key < -254 || key > 254 || (*end && *end != L' ')) return FALSE;
            if (key < 0) event.ki.dwFlags |= KEYEVENTF_KEYUP;
            event.ki.wVk = (WORD)labs(key);
            if ((event.ki.wVk >= VK_PRIOR && event.ki.wVk <= VK_DOWN) ||
                event.ki.wVk == VK_INSERT || event.ki.wVk == VK_DELETE || event.ki.wVk == VK_SNAPSHOT)
                event.ki.dwFlags |= KEYEVENTF_EXTENDEDKEY;
            keys = *end ? end + 1 : end;
        }
        events[n++] = event;
    }
    return SendInput(n, events, sizeof(INPUT)) == n;
}

static BOOL pointer(const char *op, WCHAR **a, RECT r)
{
    int x, y, u, v;
    int w = r.right - r.left, h = r.bottom - r.top;
    if (!number(a[0], 0, w - 1, &x) || !number(a[1], 0, h - 1, &y)) return FALSE;
    x += r.left;
    y += r.top;
    if (!strcmp(op, "pixel")) {
        HDC dc = GetDC(NULL);
        if (!dc) return FALSE;
        COLORREF rgb = GetPixel(dc, x, y);
        ReleaseDC(NULL, dc);
        if (rgb == CLR_INVALID) return FALSE;
        swprintf(result, COUNT(result), L"%lu", RGB(GetBValue(rgb), GetGValue(rgb), GetRValue(rgb)));
        return TRUE;
    }
    if (!strcmp(op, "drag")) {
        if (!number(a[2], -r.left, GetSystemMetrics(SM_CXSCREEN) - r.left - 1, &u) ||
            !number(a[3], -r.top, GetSystemMetrics(SM_CYSCREEN) - r.top - 1, &v) ||
            !SetCursorPos(x, y))
            return FALSE;
        mouse_event(MOUSEEVENTF_LEFTDOWN, 0, 0, 0, 0);
        BOOL ok = TRUE;
        for (int i = 1; i <= 12; i++) {
            Sleep(15);
            if (!SetCursorPos(x + (r.left + u - x) * i / 12, y + (r.top + v - y) * i / 12))
                ok = FALSE;
        }
        mouse_event(MOUSEEVENTF_LEFTUP, 0, 0, 0, 0);
        return ok;
    }
    BOOL left = !wcscmp(a[2], L"left");
    if ((!left && wcscmp(a[2], L"right")) || !number(a[3], 1, 3, &u) || !SetCursorPos(x, y))
        return FALSE;
    while (u--) {
        mouse_event(left ? MOUSEEVENTF_LEFTDOWN : MOUSEEVENTF_RIGHTDOWN, 0, 0, 0, 0);
        mouse_event(left ? MOUSEEVENTF_LEFTUP : MOUSEEVENTF_RIGHTUP, 0, 0, 0, 0);
    }
    return TRUE;
}

static BOOL dispatch(const char *op, WCHAR **a, int n)
{
#define IS(verb, arity) (n == (arity) && !strcmp(op, (verb)))
    result[0] = 0;
    if (IS("probe", 0)) return boolean(TRUE);
    if (IS("prepare", 0)) return prepare();
    int pid, id, seconds;
    if (IS("window", 4))
        return number(a[0], 0, INT_MAX, &pid) &&
               window_action(pid, a[1], a[2], a[3], result, COUNT(result));
    if (IS("dialog", 4))
        return number(a[0], 1, INT_MAX, &pid) && number(a[1], 0, 65535, &id) &&
               dialog_action(pid, id, a[2], a[3], result, COUNT(result));
    if (IS("system", 1) || IS("system", 2))
        return system_info(a[0], a[1], result, COUNT(result));
    if (IS("setenv", 2)) return SetEnvironmentVariableW(a[0], a[1]);
    if (IS("objects", 1)) return list_objects(a[0], result, COUNT(result));
    if (IS("listdir", 1))
        return local_path(a[0], FALSE) && list_directory(a[0], result, COUNT(result));
    if (IS("move", 2))
        return local_path(a[0], TRUE) && local_path(a[1], TRUE) && MoveFileW(a[0], a[1]);
    if (IS("remove", 1)) {
        if (!local_path(a[0], TRUE) || !a[0][3]) return FALSE;
        DWORD attr = GetFileAttributesW(a[0]);
        if (attr == INVALID_FILE_ATTRIBUTES || (attr & FILE_ATTRIBUTE_REPARSE_POINT)) return FALSE;
        return (attr & FILE_ATTRIBUTE_DIRECTORY) ? RemoveDirectoryW(a[0]) : DeleteFileW(a[0]);
    }
    if (IS("shell", 2))
        return number(a[1], 1, 60, &seconds) && shell(a[0], seconds * 1000, result, COUNT(result));
    if (IS("run", 1)) return launch(a[0]);
    if (IS("running", 1)) return running(a[0]);
    if (IS("exists", 1) || IS("size", 1)) {
        if (!local_path(a[0], FALSE)) return FALSE;
        WIN32_FILE_ATTRIBUTE_DATA data;
        BOOL exists = GetFileAttributesExW(a[0], GetFileExInfoStandard, &data);
        if (!exists && GetLastError() != ERROR_FILE_NOT_FOUND && GetLastError() != ERROR_PATH_NOT_FOUND)
            return FALSE;
        if (IS("exists", 1)) return boolean(exists);
        if (!exists || data.nFileSizeHigh || (data.dwFileAttributes & FILE_ATTRIBUTE_DIRECTORY)) return FALSE;
        swprintf(result, COUNT(result), L"%lu", data.nFileSizeLow);
        return TRUE;
    }
    if (IS("read", 1) || IS("prefix", 1)) return transfer(a[0], NULL, OPEN_EXISTING, IS("prefix", 1));
    if (IS("write", 2)) return transfer(a[0], a[1], CREATE_ALWAYS, FALSE);
    if (IS("create", 2)) return transfer(a[0], a[1], CREATE_NEW, FALSE);
    if (IS("copy", 2))
        return local_path(a[0], FALSE) && local_path(a[1], TRUE) && CopyFileW(a[0], a[1], FALSE);
    if (IS("mkdir", 1)) return local_path(a[0], TRUE) && directory(a[0]);
    if (IS("env", 1)) {
        DWORD size = GetEnvironmentVariableW(a[0], result, COUNT(result));
        return size < COUNT(result) && (size || GetLastError() == ERROR_ENVVAR_NOT_FOUND);
    }
    if (IS("reg", 3)) return registry(a[0], a[1], a[2]);
    if (IS("getclip", 0)) return clipboard(NULL);
    if (IS("setclip", 1)) return clipboard(a[0]);

    HWND wnd = GetForegroundWindow();
    if (IS("active", 2)) return boolean(matches(wnd, a[0], a[1]));
    if (IS("find", 2) || IS("focus", 2)) {
        HWND found = NULL;
        while ((found = FindWindowExW(NULL, found, NULL, NULL)))
            if (matches(found, a[0], a[1])) break;
        if (IS("find", 2)) return boolean(found != NULL);
        result[0] = 0;
        return found && activate(found);
    }
    if (!wnd) return FALSE;
    if (IS("close", 0)) return PostMessageW(wnd, WM_CLOSE, 0, 0);
    if (IS("title", 0)) {
        GetWindowTextW(wnd, result, COUNT(result));
        return TRUE;
    }
    if (IS("type", 1) || IS("keys", 1)) return keyboard(a[0], IS("type", 1));
    if (IS("text", 1) || IS("click", 1) || IS("set", 2) || IS("visible", 1) ||
        IS("enabled", 1) || IS("checked", 1) || IS("focuscontrol", 1))
        return control(wnd, op, a[0], a[1]);
    RECT rect;
    if (!GetWindowRect(wnd, &rect)) return FALSE;
    if (IS("rect", 0)) {
        swprintf(result, COUNT(result), L"%ld %ld %ld %ld", rect.left, rect.top,
                 rect.right - rect.left, rect.bottom - rect.top);
        return TRUE;
    }
    if (IS("mouse", 4) || IS("drag", 4) || IS("pixel", 2)) return pointer(op, a, rect);
    return FALSE;
#undef IS
}

void application_command(char *command, char *reply, size_t room)
{
    WCHAR fields[4100], *args[4] = {0};
    int argc = 0, used = 0;
    char *part = strchr(command, ' ');
    strcpy(reply, "ERROR malformed application command");
    if (part) *part++ = 0;
    if (!*command || strspn(command, "abcdefghijklmnopqrstuvwxyz") != strlen(command)) return;
    while (part) {
        char *next = strchr(part, ' ');
        if (next) *next++ = 0;
        if (argc == (int)COUNT(args)) return;
        args[argc] = fields + used;
        int count = decode(part, args[argc], COUNT(fields) - used);
        if (!count) return;
        used += count;
        ++argc;
        part = next;
    }
    SetLastError(ERROR_SUCCESS);
    if (!strcmp(command, "fetch") && argc == 1 && local_path(args[0], FALSE)) {
        send_file(args[0]);
        reply[0] = 0;  /* The binary response includes its own header. */
        return;
    }
    if (!dispatch(command, args, argc))
        snprintf(reply, room, "ERROR application %.24s (%lu)", command, GetLastError());
    else if (!encode(reply, room))
        strcpy(reply, "ERROR application reply too large");
}
