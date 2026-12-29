/* Guest loopback probes for CORE-17521 and CORE-17526. */
#define WIN32_LEAN_AND_MEAN
#include <winsock2.h>
#include <stdio.h>
#include <string.h>

enum operation { CONNECTED_SEND, VECTOR_SEND, VECTOR_RECV, ASYNC_SEND };

static DWORD completed, transferred, completion_error;

static void CALLBACK complete(DWORD error, DWORD bytes, WSAOVERLAPPED *ov, DWORD flags)
{
    (void)ov;
    (void)flags;
    transferred = bytes;
    completion_error = error;
    ++completed;
}

static int probe(const char *name, enum operation op, int variant, int control_ok)
{
    char payload[] = "ABCDEFGH";
    char first[8] = "ABC", last[] = "DEFGH";
    char data[16] = {0}, tail[5] = {0};
    WSABUF out[] = {{3, first}, {5, last}};
    WSABUF in[] = {{3, data}, {5, tail}};
    SOCKET rx = INVALID_SOCKET, tx = INVALID_SOCKET;
    struct sockaddr_in dst = {0}, src = {0}, sender = {0};
    int senderlen = sizeof(sender), address_ok = 0;
    int dstlen = sizeof(dst), srclen = sizeof(src);
    DWORD count = 0, flags = 0;
    u_long nonblocking = 1;
    fd_set readers;
    struct timeval timeout = {2, 0};
    int setup_err = 0, send_err = 0, recv_err = 0;
    int sent = -1, received = -1, ready, i, ok;
    const char *status;

    dst.sin_family = AF_INET;
    dst.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    rx = socket(AF_INET, SOCK_DGRAM, IPPROTO_UDP);
    if (rx == INVALID_SOCKET ||
        bind(rx, (struct sockaddr *)&dst, dstlen) == SOCKET_ERROR ||
        getsockname(rx, (struct sockaddr *)&dst, &dstlen) == SOCKET_ERROR ||
        ioctlsocket(rx, FIONBIO, &nonblocking) == SOCKET_ERROR)
        goto setup_failed;

    tx = socket(AF_INET, SOCK_DGRAM, IPPROTO_UDP);
    if (tx == INVALID_SOCKET ||
        ((op == CONNECTED_SEND || op == ASYNC_SEND) &&
         connect(tx, (struct sockaddr *)&dst, dstlen) == SOCKET_ERROR) ||
        ioctlsocket(tx, FIONBIO, &nonblocking) == SOCKET_ERROR)
        goto setup_failed;

    if (variant == 2)
        in[1].len = 4; /* one byte short */
    if (op == ASYNC_SEND)
    {
        WSAOVERLAPPED ov = {0};
        DWORD start = GetTickCount();
        ov.hEvent = WSACreateEvent();
        if (!ov.hEvent)
            goto setup_failed;
        if (WSASendTo(tx, out, 2, &count, 0, NULL, 0, &ov, complete) == 0 ||
            WSAGetLastError() == WSA_IO_PENDING)
        {
            while (!completed && GetTickCount() - start < 2000)
                SleepEx(50, TRUE);
            if (!completed)
            {
                puts("UDP case=async_null status=TIMEOUT");
                fflush(stdout);
                ExitProcess(9);
            }
            if (completed == 1 && !completion_error)
                sent = (int)transferred;
        }
        WSACloseEvent(ov.hEvent);
    }
    else if (op == VECTOR_SEND)
    {
        if (!variant)
        {
            out[0].buf = payload;
            out[0].len = 8;
        }
        if (WSASendTo(tx, out, variant ? 2 : 1, &count, 0, (struct sockaddr *)&dst,
                      dstlen, NULL, NULL) == 0)
            sent = (int)count;
    }
    else if (op == CONNECTED_SEND && variant)
        sent = sendto(tx, payload, 8, 0, NULL, 0);
    else
        sent = sendto(tx, payload, 8, 0, (struct sockaddr *)&dst, dstlen);
    if (sent == SOCKET_ERROR)
        send_err = WSAGetLastError();

    FD_ZERO(&readers);
    FD_SET(rx, &readers);
    ready = select(0, &readers, NULL, NULL, &timeout);
    if (ready <= 0)
        recv_err = ready == 0 ? WSAETIMEDOUT : WSAGetLastError();
    else
    {
        if (op == VECTOR_RECV)
        {
            if (!variant)
                in[0].len = 8;
            count = 0;
            if (WSARecvFrom(rx, in, variant ? 2 : 1, &count, &flags,
                            (struct sockaddr *)&src, &srclen, NULL, NULL) == 0)
            {
                received = (int)count;
                if (variant)
                    memcpy(data + 3, tail, sizeof(tail));
            }
        }
        else
            received = recvfrom(rx, data, sizeof(data), 0, (struct sockaddr *)&src, &srclen);
        if (received == SOCKET_ERROR)
            recv_err = WSAGetLastError();
    }
    address_ok = getsockname(tx, (struct sockaddr *)&sender, &senderlen) == 0 &&
                 srclen == sizeof(src) && src.sin_family == AF_INET &&
                 src.sin_addr.s_addr == dst.sin_addr.s_addr && src.sin_port == sender.sin_port;
    goto report;

setup_failed:
    setup_err = WSAGetLastError();
report:
    if (tx != INVALID_SOCKET)
        closesocket(tx);
    if (rx != INVALID_SOCKET)
        closesocket(rx);
    ok = sent == 8 && received == 8 && address_ok && !memcmp(data, payload, 8);
    if (variant == 2)
        ok = sent == 8 && received == -1 && recv_err == WSAEMSGSIZE && address_ok;
    status = setup_err ? "SETUP_ERROR" : !control_ok || (!variant && !ok) ? "CONTROL_ERROR" :
             ok ? "PASS" : "FAIL";
    printf("UDP case=%s status=%s setup_err=%d sent=%d send_err=%d received=%d recv_err=%d peer=%d data=",
           name, status, setup_err, sent, send_err, received, recv_err, address_ok);
    if (received <= 0)
        putchar('-');
    for (i = 0; i < received && i < (int)sizeof(data); i++)
        printf("%02X", (unsigned char)data[i]);
    putchar('\n');
    fflush(stdout);
    return ok;
}

