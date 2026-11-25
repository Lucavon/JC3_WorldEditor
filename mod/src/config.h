#pragma once
#include <cstdint>
#include <string>

namespace jc3mod {

// All settings from jc3mod.ini. Each feature has its own [section] with an `enabled` switch.
// Defaults here apply when a key (or the whole file) is missing; features are off by default. The editor's live-editing gates are
// the exception: they are on unless the ini turns them off (config::Gate below).
struct Config {
    // [waves] -- see features/waves.cpp. Scales apply to the values the game passes (they vary with
    // weather); overrides < 0 mean "keep the game's value".
    struct Waves {
        bool enabled = false;
        float amplitude_scale = 1.0f;           // wave_amplitude: height only (same wavelengths, so steeper)
        float wind_speed_scale = 2.0f;          // wind_speed: longer AND taller waves (height ~ wind^2)
        float choppy_scale_multiplier = 1.0f;   // horizontal displacement; large values fold crests into spikes
        float small_wave_fraction = 0.1f;       // damps waves shorter than this fraction of the peak wavelength
        float fft_period = -1.0f;               // metres covered by the largest cascade (game: 750)
    } waves;

    // [hot_reload] -- see features/hot_reload.cpp.
    struct HotReload {
        bool enabled = false;
        int key = 0;  // virtual-key code; ini accepts F1..F24, A..Z, 0..9, a number or none (default unbound: [fkeys] reload_terrain F17)
        int dump_key = 0;  // diagnostic: logs every loaded terrain patch header (0 = off)
    } hot_reload;

    // [location_reload] -- see features/location_reload.cpp.
    struct LocationReload {
        bool enabled = false;
        int key = 0;                          // default unbound ([fkeys] reload_locations F18)
        wchar_t filter[256] = L"dropzone";    // "dropzone", "*", or comma-separated path substrings
        int probe_key = 0;                    // diagnostic: log the SLocationInfo state of matching locations
        char probe[128] = "asset_tests";      // substring of the location path for probe_key
    } location_reload;

    // [coords] -- see features/coords.cpp.
    struct Coords {
        bool enabled = false;
        int key = 0x77;      // toggles the overlay (default F8)
        float scale = 1.0f;  // 1 = 7 font pixels of 3 screen pixels each at 1080p
        float x = 0.01f;     // top-left corner, fraction of the screen (0..1, y down)
        float y = 0.30f;
    } coords;

    // [teleport] -- see features/teleport.cpp. Slot N: keyN=F5, posN=X Y Z (world, as the coords overlay shows).
    struct Teleport {
        static constexpr int kSlots = 4;
        bool enabled = false;
        // kFastTravel: the game's fast travel (heli drop 335 m south, 500 m up); kInstant: short hop, destination must be
        // loaded; kLoad: the engine's load-state teleport fast travel uses, but placed exactly (no heli, no time skip)
        enum Mode { kFastTravel = 0, kInstant = 1, kLoad = 2 };
        int mode = kFastTravel;
        float fade_time = 0.5f;   // unused: instant mode has no fade since 2026-10-22 (docs/teleport.md)
        struct Slot {
            bool set = false;     // posN parsed
            int key = 0;
            float x = 0, y = 0, z = 0;
            float heading = 0;    // optional 4th value of posN: degrees, 0 = north (-Z), 90 = east (+X)
        } slots[kSlots];
    } teleport;

    // [npc_spawn] -- see features/npc_spawn.cpp. Slot N: keyN=NUMPAD1, tagsN=<spawn-tag expression>.
    struct NpcSpawn {
        static constexpr int kSlots = 4;
        bool enabled = false;
        float distance = 4.0f;  // metres in front of the player
        float height = 0.5f;    // metres above the player's origin
        struct Slot {
            int key = 0;
            char tags[96] = "";  // e.g. "character,rebel": comma/space/'|' separated, all must match, '-' negates
        } slots[kSlots];
    } npc_spawn;

