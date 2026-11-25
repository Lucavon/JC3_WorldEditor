// Offline check of feature world_size (features/world_size_math.h) against the retail JustCause3.exe.
//
// The exe is mapped with LoadLibraryEx(DONT_RESOLVE_DLL_REFERENCES): no DllMain / TLS, no imports bound, relocations applied. The two
// collision table readers and PatchSystemFromWorld are pure, so they run on a fake CLandscapeManager / SPatchSystem written into the
// mapped image's .data:
//   1. vanilla TerrainPhysicsGetPatch / GetPhysicsStreamPatches vs world_size_math on the same 64 x 64 table (bit-identical results);
//   2. the 128 x 128 table, layout A1 and the Europe origin;
//   3. the bytes the feature expects at every site, and the patched code: the readers' entries jump to replacements here, reached
//      through a real game caller (CLandscapeManager::IsPhysicsLoaded); the handler's stores get the new shift and table address;
//   4. the [world_size] layout check;
//   5. the hull-shader patch (world_size_shader.h) on the hull shaders of Shaders_F.shader_bundle, extracted as raw DXBC by
//      build/ws/shader_extract.py: our checksum reproduces every stored one; size 32768 / origin -16384 rewrites nothing
//      (byte-identical); the 7 visibility-mask shaders get 3 uv + 1 margin changes for A1 and Europe; every patched blob is accepted
//      by CreateHullShader on a WARP device (which rejects a wrong checksum: checked) and disassembles to the new immediates.
//   6. P2 navmesh (world_size_nav.h): Select() next to the game's own CNavMeshStreamer::UpdateTileSelection on the same streamers
//      (its DestroyMesh / cancel / BeginQueueLoad calls stubbed in the image) is identical at n = 64; the id round trip through
//      BeginQueueLoad's decode; the 128-wide grid for A1 and Europe.
//   7. P3 / P4 operands (world_size_sites.h): every site reads the constant it should; re-pointed in the image at test constants,
//      the game's own GetWaterWorksScaler, GetGerstnerScaler, GetBilinearGlobalHeight, ShouldDieAtEdgeOrWorld /
//      CalculateTrumanFactor, WorldToUiPosition / UiToWorldPosition run with them: identical to vanilla at vanilla values, the
//      expected maps / thresholds / round trips for A1 and Europe.
//   8. P3 world-uv shaders (world_size_shader.h RemapWorldUv) on every vertex / pixel / domain shader of the bundle (raw DXBC from
//      build/ws/shader_extract_uv.py): vanilla parameters rewrite nothing, exactly the census' shaders change (16 tile mask, 5 water,
//      134 horizon), none skipped, every patched blob is accepted by WARP, and the disassembly shows the new immediates.
//   9. The DLL follow-ups: tile / patch / PDA helpers against vanilla's formulas; missing_patches (world_size_patch.h): the file name
//      equals what the game's own StreamPatchLoadResource requests; the game's real StreamPatch + PatchFailed run with the short-cut:
//      a missing file gets the empty patch with no streamer request, a present one the vanilla path.
//
// Usage: ws_test <JustCause3.exe> [<dir of hs_*.dxbc> [<dir of vs/ps/ds_*.dxbc>]]   (a missing dir skips part 5 / 8; the
// second defaults to shaders_uv beside the first)
#pragma warning(disable : 4996)  // sprintf: only bound as the game's import
#include <Windows.h>
#include <d3d11.h>

#include <algorithm>
#include <array>
#include <cmath>
#include <cstdio>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <random>
#include <set>
#include <string>
#include <vector>

#include "features/world_size_math.h"
#include "features/world_size_nav.h"
#include "features/world_size_patch.h"
#include "features/world_size_shader.h"
#include "features/world_size_sites.h"
#include "features/terrain_probe.h"

namespace wm = jc3mod::world_size_math;
namespace wn = jc3mod::world_size_nav;
namespace wp = jc3mod::world_size_patch;
namespace wsh = jc3mod::world_size_shader;
namespace wsites = jc3mod::world_size_sites;

