#pragma once
// In-game selection mirror (docs/work-plans/ingame-gizmos.md §2.1, §2.6): game-independent, so mod/tests/sel_test.cpp checks it
// without the game. The editor owns the selection; this is the game's mirror of it: N items + a primary index, editable / static
// flags, names and a version. No locking here: ld_select.cpp holds one mutex around every call.
//
// Wire grammar (harness pipe + editor_link, one vocabulary):
//   sel set PRIMARY ITEM [ITEM ...]   ITEM = OID[+PARTOID+PARTOID...][:flags]   (a group: the primary oid first, then its parts)
//   (old form kept in this comment:) sel set PRIMARY OID[:flags] [OID[:flags] ...]   PRIMARY = 0-based index into the list; OID = 12 hex digits (objectid48);
//                                                   flags (letters): e = editable, s = static building. N <= kMaxItems (SL-B1).
//   sel clear | sel get | sel name OID TEXT... | sel xf OID <16 floats>   (xf: the editor's world matrix, used for static buildings)
//   gizmo mode move|rotate|scale | gizmo space world|local | gizmo snap MOVE_M ROT_DEG SCALE_STEP   (0 = off)
// Replies: {"ok":true,"sel":{...}} / {"ok":true,"gizmo":{...}} / {"ok":false,"error":...}.
#include <cmath>
#include <cstdint>
#include <string>
#include <vector>

namespace jc3mod::sel {

constexpr size_t kMaxItems = 64;  // SL-B1: a multi-selection drags as one rigid group (ld_select RefreshMulti)

struct Item {
    std::string oid;           // 12 lowercase hex digits
    bool editable = false;     // 'e' flag: the editor owns this object (placed or vanilla base-edit-able)
    bool is_static = false;    // 's' flag: a static building (MDIC instance), moved by Build + Sync only
    std::string name;          // `sel name`, for the top bar label
    std::vector<std::string> parts;  // prefab parts: further top-level objects of the same entity (12 hex), moved with the primary
    bool has_xf = false;       // `sel xf`: the editor's world matrix of the object (a static building's pivot the game cannot read)
    float xf[16] = {};
    // game-side facts, filled by the game (ld_select's refresh from `obj get`), not by the editor
    bool loaded = false;       // the object exists in the world right now
    bool movable = false;      // `obj move` has a route for it
    std::string why;           // why not movable
};

enum class GizmoMode { kMove = 0, kRotate, kScale };
enum class GizmoSpace { kWorld = 0, kLocal };

struct Gizmo {
    GizmoMode mode = GizmoMode::kMove;
    GizmoSpace space = GizmoSpace::kWorld;
    float snap_move = 0, snap_rot = 0, snap_scale = 0;  // m, degrees, scale step; 0 = off
};

inline const char* ModeName(GizmoMode m) { return m == GizmoMode::kRotate ? "rotate" : (m == GizmoMode::kScale ? "scale" : "move"); }
inline const char* SpaceName(GizmoSpace s) { return s == GizmoSpace::kLocal ? "local" : "world"; }

struct State {
    std::vector<Item> items;
    int primary = -1;  // index into items, -1 = nothing selected
    Gizmo gizmo;
    unsigned version = 0;  // +1 on every change of items / primary / gizmo settings

