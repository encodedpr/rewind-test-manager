/* One-shot userinit.exe for a tagged disposable ReactOS LiveCD. */
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <string.h>
#include "cases.h"

typedef ULONG (__cdecl *DebugPrint)(const char *, ...);
static DebugPrint debug;
static HANDLE serial, child;
static CRITICAL_SECTION writer;
static DWORD case_id, sequence;

typedef struct {
    const char *tag;
    HANDLE reader;
    ULONGLONG bytes;
} Stream;

static void fail(const char *where, DWORD error)
{
    debug("VMTEST-ERROR %lu %s %lu\n", case_id, where, error);
    if (child)
        TerminateProcess(child, 1);
    /* A partial stream must never receive END1 or another case. */
    ExitProcess(1);
}

static void write_all(const BYTE *data, DWORD size)
{
    while (size) {
        DWORD sent;
        if (!WriteFile(serial, data, size, &sent, NULL))
            fail("COM2 write", GetLastError());
        if (!sent)
            fail("COM2 stalled", ERROR_TIMEOUT);
        data += sent;
        size -= sent;
    }
}

static void frame(const char *tag, const BYTE *data, DWORD size)
{
    DWORD header[4];
    EnterCriticalSection(&writer);
    memcpy(header, tag, 4);
    header[1] = case_id;
    header[2] = sequence++;
    header[3] = size;
    write_all((const BYTE *)header, sizeof(header));
    write_all(data, size);
    LeaveCriticalSection(&writer);
}

static DWORD WINAPI drain(void *arg)
{
    Stream *stream = arg;
    BYTE buffer[4096];
    DWORD used;
    for (;;) {
        if (!ReadFile(stream->reader, buffer, sizeof(buffer), &used, NULL)) {
            DWORD error = GetLastError();
            if (error != ERROR_BROKEN_PIPE)
                fail("pipe read", error);
            break;
        }
        if (!used)
            break;
        frame(stream->tag, buffer, used);
        stream->bytes += used;
    }
    CloseHandle(stream->reader);
    return 0;
}

static void run(DWORD id, const char *exe, char *command)
{
    SECURITY_ATTRIBUTES sa = {sizeof(sa), NULL, TRUE};
    STARTUPINFOA si = {0};
    PROCESS_INFORMATION pi;
    Stream out = {"OUT1", NULL, 0}, err = {"ERR1", NULL, 0};
    HANDLE wait[3];
    DWORD status, code;
    BYTE end[20];

    case_id = id;
    sequence = 0;
    debug("VMTEST-BEGIN %lu\n", id);
    si.cb = sizeof(si);
    si.dwFlags = STARTF_USESTDHANDLES;
    si.hStdInput = CreateFileA("NUL", GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_WRITE,
                              &sa, OPEN_EXISTING, 0, NULL);
    if (si.hStdInput == INVALID_HANDLE_VALUE ||
        !CreatePipe(&out.reader, &si.hStdOutput, &sa, 0) ||
        !CreatePipe(&err.reader, &si.hStdError, &sa, 0) ||
        !SetHandleInformation(out.reader, HANDLE_FLAG_INHERIT, 0) ||
        !SetHandleInformation(err.reader, HANDLE_FLAG_INHERIT, 0))
        fail("pipe setup", GetLastError());
    if (!CreateProcessA(exe, command, NULL, NULL, TRUE, CREATE_NO_WINDOW,
                        NULL, NULL, &si, &pi))
        fail("CreateProcess", GetLastError());
    child = pi.hProcess;
    CloseHandle(pi.hThread);
    CloseHandle(si.hStdInput);
    CloseHandle(si.hStdOutput);
    CloseHandle(si.hStdError);

    wait[0] = child;
    wait[1] = CreateThread(NULL, 0, drain, &out, 0, NULL);
    if (!wait[1] || !(wait[2] = CreateThread(NULL, 0, drain, &err, 0, NULL)))
        fail("drain thread", GetLastError());
    status = WaitForMultipleObjects(3, wait, TRUE,
                                    (id & 1) ? VMTEST_TIMEOUT_MS : cases[id / 2 - 1].timeout);
    if (status == WAIT_TIMEOUT)
        debug("VMTEST-WAIT %lu process=%lu stdout=%lu stderr=%lu (0=done, 258=pending)\n",
              id, WaitForSingleObject(wait[0], 0), WaitForSingleObject(wait[1], 0),
              WaitForSingleObject(wait[2], 0));
    if (status != WAIT_OBJECT_0)
        fail("process or pipe wait", status == WAIT_TIMEOUT ? ERROR_TIMEOUT : GetLastError());
    if (!GetExitCodeProcess(child, &code))
        fail("process status", GetLastError());
    child = NULL;
    for (int i = 0; i < 3; ++i)
        CloseHandle(wait[i]);

    /* Python <IQQ has no alignment padding before the first byte count. */
    memcpy(end, &code, 4);
    memcpy(end + 4, &out.bytes, 8);
    memcpy(end + 12, &err.bytes, 8);
    frame("END1", end, sizeof(end));
    debug("VMTEST-END %lu\n", id);
}

