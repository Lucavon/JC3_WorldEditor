// jc3mod: loaded into JustCause3.exe as a dinput8.dll proxy.
//
// JustCause3.exe statically imports DINPUT8.dll!DirectInput8Create, and dinput8 is not a
// KnownDLL, so a dinput8.dll in the game folder is loaded from there during process start,
// before any game code runs. We forward DirectInput8Create to the real system DLL and use
// DllMain to install hooks.
#include <Windows.h>

#include <string>

#include "config.h"
#include "features/camera.h"
#include "features/coords.h"
#include "features/dropzone.h"
#include "features/place_tool.h"
#include "features/editor_link.h"
#include "features/mods.h"
#include "features/nav_probe.h"
#include "features/craters.h"
#include "features/fast_start.h"
#include "features/feature.h"
#include "features/file_log.h"
#include "features/fpv.h"
#include "features/fkeys.h"
#include "features/harness.h"
#include "features/horizon.h"
#include "features/level_design.h"
#include "features/live_roads.h"
#include "features/terrain_diag.h"
#include "features/hot_reload.h"
#include "features/location_reload.h"
#include "features/map_ui.h"
#include "features/npc_spawn.h"
#include "features/sculpt3d_tool.h"
#include "features/teleport.h"
#include "features/toggles.h"
#include "features/waves.h"
#include "features/world_edge.h"
#include "features/world_reload.h"
#include "features/world_size.h"
#include "features/world_time.h"
#include "log.h"

namespace {

// Every feature, installed in this order. Each one is switched on/off by `enabled` in its own
// jc3mod.ini section, live; see features/feature.h for the conventions.
constexpr jc3mod::Feature kFeatures[] = {
    {"waves", jc3mod::features::waves::Install},
    {"hot_reload", jc3mod::features::hot_reload::Install},
    {"location_reload", jc3mod::features::location_reload::Install},
    {"coords", jc3mod::features::coords::Install},
    {"teleport", jc3mod::features::teleport::Install},
    {"file_log", jc3mod::features::file_log::Install},
    {"fast_start", jc3mod::features::fast_start::Install},
    {"horizon", jc3mod::features::horizon::Install},
    {"terrain_diag", jc3mod::features::terrain_diag::Install},
    {"dropzone", jc3mod::features::dropzone::Install},
    {"mods", jc3mod::features::mods::Install},
    {"npc_spawn", jc3mod::features::npc_spawn::Install},
    {"harness", jc3mod::features::harness::Install},
    {"camera", jc3mod::features::camera::Install},
    {"world_time", jc3mod::features::world_time::Install},
    {"nav_probe", jc3mod::features::nav_probe::Install},
    {"world_edge", jc3mod::features::world_edge::Install},
    {"world_size", jc3mod::features::world_size::Install},
    {"world_reload", jc3mod::features::world_reload::Install},
    {"live_roads", jc3mod::features::live_roads::Install},
    {"toggles", jc3mod::features::toggles::Install},
    {"map_ui", jc3mod::features::map_ui::Install},
    {"editor_link", jc3mod::features::editor_link::Install},
    {"fkeys", jc3mod::features::fkeys::Install},
    {"level_design", jc3mod::features::level_design::Install},
    {"craters", jc3mod::features::craters::Install},
    {"fpv", jc3mod::features::fpv::Install},
    {"sculpt3d_tool", jc3mod::features::sculpt3d_tool::Install},
};

std::wstring ModuleDir(HMODULE mod) {
    wchar_t path[MAX_PATH];
    DWORD n = GetModuleFileNameW(mod, path, MAX_PATH);
    std::wstring s(path, n);
    return s.substr(0, s.find_last_of(L"\\/"));
}

void Startup(HMODULE self) {
    std::wstring dir = ModuleDir(self);
    jc3mod::log::Init(dir.c_str());
    LOG("jc3mod loaded (built " __DATE__ " " __TIME__ ") into pid %lu", GetCurrentProcessId());

    jc3mod::config::Init(dir.c_str());
    for (const auto& f : kFeatures) {
        LOG("installing feature '%s'", f.name);
        f.install();
    }
}

}  // namespace

// --- dinput8 forwarding -------------------------------------------------------------------

using PFN_DirectInput8Create = HRESULT(WINAPI*)(HINSTANCE, DWORD, const GUID&, void**, void*);

extern "C" HRESULT WINAPI Proxy_DirectInput8Create(HINSTANCE inst, DWORD version, const GUID& riid, void** out, void* outer) {
    static PFN_DirectInput8Create real = [] {
        wchar_t path[MAX_PATH];
        UINT n = GetSystemDirectoryW(path, MAX_PATH);
        std::wstring dll = std::wstring(path, n) + L"\\dinput8.dll";
        HMODULE mod = LoadLibraryW(dll.c_str());
        auto fn = mod ? reinterpret_cast<PFN_DirectInput8Create>(GetProcAddress(mod, "DirectInput8Create")) : nullptr;
        LOG("dinput8: forwarding to %ls (%p)", dll.c_str(), fn);
        return fn;
    }();
    return real ? real(inst, version, riid, out, outer) : E_FAIL;
}

BOOL APIENTRY DllMain(HMODULE self, DWORD reason, LPVOID reserved) {
    if (reason == DLL_PROCESS_ATTACH) {
        DisableThreadLibraryCalls(self);
        Startup(self);
    } else if (reason == DLL_PROCESS_DETACH && reserved == nullptr) {  // FreeLibrary (at process exit `reserved` is set and the threads are gone already)
        jc3mod::features::place_tool::Shutdown();
    }
    return TRUE;
}
