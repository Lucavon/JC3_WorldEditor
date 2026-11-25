// Offline check of `navreload` (features/nav_probe_math.h; crash N1 2026-11-07, build/reports/rl-n1-navcrash.md).
//
// The selection pass is world_size_nav::Select at n = 64, which ws_test runs next to the game's own
// CNavMeshStreamer::UpdateTileSelection on 30,000 streamer states (identical state and calls). Around it a model of the streamer's IO
// side, read from the retail code (ghidra-projects/out/lcr_queue.c, n1_a.c): BeginQueueLoad pops the highest queued tile, a missing
// file is dropped at once, a read completes L passes later, CreateResource appends the slot then clears the read fields and calls
// BeginQueueLoad again; a cancelled read completes without a slot. Every slot carries the tile of its instance (+8), so a file read in
// while an instance of the same tile is still loaded (the crash's precondition: two instances, one streaming section) is counted.
//   1. N1 as the dump has it (camera -11265.4 / 4657.8, centre 10_41, 8 tiles, 10_40 in slot 6): the old navreload (retag the slot,
//      force the pass) loads 10_40 a second time; the new step never does, and 10_40 comes back.
//   2. every order of the other 7 slots and read latencies 0-4: old vs new.
//   3. random states near tile borders (any camera, any centre within hysteresis, any loaded set, several tiles, latencies): new never.
//   4. Step's rules: busy -> nothing, skip, back, not back, Pending, Push.
#include <algorithm>
#include <cfloat>
#include <cstdio>
#include <cstring>
#include <random>
#include <vector>

#include "features/nav_probe_math.h"

namespace wn = jc3mod::world_size_nav;
namespace wm = jc3mod::world_size_math;
namespace npm = jc3mod::nav_probe_math;

