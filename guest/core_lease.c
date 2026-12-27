/* CORE-18348: compare DHCP epoch seconds and guest-local clock conversions. */
#define WIN32_LEAN_AND_MEAN
#define _WIN32_WINNT 0x0502
#include <winsock2.h>
#include <iphlpapi.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#define UNIX_EPOCH 116444736000000000ULL
#define TICKS_PER_SEC 10000000ULL

static LONG read_dword(HKEY key, const char *name, DWORD *out)
{
    DWORD type, value, size = sizeof(value);
    LONG rc = RegQueryValueExA(key, name, NULL, &type, (BYTE *)&value, &size);
    if (rc)
        return rc;
    if (type != REG_DWORD || size != sizeof(value))
        return ERROR_INVALID_DATA;
    *out = value;
    return ERROR_SUCCESS;
}

static int crt_time(DWORD seconds, char *out)
{
    time_t stamp = (time_t)seconds;
    struct tm *t = localtime(&stamp);
    if (!t || !strftime(out, 32, "%Y-%m-%dT%H:%M:%S", t))
    {
        strcpy(out, "-");
        return -1;
    }
    return t->tm_isdst;
}

static void format_time(char *out, const SYSTEMTIME *t)
{
    snprintf(out, 32, "%04u-%02u-%02uT%02u:%02u:%02u", t->wYear, t->wMonth,
             t->wDay, t->wHour, t->wMinute, t->wSecond);
}

static void report_time(const char *sample, DWORD seconds)
{
    /* W. Europe: last Sunday of March at 02:00 and October at 03:00. */
    TIME_ZONE_INFORMATION west = {0};
    SYSTEMTIME utc, local;
    ULARGE_INTEGER ticks;
    FILETIME file;
    char base[32] = "-", system[32] = "-", western[32] = "-";
    char crt[32], controlled[32] = "-", saved[256] = "TZ=";
    const char *tz;
    int dst = crt_time(seconds, crt), controlled_dst = -1;

    west.Bias = -60;
    west.DaylightBias = -60;
    west.DaylightDate.wMonth = 3;
    west.StandardDate.wMonth = 10;
    west.DaylightDate.wDay = west.StandardDate.wDay = 5;
    west.DaylightDate.wHour = 2;
    west.StandardDate.wHour = 3;
    ticks.QuadPart = UNIX_EPOCH + seconds * TICKS_PER_SEC;
    file.dwLowDateTime = ticks.LowPart;
    file.dwHighDateTime = ticks.HighPart;
    if (FileTimeToSystemTime(&file, &utc))
    {
        format_time(base, &utc);
        if (SystemTimeToTzSpecificLocalTime(NULL, &utc, &local))
        {
            char date[128], clock[64];
            format_time(system, &local);
            if (GetDateFormatA(LOCALE_USER_DEFAULT, DATE_LONGDATE, &local, NULL, date, sizeof(date)) &&
                GetTimeFormatA(LOCALE_USER_DEFAULT, 0, &local, NULL, clock, sizeof(clock)))
                printf("DISPLAY %s %s %s\n", sample, date, clock);
        }
        if (SystemTimeToTzSpecificLocalTime(&west, &utc, &local))
            format_time(western, &local);
    }

    /* Only the probe process sees TZ. The CRT uses its own transition rules. */
    tz = getenv("TZ");
    if (!tz || strlen(tz) < sizeof(saved) - 3)
    {
        if (tz)
            strcat(saved, tz);
        if (!_putenv("TZ=CET-1CEST"))
        {
            /* A named TZ preserves the previous CRT bias, including zero on UTC guests. */
            long saved_bias = _dstbias;
            _dstbias = -3600;
            _tzset();
            controlled_dst = crt_time(seconds, controlled);
            if (_putenv(saved))
                controlled_dst = -1;
            _tzset();
            _dstbias = saved_bias;
        }
    }
    printf("TZ sample=%s utc=%s crt=%s system=%s western=%s dst=%d controlled=%s controlled_dst=%d\n",
           sample, base, crt, system, western, dst, controlled, controlled_dst);
}

void probe_lease(void)
{
    IP_ADAPTER_INFO list[8], *a = NULL;
    ULONG size = sizeof(list);
    DWORD obtained = 0, expires = 0, reg_obtained = 0, reg_expires = 0, now;
    FILETIME file;
    ULARGE_INTEGER ticks;
    LONG rc = GetAdaptersInfo(list, &size);

    if (!rc)
    {
        for (a = list; a; a = a->Next)
            if (!strcmp(a->IpAddressList.IpAddress.String, "192.0.2.1"))
                break;
        if (!a)
            rc = ERROR_NOT_FOUND;
    }
    if (a)
    {
        char path[512];
        HKEY key;
        obtained = (DWORD)a->LeaseObtained;
        expires = (DWORD)a->LeaseExpires;
        snprintf(path, sizeof(path), "SYSTEM\\CurrentControlSet\\Services\\Tcpip\\Parameters\\Interfaces\\%s",
                 a->AdapterName);
        rc = RegOpenKeyExA(HKEY_LOCAL_MACHINE, path, 0, KEY_QUERY_VALUE, &key);
        if (!rc)
        {
            LONG end;
            rc = read_dword(key, "LeaseObtainedTime", &reg_obtained);
            end = read_dword(key, "LeaseTerminatesTime", &reg_expires);
            if (!rc)
                rc = end;
            RegCloseKey(key);
        }
    }
    GetSystemTimeAsFileTime(&file);
    ticks.LowPart = file.dwLowDateTime;
    ticks.HighPart = file.dwHighDateTime;
    now = (DWORD)((ticks.QuadPart - UNIX_EPOCH) / TICKS_PER_SEC);
    printf("LEASE ip=%s obtained=%lu expires=%lu reg_obtained=%lu reg_expires=%lu now=%lu error=%ld\n",
           a ? a->IpAddressList.IpAddress.String : "-", obtained, expires, reg_obtained,
           reg_expires, now, rc);
    if (a)
    {
        report_time("obtained", obtained);
        report_time("expires", expires);
    }
    /* Mid-season samples avoid differences between US and European cutovers. */
    report_time("winter", 1705320000); /* 2024-01-15 12:00 UTC */
    report_time("summer", 1721044800); /* 2024-07-15 12:00 UTC */
    report_time("pre_jump", 1711845000); /* 2024-03-31 00:30 UTC */
    report_time("post_jump", 1711848600);
    fflush(stdout);
}