    bool Empty() const { return items.empty(); }
    const Item* Primary() const { return primary >= 0 && primary < static_cast<int>(items.size()) ? &items[primary] : nullptr; }
    Item* Find(const std::string& oid) {
        for (Item& i : items) {
            if (i.oid == oid) return &i;
        }
        return nullptr;
    }
};

// What a command changed (the caller forwards it: gizmo hooks, events).
struct Effects {
    bool selection_changed = false, gizmo_changed = false;
};

// 12 hex digits (objectid48) or 16 (a full map key: one live-spawned instance, docs/live-spawn.md) -> lowercase; false otherwise.
inline bool NormalizeOid(const std::string& s, std::string* out) {
    if (s.size() != 12 && s.size() != 16) return false;
    std::string o = s;
    for (char& c : o) {
        if (c >= 'A' && c <= 'F') c = static_cast<char>(c - 'A' + 'a');
        if (!((c >= '0' && c <= '9') || (c >= 'a' && c <= 'f'))) return false;
    }
    *out = o;
    return true;
}

// Static buildings (MDIC instances have no game object): id "<loc>#<i>" / "<loc>#fl<i>" (far collection, the default) /
// "<loc>#nl<i>" (near collection); <i> = the instance's index in the .mdic file (the editor's <loc>:mdicfl|mdicnl:<i>).
bool ParseStaticId(const std::string& s, std::string* loc, bool* near_set, int* index);
std::string StaticId(const std::string& loc, bool near_set, int index);  // always with the fl / nl letters

// "OID[:flags]" or "<loc>#<i>[:flags]" -> Item (oid = the id, editable, is_static; a static id is always is_static). False + *err.
bool ParseItem(const std::string& word, Item* out, std::string* err);

// Replaces the selection. False + *err (state untouched) for N == 0, N > kMaxItems, a primary out of range or duplicates.
bool Set(State* s, int primary, std::vector<Item> items, std::string* err);
// True when something was selected.
bool Clear(State* s);

// Runs one `sel ...` / `gizmo ...` command (a[0] = the command word). Returns the JSON reply line; *fx says what changed.
// `dragging` / `input` only decorate the sel report ("fly" | "mouse"). Not ours: returns "" (a[0] is neither word).
std::string Exec(State* s, const std::vector<std::string>& a, bool dragging, const char* input, Effects* fx);

// {"items":[{oid,loaded,editable,movable,static?,name?,why?}],"primary","mode","space","snap":[m,r,s],"dragging","input","version"}
std::string Report(const State& s, bool dragging, const char* input);
std::string GizmoReport(const Gizmo& g);

// `obj hide OID... | obj show OID... | obj scale OID S`: the grammar is checked here; the engine call is research-pending (docs/work-
// plans/ingame-gizmos.md §3 items 3, 4), so a valid line answers {"ok":false,"error":"... not implemented yet ..."}.
bool IsObjEditCommand(const std::vector<std::string>& a);
// `obj physics OID [OID ...] on|off`: wake the bodies (on) / stop them (off). -> the oids and the switch.
bool ParseObjPhysics(const std::vector<std::string>& a, std::vector<std::string>* oids, bool* on, std::string* err);
std::string PhysicsReply(bool on, const std::vector<std::string>& oids);  // the stub server's canned success

// The `xf` event (game -> editor): one entry per selected item; a group lists its parts under it ("parts":[{oid,xf}]).
struct XfPart {
    std::string id;
    float xf[16] = {};
};
struct XfEntry {
    std::string id;
    float xf[16] = {};
    float scale[3] = {1, 1, 1};
    std::vector<XfPart> parts;
};
std::string EvXf(const char* phase, const char* mode, const std::vector<XfEntry>& items, bool has_scale);
// `obj scale OID S [SY SZ]` (one value = uniform; each 0.001..1000, never mirrored). False + *err (a usage message) otherwise.
bool ParseObjScale(const std::vector<std::string>& a, std::string* oid, float s[3], std::string* err);
std::string ScaleReply(const std::string& oid, const float s[3]);  // {"ok":true,"oid","scale":[..],"collision":"on build"}
std::string ErrorReply(const std::string& msg);
// `obj hide|show OID [OID ...]` (1..64, each 12 hex or <loc>:<oid48>) -> the 12-hex oids.
bool ParseObjOids(const std::vector<std::string>& a, std::vector<std::string>* oids, std::string* err);
// The stub server's canned success: {"ok":true,"n","results":[{"oid","ok":true}...],"collision":...}.
std::string HideShowReply(bool hide, const std::vector<std::string>& oids);
std::string ObjEditStub(const std::vector<std::string>& a);

// --- events (game -> editor), one JSON line each --------------------------------------------------------------------

struct ClickItem {
    std::string oid, loc, kind, cls;  // kind: object | static | terrain | road
    std::string id;                   // static: "<loc>#fl12" (what sel set takes); loc = the location title
    int mdic_index = -1;
    std::string mdic_set;             // "fl" | "nl"
    float pos[3] = {};
    bool has_body = false;
    unsigned body = 0, shape_key = 0;
};
// `under` (N3, may be empty): what lies behind the first hit along the click's ray, nearest first (today: the road under an object,
// our roads having no collision); the editor's selection picks from items + under (a click on the selected one = the next one).
std::string EvSelClick(const std::vector<ClickItem>& items, bool add, const std::vector<ClickItem>& under = {});
std::string EvKey(const char* action);                      // delete | undo | redo
std::string EvInput(const char* mode);                      // fly | mouse
std::string EvGizmo(const Gizmo& g);                        // {"ev":"gizmo","mode","space"}

// Minimal field readers for our own flat-ish replies (first occurrence of "key":).
bool JsonString(const std::string& json, const char* key, std::string* out);
bool JsonBool(const std::string& json, const char* key, bool* out);
bool JsonFloats(const std::string& json, const char* key, int n, float* out);
bool JsonUInt(const std::string& json, const char* key, unsigned* out);

// A `pick` reply -> the sel_click item list. Empty list = nothing selectable under the cursor (miss or terrain: the editor clears
// its selection). A `static` hit carries no oid. False when the reply is an error / not a pick reply (*err filled).
bool ClickFromPick(const std::string& pick_reply, std::vector<ClickItem>* items, std::string* err);

// An `obj get` reply -> game-side facts for the item.
void ApplyObjGet(const std::string& reply, Item* item);

std::string Esc(const std::string& s);

}  // namespace jc3mod::sel
