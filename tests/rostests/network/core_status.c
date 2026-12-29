/* CORE-20130: read the actual netshell Support page in the LiveCD guest. */
#define WIN32_LEAN_AND_MEAN
#define COBJMACROS
#include <windows.h>
#include <ole2.h>
#include <docobj.h>
#include <commctrl.h>
#include <shellapi.h>
#include <stdio.h>
#include <stdlib.h>

static const CLSID connection_tray =
    {0x7007accf, 0x3202, 0x11d1, {0xaa,0xd2,0x00,0x80,0x5f,0xc1,0x27,0x0e}};
static const GUID shell_service =
    {0x000214d2, 0, 0, {0xc0,0,0,0,0,0,0,0x46}};

/* All samples run on the guest probe's main thread. */
static IOleCommandTarget *tray;
enum tray_action { COUNT_WINDOWS, REMOVE_ICONS, CLOSE_WINDOWS };
static UINT tray_count;
static DWORD started;
static UINT_PTR timer;
static char ip[32], mask[32];
static int dhcp;
static LONG error;
static const char *pending_phase;
static HWND held_sheet, held_page;
static DWORD last_poll;

static BOOL CALLBACK tray_windows(HWND hwnd, LPARAM action)
{
    WCHAR title[32];
    NOTIFYICONDATAW icon = {0};

    if (!GetWindowTextW(hwnd, title, 32) || lstrcmpW(title, L"Connections Tray"))
        return TRUE;
    if (action == CLOSE_WINDOWS)
        DestroyWindow(hwnd);
    else if (action == COUNT_WINDOWS)
        ++tray_count;
    else
    {
        /* netshell assigns IDs starting at 1, incrementing twice on success.
           Remove only the probe's icons, never Explorer's. */
        icon.cbSize = sizeof(icon);
        icon.hWnd = hwnd;
        for (icon.uID = 1; icon.uID <= 2 * tray_count; ++icon.uID)
            if (Shell_NotifyIconW(NIM_DELETE, &icon))
                break;
    }
    return TRUE;
}

static void release_tray(void)
{
    EnumThreadWindows(GetCurrentThreadId(), tray_windows, CLOSE_WINDOWS);
    IOleCommandTarget_Release(tray);
    tray = NULL;
    CoUninitialize();
}

static HRESULT open_tray(void)
{
    HRESULT hr;
    DWORD thread = GetCurrentThreadId();

    if (tray)
        return S_OK;
    hr = CoInitializeEx(NULL, COINIT_APARTMENTTHREADED);
    if (FAILED(hr))
        return hr;
    hr = CoCreateInstance(&connection_tray, NULL, CLSCTX_INPROC_SERVER,
                          &IID_IOleCommandTarget, (void **)&tray);
    if (FAILED(hr))
    {
        CoUninitialize();
        return hr;
    }
    hr = IOleCommandTarget_Exec(tray, &shell_service, OLECMDID_NEW, 0, NULL, NULL);
    tray_count = 0;
    EnumThreadWindows(thread, tray_windows, COUNT_WINDOWS);
    EnumThreadWindows(thread, tray_windows, REMOVE_ICONS);
    if (FAILED(hr) || !tray_count || atexit(release_tray))
    {
        release_tray();
        return FAILED(hr) ? hr : E_FAIL;
    }
    return S_OK;
}

static void report_status(void)
{
    printf("STATUS phase=%s ip=%s mask=%s dhcp=%d error=%ld\n",
           pending_phase, ip[0] ? ip : "-", mask[0] ? mask : "-", dhcp, error);
    fflush(stdout);
    pending_phase = NULL;
}

