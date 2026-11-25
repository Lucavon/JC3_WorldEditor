#include "code_patch.h"

#include <Windows.h>

#include <cstring>

#include "log.h"

namespace jc3mod {
namespace {

uintptr_t ExeBase() { return reinterpret_cast<uintptr_t>(GetModuleHandleW(nullptr)); }

// 14 bytes: jmp qword ptr [rip+0]; dq target
void* AllocTrampolineNear(uintptr_t near_addr, void* target) {
    SYSTEM_INFO si;
    GetSystemInfo(&si);
    const uintptr_t gran = si.dwAllocationGranularity;
    const uintptr_t range = 0x7FF00000;  // stay inside rel32 reach with margin
    const uintptr_t lo = near_addr > range ? near_addr - range : gran;
    const uintptr_t hi = near_addr + range;
    // Walk outward from the exe in allocation-granularity steps, alternating below/above.
    for (uintptr_t step = gran; step < range; step += gran) {
        const uintptr_t cands[2] = {(near_addr - step) & ~(gran - 1), (near_addr + step) & ~(gran - 1)};
        for (uintptr_t cand : cands) {
            if (cand < lo || cand > hi) continue;
            void* p = VirtualAlloc(reinterpret_cast<void*>(cand), si.dwPageSize, MEM_RESERVE | MEM_COMMIT,
                                   PAGE_EXECUTE_READWRITE);
            if (!p) continue;
            auto b = static_cast<uint8_t*>(p);
            const uint8_t jmp[6] = {0xFF, 0x25, 0, 0, 0, 0};
            std::memcpy(b, jmp, 6);
            std::memcpy(b + 6, &target, 8);
            DWORD old;
            VirtualProtect(p, si.dwPageSize, PAGE_EXECUTE_READ, &old);
            FlushInstructionCache(GetCurrentProcess(), p, 14);
            return p;
        }
    }
    return nullptr;
}

}  // namespace

uintptr_t ExeAddress(uintptr_t va) { return ExeBase() + (va - kExeImageBase); }

bool ExeIsKnownBuild() {
    auto base = reinterpret_cast<const uint8_t*>(ExeBase());
    auto dos = reinterpret_cast<const IMAGE_DOS_HEADER*>(base);
    auto nt = reinterpret_cast<const IMAGE_NT_HEADERS*>(base + dos->e_lfanew);
    return nt->FileHeader.TimeDateStamp == kExeTimestamp;
}

bool RedirectCall(uintptr_t site_va, uintptr_t expected_target_va, void* replacement, void** original) {
    if (!ExeIsKnownBuild()) {
        LOG("code_patch: unknown JustCause3.exe build, not patching 0x%llx", static_cast<unsigned long long>(site_va));
        return false;
    }
    auto site = reinterpret_cast<uint8_t*>(ExeAddress(site_va));
    const uintptr_t expected = ExeAddress(expected_target_va);
    int32_t rel;
    std::memcpy(&rel, site + 1, 4);
    const uintptr_t current = reinterpret_cast<uintptr_t>(site) + 5 + rel;
    if (site[0] != 0xE8 || current != expected) {
        LOG("code_patch: 0x%llx is not 'call 0x%llx' (byte %02x, target %p), not patching",
            static_cast<unsigned long long>(site_va), static_cast<unsigned long long>(expected_target_va), site[0],
            reinterpret_cast<void*>(current));
        return false;
    }
    void* tramp = AllocTrampolineNear(reinterpret_cast<uintptr_t>(site), replacement);
    if (!tramp) {
        LOG("code_patch: no memory within +-2 GB of 0x%llx for a trampoline", static_cast<unsigned long long>(site_va));
        return false;
    }
    const int64_t new_rel = static_cast<int64_t>(reinterpret_cast<uintptr_t>(tramp)) -
                            static_cast<int64_t>(reinterpret_cast<uintptr_t>(site) + 5);
    const int32_t rel32 = static_cast<int32_t>(new_rel);
    DWORD old;
    if (!VirtualProtect(site + 1, 4, PAGE_EXECUTE_READWRITE, &old)) return false;
    *original = reinterpret_cast<void*>(current);  // set before the call can reach the replacement
    std::memcpy(site + 1, &rel32, 4);
    VirtualProtect(site + 1, 4, old, &old);
    FlushInstructionCache(GetCurrentProcess(), site, 5);
    LOG("code_patch: call at 0x%llx -> %p (trampoline %p), original %p", static_cast<unsigned long long>(site_va),
        replacement, tramp, *original);
    return true;
}

bool PatchBytes(uintptr_t va, const void* expected, const void* replacement, size_t size) {
    if (!ExeIsKnownBuild()) {
        LOG("code_patch: unknown JustCause3.exe build, not patching 0x%llx", static_cast<unsigned long long>(va));
        return false;
    }
    auto p = reinterpret_cast<uint8_t*>(ExeAddress(va));
    if (std::memcmp(p, expected, size) != 0) {
        LOG("code_patch: unexpected bytes at 0x%llx, not patching", static_cast<unsigned long long>(va));
        return false;
    }
    DWORD old;
    if (!VirtualProtect(p, size, PAGE_EXECUTE_READWRITE, &old)) return false;
    std::memcpy(p, replacement, size);
    VirtualProtect(p, size, old, &old);
    FlushInstructionCache(GetCurrentProcess(), p, size);
    LOG("code_patch: patched %zu bytes at 0x%llx", size, static_cast<unsigned long long>(va));
    return true;
}

}  // namespace jc3mod
