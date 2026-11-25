// Feature "fpv_hud" (FPV-6): glue between the FPV drone state (fpv_state.h), the renderer (fpv_hud_draw.cpp) and the harness
// (`fpv hud demo`). Gate `[fpv] hud=1`. The HUD itself is drawn from coords.cpp's present hook; the game HUD is hidden through
// fkeys' HUD option hook (HudHidden), the same switch level design uses.
#include "features/fpv_hud.h"

#include <Windows.h>

#include <atomic>
#include <cmath>
#include <cstdio>

#include "config.h"
#include "features/fpv_hud_math.h"
#include "log.h"

namespace jc3mod::features::fpv_hud {
namespace {

std::atomic<Provider> g_provider{nullptr};
std::atomic<bool> g_demo{false};
std::atomic<int> g_demoMode{-1};           // -1 = cycle, else a FlyMode value
std::atomic<double> g_demoFrozen{-1.0};    // >= 0: the demo stays at this time (for shots)
std::atomic<ULONGLONG> g_demoStart{0};

double DemoTime() {
    const double f = g_demoFrozen.load();
    if (f >= 0) return f;
    return static_cast<double>(GetTickCount64() - g_demoStart.load()) / 1000.0;
}

bool Gate() { return config::Get().fpv_hud.hud; }

// The state to draw, or false. `t` = animation time (demo time or wall clock).
bool Snapshot(fpv::State* s, double* t) {
    if (g_demo.load(std::memory_order_relaxed)) {
        *t = DemoTime();
        ::jc3mod::fpv_hud::DemoState(*t, g_demoMode.load(), s);
        return true;
    }
    const Provider p = g_provider.load(std::memory_order_acquire);
    if (!p) return false;
    *s = fpv::State{};
    if (!p(s) || !s->active) return false;
    *t = static_cast<double>(GetTickCount64()) / 1000.0;
    return true;
}

std::string Err(const std::string& m) { return "{\"ok\":false,\"error\":\"" + m + "\"}"; }

}  // namespace

void SetProvider(Provider fn) { g_provider.store(fn, std::memory_order_release); }

bool HudHidden() {
    if (!Gate()) return false;
    if (!config::Get().fpv_hud.hide_game_hud && !g_demo.load(std::memory_order_relaxed)) return false;  // round 10: chaos notices stay
    if (g_demo.load(std::memory_order_relaxed)) return true;
    const Provider p = g_provider.load(std::memory_order_acquire);
    if (!p) return false;
    fpv::State s;
    return p(&s) && s.active;
}

bool DrawOverlay(const ::jc3mod::fpv_hud::Canvas& canvas) {
    if (!Gate()) return false;
    fpv::State s;
    double t;
    if (!Snapshot(&s, &t)) return false;
    ::jc3mod::fpv_hud::DrawHud(canvas, s, t);
    return true;
}

bool Handles(const std::vector<std::string>& a) { return a.size() >= 2 && a[0] == "fpv" && a[1] == "hud"; }

std::string Handle(const std::vector<std::string>& a) {
    ::jc3mod::fpv_hud::HudCmd c;
    std::string err;
    if (!::jc3mod::fpv_hud::ParseHudCmd(a, &c, &err)) return Err(err);
    using K = ::jc3mod::fpv_hud::HudCmd;
    char b[256];
    switch (c.kind) {
        case K::DemoOn:
            if (!Gate()) return Err("FPV HUD is disabled ([fpv] hud=0 in jc3mod.ini)");
            if (!g_demo.load()) {
                g_demoStart = GetTickCount64();
                g_demoFrozen = -1.0;
                g_demo = true;
                LOG("fpv_hud: demo on");
            }
            break;
        case K::DemoOff:
            if (g_demo.exchange(false)) LOG("fpv_hud: demo off");
            break;
        case K::DemoRun:
            if (g_demo.load() && g_demoFrozen.load() >= 0) {
                g_demoStart = GetTickCount64() - static_cast<ULONGLONG>(g_demoFrozen.load() * 1000.0);
                g_demoFrozen = -1.0;
            }
            break;
        case K::DemoTime:
            if (!g_demo.load()) return Err("demo is off (fpv hud demo on)");
            g_demoFrozen = static_cast<double>(c.t);
            break;
        case K::DemoMode:
            g_demoMode = c.mode;
            break;
        default:
            break;
    }
    const bool demo = g_demo.load();
    const double t = demo ? DemoTime() : 0.0;
    snprintf(b, sizeof b,
             "{\"ok\":true,\"gate\":%s,\"demo\":%s,\"frozen\":%s,\"t\":%.2f,\"mode\":%d,\"provider\":%s,\"hud_hidden\":%s}",
             Gate() ? "true" : "false", demo ? "true" : "false", g_demoFrozen.load() >= 0 ? "true" : "false", t, g_demoMode.load(),
             g_provider.load() ? "true" : "false", HudHidden() ? "true" : "false");
    return b;
}

}  // namespace jc3mod::features::fpv_hud
