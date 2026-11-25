#include "config.h"

#include <Windows.h>

#include <algorithm>
#include <atomic>
#include <cstdio>
#include <cstring>
#include <cwchar>
#include <string>

#include "log.h"

namespace jc3mod::config {
namespace {

constexpr DWORD kPollMs = 500;

std::wstring g_path;
SRWLOCK g_lock = SRWLOCK_INIT;
Config g_config;  // guarded by g_lock
std::atomic<uint32_t> g_version{0};

float ReadFloat(const wchar_t* section, const wchar_t* key, float def) {
    wchar_t buf[64];
    GetPrivateProfileStringW(section, key, L"", buf, 64, g_path.c_str());
    if (!buf[0]) return def;
    wchar_t* end;
    float v = wcstof(buf, &end);
    return end != buf ? v : def;
}

bool ReadBool(const wchar_t* section, const wchar_t* key, bool def) {
    return GetPrivateProfileIntW(section, key, def ? 1 : 0, g_path.c_str()) != 0;
}

// Virtual-key code from "F9", "R", "5" or a number ("120", "0x78").
int ReadKey(const wchar_t* section, const wchar_t* key, int def) {
    wchar_t buf[32];
    GetPrivateProfileStringW(section, key, L"", buf, 32, g_path.c_str());
    if (!buf[0]) return def;
    if ((buf[0] == L'F' || buf[0] == L'f') && buf[1] >= L'1' && buf[1] <= L'9') {
        int n = _wtoi(buf + 1);
        if (n >= 1 && n <= 24) return VK_F1 + n - 1;
    }
    if (_wcsnicmp(buf, L"NUMPAD", 6) == 0 && buf[6] >= L'0' && buf[6] <= L'9' && !buf[7]) return VK_NUMPAD0 + (buf[6] - L'0');
    if (!buf[1] && ((buf[0] >= L'A' && buf[0] <= L'Z') || (buf[0] >= L'0' && buf[0] <= L'9'))) return buf[0];
    if (!buf[1] && buf[0] >= L'a' && buf[0] <= L'z') return buf[0] - L'a' + L'A';
    wchar_t* end;
    long v = wcstol(buf, &end, 0);
    return end != buf && v > 0 && v < 256 ? static_cast<int>(v) : def;
}

// Like ReadKey, but an empty value or "none"/"off"/"0" unbinds (0); a missing key keeps `def`.
int ReadKeyOrNone(const wchar_t* section, const wchar_t* key, int def) {
    wchar_t buf[32];
    GetPrivateProfileStringW(section, key, L"?", buf, 32, g_path.c_str());
    if (wcscmp(buf, L"?") == 0) return def;
    if (!buf[0] || _wcsicmp(buf, L"none") == 0 || _wcsicmp(buf, L"off") == 0 || wcscmp(buf, L"0") == 0) return 0;
    return ReadKey(section, key, def);
}

Config Load() {
    Config c;
    auto& w = c.waves;
    w.enabled = ReadBool(L"waves", L"enabled", w.enabled);
    w.amplitude_scale = ReadFloat(L"waves", L"amplitude_scale", w.amplitude_scale);
    w.wind_speed_scale = ReadFloat(L"waves", L"wind_speed_scale", w.wind_speed_scale);
    w.choppy_scale_multiplier = ReadFloat(L"waves", L"choppy_scale_multiplier", w.choppy_scale_multiplier);
    w.small_wave_fraction = ReadFloat(L"waves", L"small_wave_fraction", w.small_wave_fraction);
    w.fft_period = ReadFloat(L"waves", L"fft_period", w.fft_period);
    auto& h = c.hot_reload;
    h.enabled = ReadBool(L"hot_reload", L"enabled", h.enabled);
    h.key = ReadKeyOrNone(L"hot_reload", L"key", h.key);
    h.dump_key = ReadKey(L"hot_reload", L"dump_key", h.dump_key);
    auto& lr = c.location_reload;
    lr.enabled = ReadBool(L"location_reload", L"enabled", lr.enabled);
    lr.key = ReadKeyOrNone(L"location_reload", L"key", lr.key);
    GetPrivateProfileStringW(L"location_reload", L"filter", L"dropzone", lr.filter, 256, g_path.c_str());
    lr.probe_key = ReadKey(L"location_reload", L"probe_key", lr.probe_key);
    {
        wchar_t buf[128];
        GetPrivateProfileStringW(L"location_reload", L"probe", L"asset_tests", buf, 128, g_path.c_str());
        size_t n = 0;
        for (const wchar_t* p = buf; *p && n + 1 < sizeof lr.probe; ++p) lr.probe[n++] = *p < 0x80 ? static_cast<char>(*p) : '?';
        lr.probe[n] = 0;
    }
    auto& k = c.coords;
    k.enabled = ReadBool(L"coords", L"enabled", k.enabled);
    k.key = ReadKey(L"coords", L"key", k.key);
    k.scale = ReadFloat(L"coords", L"scale", k.scale);
    k.x = ReadFloat(L"coords", L"x", k.x);
    k.y = ReadFloat(L"coords", L"y", k.y);
    auto& t = c.teleport;
    t.enabled = ReadBool(L"teleport", L"enabled", t.enabled);
    wchar_t mode[32];
    GetPrivateProfileStringW(L"teleport", L"mode", L"fast_travel", mode, 32, g_path.c_str());
    t.mode = _wcsicmp(mode, L"instant") == 0 ? Config::Teleport::kInstant
             : _wcsicmp(mode, L"load") == 0  ? Config::Teleport::kLoad
                                             : Config::Teleport::kFastTravel;
    t.fade_time = ReadFloat(L"teleport", L"fade_time", t.fade_time);
    for (int i = 0; i < Config::Teleport::kSlots; ++i) {
        wchar_t key[16], pos[16], buf[96];
        swprintf(key, 16, L"key%d", i + 1);
        swprintf(pos, 16, L"pos%d", i + 1);
        auto& s = t.slots[i];
        s.key = ReadKey(L"teleport", key, 0);
        GetPrivateProfileStringW(L"teleport", pos, L"", buf, 96, g_path.c_str());
        for (wchar_t* p = buf; *p; ++p) {
            if (*p == L',' || *p == L';') *p = L' ';
        }
        s.set = swscanf_s(buf, L"%f %f %f %f", &s.x, &s.y, &s.z, &s.heading) >= 3;
    }
    auto& ns = c.npc_spawn;
    ns.enabled = ReadBool(L"npc_spawn", L"enabled", ns.enabled);
    ns.distance = ReadFloat(L"npc_spawn", L"distance", ns.distance);
    ns.height = ReadFloat(L"npc_spawn", L"height", ns.height);
    for (int i = 0; i < Config::NpcSpawn::kSlots; ++i) {
        wchar_t key[16], tags[16], buf[96];
        swprintf(key, 16, L"key%d", i + 1);
        swprintf(tags, 16, L"tags%d", i + 1);
        auto& s = ns.slots[i];
        s.key = ReadKey(L"npc_spawn", key, 0);
        GetPrivateProfileStringW(L"npc_spawn", tags, L"", buf, 96, g_path.c_str());
        size_t n = 0;
        for (const wchar_t* p = buf; *p && n + 1 < sizeof s.tags; ++p) s.tags[n++] = *p < 0x80 ? static_cast<char>(*p) : '?';
        s.tags[n] = 0;
    }
    c.fast_start.skip_intro =ReadBool(L"fast_start", L"skip_intro", c.fast_start.skip_intro);
    c.fast_start.skip_logos = ReadBool(L"fast_start", L"skip_logos", c.fast_start.skip_logos);
    c.fast_start.offline = ReadBool(L"fast_start", L"offline", c.fast_start.offline);
    auto& f = c.file_log;
    f.enabled = ReadBool(L"file_log", L"enabled", f.enabled);
    GetPrivateProfileStringW(L"file_log", L"filter", L"dropzone", f.filter, 128, g_path.c_str());
    auto& dz = c.dropzone;
    dz.over_dlc = ReadBool(L"dropzone", L"over_dlc", dz.over_dlc);
    dz.priority = GetPrivateProfileIntW(L"dropzone", L"priority", dz.priority, g_path.c_str());
    auto& hz = c.horizon;
    hz.enabled = ReadBool(L"horizon", L"enabled", hz.enabled);
    hz.log_key = ReadKey(L"horizon", L"log_key", hz.log_key);
    hz.cycle_key = ReadKey(L"horizon", L"cycle_key", hz.cycle_key);
    hz.strong_scale = ReadFloat(L"horizon", L"strong_scale", hz.strong_scale);
    c.terrain_diag.fixed_projection = ReadBool(L"terrain_diag", L"fixed_projection", c.terrain_diag.fixed_projection);
    GetPrivateProfileStringW(L"terrain_diag", L"shader_dir", L"", c.terrain_diag.shader_dir, 260, g_path.c_str());
    c.world_edge.enabled = ReadBool(L"world_edge", L"enabled", c.world_edge.enabled);
    c.world_edge.key = ReadKey(L"world_edge", L"key", c.world_edge.key);
    c.no_water_fog.enabled = ReadBool(L"no_water_fog", L"enabled", c.no_water_fog.enabled);
    auto& md = c.mods;
    md.enabled = ReadBool(L"mods", L"enabled", md.enabled);
    md.priority = GetPrivateProfileIntW(L"mods", L"priority", md.priority, g_path.c_str());
    GetPrivateProfileStringW(L"mods", L"paths", L"", md.paths, 512, g_path.c_str());
    auto& hn = c.harness;
    hn.enabled = ReadBool(L"harness", L"enabled", hn.enabled);
    GetPrivateProfileStringW(L"harness", L"pipe", L"jc3mod", hn.pipe, 64, g_path.c_str());
    GetPrivateProfileStringW(L"harness", L"shot_dir", L"workspace\\build\\shots", hn.shot_dir, 260, g_path.c_str());
    auto& fk = c.fkeys;
    fk.enabled = ReadBool(L"fkeys", L"enabled", fk.enabled);
    fk.hud = ReadKeyOrNone(L"fkeys", L"hud", fk.hud);
    fk.god = ReadKeyOrNone(L"fkeys", L"god", fk.god);
    fk.time_back = ReadKeyOrNone(L"fkeys", L"time_back", fk.time_back);
    fk.time_forward = ReadKeyOrNone(L"fkeys", L"time_forward", fk.time_forward);
    fk.reload_terrain = ReadKeyOrNone(L"fkeys", L"reload_terrain", fk.reload_terrain);
    fk.reload_locations = ReadKeyOrNone(L"fkeys", L"reload_locations", fk.reload_locations);
    fk.weather = ReadKeyOrNone(L"fkeys", L"weather", fk.weather);
    fk.time_step = ReadFloat(L"fkeys", L"time_step", fk.time_step);
    for (int i = 0; i < Config::Fkeys::kTeleports; ++i) {
        wchar_t key[16], slot[16];
        swprintf(key, 16, L"tp%d_key", i + 1);
        swprintf(slot, 16, L"tp%d_slot", i + 1);
        fk.tp[i].key = ReadKeyOrNone(L"fkeys", key, fk.tp[i].key);
        fk.tp[i].slot = GetPrivateProfileIntW(L"fkeys", slot, fk.tp[i].slot, g_path.c_str());
    }
    auto& ld = c.level_design;
    ld.speed = ReadFloat(L"level_design", L"speed", ld.speed);
    ld.mouse_sensitivity = ReadFloat(L"level_design", L"mouse_sensitivity", ld.mouse_sensitivity);
    ld.boost = ReadFloat(L"level_design", L"boost", ld.boost);
    {
        static const wchar_t* const kSnapKeys[3][3] = {{L"snap_shift_move", L"snap_shift_rot", L"snap_shift_scale"},
                                                       {L"snap_ctrl_move", L"snap_ctrl_rot", L"snap_ctrl_scale"},
                                                       {L"snap_ctrlshift_move", L"snap_ctrlshift_rot", L"snap_ctrlshift_scale"}};
        float* const dst[3] = {ld.snap_shift, ld.snap_ctrl, ld.snap_both};
        for (int l = 0; l < 3; ++l) {
            for (int j = 0; j < 3; ++j) dst[l][j] = std::max(0.0f, ReadFloat(L"level_design", kSnapKeys[l][j], dst[l][j]));
        }
        static const wchar_t* const kNudgeKeys[4] = {L"nudge_step", L"nudge_shift", L"nudge_ctrl", L"nudge_ctrlshift"};
        for (int j = 0; j < 4; ++j) ld.nudge[j] = std::max(0.0f, ReadFloat(L"level_design", kNudgeKeys[j], ld.nudge[j]));
    }
    ld.outline_width = std::max(0, std::min(255, static_cast<int>(ReadFloat(L"level_design", L"outline_width", static_cast<float>(ld.outline_width)))));
    auto& el = c.editor_link;
    c.fpv_hud.hud = ReadBool(L"fpv", L"hud", c.fpv_hud.hud);
    c.fpv_hud.hide_game_hud = ReadBool(L"fpv", L"hide_game_hud", c.fpv_hud.hide_game_hud);
    el.enabled = ReadBool(L"editor_link", L"enabled", el.enabled);
    el.port = GetPrivateProfileIntW(L"editor_link", L"port", el.port, g_path.c_str());
    el.max_clients = GetPrivateProfileIntW(L"editor_link", L"max_clients", el.max_clients, g_path.c_str());
    c.ui_hd.enabled = ReadBool(L"ui_hd", L"enabled", c.ui_hd.enabled);
    c.ui_hd.scale = std::max(0.5f, std::min(3.0f, ReadFloat(L"ui_hd", L"scale", c.ui_hd.scale)));
    {   // [place_tool] (S3D-P)
        auto& pt = c.place_tool;
        pt.enabled = ReadBool(L"place_tool", L"enabled", pt.enabled);
        pt.key = ReadKeyOrNone(L"place_tool", L"key", pt.key);
        pt.rotate_step = std::max(1.0f, ReadFloat(L"place_tool", L"rotate_step", pt.rotate_step));
        pt.max_tilt = std::max(0.0f, std::min(85.0f, ReadFloat(L"place_tool", L"max_tilt", pt.max_tilt)));
        pt.align = ReadBool(L"place_tool", L"align", pt.align);
        pt.scatter_count = std::max(2, std::min(40, static_cast<int>(GetPrivateProfileIntW(L"place_tool", L"scatter_count", static_cast<UINT>(pt.scatter_count), g_path.c_str()))));
        pt.scatter_radius = std::max(0.5f, std::min(100.0f, ReadFloat(L"place_tool", L"scatter_radius", pt.scatter_radius)));
        pt.brush_radius = std::max(0.5f, std::min(100.0f, ReadFloat(L"place_tool", L"brush_radius", pt.brush_radius)));
        pt.brush_density = std::max(0.1f, std::min(200.0f, ReadFloat(L"place_tool", L"brush_density", pt.brush_density)));
        pt.brush_spacing = std::max(0.1f, std::min(100.0f, ReadFloat(L"place_tool", L"brush_spacing", pt.brush_spacing)));
        pt.brush_scale_min = std::max(0.05f, std::min(20.0f, ReadFloat(L"place_tool", L"brush_scale_min", pt.brush_scale_min)));
        pt.brush_scale_max = std::max(pt.brush_scale_min, std::min(20.0f, ReadFloat(L"place_tool", L"brush_scale_max", pt.brush_scale_max)));
        pt.brush_scale_steps = std::max(1, std::min(8, static_cast<int>(GetPrivateProfileIntW(L"place_tool", L"brush_scale_steps", static_cast<UINT>(pt.brush_scale_steps), g_path.c_str()))));
        pt.brush_random_yaw = ReadBool(L"place_tool", L"brush_random_yaw", pt.brush_random_yaw);
        pt.brush_max_slope = std::max(1.0f, std::min(89.0f, ReadFloat(L"place_tool", L"brush_max_slope", pt.brush_max_slope)));
        pt.brush_max = std::max(1, std::min(1000, static_cast<int>(GetPrivateProfileIntW(L"place_tool", L"brush_max", static_cast<UINT>(pt.brush_max), g_path.c_str()))));
        pt.brush_max_prefab = std::max(1, std::min(200, static_cast<int>(GetPrivateProfileIntW(L"place_tool", L"brush_max_prefab", static_cast<UINT>(pt.brush_max_prefab), g_path.c_str()))));
    }
    {   // [sculpt3d] (S3D-G)
        auto& s3 = c.sculpt3d;
        s3.enabled = ReadBool(L"sculpt3d", L"enabled", s3.enabled);
        s3.key = ReadKeyOrNone(L"sculpt3d", L"key", s3.key);
        s3.radius = ReadFloat(L"sculpt3d", L"radius", s3.radius);
        s3.strength = ReadFloat(L"sculpt3d", L"strength", s3.strength);
        s3.rate_hz = std::max(5.0f, std::min(120.0f, ReadFloat(L"sculpt3d", L"rate_hz", s3.rate_hz)));
        s3.tunnel_speed = ReadFloat(L"sculpt3d", L"tunnel_speed", s3.tunnel_speed);
        s3.tunnel_max = ReadFloat(L"sculpt3d", L"tunnel_max", s3.tunnel_max);
        s3.voxel = ReadFloat(L"sculpt3d", L"voxel", s3.voxel);
        GetPrivateProfileStringW(L"sculpt3d", L"kernel", L"", s3.kernel, 260, g_path.c_str());
    }
    {   // [sculpt3d_live] (S3D-ENG)
        auto& sl = c.sculpt3d_live;
        sl.enabled = ReadBool(L"sculpt3d_live", L"enabled", sl.enabled);
        sl.margin = std::max(0.05f, std::min(8.0f, ReadFloat(L"sculpt3d_live", L"margin", sl.margin)));
        GetPrivateProfileStringW(L"sculpt3d_live", L"patchmesh", L"", sl.patchmesh, 260, g_path.c_str());
        sl.veg = ReadBool(L"sculpt3d_live", L"veg", sl.veg);
        sl.veg_move = std::max(0.0f, std::min(100.0f, ReadFloat(L"sculpt3d_live", L"veg_move", sl.veg_move)));
        sl.lift = ReadBool(L"sculpt3d_live", L"lift", sl.lift);
        sl.skirt = ReadBool(L"sculpt3d_live", L"skirt", sl.skirt);
        sl.rock_mat = static_cast<int>(ReadFloat(L"sculpt3d_live", L"rock_mat", static_cast<float>(sl.rock_mat)));  // signed: -1 = off
    }
    return c;
}

void LogConfig(const Config& c) {
    const auto& w = c.waves;
    LOG("config [waves] enabled=%d amplitude_scale=%.3f wind_speed_scale=%.3f choppy_scale_multiplier=%.3f "
        "small_wave_fraction=%.4f fft_period=%.1f",
        w.enabled, w.amplitude_scale, w.wind_speed_scale, w.choppy_scale_multiplier, w.small_wave_fraction, w.fft_period);
    LOG("config [hot_reload] enabled=%d key=0x%02x", c.hot_reload.enabled, c.hot_reload.key);
    LOG("config [location_reload] enabled=%d key=0x%02x filter=%ls probe_key=0x%02x probe=%s", c.location_reload.enabled,
        c.location_reload.key, c.location_reload.filter, c.location_reload.probe_key, c.location_reload.probe);
    LOG("config [coords] enabled=%d key=0x%02x scale=%.2f x=%.3f y=%.3f", c.coords.enabled, c.coords.key, c.coords.scale,
        c.coords.x, c.coords.y);
    const auto& t = c.teleport;
    LOG("config [teleport] enabled=%d mode=%s fade_time=%.2f", t.enabled, t.mode == 0 ? "fast_travel" : (t.mode == 1 ? "instant" : "load"), t.fade_time);
    for (int i = 0; i < Config::Teleport::kSlots; ++i) {
        const auto& s = t.slots[i];
        if (s.set) LOG("config [teleport] slot %d key=0x%02x pos=%.1f %.1f %.1f", i + 1, s.key, s.x, s.y, s.z);
    }
    LOG("config [npc_spawn] enabled=%d distance=%.1f height=%.1f", c.npc_spawn.enabled, c.npc_spawn.distance, c.npc_spawn.height);
    for (int i = 0; i < Config::NpcSpawn::kSlots; ++i) {
        const auto& s = c.npc_spawn.slots[i];
        if (s.key && s.tags[0]) LOG("config [npc_spawn] slot %d key=0x%02x tags=%s", i + 1, s.key, s.tags);
    }
    LOG("config [fast_start] skip_intro=%d skip_logos=%d offline=%d", c.fast_start.skip_intro, c.fast_start.skip_logos,
        c.fast_start.offline);
    LOG("config [file_log] enabled=%d filter=%ls", c.file_log.enabled, c.file_log.filter);
    LOG("config [dropzone] over_dlc=%d priority=%d", c.dropzone.over_dlc, c.dropzone.priority);
    LOG("config [horizon] enabled=%d log_key=0x%02x cycle_key=0x%02x strong_scale=%.2f", c.horizon.enabled,
        c.horizon.log_key, c.horizon.cycle_key, c.horizon.strong_scale);
    LOG("config [terrain_diag] fixed_projection=%d shader_dir=%ls", c.terrain_diag.fixed_projection, c.terrain_diag.shader_dir);
    {
        const auto& f = c.fkeys;
        LOG("config [fkeys] enabled=%d hud=0x%02x god=0x%02x time_back=0x%02x time_forward=0x%02x reload_terrain=0x%02x "
            "reload_locations=0x%02x weather=0x%02x time_step=%.2f tp=0x%02x>%d 0x%02x>%d 0x%02x>%d 0x%02x>%d",
            f.enabled, f.hud, f.god, f.time_back, f.time_forward, f.reload_terrain, f.reload_locations, f.weather, f.time_step,
            f.tp[0].key, f.tp[0].slot, f.tp[1].key, f.tp[1].slot, f.tp[2].key, f.tp[2].slot, f.tp[3].key, f.tp[3].slot);
    }
    LOG("config [world_edge] enabled=%d key=0x%02x", c.world_edge.enabled, c.world_edge.key);
    LOG("config [no_water_fog] enabled=%d", c.no_water_fog.enabled);
    LOG("config [mods] enabled=%d priority=%d paths=%ls", c.mods.enabled, c.mods.priority, c.mods.paths);
    LOG("config [harness] enabled=%d pipe=%ls shot_dir=%ls", c.harness.enabled, c.harness.pipe, c.harness.shot_dir);
    LOG("config [level_design] speed=%.1f mouse_sensitivity=%.3f boost=%.1f", c.level_design.speed, c.level_design.mouse_sensitivity,
        c.level_design.boost);
    LOG("config live gates (on unless 0): %s", GatesJson().c_str());
    LOG("config [fpv] hud=%d", c.fpv_hud.hud);
    LOG("config [editor_link] enabled=%d port=%d max_clients=%d", c.editor_link.enabled, c.editor_link.port,
        c.editor_link.max_clients);
}

FILETIME WriteTime() {
    WIN32_FILE_ATTRIBUTE_DATA a{};
    GetFileAttributesExW(g_path.c_str(), GetFileExInfoStandard, &a);
    return a.ftLastWriteTime;
}

DWORD WINAPI WatchThread(void*) {
    FILETIME last = WriteTime();
    for (;;) {
        Sleep(kPollMs);
        FILETIME now = WriteTime();
        if (CompareFileTime(&now, &last) == 0) continue;
        last = now;
        Sleep(50);  // editors may write in several steps; let the save finish
        Config fresh = Load();
        AcquireSRWLockExclusive(&g_lock);
        g_config = fresh;
        ReleaseSRWLockExclusive(&g_lock);
        g_version.fetch_add(1);
        LOG("jc3mod.ini changed, reloaded (version %u)", g_version.load());
        LogConfig(fresh);
    }
}

}  // namespace

void Init(const wchar_t* dir) {
    g_path = std::wstring(dir) + L"\\jc3mod.ini";
    g_config = Load();
    LogConfig(g_config);
    // Creating (not waiting on) a thread is fine under the loader lock; it starts after DllMain returns.
    if (HANDLE t = CreateThread(nullptr, 0, WatchThread, nullptr, 0, nullptr)) CloseHandle(t);
}

Config Get() {
    AcquireSRWLockShared(&g_lock);
    Config c = g_config;
    ReleaseSRWLockShared(&g_lock);
    return c;
}

uint32_t Version() { return g_version.load(); }

// --- the editor's live-editing gates (config.h Gate) ----------------------------------------------------------------------------

namespace {

struct GateDef {
    const wchar_t* section;
    const wchar_t* key;
    const char* name;  // "section.key": the JSON name in GatesJson
};
// THE table: every gate's section and key. All default on (the key set to 0 is the kill switch).
constexpr GateDef kGates[] = {
    {L"live_terrain", L"enabled", "live_terrain.enabled"},  {L"live_terrain", L"apply", "live_terrain.apply"},
    {L"live_roads", L"enabled", "live_roads.enabled"},      {L"live_roads", L"set", "live_roads.set"},
    {L"live_roads", L"graph", "live_roads.graph"},          {L"live_roads", L"junctions", "live_roads.junctions"},
    {L"live_veg", L"enabled", "live_veg.enabled"},          {L"live_veg", L"apply", "live_veg.apply"},
    {L"live_locations", L"enabled", "live_locations.enabled"}, {L"live_locations", L"add", "live_locations.add"},
    {L"settle_live", L"enabled", "settle_live.enabled"},    {L"house_live", L"enabled", "house_live.enabled"},
    {L"level_design", L"enabled", "level_design.enabled"},
};
constexpr size_t kGateCount = static_cast<size_t>(Gate::kCount);
static_assert(sizeof kGates / sizeof kGates[0] == kGateCount, "one kGates row per config::Gate");

// The ini's bytes now ("" without a file; capped at 1 MB). The cache key: exact, unlike a write time (NTFS stamps a save with the
// system tick, so two saves of the same size inside one tick look alike). A small file reads in microseconds.
std::string IniBytes() {
    std::string bytes;
    HANDLE f = CreateFileW(g_path.c_str(), GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE, nullptr, OPEN_EXISTING,
                           FILE_ATTRIBUTE_NORMAL, nullptr);
    if (f == INVALID_HANDLE_VALUE) return bytes;
    char buf[16384];
    DWORD got = 0;
    while (bytes.size() < (1u << 20) && ReadFile(f, buf, sizeof buf, &got, nullptr) && got) bytes.append(buf, got);
    CloseHandle(f);
    return bytes;
}

// The values as last read and the ini bytes they were read from.
SRWLOCK g_gate_lock = SRWLOCK_INIT;
bool g_gate_read = false;
std::string g_gate_bytes;
bool g_gate_on[kGateCount];

// The gates now: from the cache while the ini's bytes are the ones they were read from, else read again (one key per gate, the
// same GetPrivateProfile reader as every other key). A read the file changed under (bytes before != after: a save in progress) is
// used but not cached, so the next call reads again.
void ReadGates(bool out[kGateCount]) {
    const std::string before = IniBytes();
    AcquireSRWLockShared(&g_gate_lock);
    const bool hit = g_gate_read && before == g_gate_bytes;
    if (hit) memcpy(out, g_gate_on, sizeof g_gate_on);
    ReleaseSRWLockShared(&g_gate_lock);
    if (hit) return;
    for (size_t i = 0; i < kGateCount; ++i) out[i] = ReadBool(kGates[i].section, kGates[i].key, true);
    if (IniBytes() != before) return;
    AcquireSRWLockExclusive(&g_gate_lock);
    memcpy(g_gate_on, out, sizeof g_gate_on);
    g_gate_bytes = before, g_gate_read = true;
    ReleaseSRWLockExclusive(&g_gate_lock);
}

}  // namespace

bool GateOn(Gate g) {
    const size_t i = static_cast<size_t>(g);
    if (i >= kGateCount) return false;
    bool on[kGateCount];
    ReadGates(on);
    return on[i];
}

std::string GateOff(Gate g) {
    const size_t i = static_cast<size_t>(g);
    if (i >= kGateCount) return "unknown gate";
    char b[160];
    snprintf(b, sizeof b, "[%ls] %ls=0 in jc3mod.ini (a kill switch: delete the line or set it to 1)", kGates[i].section, kGates[i].key);
    return b;
}

std::string GatesJson() {
    bool on[kGateCount];
    ReadGates(on);
    std::string o = "{";
    for (size_t i = 0; i < kGateCount; ++i) {
        o += i ? ",\"" : "\"";
        o += kGates[i].name;
        o += on[i] ? "\":true" : "\":false";
    }
    return o + "}";
}

}  // namespace jc3mod::config