static int no_peer(void)
{
    SOCKET s = socket(AF_INET, SOCK_DGRAM, IPPROTO_UDP);
    int result, error;
    if (s == INVALID_SOCKET)
        return 0;
    result = sendto(s, "x", 1, 0, NULL, 0);
    error = result == SOCKET_ERROR ? WSAGetLastError() : 0;
    printf("UDP case=no_peer sent=%d send_err=%d\n", result, error);
    closesocket(s);
    return result == SOCKET_ERROR && error == WSAENOTCONN;
}

int rewind_udp(const char *name)
{
    if (!strcmp(name, "CORE_17521"))
        return probe("sendto_control", CONNECTED_SEND, 0, 1) &&
               probe("sendto_null", CONNECTED_SEND, 1, 1);
    if (!strcmp(name, "CORE_17521_no_peer"))
        return no_peer();
    if (!strcmp(name, "CORE_17521_async"))
        return probe("async_null", ASYNC_SEND, 1, 1);
    if (!strcmp(name, "CORE_17526_send"))
        return probe("wsasendto_control", VECTOR_SEND, 0, 1) &&
               probe("wsasendto_multi", VECTOR_SEND, 1, 1);
    if (!strcmp(name, "CORE_17526_recv"))
        return probe("wsarecvfrom_control", VECTOR_RECV, 0, 1) &&
               probe("wsarecvfrom_multi", VECTOR_RECV, 1, 1);
    if (!strcmp(name, "CORE_17526_short"))
        return probe("wsarecvfrom_short", VECTOR_RECV, 2, 1);
    return 0;
}

void core_udp(void)
{
    int control = probe("sendto_control", CONNECTED_SEND, 0, 1);
    probe("sendto_null", CONNECTED_SEND, 1, control);
    control = probe("wsasendto_control", VECTOR_SEND, 0, 1);
    probe("wsasendto_multi", VECTOR_SEND, 1, control);
    control = probe("wsarecvfrom_control", VECTOR_RECV, 0, 1);
    probe("wsarecvfrom_multi", VECTOR_RECV, 1, control);
    probe("wsarecvfrom_short", VECTOR_RECV, 2, control);
    no_peer();
    probe("async_null", ASYNC_SEND, 1, 1);
}