#ifdef VMTEST_DISPATCH
/* Wine tests write to both the current directory and GetTempPath(). */
static void stage_directory(const char *source, const char *dest)
{
    char path[MAX_PATH], target[MAX_PATH];
    WIN32_FIND_DATAA data;
    if (!CreateDirectoryA(dest, NULL))
        fail("create scratch directory", GetLastError());
    lstrcpyA(path, source);
    lstrcatA(path, "\\*");
    HANDLE files = FindFirstFileA(path, &data);
    if (files == INVALID_HANDLE_VALUE)
        fail("open CD directory", GetLastError());
    do {
        if (data.dwFileAttributes & FILE_ATTRIBUTE_DIRECTORY)
            continue;
        if (strlen(source)+strlen(data.cFileName)+2 > MAX_PATH ||
            strlen(dest)+strlen(data.cFileName)+2 > MAX_PATH)
            fail("staging path", ERROR_BUFFER_OVERFLOW);
        lstrcpyA(path, source);
        lstrcatA(path, "\\");
        lstrcatA(path, data.cFileName);
        lstrcpyA(target, dest);
        lstrcatA(target, "\\");
        lstrcatA(target, data.cFileName);
        if (!CopyFileA(path, target, TRUE) || !SetFileAttributesA(target, FILE_ATTRIBUTE_NORMAL))
            fail("copy CD file", GetLastError());
    } while (FindNextFileA(files, &data));
    if (GetLastError() != ERROR_NO_MORE_FILES)
        fail("read CD directory", GetLastError());
    FindClose(files);
}
#endif

int main(void)
{
    char path[MAX_PATH];
    DCB port = {0};
    DWORD attributes, length = GetWindowsDirectoryA(path, sizeof(path));
    if (length <= 2 || length >= sizeof(path) || lstrcmpiA(path + 2, "\\ReactOS") ||
        !SetCurrentDirectoryA(path) || !SetCurrentDirectoryA("bin"))
        return 2;
    attributes = GetFileAttributesA("vmtest.tag");
    if (attributes == INVALID_FILE_ATTRIBUTES || (attributes & FILE_ATTRIBUTE_DIRECTORY))
        return 2;
    debug = (DebugPrint)GetProcAddress(GetModuleHandleA("ntdll.dll"), "DbgPrint");
    if (!debug)
        return 2;
    serial = CreateFileA("\\\\.\\COM2", GENERIC_READ | GENERIC_WRITE, 0, NULL,
                         OPEN_EXISTING, 0, NULL);
#ifdef _WIN64
    /* AMD64 may enumerate only the second UART. The kernel owns the first,
       so serial.sys names the remaining port Serial0 and exposes it as COM1. */
    if (serial == INVALID_HANDLE_VALUE && GetLastError() == ERROR_FILE_NOT_FOUND) {
        char target[64];
        if (!QueryDosDeviceA("COM1", target, sizeof(target)) ||
            lstrcmpiA(target, "\\Device\\Serial0") != 0)
            fail("COM2 open", ERROR_FILE_NOT_FOUND);
        debug("VMTEST-UART COM2 absent, trying COM1 (Serial0)\n");
        serial = CreateFileA("\\\\.\\COM1", GENERIC_READ | GENERIC_WRITE, 0, NULL,
                             OPEN_EXISTING, 0, NULL);
    }
#endif
    if (serial == INVALID_HANDLE_VALUE)
        fail("test UART open", GetLastError());
    port.DCBlength = sizeof(port);
    port.BaudRate = VMTEST_BAUD;
    port.fBinary = TRUE;
    port.ByteSize = 8;
    port.Parity = NOPARITY;
    port.StopBits = ONESTOPBIT;
    port.XonChar = 17;
    port.XoffChar = 19;
    if (!SetCommState(serial, &port))
        fail("COM2 setup", GetLastError());
    InitializeCriticalSection(&writer);
#ifdef VMTEST_DISPATCH
    /* The host restores this waiting state before dispatching each test. */
    stage_directory(".", "C:\\bin");
    stage_directory("testdata", "C:\\bin\\testdata");
    if (!SetCurrentDirectoryA("C:\\bin") || !CreateDirectoryA("C:\\Temp", NULL) ||
        !SetEnvironmentVariableA("TEMP", "C:\\Temp") || !SetEnvironmentVariableA("TMP", "C:\\Temp"))
        fail("set writable paths", GetLastError());
    debug("VMTEST-STAGED C:\\bin C:\\Temp\n");
    write_all((const BYTE *)"READY\n", 6);
    WORD request[2];
    for (DWORD j = 0; j < sizeof(request); ++j) {
        DWORD got;
        if (!ReadFile(serial, (BYTE *)request + j, 1, &got, NULL) || got != 1)
            fail("COM2 read", GetLastError());
    }
    DWORD id = request[0];
    if (!id || id % 2 || id > 2 * ARRAYSIZE(cases) || (id ^ request[1]) != 0xffff)
        fail("case ID", ERROR_INVALID_PARAMETER);
    DWORD i = id / 2 - 1;
    run(id - 1, cases[i].exe, cases[i].list);
    run(id, cases[i].exe, cases[i].command);
#else
    for (DWORD i = 0; i < ARRAYSIZE(cases); ++i) {
        run(2*i + 1, cases[i].exe, cases[i].list);
        run(2*i + 2, cases[i].exe, cases[i].command);
    }
#endif
    debug("VMTEST-DONE\n");
    Sleep(120000);
    CloseHandle(serial);
    return 0;
}
