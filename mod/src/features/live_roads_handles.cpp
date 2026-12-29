// RL-6 in-game road handles: the glue (see live_roads_handles.h). The rules, the layout, the hit test, the drag state machine and the
// event format are live_roads_handles_math.h (tested offline by mod/tests/rl_test.cpp). Nothing here touches a road: the handles only
// draw what the editor sent and tell the editor what the user did.
#include "features/live_roads_handles.h"

#include <Windows.h>

#include <algorithm>
#include <atomic>
#include <chrono>
#include <cmath>
#include <condition_variable>
#include <cstdio>
#include <cstring>
#include <map>
#include <memory>
#include <mutex>
#include <thread>

#include "features/editor_link_server.h"
#include "features/editor_ops.h"
#include "features/game_jobs.h"
#include "features/live_roads_handles_math.h"
#include "log.h"

namespace jc3mod::features::live_roads_handles {
namespace {

namespace rh = jc3mod::live_roads_handles_math;
namespace gz = jc3mod::gizmo;

using Events = std::vector<std::string>;

std::mutex g_m;  // guards everything below
std::vector<rh::Road> g_roads;  // as the editor sent them, with the result of a gesture it has not answered yet (KeepLocked)
// An `rl handles` (or clear) for the road being dragged arrives during the drag: kept and applied when the drag ends, so the drag keeps
// working on the points it started with (its indices refer to them).
struct Deferred {
    std::string id;
    bool clear = false;
    rh::HRequest set;
};
std::vector<Deferred> g_deferred;
// The last gesture of a road that no line of the editor has in it yet (rh::Stale): road id -> its number.
std::map<std::string, unsigned> g_unanswered;
rh::Drag g_drag;
unsigned g_seq = 0;
uint64_t g_lastPressMs = 0;  // the last press of the mouse frames (a double click unjoins)
float g_lastPressX = 0, g_lastPressY = 0;
float g_mx = -1, g_my = -1;
bool g_shift = false;
gz::View g_mouseView{}, g_drawView{};
bool g_haveMouseView = false, g_haveDrawView = false;
float g_lastRay[6] = {};  // the last ray asked for (origin, dir): a new one only when the cursor or the camera moved
std::condition_variable g_done;  // a drag finished (a scripted drag waits for its end)
std::atomic<bool> g_scripted{false};
bool g_loggedFirst = false;
struct Counters {
    unsigned long long sets = 0, presses = 0, drags = 0, events = 0, ends = 0, cancels = 0, removes = 0, deferred = 0, stale = 0, rays = 0,
                       ray_hits = 0, ray_failed = 0, ray_plane = 0, ray_refused = 0;
} g_n;
// The terrain rays of the running drag, for its end line (rl-roleplay §15.2 finding 1: per-drag ray logging).
struct DragRays {
    unsigned seq = 0, n = 0, hits = 0, plane = 0, refused = 0, none = 0, failed = 0;
    float longest = 0;  // the longest step one ray moved the point, metres
} g_dr;
constexpr float kLogStepM = 10.0f;  // a ray that moves the point farther than this in one step is logged in full

// worker: the terrain ray under the cursor (latest request wins)
struct RayReq {
    float o[3], d[3];
    unsigned seq, gen;
};
std::condition_variable g_rayCv;
bool g_rayPending = false, g_workerStarted = false;
RayReq g_ray{};

uint64_t Now() { return GetTickCount64(); }

std::string Err(const std::string& m) { return "{\"ok\":false,\"error\":" + game_jobs::Quote(m) + "}"; }

std::string F(double v, const char* fmt = "%.2f") {
    if (!std::isfinite(v)) return "null";
    char b[48];
    snprintf(b, sizeof b, fmt, v);
    return b;
}

void Push(const Events& evs) {
    for (const std::string& e : evs) editor_link::PushEvent(e);
}

void EmitLocked(const char* phase, Events* evs) {
    evs->push_back(rh::EvEdit(phase, g_drag));
    ++g_n.events;
}

size_t TotalPointsLocked(const std::string& except) {
    size_t n = 0;
    for (const rh::Road& r : g_roads)
        if (r.id != except) n += r.pts.size();
    return n;
}

bool PutLocked(const rh::Road& road, std::string* err) {
    if (TotalPointsLocked(road.id) + road.pts.size() > rh::kMaxTotalPoints)
        return *err = "rl handles: more than " + std::to_string(rh::kMaxTotalPoints) + " points on all roads together", false;
    for (rh::Road& r : g_roads) {
        if (r.id == road.id) {
            const rh::Warn warn = r.warn;  // (`rl handles warn` sets it; the road's points come again after every change)
            r = road;
            r.warn = warn;
            return true;
        }
    }
    if (g_roads.size() >= rh::kMaxRoads) return *err = "rl handles: " + std::to_string(rh::kMaxRoads) + " roads have handles already (clear one)", false;
    g_roads.push_back(road);
    return true;
}

size_t RemoveLocked(const std::string& id) {
    const size_t before = g_roads.size();
    if (id.empty()) {
        g_roads.clear();
        g_unanswered.clear();
    } else {
        g_unanswered.erase(id);
        g_roads.erase(std::remove_if(g_roads.begin(), g_roads.end(), [&](const rh::Road& r) { return r.id == id; }), g_roads.end());
    }
    return before - g_roads.size();
}

// The editor's line for a road. One it wrote before it saw the road's last gesture is dropped (*stale): the line with the gesture in it follows.
bool SetLocked(const rh::HRequest& r, bool* stale, std::string* err) {
    const auto it = g_unanswered.find(r.road.id);
    *stale = it != g_unanswered.end() && rh::Stale(r.has_seen, r.seen, it->second);
    if (*stale) return ++g_n.stale, true;
    if (!PutLocked(r.road, err)) return false;
    if (it != g_unanswered.end()) g_unanswered.erase(it);
    return true;
}

// The gesture is done and its event is on the way: the handles show its result until the editor's line comes. (They showed the old points again
// from the release to that line: the point sprang back under the user's hand, for seconds when the editor or the link was busy.)
void KeepLocked() {
    for (rh::Road& r : g_roads) {
        if (r.id != g_drag.road) continue;
        const rh::Warn warn = r.warn;
        rh::Road now = rh::AfterGesture(g_roads, g_drag);
        r = std::move(now);
        r.warn = warn;
        g_unanswered[g_drag.road] = g_drag.seq;
        return;
    }
}

void ApplyDeferredLocked() {
    for (const Deferred& d : g_deferred) {
        std::string err;
        bool stale = false;
        if (d.clear) {
            RemoveLocked(d.id);
        } else if (!SetLocked(d.set, &stale, &err)) {
            LOG("live_roads: handles: the update of %s that came during a drag was refused: %s", d.id.c_str(), err.c_str());
        }
    }
    g_deferred.clear();
}

// commit = release (end), else cancel. The road's updates that came meanwhile apply now.
void FinishLocked(bool commit, Events* evs) {
    if (!g_drag.active) return;
    const char* phase = commit ? rh::ReleasePhase(g_drag) : rh::CancelPhase(g_drag);
    if (*phase) EmitLocked(phase, evs);
    ++(commit ? g_n.ends : g_n.cancels);
    if (*phase) {
        const float* p = !commit && g_drag.op == rh::Op::kMove ? g_drag.start : g_drag.pos;  // as the event: a cancelled move names its start
        char rays[160] = "";
        if (g_dr.seq == g_drag.seq && g_dr.n)
            snprintf(rays, sizeof rays, "; rays %u: hit %u, plane %u, refused %u, none %u, not run %u, longest step %.1f m", g_dr.n, g_dr.hits, g_dr.plane,
                     g_dr.refused, g_dr.none, g_dr.failed, g_dr.longest);
        LOG("live_roads: handles: drag %u %s %s #%d %s at (%.2f %.2f %.2f)%s%s", g_drag.seq, rh::OpName(g_drag.op), g_drag.road.c_str(), g_drag.index,
            phase, p[0], p[1], p[2], g_drag.vertical ? " (height set)" : "", rays);
    }
    if (commit && *phase) KeepLocked();
    g_drag = rh::Drag{};
    ApplyDeferredLocked();
    g_done.notify_all();
}

void Worker();

// A terrain ray through pixel (x, y) of view v for the running drag, when it differs from the last one asked for.
void RequestRayLocked(const gz::View& v, float x, float y, bool force) {
    float o[3], d[3];
    if (!gz::RayPx(v, x, y, o, d)) return;
    float diff = 0;
    for (int i = 0; i < 3; ++i) diff = std::max({diff, std::fabs(o[i] - g_lastRay[i]) * 0.01f, std::fabs(d[i] - g_lastRay[3 + i])});
    if (!force && diff < 1e-5f) return;
    memcpy(g_lastRay, o, sizeof o);
    memcpy(g_lastRay + 3, d, sizeof d);
    RayReq q;
    memcpy(q.o, o, sizeof o);
    memcpy(q.d, d, sizeof d);
    q.seq = g_drag.seq;
    q.gen = ++g_drag.ray_req;
    g_ray = q;
    g_rayPending = true;
    if (!g_workerStarted) {
        g_workerStarted = true;
        std::thread(Worker).detach();
    }
    g_rayCv.notify_one();
}

// One terrain ray of the running drag: counted for its end line; logged in full when it is the drag's first, was refused or moved the
// point more than kLogStepM (origin, direction, hit / miss and distance, the point before and after).
void LogRayLocked(const RayReq& q, bool ran, bool hit, float dist, const float before[3], rh::RayUse use) {
    if (g_dr.seq != q.seq) g_dr = DragRays{}, g_dr.seq = q.seq;
    ++g_dr.n;
    if (!ran) ++g_dr.failed;
    switch (use) {
        case rh::RayUse::kHit: ++g_dr.hits; break;
        case rh::RayUse::kPlane: ++g_dr.plane, ++g_n.ray_plane; break;
        case rh::RayUse::kRefused: ++g_dr.refused, ++g_n.ray_refused; break;
        case rh::RayUse::kNone: ++g_dr.none; break;
        default: break;
    }
    const float step = rh::Dist3(before, g_drag.pos);
    g_dr.longest = std::max(g_dr.longest, step);
    if (g_dr.n != 1 && use != rh::RayUse::kRefused && !(step > kLogStepM)) return;
    char what[96];
    if (!ran) {
        snprintf(what, sizeof what, "the ray job did not run");
    } else if (hit) {
        snprintf(what, sizeof what, "terrain hit at %.1f m", dist);
    } else {
        snprintf(what, sizeof what, "no terrain within %.0f m", rh::kRayMax);
    }
    LOG("live_roads: handles: drag %u ray %u: from (%.2f %.2f %.2f) dir (%.4f %.4f %.4f), %s -> %s; point (%.2f %.2f %.2f) -> (%.2f %.2f %.2f), "
        "step %.1f m (the ray passes %.1f m from the point)",
        q.seq, g_dr.n, q.o[0], q.o[1], q.o[2], q.d[0], q.d[1], q.d[2], what, rh::RayUseName(use), before[0], before[1], before[2], g_drag.pos[0],
        g_drag.pos[1], g_drag.pos[2], step, rh::RayGap(before, q.o, q.d));
}

void Worker() {
    for (;;) {
        RayReq q;
        {
            std::unique_lock<std::mutex> l(g_m);
            g_rayCv.wait(l, [] { return g_rayPending; });
            q = g_ray;
            g_rayPending = false;
        }
        auto res = std::make_shared<std::pair<bool, float>>(false, 0.0f);
        // the job either runs completely or never (game_jobs cancels one that has not started at the timeout), so `res` is final here
        const std::string reply = game_jobs::Run(game_jobs::kPostSim, "rl handles ray", [q, res] {
            float dist = 0;
            res->first = editor_ops::TerrainRayNow(q.o, q.d, rh::kRayMax, &dist);
            res->second = dist;
            return std::string("{\"ok\":true}");
        }, 1000);
        const bool ran = reply.rfind("{\"ok\":true", 0) == 0;
        Events evs;
        {
            std::lock_guard<std::mutex> l(g_m);
            ++g_n.rays;
            if (!ran) ++g_n.ray_failed;
            const bool hit = ran && res->first;
            if (hit) ++g_n.ray_hits;
            if (g_drag.active && g_drag.seq == q.seq) {
                float hp[3];
                for (int i = 0; i < 3; ++i) hp[i] = q.o[i] + q.d[i] * res->second;
                const float before[3] = {g_drag.pos[0], g_drag.pos[1], g_drag.pos[2]};
                const rh::RayUse use = rh::OnRay(&g_drag, hit, hp, q.o, q.d);
                LogRayLocked(q, ran, hit, res->second, before, use);
                g_drag.ray_done = q.gen;
                const uint64_t now = Now();
                if (g_drag.releasing) {
                    if (g_drag.ray_done == g_drag.ray_req) FinishLocked(true, &evs);
                } else if (rh::Due(g_drag, now)) {
                    EmitLocked("drag", &evs);
                    rh::MarkSent(&g_drag, now);
                }
            }
        }
        Push(evs);
    }
}

// The end waits for the ray of the last cursor position, so the end event carries where the button went up.
void ReleaseLocked(Events* evs) {
    if (!g_drag.active) return;
    if (g_drag.started && !g_drag.vmode && g_drag.ray_done != g_drag.ray_req) {
        g_drag.releasing = true;
        return;
    }
    FinishLocked(true, evs);
}

std::vector<rh::RoadLayout> LayoutsLocked(const gz::View& v) {
    std::vector<rh::RoadLayout> lay;
    lay.reserve(g_roads.size());
    for (const rh::Road& r : g_roads) lay.push_back(rh::BuildLayout(r, v));
    return lay;
}

// A double click at (x, y) on a joined point or the line next to one: one `unjoin` event. True = it was (the click is used up).
bool UnjoinLocked(const gz::View& v, float x, float y, Events* evs) {
    if (g_roads.empty()) return false;
    const std::vector<rh::RoadLayout> lay = LayoutsLocked(v);
    const rh::JoinHit h = rh::JoinAt(g_roads, lay, v, x, y);
    if (h.road < 0) return false;
    const rh::Road& road = g_roads[static_cast<size_t>(h.road)];
    rh::Drag d;
    d.op = rh::Op::kUnjoin, d.road = road.id, d.index = h.point, d.seq = ++g_seq;
    memcpy(d.pos, road.pts[static_cast<size_t>(h.point)].p, sizeof d.pos);
    evs->push_back(rh::EvEdit("end", d));
    ++g_n.events;
    LOG("live_roads: handles: unjoin %s point %d", d.road.c_str(), d.index);
    g_lastPressMs = 0;  // (a third click is not another double click)
    return true;
}

// A press at (x, y). True = it was on a handle (the click is used up).
bool PressLocked(const gz::View& v, float x, float y, bool shift, Events* evs) {
    if (g_roads.empty()) return false;
    const std::vector<rh::RoadLayout> lay = LayoutsLocked(v);
    const rh::Hit h = rh::HitTestView(g_roads, lay, v, x, y, shift);
    if (!h.Valid()) return false;
    ++g_n.presses;
    rh::Drag d;
    if (!rh::Begin(&d, g_roads[static_cast<size_t>(h.road)], h, v, x, y, shift, ++g_seq)) return true;
    g_drag = d;
    ++g_n.drags;
    const uint64_t now = Now();
    if (g_drag.op == rh::Op::kRemove) {  // Shift+click on a point: one event, no drag
        EmitLocked("end", evs);
        ++g_n.removes;
        LOG("live_roads: handles: drag %u remove %s #%d", g_drag.seq, g_drag.road.c_str(), g_drag.index);
        KeepLocked();
        g_drag = rh::Drag{};
        g_done.notify_all();
        return true;
    }
    if (g_drag.op != rh::Op::kMove) {  // insert / extend: the new point is in the editor at once; the terrain ray refines it
        RequestRayLocked(v, x, y, true);
        if (rh::Due(g_drag, now)) {
            EmitLocked("drag", evs);
            rh::MarkSent(&g_drag, now);
        }
    }
    return true;
}

// The cursor is at (x, y) with the button held.
void MotionLocked(const gz::View& v, float x, float y, bool alt, Events* evs) {
    if (rh::Motion(&g_drag, v, x, y, alt)) RequestRayLocked(v, x, y, false);
    const uint64_t now = Now();
    if (rh::Due(g_drag, now)) {
        EmitLocked("drag", evs);
        rh::MarkSent(&g_drag, now);
    }
}

std::string P2(const float* p) { return "[" + F(p[0], "%.1f") + "," + F(p[1], "%.1f") + "]"; }

std::string HitJson(const rh::Hit& h) {
    if (!h.Valid()) return "null";
    const char* k = h.kind == rh::HitKind::kPoint ? "point" : (h.kind == rh::HitKind::kGhost ? "ghost" : "segment");
    std::string o = std::string("{\"kind\":\"") + k + "\",\"road\":" + game_jobs::Quote(g_roads[static_cast<size_t>(h.road)].id) + ",\"index\":" +
                    std::to_string(h.index) + ",\"px\":" + P2(h.px) + ",\"d\":" + F(h.d);
    if (h.kind == rh::HitKind::kGhost) o += std::string(",\"at\":\"") + (h.at_start ? "start" : "end") + "\"";
    if (h.kind == rh::HitKind::kSegment) o += ",\"t\":" + F(h.t, "%.4f");
    return o + "}";
}

std::string DragJsonLocked() {
    if (!g_drag.active) return "null";
    const rh::Drag& d = g_drag;
    return std::string("{\"op\":\"") + rh::OpName(d.op) + "\",\"road\":" + game_jobs::Quote(d.road) + ",\"index\":" + std::to_string(d.index) +
           ",\"drag\":" + std::to_string(d.seq) + ",\"start\":" + rh::F3(d.start) + ",\"pos\":" + rh::F3(d.pos) + ",\"ground\":" + F(d.ground, "%.3f") +
           ",\"started\":" + (d.started ? "true" : "false") + ",\"vertical\":" + (d.vertical ? "true" : "false") + ",\"vmode\":" +
           (d.vmode ? "true" : "false") + ",\"sent\":" + (d.sent ? "true" : "false") + ",\"releasing\":" + (d.releasing ? "true" : "false") +
           ",\"rays\":[" + std::to_string(d.ray_req) + "," + std::to_string(d.ray_done) + "]}";
}

std::string GetLocked() {
    std::string o = "{\"ok\":true,\"roads\":[";
    for (size_t i = 0; i < g_roads.size(); ++i) {
        const rh::Road& r = g_roads[i];
        std::string flags;
        for (const rh::Point& p : r.pts) flags += p.flag;
        o += std::string(i ? "," : "") + "{\"id\":" + game_jobs::Quote(r.id) + ",\"n\":" + std::to_string(r.pts.size()) + ",\"closed\":" +
             (r.closed ? "true" : "false") + ",\"ground\":" + (r.ground ? "true" : "false") + ",\"passive\":" + (r.passive ? "true" : "false") + ",\"warn\":" + game_jobs::Quote(r.warn.on ? r.warn.text : "") + ",\"open\":[" + (rh::OpenEnd(r, true) ? "true" : "false") + "," + (rh::OpenEnd(r, false) ? "true" : "false") +
             "],\"flags\":" + game_jobs::Quote(flags) + ",\"label\":" + game_jobs::Quote(r.label) + ",\"first\":" + rh::F3(r.pts.front().p) +
             ",\"last\":" + rh::F3(r.pts.back().p) + "}";
    }
    const Counters& n = g_n;
    char c[440];
    snprintf(c, sizeof c,
             "{\"sets\":%llu,\"presses\":%llu,\"drags\":%llu,\"events\":%llu,\"ends\":%llu,\"cancels\":%llu,\"removes\":%llu,\"deferred\":%llu,\"stale\":%llu,"
             "\"rays\":%llu,\"ray_hits\":%llu,\"ray_failed\":%llu,\"ray_plane\":%llu,\"ray_refused\":%llu}",
             n.sets, n.presses, n.drags, n.events, n.ends, n.cancels, n.removes, n.deferred, n.stale, n.rays, n.ray_hits, n.ray_failed, n.ray_plane,
             n.ray_refused);
    return o + "],\"drag\":" + DragJsonLocked() + ",\"deferred\":" + std::to_string(g_deferred.size()) + ",\"mouse\":[" + F(g_mx, "%.0f") + "," +
           F(g_my, "%.0f") + "],\"mouse_mode\":" + (ld_select::MouseMode() ? "true" : "false") + ",\"view\":" + (g_haveDrawView ? "true" : "false") +
           ",\"scripted\":" + (g_scripted.load() ? "true" : "false") + ",\"counters\":" + c + "}";
}

std::string HitCommandLocked(const rh::HRequest& r) {
    if (!g_haveDrawView && !g_haveMouseView) return Err("rl handles hit: no view yet (level design on, a frame drawn)");
    const gz::View v = g_haveDrawView ? g_drawView : g_mouseView;
    const std::vector<rh::RoadLayout> lay = LayoutsLocked(v);
    std::string o = "{\"ok\":true,\"view\":{\"w\":" + F(v.w, "%.0f") + ",\"h\":" + F(v.h, "%.0f") + "},\"roads\":[";
    for (size_t i = 0; i < g_roads.size(); ++i) {
        o += std::string(i ? "," : "") + "{\"id\":" + game_jobs::Quote(g_roads[i].id) + ",\"points\":[";
        for (size_t k = 0; k < lay[i].pts.size(); ++k) {
            const float p[2] = {lay[i].pts[k].x, lay[i].pts[k].y};
            o += std::string(k ? "," : "") + (lay[i].pts[k].vis ? P2(p) : "null");
        }
        o += "],\"ghosts\":{\"start\":" + (lay[i].ghost[0] ? P2(lay[i].ghost_px[0]) : "null") + ",\"end\":" +
             (lay[i].ghost[1] ? P2(lay[i].ghost_px[1]) : "null") + "}}";
    }
    o += "]";
    if (r.has_xy) o += ",\"x\":" + F(r.x, "%.1f") + ",\"y\":" + F(r.y, "%.1f") + ",\"hit\":" + HitJson(rh::HitTestView(g_roads, lay, v, r.x, r.y, r.shift));
    return o + "}";
}

// The pixel a scripted drag presses at for its target.
bool TargetPxLocked(const rh::HRequest& r, const gz::View& v, float* x, float* y, std::string* err) {
    if (r.target == rh::Target::kPixel) return *x = r.x, *y = r.y, true;
    const rh::Road* road = nullptr;
    for (const rh::Road& q : g_roads)
        if (r.id.empty() ? !q.passive : q.id == r.id) {
            road = &q;
            break;
        }
    if (!road) return *err = r.id.empty() ? "rl handles drag: no road has handles" : "rl handles drag: no handles for road " + r.id, false;
    const rh::RoadLayout L = rh::BuildLayout(*road, v);
    const int n = static_cast<int>(road->pts.size());
    switch (r.target) {
        case rh::Target::kPoint:
        case rh::Target::kRemove:
            if (r.index >= n) return *err = "rl handles drag: the road has " + std::to_string(n) + " points", false;
            if (!L.pts[static_cast<size_t>(r.index)].vis) return *err = "rl handles drag: point " + std::to_string(r.index) + " is not on screen", false;
            *x = L.pts[static_cast<size_t>(r.index)].x, *y = L.pts[static_cast<size_t>(r.index)].y;
            return true;
        case rh::Target::kGhost: {
            const int e = r.at_start ? 0 : 1;
            if (!L.ghost[e]) return *err = std::string("rl handles drag: no ghost at the ") + (r.at_start ? "start" : "end") + " (not open, or not on screen)", false;
            *x = L.ghost_px[e][0], *y = L.ghost_px[e][1];
            return true;
        }
        case rh::Target::kInsert: {
            if (r.index >= static_cast<int>(rh::SegmentCount(*road))) return *err = "rl handles drag insert: no segment " + std::to_string(r.index), false;
            rh::SegPx g;
            const rh::SegPath path(*road, static_cast<size_t>(r.index));
            if (!rh::SegmentPx(v, path.At(path.Lines() / 2), path.At(path.Lines() / 2 + 1), &g))
                return *err = "rl handles drag insert: segment " + std::to_string(r.index) + " is behind the camera", false;
            *x = (g.px[0] + g.px[2]) * 0.5f, *y = (g.px[1] + g.px[3]) * 0.5f;
            return true;
        }
        default: return *err = "rl handles drag: bad target", false;
    }
}

// Through the same press / motion / release path as the mouse, 30 ms per step (the real mouse is ignored meanwhile).
std::string ScriptedDrag(const rh::HRequest& r) {
    gz::View v;
    float x = 0, y = 0;
    std::string err;
    {
        std::lock_guard<std::mutex> l(g_m);
        if (!g_haveDrawView) return Err("rl handles drag: no view yet (level design on, a frame drawn)");
        if (g_drag.active) return Err("rl handles drag: a drag is running");
        v = g_drawView;
        if (!TargetPxLocked(r, v, &x, &y, &err)) return Err(err);
    }
    if (g_scripted.exchange(true)) return Err("rl handles drag: another scripted drag is running");
    Events evs;
    bool took = false;
    unsigned seq = 0;
    std::string op = "none";
    int index = -1;
    unsigned long long ev0 = 0;
    {
        std::lock_guard<std::mutex> l(g_m);
        g_mx = x, g_my = y, g_shift = r.shift;
        ev0 = g_n.events;
        const unsigned long long removes = g_n.removes;
        took = PressLocked(v, x, y, r.shift, &evs);
        seq = g_seq;
        if (g_drag.active) {
            op = rh::OpName(g_drag.op), index = g_drag.index;
        } else if (g_n.removes != removes) {
            op = "remove", index = r.index;
        }
    }
    Push(evs);
    evs.clear();
    if (took) {
        for (int i = 1; i <= r.steps; ++i) {
            Sleep(30);
            {
                std::lock_guard<std::mutex> l(g_m);
                if (!g_drag.active || g_drag.seq != seq) break;
                v = g_drawView;
                g_mx = x + r.dx * i / r.steps, g_my = y + r.dy * i / r.steps;
                MotionLocked(v, g_mx, g_my, r.alt, &evs);
            }
            Push(evs);
            evs.clear();
        }
        Sleep(30);
        if (!r.hold) {
            {
                std::lock_guard<std::mutex> l(g_m);
                if (g_drag.active && g_drag.seq == seq) ReleaseLocked(&evs);
            }
            Push(evs);
            evs.clear();
            std::unique_lock<std::mutex> l(g_m);
            g_done.wait_for(l, std::chrono::milliseconds(2000), [seq] { return !g_drag.active || g_drag.seq != seq; });
        }
    }
    g_scripted = false;
    char b[320];
    {
        std::lock_guard<std::mutex> l(g_m);
        const bool still = g_drag.active && g_drag.seq == seq && !r.hold;
        if (r.hold && g_drag.active && g_drag.seq == seq) {  // held: the drag runs on (the reply says so)
            snprintf(b, sizeof b, "{\"ok\":true,\"took_press\":true,\"op\":\"%s\",\"index\":%d,\"drag\":%u,\"held\":true,\"events\":%llu}", op.c_str(),
                     index, seq, g_n.events - ev0);
            return b;
        }
        if (still) FinishLocked(true, &evs);  // the ray of the last position never came back (game paused?): end where the point is
        snprintf(b, sizeof b,
                 "{\"ok\":%s,\"took_press\":%s,\"op\":\"%s\",\"index\":%d,\"drag\":%u,\"start\":[%.1f,%.1f],\"end\":[%.1f,%.1f],\"events\":%llu%s}",
                 took && !still ? "true" : "false", took ? "true" : "false", op.c_str(), index, seq, x, y, x + r.dx, y + r.dy, g_n.events - ev0,
                 still ? ",\"error\":\"the last terrain ray did not come back within 2 s (ended at the last known position)\""
                       : (took ? "" : ",\"error\":\"no handle at the press pixel\""));
    }
    Push(evs);
    return b;
}

}  // namespace

bool OnMouseFrame(const ld_select::MouseFrame& f, const gizmo::View* view) {
    if (g_scripted.load()) return f.lmb_pressed;  // a scripted drag owns the handles; a real press meanwhile is not a pick either
    Events evs;
    bool took = false;
    {
        std::lock_guard<std::mutex> l(g_m);
        if (view) g_mouseView = *view, g_haveMouseView = true;
        g_mx = f.x, g_my = f.y, g_shift = f.shift;
        if (g_drag.active) {
            took = f.lmb_pressed;
            if (f.rmb_pressed) {
                FinishLocked(false, &evs);
            } else if (!g_drag.releasing && view) {
                MotionLocked(*view, f.x, f.y, f.alt, &evs);  // the release position counts too
                // a drag ends whenever the button is not held (a release the frame loop missed must not leave it running)
                if (!f.lmb) ReleaseLocked(&evs);
            }
        } else if (f.lmb_pressed && f.inside && view) {
            const uint64_t t = Now();
            const bool dbl = !f.shift && rh::IsDouble(g_lastPressMs, g_lastPressX, g_lastPressY, t, f.x, f.y);
            g_lastPressMs = t, g_lastPressX = f.x, g_lastPressY = f.y;
            took = (dbl && UnjoinLocked(*view, f.x, f.y, &evs)) || PressLocked(*view, f.x, f.y, f.shift, &evs);
        }
    }
    Push(evs);
    return took;
}

bool OnEscape() {
    Events evs;
    bool had = false;
    {
        std::lock_guard<std::mutex> l(g_m);
        had = g_drag.active;
        FinishLocked(false, &evs);
    }
    Push(evs);
    return had;
}

bool OnDelete() {
    if (g_scripted.load()) return false;
    Events evs;
    bool took = false;
    {
        std::lock_guard<std::mutex> l(g_m);
        if (g_drag.active || g_roads.empty() || !g_haveMouseView) return false;
        const std::vector<rh::RoadLayout> lay = LayoutsLocked(g_mouseView);
        if (rh::HitTestView(g_roads, lay, g_mouseView, g_mx, g_my, false).kind != rh::HitKind::kPoint) return false;
        took = PressLocked(g_mouseView, g_mx, g_my, true, &evs);  // what Shift+click on the point does
    }
    Push(evs);
    return took;
}

void CancelDrag() { OnEscape(); }

bool Dragging() {
    std::lock_guard<std::mutex> l(g_m);
    return g_drag.active;
}

void Draw(gizmo::Canvas& canvas, const gizmo::View& view) {
    std::vector<rh::Road> roads;
    rh::Drag drag;
    float mx, my;
    bool shift;
    {
        std::lock_guard<std::mutex> l(g_m);
        g_drawView = view, g_haveDrawView = true;
        if (g_roads.empty() && !g_drag.active) return;
        roads = g_roads;
        drag = g_drag;
        mx = g_mx, my = g_my, shift = g_shift;
    }
    // drawn without the lock: the painter is the engine's (an SEH fault there must not leave the mutex held)
    rh::DrawHandles(canvas, roads, view, drag.active ? &drag : nullptr, ld_select::MouseMode() || g_scripted.load(), mx, my, shift);
}

std::string Command(const std::vector<std::string>& args) {
    rh::HRequest r;
    std::string err;
    if (!rh::ParseHandles(args, &r, &err)) return Err(err);
    switch (r.cmd) {
        case rh::HCmd::kSet: {
            std::lock_guard<std::mutex> l(g_m);
            ++g_n.sets;
            bool deferred = false, stale = false;
            if (g_drag.active && g_drag.road == r.road.id) {
                g_deferred.erase(std::remove_if(g_deferred.begin(), g_deferred.end(), [&](const Deferred& d) { return d.id == r.road.id; }), g_deferred.end());
                g_deferred.push_back(Deferred{r.road.id, false, r});
                ++g_n.deferred;
                deferred = true;
            } else if (!SetLocked(r, &stale, &err)) {
                return Err(err);
            }
            if (!g_loggedFirst) {
                g_loggedFirst = true;
                LOG("live_roads: handles: first road with handles: %s (%zu points)", r.road.id.c_str(), r.road.pts.size());
            }
            return "{\"ok\":true,\"road\":" + game_jobs::Quote(r.road.id) + ",\"n\":" + std::to_string(r.road.pts.size()) + ",\"roads\":" +
                   std::to_string(g_roads.size()) + ",\"deferred\":" + (deferred ? "true" : "false") + ",\"stale\":" + (stale ? "true" : "false") + "}";
        }
        case rh::HCmd::kClear: {
            Events evs;
            size_t n = 0;
            {
                std::lock_guard<std::mutex> l(g_m);
                if (g_drag.active && (r.id.empty() || r.id == g_drag.road)) FinishLocked(false, &evs);  // the editor dropped the road: no edit
                g_deferred.erase(std::remove_if(g_deferred.begin(), g_deferred.end(), [&](const Deferred& d) { return r.id.empty() || d.id == r.id; }),
                                 g_deferred.end());
                n = RemoveLocked(r.id);
            }
            Push(evs);
            return "{\"ok\":true,\"cleared\":" + std::to_string(n) + ",\"cancelled\":" + (evs.empty() ? "false" : "true") + "}";
        }
        case rh::HCmd::kWarn: {
            std::lock_guard<std::mutex> l(g_m);
            for (rh::Road& q : g_roads) {
                if (q.id == r.id) {
                    q.warn = r.warn;
                    return std::string("{\"ok\":true,\"road\":") + game_jobs::Quote(r.id) + ",\"warn\":" + (r.warn.on ? "true" : "false") + "}";
                }
            }
            return Err("rl handles warn: no handles for road " + r.id);
        }
        case rh::HCmd::kGet: {
            std::lock_guard<std::mutex> l(g_m);
            return GetLocked();
        }
        case rh::HCmd::kHit: {
            std::lock_guard<std::mutex> l(g_m);
            return HitCommandLocked(r);
        }
        case rh::HCmd::kDrag: return ScriptedDrag(r);
        case rh::HCmd::kCancel: {
            const bool had = OnEscape();
            return std::string("{\"ok\":true,\"cancelled\":") + (had ? "true" : "false") + "}";
        }
    }
    return Err(rh::HandlesUsage());
}

}  // namespace jc3mod::features::live_roads_handles
