// Feature "file_log": log the game's file opens that match a filter (diagnostic).
//
// The exe imports CreateFileW and CreateFileA from KERNEL32; both IAT slots are redirected. The real
// targets come from GetProcAddress, so the hook works whether or not the loader has bound the slots yet.
//
// The same hooks serve [terrain_diag] shader_dir: opens of *.shader_bundle are redirected to the file of the same name
// in that folder (relative to the game root) when it exists, so debug shaders can replace the game's without touching
// its files (tools/re/blend/debug_bundle.py). One feature owns the IAT slots; two hooks on one slot would not chain.
#include "features/file_log.h"

#include <Windows.h>

#include <cwchar>

#include "config.h"
#include "iat_hook.h"
#include "log.h"

namespace jc3mod::features::file_log {
namespace {

using PFN_CreateFileW = HANDLE(WINAPI*)(LPCWSTR, DWORD, DWORD, LPSECURITY_ATTRIBUTES, DWORD, DWORD, HANDLE);
using PFN_CreateFileA = HANDLE(WINAPI*)(LPCSTR, DWORD, DWORD, LPSECURITY_ATTRIBUTES, DWORD, DWORD, HANDLE);

PFN_CreateFileW g_createW = nullptr;
PFN_CreateFileA g_createA = nullptr;

bool Matches(const wchar_t* path, const wchar_t* filter) {
    if (!path || !filter[0]) return false;
    const size_t n = wcslen(filter);
    for (const wchar_t* p = path; *p; ++p) {
        if (_wcsnicmp(p, filter, n) == 0) return true;
    }
    return false;
}

void Report(const wchar_t* path, HANDLE h) {
    const Config::FileLog c = config::Get().file_log;
    if (c.enabled && Matches(path, c.filter)) {
        LOG("file_log: open %ls -> %s", path, h == INVALID_HANDLE_VALUE ? "FAILED" : "ok");
    }
}

// [terrain_diag] shader_dir: the replacement path for a *.shader_bundle open, or `name` itself.
const wchar_t* RedirectShaderBundle(const wchar_t* name, wchar_t* buf, size_t buf_len) {
    const wchar_t* dir = config::Get().terrain_diag.shader_dir;
    if (!name || !dir[0]) return name;
    static const wchar_t kExt[] = L".shader_bundle";
    const size_t n = wcslen(name), e = wcslen(kExt);
    if (n < e || _wcsicmp(name + n - e, kExt) != 0) return name;
    const wchar_t* base = name;
    for (const wchar_t* p = name; *p; ++p)
        if (*p == L'\\' || *p == L'/') base = p + 1;
    wchar_t root[MAX_PATH];
    DWORD len = GetModuleFileNameW(nullptr, root, MAX_PATH);
    while (len && root[len - 1] != L'\\' && root[len - 1] != L'/') --len;
    root[len] = 0;
    swprintf(buf, buf_len, L"%ls%ls\\%ls", root, dir, base);
    if (GetFileAttributesW(buf) == INVALID_FILE_ATTRIBUTES) {
        LOG("terrain_diag: no %ls, keeping %ls", buf, name);
        return name;
    }
    LOG("terrain_diag: shader bundle %ls -> %ls", name, buf);
    return buf;
}

HANDLE WINAPI CreateFileWHook(LPCWSTR name, DWORD access, DWORD share, LPSECURITY_ATTRIBUTES sa, DWORD disp,
                              DWORD flags, HANDLE tmpl) {
    wchar_t redirected[MAX_PATH * 2];
    name = RedirectShaderBundle(name, redirected, MAX_PATH * 2);
    HANDLE h = g_createW(name, access, share, sa, disp, flags, tmpl);
    Report(name, h);
    return h;
}

HANDLE WINAPI CreateFileAHook(LPCSTR name, DWORD access, DWORD share, LPSECURITY_ATTRIBUTES sa, DWORD disp,
                              DWORD flags, HANDLE tmpl) {
    wchar_t wide[MAX_PATH * 2];
    if (name && MultiByteToWideChar(CP_ACP, 0, name, -1, wide, MAX_PATH * 2)) {
        wchar_t redirected[MAX_PATH * 2];
        const wchar_t* target = RedirectShaderBundle(wide, redirected, MAX_PATH * 2);
        if (target != wide) {
            HANDLE h = g_createW(target, access, share, sa, disp, flags, tmpl);
            Report(target, h);
            return h;
        }
    }
    HANDLE h = g_createA(name, access, share, sa, disp, flags, tmpl);
    if (name) Report(wide, h);
    return h;
}

}  // namespace

void Install() {
    HMODULE k32 = GetModuleHandleW(L"kernel32.dll");
    g_createW = reinterpret_cast<PFN_CreateFileW>(GetProcAddress(k32, "CreateFileW"));
    g_createA = reinterpret_cast<PFN_CreateFileA>(GetProcAddress(k32, "CreateFileA"));
    HMODULE exe = GetModuleHandleW(nullptr);
    const bool w = g_createW && HookIat(exe, "KERNEL32.dll", "CreateFileW", reinterpret_cast<void*>(&CreateFileWHook));
    const bool a = g_createA && HookIat(exe, "KERNEL32.dll", "CreateFileA", reinterpret_cast<void*>(&CreateFileAHook));
    LOG("file_log: CreateFileW %s, CreateFileA %s", w ? "hooked" : "NOT hooked", a ? "hooked" : "NOT hooked");
}

}  // namespace jc3mod::features::file_log