    // [fast_start] -- see features/fast_start.cpp. Read once at startup.
    struct FastStart {
        bool skip_intro = false;
        bool skip_logos = false;  // startup logo screens (CIntroUI)
        bool offline = false;     // log in in offline mode, no auto-reconnect
    } fast_start;

    // [file_log] -- see features/file_log.cpp (diagnostic).
    struct FileLog {
        bool enabled = false;
        wchar_t filter[128] = L"dropzone";  // case-insensitive substring of the opened path
    } file_log;

    // [dropzone] -- see features/dropzone.cpp. Read once at startup.
    struct Dropzone {
        bool over_dlc = false;  // mount dropzone ahead of the DLC archives
        int priority = 100;     // VFS mount priority for dropzone (lower wins; DLCs use 2000 - index)
    } dropzone;

    // [horizon] -- see features/horizon.cpp (diagnostic).
    struct Horizon {
        bool enabled = false;
        int log_key = 0x71;    // default F2: logs the horizon-map state
        int cycle_key = 0x72;  // default F3: cycles m_HorizonScale: game value -> 0 -> strong_scale
        float strong_scale = 4.0f;
    } horizon;

    // [terrain_diag] -- see features/terrain_diag.cpp (diagnostic). Read once at startup.
    struct TerrainDiag {
        bool fixed_projection = false;  // one projection slot per material (FindBestProjection returns 0)
        wchar_t shader_dir[260] = L"";  // game-root-relative folder whose *.shader_bundle replace the game's
    } terrain_diag;

    // [mods] -- see features/mods.cpp. Read once at startup.
    struct Mods {
        bool enabled = false;
        int priority = 1000;       // VFS priority of the first folder (+1 each); dropzone 100/3000, DLCs 2000 - index
        wchar_t paths[512] = L"";  // ';'-separated folders relative to the game root, each holding game%d.tab/.arc
    } mods;

    // [world_edge] -- see features/world_edge.cpp. Live: no death/vehicle loss past |x| or |z| > 32268.
    struct WorldEdge {
        bool enabled = false;
        int key = 0;  // optional hotkey that flips it until the next ini reload (0 = none)
    } world_edge;

    // [no_water_fog] -- see features/toggles.cpp "Water fog". Live: 1 = the game's water fog (the blue fog under water)
    // is given no-fog values, so underwater ground and props stay visible.
    struct NoWaterFog {
        bool enabled = false;
    } no_water_fog;

    // [harness] -- see features/harness.cpp. `enabled` is live; the pipe name is read at startup.
    struct Harness {
        bool enabled = false;
        wchar_t pipe[64] = L"jc3mod";                           // \\.\pipe\<name>
        wchar_t shot_dir[260] = L"workspace\\build\\shots";  // screenshots; relative to the game root
    } harness;

    // [fkeys] -- see features/fkeys.cpp. Extra-key (F13..F24, macro pad) shortcuts onto the harness actions; 0 = unbound.
    struct Fkeys {
        static constexpr int kTeleports = 4;
        bool enabled = false;
        int hud = 0x7C;               // F13: toggle the whole HUD
        int god = 0x7D;               // F14: toggle invulnerability
        int time_back = 0x7E;         // F15
        int time_forward = 0x7F;      // F16
        int reload_terrain = 0x80;    // F17: like [hot_reload] key
        int reload_locations = 0x81;  // F18: like [location_reload] key
        int weather = 0x83;           // F20: cycle game -> clear -> rain -> snow
        float time_step = 1.0f;       // hours per time key press
        struct Tp {
            int key;
            int slot;  // [teleport] slot 1..4 whose position this key goes to
        } tp[kTeleports] = {{0x82, 1}, {0x85, 2}, {0x86, 3}, {0x87, 4}};  // F19, F22, F23, F24
    } fkeys;

