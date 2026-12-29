/* Disposable two-NIC lab only. Serve one synthetic client for one exchange. */
#define WIN32_LEAN_AND_MEAN
#define _WIN32_WINNT 0x0502
#include <winsock2.h>
#include <ws2tcpip.h>
#include <iphlpapi.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static const unsigned char lan[] = {2, 0, 0, 0x61, 0, 0x10};
static const unsigned char wan[] = {2, 0, 0, 0x62, 0, 0x10};
static const unsigned char server[] = {192, 168, 50, 1};
static const unsigned char assigned[] = {192, 168, 50, 100};

static int role(ULONG ip)
{
    return ip == inet_addr("192.168.50.1") ? 1 : ip == inet_addr("192.0.2.1") ? 2 : 0;
}

static void enumerate(SOCKET s)
{
    INTERFACE_INFO list[16];
    DWORD bytes = 0;
    int flags[] = {0x10, 0x14};
    unsigned i, links = 0;
    int rc = WSAIoctl(s, SIO_GET_INTERFACE_LIST, NULL, 0, list, sizeof(list), &bytes,
                      NULL, NULL);
    if (!rc && bytes <= sizeof(list))
        for (i = 0; i < bytes / sizeof(list[0]); ++i)
            links |= role(list[i].iiAddress.AddressIn.sin_addr.s_addr);
    printf("IFLIST error=%d links=%u\n", rc ? WSAGetLastError() : 0, links);

    for (i = 0; i < 2; ++i)
    {
        IP_ADAPTER_ADDRESSES *a, *buf;
        IP_ADAPTER_UNICAST_ADDRESS *un;
        ULONG len = 32768;
        buf = malloc(len);
        if (!buf)
            return;
        links = 0;
        rc = GetAdaptersAddresses(AF_INET, flags[i], NULL, buf, &len);
        if (!rc)
            for (a = buf; a; a = a->Next)
                for (un = a->FirstUnicastAddress; un; un = un->Next)
                {
                    struct sockaddr_in *addr = (struct sockaddr_in *)un->Address.lpSockaddr;
                    if (addr && addr->sin_family == AF_INET)
                        links |= role(addr->sin_addr.s_addr);
                }
        printf("GAA flags=%x error=%d links=%u\n", flags[i], rc, links);
        free(buf);
    }
}

/* This fixed client sets the broadcast bit and asks for one predefined address. */
static int message(const unsigned char *p, int n)
{
    int pos = 240, type = 0, requested = 0, selected = 0;
    if (n < 244 || p[0] != 1 || p[1] != 1 || p[2] != 6 || !(p[10] & 0x80) ||
        memcmp(p+236, "\x63\x82\x53\x63", 4))
        return 0;
    while (pos < n)
    {
        int key = p[pos++], size;
        if (!key)
            continue;
        if (key == 255)
            return type == 1 || (type == 3 && requested && selected) ? type : 0;
        if (pos == n)
            break;
        size = p[pos++];
        if (size > n-pos)
            break;
        if (key == 53 && size == 1)
            type = p[pos];
        if (key == 50 && size == 4)
            requested = !memcmp(p+pos, assigned, 4);
        if (key == 54 && size == 4)
            selected = !memcmp(p+pos, server, 4);
        pos += size;
    }
    return 0;
}