namespace {

constexpr DWORD kExeTimestamp = 1468490780;
uint8_t* g_base = nullptr;
int g_fail = 0, g_checks = 0;

uint8_t* At(uintptr_t va) { return g_base + (va - 0x140000000); }

void Check(bool ok, const char* what) {
    ++g_checks;
    if (!ok) {
        ++g_fail;
        printf("FAIL: %s\n", what);
    }
}

using GetPatchFn = void* (*)(float x, float z);
using GetPatchesFn = int (*)(float x, float z, void** out);
using IsLoadedFn = bool (*)(void* self, float x, float z);

alignas(16) uint8_t g_lm[0x1000];
alignas(16) uint8_t g_ps[0xbb60];

void SetOrigin(float ox, float oz) {
    auto ctx = reinterpret_cast<wm::WorldCtx*>(g_ps + 0xba20);
    *ctx = {ox, oz, 1.0f, 1.0f};
}

wm::Reader MakeReader(void* const* table, int n) {
    wm::Reader r;
    r.landscape = reinterpret_cast<void* const*>(At(wm::kLandscapeManager));
    r.world_ctx = reinterpret_cast<wm::WorldCtxFn>(At(wm::kWorldCtxVa));
    r.from_world = reinterpret_cast<wm::FromWorldFn>(At(wm::kFromWorldVa));
    r.margin = *reinterpret_cast<const float*>(At(wm::kMarginVa));
    r.table = table;
    r.n = n;
    return r;
}

void* Tag(int x, int z) { return reinterpret_cast<void*>(static_cast<uintptr_t>(0x10000000 + (z << 12) + (x << 4))); }

// The reader the patched entries jump to (one at a time, like the DLL's globals).
wm::Reader g_hook_reader;
void* GetPatchHook(float x, float z) { return wm::GetPatch(g_hook_reader, x, z); }
int GetPatchesHook(float x, float z, void** out) { return wm::GetPatches(g_hook_reader, x, z, out); }

bool Write(uintptr_t va, const void* bytes, size_t n) {
    DWORD old;
    if (!VirtualProtect(At(va), n, PAGE_EXECUTE_READWRITE, &old)) return false;
    memcpy(At(va), bytes, n);
    VirtualProtect(At(va), n, old, &old);
    FlushInstructionCache(GetCurrentProcess(), At(va), n);
    return true;
}

// 1. The re-implemented readers equal the game's on the game's own table.
void TestVanillaEquivalence() {
    auto game_table = reinterpret_cast<void**>(At(wm::kGameTable));
    std::mt19937 rng(1234);
    std::vector<void*> copy(64 * 64);
    for (int i = 0; i < 64 * 64; ++i) {
        game_table[i] = (rng() % 3 == 0) ? Tag(i % 64, i / 64) : nullptr;
        copy[i] = game_table[i];
    }
    auto game_get = reinterpret_cast<GetPatchFn>(At(wm::kGetPatchVa));
    auto game_gets = reinterpret_cast<GetPatchesFn>(At(wm::kGetPatchesVa));
    SetOrigin(-16384.0f, -16384.0f);
    const wm::Reader r = MakeReader(copy.data(), 64);
    std::uniform_real_distribution<float> pos(-17500.0f, 17500.0f);
    std::vector<float> pts;
    for (int i = 0; i < 200000; ++i) pts.push_back(pos(rng));
    for (float edge : {-16384.0f, -16383.999f, -16384.001f, 16383.999f, 16384.0f, 16384.001f, 0.0f, -0.0f, 511.999f, 512.0f, -16256.0f,
                       16256.0f, -16512.0f, 16512.0f, 1e9f, -1e9f})
        pts.push_back(edge);
    int mismatches = 0, nonnull = 0, multi = 0, four = 0;
    for (size_t i = 0; i + 1 < pts.size(); ++i) {
        const float x = pts[i], z = pts[(i * 7919 + 13) % pts.size()];
        void* a = game_get(x, z);
        void* b = wm::GetPatch(r, x, z);
        void* oa[4] = {}; void* ob[4] = {};
        const int na = game_gets(x, z, oa), nb = wm::GetPatches(r, x, z, ob);
        bool same = a == b && na == nb;
        for (int k = 0; k < na && k < 4 && same; ++k) same = oa[k] == ob[k];
        if (!same && ++mismatches <= 5)
            printf("  mismatch at %.3f %.3f: get %p / %p, gets %d / %d\n", x, z, a, b, na, nb);
        nonnull += a != nullptr;
        multi += na > 1;
        four += na == 4;
    }
    printf("vanilla equivalence: %zu points, %d with a patch, %d with >1 nearby, %d with 4, %d mismatches\n", pts.size(), nonnull,
           multi, four, mismatches);
    Check(mismatches == 0, "re-implemented readers == game readers on the 64 x 64 table");
    Check(nonnull > 1000 && multi > 1000 && four > 10, "equivalence sample covers hits, several and the 4-limit");
    memset(game_table, 0, 64 * 64 * sizeof(void*));
}

// 2. The bigger table: layout A1 (origin -16384, 65,536 m) and the Europe origin.
void TestBigTable() {
    const int n = 128;
    std::vector<void*> t(n * n);
    for (int z = 8; z < 16; ++z)
        for (int x = 72; x < 80; ++x) t[z * n + x] = Tag(x, z);  // the P0 copy: LOD 12 cell (9, 1)
    t[127 * n + 127] = Tag(127, 127);
    t[5 * n + 5] = Tag(5, 5);  // vanilla land keeps its slot
    SetOrigin(-16384.0f, -16384.0f);
    const wm::Reader r = MakeReader(t.data(), n);
    auto game_get = reinterpret_cast<GetPatchFn>(At(wm::kGetPatchVa));
    Check(wm::GetPatch(r, 22500.0f, -10000.0f) == Tag(75, 12), "A1: copy at 22500, -10000 -> patch (75, 12)");
    Check(game_get(22500.0f, -10000.0f) == nullptr, "A1: the game's reader finds nothing at x 22500 (index 75 >= 64)");
    Check(wm::GetPatch(r, 20480.0f, -12288.0f) == Tag(72, 8), "A1: copy's corner 20480, -12288 -> (72, 8)");
    Check(wm::GetPatch(r, 20479.9f, -12288.0f) == nullptr, "A1: just west of the copy -> nothing");
    Check(wm::GetPatch(r, 49151.0f, 49151.0f) == Tag(127, 127), "A1: far corner 49151 -> (127, 127)");
    Check(wm::GetPatch(r, 49152.0f, 0.0f) == nullptr, "A1: x 49152 is outside the 65,536 m world");
    Check(wm::GetPatch(r, -16384.0f + 5 * 512 + 1, -16384.0f + 5 * 512 + 1) == Tag(5, 5), "A1: vanilla slot (5, 5) unchanged");
    void* out[4] = {};
    int c = wm::GetPatches(r, 20480.0f, -8192.0f, out);  // copy's NW... corner (x 72, z 15/16 border): only z 15 exists
    Check(c == 1 && out[0] == Tag(72, 15), "A1: GetPatches at the copy's corner 20480, -8192 -> (72, 15) only");
    c = wm::GetPatches(r, 22528.0f, -10240.0f, out);  // a patch corner inside the copy: 4 patches
    Check(c == 4 && out[0] == Tag(75, 11) && out[1] == Tag(76, 11) && out[2] == Tag(75, 12) && out[3] == Tag(76, 12),
          "A1: GetPatches at an inner corner -> 4 patches, row by row");
    c = wm::GetPatches(r, 49152.0f, 49152.0f, out);  // the square straddles the far corner: clamped to 127 like vanilla's 63
    Check(c == 1 && out[0] == Tag(127, 127), "A1: GetPatches across the far corner -> (127, 127)");
    c = wm::GetPatches(r, 60000.0f, 60000.0f, out);  // wholly beyond: low bound > clamped high bound, nothing (as vanilla)
    Check(c == 0, "A1: GetPatches beyond the world -> none");

    SetOrigin(-27648.0f, -39936.0f);  // Europe: x -27648 .. 37888, z -39936 .. 25600
    std::vector<void*> e(n * n);
    e[0] = Tag(0, 0);
    e[127 * n + 127] = Tag(127, 127);
    const wm::Reader re = MakeReader(e.data(), n);
    Check(wm::GetPatch(re, -27648.0f, -39936.0f) == Tag(0, 0), "Europe: SW corner -> (0, 0)");
    Check(wm::GetPatch(re, 37887.0f, 25599.0f) == Tag(127, 127), "Europe: NE corner -> (127, 127)");
    Check(wm::GetPatch(re, -27649.0f, 0.0f) == nullptr && wm::GetPatch(re, 37888.0f, 0.0f) == nullptr, "Europe: outside -> nothing");
}

// 3. Sites: expected bytes, current targets, and the patched code paths.
void TestSites() {
    for (const wm::Site& s : wm::kStoreSites) {
        Check(memcmp(At(s.va), s.expected, s.size) == 0, s.what);
        if (s.size == 7) Check(wm::RipTarget(s.va, s.expected, 7) == wm::kGameTable, "store lea aims at 0x142eed260");
    }
    for (const wm::Site& s : wm::kEntrySites) Check(memcmp(At(s.va), s.expected, s.size) == 0, s.what);
    for (const wm::Call& c : {wm::kLandscapeCreateCall, wm::kPatchSystemCreateCall, wm::kStreamSystemCreateCall, wm::kCreateComputeCall}) {
        const uint8_t* p = At(c.site);
        Check(p[0] == 0xE8 && wm::RipTarget(c.site, p, 5) == c.target, c.what);
    }
    Check(*reinterpret_cast<const float*>(At(wm::kMarginVa)) == 128.0f, "GetPhysicsStreamPatches margin = 128");
    Check(memcmp(At(wsites::kTessEdgeInitVa), wsites::kTessEdgeInit, sizeof wsites::kTessEdgeInit) == 0, "tess_edge: Init's mov [rsi + 0x458], 20.0f");
    Check(*reinterpret_cast<const float*>(At(wsites::kTessEdgeImmediateVa)) == 20.0f, "tess_edge: the immediate is the float the patch expects");

    // The handler's stores, re-pointed at a table near the image (rel32 reach checked) with shift 7.
    uint8_t lea[7], shl[4];
    const uintptr_t fake_table = reinterpret_cast<uintptr_t>(At(0x142f00000));
    Check(wm::LeaRaxRip(reinterpret_cast<uintptr_t>(At(wm::kStoreSites[1].va)), fake_table, lea), "lea within reach");
    Check(wm::RipTarget(reinterpret_cast<uintptr_t>(At(wm::kStoreSites[1].va)), lea, 7) == fake_table, "lea decodes to the table");
    Check(!wm::LeaRaxRip(0x140000000, 0x340000000, lea), "lea out of reach refused");
    wm::ShlRcx(wm::Log2(128), shl);
    Check(shl[3] == 7 && memcmp(shl, wm::kStoreSites[0].expected, 3) == 0, "shl rcx, 7 keeps the opcode");
    Check(wm::Log2(64) == 6 && wm::Log2(256) == 8, "log2");

    // The readers' entries -> the replacements here, reached through CLandscapeManager::IsPhysicsLoaded.
    const int n = 128;
    std::vector<void*> t(n * n);
    t[12 * n + 75] = Tag(75, 12);
    SetOrigin(-16384.0f, -16384.0f);
    g_hook_reader = MakeReader(t.data(), n);
    uint8_t jmp[14];
    wm::JmpAbs(reinterpret_cast<uintptr_t>(&GetPatchHook), jmp);
    Check(Write(wm::kGetPatchVa, jmp, 14), "patch TerrainPhysicsGetPatch entry");
    wm::JmpAbs(reinterpret_cast<uintptr_t>(&GetPatchesHook), jmp);
    Check(Write(wm::kGetPatchesVa, jmp, 14), "patch GetPhysicsStreamPatches entry");
    auto is_loaded = reinterpret_cast<IsLoadedFn>(At(wm::kIsPhysicsLoadedVa));
    Check(is_loaded(g_lm, 22500.0f, -10000.0f), "IsPhysicsLoaded(22500, -10000) through the patched entry: loaded");
    Check(!is_loaded(g_lm, 22500.0f, -9000.0f), "IsPhysicsLoaded(22500, -9000): not loaded");
    void* out[4] = {};
    const int c = reinterpret_cast<GetPatchesFn>(At(wm::kGetPatchesVa))(22500.0f, -10000.0f, out);
    Check(c == 1 && out[0] == Tag(75, 12), "patched GetPhysicsStreamPatches entry");
    for (const wm::Site& s : wm::kEntrySites) Write(s.va, s.expected, s.size);
    Check(!is_loaded(g_lm, 22500.0f, -10000.0f), "restored entry: the game's reader again (index 75 out of its table)");
}

// 4. [world_size] layout check.
void TestLayout() {
    wm::Layout l;
    Check(wm::Check(l).empty(), "default layout A1 (65536, -16384, -16384, 128) ok");
    l.origin_x = -27648.0f, l.origin_z = -39936.0f;
    Check(wm::Check(l).empty(), "Europe origin ok");
    l.tess_edge = 80.0f;
    Check(wm::Check(l).empty(), "tess_edge 80 ok");
    l.tess_edge = -1.0f;
    Check(!wm::Check(l).empty(), "tess_edge below 0 refused");
    l.tess_edge = 0.0f;
    l = {};
    l.table = 0;
    Check(wm::Check(l).empty(), "table=0 (P0 probe) ok");
    l = {};
    l.size = 65535;
    Check(!wm::Check(l).empty(), "size 65535 refused (not a multiple of 4096)");
    l = {};
    l.table = 96;
    Check(!wm::Check(l).empty(), "table 96 refused (not a power of two)");
    l = {};
    l.table = 64;
    Check(!wm::Check(l).empty(), "table 64 refused for 65,536 m (128 patches)");
    l = {};
    l.size = 32768, l.table = 64;
    Check(wm::Check(l).empty(), "vanilla size with a 64 table ok");
    l = {};
    l.size = 131072 + 4096, l.table = 512;
    Check(!wm::Check(l).empty(), "size above 131072 refused");
    l = {};
    l.origin_x = NAN;
    Check(!wm::Check(l).empty(), "NaN origin refused");
}

std::vector<uint8_t> ReadFile(const std::filesystem::path& p) {
    std::ifstream f(p, std::ios::binary);
    return std::vector<uint8_t>((std::istreambuf_iterator<char>(f)), std::istreambuf_iterator<char>());
}

// D3DDisassemble from the system's d3dcompiler_47.dll (as tools/re/shader_dump.py); empty when unavailable.
std::string Disassemble(const std::vector<uint8_t>& blob) {
    static HMODULE dll = LoadLibraryW(L"d3dcompiler_47.dll");
    if (!dll) return {};
    using Fn = HRESULT(WINAPI*)(const void*, SIZE_T, UINT, const char*, ID3DBlob**);
    auto fn = reinterpret_cast<Fn>(GetProcAddress(dll, "D3DDisassemble"));
    ID3DBlob* out = nullptr;
    if (!fn || FAILED(fn(blob.data(), blob.size(), 0, nullptr, &out)) || !out) return {};
    std::string s(static_cast<const char*>(out->GetBufferPointer()), out->GetBufferSize());
    out->Release();
    return s;
}

size_t Count(const std::string& s, const std::string& what) {
    size_t n = 0;
    for (size_t p = s.find(what); p != std::string::npos; p = s.find(what, p + 1)) ++n;
    return n;
}

// 5. The hull-shader patch.
void TestShaders(const char* dir) {
    namespace fs = std::filesystem;
    if (!dir || !fs::is_directory(dir)) {
        printf("SKIP hull-shader checks: no blob dir (python build/ws/shader_extract.py)\n");
        return;
    }
    ID3D11Device* dev = nullptr;
    const D3D_FEATURE_LEVEL want = D3D_FEATURE_LEVEL_11_0;
    const HRESULT hr = D3D11CreateDevice(nullptr, D3D_DRIVER_TYPE_WARP, nullptr, 0, &want, 1, D3D11_SDK_VERSION, &dev, nullptr, nullptr);
    Check(SUCCEEDED(hr) && dev, "WARP D3D11 device (feature level 11_0)");
    auto creates = [&](const std::vector<uint8_t>& b) {
        ID3D11HullShader* hs = nullptr;
        const bool ok = dev && SUCCEEDED(dev->CreateHullShader(b.data(), b.size(), nullptr, &hs)) && hs;
        if (hs) hs->Release();
        return ok;
    };
    int blobs = 0, checksums = 0, identical = 0, mask = 0, a1_ok = 0, eu_ok = 0, created = 0, disasm = 0;
    for (const auto& e : fs::directory_iterator(dir)) {
        if (e.path().extension() != ".dxbc") continue;
        const std::vector<uint8_t> orig = ReadFile(e.path());
        const std::string name = e.path().stem().string();
        ++blobs;
        checksums += wsh::ChecksumOk(orig.data(), orig.size());
        std::vector<uint8_t> v = orig;  // vanilla layout: nothing may change
        const auto rv = wsh::PatchVisibilityMask(v.data(), v.size(), 32768, -16384, -16384);
        identical += v == orig;
        std::vector<uint8_t> a1 = orig, eu = orig;
        const auto ra = wsh::PatchVisibilityMask(a1.data(), a1.size(), 65536, -16384, -16384);
        const auto re = wsh::PatchVisibilityMask(eu.data(), eu.size(), 65536, -27648, -39936);
        if (!ra.uv && !ra.margin) {
            Check(a1 == orig && rv.uv == 0, (name + ": not a mask shader, untouched").c_str());
            continue;
        }
        ++mask;
        Check(rv.uv == 3 && rv.margin == 1, (name + ": vanilla layout matches 3 uv + 1 margin").c_str());
        a1_ok += ra.uv == 3 && ra.margin == 1 && wsh::ChecksumOk(a1.data(), a1.size()) && a1 != orig;
        eu_ok += re.uv == 3 && re.margin == 1 && wsh::ChecksumOk(eu.data(), eu.size());
        const bool c = creates(orig) && creates(a1) && creates(eu);
        created += c;
        Check(c, (name + ": original, A1 and Europe blobs accepted by CreateHullShader").c_str());
        std::vector<uint8_t> bad = a1;
        bad[4] ^= 1;
        Check(!creates(bad), (name + ": a wrong checksum is rejected (so acceptance proves ours)").c_str());
        const std::string da = Disassemble(a1), de = Disassemble(eu), d0 = Disassemble(orig);
        if (!da.empty()) {
            // per `mad` two components print each value; the margin vector prints it four times (two negative).
            // 1/65536 = 0.000015, 0.25 = 16384/65536, 64/65536 = 0.000977; Europe: 0.421875 (x), 0.609375 (z)
            const bool ok = Count(d0, "0.000031") == 6 && Count(da, "0.000031") == 0 && Count(da, "0.000015") == 6 &&
                            Count(da, "0.250000") >= 6 && Count(da, "0.000977") == 4 && Count(de, "0.421875") == 3 &&
                            Count(de, "0.609375") == 3;
            disasm += ok;
            Check(ok, (name + ": disassembly shows the new immediates").c_str());
        }
    }
    if (dev) dev->Release();
    printf("hull shaders: %d blobs, %d stored checksums reproduced, %d unchanged for 32768/-16384, %d mask shaders (A1 ok %d, "
           "Europe ok %d, created %d, disassembly ok %d)\n",
           blobs, checksums, identical, mask, a1_ok, eu_ok, created, disasm);
    Check(blobs >= 21 && checksums == blobs, "DXBC checksum == the stored one on every hull shader");
    Check(identical == blobs, "vanilla size / origin rewrite nothing");
    Check(mask == 7 && a1_ok == 7 && eu_ok == 7 && created == 7, "the 7 visibility-mask shaders patch and create for A1 and Europe");
}

// The image is mapped without its imports; game code run here (std::_Sort, swap, the patch file name) reaches memmove / memcpy / memset /
// sprintf through the IAT. Binds just those to this process' CRT. Returns how many entries were bound.
int BindMemFunctions() {
    auto dos = reinterpret_cast<IMAGE_DOS_HEADER*>(g_base);
    auto nt = reinterpret_cast<IMAGE_NT_HEADERS*>(g_base + dos->e_lfanew);
    const auto& dir = nt->OptionalHeader.DataDirectory[IMAGE_DIRECTORY_ENTRY_IMPORT];
    int bound = 0;
    for (auto d = reinterpret_cast<IMAGE_IMPORT_DESCRIPTOR*>(g_base + dir.VirtualAddress); d->Name; ++d) {
        auto names = reinterpret_cast<IMAGE_THUNK_DATA64*>(g_base + (d->OriginalFirstThunk ? d->OriginalFirstThunk : d->FirstThunk));
        auto iat = reinterpret_cast<IMAGE_THUNK_DATA64*>(g_base + d->FirstThunk);
        for (; names->u1.AddressOfData; ++names, ++iat) {
            if (IMAGE_SNAP_BY_ORDINAL64(names->u1.Ordinal)) continue;
            const char* fn = reinterpret_cast<IMAGE_IMPORT_BY_NAME*>(g_base + names->u1.AddressOfData)->Name;
            void* to = !strcmp(fn, "memmove") ? reinterpret_cast<void*>(&memmove)
                       : !strcmp(fn, "memcpy") ? reinterpret_cast<void*>(&memcpy)
                       : !strcmp(fn, "memset") ? reinterpret_cast<void*>(&memset)
                       : !strcmp(fn, "sprintf") ? reinterpret_cast<void*>(static_cast<int (*)(char*, const char*, ...)>(&sprintf))
                                                : nullptr;
            if (!to) continue;
            DWORD old;
            VirtualProtect(&iat->u1.Function, 8, PAGE_READWRITE, &old);
            iat->u1.Function = reinterpret_cast<ULONGLONG>(to);
            VirtualProtect(&iat->u1.Function, 8, old, &old);
            ++bound;
        }
    }
    return bound;
}

// A page within rel32 reach of the mapped image (trampolines, re-pointed constants).
uint8_t* AllocNear(size_t bytes) {
    const uintptr_t base = reinterpret_cast<uintptr_t>(g_base) + 0x1000000;
    for (uintptr_t step = 0x10000; step < 0x7F000000; step += 0x10000)
        for (uintptr_t cand : {base - step, base + step})
            if (void* p = VirtualAlloc(reinterpret_cast<void*>(cand & ~0xFFFFull), bytes, MEM_RESERVE | MEM_COMMIT,
                                       PAGE_EXECUTE_READWRITE))
                return static_cast<uint8_t*>(p);
    return nullptr;
}

// Retargets the `call rel32` at site (doc VA) to fn through a `jmp [rip]` trampoline written at *tramp (advanced by 14).
bool RedirectInImage(uintptr_t site, void* fn, uint8_t** tramp) {
    uint8_t* t = *tramp;
    wm::JmpAbs(reinterpret_cast<uintptr_t>(fn), t);
    *tramp += 16;
    const long long d = reinterpret_cast<long long>(t) - reinterpret_cast<long long>(At(site) + 5);
    if (At(site)[0] != 0xE8 || d < INT32_MIN || d > INT32_MAX) return false;
    const int32_t d32 = static_cast<int32_t>(d);
    return Write(site + 1, &d32, 4);
}

// Points the operand at a test constant (in reach), returning the old disp to restore.
int32_t Repoint(const wsites::Operand& op, const float* value) {
    int32_t old, d32 = static_cast<int32_t>(reinterpret_cast<long long>(value) - reinterpret_cast<long long>(At(op.va) + op.len));
    memcpy(&old, At(op.va + op.len - 4), 4);
    Write(op.va + op.len - 4, &d32, 4);
    return old;
}
void Restore(const wsites::Operand& op, int32_t old) { Write(op.va + op.len - 4, &old, 4); }

// --- 6. navmesh -----------------------------------------------------------------------------------------------------------

struct NavLog {
    std::vector<int> destroyed;  // tile index of each destroyed slot
    std::vector<int> cancelled;
    int begins = 0;
} g_navlog;
void StubDestroy(void*, void* tile) { g_navlog.destroyed.push_back(*reinterpret_cast<int*>(static_cast<uint8_t*>(tile) + wn::kTileIndex)); }
void StubCancel(int request) { g_navlog.cancelled.push_back(request); }
void StubBegin(void*) { ++g_navlog.begins; }
void StubSwap(void* a, void* b) {  // the game's std::swap<STile> frees through the allocator (unbound imports in the mapped image)
    uint8_t t[wn::kTileSize];
    memcpy(t, a, sizeof t), memcpy(a, b, sizeof t), memcpy(b, t, sizeof t);
}

alignas(16) uint8_t g_cam[0x200];
alignas(16) uint8_t g_cam_owner[0x600];

void SetCamera(float x, float y, float z) {
    const float p[3] = {x, y, z};
    memcpy(g_cam + 0x104, p, 12);
}

// A random but consistent streamer state around tile `center` (n wide): loaded tiles unique, queue junk, flags.
void RandomStreamer(uint8_t* s, std::mt19937& rng, int n, int center) {
    memset(s, 0, 0x718);
    *reinterpret_cast<void**>(s + wn::kWorld) = reinterpret_cast<void*>(0x1234);
    auto near_tile = [&] { return center + static_cast<int>(rng() % 5) - 2 + (static_cast<int>(rng() % 5) - 2) * n; };
    const int r = rng() % 4;
    wn::At<int>(s, wn::kPrevCenter) = r == 0 ? -1 : r == 1 ? center : near_tile();
    int count = rng() % 10;
    std::vector<int> used;
    for (int i = 0; i < count; ++i) {
        int t = near_tile();
        if (std::find(used.begin(), used.end(), t) != used.end()) continue;
        used.push_back(t);
    }
    wn::At<int>(s, wn::kLoadedCount) = static_cast<int>(used.size());
    for (size_t i = 0; i < used.size(); ++i) *reinterpret_cast<int*>(s + wn::kTiles + i * wn::kTileSize + wn::kTileIndex) = used[i];
    wn::At<int>(s, wn::kQueuedCount) = rng() % 4;
    wn::At<bool>(s, wn::kForce) = rng() % 3 == 0;
    wn::At<int>(s, wn::kRequest) = rng() % 2 ? static_cast<int>(rng() % 1000) + 1 : 0;
    wn::At<bool>(s, wn::kCanceling) = rng() % 3 == 0;
    wn::At<int>(s, wn::kLoading) = rng() % 3 == 0 ? -1 : near_tile();
}

void TestNav() {
    Check(BindMemFunctions() >= 4, "nav: memmove / memcpy / memset / sprintf imports bound for the game code run here");
    uint8_t* tramp = AllocNear(4096);
    Check(tramp != nullptr, "nav: trampoline page near the image");
    if (!tramp) return;
    // the game's UpdateTileSelection, its calls to DestroyMesh / cancel / BeginQueueLoad stubbed (swap and sort stay the game's)
    Check(wm::RipTarget(0x14067d90d, At(0x14067d90d), 5) == wsites::kNavDestroyMeshVa &&
              wm::RipTarget(0x14067d928, At(0x14067d928), 5) == wsites::kNavSwapTileVa &&
              wm::RipTarget(0x14067d96b, At(0x14067d96b), 5) == wsites::kNavCancelVa &&
              wm::RipTarget(0x14067d97a, At(0x14067d97a), 5) == wsites::kNavBeginQueueVa,
          "nav: UpdateTileSelection calls DestroyMesh, swap<STile>, cancel, BeginQueueLoad (the addresses Select uses)");
    Check(RedirectInImage(0x14067d90d, reinterpret_cast<void*>(&StubDestroy), &tramp), "nav: stub DestroyMesh in the image");
    Check(RedirectInImage(0x14067d96b, reinterpret_cast<void*>(&StubCancel), &tramp), "nav: stub cancel in the image");
    Check(RedirectInImage(0x14067d97a, reinterpret_cast<void*>(&StubBegin), &tramp), "nav: stub BeginQueueLoad in the image");
    Check(RedirectInImage(0x14067d928, reinterpret_cast<void*>(&StubSwap), &tramp), "nav: stub swap<STile> in the image");
    *reinterpret_cast<uint8_t**>(g_cam_owner + 0x5c0) = g_cam;
    *reinterpret_cast<uint8_t**>(At(wsites::kNavCameraVa)) = g_cam_owner;
    using SelectFn = void (*)(void*);
    auto game_select = reinterpret_cast<SelectFn>(At(wsites::kNavSelectVa));
    wn::Game game;
    game.box_dist_sq = reinterpret_cast<decltype(game.box_dist_sq)>(At(wsites::kAaBoxDistSqVa));
    game.destroy_mesh = &StubDestroy;
    game.swap_tiles = &StubSwap;
    game.cancel = &StubCancel;
    game.begin_queue_load = &StubBegin;
    game.camera_root = reinterpret_cast<const uint8_t* const*>(At(wsites::kNavCameraVa));
    game.hysteresis = *reinterpret_cast<const float*>(At(wsites::kNavHysteresisVa));
    Check(game.hysteresis == 16.0f, "nav: hysteresis 16 m");
    Check(*reinterpret_cast<const float*>(At(wsites::kNavMapMinVa)) == -16384.0f &&
              *reinterpret_cast<const float*>(At(wsites::kNavMapMaxVa)) == 16384.0f,
          "nav: MapMinF / MapMaxF = -16384 / 16384");
    for (uintptr_t site : {wsites::kNavSelectCallVa, wsites::kNavFormatCallVa}) Check(At(site)[0] == 0xE8, "nav: call site");
    Check(wm::RipTarget(wsites::kNavSelectCallVa, At(wsites::kNavSelectCallVa), 5) == wsites::kNavSelectVa,
          "nav: DoWork calls UpdateTileSelection at 0x1406834bb");
    Check(wm::RipTarget(wsites::kNavFormatCallVa, At(wsites::kNavFormatCallVa), 5) == wsites::kNavFormatVa,
          "nav: BeginQueueLoad calls FormatString at 0x140671709");
    Check(strcmp(reinterpret_cast<const char*>(At(wsites::kNavFormatStringVa)), "ai/tiles/%d_%d.navmeshc") == 0,
          "nav: the format string");

    // 6a. vanilla grid: Select() == the game's UpdateTileSelection
    const wm::NavGrid g64;
    std::mt19937 rng(77);
    std::uniform_real_distribution<float> pos(-17500.0f, 17500.0f);
    alignas(16) static uint8_t sa[0x718], sb[0x718];
    int mismatches = 0, destroys = 0, cancels = 0, begins = 0, queued = 0, returned_early = 0;
    for (int it = 0; it < 30000; ++it) {
        const float x = it % 50 == 0 ? (rng() % 2 ? 1e7f : -1e7f) : pos(rng), z = pos(rng);
        SetCamera(x, 1100.0f, z);
        RandomStreamer(sa, rng, 64, wn::TileForPos(g64, x, z));
        memcpy(sb, sa, sizeof sa);
        g_navlog = {};
        game_select(sa);
        const NavLog la = g_navlog;
        g_navlog = {};
        wn::Select(sb, game, g64);
        const NavLog lb = g_navlog;
        const bool same = memcmp(sa, sb, sizeof sa) == 0 && la.destroyed == lb.destroyed && la.cancelled == lb.cancelled &&
                          la.begins == lb.begins;
        if (!same && ++mismatches <= 5) printf("  nav mismatch at %.1f %.1f (it %d)\n", x, z, it);
        destroys += !la.destroyed.empty(), cancels += !la.cancelled.empty(), begins += la.begins;
        queued += wn::At<int>(sa, wn::kQueuedCount) > 0, returned_early += la.begins == 0;
    }
    printf("nav selection: 30000 states, %d mismatches (destroy %d, cancel %d, begin %d, queued %d, early return %d)\n", mismatches,
           destroys, cancels, begins, queued, returned_early);
    Check(mismatches == 0, "nav: Select == game UpdateTileSelection at n = 64 (state + calls)");
    Check(destroys > 1000 && cancels > 500 && begins > 5000 && returned_early > 1000, "nav: sample covers every branch");
    using DistFn = float (*)(void*, unsigned, const wn::Vec3*);
    auto game_dist = reinterpret_cast<DistFn>(At(wsites::kNavMinDistVa));
    int dist_bad = 0;
    for (int it = 0; it < 20000; ++it) {
        const unsigned id = rng() % 4096;
        const wn::Vec3 p{pos(rng), 1000.0f, pos(rng)};
        const float a = game_dist(sa, id, &p), b = wn::TileDistSq(game, g64, static_cast<int>(id), p);
        dist_bad += memcmp(&a, &b, 4) != 0;
    }
    Check(dist_bad == 0, "nav: TileDistSq == game GetMinTileDistSq at n = 64 (bit-identical)");

    // 6b. BeginQueueLoad decodes (id & 63, id >> 6) with a sign fix; NavFileIndices gives the grid's X, Z back
    for (int n : {64, 128, 256}) {
        wm::NavGrid g;
        g.n = n;
        int bad = 0;
        for (int id = 0; id < n * n; ++id) {
            const int adj = (id >> 31) & 0x3f, lo = ((id + adj) & 0x3f) - adj, hi = (id + adj) >> 6;  // the game's cdq / and / sar
            unsigned x, z;
            wn::NavFileIndices(g, static_cast<unsigned>(lo), static_cast<unsigned>(hi), &x, &z);
            bad += static_cast<int>(x) != id % n || static_cast<int>(z) != id / n;
        }
        Check(bad == 0, ("nav: file name indices round trip, n = " + std::to_string(n)).c_str());
    }

    // 6c. the 65,536 m grids
    wm::Layout a1;
    a1.navmesh = true;
    const wm::NavGrid g = wm::Nav(a1);
    Check(g.n == 128 && g.origin_x == -16384.0f, "nav A1: 128 tiles from -16384");
    Check(wn::TileForPos(g, 22500.0f, -10000.0f) == 12 * 128 + 75, "nav A1: the copy at 22500, -10000 -> tile 75_12");
    Check(wn::TileForPos(g, -1674.0f, 4888.0f) == wn::TileForPos(g64, -1674.0f, 4888.0f) / 64 * 128 + 28,
          "nav A1: vanilla's tile 28_41 keeps its X_Z name");
    Check(wn::TileForPos(g, 60000.0f, 60000.0f) == 127 * 128 + 127 && wn::TileForPos(g, -20000.0f, -20000.0f) == 0,
          "nav A1: clamped at the world's corners");
    memset(sb, 0, sizeof sb);
    wn::At<int>(sb, wn::kPrevCenter) = -1, wn::At<int>(sb, wn::kLoading) = -1;
    SetCamera(22500.0f, 1100.0f, -10000.0f);
    g_navlog = {};
    wn::Select(sb, game, g);
    std::vector<int> q(reinterpret_cast<int*>(sb + wn::kQueued), reinterpret_cast<int*>(sb + wn::kQueued) + wn::At<int>(sb, wn::kQueuedCount));
    std::vector<int> want;
    for (int z = 11; z <= 13; ++z)
        for (int x = 74; x <= 76; ++x) want.push_back(z * 128 + x);
    std::sort(want.begin(), want.end());
    Check(q == want && g_navlog.begins == 1, "nav A1: at the copy the 3 x 3 tiles 74..76 x 11..13 are queued");
    wm::Layout eu = a1;
    eu.origin_x = -27648.0f, eu.origin_z = -39936.0f;
    Check(wm::Check(eu).empty(), "nav Europe layout ok");
    const wm::NavGrid ge = wm::Nav(eu);
    Check(wn::TileForPos(ge, -27648.0f, -39936.0f) == 0 && wn::TileForPos(ge, 37887.0f, 25599.0f) == 128 * 128 - 1,
          "nav Europe: corners -> tiles 0_0 and 127_127");
    const wn::Vec3 p{-27648.0f + 512 * 3 + 10, 0, -39936.0f + 512 * 5 + 20};
    Check(wn::TileDistSq(game, ge, 5 * 128 + 3, p) == 0.0f && wn::TileDistSq(game, ge, 5 * 128 + 4, p) == 502.0f * 502.0f,
          "nav Europe: tile distance from the per-axis origin");
    wm::Layout bad = a1;
    bad.origin_x = -16000.0f;
    Check(!wm::Check(bad).empty(), "nav: an origin off the 512 m grid is refused");
}

// --- 7. operands ----------------------------------------------------------------------------------------------------------

template <size_t N>
bool AllRead(const wsites::Operand (&ops)[N], float value, size_t expect, const char* what) {
    bool ok = N == expect;
    for (const wsites::Operand& op : ops) {
        ok &= wm::RipTarget(op.va, At(op.va), op.len) == op.target;
        float v;
        memcpy(&v, At(op.target), 4);
        ok &= v == value;
    }
    Check(ok, what);
    return ok;
}

void TestOperands() {
    AllRead(wsites::kOceanScaleX, 1.0f / 32768, 2, "ops: ocean x scale 1/32768 (2)");
    AllRead(wsites::kOceanScaleZ, -1.0f / 32768, 2, "ops: ocean z scale -1/32768 (2)");
    AllRead(wsites::kOceanOffsetX, 0.5f, 2, "ops: ocean x offset 0.5 (2)");
    AllRead(wsites::kOceanOffsetZ, 0.5f, 2, "ops: ocean z offset 0.5 (2)");
    AllRead(wsites::kCullOffset, 1.0f, 2, "ops: cull mask offsets 1.0 (2)");
    AllRead(wsites::kGlobalOrigin, -16384.0f, 2, "ops: global heightfield origin MapMinF (2)");
    AllRead(wsites::kReflectionScale, 32768.0f, 1, "ops: reflection plane 32768 (1)");
    AllRead(wsites::kPdaWorldToMap, 1.0f / 32, 32, "ops: PDA world -> map 1/32 (32)");
    AllRead(wsites::kPdaHalfWorld, 16384.0f, 11, "ops: PDA UI -> world 16384 (11)");
    AllRead(wsites::kPdaInvHalfWorld, 1.0f / 16384, 2, "ops: PDA radius -> zoom 1/16384 (2)");
    AllRead(wsites::kPdaMaxZoom, 12.0f, 3, "ops: PDA max zoom 12 (3)");
    AllRead(wsites::kEdgeKill, 32268.0f, 1, "ops: edge kill 32268");
    AllRead(wsites::kEdgeWarn, 30268.0f, 1, "ops: edge warning 30268");
    bool gs = true;
    for (const wsites::Operand& op : wsites::kGlobalScale) gs &= wm::RipTarget(op.va, At(op.va), op.len) == op.target;
    Check(gs && wsites::Count(wsites::kGlobalScale) == 2, "ops: global heightfield scale (.bss, 2 reads)");
    Check(memcmp(At(wsites::kPdaSnapTableVa), wm::kVanillaSnaps, sizeof wm::kVanillaSnaps) == 0, "ops: PDA snap table vanilla");
    Check(memcmp(At(wsites::kPdaClampJumpVa), "\x75\x7e", 2) == 0 && At(wsites::kPdaClampJumpVa - 7)[0] == 0x44,
          "ops: PDA pan clamp branch `jne +0x7e` after `cmp [rsi + 0x218], r15b`");

    float* c = reinterpret_cast<float*>(AllocNear(4096));
    Check(c != nullptr, "ops: constant page near the image");
    if (!c) return;
    std::mt19937 rng(5);

    // 7a. ocean scalers on a fake render block with known maps
    using ScalerFn = float (*)(void* block, float x, float z);
    std::vector<uint8_t> block(0x10bf98 + 0x100000 + 64);
    for (int v = 0; v < 1024; ++v)
        for (int u = 0; u < 1024; ++u) {
            block[0xbf97 + v * 1024 + u] = static_cast<uint8_t>((u * 7 + v * 3) & 0xff);
            block[0x10bf98 + v * 1024 + u] = static_cast<uint8_t>((u * 5 + v * 11) & 0xff);
        }
    auto ww = reinterpret_cast<ScalerFn>(At(0x1403389a0));
    auto gs_fn = reinterpret_cast<ScalerFn>(At(0x140338850));
    std::uniform_real_distribution<float> vp(-16384.0f, 16384.0f);
    std::vector<std::pair<float, float>> pts;
    for (int i = 0; i < 5000; ++i) pts.push_back({vp(rng), vp(rng)});
    std::vector<float> ref_ww, ref_gs;
    for (auto [x, z] : pts) ref_ww.push_back(ww(block.data(), x, z)), ref_gs.push_back(gs_fn(block.data(), x, z));
    auto set_ocean = [&](const wm::Layout& l) {
        const wm::OceanMap o = wm::Ocean(l);
        c[0] = o.scale_x, c[1] = o.offset_x, c[2] = o.scale_z, c[3] = o.offset_z;
    };
    std::vector<std::pair<const wsites::Operand*, int32_t>> undo;
    auto rp = [&](const wsites::Operand* ops, size_t n, const float* v) {
        for (size_t i = 0; i < n; ++i) undo.push_back({&ops[i], Repoint(ops[i], v)});
    };
    auto unrp = [&] {
        for (auto& [op, old] : undo) Restore(*op, old);
        undo.clear();
    };
    wm::Layout v32;
    v32.size = 32768, v32.table = 64;
    set_ocean(v32);
    rp(wsites::kOceanScaleX, 2, &c[0]), rp(wsites::kOceanOffsetX, 2, &c[1]), rp(wsites::kOceanScaleZ, 2, &c[2]),
        rp(wsites::kOceanOffsetZ, 2, &c[3]);
    int same = 0;
    for (size_t i = 0; i < pts.size(); ++i) {
        const float a = ww(block.data(), pts[i].first, pts[i].second), b = gs_fn(block.data(), pts[i].first, pts[i].second);
        same += memcmp(&a, &ref_ww[i], 4) == 0 && memcmp(&b, &ref_gs[i], 4) == 0;
    }
    Check(same == static_cast<int>(pts.size()), "ocean: re-pointed at vanilla values = the shipped scalers (bit-identical)");
    // A1: texel (u, v) sits at world x = -16384 + u * 65536 / 1023, z = -16384 + 65536 - v * 65536 / 1023 (north-up)
    wm::Layout a1;
    set_ocean(a1);
    int hits = 0, tested = 0;
    for (int k = 0; k < 2000; ++k) {
        const int u = rng() % 1023, v = rng() % 1023;
        const float x = static_cast<float>(-16384.0 + (u + 0.25) * 65536.0 / 1023.0);
        const float z = static_cast<float>(-16384.0 + 65536.0 - (v + 0.5) * 65536.0 / 1023.0);
        const float fu = 0.25f, fv = 0.5f;
        auto at = [&](size_t base, int uu, int vv) { return static_cast<float>(block[base + vv * 1024 + uu]); };
        auto bil = [&](size_t base) {
            const float a = at(base, u, v) + (at(base, u + 1, v) - at(base, u, v)) * fu;
            const float b = at(base, u, v + 1) + (at(base, u + 1, v + 1) - at(base, u, v + 1)) * fu;
            return (a + (b - a) * fv) / 255.0f;
        };
        ++tested;
        hits += std::fabs(ww(block.data(), x, z) - bil(0xbf97)) < 2e-3f && std::fabs(gs_fn(block.data(), x, z) - bil(0x10bf98)) < 2e-3f;
    }
    Check(hits == tested, "ocean A1: the scalers sample the 1024² maps over the whole 65,536 m world (north-up)");
    Check(ww(block.data(), 49200.0f, 0.0f) == 1.0f && ww(block.data(), 0.0f, -16400.0f) == 1.0f,
          "ocean A1: outside the world -> 1.0 (open sea), as vanilla outside its square");
    unrp();

    // 7b. global heightfield: GetBilinearGlobalHeight(map, pos); map = flag byte + 512 x 512 floats (row = z)
    using HeightFn = float (*)(const void* map, const float* pos);
    auto gh = reinterpret_cast<HeightFn>(At(0x14034bf90));
    std::vector<uint8_t> hf(4 + 512 * 512 * 4);
    hf[0] = 1;
    for (int j = 0; j < 512; ++j)
        for (int i = 0; i < 512; ++i) {
            const float h = 300.0f + i * 1.5f + j * 0.25f;
            memcpy(&hf[4 + (j * 512 + i) * 4], &h, 4);
        }
    std::vector<float> ref_h;
    for (auto [x, z] : pts) {
        const float p[3] = {x, 0, z};
        ref_h.push_back(gh(hf.data(), p));
    }
    c[4] = -16384.0f, c[5] = -16384.0f, c[6] = wm::GlobalScale(v32);
    undo.push_back({&wsites::kGlobalOrigin[0], Repoint(wsites::kGlobalOrigin[0], &c[4])});
    undo.push_back({&wsites::kGlobalOrigin[1], Repoint(wsites::kGlobalOrigin[1], &c[5])});
    rp(wsites::kGlobalScale, 2, &c[6]);
    same = 0;
    for (size_t i = 0; i < pts.size(); ++i) {
        const float p[3] = {pts[i].first, 0, pts[i].second};
        const float h = gh(hf.data(), p);
        same += memcmp(&h, &ref_h[i], 4) == 0;
    }
    Check(same == static_cast<int>(pts.size()) && c[6] == 1.0f / 64, "global height: vanilla values = shipped (bit-identical)");
    wm::Layout eu = a1;
    eu.origin_x = -27648.0f, eu.origin_z = -39936.0f;
    c[4] = eu.origin_x, c[5] = eu.origin_z, c[6] = wm::GlobalScale(eu);
    int exact = 0;
    for (int k = 0; k < 2000; ++k) {
        const int i = rng() % 511, j = rng() % 511;
        const float p[3] = {-27648.0f + i * 128.0f, 0, -39936.0f + j * 128.0f};
        exact += gh(hf.data(), p) == 300.0f + i * 1.5f + j * 0.25f;
    }
    const float out[3] = {-27648.0f - 200.0f, 0, 0};
    Check(exact == 2000 && gh(hf.data(), out) == *reinterpret_cast<const float*>(At(0x1423593e8)),
          "global height Europe: cell (i, j) at origin + 128 m * (i, j); outside -> the shipped fallback");
    unrp();

    // 7c. world edge
    using DieFn = bool (*)(const float* pos);
    using TrumanFn = float (*)(const float* pos);
    auto die = reinterpret_cast<DieFn>(At(0x1402556f0));
    auto truman = reinterpret_cast<TrumanFn>(At(0x140255680));
    std::uniform_real_distribution<float> ep(-40000.0f, 40000.0f);
    std::vector<std::array<float, 3>> eps;
    for (int i = 0; i < 20000; ++i) eps.push_back({ep(rng), 1000.0f, ep(rng)});
    std::vector<std::pair<bool, float>> ref_e;
    for (auto& p : eps) ref_e.push_back({die(p.data()), truman(p.data())});
    c[7] = wm::EdgeKill(v32), c[8] = wm::EdgeWarn(v32);
    rp(wsites::kEdgeKill, 1, &c[7]), rp(wsites::kEdgeWarn, 1, &c[8]);
    same = 0;
    for (size_t i = 0; i < eps.size(); ++i) {
        const float t = truman(eps[i].data());
        same += die(eps[i].data()) == ref_e[i].first && memcmp(&t, &ref_e[i].second, 4) == 0;
    }
    Check(same == static_cast<int>(eps.size()) && c[7] == 32268.0f && c[8] == 30268.0f, "edge: vanilla values = shipped");
    c[7] = wm::EdgeKill(a1), c[8] = wm::EdgeWarn(a1);  // A1 reaches 49152: death past 65036, warning from 63036
    const float in[3] = {65035.0f, 0, -100.0f}, past[3] = {65037.0f, 0, 0}, west[3] = {-50000.0f, 0, 0}, copy[3] = {22500, 0, -10000};
    Check(!die(in) && die(past) && !die(west) && !die(copy) && truman(copy) == 0.0f && truman(in) > 0.0f,
          "edge A1: death past 65036 (49152 + vanilla's 15884), the copy and x -50000 are inside, warning near the edge");
    unrp();

    // 7d. PDA: WorldToUiPosition / UiToWorldPosition on a fake CCommMapUI, re-pointed for a 98,304 m image
    using W2UFn = float* (*)(void* self, float* ui, const float* world);
    using U2WFn = float* (*)(void* self, float* world, const float* ui);
    auto w2u = reinterpret_cast<W2UFn>(At(0x140e25a80));
    auto u2w = reinterpret_cast<U2WFn>(At(0x140df9100));
    alignas(16) static uint8_t ui[0x1000];
    auto set_view = [&](float px, float py, float zoom) {
        memcpy(ui + 0x1e8, &px, 4), memcpy(ui + 0x1ec, &py, 4), memcpy(ui + 0x1f8, &zoom, 4);
    };
    const wm::Pda pv = wm::PdaScale(0), pa = wm::PdaScale(98304);
    Check(pv.world_to_map == 1.0f / 32 && pv.half_world == 16384.0f && pv.inv_half_world == 1.0f / 16384 && pv.max_zoom == 12.0f &&
              memcmp(pv.snaps, wm::kVanillaSnaps, sizeof pv.snaps) == 0,
          "pda: pda_size 0 = vanilla values");
    Check(pa.max_zoom == 36.0f && pa.snaps[0] == 1.0f && std::fabs(pa.snaps[6] - 36.0f) < 1e-3f && pa.snaps[3] > pa.snaps[2],
          "pda 98304: max zoom 36, snaps 1 ... 36 ascending");
    c[9] = pa.world_to_map, c[10] = pa.half_world;
    for (const wsites::Operand& op : wsites::kPdaWorldToMap)
        if (op.va >= 0x140e25a80 && op.va < 0x140e25ad0) undo.push_back({&op, Repoint(op, &c[9])});
    for (const wsites::Operand& op : wsites::kPdaHalfWorld)
        if (op.va >= 0x140df9100 && op.va < 0x140df9160) undo.push_back({&op, Repoint(op, &c[10])});
    Check(undo.size() == 4, "pda: WorldToUiPosition (2) and UiToWorldPosition (2) operands re-pointed");
    int round = 0, scaled = 0;
    for (int k = 0; k < 2000; ++k) {
        set_view(640.0f + vp(rng) / 64, 360.0f + vp(rng) / 64, 1.0f + (rng() % 3500) / 100.0f);
        const float w[3] = {std::uniform_real_distribution<float>(-49152.0f, 49152.0f)(rng), 1000.0f,
                            std::uniform_real_distribution<float>(-49152.0f, 49152.0f)(rng)};
        float u[2], b[2];
        w2u(ui, u, w);
        u2w(ui, b, u);
        round += std::fabs(b[0] - w[0]) < 0.05f && std::fabs(b[1] - w[2]) < 0.05f;
        float zoom;
        memcpy(&zoom, ui + 0x1f8, 4);
        scaled += std::fabs(u[0] - (*reinterpret_cast<float*>(ui + 0x1e8) + zoom * w[0] * 1024.0f / 98304.0f)) < 1e-2f;
    }
    Check(round == 2000 && scaled == 2000, "pda 98304: world -> UI -> world round trip, map = world * 1024 / 98304");
    set_view(640.0f, 360.0f, 1.0f);
    const float edge_w[3] = {49152.0f, 0, 0};
    float edge_u[2];
    w2u(ui, edge_u, edge_w);
    Check(std::fabs(edge_u[0] - (640.0f + 512.0f)) < 1e-3f, "pda 98304: x 49152 lands on the image's edge (map unit 512) at zoom 1");
    // map_ui's goto / status with the re-pointed factor: the pan it computes puts the world point on the screen centre in the game's transform
    int centred = 0;
    for (int k = 0; k < 2000; ++k) {
        const float wx = std::uniform_real_distribution<float>(-49152.0f, 49152.0f)(rng), wz = std::uniform_real_distribution<float>(-49152.0f, 49152.0f)(rng);
        const float zoom = 1.0f + (rng() % 3500) / 100.0f;
        const float panx = wm::PdaPan(640.0f, wx, pa.world_to_map, zoom), panz = wm::PdaPan(360.0f, wz, pa.world_to_map, zoom);
        set_view(panx, panz, zoom);
        const float w[3] = {wx, 1000.0f, wz};
        float u[2];
        w2u(ui, u, w);
        centred += std::fabs(u[0] - 640.0f) < 0.01f && std::fabs(u[1] - 360.0f) < 0.01f &&
                   std::fabs(wm::PdaWorldAt(640.0f, panx, pa.world_to_map, zoom) - wx) < 0.05f &&
                   std::fabs(wm::PdaWorldAt(360.0f, panz, pa.world_to_map, zoom) - wz) < 0.05f;
    }
    Check(centred == 2000, "pda 98304: map_ui's pan centres the world point in the re-pointed WorldToUiPosition, and reads it back");
    Check(wm::PdaPan(640.0f, 3200.0f, 1.0f / 32, 2.0f) == 440.0f && wm::PdaWorldAt(640.0f, 440.0f, 1.0f / 32, 2.0f) == 3200.0f,
          "pda: vanilla's factor gives vanilla's pan");
    unrp();
}

// --- 8. world-uv shaders ------------------------------------------------------------------------------------------------

// The terrain compute shaders' patch origin (world_size_shader.h), on the bundle's compute shaders (python build/ws/shader_extract_cs.py).
void TestComputeShaders(const char* dir) {
    namespace fs = std::filesystem;
    if (!dir || !fs::is_directory(dir)) {
        printf("SKIP compute shader checks: no blob dir (python build/ws/shader_extract_cs.py)\n");
        return;
    }
    ID3D11Device* dev = nullptr;
    const D3D_FEATURE_LEVEL want = D3D_FEATURE_LEVEL_11_0;
    D3D11CreateDevice(nullptr, D3D_DRIVER_TYPE_WARP, nullptr, 0, &want, 1, D3D11_SDK_VERSION, &dev, nullptr, nullptr);
    Check(dev != nullptr, "cs: WARP device");
    auto creates = [&](const std::vector<uint8_t>& b) {
        ID3D11ComputeShader* s = nullptr;
        const bool ok = dev && SUCCEEDED(dev->CreateComputeShader(b.data(), b.size(), nullptr, &s)) && s;
        if (s) s->Release();
        return ok;
    };
    const std::set<std::string> expected = {"cs_volumetricterraincalculatedetail", "cs_volumetricterraincalculatehistogram",
                                            "cs_volumetricterraincalculatemorphtarget", "cs_volumetricterraincalculatetriangles",
                                            "cs_volumetricterrainenumeratetexels"};
    int blobs = 0, checksums = 0, changed = 0;
    for (const auto& e : fs::directory_iterator(dir)) {
        if (e.path().extension() != ".dxbc") continue;
        const std::vector<uint8_t> orig = ReadFile(e.path());
        const std::string name = e.path().stem().string();
        ++blobs;
        checksums += wsh::ChecksumOk(orig.data(), orig.size());
        std::vector<uint8_t> vanilla = orig, eu = orig;
        const int nv = wsh::PatchComputeOrigin(vanilla.data(), vanilla.size(), -16384, -16384);
        const int ne = wsh::PatchComputeOrigin(eu.data(), eu.size(), -27648, -39936);
        Check(vanilla == orig, (name + ": the vanilla origin changes nothing").c_str());
        if (!expected.count(name)) {
            Check(ne == 0 && eu == orig, (name + ": not one of the five, untouched").c_str());
            continue;
        }
        ++changed;
        Check(nv == 1 && ne == 1, (name + ": exactly one patch-origin mad").c_str());
        Check(eu != orig && wsh::ChecksumOk(eu.data(), eu.size()), (name + ": changed, checksum right").c_str());
        Check(creates(orig) && creates(eu), (name + ": original and Europe blobs accepted by CreateComputeShader").c_str());
        std::vector<uint8_t> bad = eu;
        bad[4] ^= 1;
        Check(!creates(bad), (name + ": a wrong checksum is rejected (so acceptance proves ours)").c_str());
        const std::string d0 = Disassemble(orig), de = Disassemble(eu);
        if (!de.empty()) {
            // the lower lane is m_PatchX in all three layouts: .xy, .yz, .yw (the source swizzles are checked by the census in the report)
            const bool lanes = Count(de, "l(-27648.000000, -39936.000000, 0.000000, 0.000000)") +
                                   Count(de, "l(0.000000, -27648.000000, -39936.000000, 0.000000)") +
                                   Count(de, "l(0.000000, -27648.000000, 0.000000, -39936.000000)") ==
                               1;
            Check(lanes && Count(de, "-16384.000000") == 0 && Count(d0, "-16384.000000") == 2 && Count(de, "512.000000") == Count(d0, "512.000000"),
                  (name + ": disassembly shows the Europe origin, x in the lower lane, nothing else moved").c_str());
        }
    }
    Check(blobs == 65, "cs: all 65 compute shaders of the bundle looked at");
    Check(checksums == blobs, "cs: our checksum reproduces every stored one");
    Check(changed == 5, "cs: all five found");
    if (dev) dev->Release();
}

void TestUvShaders(const char* dir) {
    namespace fs = std::filesystem;
    if (!dir || !fs::is_directory(dir)) {
        printf("SKIP world-uv shader checks: no blob dir (python build/ws/shader_extract_uv.py)\n");
        return;
    }
    ID3D11Device* dev = nullptr;
    const D3D_FEATURE_LEVEL want = D3D_FEATURE_LEVEL_11_0;
    D3D11CreateDevice(nullptr, D3D_DRIVER_TYPE_WARP, nullptr, 0, &want, 1, D3D11_SDK_VERSION, &dev, nullptr, nullptr);
    Check(dev != nullptr, "uv: WARP device");
    auto creates = [&](const std::string& name, const std::vector<uint8_t>& b) {
        if (!dev) return false;
        HRESULT hr = E_FAIL;
        if (name.rfind("vs_", 0) == 0) {
            ID3D11VertexShader* s = nullptr;
            hr = dev->CreateVertexShader(b.data(), b.size(), nullptr, &s);
            if (s) s->Release();
        } else if (name.rfind("ps_", 0) == 0) {
            ID3D11PixelShader* s = nullptr;
            hr = dev->CreatePixelShader(b.data(), b.size(), nullptr, &s);
            if (s) s->Release();
        } else {
            ID3D11DomainShader* s = nullptr;
            hr = dev->CreateDomainShader(b.data(), b.size(), nullptr, &s);
            if (s) s->Release();
        }
        return SUCCEEDED(hr);
    };
    int blobs = 0, identical = 0, fam[3] = {}, instr = 0, add_mul = 0, skipped = 0, created = 0, patched = 0, eu_ok = 0;
    std::vector<std::string> horizon_vs;
    for (const auto& e : fs::directory_iterator(dir)) {
        if (e.path().extension() != ".dxbc") continue;
        const std::vector<uint8_t> orig = ReadFile(e.path());
        const std::string name = e.path().stem().string();
        ++blobs;
        std::vector<uint8_t> v = orig;
        const auto rv = wsh::RemapWorldUv(v.data(), v.size(), 32768, -16384, -16384);
        identical += v == orig;
        std::vector<uint8_t> a1 = orig, eu = orig;
        const auto ra = wsh::RemapWorldUv(a1.data(), a1.size(), 65536, -16384, -16384);
        const auto re = wsh::RemapWorldUv(eu.data(), eu.size(), 65536, -27648, -39936);
        skipped += ra.skipped;
        if (!ra.mad && !ra.add_mul) continue;
        ++patched;
        Check(rv.mad == ra.mad && rv.add_mul == ra.add_mul, (name + ": vanilla parameters find the same instructions").c_str());
        const unsigned f = wsh::FamilyOf(orig.data(), orig.size());
        ++fam[f == wsh::kTileMask ? 0 : f == wsh::kWater ? 1 : 2];
        if (f == wsh::kHorizon && name.rfind("vs_", 0) == 0 && !wsh::Contains(orig.data(), orig.size(), "HorizonMap"))
            horizon_vs.push_back(name);
        instr += ra.mad, add_mul += ra.add_mul;
        const bool ok = wsh::ChecksumOk(a1.data(), a1.size()) && wsh::ChecksumOk(eu.data(), eu.size()) && creates(name, a1) &&
                        creates(name, eu);
        created += ok;
        Check(ok, (name + ": A1 and Europe blobs keep a valid checksum and are created on WARP").c_str());
        eu_ok += re.mad == ra.mad && re.add_mul == ra.add_mul;
        if (name == "ps_deferred_clusteredlighting" || name == "vs_box" || name == "ds_nvwaterhighend" ||
            name == "vs_volumetricterrainblend") {
            const std::string d0 = Disassemble(orig), da = Disassemble(a1), de = Disassemble(eu);
            if (!da.empty()) {
                const bool box = name == "vs_box";
                const bool show = Count(da, "0.000031") == 0 && Count(da, "0.000015") >= 2 &&
                                  (box ? Count(da, "16384.000000") == 2 && Count(de, "27648.000000") == 1 &&
                                             Count(de, "39936.000000") == 1
                                       : Count(da, "0.250000") >= 2 && Count(de, "0.421875") >= 1 && Count(de, "0.609375") >= 1);
                Check(show, (name + ": disassembly shows 1/65536 and the origin offsets").c_str());
            }
        }
    }
    if (dev) dev->Release();
    std::sort(horizon_vs.begin(), horizon_vs.end());
    std::string hv;
    for (const auto& s : horizon_vs) hv += " " + s;
    printf("world-uv shaders: %d blobs, %d unchanged at 32768/-16384, %d patched (tile mask %d, water %d, horizon %d; %d mad + %d "
           "add/mul, %d skipped), created %d, Europe same sites %d; horizon VS without a HorizonMap:%s\n",
           blobs, identical, patched, fam[0], fam[1], fam[2], instr, add_mul, skipped, created, eu_ok, hv.c_str());
    Check(blobs == 1455 && identical == blobs, "uv: vanilla parameters rewrite nothing in all 1,455 VS / PS / DS");
    Check(fam[0] == 16 && fam[1] == 5 && fam[2] == 134 && add_mul == 1 && skipped == 0, "uv: exactly the census (16 / 5 / 134)");
    Check(horizon_vs == std::vector<std::string>{"vs_box", "vs_general", "vs_generaljc3", "vs_generalmaskedjc3", "vs_materialtune",
                                                 "vs_meshparticle", "vs_terrainscroller"},
          "uv: the 7 VS that hand a horizon uv to their pixel shader");
    Check(created == patched && eu_ok == patched, "uv: every patched blob created on WARP (A1 and Europe)");
}

// --- 9. follow-ups --------------------------------------------------------------------------------------------------------

void TestPorts() {
    int bad = 0;
    for (int id = 0; id < 4096; ++id)
        bad += wm::TileX(id, 64) != (id & 63) || wm::TileZ(id, 64) != (id >> 6) || wm::TileId(id & 63, id >> 6, 64) != id;
    Check(bad == 0, "tiles: n = 64 is vanilla's id & 63, id >> 6, z * 64 + x");
    bad = 0;
    for (int id = 0; id < 128 * 128; ++id) bad += wm::TileId(wm::TileX(id, 128), wm::TileZ(id, 128), 128) != id;
    Check(bad == 0 && wm::TileX(12 * 128 + 75, 128) == 75 && wm::TileZ(12 * 128 + 75, 128) == 12, "tiles: n = 128 round trip, the copy's 75_12");
    Check(wm::TileId(64, 0, 64) == -1 && wm::TileId(0, 64, 64) == -1 && wm::TileId(-1, 0, 128) == -1 && wm::TileId(127, 127, 128) == 16383 &&
              wm::TileId(128, 0, 128) == -1,
          "tiles: outside the grid -> -1");
    // the coords overlay's patch names: the old formula at vanilla's square, per-axis origin elsewhere
    auto old_index = [](float world, int lod) {
        const int n = 64 >> (lod - 9);
        const int i = static_cast<int>(std::floor((world + 16384.0f) / (512.0f * static_cast<float>(1 << (lod - 9)))));
        return i < 0 ? 0 : (i >= n ? n - 1 : i);
    };
    std::mt19937 rng(9);
    std::uniform_real_distribution<float> pos(-20000.0f, 20000.0f);
    bad = 0;
    for (int k = 0; k < 100000; ++k) {
        const float v = pos(rng);
        for (int lod : {9, 10, 11, 12}) bad += wm::PatchIndex(v, lod, -16384.0f, 32768) != old_index(v, lod);
    }
    Check(bad == 0, "coords: PatchIndex at 32768 / -16384 == the old overlay formula");
    Check(wm::PatchIndex(22944.0f, 9, -16384.0f, 65536) == 76 && wm::PatchIndex(-11360.0f, 9, -16384.0f, 65536) == 9 &&
              wm::PatchIndex(22944.0f, 12, -16384.0f, 65536) == 9 && wm::PatchIndex(-11360.0f, 12, -16384.0f, 65536) == 1,
          "coords A1: the copy is LOD 9 76_09, LOD 12 09_01 (not 63_09 / 07_01)");
    Check(wm::PatchIndex(60000.0f, 9, -16384.0f, 65536) == 127 && wm::PatchIndex(-20000.0f, 9, -16384.0f, 65536) == 0,
          "coords A1: clamped to the world");
    Check(wm::PatchIndex(0.0f, 9, -27648.0f, 65536) == 54 && wm::PatchIndex(0.0f, 9, -39936.0f, 65536) == 78 &&
              wm::PatchIndex(37887.0f, 12, -27648.0f, 65536) == 15,
          "coords Europe: each axis from its own origin");
}

// missing_patches: the streamer call of StreamPatchLoadResource, the file check and the load are stubs; the game's name, branch and PatchFailed are real.
struct PatchRun {
    std::string streamer_name;   // what the game asked StreamerLoadResource for
    int streamer_calls = 0;
    int streamer_result = 0;
    int load_calls = 0;
    int load_result = 0;
    int file_result = 0;
    uint64_t file_size = 1000;
    std::string checked;         // the name given to the file check
} g_pr;

int StubStreamerLoad(void*, const void* request, unsigned, int* id) {
    ++g_pr.streamer_calls;
    g_pr.streamer_name = *static_cast<const char* const*>(request);  // SStreamerRequest +0: the name
    if (id) *id = 77;
    return g_pr.streamer_result;
}
int StubLoad(void*, void*) {
    ++g_pr.load_calls;
    return g_pr.load_result;
}
int StubFileSize(const char* name, uint64_t* size) {
    g_pr.checked = name;
    *size = g_pr.file_size;
    return g_pr.file_result;
}
wp::Game g_pg;
int PatchHook(void* header, void* system) {
    bool missing = false;
    return wp::LoadOrMissing(g_pg, header, system, nullptr, &missing);
}

void TestMissingPatches() {
    // terrain_probe swaps this slot: it must hold Draw (mapped image: relocated if the exe could not load at its base)
    const uint64_t slot = *reinterpret_cast<uint64_t*>(At(jc3mod::features::terrain_probe::kDrawSlotVa));
    Check(slot == jc3mod::features::terrain_probe::kDrawVa || slot == reinterpret_cast<uint64_t>(At(jc3mod::features::terrain_probe::kDrawVa)),
          "terrain_probe: the vftable slot holds CRenderBlockTerrainPatch::Draw");
    uint8_t* tramp = AllocNear(4096);
    Check(tramp != nullptr, "patches: trampoline page near the image");
    if (!tramp) return;
    Check(strcmp(reinterpret_cast<const char*>(At(wsites::kPatchNameFormatVa)), "%s/patch_%02d_%02d_%02d.streampatch") == 0, "patches: the name format");
    Check(wm::RipTarget(wsites::kPatchLoadCallVa, At(wsites::kPatchLoadCallVa), 5) == wsites::kPatchLoadVa, "patches: StreamPatch calls StreamPatchLoadResource");
    Check(wm::RipTarget(0x141eba824, At(0x141eba824), 5) == wsites::kPatchFailedVa, "patches: its failure branch calls PatchFailed");
    Check(wm::RipTarget(wsites::kPatchLoadStreamerCallVa, At(wsites::kPatchLoadStreamerCallVa), 5) == 0x141190d90, "patches: StreamPatchLoadResource -> StreamerLoadResource");
    // the trace: m_FailedQueue[len] = this + (len + 0x180) << 8, no bound, directly before m_CpuFragmentRequestQueue (+0x20000), whose
    // m_MaxNumRequests (+0x20014) UpdateCpuFragmentRequestQueue divides by
    const uint8_t add_rcx[] = {0x48, 0x81, 0xC1, 0x80, 0x01, 0x00, 0x00}, shl_rcx[] = {0x48, 0xC1, 0xE1, 0x08}, div_cap[] = {0xF7, 0xB3, 0x14, 0x00, 0x02, 0x00};
    Check(memcmp(At(0x141185965), add_rcx, 7) == 0 && memcmp(At(0x14118596c), shl_rcx, 4) == 0 && memcmp(At(0x14118a12f), div_cap, 6) == 0,
          "patches: the failed queue's store and the crash site's div are as traced");

    Check(RedirectInImage(wsites::kPatchLoadStreamerCallVa, reinterpret_cast<void*>(&StubStreamerLoad), &tramp), "patches: stub StreamerLoadResource in the image");
    alignas(16) static uint8_t header[0x40], system[0x700], ctx[0x40], data[0x1000], alloc[0x100];
    int stats[8] = {};
    const char* path = "terrain/jc3/patches";
    auto set16 = [](size_t off, int v) { *reinterpret_cast<int16_t*>(header + off) = static_cast<int16_t>(v); };
    *reinterpret_cast<const char**>(system + wp::kSystemPath) = path;
    *reinterpret_cast<int**>(system + 0x638) = stats;

    // 9a. the name: the game's own StreamPatchLoadResource vs FileName
    g_pg.format = reinterpret_cast<const char*>(At(wsites::kPatchNameFormatVa));
    g_pg.load = &StubLoad;
    g_pg.file_size = &StubFileSize;
    using LoadFn = int (*)(void*, void*);
    auto game_load = reinterpret_cast<LoadFn>(At(wsites::kPatchLoadVa));
    std::mt19937 rng(21);
    int same = 0, tested = 0;
    for (int i = 0; i < 5000; ++i) {
        const int lod = 9 + rng() % 4, x = rng() % 256, z = rng() % 256;
        set16(wp::kHeaderX, x), set16(wp::kHeaderZ, z), header[wp::kHeaderLod] = static_cast<uint8_t>(lod);
        g_pr = {};
        g_pr.streamer_result = rng() % 2 ? 0 : 3;
        const int r = game_load(header, system);
        char name[wp::kNameBytes];
        ++tested;
        same += wp::FileName(g_pg, header, system, name, sizeof name) && g_pr.streamer_calls == 1 && g_pr.streamer_name == name && r == g_pr.streamer_result &&
                *reinterpret_cast<int*>(header + 8) == 77;
    }
    Check(same == tested, "patches: FileName == the name the game's StreamPatchLoadResource requests (5000 random patches)");
    char sample[wp::kNameBytes];
    set16(wp::kHeaderX, 112), set16(wp::kHeaderZ, 30), header[wp::kHeaderLod] = 9;
    Check(wp::FileName(g_pg, header, system, sample, sizeof sample) && !strcmp(sample, "terrain/jc3/patches/patch_09_112_30.streampatch"),
          "patches: three-digit index as in the crash log");
    Check(!wp::FileName(g_pg, header, system, sample, 8), "patches: a name that does not fit is refused");

    // 9b. the game's real StreamPatch and PatchFailed with the short-cut on the load call
    Check(RedirectInImage(wsites::kPatchLoadCallVa, reinterpret_cast<void*>(&PatchHook), &tramp), "patches: short-cut on StreamPatch's call");
    *reinterpret_cast<uint8_t**>(ctx + 0x18) = header;
    *reinterpret_cast<uint8_t**>(ctx + 0x30) = system;
    *reinterpret_cast<uint8_t**>(ctx + 0x38) = data;
    using StreamPatchFn = void (*)(void*, void*);
    auto stream_patch = reinterpret_cast<StreamPatchFn>(At(wsites::kStreamPatchVa));
    auto flags = [&]() -> uint16_t& { return *reinterpret_cast<uint16_t*>(header + 0x14); };
    auto reset = [&](int file_result, uint64_t size, int load_result) {
        flags() = 0x24;     // wants loading (4), inside the world (0x20)
        header[0x19] = 0;   // nothing requested yet
        memset(stats, 0, sizeof stats);
        g_pr = {};
        g_pr.file_result = file_result, g_pr.file_size = size, g_pr.load_result = load_result;
    };
    reset(2, 0, 0);
    stream_patch(ctx, alloc);
    Check(flags() == 0x30 && header[0x19] == 0 && g_pr.load_calls == 0 && g_pr.streamer_calls == 0 && stats[0xc / 4] == 1 && stats[0x14 / 4] == 1 &&
              g_pr.checked == "terrain/jc3/patches/patch_09_112_30.streamp" "atch",
          "patches: missing file -> PatchFailed: header done (0x10), no load, no streamer request");
    reset(0, 0, 0);
    stream_patch(ctx, alloc);
    Check(flags() == 0x30 && g_pr.load_calls == 0 && g_pr.streamer_calls == 0, "patches: a zero-size file counts as missing");
    reset(0, 1000, 0);
    stream_patch(ctx, alloc);
    Check(flags() == 0x24 && header[0x19] == 1 && g_pr.load_calls == 1 && stats[0x18 / 4] == 1 && stats[0xc / 4] == 0, "patches: present file -> vanilla: queued, state 1");
    reset(0, 1000, 3);
    stream_patch(ctx, alloc);
    Check(flags() == 0x24 && header[0x19] == 0 && g_pr.load_calls == 1 && stats[0x18 / 4] == 0 && stats[0xc / 4] == 0, "patches: streamer queue full (3) -> try again later, as vanilla");
    int done = 0;
    for (int i = 0; i < 1000; ++i) {
        reset(2, 0, 0);
        set16(wp::kHeaderX, 64 + i % 64), set16(wp::kHeaderZ, i % 128);
        stream_patch(ctx, alloc);
        done += flags() == 0x30 && g_pr.streamer_calls == 0;
    }
    Check(done == 1000, "patches: a burst of 1000 missing patches makes no streamer request at all (the > 128 failures in one update cannot happen)");
    wm::Layout l;
    Check(!l.missing_patches, "patches: the key defaults off");
}

}  // namespace

