cmake_minimum_required(VERSION 3.25)
project(jc3mod LANGUAGES CXX RC)

set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
# Static CRT: no redistributable needed next to the game.
set(CMAKE_MSVC_RUNTIME_LIBRARY "MultiThreaded$<$<CONFIG:Debug>:Debug>")

# The version resource (src/version.rc). A release passes -DJC3MOD_VERSION=a.b.c (tools/release/make_release.py); without it
# the DLL says "development build".
set(JC3MOD_VERSION "" CACHE STRING "Release version a.b.c; empty = a development build")
if(JC3MOD_VERSION MATCHES "^([0-9]+)\\.([0-9]+)\\.([0-9]+)$")
    set(JC3MOD_VER_COMMA "${CMAKE_MATCH_1},${CMAKE_MATCH_2},${CMAKE_MATCH_3},0")
    set(JC3MOD_VER_TEXT "${JC3MOD_VERSION}")
else()
    set(JC3MOD_VER_COMMA "0,0,0,0")
    set(JC3MOD_VER_TEXT "development build")
endif()
configure_file(src/jc3mod_version.h.in "${CMAKE_CURRENT_BINARY_DIR}/jc3mod_version.h" @ONLY)

add_library(jc3mod SHARED
    src/main.cpp
    src/log.cpp
    src/config.cpp
    src/iat_hook.cpp
    src/code_patch.cpp
    src/features/waves.cpp
    src/features/hot_reload.cpp
    src/features/location_reload.cpp
    src/features/coords.cpp
    src/features/teleport.cpp
    src/features/file_log.cpp
    src/features/fast_start.cpp
    src/features/horizon.cpp
    src/features/terrain_diag.cpp
    src/features/dropzone.cpp
    src/features/mods.cpp
    src/features/npc_spawn.cpp
    src/features/live_spawn.cpp
    src/features/place_tool.cpp
    src/features/ui_hd.cpp
    src/features/sculpt3d_paint.cpp
    src/features/sculpt3d_tool.cpp
    src/features/ld_hd.cpp
    src/features/sculpt3d_live.cpp
    src/features/harness.cpp
    src/features/camera.cpp
    src/features/world_time.cpp
    src/features/nav_probe.cpp
    src/features/terrain_probe.cpp
    src/features/ai_probe.cpp
    src/features/spawn_probe.cpp
    src/features/world_edge.cpp
    src/features/world_size.cpp
    src/features/world_reload.cpp
    src/features/toggles.cpp
    src/features/map_ui.cpp
    src/features/editor_link.cpp
    src/features/fkeys.cpp
    src/features/editor_link_server.cpp
    src/features/game_jobs.cpp
    src/features/editor_ops.cpp
    src/features/live_objects.cpp
    src/features/live_frame.cpp
    src/features/frame_codec.cpp
    src/features/level_design.cpp
    src/features/sel_state.cpp
    src/features/ld_select.cpp
    src/features/ld_static.cpp
    src/features/gizmo_math.cpp
    src/features/ld_draw.cpp
    src/features/ld_gizmo.cpp
    src/features/obj_damage.cpp
    src/features/fpv.cpp
    src/features/remote_operator.cpp
    src/features/live_terrain.cpp
    src/features/live_veg.cpp
    src/features/craters.cpp
    src/features/live_locations.cpp
    src/features/live_roads.cpp
    src/features/live_roads_handles.cpp
    src/features/house_live.cpp
    src/features/settle_live.cpp
    src/features/fpv_hud.cpp
    src/features/fpv_hud_draw.cpp
    src/exports.def
    src/version.rc
)
set_source_files_properties(src/version.rc PROPERTIES INCLUDE_DIRECTORIES "${CMAKE_CURRENT_BINARY_DIR}")
target_include_directories(jc3mod PRIVATE src)
target_compile_definitions(jc3mod PRIVATE WIN32_LEAN_AND_MEAN NOMINMAX UNICODE _UNICODE)
target_compile_options(jc3mod PRIVATE /W4 /permissive- /utf-8)
target_link_libraries(jc3mod PRIVATE psapi ole32 windowscodecs ws2_32 d2d1 dwrite)
# The DLL names its symbol file by file name only: without this the linker writes the build folder's full path into the DLL
# (the release's leak gate found this PC's path there).
target_link_options(jc3mod PRIVATE "/PDBALTPATH:%_PDB%")
# The game loads us as dinput8.dll.
set_target_properties(jc3mod PROPERTIES OUTPUT_NAME dinput8)

