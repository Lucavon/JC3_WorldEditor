// In-game click-to-place, see place_tool.h. Threads: the camera thread (key edges, wheel, mouse frames: short critical sections), the
// render thread (Draw: holds the lock while it draws, nothing blocking inside) and one worker (the picks, which are game-thread jobs that
// block, the carried object's moves, the events to the editor).
#include "features/place_tool.h"

#include <Windows.h>

#include <algorithm>
#include <atomic>
#include <chrono>
#include <condition_variable>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <deque>
#include <mutex>
#include <thread>

#include "config.h"
#include "features/editor_link_server.h"
#include "features/level_design.h"
#include "features/live_objects.h"
#include "features/place_tool_math.h"
#include "features/sel_state.h"
#include "features/ui_hd.h"
#include "log.h"

namespace jc3mod::features::place_tool {
namespace {

namespace pl = jc3mod::place;

enum class Phase { kIdle, kPlace, kCarry };

struct Ghost {
    bool valid = false;
    float hit[3] = {}, origin[3] = {}, normal[3] = {0, 1, 0};
    pl::Euler e;
    char kind[12] = "";
    float scale = 1.0f;  // the brush's random size of a prop (1 = as it is)
};

struct Recent {  // a model just placed: drawn green for a moment
    float m[16];
    float box[6];
    uint64_t at;
};

std::mutex g_m;
std::condition_variable g_wake;
bool g_workerStarted = false;

// panel
bool g_panel = false, g_focus = false;
pl::TextField g_search;
bool g_recentTab = false;
std::vector<std::string> g_cats;
int g_cat = -1;  // index into g_cats, -1 = all
int g_kbRow = -1;  // the row the arrow keys are on (Enter picks it), -1 = none
std::vector<pl::Entry> g_list;
int g_total = 0, g_offset = 0;
unsigned g_querySeq = 0, g_shownSeq = 0, g_listVer = 0;
uint64_t g_queryDue = 0;   // GetTickCount64 when a debounced query is sent (0 = none)
bool g_queryNow = false;
std::string g_pendingKey;  // `place pick KEY`: the next list that holds it supplies the box
int g_panelRows = 8;
uint64_t g_openedAt = 0;  // when the panel opened (the "no answer" hint)

// what is placed / carried
Phase g_phase = Phase::kIdle;
pl::Entry g_cur;
float g_yaw = 0;
bool g_align = false, g_scatter = false, g_random = false, g_brush = false;
struct Stroke {  // the scatter brush: the left button is down, the worker adds objects around the cursor, the release sends them
    bool active = false;
    std::vector<Ghost> items;
    uint64_t last = 0;
} g_stroke;
bool g_suppressed = false;
Ghost g_ghost;
uint64_t g_ghostAt = 0;
int g_placed = 0;
std::deque<Recent> g_recent;
std::vector<pl::LinePoint> g_line;  // the road being drawn, as the editor sends it (`place line`)
bool RoadLocked() { return g_cur.kind == "road"; }  // the picked entry is a road type: clicks are its points (g_m held)

// cursor
bool g_virtual = false;
float g_vu = 0.5f, g_vv = 0.5f;
float g_cx = -1, g_cy = -1, g_cu = 0.5f, g_cv = 0.5f;
bool g_inside = false, g_ctrl = false, g_shift = false, g_alt = false;
int g_w = 1920, g_h = 1080;
float g_viewFov = 1.0f;
std::atomic<float> g_u{2.0f};  // font pixel size of the last Draw

// carry
struct Carry {
    bool active = false, waiting = false;
    bool cache = false;  // waiting for the gizmo's read of the selection (a prefab's parts are read one by one), not for a new selection
    uint64_t wait_until = 0;
    unsigned wait_version = 0;
    std::vector<std::string> oids;
    float start[3] = {}, offset[3] = {}, pivot[3] = {};
    std::string name;
    bool have_offset = false;
} g_carry;

enum class Act { kNone, kPlace, kGrab, kDrop, kCancelCarry, kQuery, kAdd, kStrokeEnd };
struct Action {
    Act a = Act::kNone;
    float v[4] = {};
};
std::deque<Action> g_actions;

uint64_t Now() { return GetTickCount64(); }

Config::PlaceTool Cfg() { return config::Get().place_tool; }  // by value: config::Get() hands out a copy

std::string F3(float v) {
    char b[32];
    snprintf(b, sizeof b, "%.3f", v);
    return b;
}

void Wake() { g_wake.notify_all(); }

void Push(Action a) {
    {
        std::lock_guard<std::mutex> l(g_m);
        if (g_actions.size() < 32) g_actions.push_back(a);
    }
    Wake();
}

namespace hd = jc3mod::features::ui_hd;

// A short message: a toast layer of the high-resolution UI, or (without ui_hd) the icon bar's own notice line in capitals.
std::mutex g_toastM;
std::string g_toast;
uint64_t g_toastUntil = 0;
uint32_t g_toastVer = 0;

std::string Upper(std::string s);

void Say(const std::string& text, int ms = 2500) {
    if (hd::Ready()) {
        std::lock_guard<std::mutex> l(g_toastM);
        g_toast = text, g_toastUntil = GetTickCount64() + static_cast<uint64_t>(ms), ++g_toastVer;
    } else {
        ld_select::Notice(Upper(text).c_str(), ms);
    }
}

void Event(const std::string& json) { editor_link::PushEvent(json); }

std::string StateEvent(bool on) { return std::string("{\"ev\":\"place\",\"act\":\"state\",\"on\":") + (on ? "1" : "0") + "}"; }

// --- the panel / state helpers (g_m held) ------------------------------------------------------------------------------------

std::string CatName() { return g_cat >= 0 && g_cat < static_cast<int>(g_cats.size()) ? g_cats[static_cast<size_t>(g_cat)] : std::string(); }

void QueryLocked(bool now) {
    g_queryNow = g_queryNow || now;
    g_queryDue = now ? 1 : Now() + 220;
    Wake();
}

void OpenPanelLocked() {
    g_pendingKey.clear();  // a `place pick KEY` nobody answered must not turn the next page into a pick
    if (!g_panel) {
        g_panel = true;
        g_openedAt = GetTickCount64();
        g_search.s.clear();  // a new pick starts from the categories, not from the last search
        g_cat = -1;
        g_recentTab = false;
        g_kbRow = -1;
        QueryLocked(true);
        g_offset = 0;
    }
    g_focus = true;
    ld_select::RequestMouseMode();
}

void ClosePanelLocked() {
    g_panel = false;
    g_focus = false;
}

void EndLocked(bool notify) {
    const bool was = g_phase != Phase::kIdle;
    g_pendingKey.clear();
    if (g_phase != Phase::kCarry) live_objects::SetPickSkipTrees(false);
    g_phase = Phase::kIdle;
    g_ghost.valid = false;
    g_stroke = Stroke();  // a stroke that was not released is dropped
    g_line.clear();
    g_actions.erase(std::remove_if(g_actions.begin(), g_actions.end(), [](const Action& a) { return a.a == Act::kPlace; }), g_actions.end());
    if (was && notify) Event(StateEvent(false));
}

void StartPlaceLocked(const pl::Entry& e) {
    g_cur = e;
    g_phase = Phase::kPlace;
    g_ghost.valid = false;
    g_line.clear();
    live_objects::SetPickSkipTrees(true);
    ClosePanelLocked();
    g_placed = 0;
    ld_select::RequestMouseMode();
    Event("{\"ev\":\"place\",\"act\":\"pick\",\"key\":\"" + sel::Esc(e.key) + "\"}");
    Event(StateEvent(true));
    LOG("place_tool: placing %s", e.key.c_str());
}

std::string Stem(const std::string& key) {
    size_t a = key.find_last_of('/');
    std::string s = a == std::string::npos ? key : key.substr(a + 1);
    const size_t d = s.find_last_of('.');
    if (d != std::string::npos) s.resize(d);
    return s;
}

std::string Upper(std::string s) {
    for (char& c : s) c = static_cast<char>(toupper(static_cast<unsigned char>(c)));
    return s;
}

// --- picking (worker) ----------------------------------------------------------------------------------------------------------

struct Hit {
    bool ok = false;
    float pos[3] = {}, n[3] = {0, 1, 0};
    char kind[12] = "";
    float dist = 0;
};

Hit DoPick(float u, float v) {
    Hit h;
    char us[32], vs[32];
    snprintf(us, sizeof us, "%.5f", u);
    snprintf(vs, sizeof vs, "%.5f", v);
    const std::string r = live_objects::Handle({"pick", us, vs});
    bool ok = false, hit = false;
    if (!sel::JsonBool(r, "ok", &ok) || !ok || !sel::JsonBool(r, "hit", &hit) || !hit) return h;
    if (!sel::JsonFloats(r, "pos", 3, h.pos)) return h;
    if (!sel::JsonFloats(r, "normal", 3, h.n)) h.n[0] = h.n[2] = 0, h.n[1] = 1;
    std::string kind;
    sel::JsonString(r, "kind", &kind);
    snprintf(h.kind, sizeof h.kind, "%s", kind.c_str());
    const size_t dp = r.find("\"dist\":");  // (JsonFloats reads arrays only)
    if (dp != std::string::npos) h.dist = static_cast<float>(atof(r.c_str() + dp + 7));
    h.ok = std::isfinite(h.pos[0]) && std::isfinite(h.pos[1]) && std::isfinite(h.pos[2]);
    return h;
}

// Snap steps (m, degrees) of the modifier keys: the level design gizmo's (Shift / Ctrl / both).
void SnapSteps(bool ctrl, bool shift, float* move, float* rot) {
    const auto& c = config::Get().level_design;
    const float* s = ctrl && shift ? c.snap_both : (shift ? c.snap_shift : (ctrl ? c.snap_ctrl : nullptr));
    *move = s ? s[0] : 0.0f;
    *rot = s ? s[1] : 0.0f;
}

// The ghost for a hit under the current settings (g_m held for the settings; the caller passes copies).
Ghost MakeGhost(const Hit& h, const pl::Entry& cur, float yaw, bool align, bool ctrl, bool shift) {
    Ghost g;
    float mv, rt;
    SnapSteps(ctrl, shift, &mv, &rt);
    memcpy(g.hit, h.pos, sizeof g.hit);
    memcpy(g.normal, h.n, sizeof g.normal);
    snprintf(g.kind, sizeof g.kind, "%s", h.kind);
    if (mv > 0) {
        g.hit[0] = pl::SnapTo(g.hit[0], mv);
        g.hit[2] = pl::SnapTo(g.hit[2], mv);
    }
    float y = yaw;
    if (rt > 0) y = pl::Wrap360(pl::SnapTo(y, rt));
    g.e.yaw = y;
    if (align) pl::AlignToNormal(h.n, y, Cfg().max_tilt, &g.e);
    pl::OriginForHit(cur, g.e, g.hit, g.origin);
    g.valid = true;
    return g;
}

std::string ItemJson(const Ghost& g) {
    char b[440];
    snprintf(b, sizeof b, "{\"pos\":[%.3f,%.3f,%.3f],\"yaw\":%.2f,\"tilt\":%.2f,\"roll\":%.2f,\"hit\":[%.3f,%.3f,%.3f],\"kind\":\"%s\",\"scale\":%.3f}", g.origin[0],
             g.origin[1], g.origin[2], g.e.yaw, g.e.tilt, g.e.roll, g.hit[0], g.hit[1], g.hit[2], g.kind, g.scale);
    return b;
}

void RememberRecent(const Ghost& g, const pl::Entry& e) {
    Recent r;
    pl::PoseMatrix(g.e, g.origin, r.m);
    if (e.has_box) memcpy(r.box, e.box, sizeof r.box);
    else pl::DefaultBox(r.box);
    r.at = Now();
    g_recent.push_back(r);
    while (g_recent.size() > 24) g_recent.pop_front();
}

// One click: the ghost (and, with scatter, more around it) goes to the editor as ONE add event = one undo step.
void DoPlace() {
    Ghost first;
    pl::Entry cur;
    bool align, scatter, random_turn;
    float fov, vw, vh;
    float cu, cv;
    {
        std::lock_guard<std::mutex> l(g_m);
        if (g_phase != Phase::kPlace || !g_ghost.valid) {
            return;
        }
        first = g_ghost, cur = g_cur, align = g_align, scatter = g_scatter, random_turn = g_random;
        if (RoadLocked()) align = scatter = random_turn = false;  // one point per click
        fov = g_viewFov, vw = static_cast<float>(g_w), vh = static_cast<float>(g_h);
        cu = g_virtual ? g_vu : g_cu, cv = g_virtual ? g_vv : g_cv;
    }
    if (random_turn) {  // every one faces a random way (the ghost's own turn is for aiming)
        Hit h;
        h.ok = true;
        memcpy(h.pos, first.hit, sizeof h.pos);
        memcpy(h.n, first.normal, sizeof h.n);
        snprintf(h.kind, sizeof h.kind, "%s", first.kind);
        pl::Rng r0(static_cast<uint32_t>(GetTickCount64() & 0xffffffffu) | 1u);
        first = MakeGhost(h, cur, r0.Unit() * 360.0f, align, false, false);
    }
    std::vector<Ghost> all{first};
    int tried = 0, missed = 0, off = 0;
    float scatter_dist = 0;
    if (scatter) {
        // a prefab copy costs the editor 0.3-0.5 s (prefab.py); a scatter of 20 would stall it for ten seconds
        const int count = cur.kind == "prefab" ? std::min(std::max(2, Cfg().scatter_count), 4) : std::max(2, Cfg().scatter_count);
        const float radius = Cfg().scatter_radius;
        // pixels per metre at the hit: the ghost does not keep the pick's distance, so ask once more for it
        const Hit centre = DoPick(cu, cv);
        const float d = std::max(2.0f, centre.ok && centre.dist > 0 ? centre.dist : 20.0f);
        gizmo::View vw3;
        if (ld_select::ViewFor(static_cast<int>(vw), static_cast<int>(vh), &vw3)) fov = vw3.fov_v;  // the camera of the last frame (no mouse frames with a virtual cursor)
        const float px_per_m = (vh * 0.5f / std::tan(std::max(0.05f, fov) * 0.5f)) / d;
        pl::Rng rng(static_cast<uint32_t>(GetTickCount64() & 0xffffffffu) | 1u);
        scatter_dist = d;
        for (int i = 1; i < count; ++i) {
            float dx, dz;
            pl::DiscPoint(rng, radius, &dx, &dz);
            // the offset is taken in screen space around the cursor (right / down), so each model lands on whatever surface is there
            const float du = dx * px_per_m / vw, dv = dz * px_per_m / vh;
            const float u = cu + du, v = cv + dv;
            if (u < 0.01f || u > 0.99f || v < 0.01f || v > 0.99f) {
                ++off;
                continue;
            }
            ++tried;
            const Hit h = DoPick(u, v);
            if (!h.ok) {
                ++missed;
                continue;
            }
            Ghost g = MakeGhost(h, cur, rng.Unit() * 360.0f, align, false, false);
            all.push_back(g);
        }
    }
    if (scatter) LOG("place_tool: scatter: %d picks, %d missed, %d off screen, %zu placed (centre dist %.1f m, fov %.3f, view %.0fx%.0f)", tried, missed, off, all.size(), scatter_dist, fov, vw, vh);
    std::string items;
    for (size_t i = 0; i < all.size(); ++i) items += (i ? "," : "") + ItemJson(all[i]);
    Event("{\"ev\":\"place\",\"act\":\"add\",\"kind\":\"" + sel::Esc(cur.kind) + "\",\"key\":\"" + sel::Esc(cur.key) + "\",\"items\":[" + items + "]}");
    if (cur.kind == "road") return;  // (the editor answers with the line)
    {
        std::lock_guard<std::mutex> l(g_m);
        for (const Ghost& g : all) RememberRecent(g, cur);
        g_placed += static_cast<int>(all.size());
    }
    LOG("place_tool: placed %zu x %s at (%.2f %.2f %.2f)", all.size(), cur.key.c_str(), first.origin[0], first.origin[1], first.origin[2]);
    Say(all.size() > 1 ? "Placed " + std::to_string(all.size()) + " x " + (cur.label.empty() ? Stem(cur.key) : cur.label) : "Placed " + (cur.label.empty() ? Stem(cur.key) : cur.label), 1500);
}

// --- the scatter brush (worker) --------------------------------------------------------------------------------------------------

// One dab of a stroke around the cursor's hit: tops the neighbourhood up to the density with objects that land on the surface under their own
// screen point (the same picks as the click scatter: sculpted ground, rocks, roofs), pass the slope limit and keep the spacing to every object of
// the stroke. A dab that finds the density already there adds nothing, so how often dabs run does not matter.
void BrushDab() {
    Ghost centre;
    pl::Entry cur;
    bool align;
    float fov, vw, vh, cu, cv, yaw0;
    std::vector<Ghost> have;
    {
        std::lock_guard<std::mutex> l(g_m);
        if (!g_stroke.active || g_phase != Phase::kPlace || !g_ghost.valid) return;
        centre = g_ghost, cur = g_cur, align = g_align, yaw0 = g_yaw;
        fov = g_viewFov, vw = static_cast<float>(g_w), vh = static_cast<float>(g_h);
        cu = g_virtual ? g_vu : g_cu, cv = g_virtual ? g_vv : g_cv;
        have = g_stroke.items;
        g_stroke.last = Now();
    }
    const Config::PlaceTool c = Cfg();
    const bool prefab = cur.kind == "prefab";
    if (static_cast<int>(have.size()) >= (prefab ? c.brush_max_prefab : c.brush_max)) return;
    const float r = c.brush_radius;
    const float target = c.brush_density * 3.14159265f * r * r / 100.0f;
    int near_n = 0;
    for (const Ghost& g : have) {
        const float dx = g.hit[0] - centre.hit[0], dz = g.hit[2] - centre.hit[2];
        if (dx * dx + dz * dz <= r * r) ++near_n;
    }
    const float need = target - static_cast<float>(near_n);
    if (need < 0.5f) return;
    const int tries = std::min(40, static_cast<int>(std::ceil(need * 2.5f)));
    const Hit c0 = DoPick(cu, cv);
    const float d = std::max(2.0f, c0.ok && c0.dist > 0 ? c0.dist : 20.0f);
    gizmo::View v3;
    if (ld_select::ViewFor(static_cast<int>(vw), static_cast<int>(vh), &v3)) fov = v3.fov_v;
    const float px_per_m = (vh * 0.5f / std::tan(std::max(0.05f, fov) * 0.5f)) / d;
    pl::Rng rng(static_cast<uint32_t>(GetTickCount64() & 0xffffffffu) | 1u);
    const float min_ny = std::cos(c.brush_max_slope * 3.14159265f / 180.0f);
    std::vector<Ghost> fresh;
    for (int i = 0; i < tries; ++i) {
        float dx, dz;
        pl::DiscPoint(rng, r, &dx, &dz);
        const float u = cu + dx * px_per_m / vw, v = cv + dz * px_per_m / vh;
        if (u < 0.01f || u > 0.99f || v < 0.01f || v > 0.99f) continue;
        const Hit h = DoPick(u, v);
        if (!h.ok || h.n[1] < min_ny) continue;
        bool clear = true;
        for (const std::vector<Ghost>* set : {&have, &fresh}) {
            for (const Ghost& g : *set) {
                const float ex = g.hit[0] - h.pos[0], ez = g.hit[2] - h.pos[2];
                if (ex * ex + ez * ez < c.brush_spacing * c.brush_spacing) clear = false;
            }
        }
        if (!clear) continue;
        Ghost g = MakeGhost(h, cur, c.brush_random_yaw ? rng.Unit() * 360.0f : yaw0, align, false, false);
        if (!prefab && c.brush_scale_max > c.brush_scale_min) {  // a few sizes only: every distinct size is a model bundle the game has to load
            const int steps = std::max(1, c.brush_scale_steps);
            const int k = steps > 1 ? std::min(steps - 1, static_cast<int>(rng.Unit() * steps)) : 0;
            g.scale = c.brush_scale_min + (steps > 1 ? (c.brush_scale_max - c.brush_scale_min) * static_cast<float>(k) / static_cast<float>(steps - 1) : 0.0f);
        }
        fresh.push_back(g);
    }
    if (fresh.empty()) return;
    std::lock_guard<std::mutex> l(g_m);
    if (!g_stroke.active) return;
    const size_t cap = static_cast<size_t>(prefab ? c.brush_max_prefab : c.brush_max);
    for (const Ghost& g : fresh) {
        if (g_stroke.items.size() >= cap) break;
        g_stroke.items.push_back(g);
    }
}

// The button was released: the stroke goes to the editor as ONE add event (one undo step).
void StrokeCommit() {
    std::vector<Ghost> all;
    pl::Entry cur;
    {
        std::lock_guard<std::mutex> l(g_m);
        all.swap(g_stroke.items);
        g_stroke.active = false;
        cur = g_cur;
    }
    if (all.empty()) return;
    std::string items;
    for (size_t i = 0; i < all.size(); ++i) items += (i ? "," : "") + ItemJson(all[i]);
    Event("{\"ev\":\"place\",\"act\":\"add\",\"kind\":\"" + sel::Esc(cur.kind) + "\",\"key\":\"" + sel::Esc(cur.key) + "\",\"items\":[" + items + "]}");
    {
        std::lock_guard<std::mutex> l(g_m);
        for (size_t i = 0; i < all.size() && i < 24; ++i) RememberRecent(all[all.size() - 1 - i], cur);
        g_placed += static_cast<int>(all.size());
    }
    LOG("place_tool: brush stroke: %zu x %s", all.size(), cur.key.c_str());
    Say("Painted " + std::to_string(all.size()) + " x " + (cur.label.empty() ? Stem(cur.key) : cur.label), 1800);
}

// --- carry (worker) -------------------------------------------------------------------------------------------------------------

void CarryEnd(bool commit) {
    Carry c;
    {
        std::lock_guard<std::mutex> l(g_m);
        if (!g_carry.active) return;
        c = g_carry;
        g_carry = Carry();
        if (g_phase == Phase::kCarry) g_phase = Phase::kIdle;
        g_ghost.valid = false;
    }
    live_objects::SetPickIgnore({});
    live_objects::SetPickSkipTrees(false);
    float pivot[3];
    std::vector<std::string> oids;
    std::string why;
    ld_select::CarryTarget(&oids, pivot, &why);
    if (commit) {
        const float z[3] = {0, 0, 0};
        ld_select::MoveSelectionBy(z, "end");
        LOG("place_tool: dropped %s at (%.2f %.2f %.2f)", c.name.c_str(), pivot[0], pivot[1], pivot[2]);
        Say("Dropped (Ctrl+Z undoes it)", 1800);
    } else {
        const float d[3] = {c.start[0] - pivot[0], c.start[1] - pivot[1], c.start[2] - pivot[2]};
        ld_select::MoveSelectionBy(d, "cancel");
        Say("Cancelled", 1200);
    }
    Event(StateEvent(false));
}

void CarryBegin() {
    std::vector<std::string> oids;
    float pivot[3];
    std::string why;
    float cu, cv;
    {
        std::lock_guard<std::mutex> l(g_m);
        cu = g_virtual ? g_vu : g_cu, cv = g_virtual ? g_vv : g_cv;
    }
    if (!ld_select::CarryTarget(&oids, pivot, &why)) {
        const sel::State s = ld_select::Snapshot();
        if (s.Empty()) {  // nothing selected: select what is under the cursor, the carry starts when the editor answers
            ld_select::PickSelect(cu, cv);
            std::lock_guard<std::mutex> l(g_m);
            g_carry = Carry();
            g_carry.waiting = true;
            g_carry.wait_until = Now() + 3000;
            g_carry.wait_version = s.version;
            Say("Selecting...", 1500);
            return;
        }
        LOG("place_tool: cannot carry: %s", why.c_str());
        if (!ld_select::CarryReady()) {  // selected, but the gizmo has not finished reading it (a prefab with many parts): carry as soon as it has
            std::lock_guard<std::mutex> l(g_m);
            g_carry = Carry();
            g_carry.waiting = g_carry.cache = true;
            g_carry.wait_until = Now() + 6000;
            g_carry.wait_version = s.version;
            LOG("place_tool: the selection is not read yet: waiting");
            return;
        }
        Say("Cannot carry: " + why, 3000);
        return;
    }
    const sel::State s = ld_select::Snapshot();
    live_objects::SetPickIgnore(oids);
    live_objects::SetPickSkipTrees(true);
    const Hit h = DoPick(cu, cv);
    std::lock_guard<std::mutex> l(g_m);
    g_phase = Phase::kCarry;
    g_carry = Carry();
    g_carry.active = true;
    g_carry.oids = oids;
    memcpy(g_carry.start, pivot, sizeof pivot);
    memcpy(g_carry.pivot, pivot, sizeof pivot);
    if (h.ok) {
        for (int i = 0; i < 3; ++i) g_carry.offset[i] = pivot[i] - h.pos[i];
        g_carry.have_offset = true;
    }
    g_carry.name = s.Primary() && !s.Primary()->name.empty() ? s.Primary()->name : (oids.empty() ? "object" : oids[0]);
    g_ghost.valid = false;
    ClosePanelLocked();
    ld_select::RequestMouseMode();
    Event(StateEvent(true));
    LOG("place_tool: carrying %s", g_carry.name.c_str());
}

void CarryStep() {
    float cu, cv, mv, rt;
    bool ctrl, shift;
    Carry c;
    {
        std::lock_guard<std::mutex> l(g_m);
        if (!g_carry.active) return;
        c = g_carry;
        cu = g_virtual ? g_vu : g_cu, cv = g_virtual ? g_vv : g_cv;
        ctrl = g_ctrl, shift = g_shift;
    }
    SnapSteps(ctrl, shift, &mv, &rt);
    const Hit h = DoPick(cu, cv);
    if (!h.ok) return;
    std::vector<std::string> oids;
    float pivot[3];
    std::string why;
    if (!ld_select::CarryTarget(&oids, pivot, &why)) return;
    if (!c.have_offset) {
        for (int i = 0; i < 3; ++i) c.offset[i] = pivot[i] - h.pos[i];
        std::lock_guard<std::mutex> l(g_m);
        memcpy(g_carry.offset, c.offset, sizeof c.offset);
        g_carry.have_offset = true;
    }
    float target[3] = {h.pos[0] + c.offset[0], h.pos[1] + c.offset[1], h.pos[2] + c.offset[2]};
    if (mv > 0) {
        target[0] = pl::SnapTo(target[0], mv);
        target[2] = pl::SnapTo(target[2], mv);
    }
    const float d[3] = {target[0] - pivot[0], target[1] - pivot[1], target[2] - pivot[2]};
    if (std::fabs(d[0]) + std::fabs(d[1]) + std::fabs(d[2]) > 0.004f) ld_select::MoveSelectionBy(d, "drag");
    std::lock_guard<std::mutex> l(g_m);
    memcpy(g_carry.pivot, target, sizeof target);
    Ghost& g = g_ghost;
    g = Ghost();
    memcpy(g.hit, h.pos, sizeof g.hit);
    g.valid = true;
    snprintf(g.kind, sizeof g.kind, "%s", h.kind);
}

// --- worker -----------------------------------------------------------------------------------------------------------------------

void SendQuery() {
    std::string q, cat;
    bool recent;
    int off, lim;
    unsigned seq;
    std::string key;
    {
        std::lock_guard<std::mutex> l(g_m);
        q = g_search.s, cat = CatName(), recent = g_recentTab, off = g_offset, lim = g_panelRows;
        seq = ++g_querySeq;
        key = g_pendingKey;
        g_queryDue = 0;
        g_queryNow = false;
    }
    char b[96];
    snprintf(b, sizeof b, "\",\"seq\":%u,\"recent\":%d,\"off\":%d,\"lim\":%d", seq, recent ? 1 : 0, off, lim);
    Event("{\"ev\":\"place\",\"act\":\"query\",\"q\":\"" + sel::Esc(q) + "\",\"cat\":\"" + sel::Esc(cat) + "\",\"key\":\"" + sel::Esc(key) + b + "}");
}

std::atomic<bool> g_stop{false}, g_workerDone{false};

void Worker() {
    while (!g_stop.load()) {
        Phase ph;
        bool over_ui;
        bool want_query = false;
        std::deque<Action> acts;
        bool carry_waiting = false;
        {
            std::unique_lock<std::mutex> l(g_m);
            g_wake.wait_for(l, std::chrono::milliseconds(30));
            ph = g_phase;
            over_ui = g_panel;
            acts.swap(g_actions);
            const uint64_t now = Now();
            if (g_panel && (g_queryNow || (g_queryDue && now >= g_queryDue))) want_query = true;
            carry_waiting = g_carry.waiting;
            if (g_suppressed || !Cfg().enabled) {  // gate off (live ini) or another tool owns the input: nothing runs, the thread just waits
                acts.clear();
                want_query = false;
                ph = Phase::kIdle, carry_waiting = false;
            }
        }
        if (want_query) SendQuery();
        for (const Action& a : acts) {
            switch (a.a) {
                case Act::kPlace: DoPlace(); break;
                case Act::kStrokeEnd: StrokeCommit(); break;
                case Act::kGrab: CarryBegin(); break;
                case Act::kDrop: CarryEnd(true); break;
                case Act::kCancelCarry: CarryEnd(false); break;
                default: break;
            }
        }
        if (carry_waiting) {  // the selection the click asked for has arrived (or not)
            const sel::State s = ld_select::Snapshot();
            bool begin = false, giveup = false, was_cache = false;
            {
                std::lock_guard<std::mutex> l(g_m);
                if (g_carry.waiting) {
                    if (g_carry.cache ? (s.version == g_carry.wait_version && ld_select::CarryReady()) : (s.version != g_carry.wait_version && !s.Empty())) begin = true;
                    else if (Now() > g_carry.wait_until) giveup = true;
                    was_cache = g_carry.cache;
                    if (begin || giveup) g_carry = Carry();
                }
            }
            if (begin) CarryBegin();
            if (giveup) Say(was_cache ? "Cannot carry: the selection could not be read" : "Nothing there to pick up", 2000);
        }
        if (ph == Phase::kCarry) {
            CarryStep();
        } else if (ph == Phase::kPlace && !over_ui) {
            float u, v;
            bool inside;
            {
                std::lock_guard<std::mutex> l(g_m);
                u = g_virtual ? g_vu : g_cu, v = g_virtual ? g_vv : g_cv;
                inside = g_virtual || g_inside;
            }
            if (inside) {
                const Hit h = DoPick(u, v);
                std::lock_guard<std::mutex> l(g_m);
                if (g_phase == Phase::kPlace) {
                    if (h.ok) {
                        g_ghost = MakeGhost(h, g_cur, g_yaw, g_align && !RoadLocked(), g_ctrl, g_shift);
                        g_ghostAt = Now();
                    } else {
                        g_ghost.valid = false;
                    }
                }
            }
            bool dab = false;
            {
                std::lock_guard<std::mutex> l(g_m);
                dab = g_stroke.active && Now() - g_stroke.last >= 60;
            }
            if (dab) BrushDab();
        }
    }
    g_workerDone = true;
}

void EnsureWorker() {
    std::lock_guard<std::mutex> l(g_m);
    if (g_workerStarted) return;
    g_workerStarted = true;
    std::thread(Worker).detach();
}

bool Active() { return Cfg().enabled && level_design::IsOn() && !g_suppressed; }

// --- toolbox strip (bottom centre) -----------------------------------------------------------------------------------------------

enum StripBtn { kBtnPlace, kBtnGrab, kBtnAlign, kBtnScatter, kBtnRandom, kBtnBrush, kBtnEnd, kBtnCount };
struct Strip {
    float r[kBtnCount][4];
    bool shown[kBtnCount];
    const char* text[kBtnCount];
    float x0, y0, x1, y1;
};

Strip MakeStrip(float w, float h, float u, Phase ph, char* keybuf) {  // (g_m held)
    Strip s{};
    snprintf(keybuf, 16, "%c", Cfg().key > 32 && Cfg().key < 127 ? Cfg().key : 'O');
    static char t0[24];
    snprintf(t0, sizeof t0, "PLACE (%s)", keybuf);
    s.text[kBtnPlace] = t0, s.text[kBtnGrab] = "GRAB (G)", s.text[kBtnAlign] = "ALIGN (N)", s.text[kBtnScatter] = "SCATTER (X)", s.text[kBtnRandom] = "RANDOM TURN (T)", s.text[kBtnBrush] = "BRUSH (P)", s.text[kBtnEnd] = "DONE (ESC)";
    s.shown[kBtnPlace] = s.shown[kBtnGrab] = ph == Phase::kIdle;
    s.shown[kBtnAlign] = s.shown[kBtnScatter] = s.shown[kBtnRandom] = s.shown[kBtnBrush] = ph == Phase::kPlace && !RoadLocked();
    s.shown[kBtnEnd] = ph != Phase::kIdle;
    const float cw = 6 * u, pad = 4 * u, bh = 7 * u + 2 * pad;
    float total = 0;
    for (int i = 0; i < kBtnCount; ++i) {
        if (s.shown[i]) total += static_cast<float>(strlen(s.text[i])) * cw + 2 * pad + pad;
    }
    float x = (w - total) * 0.5f;
    const float y = h - bh - 10 * u;
    s.x0 = x - pad, s.y0 = y - pad, s.y1 = y + bh + pad;
    for (int i = 0; i < kBtnCount; ++i) {
        if (!s.shown[i]) continue;
        const float bw = static_cast<float>(strlen(s.text[i])) * cw + 2 * pad;
        s.r[i][0] = x, s.r[i][1] = y, s.r[i][2] = x + bw, s.r[i][3] = y + bh;
        x += bw + pad;
    }
    s.x1 = x;
    return s;
}

int StripHit(const Strip& s, float x, float y) {
    for (int i = 0; i < kBtnCount; ++i) {
        if (s.shown[i] && pl::In4(s.r[i], x, y)) return i;
    }
    return -1;
}

bool OverStrip(const Strip& s, float x, float y) { return x >= s.x0 && x < s.x1 + 4 && y >= s.y0 && y < s.y1; }

// --- actions of the UI (g_m held) --------------------------------------------------------------------------------------------------

void PickRowLocked(int row) {
    if (row < 0 || row >= static_cast<int>(g_list.size())) return;
    const pl::Entry& e = g_list[static_cast<size_t>(row)];
    if (e.kind == "cat") {  // a category row (the editor's default view): open that category
        const std::string name = e.key.substr(4);
        int at = -1;
        for (size_t i = 0; i < g_cats.size(); ++i) {
            if (g_cats[i] == name) at = static_cast<int>(i);
        }
        if (at < 0) {
            g_cats.push_back(name);
            at = static_cast<int>(g_cats.size()) - 1;
        }
        g_cat = at, g_recentTab = false, g_offset = 0, g_kbRow = -1;
        QueryLocked(true);
        return;
    }
    StartPlaceLocked(e);
}

void PageLocked(int dir) {
    const int step = std::max(1, g_panelRows);
    const int off = g_offset + dir * step;
    if (off < 0 || (g_total > 0 && off >= g_total)) return;
    g_offset = off;
    QueryLocked(true);
}

void StripActionLocked(int b) {
    switch (b) {
        case kBtnPlace:
            if (g_panel) ClosePanelLocked();
            else OpenPanelLocked();
            break;
        case kBtnGrab:
            g_actions.push_back({Act::kGrab, {}});
            Wake();
            break;
        case kBtnAlign: g_align = !g_align; break;
        case kBtnScatter: g_scatter = !g_scatter; if (g_scatter) g_brush = false; break;
        case kBtnRandom: g_random = !g_random; break;
        case kBtnBrush: g_brush = !g_brush; if (g_brush) g_scatter = false; break;
        case kBtnEnd:
            if (g_phase == Phase::kCarry) g_actions.push_back({Act::kCancelCarry, {}});
            else EndLocked(true);
            Wake();
            break;
        default: break;
    }
}

void PanelClickLocked(const pl::PanelLayout& L, int hit) {
    switch (hit) {
        case pl::kHitClose: ClosePanelLocked(); break;
        case pl::kHitSearch: g_focus = true; break;
        case pl::kHitAll:
            g_recentTab = false;
            g_cat = -1;
            g_offset = 0;
            QueryLocked(true);
            break;
        case pl::kHitRecent:
            g_recentTab = true;
            g_offset = 0;
            QueryLocked(true);
            break;
        case pl::kHitCatPrev:
        case pl::kHitCatNext: {
            if (g_cats.empty()) break;
            const int n = static_cast<int>(g_cats.size());
            g_cat = hit == pl::kHitCatNext ? (g_cat + 1 >= n ? -1 : g_cat + 1) : (g_cat < 0 ? n - 1 : g_cat - 1);
            g_recentTab = false;
            g_offset = 0;
            QueryLocked(true);
            break;
        }
        case pl::kHitPrev: PageLocked(-1); break;
        case pl::kHitNext: PageLocked(1); break;
        case pl::kHitPanel: break;
        default:
            if (hit >= 0) PickRowLocked(hit);
            break;
    }
    (void)L;
}

// --- the high-resolution path (ui_hd): the panel, the toolbox strip, the ghost's label and the toasts are layers of ui_hd ---------------------------

hd::Layer *g_lPanel = nullptr, *g_lStrip = nullptr, *g_lLabel = nullptr, *g_lToast = nullptr;
int g_hoverPanel = -1, g_hoverStrip = -1;
std::string g_labelText;
bool g_hdShown = false;

constexpr float kPanelW = 404, kRowH = 64, kHdRows = 10;
// Height of the panel for `rows` rows: title, search, tabs, footer and the paddings, then the rows. It follows the list (at least 4, at most kHdRows).
float PanelHeight(int rows) { return 14 + 28 + 10 + 34 + 10 + 30 + 10 + 30 + 8 + static_cast<float>(rows) * kRowH + 14; }
int PanelRows() { return std::max(4, std::min(static_cast<int>(kHdRows), static_cast<int>(g_list.size()))); }
enum HdId { kIdClose = 1000, kIdSearch, kIdAll, kIdRecent, kIdCatPrev, kIdCatNext, kIdPrev, kIdNext, kIdBg, kIdStripBase = 2000 };

uint64_t Mix(uint64_t h, uint64_t v) { return (h ^ v) * 1099511628211ull; }
uint64_t MixStr(uint64_t h, const std::string& s) {
    for (unsigned char c : s) h = Mix(h, c);
    return Mix(h, 0x9e37);
}

// The buttons of the strip for the current state (label, key tag, toggle on?, id = the StripBtn).
struct HdBtn {
    const char* label;
    const char* key;
    int id;
    bool on;
    float w;
};
std::vector<HdBtn> StripButtons(float* total, char* placeKey) {
    snprintf(placeKey, 8, "%c", Cfg().key > 32 && Cfg().key < 127 ? Cfg().key : 'O');
    std::vector<HdBtn> v;
    if (g_phase == Phase::kIdle) {
        v.push_back({"Place", placeKey, kBtnPlace, g_panel, 0});
        v.push_back({"Grab", "G", kBtnGrab, false, 0});
    } else if (g_phase == Phase::kPlace && RoadLocked()) {
        v.push_back({"Done", "Esc", kBtnEnd, false, 0});
    } else if (g_phase == Phase::kPlace) {
        v.push_back({"Align", "N", kBtnAlign, g_align, 0});
        v.push_back({"Scatter", "X", kBtnScatter, g_scatter, 0});
        v.push_back({"Random turn", "T", kBtnRandom, g_random, 0});
        v.push_back({"Brush", "P", kBtnBrush, g_brush, 0});
        v.push_back({"Done", "Esc", kBtnEnd, false, 0});
    } else {
        v.push_back({"Cancel", "Esc", kBtnEnd, false, 0});
    }
    float t = 12;
    for (HdBtn& b : v) {
        b.w = static_cast<float>(strlen(b.label)) * 7.4f + static_cast<float>(strlen(b.key)) * 7.0f + 34.0f;
        t += b.w + 6;
    }
    *total = t + 6;
    return v;
}

float HintWidth() { return RoadLocked() ? 720.0f : 600.0f; }  // of the strip's line of text

std::string DimsText(const pl::Entry& e) {
    if (!e.has_box) return "";
    char b[64];
    snprintf(b, sizeof b, "%.1f \xC3\x97 %.1f \xC3\x97 %.1f m", e.box[3] - e.box[0], e.box[5] - e.box[2], e.box[4] - e.box[1]);
    return b;
}
std::string Thousands(int n) {
    std::string s = std::to_string(n), o;
    for (size_t i = 0; i < s.size(); ++i) {
        if (i && (s.size() - i) % 3 == 0) o += ',';
        o += s[i];
    }
    return o;
}
std::string PrettyCat(std::string c) {
    for (const char* pre : {"jc_environments/", "jc_environment/"}) {
        if (c.rfind(pre, 0) == 0) c = c.substr(strlen(pre));
    }
    std::string o;
    for (char ch : c) {
        if (ch == '/') o += " \xE2\x80\xBA ";
        else o += ch;
    }
    return o;
}

void PaintPanel(hd::Canvas& c) {
    std::lock_guard<std::mutex> l(g_m);
    using hd::Box;
    const Box all{0, 0, kPanelW, PanelHeight(PanelRows())};
    c.Shadow(all, 10, 14, hd::Color{0, 0, 0, 0.55f});
    c.Fill(all, hd::tok::panel, 10);
    c.Stroke(all, hd::tok::border, 1, 10);
    c.Hit(kIdBg, all);
    Box b = hd::Inset(all, 14, 14, 14, 14);
    // title
    Box tr = hd::CutTop(&b, 28, 10);
    const Box close = hd::CutRight(&tr, 28, 8);
    c.Text(tr, "Place an object", hd::TextStyle{16, 600}, hd::tok::text);
    if (g_hoverPanel == kIdClose) c.Fill(close, hd::tok::hover, 6);
    c.Text(close, "\xE2\x9C\x95", hd::TextStyle{13, 400}, hd::tok::dim, hd::Align::Center);
    c.Hit(kIdClose, close);
    // search
    const Box sb = hd::CutTop(&b, 34, 10);
    c.Fill(sb, hd::tok::input, 6);
    c.Stroke(sb, g_focus ? hd::WithAlpha(hd::tok::accent, 0.85f) : hd::tok::border, 1, 6);
    const std::string caret = g_focus && (GetTickCount64() / 530) % 2 == 0 ? "|" : "";
    if (g_search.s.empty() && !g_focus) c.Text(hd::Inset(sb, 12, 0, 8, 0), "Type to search the catalogue", hd::TextStyle{14, 400}, hd::tok::faint);
    else c.Text(hd::Inset(sb, 12, 0, 8, 0), g_search.s + caret, hd::TextStyle{14, 400}, hd::tok::text);
    c.Hit(kIdSearch, sb);
    // tabs
    Box tb = hd::CutTop(&b, 30, 10);
    const Box tAll = hd::CutLeft(&tb, 48, 6), tRec = hd::CutLeft(&tb, 72, 10), tNext = hd::CutRight(&tb, 30, 4), tPrev = hd::CutLeft(&tb, 30, 4);
    auto chip = [&](const Box& r, const char* text, bool on, int id, hd::Align al = hd::Align::Center) {
        const bool hot = g_hoverPanel == id;
        c.Fill(r, on ? hd::WithAlpha(hd::tok::accent, 0.28f) : (hot ? hd::tok::hover : hd::tok::button), 6);
        c.Stroke(r, on ? hd::WithAlpha(hd::tok::accent, 0.7f) : hd::tok::border, 1, 6);
        c.Text(r, text, hd::TextStyle{13, 400}, on ? hd::tok::text : hd::tok::dim, al);
        c.Hit(id, r);
    };
    chip(tAll, "All", !g_recentTab, kIdAll);
    chip(tRec, "Recent", g_recentTab, kIdRecent);
    chip(tPrev, "\xE2\x80\xB9", false, kIdCatPrev);
    chip(tNext, "\xE2\x80\xBA", false, kIdCatNext);
    c.Text(hd::Inset(tb, 4, 0, 4, 0), g_cat < 0 ? "All categories" : PrettyCat(CatName()), hd::TextStyle{13, 400}, hd::tok::dim, hd::Align::Center);
    // footer
    Box fb = hd::CutBottom(&b, 30, 8);
    const Box pPrev = hd::CutLeft(&fb, 84, 6), pNext = hd::CutRight(&fb, 84, 6);
    chip(pPrev, "\xE2\x80\xB9  Prev", false, kIdPrev);
    chip(pNext, "Next  \xE2\x80\xBA", false, kIdNext);
    char pg[64];
    snprintf(pg, sizeof pg, "%d\xE2\x80\x93%d of %s", g_total ? g_offset + 1 : 0, std::min(g_total, g_offset + static_cast<int>(kHdRows)), Thousands(g_total).c_str());
    c.Text(fb, pg, hd::TextStyle{13, 400}, hd::tok::dim, hd::Align::Center);
    // rows
    for (int i = 0; i < PanelRows(); ++i) {
        Box rb = hd::CutTop(&b, kRowH - 4, 4);
        const bool has = i < static_cast<int>(g_list.size());
        if (!has) {
            if (i == 0) {
                const bool silent = g_shownSeq == 0 && GetTickCount64() - g_openedAt > 3000;
                c.Text(hd::Inset(rb, 8, 0, 8, 0), g_shownSeq == 0 ? (silent ? "No answer from the editor: is it connected?" : "Asking the editor...") : "Nothing found",
                       hd::TextStyle{13, 400}, silent ? hd::tok::error : hd::tok::dim);
            }
            continue;
        }
        const pl::Entry& e = g_list[static_cast<size_t>(i)];
        const bool hot = g_hoverPanel == i || g_kbRow == i;
        if (hot) {
            c.Fill(rb, hd::tok::hover, 8);
            c.Stroke(rb, hd::WithAlpha(hd::tok::accent, 0.6f), 1, 8);
        }
        const Box th{rb.x + 6, rb.y + 6, rb.h - 12, rb.h - 12};
        c.Fill(th, hd::tok::input, 6);
        if (!e.png.empty()) c.Image(e.png, hd::Inset(th, 2), 1, 4);
        const float tx = th.x1() + 12;
        const Box textArea{tx, rb.y, rb.x1() - tx - 8, rb.h};
        c.Text(Box{textArea.x, rb.y + 6, textArea.w, 22}, e.label.empty() ? Stem(e.key) : e.label, hd::TextStyle{14, 600}, hd::tok::text);
        c.Text(Box{textArea.x, rb.y + 26, textArea.w, 16}, PrettyCat(e.cat), hd::TextStyle{12, 400}, hd::tok::dim);
        std::string sub = DimsText(e);
        if (e.n > 0) sub += (sub.empty() ? "" : "   \xC2\xB7   ") + std::string("used ") + Thousands(e.n) + "\xC3\x97";
        c.Text(Box{textArea.x, rb.y + 42, textArea.w, 16}, sub, hd::TextStyle{12, 400}, hd::tok::faint);
        c.Hit(i, rb);
    }
}

void PaintStrip(hd::Canvas& c) {
    std::lock_guard<std::mutex> l(g_m);
    using hd::Box;
    float total = 0;
    char pk[8];
    const std::vector<HdBtn> btns = StripButtons(&total, pk);
    const float hintH = g_phase == Phase::kPlace && !g_panel ? 24.0f : 0.0f;
    const float width = hintH > 0 ? std::max(total, HintWidth()) : total;
    const Box bar{0, 0, width, 46 + hintH};
    c.Shadow(bar, 10, 10, hd::Color{0, 0, 0, 0.5f});
    c.Fill(bar, hd::WithAlpha(hd::tok::panel, 0.96f), 10);
    c.Stroke(bar, hd::tok::border, 1, 10);
    if (hintH > 0) {
        c.Text(Box{0, 4, width, hintH - 2}, RoadLocked() ? "Click add a point  \xC2\xB7  Click the first point close the loop  \xC2\xB7  Backspace remove the last  \xC2\xB7  Right click or Esc done" : "Click place  \xC2\xB7  Wheel or R turn  \xC2\xB7  Shift / Ctrl snap  \xC2\xB7  Right click or Esc done", hd::TextStyle{12, 400}, hd::tok::dim, hd::Align::Center);
    }
    float x = (width - total) * 0.5f + 12;
    for (const HdBtn& b : btns) {
        const Box r{x, hintH + 7, b.w, 32};
        const bool hot = g_hoverStrip == b.id;
        c.Fill(r, b.on ? hd::WithAlpha(hd::tok::accent, 0.28f) : (hot ? hd::tok::hover : hd::tok::button), 6);
        c.Stroke(r, b.on ? hd::WithAlpha(hd::tok::accent, 0.7f) : hd::tok::border, 1, 6);
        const float kw = static_cast<float>(strlen(b.key)) * 7.0f + 12.0f;
        const Box key{r.x1() - kw - 6, r.y + 6, kw, 20};
        c.Fill(key, hd::tok::input, 4);
        c.Text(key, b.key, hd::TextStyle{11, 600}, hd::tok::dim, hd::Align::Center);
        c.Text(Box{r.x + 10, r.y, r.w - kw - 18, r.h}, b.label, hd::TextStyle{13, 400}, hd::tok::text);
        c.Hit(kIdStripBase + b.id, r);
        x += b.w + 6;
    }
}

void PaintLabel(hd::Canvas& c) {
    std::lock_guard<std::mutex> l(g_m);
    using hd::Box;
    const float w = static_cast<float>(g_labelText.size()) * 7.0f + 24.0f;
    const Box r{0, 0, w, 28};
    c.Fill(r, hd::WithAlpha(hd::tok::panel, 0.94f), 7);
    c.Stroke(r, hd::tok::border, 1, 7);
    c.Text(hd::Inset(r, 12, 0, 12, 0), g_labelText, hd::TextStyle{13, 600}, hd::tok::text, hd::Align::Center);
}

void PaintToast(hd::Canvas& c) {
    std::string t;
    {
        std::lock_guard<std::mutex> l(g_toastM);
        t = g_toast;
    }
    using hd::Box;
    const float w = static_cast<float>(t.size()) * 7.2f + 36.0f;
    const Box r{0, 0, w, 34};
    c.Shadow(r, 9, 8, hd::Color{0, 0, 0, 0.45f});
    c.Fill(r, hd::WithAlpha(hd::tok::panel, 0.97f), 9);
    c.Stroke(r, hd::WithAlpha(hd::tok::accent, 0.55f), 1, 9);
    c.Text(r, t, hd::TextStyle{14, 400}, hd::tok::text, hd::Align::Center);
}

void EnsureHdLayers() {
    if (g_lPanel) return;
    g_lPanel = hd::CreateLayer("place_panel");
    g_lPanel->SetSize(kPanelW, PanelHeight(4));
    g_lPanel->SetZ(10);
    g_lPanel->SetPaint(PaintPanel);
    g_lStrip = hd::CreateLayer("place_strip");
    g_lStrip->SetZ(10);
    g_lStrip->SetPaint(PaintStrip);
    g_lLabel = hd::CreateLayer("place_label");
    g_lLabel->SetZ(5);
    g_lLabel->SetPaint(PaintLabel);
    g_lToast = hd::CreateLayer("place_toast");
    g_lToast->SetZ(20);
    g_lToast->SetPaint(PaintToast);
}

void HideHdLayers() {
    if (!g_lPanel) return;
    g_lPanel->SetVisible(false), g_lStrip->SetVisible(false), g_lLabel->SetVisible(false), g_lToast->SetVisible(false);
    g_hdShown = false;
}

// The panel id under a screen point as the old PanelHit codes (a row index >= 0, kHit...), kHitNone outside the panel.
int HdPanelHit(float x, float y) {
    if (!g_lPanel || !g_panel) return pl::kHitNone;
    const int id = g_lPanel->HitAt(x, y);
    if (id < 0) return pl::kHitNone;
    switch (id) {
        case kIdClose: return pl::kHitClose;
        case kIdSearch: return pl::kHitSearch;
        case kIdAll: return pl::kHitAll;
        case kIdRecent: return pl::kHitRecent;
        case kIdCatPrev: return pl::kHitCatPrev;
        case kIdCatNext: return pl::kHitCatNext;
        case kIdPrev: return pl::kHitPrev;
        case kIdNext: return pl::kHitNext;
        case kIdBg: return pl::kHitPanel;
        default: return id;  // a row
    }
}

}  // namespace

bool Enabled() { return Cfg().enabled; }

void Shutdown() {
    g_stop = true;
    g_wake.notify_all();
    for (int i = 0; i < 40 && g_workerStarted && !g_workerDone.load(); ++i) Sleep(5);  // bounded wait: we may be under the loader lock, so never block for good
}

float PanelRightEdge() {
    std::lock_guard<std::mutex> l(g_m);
    if (!g_panel || !g_lPanel || !g_hdShown || !hd::Ready()) return 0.0f;
    const hd::Box b = g_lPanel->ScreenBox();
    return b.x + b.w;
}

// --- input -----------------------------------------------------------------------------------------------------------------------

std::atomic<uint64_t> g_escUsedAt{0};  // GetTickCount64 of an Esc down edge the placer used: the game's keyboard poll may come after the edge changed our state

bool WantsEscape() {
    if (!Active()) return false;
    if (g_escUsedAt.load() != 0 && GetTickCount64() - g_escUsedAt.load() < 400) return true;
    std::lock_guard<std::mutex> l(g_m);
    return g_panel || g_phase != Phase::kIdle;
}

bool OnKeyEdge(int vk, bool ctrl, bool shift, bool alt) {
    if (!Active()) return false;
    EnsureWorker();
    std::lock_guard<std::mutex> l(g_m);
    if (vk == pl::kVkEscape && (g_panel || g_phase != Phase::kIdle)) g_escUsedAt = GetTickCount64();  // (before the state changes: the game polls its keyboard on its own clock)
    if (g_panel && g_focus) {
        if (vk == pl::kVkEscape) {
            ClosePanelLocked();
            return true;
        }
        if (ctrl && vk != pl::kVkBack) return false;  // Ctrl+Z etc. still reach the editor
        if (alt) return false;
        if (vk == pl::kVkReturn) {
            PickRowLocked(g_kbRow >= 0 ? g_kbRow : 0);
            return true;
        }
        if (vk == 0x26 || vk == 0x28) {  // Up / Down
            const int n = static_cast<int>(g_list.size());
            if (n > 0) g_kbRow = vk == 0x28 ? std::min(n - 1, g_kbRow + 1) : std::max(0, g_kbRow < 0 ? 0 : g_kbRow - 1);
            return true;
        }
        if (vk == pl::kVkPrior || vk == pl::kVkNext) {
            PageLocked(vk == pl::kVkPrior ? -1 : 1);
            return true;
        }
        if (vk == pl::kVkBack || pl::CharOfVk(vk, shift) != 0) {
            if (g_search.Key(vk, shift, ctrl)) {
                g_kbRow = -1;
                g_offset = 0;
                g_recentTab = false;
                QueryLocked(false);
            }
            return true;
        }
        return false;
    }
    if (ctrl || alt) return false;
    if (vk == Cfg().key) {
        if (g_panel) ClosePanelLocked();
        else {
            if (g_phase == Phase::kCarry) g_actions.push_back({Act::kCancelCarry, {}});
            OpenPanelLocked();
        }
        return true;
    }
    if (vk == pl::kVkEscape) {
        if (g_panel) {
            ClosePanelLocked();
            return true;
        }
        if (g_phase == Phase::kPlace) {
            EndLocked(true);
            return true;
        }
        if (g_phase == Phase::kCarry) {
            g_actions.push_back({Act::kCancelCarry, {}});
            Wake();
            return true;
        }
        return false;
    }
    if (vk == 'G') {
        ld_select::RequestMouseMode();  // the cursor is what picks the object up
        if (g_phase == Phase::kCarry) g_actions.push_back({Act::kDrop, {}});
        else {
            if (g_phase == Phase::kPlace) EndLocked(true);
            g_actions.push_back({Act::kGrab, {}});
        }
        Wake();
        return true;
    }
    if (g_phase == Phase::kPlace && RoadLocked()) {  // (nothing to turn or scatter)
        if (vk != pl::kVkBack) return false;
        Event("{\"ev\":\"place\",\"act\":\"back\"}");
        return true;
    }
    if (g_phase == Phase::kPlace) {
        if (vk == 'R') {
            g_yaw = pl::Wrap360(g_yaw + (shift ? -1.0f : 1.0f) * Cfg().rotate_step);
            return true;
        }
        if (vk == 'N') {
            g_align = !g_align;
            return true;
        }
        if (vk == 'X') {
            g_scatter = !g_scatter;
            if (g_scatter) g_brush = false;
            return true;
        }
        if (vk == 'P') {
            g_brush = !g_brush;
            if (g_brush) g_scatter = false;
            return true;
        }
        if (vk == 'T') {
            g_random = !g_random;
            return true;
        }
    }
    return false;
}

bool TextCaptured() {
    if (!Cfg().enabled) return false;
    std::lock_guard<std::mutex> l(g_m);
    return g_panel && g_focus && !g_suppressed;
}

bool OnWheel(float wheel, bool alt) {
    if (!Active() || wheel == 0.0f) return false;
    std::lock_guard<std::mutex> l(g_m);
    if (g_panel) {
        PageLocked(wheel > 0 ? -1 : 1);
        return true;
    }
    if (g_phase == Phase::kPlace && !alt && !RoadLocked()) {
        float mv, rt;
        SnapSteps(g_ctrl, g_shift, &mv, &rt);
        const float step = rt > 0 ? rt : Cfg().rotate_step;
        g_yaw = pl::Wrap360(g_yaw + (wheel > 0 ? 1.0f : -1.0f) * step * std::max(1.0f, std::floor(std::fabs(wheel))));
        if (rt > 0) g_yaw = pl::Wrap360(pl::SnapTo(g_yaw, rt));
        return true;
    }
    return false;
}

bool OnMouseFrame(const ld_select::MouseFrame& f, const gizmo::View* view) {
    if (!Cfg().enabled) return false;
    if (!level_design::IsOn()) return false;
    EnsureWorker();
    const float u = g_u.load();
    std::lock_guard<std::mutex> l(g_m);
    g_cx = f.x, g_cy = f.y, g_cu = f.u, g_cv = f.v, g_inside = f.inside, g_ctrl = f.ctrl, g_shift = f.shift, g_alt = f.alt;
    if (f.w > 0) g_w = f.w, g_h = f.h;
    if (view) g_viewFov = view->fov_v;
    if (g_suppressed) return false;
    const bool busy = g_phase != Phase::kIdle || g_panel || g_carry.waiting;
    const float w = static_cast<float>(g_w), h = static_cast<float>(g_h);
    const bool hdOn = hd::Ready() && g_lStrip && g_hdShown;
    char kb[16];
    const Strip strip = MakeStrip(w, h, u, g_phase, kb);
    const pl::PanelLayout L = pl::MakePanelLayout(w, h, u);
    int panel_hit = g_panel ? pl::PanelHitTest(L, f.x, f.y) : pl::kHitNone;
    int sb_hd = -1;
    bool over_strip_hd = false;
    if (hdOn) {
        panel_hit = HdPanelHit(f.x, f.y);
        const int sid = g_lStrip->HitAt(f.x, f.y);
        sb_hd = sid >= kIdStripBase ? sid - kIdStripBase : -1;
        over_strip_hd = g_lStrip->Contains(f.x, f.y);
        g_hoverPanel = g_panel ? g_lPanel->HitAt(f.x, f.y) : -1;
        g_hoverStrip = sb_hd;
    }
    if (g_stroke.active && (f.lmb_released || !f.lmb)) {  // the button is up: the stroke goes to the editor
        g_stroke.active = false;
        g_actions.push_back({Act::kStrokeEnd, {}});
        Wake();
        return true;
    }
    if (f.rmb_pressed && busy) {
        if (g_panel) ClosePanelLocked();
        else if (g_phase == Phase::kPlace) EndLocked(true);
        else if (g_phase == Phase::kCarry) {
            g_actions.push_back({Act::kCancelCarry, {}});
            Wake();
        }
        return true;
    }
    if (!f.lmb_pressed || !f.inside) return false;
    const int sb = hdOn ? sb_hd : StripHit(strip, f.x, f.y);
    if (sb >= 0) {
        StripActionLocked(sb);
        return true;
    }
    if (hdOn ? over_strip_hd : OverStrip(strip, f.x, f.y)) return true;
    if (g_panel) {
        if (panel_hit == pl::kHitNone) g_focus = false;  // a click outside the panel takes the keyboard back
        else PanelClickLocked(L, panel_hit);
        return true;
    }
    if (gizmo::BarContains(gizmo::MakeBarLayout(w, h), f.x, f.y)) return false;  // the icon bar is the gizmo's
    if (g_phase == Phase::kPlace) {
        if (g_brush && !RoadLocked()) {  // paint: the worker dabs around the cursor while the button is held
            g_stroke.active = true;
            g_stroke.items.clear();
            g_stroke.last = 0;
            Wake();
            return true;
        }
        g_actions.push_back({Act::kPlace, {}});
        Wake();
        return true;
    }
    if (g_phase == Phase::kCarry) {
        g_actions.push_back({Act::kDrop, {}});
        Wake();
        return true;
    }
    if (g_carry.waiting) return true;
    return false;
}

void OnLdOff() {
    bool carry = false;
    {
        std::lock_guard<std::mutex> l(g_m);
        HideHdLayers();
        carry = g_carry.active;
        ClosePanelLocked();
        EndLocked(true);
        g_carry.waiting = false;
        g_actions.clear();
        if (carry) g_actions.push_back({Act::kCancelCarry, {}});
    }
    if (carry) Wake();
}

void SetSuppressed(bool s) {
    std::lock_guard<std::mutex> l(g_m);
    if (g_suppressed == s) return;
    g_suppressed = s;
    if (s) {
        HideHdLayers();
        ClosePanelLocked();
        EndLocked(true);
        if (g_carry.active) g_actions.push_back({Act::kCancelCarry, {}});
        Wake();
    }
}

// --- drawing ---------------------------------------------------------------------------------------------------------------------

namespace {

const float kBg[4] = {0.04f, 0.05f, 0.07f, 0.90f};
const float kBgHi[4] = {0.16f, 0.20f, 0.28f, 0.95f};
const float kBgOn[4] = {0.30f, 0.24f, 0.05f, 0.95f};
const float kLine[4] = {0.55f, 0.60f, 0.70f, 1.0f};
const float kText[4] = {0.92f, 0.94f, 0.97f, 1.0f};
const float kDim[4] = {0.62f, 0.66f, 0.72f, 1.0f};
const float kGold[4] = {1.0f, 0.82f, 0.25f, 1.0f};
const float kGreen[4] = {0.35f, 1.0f, 0.45f, 1.0f};
const float kRed[4] = {1.0f, 0.4f, 0.35f, 1.0f};

void Text(gizmo::Canvas& c, float x, float y, const std::string& s, const float rgba[4]) {
    if (c.text) c.text(c.user, x, y, s.c_str(), rgba);
}

std::string Clip(const std::string& s, size_t n) { return s.size() <= n ? s : s.substr(0, n > 2 ? n - 2 : n) + ".."; }

void Button(gizmo::Canvas& c, const float r[4], const std::string& label, bool hot, bool on, float u) {
    gizmo::PenRect(c, r[0], r[1], r[2], r[3], on ? kBgOn : (hot ? kBgHi : kBg));
    const float tw = static_cast<float>(label.size()) * 6 * u;
    Text(c, (r[0] + r[2] - tw) * 0.5f, (r[1] + r[3]) * 0.5f - 3.5f * u, label, on ? kGold : kText);
}

void Frame(gizmo::Canvas& c, const float r[4], const float col[4], float t) {
    gizmo::PenLine(c, r[0], r[1], r[2], r[1], t, col);
    gizmo::PenLine(c, r[2], r[1], r[2], r[3], t, col);
    gizmo::PenLine(c, r[2], r[3], r[0], r[3], t, col);
    gizmo::PenLine(c, r[0], r[3], r[0], r[1], t, col);
}

bool Proj(const gizmo::View& v, const float p[3], float* x, float* y) {
    float d;
    return gizmo::ProjectPx(v, p, x, y, &d);
}

void Line3(gizmo::Canvas& c, const gizmo::View& v, const float a[3], const float b[3], float t, const float col[4]) {
    float ax, ay, bx, by;
    if (Proj(v, a, &ax, &ay) && Proj(v, b, &bx, &by)) gizmo::PenLine(c, ax, ay, bx, by, t, col);
}

void DrawBox(gizmo::Canvas& c, const gizmo::View& v, const float box[6], const float m[16], float t, const float col[4], bool fill = false) {
    float p[8][3];
    pl::BoxCorners(box, m, p);
    if (fill) {  // the footprint (the box's bottom face), translucent
        float q[4][2];
        bool ok = true;
        const int idx[4] = {0, 1, 5, 4};
        for (int i = 0; i < 4; ++i) ok = ok && Proj(v, p[idx[i]], &q[i][0], &q[i][1]);
        if (ok) {
            const float f[4] = {col[0], col[1], col[2], 0.28f};
            gizmo::FillTri(c, q[0], q[1], q[2], f);
            gizmo::FillTri(c, q[0], q[2], q[3], f);
        }
    }
    for (const auto& e : pl::kBoxEdges) Line3(c, v, p[e[0]], p[e[1]], t, col);
}

void DrawThumb(gizmo::Canvas& c, const pl::Entry& e, float x, float y, float size) {
    gizmo::PenRect(c, x, y, x + size, y + size, kBg);
    if (e.tw <= 0) {
        const float q[4] = {0.3f, 0.34f, 0.4f, 1.0f};
        gizmo::PenRect(c, x + size * 0.3f, y + size * 0.3f, x + size * 0.7f, y + size * 0.7f, q);
        return;
    }
    const float cw = size / static_cast<float>(e.tw), ch = size / static_cast<float>(e.th);
    for (int j = 0; j < e.th; ++j) {
        for (int i = 0; i < e.tw; ++i) {
            const uint8_t* p = &e.rgba[static_cast<size_t>((j * e.tw + i) * 4)];
            if (p[3] < 24) continue;
            const float col[4] = {p[0] / 255.0f, p[1] / 255.0f, p[2] / 255.0f, 1.0f};
            gizmo::PenRect(c, x + i * cw, y + j * ch, x + (i + 1) * cw + 0.5f, y + (j + 1) * ch + 0.5f, col);
        }
    }
}

void DrawPanel(gizmo::Canvas& c, float u, float mx, float my) {
    const pl::PanelLayout L = pl::MakePanelLayout(c.w, c.h, u);
    g_panelRows = L.rows;
    gizmo::PenRect(c, L.x0, L.y0, L.x1, L.y1, kBg);
    const float outer[4] = {L.x0, L.y0, L.x1, L.y1};
    Frame(c, outer, kLine, 1.0f);
    const int hot = pl::PanelHitTest(L, mx, my);
    Text(c, L.title[0], L.title[1] + 1.5f * u, "PLACE: PICK A MODEL", kGold);
    Button(c, L.close, "X", hot == pl::kHitClose, false, u);
    // search
    gizmo::PenRect(c, L.search[0], L.search[1], L.search[2], L.search[3], g_focus ? kBgHi : kBg);
    Frame(c, L.search, g_focus ? kGold : kLine, 1.0f);
    const std::string shown = g_search.s.empty() && !g_focus ? "TYPE TO SEARCH" : g_search.s + (g_focus && (GetTickCount64() / 500) % 2 ? "_" : "");
    Text(c, L.search[0] + 3 * u, (L.search[1] + L.search[3]) * 0.5f - 3.5f * u, shown, g_search.s.empty() ? kDim : kText);
    Button(c, L.tab_all, "ALL", hot == pl::kHitAll, !g_recentTab, u);
    Button(c, L.tab_recent, "RECENT", hot == pl::kHitRecent, g_recentTab, u);
    Button(c, L.cat_prev, "<", hot == pl::kHitCatPrev, false, u);
    Button(c, L.cat_next, ">", hot == pl::kHitCatNext, false, u);
    gizmo::PenRect(c, L.cat_name[0], L.cat_name[1], L.cat_name[2], L.cat_name[3], kBg);
    const size_t cap = static_cast<size_t>((L.cat_name[2] - L.cat_name[0]) / (6 * u)) - 1;
    Text(c, L.cat_name[0] + 2 * u, (L.cat_name[1] + L.cat_name[3]) * 0.5f - 3.5f * u, Clip(Upper(g_cat < 0 ? "ALL CATEGORIES" : CatName()), cap), kText);
    // rows
    for (int i = 0; i < L.rows; ++i) {
        const float* r = L.row[i];
        const bool has = i < static_cast<int>(g_list.size());
        gizmo::PenRect(c, r[0], r[1], r[2], r[3], hot == i && has ? kBgHi : kBg);
        if (!has) continue;
        const pl::Entry& e = g_list[static_cast<size_t>(i)];
        DrawThumb(c, e, r[0] + 3 * u, r[1] + 3 * u, L.thumb);
        const float tx = r[0] + L.thumb + 7 * u;
        const size_t chars = static_cast<size_t>((r[2] - tx) / (6 * u)) - 1;
        Text(c, tx, r[1] + 4 * u, Clip(Upper(e.label.empty() ? Stem(e.key) : e.label), chars), kText);
        std::string sub = Upper(e.cat);
        if (e.has_box) {
            char b[48];
            snprintf(b, sizeof b, "  %.1fX%.1fX%.1f M", e.box[3] - e.box[0], e.box[5] - e.box[2], e.box[4] - e.box[1]);
            sub = Clip(sub, chars > 22 ? chars - 18 : 4) + b;
        }
        Text(c, tx, r[1] + 14 * u, Clip(sub, chars), kDim);
    }
    if (g_list.empty()) {
        const bool silent = g_shownSeq == 0 && GetTickCount64() - g_openedAt > 3000;
        Text(c, L.row[0][0] + 4 * u, L.row[0][1] + 6 * u, g_shownSeq == 0 ? (silent ? "NO ANSWER: EDITOR CONNECTED?" : "ASKING THE EDITOR...") : "NOTHING FOUND", silent ? kRed : kDim);
    }
    Button(c, L.prev, "< PREV", hot == pl::kHitPrev, false, u);
    Button(c, L.next, "NEXT >", hot == pl::kHitNext, false, u);
    char pg[48];
    const int rows = std::max(1, L.rows);
    snprintf(pg, sizeof pg, "%d-%d OF %d", g_total ? g_offset + 1 : 0, std::min(g_total, g_offset + rows), g_total);
    const float pw = static_cast<float>(strlen(pg)) * 6 * u;
    Text(c, (L.page[0] + L.page[2] - pw) * 0.5f, (L.page[1] + L.page[3]) * 0.5f - 3.5f * u, pg, kDim);
}

}  // namespace

// The 2D UI on ui_hd: sets what the layers show and where (g_m is held). Layers repaint only when what they show changed (a signature).
void DrawHd(const gizmo::Canvas& c, const std::string& label, float labelX, float labelY, bool labelLeft) {
    EnsureHdLayers();
    g_hdShown = true;
    const float s = hd::Scale();
    const uint64_t now = Now();
    g_panelRows = static_cast<int>(kHdRows);
    // the panel
    g_lPanel->SetVisible(g_panel);
    g_lPanel->SetSize(kPanelW, PanelHeight(PanelRows()));
    g_lPanel->SetAnchor(hd::Anchor::TopLeft, 24.0f * s, 110.0f * s);
    uint64_t sig = 1469598103934665603ull;
    sig = Mix(sig, g_panel), sig = Mix(sig, g_focus), sig = Mix(sig, g_focus ? static_cast<uint64_t>(now / 530 % 2) : 2), sig = MixStr(sig, g_search.s);
    sig = Mix(sig, g_recentTab), sig = Mix(sig, static_cast<uint64_t>(g_cat + 2)), sig = Mix(sig, static_cast<uint64_t>(g_offset)), sig = Mix(sig, static_cast<uint64_t>(g_total));
    sig = Mix(sig, g_shownSeq), sig = Mix(sig, g_listVer), sig = Mix(sig, static_cast<uint64_t>(g_hoverPanel + 2)), sig = Mix(sig, static_cast<uint64_t>(g_kbRow + 2));
    sig = Mix(sig, g_shownSeq == 0 && now - g_openedAt > 3000);
    static uint64_t lastPanel = 0;
    if (sig != lastPanel) lastPanel = sig, g_lPanel->Invalidate();
    // the strip
    float total = 0;
    char pk[8];
    const std::vector<HdBtn> btns = StripButtons(&total, pk);
    const float hintH = g_phase == Phase::kPlace && !g_panel ? 24.0f : 0.0f;
    g_lStrip->SetSize(hintH > 0 ? std::max(total, HintWidth()) : total, 46.0f + hintH);
    g_lStrip->SetAnchor(hd::Anchor::BottomCenter, 0, -14.0f * s);
    g_lStrip->SetVisible(true);
    uint64_t ss = 1469598103934665603ull;
    ss = Mix(ss, static_cast<uint64_t>(g_phase)), ss = Mix(ss, g_panel), ss = Mix(ss, g_align), ss = Mix(ss, g_scatter), ss = Mix(ss, g_random), ss = Mix(ss, static_cast<uint64_t>(g_hoverStrip + 2));
    ss = Mix(ss, RoadLocked()), ss = Mix(ss, g_brush);
    static uint64_t lastStrip = 0;
    if (ss != lastStrip) lastStrip = ss, g_lStrip->Invalidate();
    // the label of the ghost
    if (!label.empty() && g_phase != Phase::kIdle && !g_panel) {
        const float lw = static_cast<float>(label.size()) * 7.0f + 24.0f;
        g_lLabel->SetSize(lw, 28);
        g_lLabel->SetAnchor(hd::Anchor::TopLeft, labelX - (labelLeft ? 0.0f : lw * 0.5f * s), labelY - 28.0f * s);
        g_lLabel->SetVisible(true);
        if (label != g_labelText) g_labelText = label, g_lLabel->Invalidate();
    } else {
        g_lLabel->SetVisible(false);
    }
    // toasts
    std::string t;
    bool show;
    {
        std::lock_guard<std::mutex> l(g_toastM);
        show = now < g_toastUntil;
        t = g_toast;
    }
    static std::string lastToast;
    g_lToast->SetVisible(show);
    if (show) {
        g_lToast->SetSize(static_cast<float>(t.size()) * 7.2f + 36.0f, 34);
        g_lToast->SetAnchor(hd::Anchor::TopCenter, 0, 76.0f * s);
        if (t != lastToast) lastToast = t, g_lToast->Invalidate();
    }
    (void)c;
}

void Draw(gizmo::Canvas& c, const gizmo::View& view) {
    if (!Cfg().enabled || !level_design::IsOn()) return;
    const float u = std::max(1.0f, c.font_px);
    g_u = u;
    std::lock_guard<std::mutex> l(g_m);
    g_w = static_cast<int>(c.w), g_h = static_cast<int>(c.h);
    if (g_suppressed) return;
    const float mx = g_virtual ? g_vu * c.w : g_cx, my = g_virtual ? g_vv * c.h : g_cy;
    const uint64_t now = Now();
    // models placed a moment ago (the real object stands there after the editor made it)
    while (!g_recent.empty() && now - g_recent.front().at > 1400) g_recent.pop_front();
    for (const Recent& r : g_recent) {
        const float a = 1.0f - static_cast<float>(now - r.at) / 1400.0f;
        const float col[4] = {kGreen[0], kGreen[1], kGreen[2], a};
        DrawBox(c, view, r.box, r.m, 2.0f, col);
    }
    std::string hdLabel;
    float hdLabelX = 0, hdLabelY = 0;
    bool hdLabelLeft = false;
    if (g_phase == Phase::kPlace && RoadLocked()) {  // the road so far, and on to the cursor
        auto up = [](const float p[3], float out[3]) { out[0] = p[0], out[1] = p[1] + 0.4f, out[2] = p[2]; };
        float a[3], b[3], sx, sy;
        for (size_t i = 0; i < g_line.size(); ++i) {
            up(g_line[i].p, a);
            const bool last = i + 1 == g_line.size();
            if (!last || (g_ghost.valid && !g_panel)) {
                up(last ? g_ghost.hit : g_line[i + 1].p, b);
                Line3(c, view, a, b, last ? 2.0f : 4.0f, last ? kGold : kGreen);
            }
            if (Proj(view, a, &sx, &sy)) gizmo::PenRing(c, sx, sy, 4 * u, 2.5f, i == 0 ? kText : kGreen);
        }
    }
    if ((g_phase == Phase::kPlace || g_phase == Phase::kCarry) && g_ghost.valid && !g_panel) {
        const Ghost& g = g_ghost;
        float sx, sy;
        if (g_phase == Phase::kPlace && RoadLocked()) {
            const float pin[3] = {g.hit[0], g.hit[1] + 4.0f, g.hit[2]};
            Line3(c, view, g.hit, pin, 2.0f, kGold);
            if (Proj(view, g.hit, &sx, &sy)) {
                gizmo::PenRing(c, sx, sy, 5 * u, 2.0f, kGold);
                char b[240], len[32] = "";
                if (!g_line.empty()) snprintf(len, sizeof len, "   \xC2\xB7   %.0f m", pl::LineLength(g_line, g.hit));
                snprintf(b, sizeof b, "%s   \xC2\xB7   %s%s", g_cur.label.c_str(), pl::LineClick(g_line, g.hit), len);
                if (hd::Ready()) {
                    hdLabel = b, hdLabelX = sx, hdLabelY = sy - 20.0f;
                } else {
                    snprintf(b, sizeof b, "%s  %.0f M", Upper(pl::LineClick(g_line, g.hit)).c_str(), pl::LineLength(g_line, g.hit));
                    gizmo::PenLabel(c, sx - static_cast<float>(strlen(b)) * 3 * u, sy - 18 * u, b, kText);
                }
            }
        } else if (g_phase == Phase::kPlace) {
            float m[16], box[6];
            pl::PoseMatrix(g.e, g.origin, m);
            if (g_cur.has_box) memcpy(box, g_cur.box, sizeof box);
            else pl::DefaultBox(box);
            DrawBox(c, view, box, m, 3.0f, kGold, true);
            const float pin[3] = {g.hit[0], g.hit[1] + 4.0f, g.hit[2]};  // a pin above the hit: visible from far away
            Line3(c, view, g.hit, pin, 2.0f, kGold);
            // heading arrow along the model's +X from its origin
            const float tip[3] = {g.origin[0] + m[0] * 1.5f, g.origin[1] + m[1] * 1.5f, g.origin[2] + m[2] * 1.5f};
            Line3(c, view, g.origin, tip, 3.0f, kRed);
            if (Proj(view, g.hit, &sx, &sy)) gizmo::PenRing(c, sx, sy, 5 * u, 2.0f, kGold);
            const float up[3] = {g.hit[0] + g.normal[0] * 1.2f, g.hit[1] + g.normal[1] * 1.2f, g.hit[2] + g.normal[2] * 1.2f};
            Line3(c, view, g.hit, up, 1.5f, kGreen);
            if (g_brush) {
                const float rad = Cfg().brush_radius;
                float prev[3] = {};
                for (int i = 0; i <= 32; ++i) {
                    const float a = static_cast<float>(i) / 32.0f * 6.2831853f;
                    const float p[3] = {g.hit[0] + std::cos(a) * rad, g.hit[1] + 0.2f, g.hit[2] + std::sin(a) * rad};
                    if (i) Line3(c, view, prev, p, 1.5f, g_stroke.active ? kGreen : kGold);
                    memcpy(prev, p, sizeof prev);
                }
                for (const Ghost& s : g_stroke.items) {  // what the stroke holds so far
                    const float top[3] = {s.hit[0], s.hit[1] + 1.2f, s.hit[2]};
                    Line3(c, view, s.hit, top, 2.0f, kGreen);
                }
            }
            if (g_scatter) {
                const float rad = Cfg().scatter_radius;
                float prev[3] = {};
                for (int i = 0; i <= 32; ++i) {
                    const float a = static_cast<float>(i) / 32.0f * 6.2831853f;
                    const float p[3] = {g.hit[0] + std::cos(a) * rad, g.hit[1] + 0.2f, g.hit[2] + std::sin(a) * rad};
                    if (i) Line3(c, view, prev, p, 1.5f, kGold);
                    memcpy(prev, p, sizeof prev);
                }
            }
            if (Proj(view, g.origin, &sx, &sy)) {
                if (hd::Ready()) {
                    char b[200];
                    snprintf(b, sizeof b, "%s   \xC2\xB7   yaw %.0f\xC2\xB0%s%s", (g_cur.label.empty() ? Stem(g_cur.key) : g_cur.label).c_str(), g.e.yaw, g_align ? "   \xC2\xB7   aligned" : "",
                             g_brush ? "   \xC2\xB7   brush" : (g_scatter ? "   \xC2\xB7   scatter" : (g_random ? "   \xC2\xB7   random turn" : "")));
                    hdLabel = b, hdLabelX = sx, hdLabelY = sy - 20.0f;
                } else {
                    char b[160];
                    snprintf(b, sizeof b, "%s  YAW %.0f%s%s", Clip(Upper(g_cur.label.empty() ? Stem(g_cur.key) : g_cur.label), 28).c_str(), g.e.yaw,
                             g_align ? "  ALIGNED" : "", g_scatter ? "  SCATTER" : (g_random ? "  RANDOM TURN" : ""));
                    gizmo::PenLabel(c, sx - static_cast<float>(strlen(b)) * 3 * u, sy - 18 * u, b, kText);
                }
            }
        } else if (Proj(view, g.hit, &sx, &sy)) {
            gizmo::PenRing(c, sx, sy, 6 * u, 2.0f, kGold);
            if (hd::Ready()) {
                hdLabel = "Carrying " + g_carry.name + ": click to drop";
                hdLabelX = sx + 14.0f, hdLabelY = sy - 8.0f, hdLabelLeft = true;
            } else {
                gizmo::PenLabel(c, sx + 8 * u, sy - 4 * u, ("CARRYING " + Clip(Upper(g_carry.name), 24) + ": CLICK TO DROP").c_str(), kText);
            }
        }
    }
    if (hd::Ready()) {
        DrawHd(c, hdLabel, hdLabelX, hdLabelY, hdLabelLeft);
        return;
    }
    HideHdLayers();
    if (g_panel) DrawPanel(c, u, mx, my);
    // the toolbox strip
    char kb[16];
    const Strip s = MakeStrip(c.w, c.h, u, g_phase, kb);
    const int hot = StripHit(s, mx, my);
    gizmo::PenRect(c, s.x0, s.y0, s.x1, s.y1, kBg);
    for (int i = 0; i < kBtnCount; ++i) {
        if (!s.shown[i]) continue;
        const bool on = (i == kBtnPlace && g_panel) || (i == kBtnAlign && g_align) || (i == kBtnScatter && g_scatter) || (i == kBtnRandom && g_random) || (i == kBtnBrush && g_brush);
        Button(c, s.r[i], s.text[i], hot == i, on, u);
    }
    if (g_phase == Phase::kPlace && !g_panel) {
        const std::string h1 = RoadLocked() ? "CLICK: ADD A POINT   CLICK THE FIRST POINT: CLOSE THE LOOP   BACKSPACE: REMOVE THE LAST" : "CLICK: PLACE   WHEEL / R: TURN   N: ALIGN   X: SCATTER   T: RANDOM TURN   P: BRUSH (HOLD + DRAG)", h2 = "SHIFT / CTRL: SNAP   RIGHT CLICK / ESC: DONE";
        Text(c, (c.w - static_cast<float>(h1.size()) * 6 * u) * 0.5f, s.y0 - 20 * u, h1, kDim);
        Text(c, (c.w - static_cast<float>(h2.size()) * 6 * u) * 0.5f, s.y0 - 10 * u, h2, kDim);
    }
}

// --- commands --------------------------------------------------------------------------------------------------------------------

bool Handles(const std::vector<std::string>& a) { return !a.empty() && a[0] == "place"; }

namespace {

std::string Err(const std::string& m) { return "{\"ok\":false,\"error\":\"" + sel::Esc(m) + "\"}"; }
std::string Ok() { return "{\"ok\":true}"; }

std::string StatusJson() {
    std::lock_guard<std::mutex> l(g_m);
    const pl::PanelLayout L = pl::MakePanelLayout(static_cast<float>(g_w), static_cast<float>(g_h), g_u.load());
    float row0u = (L.row[0][0] + L.row[0][2]) * 0.5f / static_cast<float>(g_w), row0v = (L.row[0][1] + L.row[0][3]) * 0.5f / static_cast<float>(g_h);
    hd::Box hb;
    if (g_lPanel && g_hdShown && g_lPanel->FindHit(0, &hb)) row0u = hb.cx() / static_cast<float>(g_w), row0v = hb.cy() / static_cast<float>(g_h);  // the high-resolution panel's first row
    char b[1000];
    const char* ph = g_phase == Phase::kPlace ? "place" : (g_phase == Phase::kCarry ? "carry" : "idle");
    snprintf(b, sizeof b,
             "{\"ok\":true,\"enabled\":%d,\"ld\":%d,\"phase\":\"%s\",\"panel\":%d,\"focus\":%d,\"search\":\"%s\",\"list\":%zu,\"total\":%d,\"offset\":%d,\"cats\":%zu,"
             "\"key\":\"%s\",\"yaw\":%.1f,\"align\":%d,\"scatter\":%d,\"random\":%d,\"brush\":%d,\"stroke\":%zu,\"placed\":%d,\"virtual\":%d,\"suppressed\":%d,"
             "\"ghost\":{\"valid\":%d,\"kind\":\"%s\",\"hit\":[%.3f,%.3f,%.3f],\"pos\":[%.3f,%.3f,%.3f],\"yaw\":%.1f,\"tilt\":%.1f,\"roll\":%.1f},"
             "\"carry\":{\"active\":%d,\"waiting\":%d,\"oids\":%zu},\"line\":%zu,\"row0\":[%.4f,%.4f],\"rows\":%d}",
             Cfg().enabled ? 1 : 0, level_design::IsOn() ? 1 : 0, ph, g_panel ? 1 : 0, g_focus ? 1 : 0, sel::Esc(g_search.s).c_str(), g_list.size(), g_total, g_offset,
             g_cats.size(), sel::Esc(g_cur.key).c_str(), g_yaw, g_align ? 1 : 0, g_scatter ? 1 : 0, g_random ? 1 : 0, g_brush ? 1 : 0, g_stroke.items.size(), g_placed, g_virtual ? 1 : 0, g_suppressed ? 1 : 0,
             g_ghost.valid ? 1 : 0, g_ghost.kind, g_ghost.hit[0], g_ghost.hit[1], g_ghost.hit[2], g_ghost.origin[0], g_ghost.origin[1], g_ghost.origin[2],
             g_ghost.e.yaw, g_ghost.e.tilt, g_ghost.e.roll, g_carry.active ? 1 : 0, g_carry.waiting ? 1 : 0, g_carry.oids.size(), g_line.size(), row0u, row0v, g_panelRows);
    return b;
}

bool Num(const std::string& s, float* v) {
    char* e;
    *v = strtof(s.c_str(), &e);
    return e != s.c_str() && !*e && std::isfinite(*v);
}

// The rest of a command line from word `first` on: a key or a text may hold spaces ("road:Asphalt 2 Lanes").
std::string Words(const std::vector<std::string>& a, size_t first) {
    std::string t;
    for (size_t i = first; i < a.size(); ++i) t += (i > first ? " " : "") + a[i];
    return t;
}

}  // namespace

std::string Handle(const std::vector<std::string>& a) {
    if (a.size() < 2) return Err("usage: place status|open|close|list|cats|notice|line|pick|yaw|align|scatter|cursor|click|at|grab|drop|cancel|end");
    const std::string& c = a[1];
    if (c == "status") return StatusJson();
    if (!Cfg().enabled) return Err("place_tool is disabled: [place_tool] enabled=0");
    EnsureWorker();
    if (c == "list") {  // place list SEQ TOTAL OFFSET TOKEN...
        if (a.size() < 5) return Err("usage: place list SEQ TOTAL OFFSET TOKEN...");
        const unsigned seq = static_cast<unsigned>(atoi(a[2].c_str()));
        std::vector<pl::Entry> list;
        for (size_t i = 5; i < a.size(); ++i) {
            pl::Entry e;
            if (pl::ParseEntry(a[i], &e)) list.push_back(std::move(e));
        }
        std::lock_guard<std::mutex> l(g_m);
        if (!g_pendingKey.empty()) {  // `place pick KEY` asked for one entry: its box comes with it
            for (const pl::Entry& e : list) {
                if (e.key == g_pendingKey) {
                    g_pendingKey.clear();
                    StartPlaceLocked(e);
                    ++g_listVer;
                    return Ok();
                }
            }
        }
        if (seq < g_shownSeq) return Ok();  // an older answer than the one shown
        g_shownSeq = seq;
        g_kbRow = -1;
        ++g_listVer;
        g_list = std::move(list);
        g_total = atoi(a[3].c_str());
        g_offset = atoi(a[4].c_str());
        return Ok();
    }
    if (c == "cats") {
        std::vector<std::string> cats;
        for (size_t i = 2; i < a.size(); ++i) cats.push_back(pl::Dec(a[i]));
        std::lock_guard<std::mutex> l(g_m);
        g_cats = std::move(cats);
        return Ok();
    }
    if (c == "line") {  // place line [X Y Z ...]: the road being drawn, as the editor has it now (no points = none)
        std::vector<pl::LinePoint> v;
        if (!pl::ParseLine(a, 2, &v)) return Err("place line [X Y Z ...]");
        std::lock_guard<std::mutex> l(g_m);
        g_line = std::move(v);
        return Ok();
    }
    if (c == "notice") {
        std::string t;
        for (size_t i = 2; i < a.size(); ++i) t += (i > 2 ? " " : "") + pl::Dec(a[i]);
        Say(t, 3500);
        return Ok();
    }
    if (c == "reset") {  // tests: a clean panel (no search text, no page)
        std::lock_guard<std::mutex> l(g_m);
        ClosePanelLocked();
        EndLocked(false);
        g_search.s.clear(), g_list.clear(), g_total = g_offset = 0, g_shownSeq = 0, g_cat = -1, g_recentTab = false;
        g_scatter = g_random = g_brush = false;
        return Ok();
    }
    if (c == "open" || c == "close") {
        std::lock_guard<std::mutex> l(g_m);
        if (c == "open") OpenPanelLocked();
        else ClosePanelLocked();
        return Ok();
    }
    if (c == "pick" && a.size() >= 3) {  // place pick KEY: ask the editor for the entry, then start placing it
        {
            std::lock_guard<std::mutex> l(g_m);
            g_pendingKey = Words(a, 2);
        }
        SendQuery();  // takes g_m itself
        return Ok();
    }
    if (c == "yaw" && a.size() >= 3) {
        float v;
        if (!Num(a[2], &v)) return Err("place yaw DEGREES");
        std::lock_guard<std::mutex> l(g_m);
        g_yaw = pl::Wrap360(v);
        return Ok();
    }
    if (c == "align" && a.size() >= 3) {
        std::lock_guard<std::mutex> l(g_m);
        g_align = a[2] == "on" || a[2] == "1";
        return Ok();
    }
    if (c == "random" && a.size() >= 3) {
        std::lock_guard<std::mutex> l(g_m);
        g_random = a[2] == "on" || a[2] == "1";
        return Ok();
    }
    if (c == "scatter" && a.size() >= 3) {
        std::lock_guard<std::mutex> l(g_m);
        g_scatter = a[2] == "on" || a[2] == "1";
        if (g_scatter) g_brush = false;
        return Ok();
    }
    if (c == "brush" && a.size() >= 3) {
        std::lock_guard<std::mutex> l(g_m);
        g_brush = a[2] == "on" || a[2] == "1";
        if (g_brush) g_scatter = false;
        return Ok();
    }
    if (c == "cursor") {
        std::lock_guard<std::mutex> l(g_m);
        if (a.size() >= 3 && a[2] == "off") {
            g_virtual = false;
            return Ok();
        }
        float u, v;
        if (a.size() < 4 || !Num(a[2], &u) || !Num(a[3], &v)) return Err("place cursor U V | place cursor off");
        g_virtual = true, g_vu = u, g_vv = v;
        return Ok();
    }
    if (c == "click") {
        Push({Act::kPlace, {}});
        return Ok();
    }
    if (c == "key" && a.size() >= 3) {  // place key VK [shift] [ctrl]: that key's down edge, as the window's key hook delivers it
        const bool shift = a.size() > 3 && a[3] == "shift", ctrl = (a.size() > 3 && a[3] == "ctrl") || (a.size() > 4 && a[4] == "ctrl");
        const bool used = OnKeyEdge(atoi(a[2].c_str()), ctrl, shift, false);
        return std::string("{\"ok\":true,\"used\":") + (used ? "true" : "false") + "}";
    }
    if (c == "type" && a.size() >= 3) {  // place type TEXT...: the characters as key edges (the search box path)
        std::string t = Words(a, 2);
        int n = 0;
        for (char ch : t) {
            int vk = 0;
            bool shift = false;
            if (ch >= 'a' && ch <= 'z') vk = ch - 'a' + 'A';
            else if (ch >= 'A' && ch <= 'Z') vk = ch, shift = true;
            else if (ch >= '0' && ch <= '9') vk = ch;
            else if (ch == ' ') vk = pl::kVkSpace;
            else if (ch == '-') vk = 0xBD;
            else if (ch == '_') vk = 0xBD, shift = true;
            if (vk && OnKeyEdge(vk, false, shift, false)) ++n;
        }
        return "{\"ok\":true,\"typed\":" + std::to_string(n) + "}";
    }
    if (c == "wheel" && a.size() >= 3) {
        float v;
        if (!Num(a[2], &v)) return Err("place wheel NOTCHES");
        return std::string("{\"ok\":true,\"used\":") + (OnWheel(v, false) ? "true" : "false") + "}";
    }
    if ((c == "press" || c == "rpress") && a.size() >= 4) {  // press U V / rpress U V: a mouse button down at that screen point (the real mouse path)
        float u, v;
        if (!Num(a[2], &u) || !Num(a[3], &v)) return Err("place press U V");
        ld_select::MouseFrame f;
        f.w = g_w, f.h = g_h;
        f.x = u * static_cast<float>(g_w), f.y = v * static_cast<float>(g_h), f.u = u, f.v = v, f.inside = true;
        if (c == "press") f.lmb = f.lmb_pressed = true;
        else f.rmb_pressed = true;
        const bool used = OnMouseFrame(f, nullptr);
        return std::string("{\"ok\":true,\"used\":") + (used ? "true" : "false") + "}";
    }
    if (c == "at") {  // place at X Y Z [YAW]: straight to the editor, the way a click would (tests of the editor side)
        float p[3];
        for (int i = 0; i < 3; ++i) {
            if (a.size() < static_cast<size_t>(i + 3) || !Num(a[static_cast<size_t>(i + 2)], &p[i])) return Err("place at X Y Z [YAW]");
        }
        float yaw = 0;
        if (a.size() > 5) Num(a[5], &yaw);
        pl::Entry cur;
        {
            std::lock_guard<std::mutex> l(g_m);
            if (g_cur.key.empty()) return Err("no model picked (place pick KEY)");
            cur = g_cur;
        }
        Ghost g;
        g.valid = true;
        memcpy(g.hit, p, sizeof p);
        g.e.yaw = yaw;
        snprintf(g.kind, sizeof g.kind, "terrain");
        pl::OriginForHit(cur, g.e, p, g.origin);
        Event("{\"ev\":\"place\",\"act\":\"add\",\"kind\":\"" + sel::Esc(cur.kind) + "\",\"key\":\"" + sel::Esc(cur.key) + "\",\"items\":[" + ItemJson(g) + "]}");
        return Ok();
    }
    if (c == "grab") {
        Push({Act::kGrab, {}});
        return Ok();
    }
    if (c == "drop") {
        Push({Act::kDrop, {}});
        return Ok();
    }
    if (c == "cancel") {
        Push({Act::kCancelCarry, {}});
        return Ok();
    }
    if (c == "end") {
        std::lock_guard<std::mutex> l(g_m);
        ClosePanelLocked();
        EndLocked(true);
        return Ok();
    }
    return Err("unknown place command: " + c);
}

}  // namespace jc3mod::features::place_tool