    // [level_design] -- see features/level_design.cpp (LD-a). `enabled` (gates `ld on`) is config::Gate::kLevelDesign; speed /
    // mouse_sensitivity are live.
    struct LevelDesign {
        float speed = 40.0f;              // initial fly speed in m/s (`flycam speed` changes it)
        float mouse_sensitivity = 0.1f;   // degrees per mouse count (at the game's FOV; scaled with the zoom)
        float boost = 10.0f;              // fly speed factor while Shift is held (Alt = x0.25)
        int outline_width = 5;            // thickness byte of the selection outline (vanilla vehicles: 2; 0..255)
        // gizmo drag snap while Shift / Ctrl / Ctrl+Shift is held: move m, rotate degrees, scale step (ingame-gizmos.md §8.1)
        float snap_shift[3] = {1.0f, 15.0f, 0.1f};
        float snap_ctrl[3] = {0.1f, 5.0f, 0.01f};
        float snap_both[3] = {10.0f, 45.0f, 0.5f};
        // arrow-key nudge step in metres: plain, Shift, Ctrl, Ctrl+Shift
        float nudge[4] = {0.1f, 1.0f, 0.01f, 10.0f};
    } level_design;

    // [editor_link] -- see features/editor_link.cpp. `enabled` is live; port and max_clients are read when it first starts.
    struct EditorLink {
        bool enabled = false;
        int port = 27315;     // 127.0.0.1 only
        int max_clients = 4;
    } editor_link;

    // [fpv] -- hud: the FPV drone HUD overlay (features/fpv_hud.cpp, FPV-6). The drone control (fpv-core) may add its own keys to the section.
    struct FpvHud {
        bool hud = true;  // drawn only while a drone is flown ([fpv] enabled gates that); hud=0 hides it
        bool hide_game_hud = false;  // 1 = the game's own HUD is hidden while flying (it shows the chaos / destruction notices)
    } fpv_hud;

    // [sculpt3d] -- the in-game 3D sculpt tool (features/sculpt3d_tool.cpp, S3D-G; docs/sculpt3d.md "In the game"). Ships enabled=0.
    struct Sculpt3d {
        bool enabled = false;
        int key = 'B';                 // toggles sculpt mode in level design mode
        float radius = 4.0f;           // start brush radius, m
        float strength = 0.5f;         // start strength 0..1
        float rate_hz = 30.0f;         // brush ticks per second while a stroke runs
        float tunnel_speed = 8.0f;     // bore advance at strength 1, m/s
        float tunnel_max = 300.0f;     // longest bore of one stroke, m
        float voxel = 0.5f;            // kernel voxel size, m (the project's setting wins once `s3d load` ran)
        wchar_t kernel[260] = L"";     // kernel DLL; empty = the default places (sculpt3d_tool.cpp KernelPaths)
    } sculpt3d;

    // [sculpt3d_live] -- the live patch swap with a new topology (features/sculpt3d_live.cpp, S3D-ENG; docs/research/S3_sculpt3d_engine.md).
    struct Sculpt3dLive {
        bool enabled = false;          // ships 0: `s3d swap` and sculpt3d_tool's swaps are refused while off
        float margin = 1.0f;           // collision leaf margin, m (the builder's 1 m)
        wchar_t patchmesh[260] = L"";  // jc3_patchmesh.dll; empty = the default places (sculpt3d_live.cpp PatchmeshPaths)
        bool veg = true;               // baked plants follow a swapped LOD 9 patch (live_veg Y edits / removals, ~0.4 s after its last swap)
        float veg_move = 1.5f;         // a plant whose ground moved more than this (m) is removed; less: it moves with the ground
        bool lift = true;              // a player buried by a swap of his patch (outside level design mode) is put on the new top
        bool skirt = true;             // seam skirts toward patches that show their file (render only; hides the hairline gap to them)
        int rock_mat = 1009;           // material of sculpted rock (under a ceiling, or normal y < 0.7 as the builder's "rock" class): the builder's rock (1009); 0 = the patch's own steep-ground material, -1 = off
    } sculpt3d_live;

