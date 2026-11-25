// Verifies waveworks::ResolveBeaufort against the real DLL.
//
// gfsdk_waveworks.win64.dll converts (settings, params) into its internal per-cascade
// parameters with a pure function at RVA 0x2CB0. We run it on the game-style Beaufort input
// and on our resolved explicit input; the internal output must be identical.
//
// Usage: beaufort_equivalence.exe <path to gfsdk_waveworks.win64.dll>
#include <Windows.h>

#include <cstdio>
#include <cstring>

#include "sdk/waveworks.h"

using namespace waveworks;

using ConvertFn = void(__cdecl*)(const SimulationSettings*, const SimulationParams*, void* out);
constexpr uintptr_t kConvertRva = 0x2CB0;
constexpr DWORD kExpectedTimestamp = 1443547450;
constexpr size_t kOutSize = 0x400;  // internal struct is < 0x150 bytes; leave slack

int main(int argc, char** argv) {
    if (argc < 2) {
        fprintf(stderr, "usage: %s <gfsdk_waveworks.win64.dll>\n", argv[0]);
        return 2;
    }
    // The DLL's own initialization fails outside the game (ERROR_DLL_INIT_FAILED), but the
    // converter is pure (it only calls the statically linked powf), so map the image without
    // running DllMain or binding imports.
    HMODULE dll = LoadLibraryExA(argv[1], nullptr, DONT_RESOLVE_DLL_REFERENCES);
    if (!dll) {
        fprintf(stderr, "LoadLibrary failed: %lu\n", GetLastError());
        return 2;
    }
    auto base = reinterpret_cast<BYTE*>(dll);
    auto nt = reinterpret_cast<IMAGE_NT_HEADERS*>(base + reinterpret_cast<IMAGE_DOS_HEADER*>(base)->e_lfanew);
    if (nt->FileHeader.TimeDateStamp != kExpectedTimestamp) {
        fprintf(stderr, "unexpected DLL build (timestamp %lu)\n", nt->FileHeader.TimeDateStamp);
        return 2;
    }
    auto convert = reinterpret_cast<ConvertFn>(base + kConvertRva);

    SimulationSettings settings{};
    settings.detail_level = High;
    settings.fft_period = 1000.0f;
    settings.use_Beaufort_scale = true;
    settings.readback_displacements = true;
    settings.num_readback_FIFO_entries = 4;
    settings.aniso_level = 4;
    settings.num_GPUs = 1;

    SimulationParams params{};
    params.wave_amplitude = 123.0f;  // must be ignored in Beaufort mode
    params.wind_dir = {0.8f, 0.6f};
    params.wind_dependency = 0.95f;
    params.choppy_scale = 456.0f;  // must be ignored in Beaufort mode
    params.small_wave_fraction = 0.1f;
    params.time_scale = 1.0f;

    int failures = 0, cases = 0;
    for (float b = 0.0f; b <= 13.0f; b += 0.125f) {
        params.wind_speed = b;
        alignas(16) unsigned char expected[kOutSize] = {}, actual[kOutSize] = {};
        convert(&settings, &params, expected);

        SimulationSettings s = settings;
        SimulationParams p = params;
        ResolveBeaufort(s, p);
        convert(&s, &p, actual);

        // Scaling the resolved amplitude must change exactly the four per-cascade amplitudes
        // (internal offset 0x10 + i*0x4C) by that factor, and nothing else.
        alignas(16) unsigned char scaled[kOutSize] = {};
        p.wave_amplitude *= 20.0f;
        convert(&s, &p, scaled);
        for (size_t i = 0; i < kOutSize; i += 4) {
            bool is_amp = i >= 0x10 && (i - 0x10) % 0x4C == 0 && (i - 0x10) / 0x4C < 4;
            float a, sc;
            memcpy(&a, actual + i, 4);
            memcpy(&sc, scaled + i, 4);
            if (is_amp ? sc != a * 20.0f : memcmp(&a, &sc, 4) != 0) {
                printf("  beaufort=%.3f  scaled +0x%03zx: %.9g -> %.9g\n", b, i, a, sc);
                ++failures;
            }
        }

        ++cases;
        if (memcmp(expected, actual, kOutSize) != 0) {
            ++failures;
            for (size_t i = 0; i < kOutSize; i += 4) {
                float e, a;
                memcpy(&e, expected + i, 4);
                memcpy(&a, actual + i, 4);
                if (memcmp(&e, &a, 4) != 0) printf("  beaufort=%.3f  +0x%03zx expected %.9g got %.9g\n", b, i, e, a);
            }
        }
    }
    printf("%d/%d cases identical\n", cases - failures, cases);
    return failures ? 1 : 0;
}
