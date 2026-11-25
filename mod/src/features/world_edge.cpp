// Feature "world_edge": switches off the edge-of-world kill (docs/world-edge.md).
//
// Two leaf helpers hold the whole rule (only code referencing the 30268/32268 constants):
//   0x1402556f0 bool  IsBeyondWorldEdge(const CVector3f&)  max(|x|, |z|) > 32268
//   0x140255680 float WorldEdgeFactor(const CVector3f&)    clamp((max(|x|, |z|) - 30268) * 2 * 0.0004, 0, 1)
// IsBeyondWorldEdge: CCharacter::UpdateDeathAtEdgeOfWorld_Serial (0x1407ba1d0) sends a lethal CDamageMsg,
// CVehicle::UpdateDeathAtEdgeOfWorld_Parallel (0x14101b100) destroys the vehicle, CVehicle::UpdatePostSim_Parallel.
// WorldEdgeFactor: CPhysicsSystem::UpdateEdgeOfWorld (0x140255730) / ::Update store it at physics+0x1381d0; the HUD
// shows "hud_warning_edge_of_world" while it is > 0 (0x140eb9ae0), CAmbientTrafficRule::UpdatePostSim reads it too.
// No other position limit: the Havok broadphase is a +-4050 m box that CPhysicsSystem::RecenterWorldIfNeeded
// re-centres on the player in X/Z without any clamp (Y stays -1000..7100, absolute).
//
// Active = first instruction of each helper replaced with "return false" / "return 0". Both start 16-byte aligned
// and the replacement fits inside the first instruction (5 bytes), so one 8-byte interlocked store swaps it while
// game threads may be running it.
#include "features/world_edge.h"

#include <Windows.h>

#include <atomic>
#include <cstring>

#include "code_patch.h"
#include "config.h"
#include "log.h"

namespace jc3mod::features::world_edge {
namespace {

struct Patch {
    uintptr_t va;
    uint8_t original[8];
    uint8_t replacement[8];  // first bytes replaced, rest = original
    size_t size;             // replaced bytes
};

Patch g_patches[] = {
    // movss xmm1,[rcx+8]; xorps xmm2,xmm2 -> xor eax,eax; ret
    {0x1402556f0, {0xf3, 0x0f, 0x10, 0x49, 0x08, 0x0f, 0x57, 0xd2}, {0x31, 0xc0, 0xc3}, 3},
    // movss xmm0,[rcx+8]; xorps xmm1,xmm1 -> xorps xmm0,xmm0; ret
    {0x140255680, {0xf3, 0x0f, 0x10, 0x41, 0x08, 0x0f, 0x57, 0xc9}, {0x0f, 0x57, 0xc0, 0xc3}, 4},
};

std::atomic<bool> g_active{false};

// Swaps the 8 bytes at p from `from` to `to`; false if they are not `from`.
bool Swap(uint8_t* p, const uint8_t* from, const uint8_t* to) {
    LONG64 expected, desired;
    std::memcpy(&expected, from, 8);
    std::memcpy(&desired, to, 8);
    DWORD old;
    if (!VirtualProtect(p, 8, PAGE_EXECUTE_READWRITE, &old)) return false;
    const LONG64 seen = InterlockedCompareExchange64(reinterpret_cast<volatile LONG64*>(p), desired, expected);
    VirtualProtect(p, 8, old, &old);
    FlushInstructionCache(GetCurrentProcess(), p, 8);
    return seen == expected;
}

void SetActive(bool on, const char* why) {
    if (on == g_active.load()) return;
    bool ok = true;
    for (Patch& pt : g_patches) {
        auto p = reinterpret_cast<uint8_t*>(ExeAddress(pt.va));
        ok &= on ? Swap(p, pt.original, pt.replacement) : Swap(p, pt.replacement, pt.original);
    }
    if (!ok) {
        LOG("world_edge: unexpected bytes, %s failed", on ? "enable" : "disable");
        return;
    }
    g_active = on;
    LOG("world_edge: %s (%s): %s", on ? "ON" : "OFF", why,
        on ? "no death, vehicle loss or warning past |x|,|z| > 32268" : "vanilla edge of world");
}

bool GameHasFocus() {
    DWORD pid = 0;
    GetWindowThreadProcessId(GetForegroundWindow(), &pid);
    return pid == GetCurrentProcessId();
}

DWORD WINAPI WatchThread(void*) {
    uint32_t applied_version = ~0u;
    bool was_down = false;
    for (;;) {
        Sleep(50);
        const Config::WorldEdge c = config::Get().world_edge;
        if (config::Version() != applied_version) {  // the ini decides after every (re)load
            applied_version = config::Version();
            SetActive(c.enabled, "ini");
        }
        const bool down = c.key && GameHasFocus() && (GetAsyncKeyState(c.key) & 0x8000);
        if (down && !was_down) SetActive(!g_active.load(), "key");
        was_down = down;
    }
}

}  // namespace

bool Active() { return g_active.load(); }

void Install() {
    if (!ExeIsKnownBuild()) {
        LOG("world_edge: unknown exe build, not installed");
        return;
    }
    for (Patch& pt : g_patches) {
        std::memcpy(pt.replacement + pt.size, pt.original + pt.size, 8 - pt.size);
        if (std::memcmp(reinterpret_cast<const void*>(ExeAddress(pt.va)), pt.original, 8) != 0) {
            LOG("world_edge: unexpected bytes at 0x%llx, not installed", static_cast<unsigned long long>(pt.va));
            return;
        }
    }
    // Creating (not waiting on) a thread is fine under the loader lock.
    if (HANDLE t = CreateThread(nullptr, 0, WatchThread, nullptr, 0, nullptr)) CloseHandle(t);
    LOG("world_edge: installed");
}

}  // namespace jc3mod::features::world_edge
