// Offline tests of the D1 building blocks that need no game (docs/research/L1_live_link.md §5e):
//  - features/pick_math.h: screen point -> ray from a camera matrix, SObjectID <-> objectid48, object map hash, matrices,
//    the obj-move coalescing table (driven through game_jobs with a stand-in game thread)
//  - features/frame_codec.cpp: box filter, JPEG round trip of a synthetic frame (WIC), base64
#include <Windows.h>
#include <objbase.h>

#include <atomic>
#include <cmath>
#include <cstdio>
#include <cstring>
#include <set>
#include <string>
#include <thread>
#include <vector>

#include "features/camera_math.h"
#include "features/frame_codec.h"
#include "features/spawn_math.h"
#include "features/game_jobs.h"
#include "features/pick_math.h"

namespace pm = jc3mod::pick_math;
namespace cm = jc3mod::camera_math;
namespace fc = jc3mod::features::frame_codec;
namespace gj = jc3mod::features::game_jobs;

namespace {

int g_failed = 0;

void Check(bool ok, const std::string& what) {
    printf("%s  %s\n", ok ? "pass" : "FAIL", what.c_str());
    if (!ok) ++g_failed;
}

bool Near(float a, float b, float eps = 1e-4f) { return fabsf(a - b) <= eps; }

float AngleDeg(const float a[3], const float b[3]) {
    const float d = a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
    return acosf(d > 1 ? 1 : (d < -1 ? -1 : d)) / cm::kDeg;
}

// Forward projection (the inverse of RayFromCamera) for the round-trip check: world point -> (u, v).
bool Project(const float m[16], float fov, float aspect, const float p[3], float* u, float* v) {
    const float d[3] = {p[0] - m[12], p[1] - m[13], p[2] - m[14]};
    const float x = d[0] * m[0] + d[1] * m[1] + d[2] * m[2];
    const float y = d[0] * m[4] + d[1] * m[5] + d[2] * m[6];
    const float z = -(d[0] * m[8] + d[1] * m[9] + d[2] * m[10]);
    if (z <= 0) return false;
    const float t = tanf(fov * 0.5f);
    *u = (x / z / (t * aspect) + 1.0f) * 0.5f;
    *v = (1.0f - y / z / t) * 0.5f;
    return true;
}

void TestRay() {
    const float fov = 50.0f * cm::kDeg, aspect = 16.0f / 9.0f;
    float m[16], o[3], d[3];
    const float pos[3] = {100, 1200, -50};
    cm::LookMatrix(pos, 0, 0, m);  // looking north (-Z)
    Check(pm::RayFromCamera(m, fov, aspect, 0.5f, 0.5f, o, d) && Near(d[0], 0) && Near(d[1], 0) && Near(d[2], -1) && o[1] == 1200,
          "centre ray = camera forward (north), origin = camera");
    pm::RayFromCamera(m, fov, aspect, 0.5f, 0.0f, o, d);
    Check(Near(AngleDeg(d, std::vector<float>{0, 0, -1}.data()), 25.0f, 1e-2f) && d[1] > 0, "top edge = half the vertical FOV up");
    pm::RayFromCamera(m, fov, aspect, 1.0f, 0.5f, o, d);
    const float hfov = 2 * atanf(tanf(fov / 2) * aspect) / cm::kDeg;
    Check(Near(AngleDeg(d, std::vector<float>{0, 0, -1}.data()), hfov / 2, 1e-2f) && d[0] > 0, "right edge = half the horizontal FOV, +X (east)");
    cm::LookMatrix(pos, 90, -30, m);  // east, looking down
    pm::RayFromCamera(m, fov, aspect, 0.5f, 0.5f, o, d);
    float f[3];
    cm::Forward(90, -30, f);
    Check(Near(d[0], f[0]) && Near(d[1], f[1]) && Near(d[2], f[2]), "centre ray follows yaw/pitch (east, -30)");
    // round trip: a world point projected to (u, v) lies on the ray through (u, v)
    const float target[3] = {160, 1170, -20};
    float u, v;
    Check(Project(m, fov, aspect, target, &u, &v) && u >= 0 && u <= 1 && v >= 0 && v <= 1, "project a point into the view");
    pm::RayFromCamera(m, fov, aspect, u, v, o, d);
    const float w[3] = {target[0] - o[0], target[1] - o[1], target[2] - o[2]};
    const float t = w[0] * d[0] + w[1] * d[1] + w[2] * d[2];
    float miss = 0;
    for (int i = 0; i < 3; ++i) miss += (w[i] - d[i] * t) * (w[i] - d[i] * t);
    Check(sqrtf(miss) < 1e-2f, "ray through the projected (u, v) passes the point (miss " + std::to_string(sqrtf(miss)) + " m)");
    Check(!pm::RayFromCamera(m, 0.0f, aspect, 0.5f, 0.5f, o, d) && !pm::RayFromCamera(m, fov, 0.0f, 0.5f, 0.5f, o, d),
          "zero FOV / aspect refused");
}

void TestIds() {
    // in-game probe line (build/logs/jc3mod_20261021_193524.log): bytes f6 2a c3 34 35 a9 00 00 at CGameObject +0xa6
    const uint8_t bytes[8] = {0xf6, 0x2a, 0xc3, 0x34, 0x35, 0xa9, 0x00, 0x00};
    uint64_t key;
    memcpy(&key, bytes, 8);
    Check(pm::Oid48FromKey(key) == 0x34c32af6a935ull, "SObjectID bytes -> objectid48 (a << 16 | b & 0xFFFF)");
    Check(pm::KeyFromOid48(0x34c32af6a935ull) == key && pm::UserDataOfKey(key) == 0, "objectid48 -> key round trip");
    Check(pm::UserDataOfKey(pm::KeyFromOid48(0x34c32af6a935ull, 7)) == 7 && pm::Oid48FromKey(pm::KeyFromOid48(1, 7)) == 1,
          "user data word kept apart");
    uint64_t oid = 0;
    const char* colon = nullptr;
    Check(pm::ParseOid("63c509f58e48", &oid) && oid == 0x63c509f58e48ull, "parse 12 hex");
    Check(pm::ParseOid("locations/world_locations/jc3mod_island/island_props:63C509F58E48", &oid, &colon) && oid == 0x63c509f58e48ull &&
              colon && *colon == ':',
          "parse <loc>:<oid48>");
    Check(!pm::ParseOid("a/b:mdicfl:3", &oid) && !pm::ParseOid("a/b:mdicnl:12", &oid), "statics refused");
    Check(!pm::ParseOid("1234567890abcdef0", &oid) && !pm::ParseOid("xyz", &oid) && !pm::ParseOid("a:", &oid), "bad ids refused");
    Check(pm::ParseOid("000297f6e254f7a5", &oid) && oid == 0x000297f6e254f7a5ull && (oid >> 48) == 2, "16 hex = a full key (user data 2)");
    // the object map hash: reordered words + Wang's mix (CGameObject::SetObjectIDAndAlias); spread over 4096 buckets
    std::set<uint64_t> buckets;
    for (uint64_t i = 0; i < 4096; ++i) buckets.insert(pm::ObjMapHash(pm::KeyFromOid48(0x34c32af60000ull + i)) & 4095);
    Check(buckets.size() > 2400, "object map hash spreads consecutive ids (" + std::to_string(buckets.size()) + " of 4096 buckets)");
    // literal transcription of the decompiled expression for one key
    const uint64_t k = key;
    const uint16_t s0 = static_cast<uint16_t>(k), s1 = static_cast<uint16_t>(k >> 16), s2 = static_cast<uint16_t>(k >> 32),
                   s3 = static_cast<uint16_t>(k >> 48);
    uint64_t u = ((((uint64_t)s0 << 16 | s1) << 16 | s2) << 16) | s3;
    u = u * 0x200000 + ~u;
    u = (u >> 0x18 ^ u) * 0x109;
    u = (u >> 0xe ^ u) * 0x15;
    u = (u >> 0x1c ^ u) * 0x80000001;
    Check(pm::ObjMapHash(k) == u, "hash = the decompiled SObjectIDHasher");
}

void TestMatrices() {
    float m[16], inv[16], id[16];
    const float pos[3] = {-9815.0f, 1177.0f, 5262.0f};
    cm::LookMatrix(pos, 37, 12, m);
    pm::InverseRigid(m, inv);
    pm::Mul(inv, m, id);
    bool ok = true;
    for (int i = 0; i < 16; ++i) ok &= Near(id[i], (i % 5 == 0) ? 1.0f : 0.0f, i >= 12 ? 5e-3f : 2e-4f);  // float at 10 km
    Check(ok, "inverse(rigid) x rigid = identity");
    // child world = local x parent: a child 2 m up in the parent's frame follows a parent yaw
    float local[16] = {1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 2, 0, 1}, w[16];
    pm::Mul(local, m, w);
    Check(Near(w[12], pos[0] + 2 * m[4], 1e-3f) && Near(w[13], pos[1] + 2 * m[5], 1e-3f), "child local x parent world");
    float s[16];
    memcpy(s, m, sizeof s);
    for (int i = 0; i < 3; ++i) s[i] *= 2.0f, s[4 + i] += 0.01f * s[i];  // scaled + slightly skewed
    float on[16], err = 0;
    const bool okn = pm::OrthoNormalize(s, on, &err);
    Check(okn && err > 0.5f, "orthonormalize a scaled/skewed matrix (err " + std::to_string(err) + ")");
    float dot = on[0] * on[4] + on[1] * on[5] + on[2] * on[6], len = sqrtf(on[0] * on[0] + on[1] * on[1] + on[2] * on[2]);
    Check(Near(dot, 0, 1e-5f) && Near(len, 1, 1e-5f) && on[12] == s[12] && on[15] == 1, "result orthonormal, position kept");
    Check(pm::OrthoNormalize(m, on, &err) && err < 1e-4f, "a clean matrix stays (err ~0)");
    float mir[16];
    memcpy(mir, m, sizeof mir);
    for (int i = 8; i < 11; ++i) mir[i] = -mir[i];
    Check(!pm::OrthoNormalize(mir, on, &err), "mirrored matrix refused");
    float nan[16];
    memcpy(nan, m, sizeof nan);
    nan[5] = NAN;
    Check(!pm::OrthoNormalize(nan, on, &err), "NaN refused");
}

std::atomic<bool> g_stop{false}, g_hold{false};

void GameThread() {
    while (!g_stop) {
        if (!g_hold) gj::Drain(gj::kPostSim);
        Sleep(10);
    }
}

void TestCoalescing() {
    static pm::MoveTable table;
    std::atomic<int> applied{0}, coalesced{0};
    float last[16] = {};
    std::thread game(GameThread);
    g_hold = true;  // the game thread is busy: five moves of one object pile up within one "frame"
    std::vector<std::thread> callers;
    std::vector<std::string> replies(5);
    for (int i = 0; i < 5; ++i) {
        float xf[16] = {1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, static_cast<float>(i), 0, 0, 1};
        const unsigned long long t = table.Put(0xabc, xf);
        callers.emplace_back([&, t, i] {
            replies[i] = gj::Run(gj::kPostSim, "obj move", [&, t] {
                float got[16];
                if (!table.Take(0xabc, t, got)) {
                    ++coalesced;
                    return std::string("{\"ok\":true,\"coalesced\":true}");
                }
                ++applied;
                memcpy(last, got, sizeof last);
                return std::string("{\"ok\":true}");
            }, 2000);
        });
    }
    Sleep(100);
    g_hold = false;
    for (auto& c : callers) c.join();
    Check(applied == 1 && coalesced == 4, "5 queued moves of one object: 1 applied, 4 coalesced");
    Check(last[12] == 4.0f, "the newest matrix wins");
    Check(table.Pending() == 0, "table empty afterwards");
    // two objects are independent
    float a[16] = {}, b[16] = {};
    const auto ta = table.Put(1, a), tb = table.Put(2, b);
    float out[16];
    Check(table.Take(1, ta, out) && table.Take(2, tb, out), "different objects never coalesce");
    const auto t1 = table.Put(3, a);
    table.Drop(3, t1);
    Check(!table.Take(3, t1, out), "a dropped (timed-out) move is never applied later");
    g_stop = true;
    game.join();
}

void TestFrame() {
    CoInitializeEx(nullptr, COINIT_MULTITHREADED);
    Check(fc::ShrinkFactor(1920, 640) == 3 && fc::ShrinkFactor(2560, 640) == 4 && fc::ShrinkFactor(1366, 640) == 3 &&
              fc::ShrinkFactor(500, 640) == 1,
          "shrink factor keeps width <= W");
    fc::RawFrame f = fc::TestPattern(1920, 1080, 3);
    fc::Image img;
    const DWORD t0 = GetTickCount();
    Check(fc::Shrink(f, 640, &img) && img.width == 640 && img.height == 360, "1920x1080 -> 640x360");
    const DWORD t1 = GetTickCount();
    // colour bar 2 (yellow: R+G) at the top, BGR order
    const uint8_t* p = &img.bgr[(10 * 640 + 100) * 3];
    Check(p[0] == 0 && p[1] == 255 && p[2] == 255, "RGBA source -> BGR (yellow bar)");
    fc::RawFrame bgra = f;
    bgra.format = fc::kBGRA8;
    fc::Image img2;
    fc::Shrink(bgra, 640, &img2);
    const uint8_t* q = &img2.bgr[(10 * 640 + 100) * 3];
    Check(q[0] == 255 && q[1] == 255 && q[2] == 0, "BGRA source swaps red and blue");
    std::string err;
    const std::string jpg = fc::EncodeJpeg(img, 0.7f, &err);
    const DWORD t2 = GetTickCount();
    Check(jpg.size() > 1000 && jpg.size() < 120000 && static_cast<uint8_t>(jpg[0]) == 0xff && static_cast<uint8_t>(jpg[1]) == 0xd8,
          "JPEG in memory (" + std::to_string(jpg.size()) + " bytes, shrink " + std::to_string(t1 - t0) + " ms, encode " +
              std::to_string(t2 - t1) + " ms)" + err);
    fc::Image back;
    Check(fc::DecodeJpeg(jpg, &back) && back.width == 640 && back.height == 360, "decodes to the same size");
    double diff = 0;
    for (size_t i = 0; i < back.bgr.size(); ++i) diff += abs(static_cast<int>(back.bgr[i]) - static_cast<int>(img.bgr[i]));
    diff /= static_cast<double>(back.bgr.size());
    Check(diff < 6.0, "round trip mean error " + std::to_string(diff) + " per channel");
    Check(fc::Base64("Man") == "TWFu" && fc::Base64("Ma") == "TWE=" && fc::Base64("M") == "TQ==" && fc::Base64("") == "",
          "base64 vectors");
    Check(fc::Base64(jpg).size() == (jpg.size() + 2) / 3 * 4, "base64 length");
    fc::RawFrame bad;
    Check(!fc::Shrink(bad, 640, &img), "empty frame refused");
    // the 1080p frame a game delivers: estimate the link-thread cost
    const DWORD t3 = GetTickCount();
    for (int i = 0; i < 4; ++i) {
        fc::Shrink(f, 640, &img);
        fc::EncodeJpeg(img, 0.7f, &err);
    }
    printf("info  1080p -> 640 px JPEG: %.1f ms per frame (link thread)\n", (GetTickCount() - t3) / 4.0);
    CoUninitialize();
}

// DV: `spawn at X Y Z HEADING TAGS` (features/spawn_math.h): the heading's matrix and the argument checks.
void TestSpawnAt() {
    namespace sm = jc3mod::features::spawn_math;
    float m[16];
    auto close_to = [](float a, float b) { return std::fabs(a - b) < 1e-4f; };
    sm::HeadingMatrix(10, 1030, -5, 0, m);
    Check(close_to(m[8], 0) && close_to(m[10], -1) && close_to(m[12], 10) && close_to(m[13], 1030) && close_to(m[14], -5) && close_to(m[15], 1),
          "heading 0: forward = north (-Z), at X Y Z");
    sm::HeadingMatrix(0, 0, 0, 90, m);
    Check(close_to(m[8], 1) && close_to(m[10], 0), "heading 90: forward = east (+X)");
    // right x up = forward (the rows npc_spawn uses), unit rows
    const float cx = m[1] * m[6] - m[2] * m[5], cy = m[2] * m[4] - m[0] * m[6], cz = m[0] * m[5] - m[1] * m[4];
    Check(close_to(cx, m[8]) && close_to(cy, m[9]) && close_to(cz, m[10]) && close_to(m[0] * m[0] + m[2] * m[2], 1), "right x up = forward, orthonormal");
    float x, y, z, h;
    std::string tags, err;
    Check(sm::ParseSpawnAt({"spawn", "at", "1.5", "1030", "-2", "45", "vehicle,ground,car,civilian"}, &x, &y, &z, &h, &tags, &err) &&
              close_to(x, 1.5f) && close_to(h, 45) && tags == "vehicle,ground,car,civilian",
          "spawn at: parsed");
    Check(!sm::ParseSpawnAt({"spawn", "at", "1", "2", "3", "car"}, &x, &y, &z, &h, &tags, &err) && err.rfind("usage", 0) == 0,
          "spawn at: missing value -> usage");
    Check(!sm::ParseSpawnAt({"spawn", "at", "1", "x", "3", "0", "car"}, &x, &y, &z, &h, &tags, &err), "spawn at: not a number");
    Check(!sm::ParseSpawnAt({"spawn", "at", "1", "2", "3", "0", "car\"x"}, &x, &y, &z, &h, &tags, &err), "spawn at: quotes refused");
}

}  // namespace

int main() {
    setvbuf(stdout, nullptr, _IONBF, 0);
    TestRay();
    TestIds();
    TestMatrices();
    TestCoalescing();
    TestFrame();
    TestSpawnAt();
    printf("%s (%d failed)\n", g_failed ? "FAILED" : "ALL PASS", g_failed);
    return g_failed ? 1 : 0;
}
