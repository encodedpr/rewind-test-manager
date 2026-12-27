/* Guest-only Win32 operations. Python selects commands and evaluates results.
 * Behavioral reference: ahk_tests/ReactOS/clipboard/copy_file.ahk, Edijs
 * Kolesnikovics (2014), LGPL-2.1-or-later. Independent implementation.
 */
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <shellapi.h>
#include <shlobj.h>
#include <stdio.h>
#include <string.h>

static BOOL safe_name(const char *name)
{
    const char *allowed = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_.";
    size_t length = strlen(name), stem = strcspn(name, ".");
    if (!stem || length > 255 || name[length - 1] == '.' || strspn(name, allowed) != length)
        return FALSE;
    if (stem == 3 && (!_strnicmp(name, "CON", 3) || !_strnicmp(name, "PRN", 3) ||
                      !_strnicmp(name, "AUX", 3) || !_strnicmp(name, "NUL", 3)))
        return FALSE;
    return !(stem == 4 && name[3] >= '0' && name[3] <= '9' &&
             (!_strnicmp(name, "COM", 3) || !_strnicmp(name, "LPT", 3)));
}

static BOOL create_file(const char *path)
{
    static const char content[] = "file_contents\n";
    DWORD written;
    HANDLE file = CreateFileA(path, GENERIC_WRITE, 0, NULL, CREATE_NEW,
                              FILE_ATTRIBUTE_NORMAL, NULL);
    if (file == INVALID_HANDLE_VALUE)
        return FALSE;
    BOOL ok = WriteFile(file, content, sizeof(content) - 1, &written, NULL) &&
              written == sizeof(content) - 1;
    return CloseHandle(file) && ok;
}

static BOOL put_path(UINT format, const char *path)
{
    SIZE_T offset = format == CF_HDROP ? sizeof(DROPFILES) : 0;
    SIZE_T length = strlen(path) + 1;
    HGLOBAL memory = GlobalAlloc(GHND, offset + length + 1);
    BYTE *data = memory ? GlobalLock(memory) : NULL;
    if (data) {
        /* GHND supplies the second NUL and selects an ANSI DROPFILES list. */
        if (offset)
            ((DROPFILES *)data)->pFiles = sizeof(DROPFILES);
        memcpy(data + offset, path, length);
        GlobalUnlock(memory);
        if (SetClipboardData(format, memory))
            return TRUE;
    }
    if (memory)
        GlobalFree(memory);
    return FALSE;
}

static BOOL read_clipboard(char *line, size_t size)
{
    if (IsClipboardFormatAvailable(CF_HDROP)) {
        HDROP drop = GetClipboardData(CF_HDROP);
        char path[MAX_PATH];
        UINT count = drop ? DragQueryFileA(drop, 0xffffffff, NULL, 0) : 0;
        UINT length = count ? DragQueryFileA(drop, 0, path, sizeof(path)) : 0;
        if (!length || length >= sizeof(path))
            return FALSE;
        snprintf(line, size, "OK DROP %u %s", count, path);
    } else if (IsClipboardFormatAvailable(CF_BITMAP)) {
        BITMAP bitmap;
        HANDLE handle = GetClipboardData(CF_BITMAP);
        if (!handle || GetObjectA(handle, sizeof(bitmap), &bitmap) != sizeof(bitmap))
            return FALSE;
        snprintf(line, size, "OK BITMAP %ld %ld", bitmap.bmWidth, bitmap.bmHeight);
    } else if (IsClipboardFormatAvailable(CF_TEXT)) {
        HGLOBAL text = GetClipboardData(CF_TEXT);
        const char *data = text ? GlobalLock(text) : NULL;
        if (!data)
            return FALSE;
        SIZE_T limit = GlobalSize(text);
        BOOL ok = memchr(data, 0, limit < MAX_PATH ? limit : MAX_PATH) != NULL;
        if (ok)
            snprintf(line, size, "OK TEXT %s", data);
        GlobalUnlock(text);
        if (!ok)
            return FALSE;
    } else if (!CountClipboardFormats()) {
        snprintf(line, size, "OK EMPTY");
    } else {
        return FALSE;
    }
    for (const char *p = line; *p; ++p)
        if (*p < ' ' || *p > '~')
            return FALSE;
    return TRUE;
}

int clipboard_command(const char *cmd, char *reply, size_t capacity)
{
    static HWND owner;
    char path[MAX_PATH], line[MAX_PATH + 32] = "OK";
    size_t verb = strcspn(cmd, " ");
    const char *name = cmd + verb;
    BOOL create = verb == 6 && !strncmp(cmd, "create", verb);
    BOOL text = verb == 4 && !strncmp(cmd, "text", verb);
    BOOL drop = verb == 4 && !strncmp(cmd, "drop", verb);
    BOOL read = verb == 4 && !strncmp(cmd, "read", verb);
    if (create || text || drop) {
        if (!*name || !safe_name(name + 1)) {
            snprintf(reply, capacity, "ERROR basename");
            return 1;
        }
        snprintf(path, sizeof(path), "C:\\%s", name + 1);
    } else if (!read && (verb != 5 || strncmp(cmd, "clear", verb))) {
        return 0;
    } else if (*name) {
        snprintf(reply, capacity, "ERROR arguments");
        return 1;
    }

    if (create) {
        if (capacity < strlen(path) + 4 || !create_file(path))
            snprintf(line, sizeof(line), "ERROR create");
        else
            snprintf(line, sizeof(line), "OK %s", path);
    } else {
        if (drop) {
            DWORD attrs = GetFileAttributesA(path);
            if (attrs == INVALID_FILE_ATTRIBUTES ||
                (attrs & (FILE_ATTRIBUTE_DIRECTORY | FILE_ATTRIBUTE_REPARSE_POINT))) {
                snprintf(reply, capacity, "ERROR file");
                return 1;
            }
        }
        if (!owner)
            owner = CreateWindowA("STATIC", "", WS_POPUP, 0, 0, 0, 0, NULL, NULL,
                                  GetModuleHandleA(NULL), NULL);
        if (!owner || !OpenClipboard(owner)) {
            snprintf(reply, capacity, "ERROR open");
            return 1;
        }
        BOOL ok = read ? read_clipboard(line, sizeof(line)) : EmptyClipboard();
        if (ok && (text || drop))
            ok = put_path(text ? CF_TEXT : CF_HDROP, path);
        if (!CloseClipboard() || !ok)
            snprintf(line, sizeof(line), "ERROR clipboard");
    }
    snprintf(reply, capacity, "%s", strlen(line) < capacity ? line : "ERROR capacity");
    return 1;
}
