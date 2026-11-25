// In-game selection mirror, see sel_state.h. Game-independent.
#include "features/sel_state.h"

#include <cstdio>
#include <cstdlib>
#include <cstring>

namespace jc3mod::sel {

std::string Esc(const std::string& s) {
    std::string o;
    for (char c : s) {
        if (c == '"' || c == '\\') o += '\\';
        if (static_cast<unsigned char>(c) >= 0x20) o += c;
    }
    return o;
}

namespace {

std::string Error(const std::string& m) { return "{\"ok\":false,\"error\":\"" + Esc(m) + "\"}"; }

bool ParseNum(const std::string& s, float* v) {
    char* end = nullptr;
    *v = std::strtof(s.c_str(), &end);
    return end && *end == 0 && !s.empty() && std::isfinite(*v);
}

std::string F(const float* v, int n, const char* fmt = "%.3f") {
    std::string o = "[";
    char b[32];
    for (int i = 0; i < n; ++i) {
        snprintf(b, sizeof b, fmt, v[i]);
        o += (i ? "," : "") + std::string(b);
    }
    return o + "]";
}

}  // namespace

bool ParseStaticId(const std::string& s, std::string* loc, bool* near_set, int* index) {
    const size_t h = s.rfind('#');
    if (h == std::string::npos || h == 0 || h + 1 >= s.size()) return false;
    size_t p = h + 1;
    bool nr = false;
    if (s.compare(p, 2, "nl") == 0) nr = true, p += 2;
    else if (s.compare(p, 2, "fl") == 0) p += 2;
    if (p >= s.size() || s.size() - p > 7) return false;
    int v = 0;
    for (; p < s.size(); ++p) {
        if (s[p] < '0' || s[p] > '9') return false;
        v = v * 10 + (s[p] - '0');
    }
    *loc = s.substr(0, h), *near_set = nr, *index = v;
    return true;
}

std::string StaticId(const std::string& loc, bool near_set, int index) {
    return loc + "#" + (near_set ? "nl" : "fl") + std::to_string(index);
}

bool ParseItem(const std::string& word, Item* out, std::string* err) {
    const size_t hash = word.rfind('#');
    const size_t colon = word.find(':', hash == std::string::npos ? 0 : hash);
    std::string oid;
    bool is_static = false;
    std::vector<std::string> parts;
    if (hash == std::string::npos && word.substr(0, colon).find('+') != std::string::npos) {  // OID+PART+PART...
        const std::string all = word.substr(0, colon);
        size_t from = 0;
        for (int i = 0; from <= all.size(); ++i) {
            const size_t plus = all.find('+', from);
            const std::string one = all.substr(from, plus == std::string::npos ? std::string::npos : plus - from);
            std::string norm;
            if (!NormalizeOid(one, &norm)) {
                *err = "bad oid '" + one + "' in the group '" + all + "' (12 hex digits each)";
                return false;
            }
            if (i == 0) oid = norm;
            else parts.push_back(norm);
            if (plus == std::string::npos) break;
            from = plus + 1;
        }
        Item it;
        it.oid = oid;
        it.parts = parts;
        if (colon != std::string::npos) {
            for (size_t i = colon + 1; i < word.size(); ++i) {
                if (word[i] == 'e') it.editable = true;
                else {
                    *err = std::string("unknown flag '") + word[i] + "' in '" + word + "' (e = editable)";
                    return false;
                }
            }
        }
        *out = it;
        return true;
    }
    if (hash != std::string::npos) {
        std::string loc;
        bool nr;
        int idx;
        const std::string sid = word.substr(0, colon);
        if (sid.size() > 6 && sid.compare(sid.size() - 6, 6, "#house") == 0) {  // HL-2: a whole building location (house_live.h)
            oid = sid;
        } else if (!ParseStaticId(sid, &loc, &nr, &idx)) {
            *err = "bad static id '" + word.substr(0, colon) + "' (<loc>#<index> or <loc>#fl<index> / #nl<index>)";
            return false;
        } else {
            oid = StaticId(loc, nr, idx);
        }
        is_static = true;
    } else if (!NormalizeOid(word.substr(0, colon), &oid)) {
        *err = "bad oid '" + word.substr(0, colon) + "' (12 or 16 hex digits or <loc>#<i>, optionally :flags; no <loc>: prefix)";
        return false;
    }
    Item it;
    it.oid = oid;
    it.is_static = is_static;
    if (colon != std::string::npos) {
        for (size_t i = colon + 1; i < word.size(); ++i) {
            if (word[i] == 'e') {
                it.editable = true;
            } else if (word[i] == 's') {
                it.is_static = true;
            } else {
                *err = std::string("unknown flag '") + word[i] + "' in '" + word + "' (e = editable, s = static)";
                return false;
            }
        }
    }
    *out = it;
    return true;
}

bool Set(State* s, int primary, std::vector<Item> items, std::string* err) {
    if (items.empty()) {
        *err = "sel set needs at least one item (use sel clear)";
        return false;
    }
    if (items.size() > kMaxItems) {
        *err = "too many items (" + std::to_string(items.size()) + " sent, the game takes " + std::to_string(kMaxItems) + ")";
        return false;
    }
    if (primary < 0 || primary >= static_cast<int>(items.size())) {
        *err = "primary " + std::to_string(primary) + " is outside 0.." + std::to_string(items.size() - 1);
        return false;
    }
    for (size_t i = 0; i < items.size(); ++i) {
        for (size_t j = i + 1; j < items.size(); ++j) {
            if (items[i].oid == items[j].oid) {
                *err = "oid " + items[i].oid + " listed twice";
                return false;
            }
        }
    }
    // The same object again keeps the game-side facts and the name (the editor re-sends on every change of its selection).
    for (Item& n : items) {
        for (const Item& o : s->items) {
            if (o.oid == n.oid) {
                n.name = o.name;
                n.has_xf = o.has_xf && o.parts == n.parts;
                memcpy(n.xf, o.xf, sizeof n.xf);
                n.loaded = o.loaded;
                n.movable = o.movable;
                n.why = o.why;
            }
        }
    }
    s->items = std::move(items);
    s->primary = primary;
    ++s->version;
    return true;
}

bool Clear(State* s) {
    if (s->items.empty()) return false;
    s->items.clear();
    s->primary = -1;
    ++s->version;
    return true;
}

std::string GizmoReport(const Gizmo& g) {
    const float snap[3] = {g.snap_move, g.snap_rot, g.snap_scale};
    return std::string("{\"mode\":\"") + ModeName(g.mode) + "\",\"space\":\"" + SpaceName(g.space) + "\",\"snap\":" + F(snap, 3, "%g") + "}";
}

std::string Report(const State& s, bool dragging, const char* input) {
    std::string o = "{\"items\":[";
    for (size_t i = 0; i < s.items.size(); ++i) {
        const Item& it = s.items[i];
        o += std::string(i ? "," : "") + "{\"oid\":\"" + it.oid + "\",\"loaded\":" + (it.loaded ? "true" : "false") +
             ",\"editable\":" + (it.editable ? "true" : "false") + ",\"movable\":" + (it.movable ? "true" : "false");
        if (it.is_static) o += ",\"static\":true";
        if (!it.name.empty()) o += ",\"name\":\"" + Esc(it.name) + "\"";
        if (!it.parts.empty()) {
            o += ",\"parts\":[";
            for (size_t p = 0; p < it.parts.size(); ++p) o += std::string(p ? "," : "") + "\"" + it.parts[p] + "\"";
            o += "]";
        }
        if (!it.why.empty()) o += ",\"why\":\"" + Esc(it.why) + "\"";
        o += "}";
    }
    const float snap[3] = {s.gizmo.snap_move, s.gizmo.snap_rot, s.gizmo.snap_scale};
    char b[64];
    snprintf(b, sizeof b, "],\"primary\":%d,", s.primary);
    o += b;
    o += std::string("\"mode\":\"") + ModeName(s.gizmo.mode) + "\",\"space\":\"" + SpaceName(s.gizmo.space) + "\",\"snap\":" + F(snap, 3, "%g") +
         ",\"dragging\":" + (dragging ? "true" : "false") + ",\"input\":\"" + (input ? input : "fly") + "\"";
    snprintf(b, sizeof b, ",\"version\":%u}", s.version);
    return o + b;
}

std::string Exec(State* s, const std::vector<std::string>& a, bool dragging, const char* input, Effects* fx) {
    *fx = Effects{};
    if (a.empty()) return "";
    auto selReply = [&] { return "{\"ok\":true,\"sel\":" + Report(*s, dragging, input) + "}"; };
    auto gizReply = [&] { return "{\"ok\":true,\"gizmo\":" + GizmoReport(s->gizmo) + "}"; };
    if (a[0] == "sel") {
        const char* usage = "usage: sel set PRIMARY OID[:flags] [OID[:flags] ...] | sel clear | sel get | sel name OID TEXT";
        if (a.size() == 2 && a[1] == "get") return selReply();
        if (a.size() == 2 && a[1] == "clear") {
            fx->selection_changed = Clear(s);
            return selReply();
        }
        if (a.size() >= 4 && a[1] == "set") {
            char* end = nullptr;
            const long primary = std::strtol(a[2].c_str(), &end, 10);
            if (a[2].empty() || *end) return Error(std::string("sel set: PRIMARY must be an index, got '") + a[2] + "'; " + usage);
            std::vector<Item> items;
            for (size_t i = 3; i < a.size(); ++i) {
                Item it;
                std::string err;
                if (!ParseItem(a[i], &it, &err)) return Error("sel set: " + err);
                items.push_back(it);
            }
            std::string err;
            if (!Set(s, static_cast<int>(primary), std::move(items), &err)) return Error("sel set: " + err);
            fx->selection_changed = true;
            return selReply();
        }
        if (a.size() == 19 && a[1] == "xf") {
            std::string oid, l;
            bool nr;
            int idx;
            if (a[2].size() > 6 && a[2].compare(a[2].size() - 6, 6, "#house") == 0) oid = a[2];  // HL-2: a whole building
            else if (ParseStaticId(a[2], &l, &nr, &idx)) oid = StaticId(l, nr, idx);
            else if (!NormalizeOid(a[2], &oid)) return Error("sel xf: bad oid '" + a[2] + "'");
            Item* it = s->Find(oid);
            if (!it) return Error("sel xf: " + oid + " is not selected");
            float m[16];
            for (int i = 0; i < 16; ++i) {
                if (!ParseNum(a[3 + i], &m[i])) return Error("sel xf: bad number '" + a[3 + i] + "'");
            }
            memcpy(it->xf, m, sizeof m);
            it->has_xf = true;
            ++s->version;
            fx->selection_changed = true;
            return selReply();
        }
        if (a.size() >= 4 && a[1] == "name") {
            std::string oid, l;
            bool nr;
            int idx;
            if (ParseStaticId(a[2], &l, &nr, &idx)) oid = StaticId(l, nr, idx);
            else if (!NormalizeOid(a[2], &oid)) return Error("sel name: bad oid '" + a[2] + "'");
            Item* it = s->Find(oid);
            if (!it) return Error("sel name: " + oid + " is not selected");
            std::string text;
            for (size_t i = 3; i < a.size(); ++i) text += (i > 3 ? " " : "") + a[i];
            if (text.size() > 80) text.resize(80);
            if (it->name != text) {
                it->name = text;
                ++s->version;
                fx->selection_changed = true;
            }
            return selReply();
        }
        return Error(usage);
    }
    if (a[0] == "gizmo") {
        const char* usage = "usage: gizmo mode move|rotate|scale | gizmo space world|local | gizmo snap MOVE_M ROT_DEG SCALE_STEP (0 = off)";
        if (a.size() == 2 && a[1] == "get") return gizReply();
        if (a.size() == 3 && a[1] == "mode") {
            GizmoMode m;
            if (a[2] == "move") m = GizmoMode::kMove;
            else if (a[2] == "rotate") m = GizmoMode::kRotate;
            else if (a[2] == "scale") m = GizmoMode::kScale;
            else return Error(usage);
            if (m != s->gizmo.mode) fx->gizmo_changed = true;
            s->gizmo.mode = m;
        } else if (a.size() == 3 && a[1] == "space") {
            GizmoSpace sp;
            if (a[2] == "world") sp = GizmoSpace::kWorld;
            else if (a[2] == "local") sp = GizmoSpace::kLocal;
            else return Error(usage);
            if (sp != s->gizmo.space) fx->gizmo_changed = true;
            s->gizmo.space = sp;
        } else if (a.size() == 5 && a[1] == "snap") {
            float v[3];
            const float hi[3] = {1000.0f, 360.0f, 100.0f};
            for (int i = 0; i < 3; ++i) {
                if (!ParseNum(a[2 + i], &v[i]) || v[i] < 0 || v[i] > hi[i]) {
                    return Error("gizmo snap: MOVE_M 0..1000, ROT_DEG 0..360, SCALE_STEP 0..100 (0 = off)");
                }
            }
            if (v[0] != s->gizmo.snap_move || v[1] != s->gizmo.snap_rot || v[2] != s->gizmo.snap_scale) fx->gizmo_changed = true;
            s->gizmo.snap_move = v[0], s->gizmo.snap_rot = v[1], s->gizmo.snap_scale = v[2];
        } else {
            return Error(usage);
        }
        if (fx->gizmo_changed) ++s->version;
        return gizReply();
    }
    return "";
}

bool IsObjEditCommand(const std::vector<std::string>& a) {
    return a.size() >= 2 && a[0] == "obj" && (a[1] == "hide" || a[1] == "show" || a[1] == "scale" || a[1] == "physics");
}

namespace {
// "12hex" or "<loc>:12hex" -> the 12 hex digits; "<loc>#<i>" -> the normalised static id.
bool OidWord(const std::string& w, std::string* oid) {
    std::string l;
    bool nr;
    int idx;
    if (w.size() > 6 && w.compare(w.size() - 6, 6, "#house") == 0) return *oid = w, true;  // HL-2: a whole building location
    if (w.find('#') != std::string::npos) return ParseStaticId(w, &l, &nr, &idx) ? (*oid = StaticId(l, nr, idx), true) : false;
    const size_t colon = w.rfind(':');
    return NormalizeOid(w.substr(colon == std::string::npos ? 0 : colon + 1), oid);
}
}  // namespace

std::string ErrorReply(const std::string& msg) { return Error(msg); }

bool ParseObjOids(const std::vector<std::string>& a, std::vector<std::string>* oids, std::string* err) {
    oids->clear();
    if (a.size() < 3 || a.size() > 66) return *err = "usage: obj " + (a.size() > 1 ? a[1] : std::string("hide")) + " <oid> [<oid> ...]  (1..64)", false;
    for (size_t i = 2; i < a.size(); ++i) {
        std::string oid;
        if (!OidWord(a[i], &oid)) return *err = "obj " + a[1] + ": bad oid '" + a[i] + "'", false;
        oids->push_back(oid);
    }
    return true;
}

std::string HideShowReply(bool hide, const std::vector<std::string>& oids) {
    std::string o = "{\"ok\":true,\"n\":" + std::to_string(oids.size()) + ",\"results\":[";
    for (size_t i = 0; i < oids.size(); ++i) o += std::string(i ? "," : "") + "{\"oid\":\"" + oids[i] + "\",\"ok\":true}";
    return o + "],\"collision\":\"" + (hide ? "removed with the body" : "back") + "\"}";
}

bool ParseObjScale(const std::vector<std::string>& a, std::string* oid, float s[3], std::string* err) {
    const char* usage = "usage: obj scale <oid> S [SY SZ]  (<oid> = 12 hex or <loc>:<oid48>; each 0.001..1000; one value = uniform)";
    if (a.size() != 4 && a.size() != 6) return *err = usage, false;
    if (!OidWord(a[2], oid)) return *err = usage, false;
    for (size_t i = 3; i < a.size(); ++i) {
        if (!ParseNum(a[i], &s[i - 3]) || !(s[i - 3] >= 0.001f) || s[i - 3] > 1000.0f) return *err = usage, false;
    }
    if (a.size() == 4) s[1] = s[2] = s[0];
    return true;
}

std::string ScaleReply(const std::string& oid, const float s[3]) {
    return "{\"ok\":true,\"oid\":\"" + oid + "\",\"scale\":" + F(s, 3, "%g") + ",\"collision\":\"on build\"}";
}

bool ParseObjPhysics(const std::vector<std::string>& a, std::vector<std::string>* oids, bool* on, std::string* err) {
    oids->clear();
    const char* usage = "usage: obj physics <oid> [<oid> ...] on|off   (on = wake the body, off = stop it)";
    if (a.size() < 4 || a.size() > 67 || (a.back() != "on" && a.back() != "off")) return *err = usage, false;
    *on = a.back() == "on";
    for (size_t i = 2; i + 1 < a.size(); ++i) {
        std::string oid;
        if (!OidWord(a[i], &oid) || oid.find('#') != std::string::npos) return *err = "obj physics: bad oid '" + a[i] + "'", false;
        oids->push_back(oid);
    }
    return true;
}

std::string PhysicsReply(bool on, const std::vector<std::string>& oids) {
    std::string o = "{\"ok\":true,\"n\":" + std::to_string(oids.size()) + ",\"physics\":\"" + (on ? "on" : "off") + "\",\"results\":[";
    for (size_t i = 0; i < oids.size(); ++i) o += std::string(i ? "," : "") + "{\"oid\":\"" + oids[i] + "\",\"ok\":true}";
    return o + "]}";
}

std::string ObjEditStub(const std::vector<std::string>& a) {
    std::string oid;
    if (a[1] == "physics") {
        std::vector<std::string> oids;
        bool on;
        std::string err;
        if (!ParseObjPhysics(a, &oids, &on, &err)) return Error(err);
        return PhysicsReply(on, oids);
    }
    if (a[1] == "scale") {  // the stub server pretends the engine scaled it
        float s[3];
        std::string err;
        if (!ParseObjScale(a, &oid, s, &err)) return Error(err);
        return ScaleReply(oid, s);
    }
    std::vector<std::string> oids;
    std::string err;
    if (!ParseObjOids(a, &oids, &err)) return Error(err);
    return HideShowReply(a[1] == "hide", oids);
}

// --- events ---------------------------------------------------------------------------------------------------------

namespace {
std::string ClickItems(const std::vector<ClickItem>& items) {
    std::string o = "[";
    for (size_t i = 0; i < items.size(); ++i) {
        const ClickItem& c = items[i];
        o += std::string(i ? "," : "") + "{";
        if (!c.oid.empty()) o += "\"oid\":\"" + c.oid + "\",";
        if (!c.id.empty()) o += "\"id\":\"" + Esc(c.id) + "\",\"mdic_index\":" + std::to_string(c.mdic_index) + ",\"set\":\"" + Esc(c.mdic_set) + "\",";
        o += "\"loc\":\"" + Esc(c.loc) + "\",\"kind\":\"" + Esc(c.kind) + "\",\"pos\":" + F(c.pos, 3);
        if (!c.cls.empty()) o += ",\"cls\":\"" + Esc(c.cls) + "\"";
        if (c.has_body) {
            char b[64];
            snprintf(b, sizeof b, ",\"body\":%u,\"shape_key\":%u", c.body, c.shape_key);
            o += b;
        }
        o += "}";
    }
    return o + "]";
}
}  // namespace

std::string EvSelClick(const std::vector<ClickItem>& items, bool add, const std::vector<ClickItem>& under) {
    return "{\"ev\":\"sel_click\",\"items\":" + ClickItems(items) + (under.empty() ? "" : ",\"under\":" + ClickItems(under)) +
           ",\"add\":" + (add ? "true" : "false") + "}";
}

std::string EvXf(const char* phase, const char* mode, const std::vector<XfEntry>& items, bool has_scale) {
    std::string o = std::string("{\"ev\":\"xf\",\"phase\":\"") + phase + "\",\"mode\":\"" + mode + "\",\"items\":[";
    for (size_t i = 0; i < items.size(); ++i) {
        const XfEntry& e = items[i];
        o += std::string(i ? "," : "") + "{\"oid\":\"" + Esc(e.id) + "\",\"xf\":" + F(e.xf, 16, "%.9g");
        if (has_scale) o += ",\"scale\":" + F(e.scale, 3, "%.6g");
        if (!e.parts.empty()) {
            o += ",\"parts\":[";
            for (size_t p = 0; p < e.parts.size(); ++p) {
                o += std::string(p ? "," : "") + "{\"oid\":\"" + Esc(e.parts[p].id) + "\",\"xf\":" + F(e.parts[p].xf, 16, "%.9g") + "}";
            }
            o += "]";
        }
        o += "}";
    }
    return o + "]}";
}

std::string EvKey(const char* action) { return std::string("{\"ev\":\"key\",\"action\":\"") + action + "\"}"; }
std::string EvInput(const char* mode) { return std::string("{\"ev\":\"input\",\"mode\":\"") + mode + "\"}"; }
std::string EvGizmo(const Gizmo& g) {
    return std::string("{\"ev\":\"gizmo\",\"mode\":\"") + ModeName(g.mode) + "\",\"space\":\"" + SpaceName(g.space) + "\"}";
}

// --- readers ----------------------------------------------------------------------------------------------------------

namespace {
// Offset just after `"key":` (first occurrence), or npos.
size_t After(const std::string& j, const char* key) {
    const std::string k = std::string("\"") + key + "\":";
    const size_t at = j.find(k);
    return at == std::string::npos ? at : at + k.size();
}
}  // namespace

bool JsonString(const std::string& j, const char* key, std::string* out) {
    size_t p = After(j, key);
    if (p == std::string::npos || p >= j.size() || j[p] != '"') return false;
    std::string o;
    for (++p; p < j.size() && j[p] != '"'; ++p) {
        if (j[p] == '\\' && p + 1 < j.size()) ++p;
        o += j[p];
    }
    if (p >= j.size()) return false;
    *out = o;
    return true;
}

bool JsonBool(const std::string& j, const char* key, bool* out) {
    const size_t p = After(j, key);
    if (p == std::string::npos) return false;
    if (j.compare(p, 4, "true") == 0) return *out = true, true;
    if (j.compare(p, 5, "false") == 0) return *out = false, true;
    return false;
}

bool JsonFloats(const std::string& j, const char* key, int n, float* out) {
    size_t p = After(j, key);
    if (p == std::string::npos || p >= j.size() || j[p] != '[') return false;
    ++p;
    for (int i = 0; i < n; ++i) {
        char* end = nullptr;
        out[i] = std::strtof(j.c_str() + p, &end);
        if (end == j.c_str() + p) return false;
        p = static_cast<size_t>(end - j.c_str());
        if (p < j.size() && j[p] == ',') ++p;
    }
    return true;
}

bool JsonUInt(const std::string& j, const char* key, unsigned* out) {
    const size_t p = After(j, key);
    if (p == std::string::npos) return false;
    char* end = nullptr;
    const unsigned long v = std::strtoul(j.c_str() + p, &end, 10);
    if (end == j.c_str() + p) return false;
    *out = static_cast<unsigned>(v);
    return true;
}

bool ClickFromPick(const std::string& r, std::vector<ClickItem>* items, std::string* err) {
    items->clear();
    bool ok = false;
    if (!JsonBool(r, "ok", &ok) || !ok) {
        std::string e;
        *err = JsonString(r, "error", &e) ? e : "pick failed";
        return false;
    }
    bool hit = false;
    if (!JsonBool(r, "hit", &hit)) {
        *err = "not a pick reply";
        return false;
    }
    if (!hit) return true;
    ClickItem c;
    if (!JsonString(r, "kind", &c.kind)) {
        *err = "pick reply without kind";
        return false;
    }
    if (c.kind == "terrain") return true;  // the terrain is not selectable: the click clears
    JsonFloats(r, "pos", 3, c.pos);
    JsonString(r, "oid", &c.oid);
    unsigned ud = 0;
    std::string raw;
    if (JsonUInt(r, "ud", &ud) && ud != 0 && JsonString(r, "oid_raw", &raw) && !raw.empty()) c.oid = raw;  // one of several instances
    // of the same id (live spawn): the full key names it; the editor maps it back to the objectid48 for built objects
    JsonString(r, "loc", &c.loc);
    JsonString(r, "cls", &c.cls);
    if (c.kind == "static" && JsonString(r, "static_id", &c.id)) {  // the pick already resolved the MDIC instance
        unsigned mi = 0;
        if (JsonUInt(r, "mdic_index", &mi)) c.mdic_index = static_cast<int>(mi);
        JsonString(r, "set", &c.mdic_set);
    }
    if (JsonUInt(r, "body", &c.body)) {
        c.has_body = true;
        JsonUInt(r, "shape_key", &c.shape_key);
    }
    items->push_back(c);
    return true;
}

void ApplyObjGet(const std::string& r, Item* it) {
    bool ok = false, found = false;
    it->loaded = it->movable = false;
    it->why.clear();
    if (!JsonBool(r, "ok", &ok) || !ok) {
        JsonString(r, "error", &it->why);
        return;
    }
    if (!JsonBool(r, "found", &found) || !found) {
        it->why = "not loaded";
        return;
    }
    it->loaded = true;
    std::string route;
    JsonString(r, "route", &route);
    if (route.empty() || route.rfind("refused", 0) == 0) {
        it->why = route.empty() ? "no route" : route;
    } else {
        it->movable = true;
    }
}

}  // namespace jc3mod::sel
