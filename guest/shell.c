/* Run a trusted test command on the disposable guest, with no interactive input. */
#define WIN32_LEAN_AND_MEAN
#include "ui.h"
#include <wchar.h>

static BOOL collect(HANDLE process, HANDLE pipe, DWORD timeout, WCHAR *out, size_t capacity)
{
    char output[8192], discard[4096];
    DWORD used = 0, start = GetTickCount(), code;
    BOOL truncated = FALSE, done = FALSE;

    /* Keep draining after the cap so a verbose child cannot block on a full pipe. */
    for (;;) {
        DWORD available = 0, n;
        if (GetTickCount() - start >= timeout) {
            SetLastError(ERROR_TIMEOUT);
            return FALSE;
        }
        if (!PeekNamedPipe(pipe, NULL, 0, NULL, &available, NULL) && GetLastError() != ERROR_BROKEN_PIPE)
            return FALSE;
        if (available) {
            BOOL full = used == sizeof(output);
            DWORD room = full ? sizeof(discard) : sizeof(output) - used;
            if (!ReadFile(pipe, full ? discard : output + used, min(room, available), &n, NULL) || !n)
                return FALSE;
            if (full) truncated = TRUE;
            else used += n;
        } else if (done) {
            break;
        } else {
            DWORD wait = WaitForSingleObject(process, 10);
            if (wait == WAIT_FAILED) return FALSE;
            done = wait == WAIT_OBJECT_0;
        }
    }
    if (!GetExitCodeProcess(process, &code)) return FALSE;
    int offset = swprintf(out, capacity, L"%lu %d\n", code, truncated);
    if (offset <= 0) return FALSE;
    if (!used) return TRUE;
    /* The wire carries text. Preserve the rest of a line after embedded NULs. */
    for (DWORD i = 0; i < used; ++i)
        if (!output[i]) output[i] = '?';
    int count = MultiByteToWideChar(CP_OEMCP, 0, output, used, out + offset, capacity - offset - 1);
    out[offset + count] = 0;
    return count > 0;
}

BOOL shell(const WCHAR *command, DWORD timeout_ms, WCHAR *out, size_t capacity)
{
    WCHAR path[MAX_PATH], line[4200];
    UINT len = GetSystemDirectoryW(path, MAX_PATH);
    if (!*command || !len || len + 9 >= MAX_PATH) return FALSE;
    wcscat(path, L"\\cmd.exe");
    if (swprintf(line, 4200, L"cmd.exe /d /s /c \"%ls\"", command) < 0) return FALSE;

    SECURITY_ATTRIBUTES inherit = {sizeof(inherit), NULL, TRUE};
    HANDLE reader = NULL, writer = NULL, job = CreateJobObjectW(NULL, NULL);
    STARTUPINFOW si = {0};
    PROCESS_INFORMATION pi = {0};
    DWORD error;
    BOOL ok = FALSE, assigned = FALSE;
    if (!job || !CreatePipe(&reader, &writer, &inherit, 0) ||
        !SetHandleInformation(reader, HANDLE_FLAG_INHERIT, 0)) goto cleanup;
    si.cb = sizeof(si);
    si.dwFlags = STARTF_USESTDHANDLES;
    si.hStdInput = CreateFileW(L"NUL", GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_WRITE,
                               &inherit, OPEN_EXISTING, 0, NULL);
    si.hStdOutput = si.hStdError = writer;
    if (si.hStdInput == INVALID_HANDLE_VALUE ||
        !CreateProcessW(path, line, NULL, NULL, TRUE, CREATE_NO_WINDOW | CREATE_SUSPENDED,
                        NULL, L"C:\\", &si, &pi)) goto cleanup;
    CloseHandle(writer);
    writer = NULL;
    /* Assign before the first instruction so timeout cleanup covers descendants. */
    assigned = AssignProcessToJobObject(job, pi.hProcess);
    if (assigned && ResumeThread(pi.hThread) != (DWORD)-1)
        ok = collect(pi.hProcess, reader, timeout_ms, out, capacity);

cleanup:
    error = GetLastError();
    if (pi.hProcess && (!assigned || !TerminateJobObject(job, ERROR_CANCELLED)))
        TerminateProcess(pi.hProcess, ERROR_CANCELLED);
    if (pi.hProcess) CloseHandle(pi.hProcess);
    if (pi.hThread) CloseHandle(pi.hThread);
    if (si.hStdInput && si.hStdInput != INVALID_HANDLE_VALUE) CloseHandle(si.hStdInput);
    if (reader) CloseHandle(reader);
    if (writer) CloseHandle(writer);
    if (job) CloseHandle(job);
    SetLastError(error);
    return ok;
}
