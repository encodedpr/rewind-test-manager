/* Win32 primitives for the Python controller on a disposable LiveCD. */
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <dlgs.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <wchar.h>

typedef struct {
    const char *exe, *window_class;
    HANDLE process;
    DWORD pid;
} App;

static App paint = {"mspaint.exe", "MSPaintApp", NULL, 0};
static App calc = {"calc.exe", "#32770", NULL, 0};

static BOOL running(App *app)
{
    if (!app->process)
        return FALSE;
    if (WaitForSingleObject(app->process, 0) != WAIT_OBJECT_0)
        return TRUE;
    CloseHandle(app->process);
    app->process = NULL;
    return FALSE;
}

static BOOL start(App *app)
{
    STARTUPINFOA si = {0};
    PROCESS_INFORMATION pi;
    char path[MAX_PATH];
    UINT n = GetSystemDirectoryA(path, sizeof(path));
    if (running(app) || !n || n + 1 + strlen(app->exe) >= sizeof(path))
        return FALSE;
    path[n] = '\\';
    strcpy(path + n + 1, app->exe);
    si.cb = sizeof(si);
    if (!CreateProcessA(path, NULL, NULL, NULL, FALSE, 0, NULL, NULL, &si, &pi))
        return FALSE;
    CloseHandle(pi.hThread);
    app->process = pi.hProcess;
    app->pid = pi.dwProcessId;
    return TRUE;
}

static HWND find_window(App *app, BOOL dialog)
{
    HWND wnd = NULL;
    DWORD pid;
    if (!running(app))
        return NULL;
    while ((wnd = FindWindowExA(NULL, wnd, dialog ? "#32770" : app->window_class, NULL))) {
        if (GetWindowThreadProcessId(wnd, &pid) && pid == app->pid && IsWindowVisible(wnd) &&
            (GetWindow(wnd, GW_OWNER) != NULL) == dialog && running(app))
            return wnd;
    }
    return NULL;
}

static BOOL focus(HWND wnd)
{
    DWORD self = GetCurrentThreadId(), target = GetWindowThreadProcessId(wnd, NULL);
    if (IsIconic(wnd))
        ShowWindow(wnd, SW_RESTORE);
    if (GetForegroundWindow() == wnd || SetForegroundWindow(wnd))
        return TRUE;
    if (!target || !AttachThreadInput(self, target, TRUE))
        return FALSE;
    BOOL ok = SetForegroundWindow(wnd);
    AttachThreadInput(self, target, FALSE);
    return ok;
}

/* Only WM_GETTEXT and WM_SETTEXT need cross-process pointer marshalling. */
static LRESULT send_control(HWND wnd, UINT message, WPARAM wp, LPARAM lp)
{
    DWORD_PTR result;
    DWORD pid;
    if (!wnd || !GetWindowThreadProcessId(wnd, &pid) || pid != paint.pid ||
        !running(&paint) ||
        !SendMessageTimeoutW(wnd, message, wp, lp, SMTO_ABORTIFHUNG, 2000, &result))
        return -1;
    return (LRESULT)result;
}

static BOOL set_text(HWND control, const char *text)
{
    WCHAR value[MAX_PATH];
    return MultiByteToWideChar(CP_ACP, 0, text, -1, value, MAX_PATH) &&
           send_control(control, WM_SETTEXT, 0, (LPARAM)value) > 0;
}

static BOOL select_bmp(HWND dialog)
{
    HWND combo = GetDlgItem(dialog, cmb1);
    LRESULT count = send_control(combo, CB_GETCOUNT, 0, 0);
    for (int i = 0; i < count; ++i) {
        WCHAR filter[256];
        if (send_control(combo, CB_SETCURSEL, i, 0) != i ||
            send_control(combo, WM_GETTEXT, 256, (LPARAM)filter) <= 0)
            return FALSE;
        CharLowerBuffW(filter, lstrlenW(filter));
        if (wcsstr(filter, L"*.bmp"))
            return send_control(dialog, WM_COMMAND, MAKEWPARAM(cmb1, CBN_SELENDOK),
                                (LPARAM)combo) != -1;
    }
    return FALSE;
}

static BOOL filename(HWND field, const char *name)
{
    const char *allowed = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_";
    size_t stem = strspn(name, allowed);
    char path[MAX_PATH];
    if (!stem || stem > MAX_PATH - 8 || _stricmp(name + stem, ".bmp") ||
        (stem == 3 && (!_strnicmp(name, "CON", 3) || !_strnicmp(name, "PRN", 3) ||
                       !_strnicmp(name, "AUX", 3) || !_strnicmp(name, "NUL", 3))) ||
        (stem == 4 && name[3] >= '0' && name[3] <= '9' &&
         (!_strnicmp(name, "COM", 3) || !_strnicmp(name, "LPT", 3))))
        return FALSE;
    snprintf(path, sizeof(path), "C:\\%s", name);
    return GetFileAttributesA(path) == INVALID_FILE_ATTRIBUTES &&
           GetLastError() == ERROR_FILE_NOT_FOUND && set_text(field, path);
}

