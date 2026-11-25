// Feature "map_ui": open, close, pan and zoom the PDA map from the harness (docs/harness.md "PDA map").
//
// The map is CCommMapUI (instance 0x142f387d0), the MAP_SCREEN (0) tab of CCommLinkUI (instance 0x142f387c8), whose
// m_SavedScreen (+0x110) SetInitialScreen shows on activation. Open = m_SavedScreen 0, then
// CUIManager::DelayActivateCommLink (0x141035130; sets CUIManager +0x1518, the UI manager opens the comm link later) on
// the UI manager 0x142e2b700. Close = CUIManager::ForceDeactivateCommLink (0x140ffa230).
//
// Pan/zoom use the map's own auto-move, as AutoMoveToPlayer (0x140df93c0) does: m_IsAutoMoving +0x218 = 1,
// m_AutoMoveTime +0x21c = 0, m_AutoMoveEndTime +0x220 = 0.5 s, m_MapCenterUiPositionStart +0x224 = m_MapCenterUiPosition
// (+0x1e8), m_MapScaleStart +0x234 = m_MapScale (+0x1f8), m_MapScaleMoveTo +0x238 = target scale and
// m_MapCenterUiPositionMoveTo +0x22c = C - world * k * scale with C = (0x1424ab344, 0x1424ab348), k = 0x142308748 (1/32), or the
// re-pointed value with [world_size] pda_size: world_size::PdaWorldToMap().
// Zoom snap points: scale table 0x142d9a098[0..6], m_CurrentZoomSnapPoint +0x4bc, m_DesiredMapScale +0x1fc,
// m_ZoomDamper value +0x4b4 (all retail = May PDB + 8). m_IsVisible +0x1a2, lock (HThreadMutex*) +0xf0.
// Opening needs the map's own movie: CCommMapUI::Show (called from the comm link movie through CCommLinkUI::HandleCommand) reads members
// of CUIBase::m_Clip (+0x80, a GFx::Value; its object interface at +0x90 is null until ui/comm_map.gfx has loaded). The UI queue loads it
// right after hud.gfx, tutorials.gfx first, normally within a second, but seen 30+ s later on a busy machine (2026-11-01), and the game's
// own input cannot reach the map before that; a harness open in that window crashed in GetMember. So an open waits for the clip (at most
// kOpenWaitMs, then it is dropped with a log line) and `map status` reports `ready`.
// Select (`map select X Z`): one call of CCommMapUI::SelectProvinceRegion (0x140ee8c10, the map's hover: UpdateUiElements 0x140ef1860 calls it with
// the world point under the mouse, or under the screen centre with a gamepad) at world (x, 1100, z) right after the map's Update, so the
// harness can hover a province like a player does (-> CreateSelectedProvinceBorder, the selected index at +0x498, -1 none). The mouse
// hovers again as soon as it moves. Waypoint (`map waypoint` / `map waypoint clear`): CCommMapUI::SetUserWaypoint(this, set, false)
// (0x140f0e420, what a click on the map does) right after the map's Update, with CUIManager+0x147d (gamepad in use) held at 1 for the call
// so the waypoint lands under the map centre (`map goto` puts it there) and not under the mouse; the byte is put back after. The navigator
// then routes over the road graph and the map draws the route. Both written for the Europe PDA freeze of 2026-11-06.
// Pending map edits run inside CCommMapUI::Update (vtable slot at 0x1424bdda0), so they apply while the PDA has the
// game paused, under the map's own lock.
#include "features/map_ui.h"

#include <Windows.h>

#include <atomic>
#include <cstdio>
#include <mutex>

#include "code_patch.h"
#include "features/world_size.h"
#include "features/world_size_math.h"
#include "log.h"