static void read_support(HWND page)
{
    WCHAR type[128], value[128];
    HMODULE module = GetModuleHandleW(L"netshell.dll");

    ip[0] = mask[0] = 0;
    dhcp = -1;
    error = ERROR_INVALID_DATA;
    if (!page || !module || !GetDlgItem(page, 1201) || !GetDlgItem(page, 1202) ||
        !GetDlgItemTextW(page, 1200, type, 128))
        return;

    if (LoadStringW(module, 10206, value, 128) && !lstrcmpW(type, value))
        dhcp = 1;
    else if (LoadStringW(module, 10207, value, 128) && !lstrcmpW(type, value))
        dhcp = 0;
    else if (LoadStringW(module, 10011, value, 128) && !lstrcmpW(type, value))
        dhcp = 2; /* IDS_STATUS_CONNECTING, address fields may still be blank. */
    GetDlgItemTextA(page, 1201, ip, sizeof(ip));
    GetDlgItemTextA(page, 1202, mask, sizeof(mask));
    if (dhcp == 2 || (dhcp >= 0 && ip[0] && mask[0]))
        error = 0;
}

static BOOL CALLBACK read_sheet(HWND sheet, LPARAM expired)
{
    WCHAR cls[32];
    HWND page;

    if (!IsWindowVisible(sheet) || !GetClassNameW(sheet, cls, 32) || lstrcmpW(cls, L"#32770"))
        return TRUE;
    if (expired)
    {
        error = ERROR_TIMEOUT;
        PostMessageW(sheet, WM_CLOSE, 0, 0);
        return TRUE;
    }
    if (error != ERROR_NOT_FOUND || !GetDlgItem(sheet, 12320)) /* comctl32 tab */
        return TRUE;

    error = ERROR_INVALID_DATA;
    page = PropSheet_GetCurrentPageHwnd(sheet);
    if (page && GetDlgItem(page, 1104) && PropSheet_SetCurSel(sheet, NULL, 1))
    {
        page = PropSheet_GetCurrentPageHwnd(sheet);
        read_support(page);
        if (page && !lstrcmpA(pending_phase, "first"))
        {
            report_status();
            pending_phase = "held";
            held_sheet = sheet;
            held_page = page;
            started = last_poll = GetTickCount();
            return FALSE;
        }
    }
    PropSheet_PressButton(sheet, PSBTN_CANCEL);
    return FALSE;
}

/* Exec is synchronous. Its modal message loop dispatches this thread timer. */
static void CALLBACK sample(HWND hwnd, UINT msg, UINT_PTR id, DWORD tick)
{
    DWORD now = GetTickCount();
    (void)hwnd;
    (void)msg;
    (void)tick;
    if (id != timer)
        return;
    if (!pending_phase)
    {
        if (held_sheet && now - last_poll >= 500)
            PostMessageW(held_sheet, WM_CLOSE, 0, 0);
        return;
    }
    if (!held_page)
    {
        EnumThreadWindows(GetCurrentThreadId(), read_sheet, now - started >= 2000);
        return;
    }
    if (now - last_poll < 200 && now - started < 20000)
        return;
    last_poll = now;
    /* Keep observing the original controls. A reopened sheet would hide stale data. */
    read_support(held_page);
    if (now - started >= 20000 ||
        (!error && !lstrcmpA(ip, "192.0.2.1") && !lstrcmpA(mask, "255.255.255.0")))
    {
        report_status();
        PropSheet_PressButton(held_sheet, PSBTN_CANCEL);
    }
}

void core_status(const char *adapterName, const char *phase)
{
    WCHAR name[64];
    GUID adapter;
    HRESULT hr = E_INVALIDARG;

    pending_phase = phase;
    held_sheet = held_page = NULL;
    ip[0] = mask[0] = 0;
    dhcp = -1;
    error = ERROR_NOT_FOUND;
    if (adapterName && MultiByteToWideChar(CP_ACP, 0, adapterName, -1, name, 64))
        hr = CLSIDFromString(name, &adapter);
    if (SUCCEEDED(hr))
        hr = open_tray();
    if (SUCCEEDED(hr))
    {
        started = GetTickCount();
        timer = SetTimer(NULL, 0, 25, sample);
        if (timer)
        {
            hr = IOleCommandTarget_Exec(tray, &adapter, OLECMDID_NEW, 0, NULL, NULL);
            KillTimer(NULL, timer);
            timer = 0;
        }
        else
            error = ERROR_NO_SYSTEM_RESOURCES;
    }
    if (FAILED(hr))
        error = hr;
    else if (held_page && pending_phase)
        error = ERROR_CANCELLED;
    if (pending_phase)
        report_status();
}
