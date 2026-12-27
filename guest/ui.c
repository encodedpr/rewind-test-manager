/* One-shot Win32 adapter on the tagged disposable LiveCD. No test sequencing. */
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <stdio.h>
#include <string.h>

int clipboard_command(const char *, char *, size_t);
int window_command(const char *, char *, size_t);
void application_command(char *, char *, size_t);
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

static void send_bitmap(void)
{
    BYTE buffer[4096];
    char line[48];
    DWORD n;
    HANDLE file = CreateFileA("C:\\ActiveWnd.bmp", GENERIC_READ, FILE_SHARE_READ,
                              NULL, OPEN_EXISTING, 0, NULL);
    if (file == INVALID_HANDLE_VALUE) {
        send_line("ERROR open bitmap");
        return;
    }
    DWORD size = GetFileSize(file, NULL);
    if (!size || size > 4194304) {
        send_line("ERROR bitmap size");
    } else {
        snprintf(line, sizeof(line), "OK %lu", size);
        send_line(line);
        while (ReadFile(file, buffer, sizeof(buffer), &n, NULL) && n)
            send_bytes(buffer, n);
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
    if (!SetCurrentDirectoryA(path) || !SetCurrentDirectoryA("bin") ||
        GetFileAttributesA("ui.tag") == INVALID_FILE_ATTRIBUTES)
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
    send_line("READY vmtest-ui/3");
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
        } else if (!strcmp(cmd, "bitmap")) {
            send_bitmap();
            continue;
        } else if (!strcmp(cmd, "saved")) {
            strcpy(reply, GetFileAttributesA("C:\\ActiveWnd.bmp") == INVALID_FILE_ATTRIBUTES
                          ? "OK MISSING" : "OK PRESENT");
        } else if (!strcmp(cmd, "alt-printscreen")) {
            INPUT keys[4] = {0};
            for (int j = 0; j < 4; ++j) {
                keys[j].type = INPUT_KEYBOARD;
                keys[j].ki.wVk = (j == 0 || j == 3) ? VK_MENU : VK_SNAPSHOT;
                keys[j].ki.dwFlags = (j >= 2 ? KEYEVENTF_KEYUP : 0) |
                    (keys[j].ki.wVk == VK_SNAPSHOT ? KEYEVENTF_EXTENDEDKEY : 0);
            }
            if (SendInput(4, keys, sizeof(INPUT)) != 4)
                strcpy(reply, "ERROR SendInput");
        } else if (!clipboard_command(cmd, reply, sizeof(reply)) &&
                   !window_command(cmd, reply, sizeof(reply))) {
            strcpy(reply, "ERROR unknown command");
        }
        reply[strcspn(reply, "\r\n")] = 0;
        send_line(reply);
    }
}
