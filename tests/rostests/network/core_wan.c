/* Temporary two-link QEMU guest probe. No persistent configuration. */
#define WIN32_LEAN_AND_MEAN
#define _WIN32_WINNT 0x0502
#include <winsock2.h>
#include <iphlpapi.h>
#include <windns.h>
#include <stdio.h>
#include <string.h>

void core_udp(void);
void probe_lease(void);
void probe_connectex(void);

static int lab_adapter(void)
{
    static const BYTE mac[] = {0x52,0x54,0,0x62,0,1};
    IP_ADAPTER_INFO list[8], *a;
    ULONG len = sizeof(list);
    if (GetAdaptersInfo(list, &len))
        return 0;
    for (a = list; a; a = a->Next)
        if (a->AddressLength == sizeof(mac) && !memcmp(a->Address, mac, sizeof(mac)) &&
            !strcmp(a->IpAddressList.IpAddress.String, "192.0.2.1"))
        {
            BYTE storage[8192];
            MIB_IPFORWARDTABLE *table = (MIB_IPFORWARDTABLE *)storage;
            DWORD i, size = sizeof(storage), defaults = 0;
            if (GetIpForwardTable(table, &size, FALSE))
                return 0;
            for (i = 0; i < table->dwNumEntries; i++)
                if (!table->table[i].dwForwardDest && !table->table[i].dwForwardMask &&
                    table->table[i].dwForwardIfIndex == a->Index)
                    ++defaults;
            printf("WAN gateway=%s defaults=%lu\n", a->GatewayList.IpAddress.String, defaults);
            return 1;
        }
    return 0;
}

static void download(const char *ip)
{
    static const char header[] = "HTTP/1.0 200 OK\r\nContent-Length: 1048576\r\nConnection: close\r\n\r\n";
    struct sockaddr_in dst = {0};
    char request[128], data[4096];
    int size = sprintf(request, "GET /file HTTP/1.0\r\nHost: %s\r\n\r\n", ip);
    DWORD start = GetTickCount();
    int error = 0, total = 0, valid = 1, n, i, len = sizeof(error), exception = 0;
    const char *stage = "setup";
    u_long mode = 1;
    SOCKET s = socket(AF_INET, SOCK_STREAM, 0);
    dst.sin_family = AF_INET;
    dst.sin_addr.s_addr = inet_addr(ip);
    dst.sin_port = htons(80);
    if (s == INVALID_SOCKET || ioctlsocket(s, FIONBIO, &mode))
        goto failed;
    stage = "connect";
    if (connect(s, (struct sockaddr *)&dst, sizeof(dst)))
    {
        fd_set write, except;
        struct timeval timeout = {6, 0};
        if (WSAGetLastError() != WSAEWOULDBLOCK)
            goto failed;
        FD_ZERO(&write);
        FD_SET(s, &write);
        except = write;
        n = select(0, NULL, &write, &except, &timeout);
        if (!n)
        {
            error = WSAETIMEDOUT;
            goto done;
        }
        stage = "select";
        if (n < 0 || getsockopt(s, SOL_SOCKET, SO_ERROR, (char *)&error, &len))
            goto failed;
        stage = "connect";
        exception = FD_ISSET(s, &except) != 0;
        if (error || exception)
            goto done;
    }
    stage = "transfer";
    if (send(s, request, size, 0) != size)
        goto failed;
    while (GetTickCount() - start < 35000)
    {
        fd_set read;
        struct timeval timeout = {4, 0};
        FD_ZERO(&read);
        FD_SET(s, &read);
        n = select(0, &read, NULL, NULL, &timeout);
        if (!n)
            break;
        if (n < 0 || (n = recv(s, data, sizeof(data), 0)) < 0)
            goto failed;
        if (!n)
            goto done;
        for (i = 0; i < n; ++i, ++total)
            if (data[i] != (total < (int)sizeof(header)-1 ? header[total] : 'x'))
                valid = 0;
    }
    error = WSAETIMEDOUT;
    goto done;
failed:
    error = WSAGetLastError();
done:
    if (s != INVALID_SOCKET)
        closesocket(s);
    printf("TCP ip=%s bytes=%d valid=%d stage=%s exception=%d error=%d\n",
           ip, total, valid, stage, exception, error);
}

static void query(const char *name)
{
    DNS_RECORDA *records = NULL, *r;
    struct in_addr ip = {0};
    DNS_STATUS error = DnsQuery_A(name, DNS_TYPE_A, DNS_QUERY_WIRE_ONLY, NULL, &records, NULL);
    for (r = records; r; r = r->pNext)
        if (r->wType == DNS_TYPE_A)
        {
            ip.s_addr = r->Data.A.IpAddress;
            break;
        }
    printf("DNS name=%s error=%ld ip=%s\n", name, (long)error, inet_ntoa(ip));
    if (records)
        DnsRecordListFree(records, DnsFreeRecordList);
}

int main(int argc, char **argv)
{
    WSADATA data;
    setvbuf(stdout, NULL, _IONBF, 0);
    puts("CORE_START");
    if (WSAStartup(MAKEWORD(2,2), &data) || !lab_adapter())
        return 1;
    if (argc == 2 && !strcmp(argv[1], "renewed"))
    {
        probe_lease();
        query("configured.test.");
        download("198.51.100.21");
        download("203.0.113.20");
        WSACleanup();
        puts("CORE_DONE");
        return 0;
    }
    probe_lease();
    if (argc == 2 && !strcmp(argv[1], "lease"))
    {
        WSACleanup();
        puts("CORE_DONE");
        return 0;
    }
    core_udp();
    download("192.0.2.10");
    download("198.51.100.20");
    query("direct.test.");
    query("gateway.test.");
    query("wrongid.test.");
    query("question.test.");
    query("fallback.test.");
    probe_connectex();
    WSACleanup();
    puts("CORE_DONE");
    return 0;
}