LONG WINAPI OnFault(EXCEPTION_POINTERS* e) {
    const auto a = reinterpret_cast<uintptr_t>(e->ExceptionRecord->ExceptionAddress), b = reinterpret_cast<uintptr_t>(g_base);
    printf("FAULT %08lx at %p (exe VA 0x%llx), access %p\n", e->ExceptionRecord->ExceptionCode, e->ExceptionRecord->ExceptionAddress,
           static_cast<unsigned long long>(a - b + 0x140000000),
           reinterpret_cast<void*>(e->ExceptionRecord->NumberParameters > 1 ? e->ExceptionRecord->ExceptionInformation[1] : 0));
    return EXCEPTION_CONTINUE_SEARCH;
}

int main(int argc, char** argv) {
    setvbuf(stdout, nullptr, _IONBF, 0);  // a crash in mapped game code must not swallow the output so far
    AddVectoredExceptionHandler(1, OnFault);
    if (argc < 2) {
        fprintf(stderr, "usage: %s <JustCause3.exe>\n", argv[0]);
        return 2;
    }
    HMODULE exe = LoadLibraryExA(argv[1], nullptr, DONT_RESOLVE_DLL_REFERENCES);
    if (!exe) {
        fprintf(stderr, "LoadLibraryEx(%s) failed: %lu\n", argv[1], GetLastError());
        return 2;
    }
    g_base = reinterpret_cast<uint8_t*>(exe);
    auto nt = reinterpret_cast<IMAGE_NT_HEADERS*>(g_base + reinterpret_cast<IMAGE_DOS_HEADER*>(g_base)->e_lfanew);
    if (nt->FileHeader.TimeDateStamp != kExeTimestamp) {
        fprintf(stderr, "unexpected exe build (timestamp %lu)\n", nt->FileHeader.TimeDateStamp);
        return 2;
    }
    // Fake CLandscapeManager -> SPatchSystem (kLmPatchSystem) -> SPatchSystemWorldCtx (+0xba20), in the image's CLandscapeManager* slot.
    *reinterpret_cast<void**>(g_lm + wm::kLmPatchSystem) = g_ps;
    *reinterpret_cast<void**>(At(wm::kLandscapeManager)) = g_lm;

    TestVanillaEquivalence();
    TestBigTable();
    TestSites();
    TestLayout();
    TestShaders(argc > 2 ? argv[2] : nullptr);
    printf("-- navmesh\n");
    TestNav();
    printf("-- operands\n");
    TestOperands();
    // part 8's blobs: argv[3], else shaders_uv next to the hull-shader dir (the ctest line passes the hull dir only)
    std::string uv_dir = argc > 3 ? argv[3] : argc > 2 ? (std::filesystem::path(argv[2]).parent_path() / "shaders_uv").string() : "";
    TestUvShaders(uv_dir.empty() ? nullptr : uv_dir.c_str());
    std::string cs_dir = argc > 2 ? (std::filesystem::path(argv[2]).parent_path() / "shaders_cs").string() : std::string();
    printf("-- compute shaders\n");
    TestComputeShaders(cs_dir.empty() ? nullptr : cs_dir.c_str());
    printf("-- ports + missing patches\n");
    TestPorts();
    TestMissingPatches();
    printf("%s: %d / %d checks passed\n", g_fail ? "FAILED" : "PASS", g_checks - g_fail, g_checks);
    return g_fail ? 1 : 0;
}
