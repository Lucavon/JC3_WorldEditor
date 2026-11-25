// Offline test of the in-game selection pieces that need no game (docs/work-plans/ingame-gizmos.md §2.3, §2.6): the selection mirror
// and its `sel` / `gizmo` grammar, events, pick-reply parsing (features/sel_state.cpp), the Ctrl+Alt chord and key actions
// (features/ld_input_math.h). Exit 0 = all checks passed.
#include <cmath>
#include <cstdio>
#include <cstring>
#include <string>
#include <vector>

#include "features/gizmo_math.h"
#include "features/group_math.h"
#include "features/ld_input_math.h"
#include "features/sel_state.h"

namespace sel = jc3mod::sel;
namespace ld = jc3mod::ld;

namespace {

int g_failed = 0;
void Check(bool ok, const char* what) {
    printf("%s  %s\n", ok ? "pass" : "FAIL", what);
    if (!ok) ++g_failed;
}
bool Has(const std::string& s, const char* part) { return s.find(part) != std::string::npos; }

std::vector<std::string> W(const char* line) {
    std::vector<std::string> a;
    std::string cur;
    for (const char* p = line;; ++p) {
        if (*p == ' ' || *p == 0) {
            if (!cur.empty()) a.push_back(cur);
            cur.clear();
            if (!*p) break;
        } else {
            cur += *p;
        }
    }
    return a;
}

std::string Run(sel::State* s, const char* line, sel::Effects* fx = nullptr) {
    sel::Effects local;
    return sel::Exec(s, W(line), false, "fly", fx ? fx : &local);
}

}  // namespace

