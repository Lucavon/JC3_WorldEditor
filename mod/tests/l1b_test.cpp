// Offline tests of the L1b building blocks that need no game (docs/research/L1_live_link.md §5c):
//  - features/game_jobs.cpp: the game-thread job queue with completion, driven by a stand-in "game thread"
//  - features/camera_math.h: pose maths and smoothing of `cam target` / `cam lookat`
#include <Windows.h>

#include <atomic>
#include <cmath>
#include <cstdio>
#include <cstring>
#include <stdexcept>
#include <string>
#include <thread>

#include "features/camera_math.h"
#include "features/game_jobs.h"

namespace gj = jc3mod::features::game_jobs;
namespace cm = jc3mod::camera_math;

namespace {

int g_failed = 0;

void Check(bool ok, const char* what) {
    printf("%s  %s\n", ok ? "pass" : "FAIL", what);
    if (!ok) ++g_failed;
}

bool Near(float a, float b, float eps = 1e-3f) { return fabsf(a - b) <= eps; }

// A stand-in game thread: drains all three points at ~100 Hz until stopped. `hold` pauses it (game paused / loading).
std::atomic<bool> g_stop{false}, g_hold{false};
std::atomic<int> g_gameTid{0};

void GameThread() {
    g_gameTid = static_cast<int>(GetCurrentThreadId());
    while (!g_stop) {
        if (!g_hold) {
            gj::Drain(gj::kPostSim);
            gj::Drain(gj::kLocationUnload);
            gj::Drain(gj::kLocationLoad);
        }
        Sleep(10);
    }
}

void JobTests() {
    std::thread game(GameThread);
    while (!g_gameTid) Sleep(1);

    std::atomic<int> ranOn{0};
    std::string r = gj::Run(gj::kPostSim, "t", [&] {
        ranOn = static_cast<int>(GetCurrentThreadId());
        return std::string("{\"ok\":true,\"v\":7}");
    });
    Check(r == "{\"ok\":true,\"v\":7}", "job result is the reply");
    Check(ranOn == g_gameTid, "job ran on the game thread");

    // all three points, from several channel threads at once
    std::string res[6];
    std::thread th[6];
    for (int i = 0; i < 6; ++i) {
        th[i] = std::thread([&, i] {
            res[i] = gj::Run(static_cast<gj::Point>(i % 3), "multi", [i] { return "{\"ok\":true,\"i\":" + std::to_string(i) + "}"; });
        });
    }
    bool all = true;
    for (int i = 0; i < 6; ++i) {
        th[i].join();
        all &= res[i] == "{\"ok\":true,\"i\":" + std::to_string(i) + "}";
    }
    Check(all, "six concurrent jobs on three points each get their own reply");

    // a job that throws, and one that crashes (SEH): the reply says so and the game thread survives
    r = gj::Run(gj::kPostSim, "throws", []() -> std::string { throw std::runtime_error("boom"); });
    Check(r.find("\"ok\":false") != std::string::npos && r.find("boom") != std::string::npos, "C++ exception becomes an error reply");
    r = gj::Run(gj::kPostSim, "crashes", []() -> std::string {
        volatile int* p = nullptr;
        *p = 1;
        return "{}";
    });
    Check(r.find("\"ok\":false") != std::string::npos && r.find("c0000005") != std::string::npos, "access violation becomes an error reply");
    r = gj::Run(gj::kPostSim, "after", [] { return std::string("{\"ok\":true}"); });
    Check(r == "{\"ok\":true}", "game thread still serves jobs after a crash");

    // game paused: timeout, and the cancelled job must not run late
    g_hold = true;
    Sleep(50);
    std::atomic<int> late{0};
    const ULONGLONG t0 = GetTickCount64();
    r = gj::Run(gj::kLocationLoad, "paused op", [&] {
        ++late;
        return std::string("{\"ok\":true}");
    }, 200);
    const ULONGLONG dt = GetTickCount64() - t0;
    Check(r.find("timeout: paused op") != std::string::npos && r.find("\"ok\":false") != std::string::npos, "timeout reply names the op");
    printf("   (timeout took %llu ms)\n", dt);
    Check(dt >= 180 && dt < 1000, "timeout waits about the requested time");
    g_hold = false;
    Sleep(150);
    Check(late == 0, "a timed-out job is cancelled and never runs late");

    // a job already running when the waiter's timeout expires is waited for, not abandoned
    r = gj::Run(gj::kPostSim, "slow", [] {
        Sleep(300);
        return std::string("{\"ok\":true,\"slow\":true}");
    }, 100);
    Check(r == "{\"ok\":true,\"slow\":true}", "a job that already started is waited for");

    // order within a point is FIFO
    std::string order;
    g_hold = true;
    Sleep(50);
    std::thread a([&] { gj::Run(gj::kPostSim, "a", [&] { order += 'a'; return std::string("{}"); }, 3000); });
    Sleep(50);
    std::thread b([&] { gj::Run(gj::kPostSim, "b", [&] { order += 'b'; return std::string("{}"); }, 3000); });
    Sleep(50);
    g_hold = false;
    a.join();
    b.join();
    Check(order == "ab", "jobs of one point run in queue order");

    const gj::Stats st = gj::GetStats();
    Check(st.timed_out == 1 && st.failed == 1 && st.ran >= 10, "counters");
    g_stop = true;
    game.join();
}

void CameraTests() {
    // LookMatrix <-> PoseFromMatrix round trip over yaw/pitch
    bool rt = true;
    for (float yaw : {0.f, 45.f, 90.f, 180.f, 270.f, 359.f}) {
        for (float pitch : {-80.f, -25.f, 0.f, 30.f, 85.f}) {
            const float pos[3] = {1, 2, 3};
            float m[16];
            cm::LookMatrix(pos, yaw, pitch, m);
            cm::Pose p;
            cm::PoseFromMatrix(m, &p);
            rt &= Near(p.pitch, pitch, 0.02f) && Near(fabsf(cm::ArcDeg(p.yaw, yaw)), 0.0f, 0.02f) && Near(p.pos[2], 3.0f);
        }
    }
    Check(rt, "LookMatrix / PoseFromMatrix round trip");

    Check(Near(cm::ArcDeg(350, 10), 20) && Near(cm::ArcDeg(10, 350), -20) && Near(cm::ArcDeg(0, 180), 180), "ArcDeg shortest arc");

    // yaw convention: 0 = north = -Z, 90 = east = +X
    const float from[3] = {0, 0, 0}, east[3] = {10, 0, 0}, north[3] = {0, 0, -10}, up[3] = {0, 10, 10};
    cm::Pose p = cm::LookAtPose(from, east, 50);
    Check(Near(p.yaw, 90, 0.01f) && Near(p.pitch, 0, 0.01f) && p.fov == 50, "lookat east: yaw 90");
    p = cm::LookAtPose(from, north, 0);
    Check(Near(p.yaw, 0, 0.01f), "lookat north: yaw 0");
    p = cm::LookAtPose(from, up, 0);
    Check(Near(p.yaw, 180, 0.01f) && Near(p.pitch, 45, 0.01f), "lookat south and up: yaw 180, pitch 45");

    // target: the camera sits `dist` behind the focus along the view direction
    const float focus[3] = {100, 50, -200};
    p = cm::TargetPose(focus, 40, 90, -30, 50);  // looking east and down: camera is west and above
    Check(Near(p.pos[0], 100 - 40 * cosf(30 * cm::kDeg), 0.01f) && Near(p.pos[1], 50 + 40 * sinf(30 * cm::kDeg), 0.01f) &&
              Near(p.pos[2], -200, 0.01f),
          "target pose: camera behind and above the focus");
    // ...and looking from there at the focus gives the same yaw/pitch back
    cm::Pose back = cm::LookAtPose(p.pos, focus, 50);
    Check(Near(back.yaw, 90, 0.01f) && Near(back.pitch, -30, 0.01f), "lookat from the target pose returns yaw/pitch");

    // smoothing: exponential approach, ~63% after tau, converges, never overshoots
    cm::Pose cur, want;
    want.pos[0] = 100;
    want.yaw = 0;
    Check(Near(cm::Alpha(0.12f, 0.12f), 1 - expf(-1.0f), 1e-5f) && cm::Alpha(1, 0) == 1.0f && cm::Alpha(0, 0.1f) == 0.0f, "Alpha");
    float t = 0;
    bool monotone = true;
    float last = 0;
    for (int i = 0; i < 100; ++i) {  // 100 frames of 1/60 s
        cm::Smooth(&cur, want, 1.0f / 60, 0.12f, 2000);
        t += 1.0f / 60;
        if (i == 7) Check(Near(cur.pos[0] / 100.0f, 1 - expf(-(8.0f / 60) / 0.12f), 0.01f), "smoothing: ~67% after 8 frames at tau 0.12");
        monotone &= cur.pos[0] >= last && cur.pos[0] <= 100.001f;
        last = cur.pos[0];
    }
    Check(monotone && Near(cur.pos[0], 100, 0.05f), "smoothing converges without overshoot");
    // frame-rate independence: 30 fps and 144 fps land in the same place after 0.5 s
    cm::Pose a, b;
    for (int i = 0; i < 15; ++i) cm::Smooth(&a, want, 1.0f / 30, 0.12f, 2000);
    for (int i = 0; i < 72; ++i) cm::Smooth(&b, want, 0.5f / 72, 0.12f, 2000);
    Check(Near(a.pos[0], b.pos[0], 0.2f), "smoothing is frame-rate independent");
    // 30 Hz stream moving a target 200 m: the camera follows with lag < tau * speed, no jumps larger than the step
    cm::Pose cam;
    cam.pos[0] = 0;
    float maxStep = 0, prev = 0, lagMax = 0;
    for (int i = 0; i < 360; ++i) {  // 6 s at 60 fps, target moving 200 m in 6 s (33 m/s)
        want.pos[0] = 200.0f * i / 360.0f;
        cm::Smooth(&cam, want, 1.0f / 60, 0.12f, 2000);
        maxStep = fmaxf(maxStep, cam.pos[0] - prev);
        prev = cam.pos[0];
        if (i > 30) lagMax = fmaxf(lagMax, want.pos[0] - cam.pos[0]);
    }
    printf("   (max step %.3f m, max lag %.3f m)\n", maxStep, lagMax);
    Check(maxStep < 1.0f && lagMax < 5.0f, "following a 33 m/s target: steps < 1 m, lag < 5 m");

    // yaw wraps along the shortest arc (350 -> 10 passes through 0, not 180)
    cm::Pose y, wantY;
    y.yaw = 350, wantY.yaw = 10;
    float minYaw = 360, crossed = 0;
    for (int i = 0; i < 60; ++i) {
        cm::Smooth(&y, wantY, 1.0f / 60, 0.1f, 2000);
        if (y.yaw > 180 && y.yaw < 350) crossed = 1;
        minYaw = fminf(minYaw, y.yaw);
    }
    Check(!crossed && (Near(y.yaw, 10, 0.2f)), "yaw 350 -> 10 takes the short way");

    // farp jump snaps; tau 0 jumps; fov only moves when a fov is wanted
    cm::Pose s;
    cm::Pose farp;
    farp.pos[0] = 5000;
    Check(cm::Smooth(&s, farp, 1.0f / 60, 0.12f, 2000) && s.pos[0] == 5000, "target over 2 km away: snap");
    cm::Pose j, wj;
    wj.pos[1] = 9;
    cm::Smooth(&j, wj, 1.0f / 60, 0.0f, 2000);
    Check(j.pos[1] == 9, "tau 0: jump");
    cm::Pose f;
    f.fov = 60;
    cm::Pose wf;
    cm::Smooth(&f, wf, 0.1f, 0.1f, 2000);
    Check(f.fov == 60, "no wanted fov: fov untouched");
    wf.fov = 30;
    cm::Smooth(&f, wf, 0.1f, 0.1f, 2000);
    Check(f.fov < 60 && f.fov > 30, "wanted fov: eased");
}

}  // namespace

int main() {
    setvbuf(stdout, nullptr, _IONBF, 0);
    JobTests();
    CameraTests();
    printf("%s (%d failed)\n", g_failed ? "FAILED" : "ALL PASS", g_failed);
    return g_failed ? 1 : 0;
}