namespace {

int g_fail = 0;
void Check(bool ok, const char* what) {
    if (!ok) ++g_fail;
    printf("%s %s\n", ok ? "  ok  " : "  FAIL", what);
}

int Id(int x, int z) { return z * 64 + x; }

// --- the streamer and its IO side ----------------------------------------------------------------------------------------------

struct Sim {
    uint8_t s[0x718];  // first: new aligns it (every field read here is 4 or 8 bytes)
    uint8_t cam[0x200];
    uint8_t cam_owner[0x600];
    const uint8_t* cam_root = nullptr;
    std::vector<bool> exists = std::vector<bool>(4096, true);
    int latency = 0, left = 0;  // passes a read takes / passes the one in flight still needs
    bool cancelled = false;
    int doubles = 0, reads = 0, request_ids = 0;
    std::vector<int> destroyed;  // instance tile of every destroyed slot
    int crash_slot = -1;         // slot of the first instance destroyed while a second one of its tile was loaded (where N1 faulted)
    std::vector<int> asked;      // every tile BeginQueueLoad asks the file system for (jc3mod.log's file_log lines)
};
Sim* g_sim = nullptr;

uint8_t* Slot(uint8_t* s, int j) { return s + wn::kTiles + static_cast<size_t>(j) * wn::kTileSize; }
int& TileOf(uint8_t* s, int j) { return *reinterpret_cast<int*>(Slot(s, j) + wn::kTileIndex); }
int& InstanceOf(uint8_t* s, int j) { return *reinterpret_cast<int*>(Slot(s, j) + 8); }  // STile::m_Mesh.instance, here: its tile

float BoxDistSq(const wn::AaBox* b, const wn::Vec3* p) {
    auto d = [](float lo, float hi, float v) { return v < lo ? lo - v : v > hi ? v - hi : 0.0f; };
    const float dx = d(b->min.x, b->max.x, p->x), dy = d(b->min.y, b->max.y, p->y), dz = d(b->min.z, b->max.z, p->z);
    return dx * dx + dy * dy + dz * dz;
}
void Destroy(void*, void* tile) {
    uint8_t* s = g_sim->s;
    const int j = static_cast<int>((static_cast<uint8_t*>(tile) - Slot(s, 0)) / wn::kTileSize), inst = InstanceOf(s, j);
    g_sim->destroyed.push_back(inst);
    for (int k = 0; k < wn::At<int>(s, wn::kLoadedCount); ++k)
        if (k != j && InstanceOf(s, k) == inst && g_sim->crash_slot < 0) g_sim->crash_slot = j;
    memset(tile, 0, 0x38);  // DestroyMesh clears the mesh pointers, the tile index stays
    InstanceOf(s, j) = -1;
}
void Swap(void* a, void* b) {
    uint8_t t[wn::kTileSize];
    memcpy(t, a, sizeof t), memcpy(a, b, sizeof t), memcpy(b, t, sizeof t);
}
void Cancel(int) { g_sim->cancelled = true; }
void BeginQueueLoad(void* sv) {  // 0x140671670
    uint8_t* s = static_cast<uint8_t*>(sv);
    while (wn::At<int>(s, wn::kRequest) == 0 && wn::At<int>(s, wn::kQueuedCount) != 0) {
        const int tile = reinterpret_cast<int*>(s + wn::kQueued)[--wn::At<int>(s, wn::kQueuedCount)];
        wn::At<int>(s, wn::kLoading) = tile;
        g_sim->asked.push_back(tile);
        if (!g_sim->exists[tile]) {  // StreamerFileSize fails: drop it, next one
            wn::At<int>(s, wn::kLoading) = -1;
            continue;
        }
        wn::At<int>(s, wn::kRequest) = ++g_sim->request_ids;
        g_sim->left = g_sim->latency, g_sim->cancelled = false;
        ++g_sim->reads;
    }
}
// After a pass: the read in flight completes once its latency is used up (CreateResource / the cancel event).
void Io(Sim& m) {
    uint8_t* s = m.s;
    if (wn::At<int>(s, wn::kRequest) == 0 || m.left-- > 0) return;
    const int tile = wn::At<int>(s, wn::kLoading);
    if (!m.cancelled) {
        const int n = wn::At<int>(s, wn::kLoadedCount);
        for (int j = 0; j < n; ++j) m.doubles += InstanceOf(s, j) == tile;
        TileOf(s, n) = tile, InstanceOf(s, n) = tile;
        ++wn::At<int>(s, wn::kLoadedCount);
    }
    wn::At<int>(s, wn::kLoading) = -1, wn::At<int>(s, wn::kRequest) = 0, wn::At<bool>(s, wn::kCanceling) = false;
    BeginQueueLoad(s);
}

wn::Game GameOf(Sim& m) {
    wn::Game g;
    g.box_dist_sq = &BoxDistSq, g.destroy_mesh = &Destroy, g.swap_tiles = &Swap, g.cancel = &Cancel, g.begin_queue_load = &BeginQueueLoad;
    *reinterpret_cast<uint8_t**>(m.cam_owner + 0x5c0) = m.cam;
    m.cam_root = m.cam_owner;
    g.camera_root = &m.cam_root;
    g.hysteresis = 16.0f;  // 0x142d606cc (read from the dump's .data: 0x41800000)
    return g;
}

void Setup(Sim& m, float x, float z, int prev_center, const std::vector<int>& loaded, int latency) {
    memset(m.s, 0, sizeof m.s);
    *reinterpret_cast<void**>(m.s + wn::kWorld) = reinterpret_cast<void*>(0x1234);
    const float p[3] = {x, 1091.1f, z};
    memcpy(m.cam + 0x104, p, 12);
    wn::At<int>(m.s, wn::kPrevCenter) = prev_center, wn::At<int>(m.s, wn::kLoading) = -1;
    for (size_t j = 0; j < loaded.size(); ++j) TileOf(m.s, static_cast<int>(j)) = loaded[j], InstanceOf(m.s, static_cast<int>(j)) = loaded[j];
    wn::At<int>(m.s, wn::kLoadedCount) = static_cast<int>(loaded.size());
    m.latency = latency, m.left = 0, m.cancelled = false, m.doubles = 0, m.reads = 0, m.destroyed.clear(), m.crash_slot = -1, m.asked.clear();
}

const wm::NavGrid kG64;

// The old navreload (removed 2026-11-07): when the streamer is idle, the slot's tile index becomes 0x7ffffff0 and the pass is forced.
int RunOld(Sim& m, const wn::Game& g, int tile, int passes) {
    const int j = npm::FindTile(m.s, tile);
    TileOf(m.s, j) = 0x7ffffff0, wn::At<bool>(m.s, wn::kForce) = true;
    for (int k = 0; k < passes; ++k) wn::Select(m.s, g, kG64), Io(m);
    return m.doubles;
}
// The new one: the step before every pass (DoWorkHook), until nothing is pending.
int RunNew(Sim& m, const wn::Game& g, npm::Reload* r, int passes, std::vector<npm::Event>* events = nullptr) {
    for (int k = 0; k < passes; ++k) {
        const npm::Result res = npm::Step(m.s, g, r);
        if (events && res.event != npm::Event::kNone) events->push_back(res.event);
        wn::Select(m.s, g, kG64), Io(m);
    }
    return m.doubles;
}

// The island run of 2026-11-07 06:15 (jc3mod_round1.log): the tiles read ok / FAILED, the 8 loaded, 10_40 in slot 6.
void IslandFiles(Sim& m) {
    std::fill(m.exists.begin(), m.exists.end(), false);
    for (int x = 9; x <= 13; ++x)
        for (int z = 40; z <= 42; ++z) m.exists[Id(x, z)] = true;
    m.exists[Id(9, 42)] = false;
}
constexpr float kCamX = -11265.400390625f, kCamZ = 4657.7998046875f;  // UpdateTileSelection's locals in the dump's AI-thread stack

// The session's tiles up to the crash, replayed: start round 12_40 (06:10:06: 13_41 ... 11_40 read, 13_39 ... 11_39 missing), teleport
// to (-10995, 4791) at 06:10:14 (11_42 ... 9_40 read, 9_42 missing, 13_x / 12_x unloaded); later teleports stay inside centre 10_41's
// hysteresis (no tile read in the log until the navreload). Latencies of both phases as given.
std::vector<int> History(Sim& m, const wn::Game& g, int l1, int l2) {
    IslandFiles(m);
    for (int x = 11; x <= 13; ++x) m.exists[Id(x, 39)] = false;
    Setup(m, -16384.0f + 512.0f * 12 + 256.0f, -16384.0f + 512.0f * 40 + 256.0f, -1, {}, l1);
    for (int k = 0; k < 60; ++k) wn::Select(m.s, g, kG64), Io(m);
    const float p[3] = {-10995.0f, 1028.6f, 4791.0f};
    memcpy(m.cam + 0x104, p, 12);
    m.latency = l2;
    for (int k = 0; k < 60; ++k) wn::Select(m.s, g, kG64), Io(m);
    std::vector<int> order;
    for (int j = 0; j < wn::At<int>(m.s, wn::kLoadedCount); ++j) order.push_back(TileOf(m.s, j));
    IslandFiles(m);
    return wn::At<int>(m.s, wn::kPrevCenter) == Id(10, 41) && npm::Quiet(m.s) ? order : std::vector<int>{};
}

void TestN1(Sim& m, const wn::Game& g, std::vector<int>* n1_loaded) {
    printf("1. N1 as in the log and the dump\n");
    int slot6 = 0;
    for (int l1 = 0; l1 <= 4; ++l1)
        for (int l2 = 0; l2 <= 4; ++l2) {
            const std::vector<int> o = History(m, g, l1, l2);
            slot6 += o.size() == 8 && o[6] == Id(10, 40);
        }
    *n1_loaded = History(m, g, 1, 1);
    Check(slot6 == 25, "the session replayed (25 latency pairs): centre 10_41, 8 tiles, 10_40 in slot 6 as the log's navreload line says");
    Check(wn::TileForPos(kG64, kCamX, kCamZ) == Id(9, 41), "the dump's camera is in tile 9_41 (1.4 m west of the 9 / 10 line)");
    wn::Vec3 cam{kCamX, 1091.1f, kCamZ};
    Check(wn::TileDistSq(g, kG64, Id(10, 41), cam) < 16.0f * 16.0f, "within the 16 m hysteresis of centre 10_41: no pass of its own");
    Setup(m, kCamX, kCamZ, Id(10, 41), *n1_loaded, 2);
    wn::Select(m.s, g, kG64), Io(m);
    Check(m.reads == 0 && m.destroyed.empty() && wn::At<int>(m.s, wn::kPrevCenter) == Id(10, 41), "unforced: the engine keeps centre 10_41");
    // latency 1 = the log's timing: the retag's pass requested 10_40 (06:15:37.619), CreateResource's tail asked for 9_42, 8_42, 8_41
    // and 8_40 (37.677: the queue of the pass after it), the crash came at the pass after that, destroying slot 1 (dump: STile* on the stack)
    for (int latency = 0; latency <= 4; ++latency) {
        Setup(m, kCamX, kCamZ, Id(10, 41), *n1_loaded, latency);
        const int old_doubles = RunOld(m, g, Id(10, 40), 40);
        if (latency == 1)
            Check(old_doubles == 1 && m.crash_slot == 1 &&
                      std::vector<int>(m.asked.begin(), m.asked.begin() + std::min<size_t>(m.asked.size(), 8)) ==
                          std::vector<int>{Id(9, 42), Id(8, 42), Id(8, 41), Id(10, 40), Id(9, 42), Id(8, 42), Id(8, 41), Id(8, 40)},
                  "old navreload, log timing: the file requests of the log (9_42 8_42 8_41 10_40, then 9_42 8_42 8_41 8_40), 10_40 read in "
                  "while loaded, its old instance destroyed from slot 1 (as in the dump)");
        Setup(m, kCamX, kCamZ, Id(10, 41), *n1_loaded, latency);
        npm::Reload r;
        npm::Push(&r, Id(10, 40));
        std::vector<npm::Event> ev;
        const int new_doubles = RunNew(m, g, &r, 40, &ev);
        const bool back = npm::FindTile(m.s, Id(10, 40)) >= 0 && npm::Pending(r) == 0 && ev.size() == 2 &&
                          ev[0] == npm::Event::kUnloaded && ev[1] == npm::Event::kBack;
        char line[200];
        snprintf(line, sizeof line, "read latency %d passes: old navreload loads 10_40 twice: %s; new: %d doubles, 10_40 back: %s", latency,
                 old_doubles ? "yes" : "no", new_doubles, back ? "yes" : "no");
        Check(new_doubles == 0 && back && (latency > 1 || old_doubles > 0), line);
        if (latency == 2) Check(m.destroyed.front() == Id(10, 40), "new: 10_40's old instance is the first thing destroyed");
    }
}

void TestOrders(Sim& m, const wn::Game& g) {
    printf("2. every order of the other 7 slots (10_40 in slot 6), latencies 0-4\n");
    std::vector<int> others = {Id(11, 41), Id(11, 40), Id(11, 42), Id(10, 42), Id(10, 41), Id(9, 41), Id(9, 40)};
    std::sort(others.begin(), others.end());
    int runs = 0, old_bad = 0, new_bad = 0, new_not_back = 0, log_timing = 0, log_timing_bad = 0, log_timing_slot1 = 0;
    do {
        std::vector<int> loaded(others.begin(), others.begin() + 6);
        loaded.push_back(Id(10, 40)), loaded.push_back(others[6]);
        for (int latency = 0; latency <= 4; ++latency) {
            Setup(m, kCamX, kCamZ, Id(10, 41), loaded, latency);
            const bool bad = RunOld(m, g, Id(10, 40), 40) > 0;
            old_bad += bad;
            if (latency == 1) ++log_timing, log_timing_bad += bad, log_timing_slot1 += bad && m.crash_slot == 1;
            Setup(m, kCamX, kCamZ, Id(10, 41), loaded, latency);
            npm::Reload r;
            npm::Push(&r, Id(10, 40));
            new_bad += RunNew(m, g, &r, 40) > 0;
            new_not_back += npm::FindTile(m.s, Id(10, 40)) < 0 || npm::Pending(r) != 0;
            ++runs;
        }
    } while (std::next_permutation(others.begin(), others.end()));
    printf("  %d runs: old navreload loaded 10_40 twice in %d, new in %d (not back: %d); at the log's timing %d of %d orders, %d of them "
           "destroying from slot 1 as in the dump\n",
           runs, old_bad, new_bad, new_not_back, log_timing_bad, log_timing, log_timing_slot1);
    Check(old_bad > 0 && log_timing_slot1 > 0, "control: the old navreload loads 10_40 twice, also exactly as the dump shows it");
    Check(new_bad == 0 && new_not_back == 0, "the new step: never twice, always back");
}

void TestRandom(Sim& m, const wn::Game& g) {
    printf("3. random states near tile borders\n");
    std::mt19937 rng(20261107);
    int runs = 0, bad = 0, unsettled = 0, old_bad = 0, skipped = 0, not_back = 0;
    for (int it = 0; it < 20000; ++it) {
        std::fill(m.exists.begin(), m.exists.end(), true);
        const int cx = 20 + static_cast<int>(rng() % 20), cz = 20 + static_cast<int>(rng() % 20);
        for (int k = 0; k < 6; ++k) m.exists[Id(cx - 3 + static_cast<int>(rng() % 7), cz - 3 + static_cast<int>(rng() % 7))] = false;
        // the camera within 20 m of a border of the centre tile, sometimes across it (inside the hysteresis band)
        const float bx = -16384.0f + 512.0f * static_cast<float>(cx + static_cast<int>(rng() % 2));
        const float bz = -16384.0f + 512.0f * static_cast<float>(cz + static_cast<int>(rng() % 2));
        std::uniform_real_distribution<float> near_(-20.0f, 20.0f), any(0.0f, 512.0f);
        const float x = rng() % 2 ? bx + near_(rng) : -16384.0f + 512.0f * cx + any(rng);
        const float z = rng() % 2 ? bz + near_(rng) : -16384.0f + 512.0f * cz + any(rng);
        std::vector<int> loaded;
        for (int dz = -2; dz <= 2; ++dz)
            for (int dx = -2; dx <= 2; ++dx) {
                const int t = Id(cx + dx, cz + dz);
                if (m.exists[t] && ((dx >= -1 && dx <= 1 && dz >= -1 && dz <= 1) || rng() % 4 == 0)) loaded.push_back(t);
            }
        std::shuffle(loaded.begin(), loaded.end(), rng);
        if (loaded.size() > 25) loaded.resize(25);
        const int latency = static_cast<int>(rng() % 5);
        std::vector<int> targets;
        for (int k = 1 + static_cast<int>(rng() % 3); k > 0; --k) targets.push_back(loaded[rng() % loaded.size()]);
        Setup(m, x, z, Id(cx, cz), loaded, latency);
        old_bad += RunOld(m, g, targets[0], 60) > 0;
        Setup(m, x, z, Id(cx, cz), loaded, latency);
        npm::Reload r;
        for (int t : targets) npm::Push(&r, t);
        std::vector<npm::Event> ev;
        bad += RunNew(m, g, &r, 80, &ev) > 0;
        unsettled += npm::Pending(r) != 0 || !npm::Quiet(m.s);
        skipped += static_cast<int>(std::count(ev.begin(), ev.end(), npm::Event::kSkipped));
        not_back += static_cast<int>(std::count(ev.begin(), ev.end(), npm::Event::kNotBack));
        ++runs;
    }
    printf("  %d runs: new step loaded a tile twice in %d, unsettled %d (skipped %d, left the window %d); old navreload on the first tile: %d\n",
           runs, bad, unsettled, skipped, not_back, old_bad);
    Check(bad == 0 && unsettled == 0, "the new step never loads a tile twice and always settles");
    Check(old_bad > 0, "the sample reaches the old crash (control)");
}

void TestRules(Sim& m, const wn::Game& g, const std::vector<int>& n1_loaded) {
    printf("4. Step's rules\n");
    IslandFiles(m);
    Setup(m, -11000.0f, 4700.0f, Id(10, 41), n1_loaded, 1);
    npm::Reload r;
    npm::Push(&r, Id(10, 40)), npm::Push(&r, Id(10, 40)), npm::Push(&r, Id(12, 40));
    Check(r.queue.size() == 2 && npm::Pending(r) == 2, "Push: a tile queued twice counts once");
    wn::At<int>(m.s, wn::kRequest) = 7;
    Check(npm::Step(m.s, g, &r).event == npm::Event::kNone && npm::Pending(r) == 2, "a read in flight: nothing");
    wn::At<int>(m.s, wn::kRequest) = 0, wn::At<int>(m.s, wn::kQueuedCount) = 1;
    Check(npm::Step(m.s, g, &r).event == npm::Event::kNone, "a tile queued: nothing");
    wn::At<int>(m.s, wn::kQueuedCount) = 0, wn::At<int>(m.s, wn::kLoading) = Id(9, 40);
    Check(npm::Step(m.s, g, &r).event == npm::Event::kNone, "a tile being loaded: nothing");
    wn::At<int>(m.s, wn::kLoading) = -1;
    const int count = wn::At<int>(m.s, wn::kLoadedCount);
    m.destroyed.clear();
    npm::Result res = npm::Step(m.s, g, &r);
    Check(res.event == npm::Event::kUnloaded && res.tile == Id(10, 40) && res.slot == 6 && m.destroyed == std::vector<int>{Id(10, 40)} &&
              wn::At<int>(m.s, wn::kLoadedCount) == count - 1 && wn::At<bool>(m.s, wn::kForce) && TileOf(m.s, 6) == Id(9, 40) &&
              npm::FindTile(m.s, Id(10, 40)) < 0 && npm::Pending(r) == 2,
          "quiet: unload 10_40 as the engine does (destroy, last slot into its place, count - 1, force)");
    Check(npm::Step(m.s, g, &r).event == npm::Event::kNotBack && npm::Pending(r) == 1, "quiet and the tile not loaded: kNotBack");
    TileOf(m.s, 0) = 0x7fff;  // 12_40 is not loaded here
    res = npm::Step(m.s, g, &r);
    Check(res.event == npm::Event::kSkipped && res.tile == Id(12, 40) && npm::Pending(r) == 0, "a queued tile not loaded any more: skipped");
    Check(npm::Step(m.s, g, &r).event == npm::Event::kNone, "nothing queued: nothing");
}

}  // namespace

int main() {
    Sim* m = new Sim();
    g_sim = m;
    const wn::Game g = GameOf(*m);
    std::vector<int> n1_loaded;
    TestN1(*m, g, &n1_loaded);
    TestOrders(*m, g);
    TestRandom(*m, g);
    TestRules(*m, g, n1_loaded);
    printf("%s (%d failed)\n", g_fail ? "FAILED" : "PASSED", g_fail);
    return g_fail ? 1 : 0;
}