static void serve(int bound)
{
    SOCKET s = socket(AF_INET, SOCK_DGRAM, IPPROTO_UDP);
    struct sockaddr_in local = {0}, peer, dst = {0};
    DWORD started;
    int one = 1, seen = 0;
    const char *mode = bound ? "lan" : "any";
    unsigned char xid[4] = {0};
    local.sin_family = dst.sin_family = AF_INET;
    local.sin_port = htons(67);
    local.sin_addr.s_addr = bound ? inet_addr("192.168.50.1") : INADDR_ANY;
    dst.sin_addr.s_addr = INADDR_BROADCAST;
    dst.sin_port = htons(68);
    if (s == INVALID_SOCKET || setsockopt(s, SOL_SOCKET, SO_BROADCAST, (char *)&one, sizeof(one))
        || bind(s, (struct sockaddr *)&local, sizeof(local)))
    {
        printf("BIND mode=%s error=%d\n", mode, WSAGetLastError());
        goto done;
    }
    printf("BIND mode=%s error=0\n", mode);
    if (!bound)
        enumerate(s);
    printf("LISTEN mode=%s\n", mode);
    started = GetTickCount();
    while (GetTickCount() - started < (bound ? 7500u : 4000u))
    {
        unsigned char p[1024], reply[300] = {0};
        unsigned char options[] = {53,1,2,54,4,192,168,50,1,51,4,0,0,14,16,
                                   1,4,255,255,255,0,3,4,192,168,50,1,255};
        int len = sizeof(peer), n, type, from;
        struct timeval timeout = {0, 200000};
        fd_set reads;
        FD_ZERO(&reads);
        FD_SET(s, &reads);
        n = select(0, &reads, NULL, NULL, &timeout);
        if (n == 0)
            continue;
        if (n < 0 || (n = recvfrom(s, (char *)p, sizeof(p), 0, (struct sockaddr *)&peer, &len)) < 0)
        {
            printf("READ_ERROR mode=%s error=%d\n", mode, WSAGetLastError());
            break;
        }
        if (peer.sin_port != htons(68) || peer.sin_addr.s_addr != INADDR_ANY ||
            !(type = message(p,n)))
            continue;
        from = !memcmp(p+28, lan, 6) ? 1 : !memcmp(p+28, wan, 6) ? 2 : 0;
        if (!from)
            continue;
        printf("RX mode=%s link=%d type=%d\n", mode, from, type);
        if (!bound)
        {
            seen |= from;
            if (seen == 3)
                break;
            continue;
        }
        if (from != 1)
            continue;
        if (type == 1)
        {
            memcpy(xid, p+4, 4);
            seen = 1;
        }
        else if (!seen || memcmp(xid, p+4, 4))
            continue;
        memcpy(reply, p, 12);
        reply[0] = 2;
        memcpy(reply+16, assigned, 4);
        memcpy(reply+20, server, 4);
        memcpy(reply+28, lan, 6);
        memcpy(reply+236, p+236, 4);
        options[2] = type == 1 ? 2 : 5;
        memcpy(reply+240, options, sizeof(options));
        n = sendto(s, (char *)reply, sizeof(reply), 0, (struct sockaddr *)&dst, sizeof(dst));
        printf("TX type=%d bytes=%d error=%d\n", options[2], n, n < 0 ? WSAGetLastError() : 0);
        if (n < 0 || type == 3)
            break;
    }
done:
    if (s != INVALID_SOCKET)
        closesocket(s);
}

int main(void)
{
    WSADATA data;
    IP_ADAPTER_INFO adapters[8], *a;
    ULONG len = sizeof(adapters);
    int links = 0;
    setvbuf(stdout, NULL, _IONBF, 0);
    puts("CORE_START");
    if (WSAStartup(MAKEWORD(2,2), &data) || GetAdaptersInfo(adapters, &len))
        return 1;
    for (a = adapters; a; a = a->Next)
    {
        static const unsigned char mac[] = {0x52,0x54,0,0x61,0,1};
        if (a->AddressLength != 6 || memcmp(a->Address, mac, 3) ||
            a->Address[4] || a->Address[5] != 1)
            continue;
        int id = role(inet_addr(a->IpAddressList.IpAddress.String));
        if (id && a->Address[3] == 0x60 + id)
            links |= id;
    }
    if (links != 3)
        return 2;
    serve(0);
    Sleep(250);
    serve(1);
    WSACleanup();
    puts("CORE_DONE");
    return 0;
}
