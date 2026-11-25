// In-game selection for level design mode, see ld_select.h. The game-independent parts (state, grammar, events, pick-reply parsing)
// are sel_state.cpp, the gizmo state machine is ld_gizmo.cpp; this file is the glue: one mutex around the state, a worker thread that
// picks at the cursor, refreshes the selected object's facts and carries out the gizmo's live moves (all through live_objects'
// game-thread jobs, which block), the events to the editor, and the selection outline (docs/research/GZ_ingame_gizmos.md §1.3).
#include "features/ld_select.h"

#include <Windows.h>
#include <intrin.h>

#include <atomic>
#include <cmath>
#include <condition_variable>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <algorithm>
#include <array>
#include <deque>
#include <map>
#include <set>
#include <mutex>
#include <thread>

#include "code_patch.h"
#include "config.h"
#include "features/camera.h"
#include "features/editor_link_server.h"
#include "features/game_jobs.h"
#include "features/editor_ops.h"
#include "features/group_math.h"
#include "features/ld_gizmo.h"
#include "features/house_live.h"
#include "features/ld_static.h"
#include "features/level_design.h"
#include "features/live_objects.h"
#include "features/live_roads.h"
#include "features/live_roads_handles.h"
#include "features/pick_math.h"
#include "features/place_tool.h"
#include "log.h"

namespace pm = jc3mod::pick_math;