# cmake --install build --prefix "<game dir>" copies the proxy next to the exe, plus the default
# jc3mod.ini only if there isn't one yet (never overwrite the user's settings).
install(TARGETS jc3mod RUNTIME DESTINATION .)
install(CODE "
    if(NOT EXISTS \"\${CMAKE_INSTALL_PREFIX}/jc3mod.ini\")
        file(INSTALL \"${CMAKE_CURRENT_SOURCE_DIR}/jc3mod.ini\" DESTINATION \"\${CMAKE_INSTALL_PREFIX}\")
    else()
        message(STATUS \"Keeping existing \${CMAKE_INSTALL_PREFIX}/jc3mod.ini (default is mod/jc3mod.ini)\")
    endif()")

# S3D: the sculpt kernel jc3_sculpt3d.dll (Rust, tools/native/crates/sculpt3d; header src/sdk/sculpt3d_api.h). Not linked: the mod
# uses the static CRT and the kernels the dynamic one, so features/sculpt3d_tool.cpp loads it at run time (only with [sculpt3d] on).
# S3D-ENG: jc3_patchmesh.dll (tools/native/crates/patchmesh): mesh -> engine patch arrays for the live swap (features/sculpt3d_live.cpp
# loads it at run time). Both are built by tools/native/build.py --game-dlls (the one recipe, also the release's: the hybrid C runtime,
# so the game needs no Visual C++ redistributable) into build/mod/cargo and installed next to dinput8.dll; without cargo or Python the
# mod builds without them (and says so).
find_program(JC3_CARGO cargo HINTS "$ENV{USERPROFILE}/.cargo/bin")
find_program(JC3_PYTHON NAMES python python3)
if(JC3_CARGO AND JC3_PYTHON)
    set(JC3_S3D_DLL "${CMAKE_BINARY_DIR}/cargo/release/jc3_sculpt3d.dll")
    set(JC3_PM_DLL "${CMAKE_BINARY_DIR}/cargo/release/jc3_patchmesh.dll")
    add_custom_target(sculpt3d_kernel ALL
        COMMAND ${JC3_PYTHON} -E "${CMAKE_CURRENT_SOURCE_DIR}/../tools/native/build.py" --game-dlls "${CMAKE_BINARY_DIR}/cargo"
        BYPRODUCTS "${JC3_S3D_DLL}" "${JC3_PM_DLL}"
        COMMENT "cargo: jc3_sculpt3d.dll, jc3_patchmesh.dll"
        VERBATIM)
    install(FILES "${JC3_S3D_DLL}" DESTINATION . OPTIONAL)
    install(FILES "${JC3_PM_DLL}" DESTINATION . OPTIONAL)
else()
    message(WARNING "cargo not found: jc3_sculpt3d.dll (the S3D sculpt kernel) is not built; the in-game sculpt tool says KERNEL NOT LOADED")
endif()

# Offline check that our Beaufort replica matches the real DLL:
#   ctest --test-dir build/mod
add_executable(beaufort_equivalence tests/beaufort_equivalence.cpp)
target_include_directories(beaufort_equivalence PRIVATE src)
target_compile_options(beaufort_equivalence PRIVATE /W4 /permissive- /utf-8)
enable_testing()
add_test(NAME beaufort_equivalence
         COMMAND beaufort_equivalence "${CMAKE_CURRENT_SOURCE_DIR}/../../gfsdk_waveworks.win64.dll")

# Offline check of the editor link's TCP protocol with a stub dispatcher (no game): hello/token, HTTP refusal, ids,
# watch events, camera hand-back, client limit. `editor_link_test --serve PORT TOKEN` keeps a stub server up for
# tools/game_link.py selftest.
# D1: the stub also answers pick / obj / frame with canned data (tests/d1_stub.h; frame = a real JPEG).
add_executable(editor_link_test tests/editor_link_test.cpp src/features/editor_link_server.cpp src/features/frame_codec.cpp
    src/features/sel_state.cpp src/log.cpp)
target_include_directories(editor_link_test PRIVATE src)
target_compile_definitions(editor_link_test PRIVATE WIN32_LEAN_AND_MEAN NOMINMAX UNICODE _UNICODE)
target_compile_options(editor_link_test PRIVATE /W4 /permissive- /utf-8)
target_link_libraries(editor_link_test PRIVATE ws2_32 ole32 windowscodecs)
add_test(NAME editor_link_test COMMAND editor_link_test)

# Offline check of the L1b pieces that need no game: the game-thread job queue with completion (stand-in game thread:
# result, timeout + cancel, exceptions) and the camera smoothing maths (camera_math.h).
add_executable(l1b_test tests/l1b_test.cpp src/features/game_jobs.cpp src/log.cpp)
target_include_directories(l1b_test PRIVATE src)
target_compile_definitions(l1b_test PRIVATE WIN32_LEAN_AND_MEAN NOMINMAX UNICODE _UNICODE)
target_compile_options(l1b_test PRIVATE /W4 /permissive- /utf-8)
add_test(NAME l1b_test COMMAND l1b_test)

# Offline check of the D1 pieces that need no game (docs/research/L1_live_link.md §5e): pick ray maths from a camera matrix,
# SObjectID <-> objectid48 and the object map hash, matrix packing / orthonormalization, the obj-move coalescing table
# (through the job queue), and a JPEG round trip of a synthetic frame (box filter, WIC encode/decode, base64).
add_executable(d1_test tests/d1_test.cpp src/features/frame_codec.cpp src/features/game_jobs.cpp src/log.cpp)
target_include_directories(d1_test PRIVATE src)
target_compile_definitions(d1_test PRIVATE WIN32_LEAN_AND_MEAN NOMINMAX UNICODE _UNICODE)
target_compile_options(d1_test PRIVATE /W4 /permissive- /utf-8)
target_link_libraries(d1_test PRIVATE ole32 windowscodecs)
add_test(NAME d1_test COMMAND d1_test)

# Offline check of the level design (LD-a) pieces that need no game: the `ld` / `flycam` / `cam goto` / `marker` grammar, the fly
# camera step, the Rico follow target and the marker's world -> screen projection (features/level_design_math.h).
add_executable(ld_test tests/ld_test.cpp)
target_include_directories(ld_test PRIVATE src)
target_compile_options(ld_test PRIVATE /W4 /permissive- /utf-8)
add_test(NAME ld_test COMMAND ld_test)

# Offline check of the in-game selection pieces (docs/work-plans/ingame-gizmos.md): the selection mirror and its sel / gizmo grammar
# (features/sel_state.cpp), the events, the pick-reply parsing, the Ctrl+Alt chord and the key actions (features/ld_input_math.h).
add_executable(sel_test tests/sel_test.cpp src/features/sel_state.cpp src/features/gizmo_math.cpp)
target_include_directories(sel_test PRIVATE src)
target_compile_options(sel_test PRIVATE /W4 /permissive- /utf-8)
add_test(NAME sel_test COMMAND sel_test)

# Offline check of the in-game sculpt tool's pure pieces (features/sculpt3d_tool_math.h, S3D-G): tools / inverses, falloff, wheel steps,
# the stroke sampler, grab / tunnel, the brush wireframe, the history, the op-log JSON, the patch range, the tool column.
add_executable(s3dg_test tests/s3dg_test.cpp)
target_include_directories(s3dg_test PRIVATE src)
target_compile_options(s3dg_test PRIVATE /W4 /permissive- /utf-8)
add_test(NAME s3dg_test COMMAND s3dg_test)

# Offline check of ui_hd's pure pieces (features/ui_hd_math.h): palette, boxes / layout helpers, scale, anchors, NDC, hit map, UTF-8.
add_executable(ui_hd_test tests/ui_hd_test.cpp)
target_include_directories(ui_hd_test PRIVATE src)
target_compile_options(ui_hd_test PRIVATE /W4 /permissive- /utf-8)
add_test(NAME ui_hd_test COMMAND ui_hd_test)

# Offline check of the in-game placer's pure pieces (features/place_tool_math.h): search box, link text, orientation / align-to-normal,
# snapping, the box ghost, scatter and the panel layout.
add_executable(place_test tests/place_test.cpp)
target_include_directories(place_test PRIVATE src)
target_compile_options(place_test PRIVATE /W4 /permissive- /utf-8)
add_test(NAME place_test COMMAND place_test)

# Offline check of sculpt3d_live's pure pieces (features/sculpt3d_live_math.h): the S3M1 file, the patchmesh ABI layout, the Construct
# argument block, the body-id merge, the retire rule, the SSDF constants.
add_executable(s3d_live_test tests/s3d_live_test.cpp)
target_include_directories(s3d_live_test PRIVATE src)
target_compile_options(s3d_live_test PRIVATE /W4 /permissive- /utf-8)
add_test(NAME s3d_live_test COMMAND s3d_live_test)

# Offline check of `world water`'s pure pieces (features/water_reload_math.h): the wave texture file's check, where the CPU maps go.
add_executable(water_test tests/water_test.cpp)
target_include_directories(water_test PRIVATE src)
target_compile_options(water_test PRIVATE /W4 /permissive- /utf-8)
add_test(NAME water_test COMMAND water_test)

# Offline check of the O6d pieces that need no game (features/light_reload_math.h): the dot blocks' reset before the light list
# is read again, and the list check (synthetic files + the vanilla list from build/o6/raw when it exists).
add_executable(o6d_test tests/o6d_test.cpp)
target_include_directories(o6d_test PRIVATE src)
target_compile_options(o6d_test PRIVATE /W4 /permissive- /utf-8)
add_test(NAME o6d_test COMMAND o6d_test "${CMAKE_CURRENT_SOURCE_DIR}/../build/o6/raw/global/all_lightobjects.light_infoc")

# Offline check of the pure pieces of `obj damage` (features/obj_damage_math.h: grammar, damage flags) and the LT-0 live terrain probe
# (features/live_terrain_math.h: CRC-32 = zlib, hashlittle names, world -> patch, entry grid, StreamPatchGetType's user-data index).
add_executable(lt0_test tests/lt0_test.cpp)
target_include_directories(lt0_test PRIVATE src)
target_compile_options(lt0_test PRIVATE /W4 /permissive- /utf-8)
add_test(NAME lt0_test COMMAND lt0_test)

# Offline check of the pure pieces of RL-10 live vegetation (features/live_veg_math.h: instance record, tile / header / patch
# coordinates, patch overlap, the veg grammar, the order-keeping removal, VEG1, the set plan, the watcher); with the payloads
# build/rl10/make_veg_payload.py makes from the game's files (skipped when missing): Result over their records = the tool's.
add_executable(veg_test tests/veg_test.cpp)
target_include_directories(veg_test PRIVATE src)
target_compile_options(veg_test PRIVATE /W4 /permissive- /utf-8)
add_test(NAME veg_test COMMAND veg_test "${CMAKE_CURRENT_SOURCE_DIR}/../build/rl10/p_disc.json" "${CMAKE_CURRENT_SOURCE_DIR}/../build/rl10/p_road.json"
         "${CMAKE_CURRENT_SOURCE_DIR}/../build/rl10/p_road_restore.json")

# Offline check of F3's `world vegx 4 [X0 Z0 X1 Z1 ...]` (features/vegx_scope_math.h: the grammar and the flag-list filter that keeps only
# the vegetation patches meeting the rects; build/reports/rl-r2a-dll.md §9).
add_executable(vegx_test tests/vegx_test.cpp)
target_include_directories(vegx_test PRIVATE src)
target_compile_options(vegx_test PRIVATE /W4 /permissive- /utf-8)
add_test(NAME vegx_test COMMAND vegx_test)

# Offline check of the pure pieces of LT-2 `lt apply` / `lt revert` (features/live_terrain_apply_math.h: JSON + LTP1 reader, apply plan,
# SQuadMetaData transform, changed rows, cull-bucket copy, grammar) plus the stub payload from tools/re/lt_payload_stub.py when it exists.
add_executable(lt2_test tests/lt2_test.cpp)
target_include_directories(lt2_test PRIVATE src)
target_compile_options(lt2_test PRIVATE /W4 /permissive- /utf-8)
add_test(NAME lt2_test COMMAND lt2_test "${CMAKE_CURRENT_SOURCE_DIR}/../build/lt/lt2_stub_54_61.ltp1")

# Offline check of the pure pieces of LT-3 (live terrain collision; features/live_terrain_collision_math.h: tree blob, walk, plan, root
# growth); with the fixtures tools/editor/test_lt3.py writes to build/lt (skipped when missing).
add_executable(lt3_test tests/lt3_test.cpp)
target_include_directories(lt3_test PRIVATE src)
target_compile_options(lt3_test PRIVATE /W4 /permissive- /utf-8)
add_test(NAME lt3_test COMMAND lt3_test "${CMAKE_CURRENT_SOURCE_DIR}/../build/lt")

# Offline check of the pure pieces of LO-1 / LO-2 `lo load` / `lo add` / `lo rm` (features/live_locations_math.h: grammar, the
# runtime container walk on a synthetic entity, ids, loader state, container erase, root worlds). The stub bundle side (live_ee.py
# --ids build / fresh) is checked by tests/lo12_live_ee_test.py.
add_executable(lo12_test tests/lo12_test.cpp)
target_include_directories(lo12_test PRIVATE src)
target_compile_options(lo12_test PRIVATE /W4 /permissive- /utf-8)
add_test(NAME lo12_test COMMAND lo12_test)

# Offline check of the FPV HUD (FPV-6; features/fpv_hud_math.h + fpv_hud_draw.cpp): roll / pitch maths, tapes, flight path vector, text formats,
# the `fpv hud` grammar, the demo state ranges, and the renderer on a recording canvas (finite, inside the screen, stable counts, many aspects).
add_executable(fpv_hud_test tests/fpv_hud_test.cpp src/features/fpv_hud_draw.cpp)
target_include_directories(fpv_hud_test PRIVATE src)
target_compile_options(fpv_hud_test PRIVATE /W4 /permissive- /utf-8)
add_test(NAME fpv_hud_test COMMAND fpv_hud_test)

# Offline check of the pure pieces of the FPV drone feature (features/fpv_math.h: `fpv` grammar, targets, body attitude; later stages:
# the CActionMap shim values, the hold controller, the aim / kamikaze triggers).
add_executable(fpv_test tests/fpv_test.cpp)
target_include_directories(fpv_test PRIVATE src)
target_compile_options(fpv_test PRIVATE /W4 /permissive- /utf-8)
add_test(NAME fpv_test COMMAND fpv_test)

# Offline check of the CR crater pieces (features/crater_math.h): the bowl, the texel slide, quantisation, and the collision tree growth
# (a C++ terrain_physics.refit) on synthetic trees: grown leaves reach down by the depth, untouched subtrees keep their bytes, the root
# grows in 8 m steps.
add_executable(cr_test tests/cr_test.cpp)
target_include_directories(cr_test PRIVATE src)
target_compile_options(cr_test PRIVATE /W4 /permissive- /utf-8)
add_test(NAME cr_test COMMAND cr_test)

# Offline check of the pure pieces of RL-0 / RL-1 `rl ...` (features/live_roads_math.h): the RLP1 reader and its refusals, the piece
# CRC, the CRoad arrays / engine vector header / far-road rule, the persistence rules, the grammar; plus the payload
# build/rl01/make_payloads.py writes, when it exists. RL-6: the road handles (features/live_roads_handles_math.h): grammar, layout, hit
# test, drag state machine, events, pick rule, drawing.
add_executable(rl_test tests/rl_test.cpp src/features/gizmo_math.cpp src/features/ld_draw.cpp)
target_include_directories(rl_test PRIVATE src)
target_compile_options(rl_test PRIVATE /W4 /permissive- /utf-8)
add_test(NAME rl_test COMMAND rl_test "${CMAKE_CURRENT_SOURCE_DIR}/../build/rl01/islet_revert.rlp1"
         "${CMAKE_CURRENT_SOURCE_DIR}/../build/rl01/islet_two_revert.rlp1" "${CMAKE_CURRENT_SOURCE_DIR}/../build/rl01/europe_two_revert.rlp1"
         "${CMAKE_CURRENT_SOURCE_DIR}/../build/rl01/islet_insert.rlp1" "${CMAKE_CURRENT_SOURCE_DIR}/../build/rl01/europe_extend.rlp1")

# Offline check of the SL settlement-record pieces (features/settle_live_math.h): border fields as the exporter wrote them (region_place
# border_fields), the loop of record floats, a move, the containment model, the id / number grammar.
add_executable(sl_test tests/sl_test.cpp)
target_include_directories(sl_test PRIVATE src)
target_compile_options(sl_test PRIVATE /W4 /permissive- /utf-8)
add_test(NAME sl_test COMMAND sl_test)

# Offline check of the WS world_size pieces (features/world_size_math.h) against the retail exe mapped without running it: the
# collision table readers vs the game's own TerrainPhysicsGetPatch / GetPhysicsStreamPatches on the same table, the bigger table,
# the code bytes the feature expects and writes, the [world_size] layout check, the hull-shader mask patch on the bundle's hull shaders
# (raw blobs from build/ws/shader_extract.py; skipped without them) created on a WARP device.
add_executable(ws_test tests/ws_test.cpp)
target_include_directories(ws_test PRIVATE src)
target_compile_options(ws_test PRIVATE /W4 /permissive- /utf-8)
target_link_libraries(ws_test PRIVATE d3d11)
add_test(NAME ws_test COMMAND ws_test "${CMAKE_CURRENT_SOURCE_DIR}/../../JustCause3.exe" "${CMAKE_CURRENT_SOURCE_DIR}/../build/ws/shaders")

# Offline check that a shader rebuilt from HLSL (tools/re/dxbc2hlsl.py) computes what the shipped blob computes: both run on a
# WARP device over the same random textures, constants and inputs, and their render targets are compared (docs/shaders.md).
# Skipped without the directory the tool writes. Its source is not in every tree: the target exists only where it is.
if(EXISTS "${CMAKE_CURRENT_SOURCE_DIR}/tests/shader_eq_test.cpp")
  add_executable(shader_eq_test tests/shader_eq_test.cpp)
  target_compile_options(shader_eq_test PRIVATE /W4 /permissive- /utf-8)
  target_compile_definitions(shader_eq_test PRIVATE NOMINMAX)
  target_link_libraries(shader_eq_test PRIVATE d3d11 d3dcompiler dxguid)
  add_test(NAME shader_eq_test COMMAND shader_eq_test "${CMAKE_CURRENT_SOURCE_DIR}/../build/shaders/resolve")
endif()

# Offline check of `navreload` (features/nav_probe_math.h, crash N1 2026-11-07): the session replayed on world_size_nav::Select with a
# model of the streamer's IO side; the old retag vs the AI-thread unload over every slot order, read latency and random border states.
add_executable(nav_test tests/nav_test.cpp)
target_include_directories(nav_test PRIVATE src)
target_compile_options(nav_test PRIVATE /W4 /permissive- /utf-8)
add_test(NAME nav_test COMMAND nav_test)
