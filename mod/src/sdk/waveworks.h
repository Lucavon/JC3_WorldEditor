// NVIDIA WaveWorks 1.x ABI as used by JC3 (gfsdk_waveworks.win64.dll, PE timestamp 1443547450).
//
// Offsets were verified against the DLL's parameter-conversion routine (RVA 0x2CB0, see
// docs/waveworks.md). Field names follow the public WaveWorks 1.x headers; names marked (?) are
// not confirmed by the disassembly, only their offset/size.
#pragma once
#include <cmath>
#include <cstdint>

namespace waveworks {

using Result = int32_t;  // gfsdk_waveworks_result: 0 = OK, -1 = FAIL, -2 = INTERNAL_ERROR
using Simulation = void;  // opaque GFSDK_WaveWorks_Simulation*
using Quadtree = void;    // opaque GFSDK_WaveWorks_Quadtree*

struct float2 { float x, y; };

enum DetailLevel : int32_t { Normal = 0, High = 1, Extreme = 2 };

struct SimulationSettings {
    DetailLevel detail_level;            // 0x00  FFT res: Normal 128, High 256, Extreme 512
    float fft_period;                    // 0x04  metres, size of the largest cascade
    bool use_Beaufort_scale;             // 0x08  if set, amplitude/choppy/foam come from tables
    bool readback_displacements;         // 0x09  CPU readback (needed for GetDisplacements)
    uint8_t _pad0a[2];
    uint32_t num_readback_FIFO_entries;  // 0x0C  for GetArchivedDisplacements
    uint8_t aniso_level;                 // 0x10  clamped to [1,16]
    uint8_t _pad11[3];
    int32_t CPU_simulation_threading_model;  // 0x14 (?)
    int32_t num_GPUs;                    // 0x18  clamped to [1,4]
    bool use_texture_arrays;             // 0x1C (?)
    bool enable_CUDA_timers;             // 0x1D (?)
    bool enable_gfx_timers;              // 0x1E (?)
    bool enable_CPU_timers;              // 0x1F (?)
};
static_assert(sizeof(SimulationSettings) == 0x20);

struct SimulationParams {
    float wave_amplitude;             // 0x00  global wave height scale   (ignored in Beaufort mode)
    float2 wind_dir;                  // 0x04
    float wind_speed;                 // 0x0C  m/s, or Beaufort number in Beaufort mode
    float wind_dependency;            // 0x10
    float choppy_scale;               // 0x14  horizontal displacement     (ignored in Beaufort mode)
    float small_wave_fraction;        // 0x18
    float time_scale;                 // 0x1C
    float foam_generation_threshold;  // 0x20                              (ignored in Beaufort mode)
    float foam_generation_amount;     // 0x24                              (ignored in Beaufort mode)
    float foam_dissipation_speed;     // 0x28                              (ignored in Beaufort mode)
    float foam_falloff_speed;         // 0x2C                              (ignored in Beaufort mode)
};
static_assert(sizeof(SimulationParams) == 0x30);

using PFN_Simulation_CreateD3D11_NDA = Result(__cdecl*)(const SimulationSettings*, const SimulationParams*,
                                                        void* cpu_scheduler, void* d3d11_device,
                                                        Simulation** out_sim);
using PFN_Simulation_UpdateProperties = Result(__cdecl*)(Simulation*, const SimulationSettings*,
                                                         const SimulationParams*);
using PFN_Simulation_SetTime = Result(__cdecl*)(Simulation*, double app_time);
using PFN_Simulation_GetConservativeMaxDisplacementEstimate = float(__cdecl*)(Simulation*);
using PFN_Quadtree_CreateD3D11 = Result(__cdecl*)(const void* quadtree_params, void* d3d11_device, Quadtree** out);
using PFN_Quadtree_SetFrustumCullMargin = Result(__cdecl*)(Quadtree*, float margin);

// Built-in Beaufort tables (13 entries, index = floor(Beaufort), lerped by the fraction;
// Beaufort > 11 extrapolates between entries 11 and 12). wave_amplitude is a constant 0.7
// and choppy_scale a constant 1.0 across the whole table.
namespace beaufort {
inline constexpr float kWaveAmplitude = 0.7f;
inline constexpr float kChoppyScale = 1.0f;
inline constexpr float kWindSpeed[13] = {0.0f, 0.6f, 2.0f, 3.0f, 6.0f, 8.1f, 10.8f, 13.9f, 17.2f, 20.8f, 24.7f, 28.6f, 32.8f};
inline constexpr float kFoamGenerationThreshold[13] = {0.3f, 0.3f, 0.3f, 0.3f, 0.24f, 0.27f, 0.27f, 0.3f, 0.3f, 0.3f, 0.3f, 0.3f, 0.3f};
inline constexpr float kFoamGenerationAmount[13] = {0.0f, 0.0f, 0.0f, 0.0f, 0.13f, 0.13f, 0.13f, 0.13f, 0.13f, 0.13f, 0.13f, 0.13f, 0.13f};
inline constexpr float kFoamDissipationSpeed[13] = {1.0f, 1.0f, 1.0f, 0.8f, 0.7f, 0.6f, 0.6f, 0.6f, 0.7f, 0.8f, 0.9f, 1.0f, 1.1f};
inline constexpr float kFoamFalloffSpeed[13] = {0.985f, 0.985f, 0.985f, 0.985f, 0.985f, 0.985f, 0.985f, 0.988f, 0.985f, 0.985f, 0.986f, 0.988f, 0.988f};

inline float Lerp(const float (&table)[13], int i, float t) { return table[i] + (table[i + 1] - table[i]) * t; }
}  // namespace beaufort

// Turns Beaufort-mode settings/params into the equivalent explicit (non-Beaufort) values, using
// the same math as the DLL's settings/params conversion (RVA 0x2CB0). No-op if Beaufort is off.
inline void ResolveBeaufort(SimulationSettings& s, SimulationParams& p) {
    if (!s.use_Beaufort_scale) return;
    float b = p.wind_speed;
    float whole = std::floor(b);
    int i = static_cast<int>(whole);
    float t = b - whole;
    if (i > 11) {
        i = 11;
        t = b - 11.0f;
    } else if (i < 0) {
        i = 0;
        t = 0.0f;
    }
    using namespace beaufort;
    s.use_Beaufort_scale = false;
    p.wave_amplitude = kWaveAmplitude;
    p.choppy_scale = kChoppyScale;
    p.wind_speed = Lerp(kWindSpeed, i, t);
    p.foam_generation_threshold = Lerp(kFoamGenerationThreshold, i, t);
    p.foam_generation_amount = Lerp(kFoamGenerationAmount, i, t);
    p.foam_dissipation_speed = Lerp(kFoamDissipationSpeed, i, t);
    p.foam_falloff_speed = Lerp(kFoamFalloffSpeed, i, t);
}

}  // namespace waveworks
