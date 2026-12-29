/* Disposable Winsock probe. Both TCP endpoints stay on IPv4 loopback. */
#define WIN32_LEAN_AND_MEAN
#define _WIN32_WINNT 0x0502
#include <winsock2.h>
#include <mswsock.h>
#include <windows.h>
#include <stdio.h>
#include <string.h>

static char payload[] = "ABCDEFGH";

static int bind_local(SOCKET *s)
{
    struct sockaddr_in addr = {0};
    addr.sin_family = AF_INET;
    addr.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    *s = WSASocketW(AF_INET, SOCK_STREAM, IPPROTO_TCP, NULL, 0, WSA_FLAG_OVERLAPPED);
    if (*s == INVALID_SOCKET || bind(*s, (struct sockaddr *)&addr, sizeof(addr)))
        return WSAGetLastError();
    return 0;
}

static int readable(SOCKET s)
{
    struct timeval limit = {2, 0};
    fd_set readers;
    int ready;
    FD_ZERO(&readers);
    FD_SET(s, &readers);
    ready = select(0, &readers, NULL, NULL, &limit);
    return ready > 0 ? 0 : ready == 0 ? WSAETIMEDOUT : WSAGetLastError();
}

struct trial
{
    OVERLAPPED ov;
    struct sockaddr_in dst;
    DWORD bytes;
    int attempted, pending, connected, updated, peer, data;
};

static int attempt(LPFN_CONNECTEX connect_ex, struct trial *t, int listen_here)
{
    SOCKET server = INVALID_SOCKET, client = INVALID_SOCKET, accepted = INVALID_SOCKET;
    struct sockaddr_in peer = {0};
    int len = sizeof(t->dst), error, n, used = 0;
    char buf[sizeof(payload) - 1];
    u_long nonblocking = 1;
    DWORD wait;

    if ((error = bind_local(&server)) || (error = bind_local(&client)))
        goto done;
    if (getsockname(server, (struct sockaddr *)&t->dst, &len) ||
        (listen_here && (listen(server, 1) || ioctlsocket(server, FIONBIO, &nonblocking))))
        goto failed;
    if (len != sizeof(t->dst) || t->dst.sin_family != AF_INET || !t->dst.sin_port ||
        t->dst.sin_addr.s_addr != htonl(INADDR_LOOPBACK))
    {
        error = WSAEADDRNOTAVAIL;
        goto done;
    }

    t->ov.hEvent = WSACreateEvent();
    if (!t->ov.hEvent)
        goto failed;
    t->attempted = 1;
    if (!connect_ex(client, (struct sockaddr *)&t->dst, len,
                    listen_here ? payload : NULL, listen_here ? sizeof(buf) : 0,
                    &t->bytes, &t->ov))
    {
        error = WSAGetLastError();
        if (error != WSA_IO_PENDING)
            goto done;
        t->pending = 1;
        wait = WaitForSingleObject(t->ov.hEvent, 5000);
        if (wait != WAIT_OBJECT_0)
        {
            error = wait == WAIT_TIMEOUT ? WSAETIMEDOUT : (int)GetLastError();
            goto done;
        }
    }
    if (!GetOverlappedResult((HANDLE)client, &t->ov, &t->bytes, FALSE))
    {
        error = GetLastError();
        goto done;
    }
    t->connected = 1;
    error = 0;
    if (!listen_here)
        goto done;

    if (setsockopt(client, SOL_SOCKET, SO_UPDATE_CONNECT_CONTEXT, NULL, 0))
        goto failed;
    t->updated = 1;
    len = sizeof(peer);
    if (getpeername(client, (struct sockaddr *)&peer, &len))
        goto failed;
    t->peer = len == sizeof(peer) && peer.sin_family == AF_INET &&
              peer.sin_addr.s_addr == t->dst.sin_addr.s_addr && peer.sin_port == t->dst.sin_port;

    if ((error = readable(server)))
        goto done;
    accepted = accept(server, NULL, NULL);
    if (accepted == INVALID_SOCKET || ioctlsocket(accepted, FIONBIO, &nonblocking))
        goto failed;
    while (used < (int)sizeof(buf))
    {
        if ((error = readable(accepted)))
            goto done;
        n = recv(accepted, buf + used, sizeof(buf) - used, 0);
        if (n == SOCKET_ERROR)
            goto failed;
        if (!n)
            break;
        used += n;
    }
    t->data = used == sizeof(buf) && !memcmp(buf, payload, sizeof(buf));
    goto done;

failed:
    error = WSAGetLastError();
done:
    if (accepted != INVALID_SOCKET)
        closesocket(accepted);
    if (client != INVALID_SOCKET)
        closesocket(client);
    if (server != INVALID_SOCKET)
        closesocket(server);
    if (t->ov.hEvent)
        WSACloseEvent(t->ov.hEvent);
    return error;
}

int rewind_connectex(int mode)
{
    /* Keep the OVERLAPPED and payload alive even if a timed-out I/O completes late. */
    static struct trial good, bad;
    SOCKET s = INVALID_SOCKET;
    GUID guid = WSAID_CONNECTEX;
    LPFN_CONNECTEX connect_ex = NULL;
    DWORD size = 0;
    int error = bind_local(&s), extension = 0, refusal = 0;

    if (!error)
    {
        if (WSAIoctl(s, SIO_GET_EXTENSION_FUNCTION_POINTER, &guid, sizeof(guid),
                     &connect_ex, sizeof(connect_ex), &size, NULL, NULL))
            error = WSAGetLastError();
        else if (!connect_ex || size != sizeof(connect_ex))
            error = ERROR_INVALID_DATA;
        else
        {
            extension = 1;
            if (mode != 2)
                error = attempt(connect_ex, &good, 1);
            if (mode != 1)
                refusal = attempt(connect_ex, &bad, 0);
        }
    }
    if (s != INVALID_SOCKET)
        closesocket(s);
    printf("CONNECTEX extension=%d pending=%d connected=%d bytes=%lu data=%d updated=%d "
           "peer=%d refused=%d error=%d refusal_error=%d\n",
           extension, good.pending, good.connected, good.bytes, good.data, good.updated,
           good.peer, bad.attempted && (refusal == ERROR_CONNECTION_REFUSED || refusal == WSAECONNREFUSED),
           error, refusal);
    fflush(stdout);
    if (mode == 2)
        return bad.attempted && (refusal == ERROR_CONNECTION_REFUSED || refusal == WSAECONNREFUSED);
    return !error && extension && good.connected && good.bytes == 8 && good.data && good.updated && good.peer;
}

void probe_connectex(void)
{
    rewind_connectex(0);
}