    // [place_tool] -- the in-game click-to-place (features/place_tool.cpp, S3D-P; docs/live-spawn.md "In-game placer"). Ships enabled=0.
    struct PlaceTool {
        bool enabled = false;
        int key = 'O';                 // opens / closes the selector panel in level design mode
        float rotate_step = 15.0f;     // degrees per wheel notch / R press
        float max_tilt = 45.0f;        // align to normal: the steepest slope a model is laid onto, degrees
        bool align = false;            // start with align-to-normal on (N toggles)
        int scatter_count = 6;         // X scatter: models per click
        float scatter_radius = 6.0f;   // m around the cursor's hit
        // P: the scatter BRUSH (hold the left button and paint; one undo step per stroke)
        float brush_radius = 8.0f;     // m around the cursor's hit
        float brush_density = 6.0f;    // objects per 100 m^2 of painted ground
        float brush_spacing = 2.0f;    // m: no two objects of a stroke closer than this
        float brush_scale_min = 0.85f, brush_scale_max = 1.25f;  // random size of a prop (1 = as it is; prefabs keep their size)
        int brush_scale_steps = 4;     // the sizes are this many steps (each size is its own live model bundle)
        bool brush_random_yaw = true;  // every object turns a random way
        float brush_max_slope = 50.0f; // degrees: steeper ground gets nothing
        int brush_max = 200, brush_max_prefab = 24;  // objects per stroke (a prefab copy costs more)
    } place_tool;

    // [ui_hd] -- the high-resolution in-game UI (features/ui_hd.cpp, S3D-P; docs/ui-hd.md). On by default: it draws nothing until a tool shows a layer.
    struct UiHd {
        bool enabled = true;
        float scale = 1.0f;            // extra factor on the UI size (1 = 1080p-relative: 14 px text at 1080p)
    } ui_hd;
};

namespace config {

// Loads <dir>\jc3mod.ini and starts a background thread that reloads it whenever the file changes.
void Init(const wchar_t* dir);

// Snapshot of the current settings. Cheap; call it whenever you need a value instead of caching.
Config Get();

// Increments on every successful reload. Features that must push settings into the game (rather
// than just reading Get() on their next call) compare this against the version they last applied.
uint32_t Version();

// The editor's live-editing gates: everything the editor's live link sends a command for (live terrain, roads, junctions, trees,
// objects, settlements, houses, level design). They are part of the editor, not add-ons, so each is ON unless jc3mod.ini sets its key
// to 0: a kill switch. One table (config.cpp kGates) holds every gate's section and key, so the default lives in one place.
// Read per call from the ini (cached by the file's write time and size: a saved change applies to the next command, no restart).
enum class Gate {
    kLiveTerrain,         // [live_terrain] enabled: lt list / probe / patch
    kLiveTerrainApply,    // [live_terrain] apply: lt apply / revert / persist
    kLiveRoads,           // [live_roads] enabled: rl probe / list / status / persist / handles, road picks
    kLiveRoadsSet,        // [live_roads] set: rl set
    kLiveRoadsGraph,      // [live_roads] graph: rl graph
    kLiveRoadsJunctions,  // [live_roads] junctions: the junction entries of rl set
    kLiveVeg,             // [live_veg] enabled: veg list / probe / tile / persist
    kLiveVegApply,        // [live_veg] apply: veg set / revert
    kLiveLocations,       // [live_locations] enabled: loc list / objects
    kLiveLocationsAdd,    // [live_locations] add: lo load / add / rm / delete
    kSettleLive,          // [settle_live] enabled: settle ...
    kHouseLive,           // [house_live] enabled: house ...
    kLevelDesign,         // [level_design] enabled: ld on
    kCount
};

// The gate's effective value now (on unless its key is 0).
bool GateOn(Gate g);

// "[section] key=0 in jc3mod.ini (a kill switch: delete the line or set it to 1)": the refusal text a feature appends when GateOn is false.
std::string GateOff(Gate g);

// Every gate's effective value as one JSON object, {"live_terrain.enabled":true, ...}: the `gates` field of the harness `status` reply
// (also the editor link's pose events), so the editor never reads the ini or repeats a default.
std::string GatesJson();

}  // namespace config
}  // namespace jc3mod
