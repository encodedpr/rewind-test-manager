/* Address a top-level window by process and class, never by a host-supplied HWND. */
#define WIN32_LEAN_AND_MEAN
#include "ui.h"
#include <wchar.h>

static HWND find_window(DWORD pid, const WCHAR *class_name, BOOL owned)
{
    HWND wnd = NULL;
    DWORD owner;
    while ((wnd = FindWindowExW(NULL, wnd, *class_name ? class_name : NULL, NULL))) {
        if (GetWindowThreadProcessId(wnd, &owner) && owner == pid &&
            (GetWindow(wnd, GW_OWNER) != NULL) == owned && IsWindowVisible(wnd))
            return wnd;
    }
    return NULL;
}

BOOL window_action(DWORD pid, const WCHAR *class_name, const WCHAR *action,
                   const WCHAR *value, WCHAR *out, size_t capacity)
{
    HWND wnd = pid ? find_window(pid, class_name, FALSE) : GetForegroundWindow();
    if (!pid && wnd && *class_name) {
        WCHAR actual[256];
        if (!GetClassNameW(wnd, actual, 256) || _wcsicmp(actual, class_name)) wnd = NULL;
    }
    if (!wcscmp(action, L"state")) {
        if (!wnd) return TRUE;  /* Empty means no matching visible window. */
        const WCHAR *state = IsIconic(wnd) ? L"minimized" : IsZoomed(wnd) ? L"maximized" : L"normal";
        return swprintf(out, capacity, L"%ls %ls %ls", state,
                        IsWindowEnabled(wnd) ? L"enabled" : L"disabled",
                        GetForegroundWindow() == wnd ? L"active" : L"inactive") > 0;
    }
    if (!wnd) return FALSE;
    if (!wcscmp(action, L"class")) return GetClassNameW(wnd, out, capacity) > 0;
    if (!pid) return FALSE;
    if (!wcscmp(action, L"focus")) return activate(wnd);
    if (!wcscmp(action, L"minimize")) {
        return ShowWindowAsync(wnd, SW_MINIMIZE);
    }
    if (!wcscmp(action, L"close")) {
        HANDLE process = OpenProcess(SYNCHRONIZE, FALSE, pid);
        if (!process) return FALSE;
        BOOL ok = PostMessageW(wnd, WM_CLOSE, 0, 0) &&
                  WaitForSingleObject(process, 3000) == WAIT_OBJECT_0;
        CloseHandle(process);
        return ok;
    }
    int id;
    return !wcscmp(action, L"command") && number(value, 1, 65535, &id) &&
           IsWindowEnabled(wnd) && PostMessageW(wnd, WM_COMMAND, id, 0);
}

static LRESULT send_control(HWND wnd, UINT message, WPARAM wp, LPARAM lp)
{
    DWORD_PTR result;
    if (!SendMessageTimeoutW(wnd, message, wp, lp, SMTO_ABORTIFHUNG, 2000, &result))
        return -1;
    return (LRESULT)result;
}

/* WM_GETTEXT marshals across processes. CB_GETLBTEXT would need a remote buffer. */
static BOOL select_item(HWND dialog, HWND combo, int id, const WCHAR *needle)
{
    WCHAR word[256];
    if (!*needle || wcslen(needle) >= 256) return FALSE;
    CharLowerBuffW(wcscpy(word, needle), wcslen(needle));
    LRESULT count = send_control(combo, CB_GETCOUNT, 0, 0);
    for (int i = 0; i < count; ++i) {
        WCHAR text[256];
        if (send_control(combo, CB_SETCURSEL, i, 0) != i ||
            send_control(combo, WM_GETTEXT, 256, (LPARAM)text) <= 0)
            return FALSE;
        CharLowerBuffW(text, wcslen(text));
        if (wcsstr(text, word))
            return send_control(dialog, WM_COMMAND, MAKEWPARAM(id, CBN_SELENDOK),
                                (LPARAM)combo) != -1;
    }
    return FALSE;
}

BOOL dialog_action(DWORD pid, int id, const WCHAR *action, const WCHAR *value,
                   WCHAR *out, size_t capacity)
{
    HWND dlg = find_window(pid, L"#32770", TRUE);
    HWND ctrl = dlg && id ? GetDlgItem(dlg, id) : dlg;
    DWORD owner;
    if (ctrl && (!GetWindowThreadProcessId(ctrl, &owner) || owner != pid)) return FALSE;
    if (!wcscmp(action, L"has")) {
        wcscpy(out, ctrl ? L"1" : L"0");
        return TRUE;
    }
    if (!ctrl || !id || !IsWindowEnabled(dlg) || !IsWindowEnabled(ctrl)) return FALSE;
    if (!wcscmp(action, L"click")) return PostMessageW(ctrl, BM_CLICK, 0, 0);
    if (!wcscmp(action, L"select")) return select_item(dlg, ctrl, id, value);
    if (!wcscmp(action, L"get")) {
        LRESULT len = send_control(ctrl, WM_GETTEXT, capacity, (LPARAM)out);
        return len >= 0 && (size_t)len < capacity - 1;
    }
    BOOL edit = !wcscmp(action, L"edit");
    if (!edit && wcscmp(action, L"set")) return FALSE;
    if (send_control(ctrl, WM_SETTEXT, 0, (LPARAM)value) <= 0) return FALSE;
    /* Some dialogs ignore programmatic changes until the edit is marked modified. */
    return !edit || (send_control(ctrl, EM_SETMODIFY, TRUE, 0) != -1 &&
                     send_control(dlg, WM_COMMAND, MAKEWPARAM(id, EN_CHANGE), (LPARAM)ctrl) != -1);
}