int main() {
    // --- sel set / clear / get / name -----------------------------------------------------------------------------------
    {
        sel::State s;
        sel::Effects fx;
        std::string r = Run(&s, "sel get", &fx);
        Check(Has(r, "\"ok\":true") && Has(r, "\"items\":[]") && Has(r, "\"primary\":-1") && Has(r, "\"input\":\"fly\"") && !fx.selection_changed,
              "sel get on an empty selection");
        r = Run(&s, "sel set 0 63C509F58E48:e", &fx);
        Check(Has(r, "\"ok\":true") && Has(r, "\"oid\":\"63c509f58e48\"") && Has(r, "\"editable\":true") && Has(r, "\"primary\":0") &&
                  fx.selection_changed && s.version == 1,
              "sel set one editable item (oid lowercased, version 1)");
        r = Run(&s, "sel set 0 63c509f58e48:es");
        Check(s.items[0].is_static && Has(r, "\"static\":true"), "flag s = static");
        r = Run(&s, "sel set 0 63c509f58e48");
        Check(!s.items[0].editable && !s.items[0].is_static, "no flags = not editable (grey outline, no gizmo)");
        const unsigned v = s.version;
        r = Run(&s, "sel set 1 63c509f58e48:e 22c44c0a93ed:e");
        Check(Has(r, "\"ok\":true") && s.items.size() == 2 && s.primary == 1 && s.version == v + 1 && Has(r, "\"oid\":\"22c44c0a93ed\""),
              "SL-B1: N = 2 accepted (a group drag), primary 1");
        std::string many = "sel set 0";
        for (int i = 0; i < 65; ++i) {
            char b[24];
            snprintf(b, sizeof b, " %012x:e", 0x100000 + i);
            many += b;
        }
        const unsigned v2 = s.version;
        r = Run(&s, many.c_str());
        Check(Has(r, "\"ok\":false") && Has(r, "too many items") && s.version == v2 && s.items.size() == 2, "N > 64 refused, state untouched");
        Run(&s, "sel set 0 63c509f58e48:e");
        r = Run(&s, "sel set 1 63c509f58e48:e");
        Check(Has(r, "\"ok\":false") && Has(r, "primary 1 is outside"), "primary out of range");
        r = Run(&s, "sel set x 63c509f58e48");
        Check(Has(r, "\"ok\":false") && Has(r, "PRIMARY must be an index"), "primary not a number");
        r = Run(&s, "sel set 0 63c509f58e4");
        Check(Has(r, "\"ok\":false") && Has(r, "bad oid"), "short oid");
        r = Run(&s, "sel set 0 005297F6BC3227A4:e");
        Check(Has(r, "\"ok\":true") && Has(r, "005297f6bc3227a4"), "16 hex digits (a live-spawned instance's full key) accepted, lower-cased");
        r = Run(&s, "sel set 0 005297f6bc3227a");
        Check(Has(r, "\"ok\":false") && Has(r, "bad oid"), "15 digits refused");
        r = Run(&s, "sel set 0 locations/x:63c509f58e48");
        Check(Has(r, "\"ok\":false") && Has(r, "bad oid"), "<loc>: prefix not accepted (flags use the colon)");
        r = Run(&s, "sel set 0 63c509f58e48:ex");
        Check(Has(r, "\"ok\":false") && Has(r, "unknown flag"), "unknown flag");
        r = Run(&s, "sel set 0");
        Check(Has(r, "\"ok\":false") && Has(r, "usage"), "sel set without items = usage");
        Run(&s, "sel set 0 63c509f58e48:e");
        s.items[0].loaded = true;
        s.items[0].movable = true;
        r = Run(&s, "sel name 63c509f58e48 Garden chair left");
        Check(Has(r, "\"name\":\"Garden chair left\"") && s.items[0].name == "Garden chair left", "sel name joins the words");
        r = Run(&s, "sel set 0 63c509f58e48:e");
        Check(s.items[0].name == "Garden chair left" && s.items[0].loaded && s.items[0].movable,
              "the same object again keeps its name and game-side facts");
        r = Run(&s, "sel set 0 22c44c0a93ed:e");
        Check(s.items[0].name.empty() && !s.items[0].loaded, "another object starts clean");
        r = Run(&s, "sel name 63c509f58e48 x");
        Check(Has(r, "\"ok\":false") && Has(r, "is not selected"), "sel name of an unselected oid");
        r = Run(&s, "sel clear", &fx);
        Check(Has(r, "\"items\":[]") && fx.selection_changed && s.Empty() && s.primary == -1, "sel clear");
        r = Run(&s, "sel clear", &fx);
        Check(!fx.selection_changed, "clearing an empty selection changes nothing");
        r = Run(&s, "sel bogus");
        Check(Has(r, "\"ok\":false") && Has(r, "usage"), "unknown sel verb = usage");
        Check(sel::Exec(&s, W("pick 1 2"), false, "fly", &fx).empty(), "not our word = empty");
    }
    // --- static buildings (MDIC ids) ------------------------------------------------------------------------------------
    {
        std::string loc;
        bool nr = false;
        int idx = -1;
        Check(sel::ParseStaticId("locations/a/b#12", &loc, &nr, &idx) && loc == "locations/a/b" && !nr && idx == 12, "static id: <loc>#<i> = far collection");
        Check(sel::ParseStaticId("locations/a/b#nl3", &loc, &nr, &idx) && nr && idx == 3 && sel::StaticId(loc, nr, idx) == "locations/a/b#nl3", "static id: #nl<i>");
        Check(!sel::ParseStaticId("x#", &loc, &nr, &idx) && !sel::ParseStaticId("#4", &loc, &nr, &idx) && !sel::ParseStaticId("x#a4", &loc, &nr, &idx), "bad static ids");
        sel::State s;
        std::string r = Run(&s, "sel set 0 locations/a/b#7:es");
        Check(Has(r, "\"ok\":true") && s.items[0].oid == "locations/a/b#fl7" && s.items[0].is_static && s.items[0].editable, "sel set of a static id (normalised, static, editable)");
        r = Run(&s, "sel name locations/a/b#7 Wall");
        Check(Has(r, "\"name\":\"Wall\""), "sel name of a static id");
        Check(Has(sel::ObjEditStub(W("obj hide locations/a/b#nl2")), "\"oid\":\"locations/a/b#nl2\",\"ok\":true"), "obj hide of a static id");
        r = Run(&s, "sel set 0 locations/a/island_house_b#house:es");  // HL-2: a whole building location
        Check(Has(r, "\"ok\":true") && s.items[0].oid == "locations/a/island_house_b#house" && s.items[0].is_static && s.items[0].editable,
              "sel set of a house id (whole building location, static, editable)");
        Check(Has(sel::ObjEditStub(W("obj hide locations/a/island_house_b#house")), "\"oid\":\"locations/a/island_house_b#house\",\"ok\":true"),
              "obj hide of a house id");
        r = Run(&s, "sel xf locations/a/island_house_b#house 1 0 0 0 0 1 0 0 0 0 1 0 5 6 7 1");
        Check(Has(r, "\"ok\":true") && s.items[0].has_xf && s.items[0].xf[12] == 5.0f, "sel xf of a house id");
        Check(Has(Run(&s, "sel set 0 x#hous"), "\"ok\":false"), "bad house id refused");
        sel::ClickItem c;
        c.kind = "static", c.loc = "locations/a/b", c.id = "locations/a/b#fl7", c.mdic_index = 7, c.mdic_set = "fl";
        Check(Has(sel::EvSelClick({c}, false), "\"id\":\"locations/a/b#fl7\",\"mdic_index\":7,\"set\":\"fl\",\"loc\":\"locations/a/b\",\"kind\":\"static\""), "static sel_click carries id, mdic_index, set");
    }
    // --- sel xf, resolved static picks ---
    {
        sel::State s;
        Run(&s, "sel set 0 locations/a/b#1:es");
        std::string r = Run(&s, "sel xf locations/a/b#1 1 0 0 0 0 1 0 0 0 0 1 0 5 6 7 1");
        Check(Has(r, "\"ok\":true") && s.items[0].has_xf && s.items[0].xf[12] == 5.0f && s.items[0].xf[14] == 7.0f, "sel xf stores the editor's matrix");
        Run(&s, "sel set 0 locations/a/b#1:es");
        Check(s.items[0].has_xf, "the same object again keeps its matrix");
        Run(&s, "sel set 0 locations/a/b#2:es");
        Check(!s.items[0].has_xf, "another object starts without one");
        r = Run(&s, "sel xf locations/a/b#2 1 2 3");
        Check(Has(r, "\"ok\":false"), "sel xf needs 16 numbers");
        std::vector<sel::ClickItem> items;
        std::string err;
        const std::string st = "{\"ok\":true,\"hit\":true,\"kind\":\"static\",\"pos\":[1,2,3],\"body\":9,\"shape_key\":3,\"loc\":\"locations/a/b\","
                               "\"static_id\":\"locations/a/b#nl4\",\"mdic_index\":4,\"set\":\"nl\"}";
        Check(sel::ClickFromPick(st, &items, &err) && items.size() == 1 && items[0].id == "locations/a/b#nl4" && items[0].mdic_index == 4 && items[0].mdic_set == "nl",
              "a pick reply with static_id / mdic_index / set fills the click item (static_id: the link's request id is \"id\")");
    }
    // --- a move drag ends at the start matrix translated by the drag (the `xf end` convention: row-major, row 3 = world position) ---
    {
        namespace gz = jc3mod::gizmo;
        gz::View view{};
        const float cam[16] = {1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, -10730.0f, 1044.7114f, 4866.0f, 1};  // looks along -Z at the item
        memcpy(view.xf, cam, sizeof cam);
        view.fov_v = 1.0f, view.aspect = 16.0f / 9.0f, view.w = 1920, view.h = 1080;
        gz::Item it;  // what `sel xf <id> 1 0 0 0 0 1 0 0 0 0 1 0 -10730 1044.7114 4856 1` gives the gizmo
        it.xf[12] = -10730.0f, it.xf[13] = 1044.7114f, it.xf[14] = 4856.0f;
        const gz::Frame frame = gz::ComputeFrame(&it, 1, 0, gz::Space::World);
        const gz::Layout lay = gz::BuildLayout(gz::Mode::Move, frame, view);
        const gz::Geom* ax = nullptr;
        for (int i = 0; i < lay.count; ++i) {
            if (lay.g[i].id.kind == gz::Kind::Axis && lay.g[i].id.index == 0) ax = &lay.g[i];
        }
        Check(lay.valid && ax != nullptr, "move layout has the X arrow");
        if (ax) {
            const float mx = ax->p[1][0], my = ax->p[1][1];
            gz::DragState d;
            const bool began = gz::BeginDrag(&d, ax->id, gz::Mode::Move, frame, view, mx, my, gz::Snap{});
            Check(began, "drag begins on the X arrow tip");
            Check(gz::UpdateDrag(&d, view, mx + 150.0f, my), "drag updates");
            gz::Item out;
            gz::Apply(d, &it, 1, &out);
            const float dx = out.xf[12] - it.xf[12];
            Check(dx > 0.5f && std::fabs(out.xf[13] - it.xf[13]) < 1e-3f && std::fabs(out.xf[14] - it.xf[14]) < 1e-3f,
                  "the end matrix is the start translated along X only");
            bool rot_same = true;
            for (int i : {0, 1, 2, 4, 5, 6, 8, 9, 10}) rot_same &= std::fabs(out.xf[i] - it.xf[i]) < 1e-5f;
            Check(rot_same && out.xf[15] == 1.0f && std::fabs(d.delta[0] - dx) < 1e-3f, "rotation untouched, w = 1, delta = the translation");
            Check(std::fabs(dx) < 40.0f, "150 px at 10 m is metres, not tens of metres");
        }
    }
    // --- gizmo ----------------------------------------------------------------------------------------------------------
    {
        sel::State s;
        sel::Effects fx;
        std::string r = Run(&s, "gizmo mode scale", &fx);
        Check(Has(r, "\"mode\":\"scale\"") && fx.gizmo_changed && s.gizmo.mode == sel::GizmoMode::kScale && s.version == 1, "gizmo mode scale");
        r = Run(&s, "gizmo mode scale", &fx);
        Check(!fx.gizmo_changed && s.version == 1, "same mode again: no change");
        r = Run(&s, "gizmo space local", &fx);
        Check(Has(r, "\"space\":\"local\"") && fx.gizmo_changed, "gizmo space local");
        r = Run(&s, "gizmo snap 0.5 15 0.1", &fx);
        Check(Has(r, "\"snap\":[0.5,15,0.1]") && s.gizmo.snap_rot == 15.0f && fx.gizmo_changed, "gizmo snap");
        r = Run(&s, "gizmo snap 0 0 0");
        Check(Has(r, "\"snap\":[0,0,0]"), "snap 0 = off");
        r = Run(&s, "gizmo snap -1 0 0");
        Check(Has(r, "\"ok\":false"), "negative snap refused");
        r = Run(&s, "gizmo snap 1 400 0");
        Check(Has(r, "\"ok\":false"), "rotation snap over 360 refused");
        r = Run(&s, "gizmo snap 1 2");
        Check(Has(r, "\"ok\":false") && Has(r, "usage"), "snap needs three numbers");
        r = Run(&s, "gizmo mode wiggle");
        Check(Has(r, "\"ok\":false") && Has(r, "usage"), "unknown mode");
        r = Run(&s, "sel get");
        Check(Has(r, "\"mode\":\"scale\"") && Has(r, "\"space\":\"local\"") && Has(r, "\"dragging\":false"), "gizmo settings in the sel report");
        r = sel::Exec(&s, W("sel get"), true, "mouse", &fx);
        Check(Has(r, "\"dragging\":true") && Has(r, "\"input\":\"mouse\""), "dragging / input decorate the report");
    }
    // --- obj hide / show / scale grammar (engine call pending) ------------------------------------------------------------
    {
        Check(sel::IsObjEditCommand(W("obj hide 63c509f58e48")) && sel::IsObjEditCommand(W("obj scale 63c509f58e48 2")) &&
                  !sel::IsObjEditCommand(W("obj move 63c509f58e48")) && !sel::IsObjEditCommand(W("obj get 63c509f58e48")),
              "obj hide|show|scale are ours, get / move are live_objects'");
        Check(Has(sel::ObjEditStub(W("obj hide 63c509f58e48 a1b2c3d4e5f6")), "\"n\":2") &&
                  Has(sel::ObjEditStub(W("obj hide 63c509f58e48")), "removed with the body"), "obj hide: stub server answers ok");
        Check(Has(sel::ObjEditStub(W("obj show x:63c509f58e48")), "\"oid\":\"63c509f58e48\",\"ok\":true"), "obj show with a <loc>: oid");
        Check(Has(sel::ObjEditStub(W("obj show zzz")), "bad oid"), "obj show: bad oid");
        Check(Has(sel::ObjEditStub(W("obj hide")), "usage"), "obj hide without oid: usage");
        Check(Has(sel::ObjEditStub(W("obj scale 63c509f58e48 1.5")), "\"scale\":[1.5,1.5,1.5]") &&
                  Has(sel::ObjEditStub(W("obj scale x:63c509f58e48 1 2 3")), "\"scale\":[1,2,3],\"collision\":\"on build\""),
              "obj scale: uniform and per-axis (stub server answers ok)");
        Check(Has(sel::ObjEditStub(W("obj scale 63c509f58e48 0")), "usage") && Has(sel::ObjEditStub(W("obj scale 63c509f58e48")), "usage") &&
                  Has(sel::ObjEditStub(W("obj scale 63c509f58e48 abc")), "usage") && Has(sel::ObjEditStub(W("obj scale 63c509f58e48 1 2")), "usage") &&
                  Has(sel::ObjEditStub(W("obj scale 63c509f58e48 -1")), "usage") && Has(sel::ObjEditStub(W("obj scale 63c509f58e48 1 1 5000")), "usage"),
              "obj scale: 1 or 3 values, each 0.001..1000 (no mirror)");
    }
    // --- events ---------------------------------------------------------------------------------------------------------
    {
        sel::ClickItem c;
        c.oid = "63c509f58e48", c.loc = "locations/a/b", c.kind = "object", c.cls = "CRigidObject";
        c.pos[0] = -9815.0f, c.pos[1] = 1177.0f, c.pos[2] = 5262.0f;
        const std::string e = sel::EvSelClick({c}, false);
        Check(e == "{\"ev\":\"sel_click\",\"items\":[{\"oid\":\"63c509f58e48\",\"loc\":\"locations/a/b\",\"kind\":\"object\",\"pos\":[-9815.000,1177.000,5262.000],"
                   "\"cls\":\"CRigidObject\"}],\"add\":false}",
              "sel_click event shape");
        Check(sel::EvSelClick({}, false) == "{\"ev\":\"sel_click\",\"items\":[],\"add\":false}", "empty sel_click clears");
        sel::ClickItem rd;
        rd.oid = "00aa00bb00cc", rd.loc = "locations/a/roads", rd.kind = "road", rd.cls = "CRoadObject";
        Check(sel::EvSelClick({c}, false, {rd}) ==
                  "{\"ev\":\"sel_click\",\"items\":[{\"oid\":\"63c509f58e48\",\"loc\":\"locations/a/b\",\"kind\":\"object\",\"pos\":[-9815.000,1177.000,5262.000],"
                  "\"cls\":\"CRigidObject\"}],\"under\":[{\"oid\":\"00aa00bb00cc\",\"loc\":\"locations/a/roads\",\"kind\":\"road\",\"pos\":[0.000,0.000,0.000],"
                  "\"cls\":\"CRoadObject\"}],\"add\":false}",
              "N3: sel_click with the road under the object (`under`, same item shape; absent when empty)");
        sel::ClickItem st;
        st.kind = "static", st.has_body = true, st.body = 17, st.shape_key = 4;
        Check(Has(sel::EvSelClick({st}, true), "\"kind\":\"static\"") && Has(sel::EvSelClick({st}, true), "\"body\":17,\"shape_key\":4") &&
                  !Has(sel::EvSelClick({st}, true), "\"oid\"") && Has(sel::EvSelClick({st}, true), "\"add\":true"),
              "static click: no oid, body + shape key, add flag");
        Check(sel::EvKey("delete") == "{\"ev\":\"key\",\"action\":\"delete\"}", "key event");
        Check(sel::EvInput("mouse") == "{\"ev\":\"input\",\"mode\":\"mouse\"}", "input event");
        sel::Gizmo g;
        g.mode = sel::GizmoMode::kRotate, g.space = sel::GizmoSpace::kLocal;
        Check(sel::EvGizmo(g) == "{\"ev\":\"gizmo\",\"mode\":\"rotate\",\"space\":\"local\"}", "gizmo event");
    }
    // --- pick reply parsing ---------------------------------------------------------------------------------------------
    {
        const std::string obj =
            "{\"ok\":true,\"hit\":true,\"kind\":\"object\",\"pos\":[-9815.000,1178.200,5262.000],\"normal\":[0.0000,0.0000,1.0000],\"dist\":42.000,"
            "\"body\":812,\"shape_key\":0,\"oid\":\"63c509f58e48\",\"oid_raw\":\"0000063c509f58e48\",\"ud\":0,\"cls\":\"CRigidObject\","
            "\"loc\":\"locations/world_locations/jc3mod_island/island_props\",\"ray\":{\"origin\":[1,2,3],\"dir\":[0,0,1]},\"cam\":{\"seq\":0}}";
        std::vector<sel::ClickItem> items;
        std::string err;
        Check(sel::ClickFromPick(obj, &items, &err) && items.size() == 1 && items[0].oid == "63c509f58e48" && items[0].kind == "object" &&
                  items[0].loc == "locations/world_locations/jc3mod_island/island_props" && items[0].cls == "CRigidObject" &&
                  items[0].pos[1] > 1178.1f && items[0].pos[1] < 1178.3f && items[0].has_body && items[0].body == 812,
              "object hit -> one click item");
        const std::string st = "{\"ok\":true,\"hit\":true,\"kind\":\"static\",\"pos\":[1.000,2.000,3.000],\"normal\":[0,1,0],\"dist\":1.0,\"body\":9,\"shape_key\":3}";
        Check(sel::ClickFromPick(st, &items, &err) && items.size() == 1 && items[0].oid.empty() && items[0].kind == "static" && items[0].shape_key == 3,
              "static hit -> an item without oid");
        const std::string ter = "{\"ok\":true,\"hit\":true,\"kind\":\"terrain\",\"pos\":[1,2,3],\"body\":17,\"shape_key\":4}";
        Check(sel::ClickFromPick(ter, &items, &err) && items.empty(), "terrain hit -> no items (clears)");
        Check(sel::ClickFromPick("{\"ok\":true,\"hit\":false,\"ray\":{}}", &items, &err) && items.empty(), "miss -> no items");
        Check(!sel::ClickFromPick("{\"ok\":false,\"error\":\"no active camera\"}", &items, &err) && err == "no active camera", "error reply");
        Check(!sel::ClickFromPick("{\"ok\":true,\"found\":true}", &items, &err), "not a pick reply");
        sel::Item it;
        sel::ApplyObjGet("{\"ok\":true,\"found\":true,\"oid\":\"63c509f58e48\",\"route\":\"rigid_static\"}", &it);
        Check(it.loaded && it.movable && it.why.empty(), "obj get: loaded + movable");
        sel::ApplyObjGet("{\"ok\":true,\"found\":true,\"route\":\"refused: class CStubThing is not cleared\"}", &it);
        Check(it.loaded && !it.movable && Has(it.why, "refused"), "obj get: refused route = not movable, with the reason");
        sel::ApplyObjGet("{\"ok\":true,\"found\":false,\"oid\":\"63c509f58e48\"}", &it);
        Check(!it.loaded && !it.movable && it.why == "not loaded", "obj get: not loaded");
        sel::ApplyObjGet("{\"ok\":false,\"error\":\"timeout\"}", &it);
        Check(!it.loaded && it.why == "timeout", "obj get: error");
    }
    // --- Ctrl+Alt chord ---------------------------------------------------------------------------------------------------
    {
        ld::Chord ch;
        Check(!ch.Update(true, false, 1000) && !ch.Update(true, false, 1100), "Ctrl alone: no chord");
        Check(ch.Update(true, true, 1200) && ch.Held(), "Alt 200 ms after Ctrl: chord, toggle on that frame");
        Check(!ch.Update(true, true, 1216) && ch.Held(), "held: no second toggle, camera ignores Ctrl / Alt");
        Check(!ch.Update(true, false, 1300) && !ch.Held(), "Alt released: chord over");
        Check(!ch.Update(true, true, 1400), "Alt again 400 ms after Ctrl went down: no chord");
        ld::Chord c2;
        c2.Update(true, false, 1000);
        Check(!c2.Update(true, true, 2500) && !c2.Held(), "Ctrl held 1.5 s, then Alt: not a chord (fly down + slow)");
        ld::Chord c3;
        Check(c3.Update(true, true, 5000), "both keys in the same frame: chord");
        c3.Update(false, false, 5100);
        c3.Update(false, true, 6000);
        Check(c3.Update(true, true, 6200), "Alt first, Ctrl 200 ms later: chord (either order)");
        c3.Update(false, false, 6300);
        Check(!c3.Update(false, true, 6400) && !c3.Update(true, true, 6800), "Alt, Ctrl 400 ms later: no chord");
        ld::Chord c4;
        Check(c4.Update(true, true, 100), "chord #1");
        c4.Update(false, false, 200);
        Check(c4.Update(true, true, 250), "chord #2 right after releasing both toggles again");
        c4.Reset();
        Check(!c4.Held(), "reset");
    }
    // --- key actions ------------------------------------------------------------------------------------------------------
    {
        using ld::Act;
        ld::Keys none, k;
        k = none, k.del = true;
        Check(ld::Decode(k, none, false) == Act::kDelete && ld::Decode(k, none, true) == Act::kDelete, "Del deletes in both modes");
        Check(ld::Decode(k, k, true) == Act::kNone, "held key: edge-triggered, no repeat");
        k = none, k.ctrl = true, k.z = true;
        Check(ld::Decode(k, none, false) == Act::kUndo, "Ctrl+Z = undo (fly mode too)");
        k.shift = true;
        Check(ld::Decode(k, none, false) == Act::kRedo, "Ctrl+Shift+Z = redo");
        k = none, k.ctrl = true, k.y = true;
        Check(ld::Decode(k, none, true) == Act::kRedo, "Ctrl+Y = redo");
        k = none, k.z = true;
        Check(ld::Decode(k, none, true) == Act::kNone, "Z without Ctrl: nothing");
        k = none, k.ctrl = true, k.alt = true, k.z = true;
        Check(ld::Decode(k, none, true) == Act::kNone, "Ctrl+Alt+Z: nothing");
        k = none, k.k1 = true;
        Check(ld::Decode(k, none, true) == Act::kMove && ld::Decode(k, none, false) == Act::kNone, "1 = move gizmo, mouse mode only");
        k = none, k.k2 = true;
        Check(ld::Decode(k, none, true) == Act::kRotate, "2 = rotate");
        k = none, k.k3 = true;
        Check(ld::Decode(k, none, true) == Act::kScale, "3 = scale");
        k = none, k.tab = true;
        Check(ld::Decode(k, none, true) == Act::kCycle, "Tab cycles");
        k = none, k.q = true;
        Check(ld::Decode(k, none, true) == Act::kSpace && ld::Decode(k, none, false) == Act::kNone, "Q = world / local, mouse mode only");
        k = none, k.esc = true;
        Check(ld::Decode(k, none, true) == Act::kEscape && ld::Decode(k, none, false) == Act::kNone, "Esc only in mouse mode (fly: the pause menu)");
        k = none, k.ctrl = true, k.k1 = true;
        Check(ld::Decode(k, none, true) == Act::kNone, "Ctrl+1: nothing (Ctrl alone flies down)");
        k = none, k.k2 = true;
        ld::Keys p = none;
        p.k1 = true;
        Check(ld::Decode(k, p, true) == Act::kRotate, "2 pressed while 1 is held");
    }
    // --- D2 (role-play 1d): the action keys as message edges, queued while no frame runs ---
    {
        using ld::Act;
        using ld::KeyEdge;
        ld::EdgeQueue q;
        ld::KeyEdge got[ld::EdgeQueue::kMax];
        // one parked frame (world_reload holds the game thread ~300 ms): Ctrl down, Z down, Z up, Ctrl up all arrive in it; only the
        // down edges are queued (the hook skips WM_KEYUP and auto-repeats), each with the modifiers of its moment
        Check(ld::DownEdge(ld::kWmKeyDown, 0) && ld::DownEdge(ld::kWmSysKeyDown, 0) && !ld::DownEdge(0x0101, 0) &&
                  !ld::DownEdge(ld::kWmKeyDown, 1ull << 30),
              "D2: WM_KEYDOWN / WM_SYSKEYDOWN are down edges; WM_KEYUP and an auto-repeat are not");
        q.Push(KeyEdge{0x11, true, false, false});  // Ctrl itself: no action
        q.Push(KeyEdge{'Z', true, false, false});
        int n = q.Take(got);
        int undos = 0, other = 0;
        for (int i = 0; i < n; ++i) {
            const Act a = ld::DecodeEdge(got[i], true);
            undos += a == Act::kUndo ? 1 : 0;
            other += a != Act::kNone && a != Act::kUndo ? 1 : 0;
        }
        Check(undos == 1 && other == 0, "D2: a Ctrl+Z pressed and released inside one parked frame gives one undo");
        Check(q.Take(got) == 0, "D2: the next frame has nothing (taken once)");
        // two quick Ctrl+Z inside one frame: two undos, in order
        q.Push(KeyEdge{'Z', true, false, false});
        q.Push(KeyEdge{'Z', true, true, false});
        n = q.Take(got);
        Check(n == 2 && ld::DecodeEdge(got[0], false) == Act::kUndo && ld::DecodeEdge(got[1], false) == Act::kRedo,
              "D2: two presses in one frame = two actions (Ctrl+Z, then Ctrl+Shift+Z redo)");
        Check(ld::DecodeEdge(KeyEdge{'Z', false, false, false}, true) == Act::kNone &&
                  ld::DecodeEdge(KeyEdge{'Z', true, false, true}, true) == Act::kNone &&
                  ld::DecodeEdge(KeyEdge{ld::kVkDelete, false, false, false}, false) == Act::kDelete &&
                  ld::DecodeEdge(KeyEdge{'1', false, false, false}, true) == Act::kMove &&
                  ld::DecodeEdge(KeyEdge{'1', false, false, false}, false) == Act::kNone &&
                  ld::DecodeEdge(KeyEdge{ld::kVkEscape, false, false, false}, true) == Act::kEscape &&
                  ld::DecodeEdge(KeyEdge{'V', true, false, false}, false) == Act::kPaste &&
                  ld::DecodeEdge(KeyEdge{'P', false, false, false}, false) == Act::kPhysics &&
                  ld::DecodeEdge(KeyEdge{ld::kVkEnd, false, false, false}, false) == Act::kDrop,
              "D2: an edge decodes by the same rule (Z alone / Ctrl+Alt+Z nothing; Del; 1 mouse mode only; Esc; Ctrl+V; P; End)");
        for (int i = 0; i < 20; ++i) q.Push(KeyEdge{'Z', true, false, false});
        Check(q.Take(got) == ld::EdgeQueue::kMax, "D2: the queue is bounded (16), the first presses kept");
        // rl-review2 #6: a `cam` override / the FPV matrix provider has the camera for some frames; Del and Ctrl+D pressed then are
        // taken and dropped by those frames, so the first fly frame back acts on nothing; a press after that acts as usual
        q.Push(KeyEdge{ld::kVkDelete, false, false, false});
        Check(ld::FrameEdges(q, false, got) == 0, "#6: a frame without the fly camera acts on no edge");
        q.Push(KeyEdge{'D', true, false, false});
        ld::FrameEdges(q, false, got);
        Check(ld::FrameEdges(q, true, got) == 0, "#6: the first fly frame after the override acts on nothing pressed during it");
        q.Push(KeyEdge{'Z', true, false, false});
        n = ld::FrameEdges(q, true, got);
        Check(n == 1 && ld::DecodeEdge(got[0], false) == Act::kUndo, "#6: a fly frame acts on its own edges (also after a park)");
    }
    // --- prefab groups (B-5), physics grammar, xf event with parts, P / End keys, rigid group maths ---
    {
        sel::State s;
        std::string r = Run(&s, "sel set 0 63c509f58e48+22c44c0a93ed+AAAAAAAAAAAA:e");
        Check(Has(r, "\"ok\":true") && s.items.size() == 1 && s.items[0].parts.size() == 2 && s.items[0].parts[1] == "aaaaaaaaaaaa" && s.items[0].editable,
              "sel set of a group: primary + parts");
        Check(Has(r, "\"parts\":[\"22c44c0a93ed\",\"aaaaaaaaaaaa\"]"), "the report lists the parts");
        r = Run(&s, "sel set 0 63c509f58e48+zz:e");
        Check(Has(r, "\"ok\":false") && Has(r, "group"), "a bad part oid is refused");
        Run(&s, "sel set 0 63c509f58e48+22c44c0a93ed:e");
        Run(&s, "sel xf 63c509f58e48 1 0 0 0 0 1 0 0 0 0 1 0 1 2 3 1");
        Run(&s, "sel set 0 63c509f58e48+22c44c0a93ed:e");
        Check(s.items[0].has_xf, "same group again keeps the editor's matrix");
        Run(&s, "sel set 0 63c509f58e48:e");
        Check(!s.items[0].has_xf, "a different part list resets it");
        std::vector<std::string> oids;
        bool on = false;
        std::string err;
        Check(sel::ParseObjPhysics(W("obj physics 63c509f58e48 22c44c0a93ed on"), &oids, &on, &err) && oids.size() == 2 && on, "obj physics OID OID on");
        Check(sel::ParseObjPhysics(W("obj physics x:63c509f58e48 off"), &oids, &on, &err) && !on && oids[0] == "63c509f58e48", "obj physics <loc>:oid off");
        Check(!sel::ParseObjPhysics(W("obj physics 63c509f58e48"), &oids, &on, &err) && !sel::ParseObjPhysics(W("obj physics zzz on"), &oids, &on, &err) &&
                  !sel::ParseObjPhysics(W("obj physics loc#fl1 on"), &oids, &on, &err), "obj physics: needs on|off and object oids");
        Check(sel::IsObjEditCommand(W("obj physics 63c509f58e48 on")) && Has(sel::ObjEditStub(W("obj physics 63c509f58e48 on")), "\"physics\":\"on\""), "obj physics stub");
        sel::XfEntry x;
        x.id = "63c509f58e48";
        x.xf[0] = x.xf[5] = x.xf[10] = x.xf[15] = 1.0f;
        sel::XfPart part;
        part.id = "22c44c0a93ed";
        part.xf[0] = part.xf[5] = part.xf[10] = part.xf[15] = 1.0f;
        part.xf[12] = 2.5f;
        x.parts.push_back(part);
        const std::string ev = sel::EvXf("nudge", "move", {x}, false);
        Check(Has(ev, "\"phase\":\"nudge\"") && Has(ev, "\"parts\":[{\"oid\":\"22c44c0a93ed\",\"xf\":[1,0,0,0,0,1,0,0,0,0,1,0,2.5,0,0,1]}]") && !Has(ev, "scale"),
              "xf event: parts under the item, no scale unless asked");
        ld::Keys none, k;
        k = none, k.end = true;
        Check(ld::Decode(k, none, false) == ld::Act::kDrop && ld::Decode(k, none, true) == ld::Act::kDrop, "End = drop (both modes)");
        k = none, k.p = true;
        Check(ld::Decode(k, none, false) == ld::Act::kPhysics, "P = physics");
        k.ctrl = true;
        Check(ld::Decode(k, none, false) == ld::Act::kNone, "Ctrl+P: nothing");
        k = none, k.d = true;
        Check(ld::Decode(k, none, false) == ld::Act::kNone, "D alone (fly right): nothing");
        k.ctrl = true;
        Check(ld::Decode(k, none, false) == ld::Act::kDuplicate && ld::Decode(k, none, true) == ld::Act::kDuplicate, "Ctrl+D = duplicate (both modes)");
        Check(ld::Decode(k, k, false) == ld::Act::kNone, "Ctrl+D held: fires once");
        k.alt = true;
        Check(ld::Decode(k, none, true) == ld::Act::kNone, "Ctrl+Alt+D: nothing");
        k = none, k.ctrl = true, k.c = true;
        Check(ld::Decode(k, none, false) == ld::Act::kCopy && ld::Decode(k, none, true) == ld::Act::kCopy, "Ctrl+C = copy (both modes)");
        k = none, k.ctrl = true, k.v = true;
        Check(ld::Decode(k, none, false) == ld::Act::kPaste && ld::Decode(k, k, false) == ld::Act::kNone, "Ctrl+V = paste, once");
        k = none, k.c = true;
        Check(ld::Decode(k, none, true) == ld::Act::kNone, "C alone: no action (it flies the camera down)");
        // group maths: a part 2 m in front of its primary follows a 90 degree turn of the primary about Y (row vectors: p' = p * M)
        float prim[16] = {1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 10, 0, 0, 1};
        float prim2[16] = {0, 0, -1, 0, 0, 1, 0, 0, 1, 0, 0, 0, 10, 0, 0, 1};  // turned 90 degrees about Y at the same place
        float part_m[16] = {1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 12, 0, 0, 1};  // 2 m along +X of the primary
        float out[16];
        Check(jc3mod::group::FollowPrimary(prim, prim2, part_m, out), "group: FollowPrimary");
        Check(std::fabs(out[12] - 10.0f) < 1e-4f && std::fabs(out[13]) < 1e-4f && std::fabs(out[14] - (-2.0f)) < 1e-4f, "the part swings round the primary (2 m on +X -> 2 m on -Z)");
        float moved[16];
        memcpy(moved, prim, sizeof moved);
        moved[12] += 5.0f;
        jc3mod::group::FollowPrimary(prim, moved, part_m, out);
        Check(std::fabs(out[12] - 17.0f) < 1e-4f && std::fabs(out[0] - 1.0f) < 1e-5f, "a pure move of the primary moves the part by the same amount");
        float inv[16], id[16];
        jc3mod::group::RigidInverse(prim2, inv);
        jc3mod::group::Mul(prim2, inv, id);
        Check(std::fabs(id[0] - 1) < 1e-5f && std::fabs(id[5] - 1) < 1e-5f && std::fabs(id[10] - 1) < 1e-5f && std::fabs(id[12]) < 1e-4f, "RigidInverse * M = identity");
        float bad[16] = {};
        Check(!jc3mod::group::RigidInverse(bad, inv), "a degenerate matrix has no inverse");
    }
    // --- arrow nudge: step by modifier, axis by camera ---
    {
        const float n[4] = {0.1f, 1.0f, 0.01f, 10.0f};
        Check(ld::NudgeStep(n, false, false) == 0.1f && ld::NudgeStep(n, false, true) == 1.0f && ld::NudgeStep(n, true, false) == 0.01f && ld::NudgeStep(n, true, true) == 10.0f,
              "nudge step: plain 0.1, Shift 1, Ctrl 0.01, Ctrl+Shift 10");
        float d[3];
        ld::NudgeDelta(3, 0.0f, 1.0f, false, d);  // looking north (-Z): Right = +X
        Check(d[0] == 1.0f && d[1] == 0 && std::fabs(d[2]) < 1e-5f, "north: Right = +X by the Shift step");
        ld::NudgeDelta(0, 0.0f, 0.1f, false, d);
        Check(std::fabs(d[2] + 0.1f) < 1e-5f && std::fabs(d[0]) < 1e-5f, "north: Up = -Z");
        ld::NudgeDelta(0, 90.0f, 0.1f, false, d);  // east
        Check(std::fabs(d[0] - 0.1f) < 1e-5f && std::fabs(d[2]) < 1e-5f, "east: Up = +X");
        ld::NudgeDelta(3, 90.0f, 0.1f, false, d);
        Check(std::fabs(d[2] - 0.1f) < 1e-5f, "east: Right = +Z");
        ld::NudgeDelta(2, 200.0f, 0.1f, false, d);  // facing south-ish: Left = +X (the camera's left is east)
        Check(std::fabs(d[0] - 0.1f) < 1e-5f || std::fabs(d[2]) > 0.0f, "south: Left lands on one axis");
        ld::NudgeDelta(0, 33.0f, 0.5f, true, d);
        Check(d[0] == 0 && d[1] == 0.5f && d[2] == 0, "Alt + Up = +Y");
        ld::NudgeDelta(1, 33.0f, 0.5f, true, d);
        Check(d[1] == -0.5f, "Alt + Down = -Y");
        ld::NudgeDelta(3, 33.0f, 0.5f, true, d);
        Check(d[1] == 0 && (d[0] != 0 || d[2] != 0), "Alt leaves Left / Right alone");
    }
    // --- cursor -> uv -----------------------------------------------------------------------------------------------------
    {
        float u, v;
        Check(ld::CursorUV(960, 540, 1920, 1080, &u, &v) && u > 0.49f && u < 0.51f && v > 0.49f && v < 0.51f, "centre = 0.5 0.5");
        Check(ld::CursorUV(0, 0, 1920, 1080, &u, &v) && u > 0.0f && u < 0.001f, "top-left texel");
        Check(!ld::CursorUV(-1, 5, 1920, 1080, &u, &v) && !ld::CursorUV(1920, 5, 1920, 1080, &u, &v) && !ld::CursorUV(5, 5, 0, 0, &u, &v),
              "outside / empty client: no uv");
    }
    printf("%s (%d failed)\n", g_failed ? "FAILED" : "ALL PASS", g_failed);
    return g_failed ? 1 : 0;
}
