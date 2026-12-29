/* Internal interface of the desktop client. All sizes count elements, including NUL. */
#pragma once
#include <windows.h>

int clipboard_command(const char *command, char *reply, size_t capacity);
void application_command(char *command, char *reply, size_t capacity);
void send_file(const WCHAR *path);

BOOL number(const WCHAR *s, int min, int max, int *out);
BOOL activate(HWND window);
BOOL window_action(DWORD pid, const WCHAR *class_name, const WCHAR *action,
                   const WCHAR *value, WCHAR *out, size_t capacity);
BOOL dialog_action(DWORD pid, int id, const WCHAR *action, const WCHAR *value,
                   WCHAR *out, size_t capacity);
BOOL system_info(const WCHAR *key, const WCHAR *value, WCHAR *out, size_t capacity);
BOOL list_directory(const WCHAR *path, WCHAR *out, size_t capacity);
BOOL list_objects(const WCHAR *path, WCHAR *out, size_t capacity);
BOOL shell(const WCHAR *command, DWORD timeout_ms, WCHAR *out, size_t capacity);
