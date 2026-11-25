// Feature "waves": ocean wave shape.
//
// JC3 drives NVIDIA WaveWorks with one global SimulationSettings/SimulationParams pair
// (0x142EECFB0 / 0x142EECF48), rewritten at runtime by the world/weather code. Rendering and the
// CPU displacement readback that buoyancy uses (GetDisplacements / GetArchivedDisplacements) both
// come from the same simulation, so transforming the params at create/update time changes visuals
// and physics together. See docs/waveworks.md.
//
// The game only calls UpdateProperties when its own params change, so when jc3mod.ini changes we
// re-apply from the SetTime hook (called every frame, right before the simulation kick).
#include "features/waves.h"

#include <Windows.h>

#include <atomic>

#include "config.h"
#include "iat_hook.h"
#include "log.h"
#include "sdk/waveworks.h"

namespace jc3mod::features::waves {
namespace {

using namespace waveworks;

constexpr const char* kDll = "gfsdk_waveworks.win64.dll";

PFN_Simulation_CreateD3D11_NDA g_origCreate = nullptr;
PFN_Simulation_UpdateProperties g_origUpdate = nullptr;
PFN_Simulation_SetTime g_origSetTime = nullptr;
PFN_Quadtree_CreateD3D11 g_origQuadtreeCreate = nullptr;
PFN_Simulation_GetConservativeMaxDisplacementEstimate g_getMaxDisplacement = nullptr;
PFN_Quadtree_SetFrustumCullMargin g_setCullMargin = nullptr;

// Captured from the game's calls. The settings/params pointers are the game's globals.
std::atomic<Simulation*> g_sim{nullptr};
std::atomic<Quadtree*> g_quadtree{nullptr};
std::atomic<const SimulationSettings*> g_gameSettings{nullptr};
std::atomic<const SimulationParams*> g_gameParams{nullptr};
uint32_t g_appliedVersion = 0;  // config::Version() last pushed into the simulation (SetTime thread)

void LogState(const char* tag, const SimulationSettings& s, const SimulationParams& p) {
    LOG("%s settings: detail=%d fft_period=%.2f beaufort=%d readback=%d fifo=%u aniso=%u threading=%d gpus=%d flags=%d%d%d%d",
        tag, s.detail_level, s.fft_period, s.use_Beaufort_scale, s.readback_displacements, s.num_readback_FIFO_entries,
        s.aniso_level, s.CPU_simulation_threading_model, s.num_GPUs, s.use_texture_arrays, s.enable_CUDA_timers,
        s.enable_gfx_timers, s.enable_CPU_timers);
    LOG("%s params:   amp=%.4f wind_dir=(%.3f,%.3f) wind_speed=%.3f wind_dep=%.3f choppy=%.3f small_frac=%.3f "
        "time_scale=%.3f foam(thr=%.3f amt=%.3f diss=%.3f fall=%.4f)",
        tag, p.wave_amplitude, p.wind_dir.x, p.wind_dir.y, p.wind_speed, p.wind_dependency, p.choppy_scale,
        p.small_wave_fraction, p.time_scale, p.foam_generation_threshold, p.foam_generation_amount,
        p.foam_dissipation_speed, p.foam_falloff_speed);
}

// Returns false (and leaves s/p as the game's values) when the feature is disabled.
bool Transform(const SimulationSettings* in_s, const SimulationParams* in_p, SimulationSettings& s, SimulationParams& p) {
    s = *in_s;
    p = *in_p;
    const Config::Waves c = config::Get().waves;
    if (!c.enabled) return false;
    ResolveBeaufort(s, p);
    p.wave_amplitude *= c.amplitude_scale;
    p.wind_speed *= c.wind_speed_scale;
    p.choppy_scale *= c.choppy_scale_multiplier;
    if (c.small_wave_fraction >= 0) p.small_wave_fraction = c.small_wave_fraction;
    if (c.fft_period > 0) s.fft_period = c.fft_period;
    return true;
}

// JC3 sets the quadtree's frustum-cull margin from the max-displacement estimate once at init
// (0x140337C51). Refresh it whenever the waves change so tall crests aren't culled at screen edges.
void RefreshCullMargin() {
    Simulation* sim = g_sim.load();
    Quadtree* qt = g_quadtree.load();
    if (!sim || !qt) return;
    float margin = g_getMaxDisplacement(sim);
    if (g_setCullMargin(qt, margin) != 0) LOG("waves: SetFrustumCullMargin(%.2f) failed", margin);
}

Result ApplyUpdate(Simulation* sim, const SimulationSettings* settings, const SimulationParams* params, const char* why) {
    SimulationSettings s;
    SimulationParams p;
    bool modded = Transform(settings, params, s, p);
    LogState(why, *settings, *params);
    if (modded) LogState("        mod ", s, p);
    Result r = g_origUpdate(sim, &s, &p);
    if (r != 0) LOG("waves: UpdateProperties -> %d", r);
    RefreshCullMargin();
    return r;
}

Result __cdecl CreateHook(const SimulationSettings* settings, const SimulationParams* params, void* cpu_scheduler,
                          void* device, Simulation** out_sim) {
    g_gameSettings = settings;
    g_gameParams = params;
    g_appliedVersion = config::Version();
    SimulationSettings s;
    SimulationParams p;
    bool modded = Transform(settings, params, s, p);
    LogState("Create  game", *settings, *params);
    if (modded) LogState("        mod ", s, p);
    Result r = g_origCreate(&s, &p, cpu_scheduler, device, out_sim);
    if (r == 0 && out_sim) g_sim = *out_sim;
    LOG("waves: Create -> %d, sim=%p", r, out_sim ? *out_sim : nullptr);
    return r;
}

// The game only calls this when its params change (weather etc.), so logging every call is cheap.
Result __cdecl UpdateHook(Simulation* sim, const SimulationSettings* settings, const SimulationParams* params) {
    g_sim = sim;
    g_gameSettings = settings;
    g_gameParams = params;
    return ApplyUpdate(sim, settings, params, "Update  game");
}

Result __cdecl QuadtreeCreateHook(const void* params, void* device, Quadtree** out) {
    Result r = g_origQuadtreeCreate(params, device, out);
    if (r == 0 && out) g_quadtree = *out;
    LOG("waves: Quadtree create -> %d, quadtree=%p", r, out ? *out : nullptr);
    return r;
}

// Called every frame from the simulation step, right before the kick, so re-applying here happens
// in the same order the game itself updates the simulation.
Result __cdecl SetTimeHook(Simulation* sim, double time) {
    uint32_t version = config::Version();
    if (version != g_appliedVersion) {
        g_appliedVersion = version;
        const SimulationSettings* s = g_gameSettings.load();
        const SimulationParams* p = g_gameParams.load();
        if (s && p) ApplyUpdate(sim, s, p, "Reload  game");
    }
    return g_origSetTime(sim, time);
}

template <typename T>
bool Hook(HMODULE exe, const char* func, void* replacement, T& original) {
    HMODULE ww = GetModuleHandleA(kDll);
    // Resolve the real target ourselves so the hook works even if the loader hasn't bound the slot yet.
    original = reinterpret_cast<T>(GetProcAddress(ww, func));
    bool bound = false;
    void* prev = HookIat(exe, kDll, func, replacement, &bound);
    if (!prev || !original) {
        LOG("waves: failed to hook %s (iat=%p, export=%p)", func, prev, original);
        return false;
    }
    LOG("waves: hooked %s (export %p, slot was %s)", func, original, bound ? "bound" : "UNBOUND");
    return true;
}

}  // namespace

void Install() {
    HMODULE ww = GetModuleHandleA(kDll);
    if (!ww) {
        LOG("waves: %s not loaded, skipping", kDll);
        return;
    }
    g_getMaxDisplacement = reinterpret_cast<PFN_Simulation_GetConservativeMaxDisplacementEstimate>(
        GetProcAddress(ww, "GFSDK_WaveWorks_Simulation_GetConservativeMaxDisplacementEstimate"));
    g_setCullMargin = reinterpret_cast<PFN_Quadtree_SetFrustumCullMargin>(
        GetProcAddress(ww, "GFSDK_WaveWorks_Quadtree_SetFrustumCullMargin"));

    HMODULE exe = GetModuleHandleW(nullptr);
    Hook(exe, "GFSDK_WaveWorks_Simulation_CreateD3D11_NDA", reinterpret_cast<void*>(&CreateHook), g_origCreate);
    Hook(exe, "GFSDK_WaveWorks_Simulation_UpdateProperties", reinterpret_cast<void*>(&UpdateHook), g_origUpdate);
    Hook(exe, "GFSDK_WaveWorks_Simulation_SetTime", reinterpret_cast<void*>(&SetTimeHook), g_origSetTime);
    Hook(exe, "GFSDK_WaveWorks_Quadtree_CreateD3D11", reinterpret_cast<void*>(&QuadtreeCreateHook), g_origQuadtreeCreate);
}

}  // namespace jc3mod::features::waves
