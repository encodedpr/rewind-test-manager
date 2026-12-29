/* Minimal Win32 stimuli for the two ahk_tests "Window title space" cases.
 * The controlling pytest reads the title through a separate process. */
#define WIN32_LEAN_AND_MEAN
#include <windows.h>

int WINAPI WinMain(HINSTANCE instance, HINSTANCE previous, LPSTR args, int show)
{
    (void)previous;
    (void)args;
#ifdef LITE
    HWND window = CreateWindowA("STATIC", "Hello, World | this is a space -> ",
                                 WS_OVERLAPPEDWINDOW, CW_USEDEFAULT, CW_USEDEFAULT,
                                 480, 160, NULL, NULL, instance, NULL);
#else
    HWND window = CreateWindowW(L"STATIC", L"Hello, World ",
                                 WS_OVERLAPPEDWINDOW, CW_USEDEFAULT, CW_USEDEFAULT,
                                 480, 160, NULL, NULL, instance, NULL);
#endif
    if (!window) return 1;
    ShowWindow(window, show);
    MSG msg;
    while (IsWindow(window) && GetMessageW(&msg, NULL, 0, 0) > 0)
        DispatchMessageW(&msg);
    return 0;
}