static BOOL dialog_command(const char *verb, const char *arg, char *line, size_t size)
{
    HWND dlg = find_window(&paint, TRUE);
    BOOL attributes = dlg && GetDlgItem(dlg, 711) && GetDlgItem(dlg, 712);
    HWND field = dlg ? GetDlgItem(dlg, cmb13) : NULL;
    if (dlg && !field)
        field = GetDlgItem(dlg, edt1);
    BOOL save = field && GetDlgItem(dlg, cmb1);
    if (!strcmp(verb, "dialog") && !arg) {
        if (dlg && !attributes && !save) {
            char title[128] = "";
            GetWindowTextA(dlg, title, sizeof(title));
            for (char *p = title; *p; ++p)
                if (*p < ' ' || *p > '~')
                    *p = '?';
            snprintf(line, size, "OK OTHER %s", title);
        } else {
            snprintf(line, size, "OK %s", attributes ? "ATTRIBUTES" : save ? "SAVE" : "NONE");
        }
        return TRUE;
    }
    if (!dlg || !IsWindowEnabled(dlg))
        return FALSE;
    if (!strcmp(verb, "accept") && !arg && (attributes || save)) {
        HWND ok = GetDlgItem(dlg, IDOK);
        return ok && IsWindowEnabled(ok) && PostMessageW(ok, BM_CLICK, 0, 0);
    }
    if (save && !strcmp(verb, "bmp") && !arg)
        return select_bmp(dlg);
    if (save && !strcmp(verb, "filename") && arg)
        return filename(field, arg);
    if (!attributes || !arg || (strncmp(arg, "711", 3) && strncmp(arg, "712", 3)))
        return FALSE;
    int id = arg[2] == '1' ? 711 : 712;
    HWND edit = GetDlgItem(dlg, id);
    if (!strcmp(verb, "get") && !arg[3]) {
        WCHAR text[32];
        if (send_control(edit, WM_GETTEXT, 32, (LPARAM)text) <= 0 ||
            text[wcsspn(text, L"0123456789")])
            return FALSE;
        snprintf(line, size, "OK %ls", text);
        return TRUE;
    }
    if (!strcmp(verb, "set") && arg[3] == ' ') {
        const char *value = arg + 4;
        /* Paint checks EM_GETMODIFY in its EN_CHANGE handlers. */
        return *value && strlen(value) <= 5 && !value[strspn(value, "0123456789")] &&
               set_text(edit, value) && send_control(edit, EM_SETMODIFY, TRUE, 0) != -1 &&
               send_control(dlg, WM_COMMAND, MAKEWPARAM(id, EN_CHANGE), (LPARAM)edit) != -1;
    }
    return FALSE;
}

int window_command(const char *cmd, char *reply, size_t capacity)
{
    char verb[10], line[160] = "OK";
    size_t n = strcspn(cmd, " ");
    if (n >= sizeof(verb))
        return 0;
    memcpy(verb, cmd, n);
    verb[n] = 0;
    const char *arg = cmd[n] ? cmd + n + 1 : NULL;
    BOOL ok = FALSE;
    if (!strcmp(verb, "start") || !strcmp(verb, "window") || !strcmp(verb, "focus") ||
        !strcmp(verb, "minimize") || !strcmp(verb, "close")) {
        App *app = arg && !strcmp(arg, "paint") ? &paint :
                   arg && !strcmp(arg, "calc") ? &calc : NULL;
        HWND wnd = app ? find_window(app, FALSE) : NULL;
        if (app && !strcmp(verb, "start")) {
            ok = start(app);
        } else if (app && !strcmp(verb, "window")) {
            RECT r;
            if (!wnd) {
                strcpy(line, "OK NONE");
                ok = TRUE;
            } else if (GetWindowRect(wnd, &r)) {
                snprintf(line, sizeof(line), "OK %ld %ld %ld %ld %d", r.left, r.top,
                         r.right - r.left, r.bottom - r.top, GetForegroundWindow() == wnd);
                ok = TRUE;
            }
        } else if (wnd && !strcmp(verb, "focus")) {
            ok = focus(wnd);
        } else if (wnd && app == &paint && !strcmp(verb, "minimize")) {
            ShowWindow(wnd, SW_MINIMIZE);
            ok = IsIconic(wnd);
        } else if (wnd && !strcmp(verb, "close")) {
            ok = PostMessageW(wnd, WM_CLOSE, 0, 0) &&
                 WaitForSingleObject(app->process, 3000) == WAIT_OBJECT_0 && !running(app);
        }
    } else if (!strcmp(verb, "command")) {
        HWND wnd = find_window(&paint, FALSE);
        /* Save, Save As, Paste, Attributes. */
        if (wnd && IsWindowEnabled(wnd) && arg && (!strcmp(arg, "203") || !strcmp(arg, "204") ||
            !strcmp(arg, "224") || !strcmp(arg, "254")))
            ok = PostMessageW(wnd, WM_COMMAND, (WPARAM)atoi(arg), 0);
    } else if (!strcmp(verb, "dialog") || !strcmp(verb, "set") || !strcmp(verb, "get") ||
               !strcmp(verb, "accept") || !strcmp(verb, "bmp") || !strcmp(verb, "filename")) {
        ok = dialog_command(verb, arg, line, sizeof(line));
    } else {
        return 0;
    }
    if (!ok)
        snprintf(line, sizeof(line), "ERROR %s", verb);
    snprintf(reply, capacity, "%s", strlen(line) < capacity ? line : "ERROR capacity");
    return 1;
}