namespace jc3mod::features::map_ui {
namespace {

constexpr uintptr_t kMapInstance = 0x142f387d0;       // CCommMapUI*
constexpr uintptr_t kCommLinkInstance = 0x142f387c8;  // CCommLinkUI*
constexpr uintptr_t kUIManager = 0x142e2b700;         // CUIManager*
constexpr uintptr_t kDelayActivateCommLink = 0x141035130;
constexpr uintptr_t kForceDeactivateCommLink = 0x140ffa230;
constexpr uintptr_t kMapUpdateSlot = 0x1424bdda0;     // CCommMapUI vtable entry: Update(float, float)
constexpr uintptr_t kMapUpdate = 0x140efbda0;
constexpr uintptr_t kCenterC = 0x1424ab344, kSnapScales = 0x142d9a098;
constexpr int kSnapCount = 7;
constexpr size_t kSavedScreen = 0x110, kVisible = 0x1a2, kCenter = 0x1e8, kScale = 0x1f8, kDesiredScale = 0x1fc,
                 kAutoMoving = 0x218, kAutoTime = 0x21c, kAutoEnd = 0x220, kAutoCenterStart = 0x224,
                 kAutoCenterTo = 0x22c, kAutoScaleStart = 0x234, kAutoScaleTo = 0x238, kDamperValue = 0x4b4,
                 kSnapPoint = 0x4bc, kClipInterface = 0x90;
constexpr ULONGLONG kOpenWaitMs = 120000;
constexpr uintptr_t kSelectProvinceRegion = 0x140ee8c10;
constexpr size_t kSelectedProvince = 0x498;
using PFN_Select = void (*)(void*, const float*);
constexpr uintptr_t kSetUserWaypoint = 0x140f0e420;
constexpr size_t kUIManagerPadByte = 0x147d;
using PFN_SetWaypoint = void (*)(void*, bool, bool);

using PFN_UIManagerCall = void (*)(void*);
using PFN_MapUpdate = void (*)(void*, float, float);
PFN_MapUpdate g_origUpdate = nullptr;

std::mutex g_mu;
bool g_wantOpen = false, g_wantClose = false, g_wantMove = false, g_keepCenter = false;
ULONGLONG g_openAsked = 0;
bool g_openLogged = false;
float g_x = 0, g_z = 0;
int g_zoom = -1;
bool g_wantSelect = false;
float g_sx = 0, g_sz = 0;
int g_wantWaypoint = 0;  // 1 set, -1 clear

template <class T>
T& At(uint8_t* p, size_t off) { return *reinterpret_cast<T*>(p + off); }
float Const(uintptr_t va) { return *reinterpret_cast<const float*>(ExeAddress(va)); }
uint8_t* Map() { return *reinterpret_cast<uint8_t**>(ExeAddress(kMapInstance)); }
bool MovieReady(uint8_t* m) { return m && At<void*>(m, kClipInterface) != nullptr; }

// Starts the map's auto-move to world (x, z) (or the current center) at snap point zoom (or the current scale).
void StartMove(uint8_t* m, bool keep_center, float x, float z, int zoom) {
    const float cx = Const(kCenterC), cz = Const(kCenterC + 4), k = world_size::PdaWorldToMap();
    const float cur = At<float>(m, kScale);
    float scale = cur;
    if (zoom >= 0 && zoom < kSnapCount) {
        scale = reinterpret_cast<const float*>(ExeAddress(kSnapScales))[zoom];
        At<int>(m, kSnapPoint) = zoom;
        At<float>(m, kDesiredScale) = scale;
        At<float>(m, kDamperValue) = scale;
    }
    if (keep_center && cur > 0) {  // world point under the current center
        x = world_size_math::PdaWorldAt(cx, At<float>(m, kCenter), k, cur);
        z = world_size_math::PdaWorldAt(cz, At<float>(m, kCenter + 4), k, cur);
    }
    At<float>(m, kAutoCenterStart) = At<float>(m, kCenter);
    At<float>(m, kAutoCenterStart + 4) = At<float>(m, kCenter + 4);
    At<float>(m, kAutoCenterTo) = cx - x * k * scale;
    At<float>(m, kAutoCenterTo + 4) = cz - z * k * scale;
    At<float>(m, kAutoScaleStart) = cur;
    At<float>(m, kAutoScaleTo) = scale;
    At<float>(m, kAutoTime) = 0.0f;
    At<float>(m, kAutoEnd) = 0.5f;
    At<uint8_t>(m, kAutoMoving) = 1;
    LOG("map_ui: move to %.0f %.0f, scale %.3f -> %.3f", x, z, cur, scale);
}

void UpdateHook(void* self, float dt, float rdt) {
    bool move = false, keep = false, close = false, select = false;
    int waypoint = 0;
    float sx = 0, sz = 0;
    float x = 0, z = 0;
    int zoom = -1;
    {
        std::lock_guard<std::mutex> l(g_mu);
        auto* m = static_cast<uint8_t*>(self);
        if (At<uint8_t>(m, kVisible)) {
            move = g_wantMove, keep = g_keepCenter, x = g_x, z = g_z, zoom = g_zoom;
            g_wantMove = false;
        }
        close = g_wantClose;
        g_wantClose = false;
        if (At<uint8_t>(m, kVisible) && g_wantSelect) select = true, sx = g_sx, sz = g_sz, g_wantSelect = false;
        if (At<uint8_t>(m, kVisible) && g_wantWaypoint) waypoint = g_wantWaypoint, g_wantWaypoint = 0;
    }
    if (move) StartMove(static_cast<uint8_t*>(self), keep, x, z, zoom);
    g_origUpdate(self, dt, rdt);
    if (select) {
        const float pos[4] = {sx, 1100.0f, sz, 0.0f};
        LOG("map_ui: select at %.0f %.0f (province was %d)", sx, sz, At<int>(static_cast<uint8_t*>(self), kSelectedProvince));
        reinterpret_cast<PFN_Select>(ExeAddress(kSelectProvinceRegion))(self, pos);
        LOG("map_ui: selected province %d", At<int>(static_cast<uint8_t*>(self), kSelectedProvince));
    }
    if (waypoint) {
        auto* ui = *reinterpret_cast<uint8_t**>(ExeAddress(kUIManager));
        const uint8_t was = ui ? At<uint8_t>(ui, kUIManagerPadByte) : 0;
        if (ui) At<uint8_t>(ui, kUIManagerPadByte) = 1;
        LOG("map_ui: waypoint %s", waypoint > 0 ? "set at the map centre" : "cleared");
        reinterpret_cast<PFN_SetWaypoint>(ExeAddress(kSetUserWaypoint))(self, waypoint > 0, false);
        if (ui) At<uint8_t>(ui, kUIManagerPadByte) = was;
        LOG("map_ui: waypoint call returned");
    }
    if (close) {
        reinterpret_cast<PFN_UIManagerCall>(ExeAddress(kForceDeactivateCommLink))(
            *reinterpret_cast<void**>(ExeAddress(kUIManager)));
        LOG("map_ui: comm link closed");
    }
}

}  // namespace

void Open() {
    std::lock_guard<std::mutex> l(g_mu);
    g_wantOpen = true;
    g_openAsked = GetTickCount64();
    g_openLogged = false;
}

void Close() {
    std::lock_guard<std::mutex> l(g_mu);
    g_wantClose = true;
    g_wantOpen = false;
}

void Goto(float x, float z, int zoom) {
    std::lock_guard<std::mutex> l(g_mu);
    g_wantMove = true, g_keepCenter = false, g_x = x, g_z = z, g_zoom = zoom;
}

void Waypoint(bool set) {
    std::lock_guard<std::mutex> l(g_mu);
    g_wantWaypoint = set ? 1 : -1;
}

void Select(float x, float z) {
    std::lock_guard<std::mutex> l(g_mu);
    g_wantSelect = true, g_sx = x, g_sz = z;
}

void Zoom(int zoom) {
    std::lock_guard<std::mutex> l(g_mu);
    g_wantMove = true, g_keepCenter = true, g_zoom = zoom;
}

std::string Report() {
    char b[256];
    uint8_t* m = Map();
    if (!m) return "{\"visible\":false,\"ready\":false}";
    const float cur = At<float>(m, kScale), k = world_size::PdaWorldToMap();
    const float x = cur > 0 ? world_size_math::PdaWorldAt(Const(kCenterC), At<float>(m, kCenter), k, cur) : 0;
    const float z = cur > 0 ? world_size_math::PdaWorldAt(Const(kCenterC + 4), At<float>(m, kCenter + 4), k, cur) : 0;
    snprintf(b, sizeof b, "{\"visible\":%s,\"ready\":%s,\"center\":[%.1f,%.1f],\"scale\":%.4f,\"zoom\":%d,\"moving\":%s,"
             "\"province\":%d,\"selecting\":%s}",
             At<uint8_t>(m, kVisible) ? "true" : "false", MovieReady(m) ? "true" : "false", x, z, cur, At<int>(m, kSnapPoint),
             At<uint8_t>(m, kAutoMoving) ? "true" : "false", At<int>(m, kSelectedProvince), (g_wantSelect || g_wantWaypoint) ? "true" : "false");
    return b;
}

void OnGameUpdate() {
    {
        std::lock_guard<std::mutex> l(g_mu);
        if (!g_wantOpen) return;
        if (!MovieReady(Map())) {  // ui/comm_map.gfx not loaded yet: Show would crash
            const ULONGLONG waited = GetTickCount64() - g_openAsked;
            if (!g_openLogged) LOG("map_ui: open waits for the map movie (ui/comm_map.gfx not loaded yet)");
            g_openLogged = true;
            if (waited > kOpenWaitMs) {
                g_wantOpen = false;
                LOG("map_ui: open dropped: the map movie did not load within %llu s", static_cast<unsigned long long>(kOpenWaitMs / 1000));
            }
            return;
        }
        g_wantOpen = false;
    }
    auto* link = *reinterpret_cast<uint8_t**>(ExeAddress(kCommLinkInstance));
    void* ui = *reinterpret_cast<void**>(ExeAddress(kUIManager));
    if (!link || !ui) return LOG("map_ui: no comm link / UI manager yet");
    At<int>(link, kSavedScreen) = 0;  // MAP_SCREEN
    reinterpret_cast<PFN_UIManagerCall>(ExeAddress(kDelayActivateCommLink))(ui);
    LOG("map_ui: comm link (map) requested");
}

void Install() {
    if (!ExeIsKnownBuild()) return;
    auto p = reinterpret_cast<void**>(ExeAddress(kMapUpdateSlot));
    if (reinterpret_cast<uintptr_t>(*p) != ExeAddress(kMapUpdate)) return LOG("map_ui: map Update slot changed; off");
    DWORD old;
    if (!VirtualProtect(p, sizeof(void*), PAGE_READWRITE, &old)) return;
    g_origUpdate = reinterpret_cast<PFN_MapUpdate>(*p);
    *p = reinterpret_cast<void*>(&UpdateHook);
    VirtualProtect(p, sizeof(void*), old, &old);
}

}  // namespace jc3mod::features::map_ui
