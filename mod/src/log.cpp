#include "log.h"

#include <Windows.h>

#include <cstdarg>
#include <cstdio>
#include <string>

namespace jc3mod::log {
namespace {
FILE* g_file = nullptr;
SRWLOCK g_lock = SRWLOCK_INIT;
}  // namespace

void Init(const wchar_t* dir) {
    std::wstring path = std::wstring(dir) + L"\\jc3mod.log";
    // Keep the previous session's log (e.g. one that ended in a hang and a forced restart).
    MoveFileExW(path.c_str(), (std::wstring(dir) + L"\\jc3mod.prev.log").c_str(), MOVEFILE_REPLACE_EXISTING);
    AcquireSRWLockExclusive(&g_lock);
    g_file = _wfsopen(path.c_str(), L"w", _SH_DENYWR);
    ReleaseSRWLockExclusive(&g_lock);
}

void Write(const char* fmt, ...) {
    char line[1024];
    SYSTEMTIME t;
    GetLocalTime(&t);
    int n = snprintf(line, sizeof(line), "[%02d:%02d:%02d.%03d] ", t.wHour, t.wMinute, t.wSecond, t.wMilliseconds);
    va_list args;
    va_start(args, fmt);
    vsnprintf(line + n, sizeof(line) - n, fmt, args);
    va_end(args);

    AcquireSRWLockExclusive(&g_lock);
    if (g_file) {
        fputs(line, g_file);
        fputc('\n', g_file);
        fflush(g_file);
    }
    ReleaseSRWLockExclusive(&g_lock);
    OutputDebugStringA(line);
}

}  // namespace jc3mod::log
