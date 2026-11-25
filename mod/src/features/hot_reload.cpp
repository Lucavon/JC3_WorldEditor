// Feature "hot_reload": reload terrain stream patches from disk with a hotkey.
//
// The engine already has the mechanism (docs/hot-reload.md): PatchSystemReloadAllPatches pushes every
// loaded patch onto the patch system's "flagged for delete" vector (patch_system::kFlaggedBegin). The next
// PatchSystemUpdate evicts them, and the streamer loads them again (from dropzone, if present)
// because they're still in range. Retail calls it during new game/load.
//
// That vector is consumed by PatchSystemUpdate, so we push into it on the same thread, right before
// the update: the one call in CLandscapeManager::UpdatePatchSystem is redirected to UpdateHook. The
// hotkey thread only sets a flag.
#include "features/hot_reload.h"

#include <Windows.h>

#include <atomic>
#include <cstdio>

#include "code_patch.h"
#include "config.h"
#include "features/game_jobs.h"
#include "features/live_terrain.h"
#include "features/patch_system.h"
#include "log.h"

namespace jc3mod::features::hot_reload {
namespace {

// Retail addresses (docs/hot-reload.md).
constexpr uintptr_t kCallPatchSystemUpdate = 0x14034b57a;  // in CLandscapeManager::UpdatePatchSystem
constexpr uintptr_t kPatchSystemUpdate = 0x1410d4170;      // void (void* patch_system, const SPatchSystemUpdateDesc*)
constexpr uintptr_t kPatchSystemReloadAllPatches = 0x1410d3fa0;  // void (void* patch_system); its list: patch_system.h

using PFN_PatchSystemUpdate = void (*)(void*, const void*);
using PFN_PatchSystemReloadAllPatches = void (*)(void*);

PFN_PatchSystemUpdate g_origUpdate = nullptr;
PFN_PatchSystemReloadAllPatches g_reloadAll = nullptr;
std::atomic<bool> g_requested{false};
std::atomic<DWORD> g_updateThread{0};

std::atomic<bool> g_dumpRequested{false};
std::atomic<bool> g_ipcRequested{false};  // harness: ignores [hot_reload] enabled

// SPatchSystem / SPatchMap / SPatchHeader layouts: patch_system_layout.h (one definition; docs/hot-reload.md "Patch dump").
namespace ps_layout = jc3mod::patch_system;

// Logs every patch header of every patch map: lod, x, z, status, visibility bits (bit 0 main camera,
// 1-8 shadow cascades, 9-11 RSM, 12 reflection), user state. Runs on the patch-system thread.
void DumpPatches(void* patch_system) {
    auto ps = static_cast<uint8_t*>(patch_system);
    int maps = 0, patches = 0;
    for (size_t m = 0; m < ps_layout::kMapCount; ++m) {
        uint8_t* map = ps + ps_layout::kPsMaps + m * ps_layout::kMapSize;
        const uint32_t name = *reinterpret_cast<uint32_t*>(map + ps_layout::kMapName);
        auto headers = *reinterpret_cast<uint8_t**>(map + ps_layout::kMapHeaders);
        const uint16_t pool = *reinterpret_cast<uint16_t*>(map + ps_layout::kMapPool);
        if (!name || !headers || !pool) continue;
        ++maps;
        LOG("patch_dump: map %zu name %08x lod %u pool %u", m, name, *reinterpret_cast<uint32_t*>(map + ps_layout::kMapLod), pool);
        for (uint16_t i = 0; i < pool; ++i) {
            uint8_t* h = headers + size_t(i) * ps_layout::kHdrSize;
            const uint16_t status = *reinterpret_cast<uint16_t*>(h + ps_layout::kHdrStatus);
            if (!status) continue;
            ++patches;
            LOG("patch_dump:   lod %2u x %3d z %3d status %04x vis %04x user %02x occludee %04x", h[ps_layout::kHdrLod],
                *reinterpret_cast<int16_t*>(h + ps_layout::kHdrX), *reinterpret_cast<int16_t*>(h + ps_layout::kHdrZ), status,
                *reinterpret_cast<uint16_t*>(h + ps_layout::kHdrVis), h[ps_layout::kHdrUser],
                *reinterpret_cast<uint16_t*>(h + ps_layout::kHdrOccludee));
        }
    }
    LOG("patch_dump: %d maps, %d patches with status", maps, patches);

    // LOD tile masks (TileMask textures of the shadow/blend shaders): SGlobalRBTerrainContext at
    // [CRenderBlockTypeTerrainPatch* 0x142eed238] + 0x28; m_Masks[i] = {texture, u8* buffer, dirty} (0x18 each),
    // mask width/height at +0x74/+0x78 (one byte per 512 m cell). Rows near both tunnels (z 40..42).
    auto type = *reinterpret_cast<uint8_t**>(ExeAddress(0x142eed238));
    auto ctx = type ? *reinterpret_cast<uint8_t**>(type + 0x28) : nullptr;
    if (!ctx) return;
    const int w = *reinterpret_cast<int*>(ctx + 0x74), h = *reinterpret_cast<int*>(ctx + 0x78);
    LOG("patch_dump: masks %dx%d, world %dx%d, high detail lod %u", w, h, *reinterpret_cast<int*>(ctx + 0x6c),
        *reinterpret_cast<int*>(ctx + 0x70), *reinterpret_cast<uint16_t*>(ctx + 0x7c));
    for (int m = 0; m < 4; ++m) {
        auto buf = *reinterpret_cast<uint8_t**>(ctx + m * 0x18 + 8);
        if (!buf || w <= 0 || h <= 0 || w > 1024 || h > 1024) continue;
        for (int z = 39; z <= 43 && z < h; ++z) {
            char line[256];
            int n = snprintf(line, sizeof line, "patch_dump: mask%d z %2d  x 8..16:", m, z);
            for (int x = 8; x <= 16 && x < w; ++x) n += snprintf(line + n, sizeof line - n, " %02x", buf[z * w + x]);
            n += snprintf(line + n, sizeof line - n, "   x 24..32:");
            for (int x = 24; x <= 32 && x < w; ++x) n += snprintf(line + n, sizeof line - n, " %02x", buf[z * w + x]);
            LOG("%s", line);
        }
    }
}

// --- Shadow trace (diagnostic, F11): which render passes each LOD 9 terrain patch is added to. ---
// The new terrain system's per-patch update (0x1410cac50) is reached through a function pointer in .data
// (0x142da7ca0); we swap it for a wrapper that remembers the patch (thread-local: updates may run on job
// threads). The shared "add render block to pass" call of its LOD 9 pass loop (0x1410cb39a -> 0x1400ff6e0)
// is redirected to log the pass, classified against the type context's pass lists:
// ctx+0x90.. = 8 sun cascades, ctx+0xd0.. = 2 RSM, ctx+0x80 = reflection, ctx+0x60/0x48 = main (docs).
constexpr uintptr_t kPatchUpdatePtr = 0x142da7ca0;   // .data slot holding 0x1410cac50
constexpr uintptr_t kPatchUpdate = 0x1410cac50;
constexpr uintptr_t kCallAddToPass = 0x1410cb39a;
constexpr uintptr_t kAddToPass = 0x1400ff6e0;

using PFN_PatchUpdate = void (*)(void**, void*);
using PFN_AddToPass = uintptr_t (*)(void*, uint32_t, void*, void*, void*);
PFN_PatchUpdate g_origPatchUpdate = nullptr;
PFN_AddToPass g_origAddToPass = nullptr;
std::atomic<ULONGLONG> g_traceUntil{0};
thread_local void** g_curPatch = nullptr;

const char* ClassifyPass(void* list, uint8_t* ctx, int* index) {
    auto pass_list = [&](size_t off) -> void* {
        auto pass = *reinterpret_cast<uint8_t**>(ctx + off);
        return pass ? *reinterpret_cast<void**>(pass + 0x28) : nullptr;
    };
    for (int i = 0; i < 8; ++i)
        if (list == pass_list(0x90 + i * 8)) { *index = i + 1; return "CASCADE"; }
    for (int i = 0; i < 2; ++i)
        if (list == pass_list(0xd0 + i * 8)) { *index = i; return "RSM"; }
    *index = 0;
    if (list == pass_list(0x80)) return "reflection";
    if (list == pass_list(0x60) || list == pass_list(0x48)) return "main";
    return "other";
}

uintptr_t AddToPassHook(void* list, uint32_t type, void* block, void* key, void* extra) {
    if (g_curPatch && GetTickCount64() < g_traceUntil.load()) {
        uint8_t* h = static_cast<uint8_t*>(g_curPatch[3]);
        uint8_t* ctx = static_cast<uint8_t*>(g_curPatch[6]);
        int idx = 0;
        const char* cls = ctx ? ClassifyPass(list, ctx, &idx) : "?";
        LOG("shadow_trace: lod %u x %3d z %3d vis %04x -> %s %d (list %p, block %p)", h[0x1a],
            *reinterpret_cast<int16_t*>(h + 0x10), *reinterpret_cast<int16_t*>(h + 0x12),
            *reinterpret_cast<uint16_t*>(h + 0x1c), cls, idx, list, block);
    }
    return g_origAddToPass(list, type, block, key, extra);
}

void PatchUpdateHook(void** patch, void* arg) {
    g_curPatch = patch;
    g_origPatchUpdate(patch, arg);
    g_curPatch = nullptr;
}

// Fragment side: "TerrainPatchSystemFragment" (0x1410c98a0, .data slot 0x142da7cb8) is what sends terrain to the sun
// cascades: its pass array param[6] holds main (0..2), reflection (3), cascades 1..8 (5..12), RSM (13..15). When a
// fragment is constructed it copies the patch's STerrainPatchMesh (0xb0) into its CRenderBlockTerrain at +0x68, but
// only if the stream patch is loaded (state 2) and has vertices; otherwise it gets zeros and is never rebuilt.
constexpr uintptr_t kFragmentPtr = 0x142da7cb8;
constexpr uintptr_t kFragmentUpdate = 0x1410c98a0;
constexpr uintptr_t kCallFragAddToPass = 0x1410c9f67;
using PFN_FragmentUpdate = void (*)(void**);
PFN_FragmentUpdate g_origFragment = nullptr;
PFN_AddToPass g_origFragAddToPass = nullptr;
thread_local void** g_curFrag = nullptr;
SRWLOCK g_seenLock = SRWLOCK_INIT;
uint64_t g_seen[512];
size_t g_seenCount = 0;
ULONGLONG g_seenWindow = 0;

bool FirstInWindow(uint64_t key) {
    AcquireSRWLockExclusive(&g_seenLock);
    if (g_seenWindow != g_traceUntil.load()) { g_seenWindow = g_traceUntil.load(); g_seenCount = 0; }
    bool first = true;
    for (size_t i = 0; i < g_seenCount; ++i) if (g_seen[i] == key) { first = false; break; }
    if (first && g_seenCount < 512) g_seen[g_seenCount++] = key;
    ReleaseSRWLockExclusive(&g_seenLock);
    return first;
}

uint64_t FragKey(uint8_t* h) {
    return (uint64_t(h[0x1a]) << 40) | (uint64_t(uint16_t(*reinterpret_cast<int16_t*>(h + 0x10))) << 16) |
           uint16_t(*reinterpret_cast<int16_t*>(h + 0x12));
}

uintptr_t FragAddToPassHook(void* list, uint32_t type, void* block, void* key, void* extra) {
    if (g_curFrag && GetTickCount64() < g_traceUntil.load()) {
        uint8_t* h = static_cast<uint8_t*>(g_curFrag[3]);
        auto passes = static_cast<uint8_t**>(g_curFrag[6]);
        const char* cls = "other";
        int idx = -1;
        for (int k = 0; k < 16 && passes; ++k) {
            if (passes[k] && list == *reinterpret_cast<void**>(passes[k] + 0x28)) { idx = k; break; }
        }
        if (idx >= 5 && idx <= 12) cls = "CASCADE";
        else if (idx >= 13) cls = "RSM";
        else if (idx == 3) cls = "reflection";
        else if (idx >= 0) cls = "main";
        LOG("frag_trace: lod %u x %3d z %3d vis %04x -> %s (slot %d)", h[0x1a], *reinterpret_cast<int16_t*>(h + 0x10),
            *reinterpret_cast<int16_t*>(h + 0x12), *reinterpret_cast<uint16_t*>(h + 0x1c), cls, idx);
    }
    return g_origFragAddToPass(list, type, block, key, extra);
}

void FragmentHook(void** frag) {
    if (GetTickCount64() < g_traceUntil.load()) {
        uint8_t* h = static_cast<uint8_t*>(frag[3]);
        auto rb = static_cast<uint8_t*>(frag[5]);
        if (h && rb && FirstInWindow(FragKey(h))) {
            LOG("frag_state: lod %u x %3d z %3d status %04x vis %04x user %02x | rb %p mesh.VerticesAsTB %p mesh.Vertices %p "
                "count40 %u idx90 %u tess160 %u",
                h[0x1a], *reinterpret_cast<int16_t*>(h + 0x10), *reinterpret_cast<int16_t*>(h + 0x12),
                *reinterpret_cast<uint16_t*>(h + 0x14), *reinterpret_cast<uint16_t*>(h + 0x1c), h[0x19], rb,
                *reinterpret_cast<void**>(rb + 0x68), *reinterpret_cast<void**>(rb + 0x70),
                *reinterpret_cast<uint32_t*>(rb + 0x40), *reinterpret_cast<uint32_t*>(rb + 0x90),
                *reinterpret_cast<uint32_t*>(rb + 0x160));
        }
    }
    g_curFrag = frag;
    g_origFragment(frag);
    g_curFrag = nullptr;
}

void InstallShadowTrace() {
    {
        const uintptr_t orig = ExeAddress(kFragmentUpdate);
        const uintptr_t repl = reinterpret_cast<uintptr_t>(&FragmentHook);
        g_origFragment = reinterpret_cast<PFN_FragmentUpdate>(orig);
        if (RedirectCall(kCallFragAddToPass, kAddToPass, reinterpret_cast<void*>(&FragAddToPassHook),
                         reinterpret_cast<void**>(&g_origFragAddToPass)) &&
            PatchBytes(kFragmentPtr, &orig, &repl, sizeof repl)) {
            LOG("hot_reload: fragment trace installed");
        } else {
            LOG("hot_reload: fragment trace not installed");
        }
    }
    const uintptr_t orig = ExeAddress(kPatchUpdate);
    const uintptr_t repl = reinterpret_cast<uintptr_t>(&PatchUpdateHook);
    if (!RedirectCall(kCallAddToPass, kAddToPass, reinterpret_cast<void*>(&AddToPassHook),
                      reinterpret_cast<void**>(&g_origAddToPass))) {
        LOG("hot_reload: shadow trace not installed (call site)");
        return;
    }
    g_origPatchUpdate = reinterpret_cast<PFN_PatchUpdate>(orig);
    if (!PatchBytes(kPatchUpdatePtr, &orig, &repl, sizeof repl)) {
        LOG("hot_reload: shadow trace: update pointer not patched (patch id unknown, trace stays silent)");
        return;
    }
    LOG("hot_reload: shadow trace installed");
}

void UpdateHook(void* patch_system, const void* desc) {
    if (!g_updateThread.load(std::memory_order_relaxed)) {
        g_updateThread = GetCurrentThreadId();
        LOG("hot_reload: PatchSystemUpdate runs on thread %lu (patch system %p)", g_updateThread.load(), patch_system);
    }
    const bool ipc = g_ipcRequested.exchange(false);
    if (((g_requested.exchange(false) && config::Get().hot_reload.enabled) || ipc) && patch_system) {
        const size_t before = jc3mod::patch_system::FlaggedCount(patch_system);
        g_reloadAll(patch_system);
        LOG("hot_reload: flagged %zu patches for reload (%zu were already pending)", jc3mod::patch_system::FlaggedCount(patch_system) - before,
            before);
    }
    if (g_dumpRequested.exchange(false) && patch_system) {
        DumpPatches(patch_system);
        g_traceUntil = GetTickCount64() + 200;  // trace the passes of the next few frames
    }
    live_terrain::OnPatchSystemUpdate(patch_system);  // LT-0 probe reads (patch job idle)
    game_jobs::Drain(game_jobs::kPatchSystem);        // jobs / ticks on the patch-system thread (RL-10 live_veg)
    g_origUpdate(patch_system, desc);
}

bool GameHasFocus() {
    DWORD pid = 0;
    GetWindowThreadProcessId(GetForegroundWindow(), &pid);
    return pid == GetCurrentProcessId();
}

DWORD WINAPI HotkeyThread(void*) {
    bool was_down = false, dump_was_down = false;
    for (;;) {
        Sleep(30);
        const Config::HotReload c = config::Get().hot_reload;
        const bool focus = c.enabled && GameHasFocus();
        const bool down = focus && (GetAsyncKeyState(c.key) & 0x8000);
        if (down && !was_down) {
            g_requested = true;
            LOG("hot_reload: key pressed, reload requested");
        }
        was_down = down;
        const bool dump_down = focus && c.dump_key && (GetAsyncKeyState(c.dump_key) & 0x8000);
        if (dump_down && !dump_was_down) {
            g_dumpRequested = true;
            LOG("hot_reload: dump key pressed, patch dump requested");
        }
        dump_was_down = dump_down;
    }
}

}  // namespace

void RequestReload() { g_ipcRequested = true; }
void RequestDump() { g_dumpRequested = true; }

void Install() {
    if (!RedirectCall(kCallPatchSystemUpdate, kPatchSystemUpdate, reinterpret_cast<void*>(&UpdateHook),
                      reinterpret_cast<void**>(&g_origUpdate))) {
        LOG("hot_reload: not installed");
        return;
    }
    g_reloadAll = reinterpret_cast<PFN_PatchSystemReloadAllPatches>(ExeAddress(kPatchSystemReloadAllPatches));
    if (config::Get().hot_reload.dump_key) InstallShadowTrace();  // diagnostic hooks only when the dump key is set
    // Creating (not waiting on) a thread is fine under the loader lock.
    if (HANDLE t = CreateThread(nullptr, 0, HotkeyThread, nullptr, 0, nullptr)) CloseHandle(t);
    LOG("hot_reload: installed");
}

}  // namespace jc3mod::features::hot_reload