namespace jc3mod::features::ld_select {
namespace {

std::mutex g_m;
sel::State g_state;
std::atomic<bool> g_mouse{false}, g_toggleReq{false}, g_snapOn{false};

// worker: pick requests, gizmo live moves, the periodic refresh of the selected object's facts
struct PickReq {
    float u, v;
    bool add;
    bool paste = false;  // Ctrl+V: the hit point goes to the editor as {"ev":"key","action":"paste","at":[x,y,z]}, no selection change
};
std::mutex g_wm;
std::condition_variable g_wcv;
std::deque<PickReq> g_picks;
std::vector<gizmo::Item> g_apply;  // the newest live-move request (older ones are superseded)
bool g_applyPending = false, g_applyFinal = false;
bool g_workerStarted = false;
std::atomic<bool> g_refreshNow{false};
// The selected object is not in the object map (yet): the worker retries every kRetryMs instead of its 1.5 s tick, for kRetryForMs
// after the selection changed. g_selAt = when it changed (GetTickCount64), for the log.
constexpr uint64_t kRetryMs = 100, kRetryForMs = 3000;
// Diagnosis (2026-11-06: after Ctrl+D the gizmo stayed on the original's place for 1.5 s+, cause unknown): what the gizmo read for the
// primary, so a later read that differs shows when and how far it changed. Worker thread only.
std::atomic<bool> g_firstRead{false};  // set by Notify (any thread)
std::string g_readOid;
float g_readPos[3] = {};
constexpr uint64_t kReadLogMs = 5000;
std::atomic<bool> g_retrySoon{false}, g_missLogged{false};
std::atomic<uint64_t> g_selAt{0};

// After a refresh: was the gizmo placed (ok) for `oid`? Logs how long after the selection change it took when it was not at once.
void NoteGizmo(const std::string& oid, bool ok, const std::string& why) {
    const uint64_t dt = GetTickCount64() - g_selAt.load();
    if (ok) {
        if (g_missLogged.exchange(false)) LOG("ld_select: gizmo on %s %llu ms after the selection changed", oid.c_str(), static_cast<unsigned long long>(dt));
        g_retrySoon = false;
        return;
    }
    g_retrySoon = dt < kRetryForMs;
    if (!g_missLogged.exchange(true)) LOG("ld_select: gizmo: %s not readable yet (%s), %llu ms after the selection changed: retrying every %llu ms",
                                           oid.c_str(), why.c_str(), static_cast<unsigned long long>(dt), static_cast<unsigned long long>(kRetryMs));
}

void Worker();

// The live scale per oid as the worker thread sees it (the game thread owns g_scale below and mirrors it here).
std::mutex g_scaleM;
std::map<uint64_t, std::array<float, 3>> g_scaleMirror;

// Static buildings have no object id: the gizmo works on a 48-bit handle (hash of the "<loc>#fl<i>" id), looked up here for events.
std::mutex g_hm;
std::map<uint64_t, std::string> g_handleId;

uint64_t StaticHandle(const std::string& id) {
    uint64_t h = 1469598103934665603ull;
    for (char c : id) h = (h ^ static_cast<unsigned char>(c)) * 1099511628211ull;
    h &= 0xffffffffffffull;
    std::lock_guard<std::mutex> l(g_hm);
    g_handleId[h] = id;
    return h;
}

bool StaticIdOf(uint64_t handle, std::string* id) {
    std::lock_guard<std::mutex> l(g_hm);
    auto it = g_handleId.find(handle);
    if (it == g_handleId.end()) return false;
    *id = it->second;
    return true;
}

// Debug / scripting (`gizmo hit|drag|draw|stats`). The selected item as the gizmo was given it (for the layout the commands compute).
std::mutex g_itemM;
// What the gizmo works on, as last given to it: the primary item (the frame), whether it is editable, the reason the scale icon is
// disabled, and a prefab group's parts (their matrices as of the primary's `prim`).
struct SelCache {
    gizmo::Item prim;
    bool valid = false, editable = false, is_static = false;
    std::string scale_block;
    std::vector<gizmo::Item> parts;
    std::vector<gizmo::Item> group;  // SL-B1: a multi-selection's gizmo items (the frame / handles are computed from all of them)
    int group_primary = 0;
} g_sel;
std::atomic<bool> g_scriptedDrag{false}, g_drawOn{true}, g_nudgeHeld{false};
// SL-B1: > 0 while a multi-selection is on the gizmo: its first g_multiMain items are the selected ones (the `xf` events report only
// them), their prefab parts follow after them as plain gizmo items (moved by the same rigid group transform). 0 = one item.
std::atomic<int> g_multiMain{0};
std::atomic<int> g_drawTris{0}, g_drawTexts{0};

void CacheSel(const gizmo::Item* it, bool editable, bool is_static, const char* scale_block, const std::vector<gizmo::Item>* parts) {
    std::lock_guard<std::mutex> l(g_itemM);
    g_sel.valid = it != nullptr;
    g_sel.parts.clear();
    g_sel.group.clear();
    if (!it) return;
    g_sel.prim = *it;
    g_sel.editable = editable, g_sel.is_static = is_static;
    g_sel.scale_block = scale_block ? scale_block : "";
    if (parts) g_sel.parts = *parts;
}

// The primary's new matrices -> the primary and every part of its group (each keeps its place relative to the primary).
std::vector<gizmo::Item> ExpandGroup(const gizmo::Item* items, int n) {
    std::vector<gizmo::Item> out(items, items + n);
    std::lock_guard<std::mutex> l(g_itemM);
    if (n >= 1 && g_sel.valid && !g_sel.parts.empty() && items[0].oid == g_sel.prim.oid) {
        for (const gizmo::Item& part : g_sel.parts) {
            gizmo::Item q = part;
            if (group::FollowPrimary(g_sel.prim.xf, items[0].xf, part.xf, q.xf)) out.push_back(q);
        }
    }
    return out;
}

// worker actions from the keys (nudge, drop onto the ground, wake physics)
struct Action {
    enum Kind { kNudge, kDrop, kPhysics } kind;
    float d[3];
};
std::deque<Action> g_actions;
void RunAction(const Action& a);

std::string Err(const std::string& m) { return "{\"ok\":false,\"error\":\"" + sel::Esc(m) + "\"}"; }

void Kick() {
    std::lock_guard<std::mutex> l(g_wm);
    if (!g_workerStarted) {
        g_workerStarted = true;
        std::thread(Worker).detach();
    }
    g_wcv.notify_one();
}

std::string Hex12(uint64_t v) {  // objectid48 (12 digits) or a full key (16 digits, >= 2^48: a live-spawned instance)
    char b[24];
    snprintf(b, sizeof b, v >> 48 ? "%016llx" : "%012llx", static_cast<unsigned long long>(v));
    return b;
}

std::string Floats(const float* v, int n) {
    std::string o = "[";
    char b[40];
    for (int i = 0; i < n; ++i) {
        snprintf(b, sizeof b, "%.9g", v[i]);
        o += (i ? "," : "") + std::string(b);
    }
    return o + "]";
}

// --- gizmo callbacks ---------------------------------------------------------------------------------------------------

std::string ItemId(uint64_t handle) {
    std::string sid;
    return StaticIdOf(handle, &sid) ? sid : Hex12(handle);
}

void OnXf(const gizmo::XfEvent& e) {
    const char* phase = e.phase == gizmo::Phase::Drag ? "drag" : (e.phase == gizmo::Phase::End ? "end" : "cancel");
    const char* mode = e.mode == gizmo::Mode::Move ? "move" : (e.mode == gizmo::Mode::Rotate ? "rotate" : "scale");
    const std::vector<gizmo::Item> all = ExpandGroup(e.items, e.count);  // the group's parts follow the primary
    std::vector<sel::XfEntry> entries;
    const int multi = g_multiMain.load();
    if (multi > 0) {  // SL-B1: one entry per selected item; their parts ride along (the editor moves each entity's parts itself)
        for (int i = 0; i < e.count && i < multi; ++i) {
            sel::XfEntry x;
            x.id = ItemId(e.items[i].oid);
            memcpy(x.xf, e.items[i].xf, sizeof x.xf);
            memcpy(x.scale, e.items[i].scale, sizeof x.scale);
            entries.push_back(x);
        }
        editor_link::PushEvent(sel::EvXf(phase, mode, entries, e.has_scale));
        return;
    }
    for (int i = 0; i < e.count; ++i) {
        sel::XfEntry x;
        x.id = ItemId(e.items[i].oid);
        memcpy(x.xf, e.items[i].xf, sizeof x.xf);
        memcpy(x.scale, e.items[i].scale, sizeof x.scale);
        entries.push_back(x);
    }
    for (size_t i = static_cast<size_t>(e.count); i < all.size() && !entries.empty(); ++i) {
        sel::XfPart part;
        part.id = Hex12(all[i].oid);
        memcpy(part.xf, all[i].xf, sizeof part.xf);
        entries[0].parts.push_back(part);
    }
    editor_link::PushEvent(sel::EvXf(phase, mode, entries, e.has_scale));
}

void OnApply(const gizmo::Item* items, int n, bool final) {  // gizmo lock held: queue only
    const std::vector<gizmo::Item> all = ExpandGroup(items, n);
    if (final && n >= 1) {  // the drag's result is the selection's pose now: End / nudges start from here, not from where it was picked
        std::lock_guard<std::mutex> l(g_itemM);
        if (g_sel.valid && g_sel.prim.oid == items[0].oid) {
            g_sel.prim = all[0];
            for (size_t i = 0; i < g_sel.parts.size() && i + 1 < all.size(); ++i) g_sel.parts[i] = all[i + 1];
        }
    }
    {
        std::lock_guard<std::mutex> l(g_wm);
        g_apply = all;
        g_applyFinal = final;
        g_applyPending = true;
    }
    Kick();
}

void OnChanged(gizmo::Mode m, gizmo::Space s, bool snap_on) {
    sel::Gizmo g;
    {
        std::lock_guard<std::mutex> l(g_m);
        g_state.gizmo.mode = static_cast<sel::GizmoMode>(static_cast<int>(m));
        g_state.gizmo.space = s == gizmo::Space::Local ? sel::GizmoSpace::kLocal : sel::GizmoSpace::kWorld;
        ++g_state.version;
        g = g_state.gizmo;
    }
    g_snapOn = snap_on;
    editor_link::PushEvent(sel::EvGizmo(g));
}

void OnInputToggle() { g_toggleReq = true; }

gizmo::Gizmo& Gz() {
    static gizmo::Gizmo* g = [] {
        auto* z = new gizmo::Gizmo();
        gizmo::Callbacks cb;
        cb.on_xf = OnXf;
        cb.on_apply = OnApply;
        cb.on_changed = OnChanged;
        cb.on_input_toggle = OnInputToggle;
        z->SetCallbacks(cb);
        return z;
    }();
    return *g;
}

std::atomic<int> g_canvasW{0}, g_canvasH{0};  // the size Draw last drew in (render thread): the fallback for a RenderView without a size

bool GetView(int w, int h, gizmo::View* out) {
    camera::RenderView v;
    if (!camera::LastRenderView(&v)) return false;
    if (w <= 0 && v.width <= 0) w = g_canvasW.load();
    if (h <= 0 && v.height <= 0) h = g_canvasH.load();
    memcpy(out->xf, v.xf, sizeof out->xf);
    out->fov_v = v.fov_rad;
    out->aspect = v.aspect;
    out->w = static_cast<float>(w > 0 ? w : v.width);
    out->h = static_cast<float>(h > 0 ? h : v.height);
    return true;
}

// --- worker ------------------------------------------------------------------------------------------------------------

void DoPick(const PickReq& r) {
    char u[32], v[32];
    snprintf(u, sizeof u, "%.5f", r.u);
    snprintf(v, sizeof v, "%.5f", r.v);
    const std::string reply = live_objects::Handle({"pick", u, v});
    if (r.paste) {  // whatever the ray hits (terrain, an object, a building) is where the editor centres the pasted copies
        bool ok = false, hit = false;
        float pos[3] = {};
        if (sel::JsonBool(reply, "ok", &ok) && ok && sel::JsonBool(reply, "hit", &hit) && hit && sel::JsonFloats(reply, "pos", 3, pos)) {
            char ev[160];
            snprintf(ev, sizeof ev, "{\"ev\":\"key\",\"action\":\"paste\",\"at\":[%.3f,%.3f,%.3f]}", pos[0], pos[1], pos[2]);
            LOG("ld_select: paste at (%.2f %.2f %.2f) (pick at %.3f %.3f)", pos[0], pos[1], pos[2], r.u, r.v);
            editor_link::PushEvent(ev);
        } else {
            LOG("ld_select: paste: the pick at %.3f %.3f hit nothing: %.200s", r.u, r.v, reply.c_str());
            Notice("PASTE: AIM AT THE GROUND OR AN OBJECT");
        }
        return;
    }
    std::vector<sel::ClickItem> items;
    std::string err;
    if (!sel::ClickFromPick(reply, &items, &err)) {
        LOG("ld_select: click pick failed: %s", err.c_str());
        return;
    }
    // RL-6 / N3: the road a click names (live_roads::RoadOfClick): on the terrain, the road there is what was clicked; behind an object or
    // a static, the road under it goes along as `under`, and the editor selects it when the click is on the object already selected
    std::vector<sel::ClickItem> under;
    const live_roads::ClickRoad road = live_roads::RoadOfClick(reply);
    if ((road.on && items.empty()) || road.under) {
        sel::ClickItem c;
        c.kind = "road", c.oid = road.road.oid, c.loc = road.road.loc, c.cls = "CRoadObject";
        memcpy(c.pos, road.pos, sizeof c.pos);
        (road.on ? items : under).push_back(c);
        LOG("ld_select: click %s road %s (%s, %.2f m from its line, half width %.2f m)", road.on ? "on" : "behind an object, under it:",
            road.road.oid.c_str(), road.road.loc.c_str(), road.road.dist, road.road.radius);
    }
    for (sel::ClickItem& it : items) {
        if (it.kind != "static") continue;
        const float pos[3] = {it.pos[0], it.pos[1], it.pos[2]};
        const std::string rr = game_jobs::Run(game_jobs::kPostSim, "static resolve", [pos] {
            ld_static::Hit h;
            if (!ld_static::Resolve(pos, &h)) return std::string("{\"ok\":false,\"error\":\"no static instance contains the hit point\"}");
            return "{\"ok\":true,\"loc\":" + game_jobs::Quote(h.loc) + ",\"set\":\"" + h.set + "\",\"index\":" + std::to_string(h.index) +
                   ",\"n\":" + std::to_string(h.candidates) + "}";
        }, 2000);
        bool ok = false;
        unsigned idx = 0, n = 0;
        if (sel::JsonBool(rr, "ok", &ok) && ok && sel::JsonString(rr, "loc", &it.loc) && sel::JsonString(rr, "set", &it.mdic_set) &&
            sel::JsonUInt(rr, "index", &idx)) {
            sel::JsonUInt(rr, "n", &n);
            it.mdic_index = static_cast<int>(idx);
            it.id = sel::StaticId(it.loc, it.mdic_set == "nl", it.mdic_index);
            LOG("ld_select: static click -> %s (%u instance boxes contain the hit)", it.id.c_str(), n);
        } else {
            LOG("ld_select: static click: %s", rr.c_str());
        }
    }
    editor_link::PushEvent(sel::EvSelClick(items, r.add, under));
}

// Static drag ghosts, game thread only: id -> the translucent copy.
std::map<std::string, uint8_t*> g_ghosts;

void GhostJobBody(const std::vector<gizmo::Item>& items, bool final) {
    for (const gizmo::Item& it : items) {
        std::string id;
        if (!StaticIdOf(it.oid, &id)) continue;
        if (house_live::IsHouseId(id, nullptr)) {  // HL-2: a whole building moves itself, no ghost
            if (final) house_live::DragEnd(id);
            else house_live::DragTo(id, it.xf);
            continue;
        }
        auto g = g_ghosts.find(id);
        if (final) {
            if (g != g_ghosts.end()) {
                ld_static::FreeGhost(g->second);
                g_ghosts.erase(g);
            }
            continue;
        }
        if (g == g_ghosts.end()) {
            uint8_t* mi = ld_static::Instance(id);
            uint8_t* ghost = mi ? ld_static::CreateGhost(mi, it.xf) : nullptr;
            if (!ghost) {
                static int logged = 0;
                if (logged++ < 3) LOG("ld_select: ghost for %s could not be created", id.c_str());
                continue;
            }
            g_ghosts[id] = ghost;
        } else {
            ld_static::MoveGhost(g->second, it.xf);
        }
    }
}

void DoApply(const std::vector<gizmo::Item>& all, bool final) {
    std::vector<gizmo::Item> items, statics;
    for (const gizmo::Item& it : all) {
        std::string sid;
        (StaticIdOf(it.oid, &sid) ? statics : items).push_back(it);
    }
    if (!statics.empty()) {
        game_jobs::Run(game_jobs::kPostSim, "static ghost", [statics, final] {
            GhostJobBody(statics, final);
            return std::string("{\"ok\":true}");
        }, 2000);
    }
    if (items.empty()) return;
    std::vector<std::string> a = {"obj", "move"};
    for (const gizmo::Item& it : items) {
        a.push_back(Hex12(it.oid));
        for (int i = 0; i < 16; ++i) {
            char b[40];
            snprintf(b, sizeof b, "%.9g", it.xf[i]);
            a.push_back(b);
        }
    }
    const std::string r = live_objects::Handle(a);
    if (r.rfind("{\"ok\":false", 0) == 0) {
        static int logged = 0;
        if (logged++ < 5) LOG("ld_select: live move refused: %.200s", r.c_str());
    }
}

std::string Floats1(float v) {
    char b[40];
    snprintf(b, sizeof b, "%.6g", v);
    return b;
}

void DoApplyScale(const std::vector<gizmo::Item>& items);

void RefreshStatic(const sel::Item& item) {
    const std::string id = item.oid;
    const std::string reply = game_jobs::Run(game_jobs::kPostSim, "static get", [id] {
        if (house_live::IsHouseId(id, nullptr)) {  // HL-2: the editor's frame is the pivot (sel xf); loaded = a part of it is
            return std::string("{\"ok\":true,\"found\":") + (house_live::Loaded(id) ? "true" : "false") + ",\"house\":true}";
        }
        uint8_t* mi = ld_static::Instance(id);
        if (!mi) return std::string("{\"ok\":true,\"found\":false}");
        float xf[16];
        bool from_matrix = false;
        ld_static::ReadMatrix(mi, xf, &from_matrix);
        return "{\"ok\":true,\"found\":true,\"from_matrix\":" + std::string(from_matrix ? "true" : "false") + ",\"xf\":" + Floats(xf, 16) + "}";
    }, 2000);
    bool found = false, from_matrix = false;
    sel::JsonBool(reply, "found", &found);
    sel::JsonBool(reply, "from_matrix", &from_matrix);
    {
        std::lock_guard<std::mutex> l(g_m);
        if (sel::Item* it = g_state.Find(id)) {
            it->loaded = found, it->movable = found, it->why = found ? (from_matrix ? "" : "pivot guessed from the box centre") : "location not loaded";
        }
    }
    gizmo::Item gi;
    gi.oid = StaticHandle(id);
    bool house = false;
    sel::JsonBool(reply, "house", &house);
    if (found && house && !item.has_xf) {
        std::lock_guard<std::mutex> l(g_m);
        if (sel::Item* it = g_state.Find(id)) it->movable = false, it->why = "waiting for the editor's frame (sel xf)";
        found = false;
    }
    if (found && (house ? (memcpy(gi.xf, item.xf, sizeof gi.xf), true) : sel::JsonFloats(reply, "xf", 16, gi.xf))) {
        if (item.has_xf) {  // the editor's matrix beats the guess from the render slot
            memcpy(gi.xf, item.xf, sizeof gi.xf);
            std::lock_guard<std::mutex> l(g_m);
            if (sel::Item* it = g_state.Find(id)) it->why.clear();
        }
        if (Gz().Dragging()) return;
        Gz().SetSelection(&gi, 1, 0, item.editable);
        CacheSel(&gi, item.editable, true, house ? "not for buildings" : "scale applies on build", nullptr);
        Gz().SetModeAllowed(gizmo::Mode::Scale, false, "scale applies on build");
    } else {
        CacheSel(nullptr, false, false, nullptr, nullptr);
        Gz().ClearSelection();
    }
}

// SL-B1: one item's pose for a multi-selection (an object: `obj get`; a static piece / house: as RefreshStatic). Its facts go into
// g_state; *parts gets a prefab's other objects. False = not loaded (left out of the gizmo).
bool MultiPose(const sel::Item& item, gizmo::Item* gi, bool* movable, std::vector<gizmo::Item>* parts) {
    const std::string id = item.oid;
    bool found = false;
    std::string why;
    if (item.is_static && id.find('#') != std::string::npos) {
        const std::string reply = game_jobs::Run(game_jobs::kPostSim, "static get", [id] {
            if (house_live::IsHouseId(id, nullptr)) return std::string("{\"ok\":true,\"found\":") + (house_live::Loaded(id) ? "true" : "false") + "}";
            uint8_t* mi = ld_static::Instance(id);
            if (!mi) return std::string("{\"ok\":true,\"found\":false}");
            float xf[16];
            bool from_matrix = false;
            ld_static::ReadMatrix(mi, xf, &from_matrix);
            return "{\"ok\":true,\"found\":true,\"xf\":" + Floats(xf, 16) + "}";
        }, 2000);
        sel::JsonBool(reply, "found", &found);
        gi->oid = StaticHandle(id);
        if (found && item.has_xf) memcpy(gi->xf, item.xf, sizeof gi->xf);  // the editor's matrix (a house's frame: only this)
        else if (found && (house_live::IsHouseId(id, nullptr) || !sel::JsonFloats(reply, "xf", 16, gi->xf))) found = false, why = "waiting for the editor's frame (sel xf)";
        *movable = found;
    } else {
        const std::string reply = live_objects::Handle({"obj", "get", id});
        sel::Item facts = item;
        sel::ApplyObjGet(reply, &facts);
        gi->oid = strtoull(id.c_str(), nullptr, 16);
        found = facts.loaded && sel::JsonFloats(reply, "xf", 16, gi->xf);
        *movable = facts.movable;
        why = facts.why;
        const std::vector<std::string> part_replies = live_objects::GetMany(item.parts);
        for (size_t pi_i = 0; pi_i < item.parts.size(); ++pi_i) {
            const std::string& po = item.parts[pi_i];
            const std::string& pr = part_replies[pi_i];
            gizmo::Item pi;
            pi.oid = strtoull(po.c_str(), nullptr, 16);
            bool pf = false;
            if (sel::JsonBool(pr, "found", &pf) && pf && sel::JsonFloats(pr, "xf", 16, pi.xf)) parts->push_back(pi);
        }
    }
    std::lock_guard<std::mutex> l(g_m);
    if (sel::Item* it = g_state.Find(id)) it->loaded = found, it->movable = found && *movable, it->why = found ? why : "not loaded";
    return found;
}

// SL-B1: several items on the gizmo as one rigid group around the primary (houses through house_live, statics as ghosts, objects
// through `obj move`: DoApply sorts them). Scale is off for groups; nudges / End act on single selections only.
void RefreshMulti(const std::vector<sel::Item>& items, int primary) {
    std::vector<gizmo::Item> main, parts;
    int prim = 0;
    bool editable = true;
    for (size_t k = 0; k < items.size(); ++k) {
        gizmo::Item gi;
        bool movable = false;
        if (!MultiPose(items[k], &gi, &movable, &parts)) continue;
        if (static_cast<int>(k) == primary) prim = static_cast<int>(main.size());
        editable = editable && items[k].editable && movable;
        main.push_back(gi);
    }
    if (Gz().Dragging()) return;
    NoteGizmo(items.empty() ? std::string() : items[primary < static_cast<int>(items.size()) ? primary : 0].oid, !main.empty(), "no item readable");
    if (main.empty()) {
        g_multiMain = 0;
        CacheSel(nullptr, false, false, nullptr, nullptr);
        Gz().ClearSelection();
        return;
    }
    std::vector<gizmo::Item> all = main;
    all.insert(all.end(), parts.begin(), parts.end());
    g_multiMain = static_cast<int>(main.size());
    Gz().SetSelection(all.data(), static_cast<int>(all.size()), prim, editable);
    CacheSel(&main[prim], editable, false, "not for groups", nullptr);
    {
        std::lock_guard<std::mutex> l(g_itemM);
        g_sel.group = all, g_sel.group_primary = prim;
    }
    Gz().SetModeAllowed(gizmo::Mode::Scale, false, "not for groups");
}

void Refresh() {
    sel::Item item;
    std::vector<sel::Item> many;
    int primary = 0;
    {
        std::lock_guard<std::mutex> l(g_m);
        const sel::Item* p = g_state.Primary();
        if (!p) {
            g_retrySoon = false;
            return;
        }
        item = *p;
        if (g_state.items.size() > 1) many = g_state.items, primary = g_state.primary;
    }
    if (!many.empty()) return RefreshMulti(many, primary);
    g_retrySoon = false;
    g_multiMain = 0;
    if (item.is_static && item.oid.find('#') != std::string::npos) return RefreshStatic(item);  // (no fast retry: statics stream with their location)
    const std::string reply = live_objects::Handle({"obj", "get", item.oid});
    sel::Item facts = item;
    sel::ApplyObjGet(reply, &facts);
    {
        std::lock_guard<std::mutex> l(g_m);
        if (sel::Item* it = g_state.Find(item.oid)) {
            it->loaded = facts.loaded, it->movable = facts.movable, it->why = facts.why;
        }
    }
    if (Gz().Dragging()) return;  // a drag owns the gizmo (and the parts' start matrices)
    gizmo::Item gi;
    gi.oid = strtoull(item.oid.c_str(), nullptr, 16);
    const bool have_xf = facts.loaded && sel::JsonFloats(reply, "xf", 16, gi.xf);
    NoteGizmo(item.oid, have_xf, facts.why.empty() ? reply.substr(0, 120) : facts.why);
    if (have_xf) {  // diagnosis: the first read after a selection change, and any later read that differs (not during our own drag)
        const unsigned long long dt = GetTickCount64() - g_selAt.load();
        const float* p = gi.xf + 12;
        std::string key;
        sel::JsonString(reply, "oid_raw", &key);
        if (g_firstRead.exchange(false)) {
            LOG("ld_select: gizmo read %s (game key %s) at (%.2f %.2f %.2f), %llu ms after the selection changed", item.oid.c_str(), key.c_str(), p[0], p[1], p[2], dt);
        } else if (g_readOid == item.oid && dt < kReadLogMs &&
                   std::fabs(p[0] - g_readPos[0]) + std::fabs(p[1] - g_readPos[1]) + std::fabs(p[2] - g_readPos[2]) > 0.05f) {
            LOG("ld_select: gizmo read %s now at (%.2f %.2f %.2f), was (%.2f %.2f %.2f), %llu ms after the selection changed", item.oid.c_str(), p[0], p[1], p[2],
                g_readPos[0], g_readPos[1], g_readPos[2], dt);
        }
        g_readOid = item.oid;
        memcpy(g_readPos, p, sizeof g_readPos);
    }
    if (have_xf) {
        {
            std::lock_guard<std::mutex> l(g_scaleM);
            auto it = g_scaleMirror.find(gi.oid);
            if (it != g_scaleMirror.end()) memcpy(gi.scale, it->second.data(), sizeof gi.scale);
        }
        std::vector<gizmo::Item> parts;  // a prefab group: the other top-level objects of the entity
        const std::vector<std::string> part_replies = live_objects::GetMany(item.parts);  // one game-thread job, not one frame per part
        for (size_t pi_i = 0; pi_i < item.parts.size(); ++pi_i) {
            const std::string& po = item.parts[pi_i];
            const std::string& pr = part_replies[pi_i];
            gizmo::Item pi;
            pi.oid = strtoull(po.c_str(), nullptr, 16);
            bool pf = false;
            if (sel::JsonBool(pr, "found", &pf) && pf && sel::JsonFloats(pr, "xf", 16, pi.xf)) parts.push_back(pi);
        }
        // scale preview: static / body-less props only (obj scale refuses the rest); the editor still stores the scale
        std::string cls, block;
        unsigned motion = 0;
        bool rigid = false;
        sel::JsonString(reply, "cls", &cls);
        sel::JsonBool(reply, "rigid", &rigid);
        sel::JsonUInt(reply, "motion", &motion);
        if (!item.parts.empty()) block = "not for groups";
        else if (cls.find("RigidObject") == std::string::npos || !rigid) block = "not for this kind";
        else if (motion >= 2) block = "scale applies on build";
        const bool editable = item.editable && !item.is_static && facts.movable;
        Gz().SetSelection(&gi, 1, 0, editable);  // resets the mode flags
        CacheSel(&gi, editable, false, block.c_str(), &parts);
        if (!block.empty()) Gz().SetModeAllowed(gizmo::Mode::Scale, false, block.c_str());
    } else {
        CacheSel(nullptr, false, false, nullptr, nullptr);
        Gz().ClearSelection();
    }
}

void Worker() {
    for (;;) {
        PickReq req{};
        bool have = false, apply = false, have_act = false;
        std::vector<gizmo::Item> items;
        bool final = false;
        Action act{};
        {
            std::unique_lock<std::mutex> l(g_wm);
            g_wcv.wait_for(l, std::chrono::milliseconds(g_retrySoon.load() ? kRetryMs : 1500),
                           [] { return !g_picks.empty() || g_applyPending || g_refreshNow.load() || !g_actions.empty(); });
            if (!g_actions.empty()) {
                act = g_actions.front();
                g_actions.pop_front();
                have_act = true;
            }
            if (!g_picks.empty()) {
                req = g_picks.front();
                g_picks.pop_front();
                have = true;
            }
            if (g_applyPending) {
                items.swap(g_apply);
                final = g_applyFinal;
                g_applyPending = false;
                apply = true;
            }
        }
        if (apply) {
            if (Gz().GetMode() == gizmo::Mode::Scale) {
                DoApplyScale(items);
            } else {
                DoApply(items, final);
            }
        }
        if (have) DoPick(req);
        if (have_act) RunAction(act);
        if (!apply || g_refreshNow.load()) {  // not while a drag streams moves, unless asked
            g_refreshNow = false;
            Refresh();
        }
    }
}

void RequestPick(float u, float v, bool add, bool paste = false) {
    {
        std::lock_guard<std::mutex> l(g_wm);
        if (g_picks.size() < 4) g_picks.push_back({u, v, add, paste});
    }
    Kick();
}

// Selection changed (command, Esc): the gizmo follows. Outside g_m.
void Notify() {
    sel::State copy;
    {
        std::lock_guard<std::mutex> l(g_m);
        copy = g_state;
    }
    if (copy.Empty()) {
        CacheSel(nullptr, false, false, nullptr, nullptr);
        Gz().ClearSelection();
        Gz().SetLabel("");
        return;
    }
    const sel::Item* p = copy.Primary();
    std::string label = p ? (p->name.empty() ? p->oid : p->name) : "";
    if (p && p->name.empty()) {
        const size_t h = p->oid.rfind('#');
        if (h != std::string::npos) {  // a static building: "island_statics #fl1" instead of the whole path
            const size_t slash = p->oid.rfind('/', h);
            label = p->oid.substr(slash == std::string::npos ? 0 : slash + 1, h - (slash == std::string::npos ? 0 : slash + 1)) + " #" + p->oid.substr(h + 1);
        }
    }
    Gz().SetLabel(label.c_str());
    g_selAt = GetTickCount64();
    g_missLogged = false;
    g_firstRead = true;
    g_refreshNow = true;
    Kick();
}

// --- outline (game thread) ----------------------------------------------------------------------------------------------

constexpr uintptr_t kVehicleOutlineOn = 0x140f916e0, kVehicleOutlineOff = 0x140f91800;
constexpr size_t kMiFlags = 0xc, kMiThick = 0x82, kMiColor = 0x84, kMiDirty = 0x70;
constexpr uint32_t kNoDepth = 0x400000;  // OUTLINE_EFFECT_NO_DEPTH: drawn through walls
constexpr uint32_t kWhite = 0xFFFFFFFFu, kGrey = 0xFF808080u;
constexpr size_t kGoChildren = 0x80;
constexpr int kMaxInstances = 64;

struct Saved {
    uint8_t* mi;
    bool had_flag;
    uint32_t color;
    uint8_t thick;
};
struct OutlineRec {
    uint64_t oid = 0;
    std::string sid;  // static building id, empty for game objects
    uint8_t* go = nullptr;
    uint32_t color = 0;
    bool vehicle = false;
    std::vector<Saved> saved;
    unsigned frame = 0;
};
std::vector<OutlineRec> g_out;  // game thread only

// SEH-only (no C++ objects): the model instances of `o` and its children into out[0..cap).
int CollectInstances(uint8_t* o, uint8_t** out, int cap, int depth) {
    int n = 0;
    __try {
        void** vt = *reinterpret_cast<void***>(o);
        const int count = reinterpret_cast<int (*)(void*)>(vt[0xf8 / 8])(o);
        for (int i = 0; i < count && i < 16 && n < cap; ++i) {
            if (uint8_t* mi = reinterpret_cast<uint8_t* (*)(void*, int)>(vt[0xe8 / 8])(o, i)) out[n++] = mi;
        }
        if (uint8_t* mi = reinterpret_cast<uint8_t* (*)(void*)>(vt[0xf0 / 8])(o)) {
            if (n < cap) out[n++] = mi;
        }
        if (depth < 4) {
            uint8_t* b = *reinterpret_cast<uint8_t**>(o + kGoChildren);
            uint8_t* e = *reinterpret_cast<uint8_t**>(o + kGoChildren + 8);
            if (b && e > b && (e - b) / 16 <= 64) {
                for (uint8_t* c = b; c < e && n < cap; c += 16) {
                    if (uint8_t* child = *reinterpret_cast<uint8_t**>(c)) n += CollectInstances(child, out + n, cap - n, depth + 1);
                }
            }
        }
    } __except (EXCEPTION_EXECUTE_HANDLER) {
    }
    return n;
}

void WriteOutline(uint8_t* mi, uint32_t color, uint8_t thick) {
    __try {
        if (*reinterpret_cast<uint32_t*>(mi + kMiColor) != color || mi[kMiThick] != thick) {
            *reinterpret_cast<uint32_t*>(mi + kMiColor) = color;
            mi[kMiThick] = thick;
            _InterlockedOr(reinterpret_cast<volatile long*>(mi + kMiDirty), 1);
        }
        *reinterpret_cast<uint32_t*>(mi + kMiFlags) |= kNoDepth;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
    }
}

void ReadOutline(uint8_t* mi, bool* had, uint32_t* color, uint8_t* thick) {
    __try {
        *had = (*reinterpret_cast<uint32_t*>(mi + kMiFlags) & kNoDepth) != 0;
        *color = *reinterpret_cast<uint32_t*>(mi + kMiColor);
        *thick = mi[kMiThick];
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        *had = false, *color = 0, *thick = 0;
    }
}

void RestoreOutline(const Saved& s) {
    __try {
        if (!s.had_flag) *reinterpret_cast<uint32_t*>(s.mi + kMiFlags) &= ~kNoDepth;
        *reinterpret_cast<uint32_t*>(s.mi + kMiColor) = s.color;
        s.mi[kMiThick] = s.thick;
        _InterlockedOr(reinterpret_cast<volatile long*>(s.mi + kMiDirty), 1);
    } __except (EXCEPTION_EXECUTE_HANDLER) {
    }
}

void VehicleOutline(uint8_t* go, bool on, const float rgba[4]) {
    __try {
        if (on) {
            reinterpret_cast<void (*)(void*, int, const float*)>(ExeAddress(kVehicleOutlineOn))(go - 8, 1, rgba);
        } else {
            reinterpret_cast<void (*)(void*, int)>(ExeAddress(kVehicleOutlineOff))(go - 8, 1);
        }
    } __except (EXCEPTION_EXECUTE_HANDLER) {
    }
}

void ApplyStaticOutline(OutlineRec& r) {
    uint8_t* mi = ld_static::Instance(r.sid);
    if (!mi) {
        r.go = nullptr;
        r.saved.clear();
        return;
    }
    if (mi != r.go) {
        r.go = mi;
        r.saved.clear();
        LOG("ld_select: outline on static %s", r.sid.c_str());
    }
    if (r.saved.empty()) {
        Saved s{mi, false, 0, 0};
        ReadOutline(mi, &s.had_flag, &s.color, &s.thick);
        r.saved.push_back(s);
    }
    const int w = config::Get().level_design.outline_width;
    WriteOutline(mi, r.color, static_cast<uint8_t>(w < 0 ? 0 : (w > 255 ? 255 : w)));
}

void ApplyOutline(OutlineRec& r) {
    if (!r.sid.empty()) return ApplyStaticOutline(r);
    std::string cls;
    uint8_t* go = live_objects::FindLoaded(r.oid, &cls);
    if (!go) {  // streamed out: nothing of it is safe to touch any more
        r.go = nullptr;
        r.saved.clear();
        return;
    }
    if (go != r.go) {  // a new object behind the id: the saved pointers belonged to the old one
        r.go = go;
        r.saved.clear();
        r.frame = 0;
        r.vehicle = cls.find("Vehicle") != std::string::npos;
        LOG("ld_select: outline on %s (%s%s)", Hex12(r.oid).c_str(), cls.c_str(), r.vehicle ? ", vehicle route" : "");
    }
    if (r.vehicle) {
        if (r.frame++ % 30 == 0) {
            const float c = r.color == kWhite ? 1.0f : 0.5f;
            const float rgba[4] = {c, c, c, 1.0f};
            VehicleOutline(go, true, rgba);
        }
        return;
    }
    uint8_t* mis[kMaxInstances];
    const int n = CollectInstances(go, mis, kMaxInstances, 0);
    const int w = config::Get().level_design.outline_width;
    const uint8_t thick = static_cast<uint8_t>(w < 0 ? 0 : (w > 255 ? 255 : w));
    for (int i = 0; i < n; ++i) {
        bool known = false;
        for (const Saved& s : r.saved) known |= s.mi == mis[i];
        if (!known) {
            Saved s{mis[i], false, 0, 0};
            ReadOutline(mis[i], &s.had_flag, &s.color, &s.thick);
            r.saved.push_back(s);
        }
        WriteOutline(mis[i], r.color, thick);
    }
}

void RemoveOutline(OutlineRec& r) {
    if (!r.sid.empty()) {
        if (r.go && ld_static::Instance(r.sid) == r.go) {
            for (const Saved& s : r.saved) RestoreOutline(s);
        }
        return;
    }
    std::string cls;
    uint8_t* go = r.go ? live_objects::FindLoaded(r.oid, &cls) : nullptr;
    if (!go || go != r.go) return;  // gone or replaced: the old instances are not ours to touch
    if (r.vehicle) {
        VehicleOutline(go, false, nullptr);
        return;
    }
    uint8_t* mis[kMaxInstances];
    const int n = CollectInstances(go, mis, kMaxInstances, 0);
    for (int i = 0; i < n; ++i) {
        for (const Saved& s : r.saved) {
            if (s.mi == mis[i]) RestoreOutline(s);
        }
    }
}

// --- live scale (render only; docs/research/GZ_ingame_gizmos.md §3.2) ---------------------------------------------------------

// 0x14031fd10(mi, m): the model instance's matrix setter (full 3x3, AABB from 8 corners, BFBC culling entry). Physics and T1 stay
// orthonormal, so collision keeps the old size until Build + Sync. InitTransform (obj move) resets the instance: ReapplyScales()
// puts the scale back every post-sim frame.
constexpr uintptr_t kMiSetMatrix = 0x14031fd10;
constexpr size_t kRigidMotionBits = 0x4ec;
constexpr size_t kVtGetTransform = 0xa8, kVtMainInstance = 0xf0;

struct ScaleEntry {
    uint8_t* go;
    float s[3];
};
std::map<uint64_t, ScaleEntry> g_scale;  // game thread only (jobs + OnPostSim)

// SEH-only. T1 of the object and its main model instance; false when the vtable calls fault.
bool ReadRigid(uint8_t* go, float t1[16], uint8_t** mi, unsigned* motion) {
    __try {
        void** vt = *reinterpret_cast<void***>(go);
        reinterpret_cast<void (*)(void*, float*)>(vt[kVtGetTransform / 8])(go, t1);
        *mi = reinterpret_cast<uint8_t* (*)(void*)>(vt[kVtMainInstance / 8])(go);
        *motion = *reinterpret_cast<uint16_t*>(go + kRigidMotionBits) & 3;
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
    return *mi != nullptr;
}

bool SetInstanceMatrix(uint8_t* mi, const float* m) {
    __try {
        reinterpret_cast<void (*)(void*, const float*)>(ExeAddress(kMiSetMatrix))(mi, m);
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
    return true;
}

// Empty = applied; else why not. Game thread.
std::string ApplyScale(uint64_t oid, const float s[3], bool remember) {  // remember = a new request (checks the class); else the per-frame re-assert
    std::string cls;
    uint8_t* go = live_objects::FindLoaded(oid, &cls);
    if (!go) return "object not loaded";
    if (cls.find("RigidObject") == std::string::npos) return "scale not for this kind (" + cls + ")";
    alignas(16) float m[16];
    uint8_t* mi = nullptr;
    unsigned motion = 0;
    if (!ReadRigid(go, m, &mi, &motion)) return "no model instance";
    if (motion >= 2 && remember) return "dynamic: scale applies on build";  // a stored scale is re-applied whatever the body does now (B-2)
    for (int r = 0; r < 3; ++r) {
        for (int c = 0; c < 3; ++c) m[r * 4 + c] *= s[r];
    }
    if (!SetInstanceMatrix(mi, m)) return "instance matrix setter faulted";
    if (remember) {
        std::lock_guard<std::mutex> l(g_scaleM);
        if (s[0] == 1.0f && s[1] == 1.0f && s[2] == 1.0f) {
            g_scale.erase(oid);
            g_scaleMirror.erase(oid);
        } else {
            g_scale[oid] = ScaleEntry{go, {s[0], s[1], s[2]}};
            g_scaleMirror[oid] = {s[0], s[1], s[2]};
        }
    }
    return "";
}

void ReapplyScales() {
    for (auto it = g_scale.begin(); it != g_scale.end();) {
        std::string cls;
        uint8_t* go = live_objects::FindLoaded(it->first, &cls);
        if (!go || go != it->second.go) {  // streamed out / reloaded: the file state (built with the scale) takes over
            {
                std::lock_guard<std::mutex> l(g_scaleM);
                g_scaleMirror.erase(it->first);
            }
            it = g_scale.erase(it);
            continue;
        }
        ApplyScale(it->first, it->second.s, false);
        ++it;
    }
}

// Ghosts live while their building is selected and LD is on; opacity is re-asserted (the LOD fade rewrites it).
void CleanGhosts() {
    if (g_ghosts.empty()) return;
    std::set<std::string> keep;
    if (level_design::IsOn()) {
        std::lock_guard<std::mutex> l(g_m);
        for (const sel::Item& it : g_state.items) keep.insert(it.oid);
    }
    for (auto it = g_ghosts.begin(); it != g_ghosts.end();) {
        if (!keep.count(it->first)) {
            ld_static::FreeGhost(it->second);
            it = g_ghosts.erase(it);
        } else {
            ld_static::ReassertGhost(it->second);
            ++it;
        }
    }
}

std::map<std::string, uint8_t*> g_hiddenStatics;  // id -> the instance it was hidden on; game thread only

void ReapplyHiddenStatics() {
    for (auto& h : g_hiddenStatics) {
        uint8_t* mi = ld_static::Instance(h.first);
        if (mi && mi != h.second) {  // the location was reloaded: a new instance, hide it again
            ld_static::SetShown(mi, false);
            h.second = mi;
        }
    }
}

// --- live hide / show (docs/research/GZ_ingame_gizmos.md §4): CGameObject::Enable on the sub-object (vtable +0x130) ----------------

constexpr size_t kVtEnable = 0x130;
std::map<uint64_t, uint8_t*> g_hidden;  // oid -> the object it was hidden on; game thread only

bool EnableObject(uint8_t* go, bool on) {
    __try {
        reinterpret_cast<void (*)(void*, bool)>((*reinterpret_cast<void***>(go))[kVtEnable / 8])(go, on);
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
    return true;
}

// A location reload makes a new object behind the id: hide it again (nothing is destroyed, so the old pointer is only compared).
void ReapplyHidden() {
    for (auto& h : g_hidden) {
        std::string cls;
        uint8_t* go = live_objects::FindLoaded(h.first, &cls);
        if (go && go != h.second) {
            EnableObject(go, false);
            h.second = go;
        }
    }
}

std::string HideShowCommand(const std::vector<std::string>& a) {
    std::vector<std::string> oids;
    std::string err;
    if (!sel::ParseObjOids(a, &oids, &err)) return Err(err);
    const bool hide = a[1] == "hide";
    {   // the parts of a selected group are hidden / shown with its primary
        std::lock_guard<std::mutex> l(g_m);
        const size_t n = oids.size();
        for (size_t i = 0; i < n; ++i) {
            if (const sel::Item* it = g_state.Find(oids[i])) {
                for (const std::string& part : it->parts) {
                    if (std::find(oids.begin(), oids.end(), part) == oids.end()) oids.push_back(part);
                }
            }
        }
    }
    {  // a hidden object cannot stay selected (outline, gizmo)
        bool cleared = false;
        {
            std::lock_guard<std::mutex> l(g_m);
            for (const std::string& o : oids) {
                if (hide && g_state.Find(o)) cleared |= sel::Clear(&g_state);
            }
        }
        if (cleared) Notify();
    }
    return game_jobs::Run(game_jobs::kPostSim, hide ? "obj hide" : "obj show", [hide, oids] {
        std::string list;
        int done = 0;
        for (const std::string& o : oids) {
            std::string why;
            if (house_live::IsHouseId(o, nullptr)) {  // HL-2: the whole building location, render only (collision stays)
                if (!house_live::SetShown(o, !hide)) why = "location not loaded (hidden when it streams in)";
                if (why.empty()) ++done;
                list += std::string(list.empty() ? "" : ",") + "{\"oid\":" + game_jobs::Quote(o) + ",\"ok\":" + (why.empty() ? "true" : "false") +
                        (why.empty() ? "" : ",\"error\":" + game_jobs::Quote(why)) + "}";
                continue;
            }
            if (o.find('#') != std::string::npos) {  // a static building: render only, the collision stays until Build + Sync
                uint8_t* mi = ld_static::Instance(o);
                if (!mi) {
                    why = "location not loaded";
                    if (!hide) g_hiddenStatics.erase(o);
                } else if (!ld_static::SetShown(mi, !hide)) {
                    why = "instance manager call faulted";
                } else if (hide) {
                    g_hiddenStatics[o] = mi;
                } else {
                    g_hiddenStatics.erase(o);
                }
                if (why.empty()) ++done;
                list += std::string(list.empty() ? "" : ",") + "{\"oid\":" + game_jobs::Quote(o) + ",\"ok\":" + (why.empty() ? "true" : "false") +
                        (why.empty() ? "" : ",\"error\":" + game_jobs::Quote(why)) + "}";
                continue;
            }
            const uint64_t key = strtoull(o.c_str(), nullptr, 16);
            std::string cls;
            uint8_t* go = live_objects::FindLoaded(key, &cls);
            if (!go) {
                why = "object not loaded";
                if (!hide) g_hidden.erase(key);
            } else if (!EnableObject(go, !hide)) {
                why = "Enable faulted";
            } else if (hide) {
                g_hidden[key] = go;
            } else {
                g_hidden.erase(key);
            }
            if (why.empty()) ++done;
            list += std::string(list.empty() ? "" : ",") + "{\"oid\":\"" + o + "\",\"ok\":" + (why.empty() ? "true" : "false") +
                    (why.empty() ? "" : ",\"error\":" + game_jobs::Quote(why)) + "}";
        }
        return std::string("{\"ok\":") + (done == static_cast<int>(oids.size()) ? "true" : "false") + ",\"n\":" + std::to_string(oids.size()) +
               ",\"done\":" + std::to_string(done) + ",\"results\":[" + list + "],\"collision\":\"" + (hide ? "removed with the body" : "back") + "\"}";
    }, 2000);
}

std::string ScaleCommand(const std::vector<std::string>& a) {
    std::string oid, err;
    float s[3];
    if (!sel::ParseObjScale(a, &oid, s, &err)) return Err(err);
    if (oid.find('#') != std::string::npos) return Err("obj scale: not for static buildings (scale applies on build)");
    const uint64_t key = strtoull(oid.c_str(), nullptr, 16);
    return game_jobs::Run(game_jobs::kPostSim, "obj scale", [key, oid, s0 = s[0], s1 = s[1], s2 = s[2]] {
        const float sc[3] = {s0, s1, s2};
        const std::string why = ApplyScale(key, sc, true);
        if (!why.empty()) return "{\"ok\":false,\"oid\":\"" + oid + "\",\"error\":" + game_jobs::Quote(why) + "}";
        return sel::ScaleReply(oid, sc);
    }, 2000);
}

// The gizmo's scale drag / cancel: items carry the scale; the matrix is not touched (scale mode keeps the object where it is).
void DoApplyScale(const std::vector<gizmo::Item>& items) {
    for (const gizmo::Item& it : items) {
        const std::string r = ScaleCommand({"obj", "scale", Hex12(it.oid), Floats1(it.scale[0]), Floats1(it.scale[1]), Floats1(it.scale[2])});
        if (r.rfind("{\"ok\":false", 0) == 0) {
            static int logged = 0;
            if (logged++ < 5) LOG("ld_select: live scale refused: %.200s", r.c_str());
        }
    }
}

// --- physics (B-3), nudges, drop onto the ground (ingame-gizmos.md §8) ------------------------------------------------------

constexpr uintptr_t kPfxForceActivate = 0x14024e870;  // CPfxRigidBody::ForceActivate (May PDB name; wakes a sleeping body)
constexpr uintptr_t kPfxSetVel = 0x14024e5d0, kPfxSetAngVel = 0x14024e6c0;
constexpr size_t kRigidBody = 0x358, kRigidMotionBits2 = 0x4ec;

// SEH-only. on: wake the body; off: stop it (both velocities zero). *motion = the object's motion bits (0/1 static, 2 keyframed, 3 dynamic).
bool BodyPhysics(uint8_t* go, bool on, unsigned* motion, bool* has_body) {
    *motion = 9, *has_body = false;
    __try {
        uint8_t* pfx = *reinterpret_cast<uint8_t**>(go + kRigidBody);
        *motion = *reinterpret_cast<uint16_t*>(go + kRigidMotionBits2) & 3;
        *has_body = pfx != nullptr;
        if (!pfx) return false;
        if (on) {
            reinterpret_cast<void (*)(void*)>(ExeAddress(kPfxForceActivate))(pfx);
        } else if (*motion >= 2) {
            alignas(16) const float zero[4] = {0, 0, 0, 0};
            reinterpret_cast<void (*)(void*, const float*)>(ExeAddress(kPfxSetVel))(pfx, zero);
            reinterpret_cast<void (*)(void*, const float*)>(ExeAddress(kPfxSetAngVel))(pfx, zero);
        }
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
    return true;
}

std::string PhysicsRun(const std::vector<std::string>& oids, bool on) {
    return game_jobs::Run(game_jobs::kPostSim, "obj physics", [oids, on] {
        std::string list;
        int done = 0;
        for (const std::string& o : oids) {
            std::string cls, why;
            unsigned motion = 9;
            bool body = false;
            uint8_t* go = live_objects::FindLoaded(strtoull(o.c_str(), nullptr, 16), &cls);
            if (!go) why = "object not loaded";
            else if (cls.find("RigidObject") == std::string::npos) why = "physics not for this kind (" + cls + ")";
            else if (!BodyPhysics(go, on, &motion, &body)) why = body ? "body call faulted" : "no physics body";
            if (why.empty()) ++done;
            char b[48];
            snprintf(b, sizeof b, ",\"motion\":%u", motion);
            list += std::string(list.empty() ? "" : ",") + "{\"oid\":\"" + o + "\",\"ok\":" + (why.empty() ? "true" : "false") + b +
                    (why.empty() ? "" : ",\"error\":" + game_jobs::Quote(why)) + "}";
        }
        return std::string("{\"ok\":") + (done == static_cast<int>(oids.size()) ? "true" : "false") + ",\"n\":" + std::to_string(oids.size()) +
               ",\"physics\":\"" + (on ? "on" : "off") + "\",\"results\":[" + list + "]}";
    }, 2000);
}

// The oids of the current selection with its group parts.
std::vector<std::string> SelectedOids() {
    std::vector<std::string> out;
    std::lock_guard<std::mutex> l(g_m);
    for (const sel::Item& it : g_state.items) {
        if (it.oid.find('#') != std::string::npos) continue;
        out.push_back(it.oid);
        out.insert(out.end(), it.parts.begin(), it.parts.end());
    }
    return out;
}

std::string PhysicsCommand(const std::vector<std::string>& a) {
    std::vector<std::string> oids;
    bool on = false;
    std::string err;
    if (!sel::ParseObjPhysics(a, &oids, &on, &err)) return Err(err);
    {  // a selected group: its parts too
        std::lock_guard<std::mutex> l(g_m);
        const size_t n = oids.size();
        for (size_t i = 0; i < n; ++i) {
            if (const sel::Item* it = g_state.Find(oids[i])) {
                for (const std::string& part : it->parts) {
                    if (std::find(oids.begin(), oids.end(), part) == oids.end()) oids.push_back(part);
                }
            }
        }
    }
    return PhysicsRun(oids, on);
}

// SEH-only: n floats from p (false on a fault).
bool ReadRaw(const uint8_t* p, float* out, int n) {
    __try {
        memcpy(out, p, static_cast<size_t>(n) * sizeof(float));
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
    return true;
}

// A world box in 8 raw floats: layout A = min xyz, max xyz; layout B = min xyz + pad, max xyz + pad. The one that is ordered, finite, not
// absurd in size and near `ref` wins. Returns the lowest Y.
bool PickBoxMinY(const float f[8], const float ref[3], float* y) {
    for (int layout = 0; layout < 2; ++layout) {
        const float* mn = f;
        const float* mx = layout == 0 ? f + 3 : f + 4;
        bool ok = true;
        float c[3];
        for (int i = 0; i < 3; ++i) {
            ok &= std::isfinite(mn[i]) && std::isfinite(mx[i]) && mn[i] <= mx[i] && mx[i] - mn[i] < 2000.0f;
            c[i] = (mn[i] + mx[i]) * 0.5f;
        }
        if (!ok) continue;
        if (std::fabs(c[0] - ref[0]) > 300.0f || std::fabs(c[1] - ref[1]) > 300.0f || std::fabs(c[2] - ref[2]) > 300.0f) continue;
        *y = mn[1];
        return true;
    }
    return false;
}

// The lowest world-box point of a model instance: the world AABB at mi+0x120 (location_reload's probe name m_WorldAlignedBBox), else the
// one at mi+0x30 (the research note's GetTransformedBox result). Raw values are logged the first few times (layout check).
bool InstanceMinY(uint8_t* mi, const float ref[3], float* y) {
    static int logged = 0;
    for (const size_t off : {static_cast<size_t>(0x120), static_cast<size_t>(0x30)}) {
        float f[8];
        if (!ReadRaw(mi + off, f, 8)) continue;
        if (logged < 6) {
            ++logged;
            LOG("ld_select: box @%#zx of %p: %.2f %.2f %.2f | %.2f %.2f %.2f | %.2f %.2f", off, mi, f[0], f[1], f[2], f[3], f[4], f[5], f[6], f[7]);
        }
        if (PickBoxMinY(f, ref, y)) return true;
    }
    return false;
}

// SEH-only. CPfxRigidBody::GetAABB(CAABox&) (0x14024f1f0), the physics box of a prop whose model has no usable instance box.
bool PfxBox(uint8_t* go, float out[16]) {
    memset(out, 0, 16 * sizeof(float));
    __try {
        uint8_t* pfx = *reinterpret_cast<uint8_t**>(go + kRigidBody);
        if (!pfx) return false;
        alignas(16) float box[16] = {};
        reinterpret_cast<void (*)(void*, float*)>(ExeAddress(0x14024f1f0))(pfx, box);
        memcpy(out, box, sizeof box);
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
    return true;
}

// Moves the selection (primary + group parts) by d in world space: live (obj move / the static ghost), the gizmo follows, and one `xf`
// event with `phase` (nudge | end). Worker thread.
void ApplyDelta(const float d[3], const char* phase) {
    SelCache c;
    {
        std::lock_guard<std::mutex> l(g_itemM);
        if (!g_sel.valid) return;
        c = g_sel;
    }
    if (!c.editable || Gz().Dragging()) return;
    gizmo::Item np = c.prim;
    std::vector<gizmo::Item> all{np};
    for (int i = 0; i < 3; ++i) np.xf[12 + i] += d[i];
    all[0] = np;
    for (const gizmo::Item& part : c.parts) {
        gizmo::Item q = part;
        for (int i = 0; i < 3; ++i) q.xf[12 + i] += d[i];
        all.push_back(q);
    }
    {
        std::lock_guard<std::mutex> l(g_itemM);
        if (g_sel.valid && g_sel.prim.oid == c.prim.oid) {
            g_sel.prim = np;
            for (size_t i = 0; i < g_sel.parts.size() && i + 1 < all.size(); ++i) g_sel.parts[i] = all[i + 1];
        }
    }
    DoApply(all, false);
    Gz().SetSelection(&np, 1, 0, c.editable);
    if (!c.scale_block.empty()) Gz().SetModeAllowed(gizmo::Mode::Scale, false, c.scale_block.c_str());
    std::string sid;
    if (c.is_static && StaticIdOf(np.oid, &sid)) {  // the building does not move until Build + Sync: keep the editor's matrix current for the pivot
        std::lock_guard<std::mutex> l(g_m);
        if (sel::Item* it = g_state.Find(sid)) {
            memcpy(it->xf, np.xf, sizeof it->xf);
            it->has_xf = true;
        }
    }
    sel::XfEntry x;
    x.id = ItemId(np.oid);
    memcpy(x.xf, np.xf, sizeof x.xf);
    for (size_t i = 1; i < all.size(); ++i) {
        sel::XfPart part;
        part.id = Hex12(all[i].oid);
        memcpy(part.xf, all[i].xf, sizeof part.xf);
        x.parts.push_back(part);
    }
    editor_link::PushEvent(sel::EvXf(phase, "move", {x}, false));
}

// End: the selection's lowest box point onto the terrain ray below its pivot.
void DoDrop() {
    SelCache c;
    {
        std::lock_guard<std::mutex> l(g_itemM);
        if (!g_sel.valid) {
            LOG("ld_select: End: no selection the gizmo works on");
            return;
        }
        c = g_sel;
    }
    std::vector<std::string> ids;
    std::string sid;
    if (c.is_static && StaticIdOf(c.prim.oid, &sid)) {
        ids.push_back(sid);
    } else {
        ids.push_back(Hex12(c.prim.oid));
        for (const gizmo::Item& part : c.parts) ids.push_back(Hex12(part.oid));
    }
    const float px = c.prim.xf[12], py = c.prim.xf[13], pz = c.prim.xf[14];
    const std::string r = game_jobs::Run(game_jobs::kPostSim, "drop", [ids, px, py, pz] {
        const float ref[3] = {px, py, pz};
        float lowest = 3.4e38f;
        int boxes = 0;
        const char* source = "model boxes";
        for (const std::string& id : ids) {  // the union of every part's boxes: a group's root object may have no model at all
            uint8_t* mis[kMaxInstances];
            int n = 0;
            uint8_t* go = nullptr;
            if (id.find('#') != std::string::npos) {
                if (uint8_t* mi = ld_static::Instance(id)) mis[n++] = mi;
            } else if ((go = live_objects::FindLoaded(strtoull(id.c_str(), nullptr, 16), nullptr)) != nullptr) {
                n = CollectInstances(go, mis, kMaxInstances, 0);
            }
            bool got = false;
            for (int i = 0; i < n; ++i) {
                float y;
                if (InstanceMinY(mis[i], ref, &y)) lowest = std::min(lowest, y), ++boxes, got = true;
            }
            float pb[16];
            if (!got && go && PfxBox(go, pb)) {  // no model box: the physics AABB
                float y;
                if (PickBoxMinY(pb, ref, &y) || PickBoxMinY(pb + 4, ref, &y)) lowest = std::min(lowest, y), ++boxes, source = "physics boxes";
            }
        }
        if (lowest > 1e38f) {  // nothing measurable: take the pivot for the foot
            lowest = py;
            source = "pivot (no box found)";
        }
        float gy = 0;
        bool ray = false;
        if (!editor_ops::GroundNow(px, pz, &gy, &ray)) return std::string("{\"ok\":false,\"error\":\"no ground below\"}");
        char b[160];
        snprintf(b, sizeof b, "{\"ok\":true,\"dy\":%.4f,\"ground\":%.3f,\"bottom\":%.3f,\"ray\":%s,\"boxes\":%d,\"source\":\"%s\"}", gy - lowest, gy,
                 lowest, ray ? "true" : "false", boxes, source);
        return std::string(b);
    }, 2000);
    bool ok = false;
    if (!sel::JsonBool(r, "ok", &ok) || !ok) {
        LOG("ld_select: drop failed: %.200s", r.c_str());
        return;
    }
    float dy = 0;
    const size_t at = r.find("\"dy\":");
    if (at != std::string::npos) dy = strtof(r.c_str() + at + 5, nullptr);
    LOG("ld_select: drop by %.3f m (%.200s)", dy, r.c_str());
    const float d[3] = {0, dy, 0};
    ApplyDelta(d, "end");
}

void RunAction(const Action& a) {
    if ((a.kind == Action::kNudge || a.kind == Action::kDrop) && g_multiMain.load() > 0) {
        LOG("ld_select: %s works on one object; drag the gizmo to move a group", a.kind == Action::kNudge ? "nudge" : "End");
        return;
    }
    if (a.kind == Action::kNudge) {
        ApplyDelta(a.d, "nudge");
    } else if (a.kind == Action::kDrop) {
        DoDrop();
    } else {
        const std::vector<std::string> oids = SelectedOids();
        if (!oids.empty()) {
            const std::string r = PhysicsRun(oids, true);
            LOG("ld_select: physics on for %zu object(s): %.200s", oids.size(), r.c_str());
        }
    }
}

}  // namespace

void Nudge(float dx, float dy, float dz) {
    {
        std::lock_guard<std::mutex> l(g_wm);
        if (!g_actions.empty() && g_actions.back().kind == Action::kNudge) {
            g_actions.back().d[0] += dx, g_actions.back().d[1] += dy, g_actions.back().d[2] += dz;
        } else if (g_actions.size() < 16) {
            g_actions.push_back(Action{Action::kNudge, {dx, dy, dz}});
        }
    }
    Kick();
}

void SetNudgeHeld(bool held) { g_nudgeHeld = held; }

// --- S3D-P ---------------------------------------------------------------------------------------------------------------------

bool ViewFor(int w, int h, gizmo::View* out) { return GetView(w, h, out); }

bool CarryTarget(std::vector<std::string>* oids, float pivot[3], std::string* why) {
    if (g_multiMain.load() > 0) {
        if (why) *why = "a multi-selection cannot be carried; select one object";
        return false;
    }
    std::lock_guard<std::mutex> l(g_itemM);
    if (!g_sel.valid) {
        if (why) *why = "nothing selected";
        return false;
    }
    if (!g_sel.editable || g_sel.is_static) {
        if (why) *why = g_sel.is_static ? "a building moves with Build + Sync only" : "this object is not editable";
        return false;
    }
    oids->clear();
    oids->push_back(Hex12(g_sel.prim.oid));
    for (const gizmo::Item& p : g_sel.parts) oids->push_back(Hex12(p.oid));
    for (int i = 0; i < 3; ++i) pivot[i] = g_sel.prim.xf[12 + i];
    return true;
}

bool CarryReady() {
    std::lock_guard<std::mutex> l(g_itemM);
    return g_sel.valid;
}

bool MoveSelectionBy(const float d[3], const char* phase) {
    {
        std::lock_guard<std::mutex> l(g_itemM);
        if (!g_sel.valid || !g_sel.editable || g_sel.is_static) return false;
    }
    ApplyDelta(d, phase);
    return true;
}

void PickSelect(float u, float v) { RequestPick(u, v, false); }

void RequestMouseMode() {
    if (!g_mouse.load()) g_toggleReq = true;
}

bool ModifiersBusy() { return g_nudgeHeld.load() || (g_mouse.load() && (Gz().Dragging() || live_roads_handles::Dragging())); }

void SetSnapModifiers(bool ctrl, bool shift) {
    static int level = 0;  // 0 none, 1 Ctrl, 2 Shift, 3 both
    const int want = ctrl && shift ? 3 : (shift ? 2 : (ctrl ? 1 : 0));
    if (want == level) return;
    level = want;
    if (want == 0) {  // back to the editor's / the bar's snap
        sel::Gizmo g;
        {
            std::lock_guard<std::mutex> l(g_m);
            g = g_state.gizmo;
        }
        Gz().SetSnap(gizmo::Snap{g.snap_move, g.snap_rot, g.snap_scale});
        Gz().SetSnapOn(g_snapOn.load());
        return;
    }
    const auto& c = config::Get().level_design;
    const float* v = want == 3 ? c.snap_both : (want == 2 ? c.snap_shift : c.snap_ctrl);
    Gz().SetSnap(gizmo::Snap{v[0], v[1], v[2]});
    Gz().SetSnapOn(true);
}

namespace {
}  // namespace

bool MouseMode() { return g_mouse.load(); }

bool TakeInputToggle() { return g_toggleReq.exchange(false); }

void SetMouseMode(bool mouse) {
    if (g_mouse.exchange(mouse) == mouse) return;
    if (!mouse && Gz().Dragging()) Gz().Cancel();
    if (!mouse) live_roads_handles::CancelDrag();
    Gz().SetInputMouse(mouse);
    editor_link::PushEvent(sel::EvInput(mouse ? "mouse" : "fly"));
    LOG("ld_select: input mode %s", mouse ? "mouse (cursor shown, look frozen)" : "fly");
}

void OnLdOff() {
    SetMouseMode(false);
    place_tool::OnLdOff();
}

std::string HandleName(const gizmo::HandleId& h);
std::string HandleAtPx(float x, float y, gizmo::Layout* layout_out);

void OnMouseFrame(const MouseFrame& f) {
    if (g_scriptedDrag.load()) return;  // `gizmo drag` owns the gizmo meanwhile
    SetSnapModifiers(f.ctrl, f.shift);
    gizmo::View view;
    const bool have_view = GetView(f.w, f.h, &view);
    if (have_view) Gz().SetView(view);
    const uint64_t now = GetTickCount64();
    Gz().Tick(now);
    Gz().OnMouseMove(f.x, f.y, now);
    if (place_tool::OnMouseFrame(f, have_view ? &view : nullptr)) return;  // S3D-P: the placer's panel / ghost / carried object owns the click
    // RL-6: the road handles see the mouse first; a press on a road point, an end ghost or (Shift) the road line is theirs
    const bool road_handle = live_roads_handles::OnMouseFrame(f, have_view ? &view : nullptr);
    bool consumed = road_handle;
    // A drag ends whenever the button is not held (not only on the release edge): a release the frame loop missed (focus change, a
    // mode toggle mid-click) left the drag active, and the gizmo then ate the next click anywhere, so clicking elsewhere did not deselect.
    if (!f.lmb && Gz().Dragging()) Gz().OnMouseButton(0, false, f.x, f.y, now);
    if (f.lmb_pressed && f.inside && !road_handle) consumed = Gz().OnMouseButton(0, true, f.x, f.y, now);
    if (f.lmb_released && Gz().Dragging()) Gz().OnMouseButton(0, false, f.x, f.y, now);
    if (f.rmb_pressed) Gz().OnMouseButton(1, true, f.x, f.y, now);
    if (f.lmb_pressed) {  // one line per press: what was under the cursor (px in client pixels, view size the gizmo works in)
        gizmo::Layout lay;
        const std::string h = HandleAtPx(f.x, f.y, &lay);
        LOG("ld_select: press at px (%.0f, %.0f) client %dx%d view %.0fx%.0f: handle %s, gizmo %s%s", f.x, f.y, f.w, f.h, view.w, view.h,
            road_handle ? "road" : h.c_str(), consumed ? "took it" : "did not take it", f.inside ? "" : " (outside the client area)");
    }
    // SL-B1: Shift / Ctrl + click adds to (or takes from) the selection: the editor toggles the entity and answers with `sel set`
    if (f.lmb_pressed && f.inside && !consumed) RequestPick(f.u, f.v, f.shift || f.ctrl);
}

void OnAction(ld::Act a, float u, float v) {
    using ld::Act;
    const uint64_t now = GetTickCount64();
    switch (a) {
        case Act::kCopy:
            LOG("ld_select: key copy");
            editor_link::PushEvent(sel::EvKey("copy"));
            Notice("COPIED (CTRL+V PASTES WHERE YOU AIM)");
            return;
        case Act::kPaste:
            LOG("ld_select: key paste (pick at %.3f %.3f)", u, v);
            RequestPick(u, v, false, true);
            return;
        case Act::kDelete:  // (one line per key: whether the game saw a shortcut is in its log, role-play D2)
            if (MouseMode() && live_roads_handles::OnDelete()) {  // the cursor is on a road point: that point goes, not the road
                LOG("ld_select: key delete: a road point");
                return;
            }
            LOG("ld_select: key delete");
            editor_link::PushEvent(sel::EvKey("delete"));
            return;
        case Act::kUndo:
            LOG("ld_select: key undo");
            editor_link::PushEvent(sel::EvKey("undo"));
            return;
        case Act::kRedo:
            LOG("ld_select: key redo");
            editor_link::PushEvent(sel::EvKey("redo"));
            return;
        case Act::kDuplicate:
            LOG("ld_select: key duplicate");
            editor_link::PushEvent(sel::EvKey("duplicate"));
            return;
        case Act::kEscape: {
            if (live_roads_handles::OnEscape()) return;  // cancelled a road point drag (RL-6)
            if (Gz().OnKey(gizmo::Key::Escape, now)) return;  // cancelled a drag
            bool had;
            {
                std::lock_guard<std::mutex> l(g_m);
                had = sel::Clear(&g_state);
            }
            if (had) {
                editor_link::PushEvent(sel::EvSelClick({}, false));  // the editor clears its selection and answers with nothing
                Notify();
            }
            return;
        }
        case Act::kDrop:
        case Act::kPhysics: {
            if (a == Act::kPhysics) editor_link::PushEvent(sel::EvKey("physics"));
            {
                std::lock_guard<std::mutex> l(g_wm);
                if (g_actions.size() < 16) g_actions.push_back(Action{a == Act::kDrop ? Action::kDrop : Action::kPhysics, {0, 0, 0}});
            }
            Kick();
            return;
        }
        case Act::kMove: Gz().OnKey(gizmo::Key::Num1, now); return;  // on_changed mirrors the state + event
        case Act::kRotate: Gz().OnKey(gizmo::Key::Num2, now); return;
        case Act::kScale: Gz().OnKey(gizmo::Key::Num3, now); return;
        case Act::kCycle: Gz().OnKey(gizmo::Key::Tab, now); return;
        case Act::kSpace: Gz().OnKey(gizmo::Key::Q, now); return;
        default: return;
    }
}

void OnPostSim() {
    ReapplyScales();
    ReapplyHidden();
    ReapplyHiddenStatics();
    CleanGhosts();
    struct Want {
        uint64_t oid;
        uint32_t color;
        std::string sid;
    };
    std::vector<Want> want;
    if (level_design::IsOn()) {
        std::lock_guard<std::mutex> l(g_m);
        for (const sel::Item& it : g_state.items) {
            const bool st = it.oid.find('#') != std::string::npos;
            want.push_back({st ? 0 : strtoull(it.oid.c_str(), nullptr, 16), it.editable ? kWhite : kGrey, st ? it.oid : std::string()});
            for (const std::string& part : it.parts) want.push_back({strtoull(part.c_str(), nullptr, 16), it.editable ? kWhite : kGrey, std::string()});
        }
    }
    if (want.empty() && g_out.empty()) return;
    for (size_t i = 0; i < g_out.size();) {
        bool keep = false;
        for (const Want& w : want) keep |= w.oid == g_out[i].oid && w.sid == g_out[i].sid && w.color == g_out[i].color;
        if (keep) {
            ++i;
            continue;
        }
        RemoveOutline(g_out[i]);
        g_out.erase(g_out.begin() + static_cast<long>(i));
    }
    for (const Want& w : want) {
        OutlineRec* rec = nullptr;
        for (OutlineRec& r : g_out) {
            if (r.oid == w.oid && r.sid == w.sid) rec = &r;
        }
        if (!rec) {
            g_out.emplace_back();
            rec = &g_out.back();
            rec->oid = w.oid, rec->color = w.color, rec->sid = w.sid;
        }
        ApplyOutline(*rec);
    }
}

sel::State Snapshot() {
    std::lock_guard<std::mutex> l(g_m);
    return g_state;
}

std::string ReportJson() {
    const bool drag = Gz().Dragging();
    std::lock_guard<std::mutex> l(g_m);
    return sel::Report(g_state, drag, g_mouse.load() ? "mouse" : "fly");
}

bool Handles(const std::vector<std::string>& a) {
    if (a.empty()) return false;
    if (a[0] == "sel" || a[0] == "gizmo") return true;
    if (a.size() >= 3 && a[0] == "obj" && a[1] == "move") return true;  // passed on to live_objects; the gizmo follows (MovedFromOutside)
    return sel::IsObjEditCommand(a);
}

namespace {
// `obj move` from the editor / the pipe (an editor-side move, undo / redo, a live spawn put in place; NOT the gizmo's own moves, which
// call live_objects directly): when it moved a selected object or part, the gizmo reads the selection again now instead of keeping the
// old pose until its 1.5 s tick (2026-11-06: after Ctrl+D the gizmo stayed on the original 1.5 s+ while the copy was moved away).
void MovedFromOutside(const std::vector<std::string>& a) {
    if (Gz().Dragging()) return;  // a game drag owns the gizmo
    std::set<uint64_t> moved;
    for (size_t i = 2; i + 16 < a.size(); i += 17) {
        uint64_t o = 0;
        if (pm::ParseOid(a[i].c_str(), &o)) moved.insert(o);
    }
    bool hit = false;
    {
        std::lock_guard<std::mutex> l(g_m);
        for (const sel::Item& it : g_state.items) {
            uint64_t o = 0;
            if (pm::ParseOid(it.oid.c_str(), &o) && moved.count(o)) hit = true;
            for (const std::string& p : it.parts) {
                if (pm::ParseOid(p.c_str(), &o) && moved.count(o)) hit = true;
            }
        }
    }
    if (!hit) return;
    g_refreshNow = true;
    Kick();
}
}  // namespace

// --- `gizmo hit|drag|draw|stats` (debug and scripting) -------------------------------------------------------------------------

std::string HandleName(const gizmo::HandleId& h) {
    static const char* const kNames[] = {"none", "axis", "plane", "screen", "ring", "viewring", "uniform"};
    const int k = static_cast<int>(h.kind);
    if (k <= 0 || k > 6) return "none";
    std::string n = kNames[k];
    if (h.kind == gizmo::Kind::Axis || h.kind == gizmo::Kind::Plane || h.kind == gizmo::Kind::Ring) n += std::to_string(h.index);
    return n;
}

bool ParseHandleName(const std::string& s, gizmo::HandleId* out) {
    struct E {
        const char* p;
        gizmo::Kind k;
        bool idx;
    };
    static const E kTable[] = {{"axis", gizmo::Kind::Axis, true},   {"plane", gizmo::Kind::Plane, true}, {"ring", gizmo::Kind::Ring, true},
                               {"viewring", gizmo::Kind::ViewRing, false}, {"screen", gizmo::Kind::Screen, false},
                               {"uniform", gizmo::Kind::Uniform, false}};
    for (const E& e : kTable) {
        const size_t n = strlen(e.p);
        if (s.compare(0, n, e.p) != 0) continue;
        if (!e.idx && s.size() == n) return out->kind = e.k, out->index = -1, true;
        if (e.idx && s.size() == n + 1 && s[n] >= '0' && s[n] <= '2') return out->kind = e.k, out->index = s[n] - '0', true;
    }
    return false;
}

// The layout of the current selection in the current view, the way the gizmo builds it.
bool CurrentLayout(gizmo::Layout* out, gizmo::View* view_out) {
    gizmo::View view;
    if (!GetView(0, 0, &view)) return false;
    std::vector<gizmo::Item> items;
    int prim = 0;
    {
        std::lock_guard<std::mutex> l(g_itemM);
        if (!g_sel.valid) return false;
        items = g_sel.group.empty() ? std::vector<gizmo::Item>{g_sel.prim} : g_sel.group;  // SL-B1: a group's frame, as the gizmo has it
        prim = g_sel.group.empty() ? 0 : g_sel.group_primary;
    }
    sel::Gizmo g;
    {
        std::lock_guard<std::mutex> l(g_m);
        g = g_state.gizmo;
    }
    const gizmo::Mode mode = static_cast<gizmo::Mode>(static_cast<int>(g.mode));
    const gizmo::Space space = (mode == gizmo::Mode::Scale || g.space == sel::GizmoSpace::kLocal) ? gizmo::Space::Local : gizmo::Space::World;
    *out = gizmo::BuildLayout(mode, gizmo::ComputeFrame(items.data(), static_cast<int>(items.size()), prim, space), view);
    *view_out = view;
    return out->valid;
}

// Pixel to grab a handle at: the end of an arrow, the middle of a plane square, a point of the ring, the disc centre.
void HandleAnchor(const gizmo::Geom& g, float* x, float* y) {
    if (g.shape == gizmo::Shape::Segment) {
        *x = g.p[1][0], *y = g.p[1][1];
    } else if (g.shape == gizmo::Shape::Quad) {
        *x = (g.p[0][0] + g.p[1][0] + g.p[2][0] + g.p[3][0]) * 0.25f, *y = (g.p[0][1] + g.p[1][1] + g.p[2][1] + g.p[3][1]) * 0.25f;
    } else if (g.shape == gizmo::Shape::Ring) {
        int best = 0;  // the point of the ring in front of the pivot that is farthest right
        for (int i = 0; i < gizmo::kRingPoints; ++i) {
            if (!g.back[i] && g.p[i][0] > g.p[best][0]) best = i;
        }
        *x = g.p[best][0], *y = g.p[best][1];
    } else {
        *x = g.p[0][0], *y = g.p[0][1];
    }
}

std::string HandleAtPx(float x, float y, gizmo::Layout* layout_out) {
    gizmo::View view;
    if (!CurrentLayout(layout_out, &view)) return "none (no gizmo layout)";
    return HandleName(gizmo::HitTest(*layout_out, x, y));
}

std::string GizmoDebug(const std::vector<std::string>& a) {
    const std::string& sub = a[1];
    if (sub == "stats" || (sub == "draw" && a.size() == 2)) {
        return "{\"ok\":true,\"draw\":" + std::string(g_drawOn.load() ? "true" : "false") + ",\"triangles\":" + std::to_string(g_drawTris.load()) +
               ",\"texts\":" + std::to_string(g_drawTexts.load()) + "}";
    }
    if (sub == "draw" && a.size() == 3 && (a[2] == "on" || a[2] == "off")) {
        g_drawOn = a[2] == "on";
        LOG("ld_select: gizmo drawing %s", a[2].c_str());
        return "{\"ok\":true,\"draw\":" + std::string(g_drawOn.load() ? "true" : "false") + "}";
    }
    gizmo::Layout lay;
    gizmo::View view;
    const bool have = CurrentLayout(&lay, &view);
    if (sub == "hit" && (a.size() == 2 || a.size() == 4)) {
        char b[256];
        snprintf(b, sizeof b, "\"view\":{\"w\":%.0f,\"h\":%.0f},\"mouse_mode\":%s,\"dragging\":%s,\"layout\":%s", have ? view.w : 0.0f,
                 have ? view.h : 0.0f, g_mouse.load() ? "true" : "false", Gz().Dragging() ? "true" : "false", have ? "true" : "false");
        std::string o = std::string("{\"ok\":true,") + b;
        if (a.size() == 4) {
            char* e1 = nullptr;
            char* e2 = nullptr;
            const float x = strtof(a[2].c_str(), &e1), y = strtof(a[3].c_str(), &e2);
            if (!*a[2].c_str() || *e1 || !*a[3].c_str() || *e2) return Err("usage: gizmo hit [X Y]  (client pixels)");
            const std::string h = have ? HandleName(gizmo::HitTest(lay, x, y)) : "none";
            snprintf(b, sizeof b, ",\"x\":%g,\"y\":%g,\"handle\":\"%s\",\"wants\":%s", x, y, h.c_str(), Gz().WantsMouseAt(x, y) ? "true" : "false");
            o += b;
        }
        if (have) {
            snprintf(b, sizeof b, ",\"pivot_px\":[%.1f,%.1f]", lay.pivot_px[0], lay.pivot_px[1]);
            o += b;
            o += ",\"handles\":[";
            bool first = true;
            for (int i = 0; i < lay.count; ++i) {
                if (lay.g[i].alpha <= 0) continue;
                float x, y;
                HandleAnchor(lay.g[i], &x, &y);
                snprintf(b, sizeof b, "%s{\"id\":\"%s\",\"px\":[%.1f,%.1f]}", first ? "" : ",", HandleName(lay.g[i].id).c_str(), x, y);
                o += b;
                first = false;
            }
            o += "]";
        }
        return o + "}";
    }
    if (sub == "drag" && (a.size() == 4 || a.size() == 5 || a.size() == 6)) {
        // gizmo drag HANDLE DX DY [STEPS]  |  gizmo drag X Y DX DY [STEPS]
        float x = 0, y = 0, dx = 0, dy = 0;
        int steps = 8;
        size_t k = 2;
        gizmo::HandleId want;
        std::string name = "(pixel)";
        if (ParseHandleName(a[2], &want)) {
            if (!have) return Err("gizmo drag: no gizmo layout (select an editable object in view)");
            const gizmo::Geom* gm = nullptr;
            for (int i = 0; i < lay.count; ++i) {
                if (lay.g[i].id == want && lay.g[i].alpha > 0) gm = &lay.g[i];
            }
            if (!gm) return Err("gizmo drag: handle " + a[2] + " is not in the current mode's layout (gizmo hit lists them)");
            HandleAnchor(*gm, &x, &y);
            name = a[2];
            k = 3;
        } else {
            char* e = nullptr;
            x = strtof(a[2].c_str(), &e);
            if (a.size() < 5 || *e) return Err("usage: gizmo drag HANDLE DX DY [STEPS] | gizmo drag X Y DX DY [STEPS]  (client pixels; HANDLE e.g. axis0, plane2, ring1)");
            y = strtof(a[3].c_str(), nullptr);
            k = 4;
        }
        dx = strtof(a[k].c_str(), nullptr), dy = a.size() > k + 1 ? strtof(a[k + 1].c_str(), nullptr) : 0.0f;
        if (a.size() > k + 2) steps = atoi(a[k + 2].c_str());
        if (steps < 1 || steps > 200) return Err("gizmo drag: STEPS 1..200");
        const bool was_mouse = g_mouse.load();
        g_scriptedDrag = true;
        if (GetView(0, 0, &view)) Gz().SetView(view);
        Gz().SetInputMouse(true);
        uint64_t now = GetTickCount64();
        Gz().OnMouseMove(x, y, now);
        const bool took = Gz().OnMouseButton(0, true, x, y, now);
        bool dragging = Gz().Dragging();
        LOG("ld_select: scripted drag of %s from px (%.0f, %.0f) by (%.0f, %.0f): gizmo %s", name.c_str(), x, y, dx, dy, took ? "took the press" : "did NOT take the press");
        if (took) {
            for (int i = 1; i <= steps; ++i) {
                Sleep(30);
                now = GetTickCount64();
                if (GetView(0, 0, &view)) Gz().SetView(view);
                Gz().OnMouseMove(x + dx * i / steps, y + dy * i / steps, now);
                Gz().Tick(now);
            }
            Sleep(30);
            Gz().OnMouseButton(0, false, x + dx, y + dy, GetTickCount64());
        }
        Gz().SetInputMouse(was_mouse);
        g_scriptedDrag = false;
        char b[200];
        snprintf(b, sizeof b, "{\"ok\":%s,\"handle\":\"%s\",\"start\":[%.1f,%.1f],\"end\":[%.1f,%.1f],\"took_press\":%s,\"dragging\":%s%s}",
                 took ? "true" : "false", name.c_str(), x, y, x + dx, y + dy, took ? "true" : "false", dragging ? "true" : "false",
                 took ? "" : ",\"error\":\"the gizmo did not take the press (no handle there, or the selection is not editable / in view)\"");
        return b;
    }
    return Err("usage: gizmo hit [X Y] | gizmo drag HANDLE DX DY [STEPS] | gizmo drag X Y DX DY [STEPS] | gizmo draw on|off | gizmo stats");
}

std::string Handle(const std::vector<std::string>& a) {
    if (a[0] == "obj" && a.size() >= 3 && a[1] == "move") {
        const std::string r = live_objects::Handle(a);
        MovedFromOutside(a);
        return r;
    }
    if (a[0] == "gizmo" && a.size() >= 2 && (a[1] == "hit" || a[1] == "drag" || a[1] == "draw" || a[1] == "stats")) return GizmoDebug(a);
    if (a[0] == "sel" && a.size() == 2 && a[1] == "drop") {  // the End key, scriptable (harness / tests)
        bool valid;
        {
            std::lock_guard<std::mutex> l(g_itemM);
            valid = g_sel.valid;
        }
        if (!valid) return Err("sel drop: nothing selected (or the selection is not ready yet)");
        OnAction(ld::Act::kDrop);
        return "{\"ok\":true,\"queued\":\"drop\"}";
    }
    if (sel::IsObjEditCommand(a)) return a[1] == "scale" ? ScaleCommand(a) : (a[1] == "physics" ? PhysicsCommand(a) : HideShowCommand(a));
    sel::Effects fx;
    std::string reply;
    sel::Gizmo g;
    const bool drag = Gz().Dragging();
    {
        std::lock_guard<std::mutex> l(g_m);
        reply = sel::Exec(&g_state, a, drag, g_mouse.load() ? "mouse" : "fly", &fx);
        g = g_state.gizmo;
    }
    if (fx.selection_changed && a.size() == 19 && a[1] == "xf") {
        // The editor's matrix is the truth for the gizmo from this moment on: a drag started before the refresh worker caught up must not
        // run from the render-slot guess (an end matrix 90 m off).
        sel::Item item;
        {
            std::lock_guard<std::mutex> l(g_m);
            if (const sel::Item* p = g_state.Primary()) item = *p;
        }
        if (item.has_xf && !Gz().Dragging()) {
            gizmo::Item gi;
            gi.oid = item.oid.find('#') != std::string::npos ? StaticHandle(item.oid) : strtoull(item.oid.c_str(), nullptr, 16);
            memcpy(gi.xf, item.xf, sizeof gi.xf);
            const bool st = item.oid.find('#') != std::string::npos;
            Gz().SetSelection(&gi, 1, 0, item.editable);
            CacheSel(&gi, item.editable, st, st ? "scale applies on build" : "", nullptr);
            if (st) Gz().SetModeAllowed(gizmo::Mode::Scale, false, "scale applies on build");
        }
    }
    if (fx.selection_changed) Notify();
    if (fx.gizmo_changed) {  // the editor's settings go into the gizmo (no echo event)
        Gz().SetMode(static_cast<gizmo::Mode>(static_cast<int>(g.mode)));
        Gz().SetSpace(g.space == sel::GizmoSpace::kLocal ? gizmo::Space::Local : gizmo::Space::World);
        if (g.snap_move > 0 || g.snap_rot > 0 || g.snap_scale > 0) {
            Gz().SetSnap(gizmo::Snap{g.snap_move, g.snap_rot, g.snap_scale});
            Gz().SetSnapOn(true);
            g_snapOn = true;
        } else {
            Gz().SetSnapOn(false);
            g_snapOn = false;
        }
    }
    return reply.empty() ? Err("unknown selection command") : reply;
}

bool IsHidden(uint64_t oid48) { return g_hidden.count(oid48) != 0; }

void SetDrawStats(int triangles, int texts) {
    g_drawTris = triangles;
    g_drawTexts = texts;
}

namespace {
std::mutex g_noticeM;  // Notice(): the text under the bar and until when (GetTickCount64)
std::string g_notice;
uint64_t g_noticeUntil = 0;
}  // namespace

void Notice(const char* text, int ms) {
    std::lock_guard<std::mutex> l(g_noticeM);
    g_notice = text ? text : "";
    g_noticeUntil = GetTickCount64() + static_cast<uint64_t>(ms > 0 ? ms : 0);
}

void Draw(gizmo::Canvas& canvas) {
    if (!level_design::IsOn()) return;
    {
        std::lock_guard<std::mutex> l(g_noticeM);
        Gz().SetNotice(GetTickCount64() < g_noticeUntil ? g_notice.c_str() : "");
    }
    g_canvasW = static_cast<int>(canvas.w), g_canvasH = static_cast<int>(canvas.h);
    if (!g_drawOn.load()) return;
    gizmo::View view;
    if (!GetView(static_cast<int>(canvas.w), static_cast<int>(canvas.h), &view)) return;
    Gz().SetView(view);
    Gz().Draw(canvas);
    live_roads_handles::Draw(canvas, view);  // RL-6 road handles, on top of the bar and gizmos
    place_tool::Draw(canvas, view);          // S3D-P: panel, ghost, toolbox
}

}  // namespace jc3mod::features::ld_select
