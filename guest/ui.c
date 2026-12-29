/* One-shot Win32 adapter on the tagged disposable LiveCD. No test sequencing. */
#define WIN32_LEAN_AND_MEAN
#include <stdio.h>
#include <string.h>

#include "ui.h"

static HANDLE port;

static void send_bytes(const void *buf, DWORD size)
{
    const BYTE *p = buf;
    while (size) {
        DWORD sent;
        if (!WriteFile(port, p, size, &sent, NULL) || !sent)
            ExitProcess(3);
        size -= sent;
        p += sent;
    }
}

static void send_line(const char *message)
{
    send_bytes(message, strlen(message));
    send_bytes("\n", 1);
}

void send_file(const WCHAR *path)
{
    BYTE buffer[4096];
    char line[48];
    DWORD n;
    HANDLE file = CreateFileW(path, GENERIC_READ, FILE_SHARE_READ,
                              NULL, OPEN_EXISTING, 0, NULL);
    if (file == INVALID_HANDLE_VALUE) {
        send_line("ERROR open file");
        return;
    }
    LARGE_INTEGER length;
    if (GetFileType(file) != FILE_TYPE_DISK || !GetFileSizeEx(file, &length) ||
        length.QuadPart < 0 || length.QuadPart > 4194304) {
        send_line("ERROR file size");
    } else {
        DWORD size = length.LowPart;
        snprintf(line, sizeof(line), "OK %lu", size);
        send_line(line);
        /* Once the length is on the wire, a short read invalidates the stream. */
        while (size) {
            if (!ReadFile(file, buffer, min(size, sizeof(buffer)), &n, NULL) || !n)
                ExitProcess(3);
            send_bytes(buffer, n);
            size -= n;
        }
    }
    CloseHandle(file);
}

int main(void)
{
    char path[MAX_PATH];
    static char cmd[8192], reply[65536];
    DWORD len = GetModuleFileNameA(NULL, path, sizeof(path));
    DCB config = {0};
    if (len <= 2 || len >= sizeof(path))
        return 1;
    if (!lstrcmpiA(path + 2, "\\ui.exe")) {
        /* Installed desktops must explicitly launch the copy on the tagged CD. */
        path[3] = 0;
        if (GetDriveTypeA(path) != DRIVE_CDROM)
            return 1;
        strcat(path, "reactos");
    } else {
        len = GetWindowsDirectoryA(path, sizeof(path));
        if (len <= 2 || len >= sizeof(path) || lstrcmpiA(path + 2, "\\ReactOS"))
            return 1;
    }
    if (!SetCurrentDirectoryA(path) || !SetCurrentDirectoryA("bin"))
        return 1;
    DWORD tag = GetFileAttributesA("ui.tag");
    if (tag == INVALID_FILE_ATTRIBUTES || (tag & FILE_ATTRIBUTE_DIRECTORY))
        return 1;
    port = CreateFileA("\\\\.\\COM2", GENERIC_READ | GENERIC_WRITE, 0, NULL, OPEN_EXISTING, 0, NULL);
    config.DCBlength = sizeof(config);
    config.BaudRate = CBR_115200;
    config.fBinary = TRUE;
    config.ByteSize = 8;
    config.XonChar = 17;
    config.XoffChar = 19;
    if (port == INVALID_HANDLE_VALUE || !SetCommState(port, &config))
        return 2;
    send_line("READY vmtest-ui/4");
    for (;;) {
        unsigned i = 0;
        DWORD got;
        do {
            if (i >= sizeof(cmd) - 1 || !ReadFile(port, cmd + i, 1, &got, NULL) || got != 1)
                return 3;
            if (cmd[i] != '\n' && (cmd[i] < ' ' || cmd[i] > '~'))
                return 3;
            /* Acknowledge consumption before the next byte reaches the UART. */
            send_bytes(cmd + i, 1);
        } while (cmd[i++] != '\n');
        cmd[i - 1] = 0;
        strcpy(reply, "OK");
        if (!strncmp(cmd, "appcmd ", 7)) {
            application_command(cmd + 7, reply, sizeof(reply));
            if (!reply[0]) continue;
        } else if (!clipboard_command(cmd, reply, sizeof(reply))) {
            strcpy(reply, "ERROR unknown command");
        }
        reply[strcspn(reply, "\r\n")] = 0;
        send_line(reply);
    }
}
