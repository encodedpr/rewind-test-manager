/* Runs only inside the test guest, on its own loopback interface. */
#define WIN32_LEAN_AND_MEAN
#include <winsock2.h>
#include <stdio.h>
#include <string.h>
#include "network_cases.h"

int rewind_udp(const char *name);
int rewind_connectex(int mode);

int main(int argc, char **argv)
{
    WSADATA data;
    const char *name;
    unsigned i;
    int passed;
    if (argc != 2)
        return 2;
    name = argv[1];
    if (!strcmp(name, "--list"))
    {
        for (i = 0; cases[i]; ++i)
            puts(cases[i]);
        return 0;
    }
    if (WSAStartup(MAKEWORD(2, 2), &data))
    {
        fputs("WSAStartup failed\n", stderr);
        return 2;
    }
    if (!strcmp(name, "CORE_17174"))
        passed = rewind_connectex(1);
    else if (!strcmp(name, "CORE_17174_refusal"))
        passed = rewind_connectex(2);
    else
        passed = rewind_udp(name);
    WSACleanup();
    printf("%s: 1 tests executed (0 marked as todo, %d failures), 0 skipped.\n", name, !passed);
    return !passed;
}
