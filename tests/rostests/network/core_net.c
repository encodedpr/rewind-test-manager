/* Temporary, read-only Win32 network checks on the two isolated test NICs. */
#define WIN32_LEAN_AND_MEAN
#include <winsock2.h>
#include <windows.h>
#include <iphlpapi.h>
#include <stdio.h>
#include <string.h>

void core_udp(void);
void core_status(const char *, const char *);

static IP_ADAPTER_INFO wan;

static int address(void)
{
    static const BYTE mac[] = {0x52, 0x54, 0, 0x62, 0, 1};
    IP_ADAPTER_INFO list[8], *a;
    ULONG size = sizeof(list);
    if (GetAdaptersInfo(list, &size) == NO_ERROR)
    {
        for (a = list; a; a = a->Next)
            if (a->AddressLength == sizeof(mac) && !memcmp(a->Address, mac, sizeof(mac)))
            {
                wan = *a;
                return 1;
            }
    }
    return 0;
}

static int wait_lease(void)
{
    DWORD start = GetTickCount();
    do
    {
        if (address() && !strcmp(wan.IpAddressList.IpAddress.String, "192.0.2.1")
            && !strcmp(wan.IpAddressList.IpMask.String, "255.255.255.0"))
            return 1;
        Sleep(100);
    } while (GetTickCount() - start < 30000);
    return 0;
}

static int wait_link(int up)
{
    DWORD start = GetTickCount();
    MIB_IFROW row = {0};
    row.dwIndex = wan.Index;
    do
    {
        if (GetIfEntry(&row) == NO_ERROR &&
            (row.dwOperStatus == IF_OPER_STATUS_CONNECTED ||
             row.dwOperStatus == IF_OPER_STATUS_OPERATIONAL) == up)
            return 1;
        Sleep(50);
    } while (GetTickCount() - start < 15000);
    return 0;
}

static void snapshot(const char *phase)
{
    if (!address())
        return;
    printf("API phase=%s ip=%s mask=%s dhcp=%lu\n", phase, wan.IpAddressList.IpAddress.String,
           wan.IpAddressList.IpMask.String, (unsigned long)wan.DhcpEnabled);
    core_status(wan.AdapterName, phase);
}

static int download(int trial)
{
    static const char request[] = "GET /file HTTP/1.0\r\nHost: 192.0.2.10\r\n\r\n";
    struct sockaddr_in dst = {0};
    char data[8192];
    int n, total = 0;
    DWORD start = GetTickCount();
    SOCKET s = socket(AF_INET, SOCK_STREAM, IPPROTO_TCP);
    dst.sin_family = AF_INET;
    dst.sin_addr.s_addr = inet_addr("192.0.2.10");
    dst.sin_port = htons(80);
    if (s == INVALID_SOCKET)
        return 0;
    if (connect(s, (struct sockaddr *)&dst, sizeof(dst)) == 0 &&
        send(s, request, sizeof(request)-1, 0) == sizeof(request)-1)
    {
        while (GetTickCount() - start < 15000)
        {
            fd_set fds;
            struct timeval timeout = {1, 0};
            FD_ZERO(&fds);
            FD_SET(s, &fds);
            if (select(0, &fds, NULL, NULL, &timeout) <= 0)
                break;
            n = recv(s, data, sizeof(data), 0);
            if (n <= 0)
                break;
            total += n;
        }
    }
    closesocket(s);
    printf("HTTP trial=%d bytes=%d\n", trial, total);
    return total;
}

int main(int argc, char **argv)
{
    WSADATA wsa;
    int i;
    if (WSAStartup(MAKEWORD(2, 2), &wsa))
        return 1;
    if (argc == 2 && !strcmp(argv[1], "udp"))
    {
        core_udp();
        WSACleanup();
        return 0;
    }
    setvbuf(stdout, NULL, _IONBF, 0);
    puts("CORE_START");
    core_udp();
    if (!wait_lease())
        return 3;
    snapshot("before");
    puts("CYCLE");
    if (!wait_link(0))
        return 4;
    puts("DOWN");
    if (!wait_link(1))
        return 5;
    snapshot("first");
    if (!wait_lease())
        return 6;
    Sleep(800);
    snapshot("later");
    for (i = 1; i <= 3; ++i)
    {
        if (!download(i) || !wait_link(0))
            return 7;
        puts("DOWN");
        if (!wait_link(1) || !wait_lease())
            return 8;
        Sleep(500);
    }
    puts("CORE_DONE");
    WSACleanup();
    return 0;
}
