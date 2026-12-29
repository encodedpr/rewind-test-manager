/* System settings and directory queries. No registry persistence for desktop settings. */
#define WIN32_LEAN_AND_MEAN
#include "ui.h"
#include <winternl.h>
#include <wchar.h>

BOOL system_info(const WCHAR *key, const WCHAR *value, WCHAR *out, size_t capacity)
{
    int n;
    if (!wcscmp(key, L"mouse_speed")) {
        if (value)
            return number(value, 1, 20, &n) &&
                   SystemParametersInfoW(SPI_SETMOUSESPEED, 0, (void *)(INT_PTR)n, 0);
        if (!SystemParametersInfoW(SPI_GETMOUSESPEED, 0, &n, 0)) return FALSE;
    } else if (!wcscmp(key, L"double_click_ms")) {
        if (value) return number(value, 1, 5000, &n) && SetDoubleClickTime(n);
        n = GetDoubleClickTime();
    } else if (value) {
        return FALSE;
    } else if (!wcscmp(key, L"computer_name")) {
        DWORD size = capacity;
        return GetComputerNameW(out, &size);
    } else if (!wcscmp(key, L"system_dir") || !wcscmp(key, L"windows_dir")) {
        UINT size = *key == L's' ? GetSystemDirectoryW(out, capacity) : GetWindowsDirectoryW(out, capacity);
        return size && size < capacity;
    } else if (!wcscmp(key, L"screen_width")) {
        n = GetSystemMetrics(SM_CXSCREEN);
    } else if (!wcscmp(key, L"screen_height")) {
        n = GetSystemMetrics(SM_CYSCREEN);
    } else if (!wcscmp(key, L"processors")) {
        SYSTEM_INFO info;
        GetSystemInfo(&info);
        n = info.dwNumberOfProcessors;
    } else {
        SetLastError(ERROR_INVALID_PARAMETER);
        return FALSE;
    }
    return swprintf(out, capacity, L"%d", n) > 0;
}

/* Reject ambiguous names and overflow rather than returning a partial listing. */
static BOOL append(WCHAR **out, size_t *room, const WCHAR *name, size_t len, WCHAR separator)
{
    if (!len || len + 2 > *room || wmemchr(name, 0, len) ||
        wmemchr(name, L'\n', len) || wmemchr(name, L'\t', len)) return FALSE;
    wmemcpy(*out, name, len);
    *out += len;
    *(*out)++ = separator;
    **out = 0;
    *room -= len + 1;
    return TRUE;
}

BOOL list_directory(const WCHAR *path, WCHAR *out, size_t capacity)
{
    WCHAR mask[MAX_PATH];
    size_t len = wcslen(path);
    if (!len || len + 3 > MAX_PATH || wcspbrk(path, L"*?")) return FALSE;
    wcscpy(mask, path);
    wcscat(mask, path[len - 1] == L'\\' ? L"*" : L"\\*");
    WIN32_FIND_DATAW item;
    HANDLE search = FindFirstFileW(mask, &item);
    if (search == INVALID_HANDLE_VALUE) return GetLastError() == ERROR_FILE_NOT_FOUND;
    BOOL ok = TRUE;
    do {
        const WCHAR *name = item.cFileName;
        if (!wcscmp(name, L".") || !wcscmp(name, L"..")) continue;
        ok = append(&out, &capacity, name, wcslen(name), L'\n');
    } while (ok && FindNextFileW(search, &item));
    ok = ok && GetLastError() == ERROR_NO_MORE_FILES;
    FindClose(search);
    return ok;
}

/* These two ntdll declarations are missing from MinGW's winternl.h. */
NTSTATUS NTAPI NtOpenDirectoryObject(PHANDLE, ACCESS_MASK, POBJECT_ATTRIBUTES);
NTSTATUS NTAPI NtQueryDirectoryObject(HANDLE, PVOID, ULONG, BOOLEAN, BOOLEAN, PULONG, PULONG);

BOOL list_objects(const WCHAR *path, WCHAR *out, size_t capacity)
{
    if (*path != L'\\') return FALSE;
    UNICODE_STRING name;
    OBJECT_ATTRIBUTES attrs;
    RtlInitUnicodeString(&name, path);
    InitializeObjectAttributes(&attrs, &name, OBJ_CASE_INSENSITIVE, NULL, NULL);
    HANDLE dir;
    NTSTATUS status = NtOpenDirectoryObject(&dir, 1 /* DIRECTORY_QUERY */, &attrs);
    if (status != 0) {
        SetLastError(RtlNtStatusToDosError(status));
        return FALSE;
    }

    ULONG context = 0, length;
    for (;;) {
        struct { UNICODE_STRING name, type; WCHAR storage[4096]; } entry;
        status = NtQueryDirectoryObject(dir, &entry, sizeof(entry), TRUE, FALSE, &context, &length);
        if (status != 0) break;
        /* The two names are counted strings and need not be NUL terminated. */
        if (!append(&out, &capacity, entry.name.Buffer, entry.name.Length / sizeof(WCHAR), L'\t') ||
            !append(&out, &capacity, entry.type.Buffer, entry.type.Length / sizeof(WCHAR), L'\n'))
            break;
    }
    CloseHandle(dir);
    if (status == (NTSTATUS)0x8000001A) return TRUE; /* STATUS_NO_MORE_ENTRIES */
    SetLastError(status ? RtlNtStatusToDosError(status) : ERROR_INSUFFICIENT_BUFFER);
    return FALSE;
}
