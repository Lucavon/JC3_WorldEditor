#pragma once
// In-game 3D sculpt tool (S3D-G, docs/work-plans/sculpt3d.md, docs/sculpt3d.md "In the game"): the game-independent pieces, so
// mod/tests/s3dg_test.cpp checks them offline. Tools and their Ctrl inverses, falloff curves, wheel steps, the stroke sampler (lazy
// cursor, spacing, dwell rate), the extrude's path, grab / tunnel / flatten maths, the brush wireframe, the local undo history, the stroke record (op-log
// JSON line), the LOD 9 patches a box touches, the tool column layout. Nothing here touches Windows or the game.
#include <algorithm>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <string>
#include <vector>

namespace jc3mod::s3d {

// --- tools ---------------------------------------------------------------------------------------------------------------

// The buttons of the tool column, in order (hotkeys 1..9, 0, P). Ctrl held (or `inv`) gives the inverse op where one exists.
enum class Tool : int { kAdd = 0, kDig, kSmooth, kFlatten, kInflate, kPinch, kGrab, kNoise, kTunnel, kOptimize, kPaint, kCount };
constexpr int kToolCount = static_cast<int>(Tool::kCount);

// What the kernel is asked to do: the kernel's own tool enum (sculpt3d crate brush.rs `Tool`, same numbers: the C ABI passes them); kWall is its flatten with
// S3D_FLATTEN_WALL (KernelTool).
// The extrude button (Tool::kAdd, named "add" on the link) makes kExtrude strokes; kAdd (a step per dab) lives on in older logs.
// kPaint / kErase never reach the kernel: they move no rock (sculpt3d_paint.h).
enum class Op : int { kAdd = 0, kDig, kInflate, kDeflate, kSmooth, kFlatten, kPinch, kCrease, kGrab, kNoise, kFill, kCarve, kTunnel, kOptimize, kExtrude, kWall, kPaint, kErase, kCount };
inline Op KernelTool(Op o) { return o == Op::kWall ? Op::kFlatten : o; }

inline const char* ToolName(Tool t) {
    static const char* const k[] = {"add", "dig", "smooth", "flatten", "inflate", "pinch", "grab", "noise", "tunnel", "optimize", "paint"};
    const int i = static_cast<int>(t);
    return i >= 0 && i < kToolCount ? k[i] : "?";
}
inline const char* OpName(Op o) {
    static const char* const k[] = {"add", "dig", "inflate", "deflate", "smooth", "flatten", "pinch", "crease", "grab", "noise", "fill",
                                    "carve", "tunnel", "optimize", "extrude", "wall", "paint", "erase"};
    const int i = static_cast<int>(o);
    return i >= 0 && i < static_cast<int>(Op::kCount) ? k[i] : "?";
}
// What the user reads (HUD, hints; the handbook's names): noise = ROUGHEN, the rest their op name in capitals.
inline std::string OpLabel(Op o) {
    if (o == Op::kNoise) return "ROUGHEN";
    std::string s = OpName(o);
    for (char& c : s) c = static_cast<char>(c >= 'a' && c <= 'z' ? c - 'a' + 'A' : c);
    return s;
}

// "dig" -> Tool::kDig (also the inverse names: "deflate" -> inflate with *inv = true). False when unknown.
inline bool ToolFromName(const std::string& s, Tool* t, bool* inv) {
    *inv = false;
    for (int i = 0; i < kToolCount; ++i) {
        if (s == ToolName(static_cast<Tool>(i))) {
            *t = static_cast<Tool>(i);
            return true;
        }
    }
    struct Alias { const char* n; Tool t; bool inv; };
    static const Alias k[] = {{"extrude", Tool::kAdd, false}, {"deflate", Tool::kInflate, true}, {"crease", Tool::kPinch, true},
                              {"fill", Tool::kTunnel, true}, {"wall", Tool::kFlatten, true}, {"erase", Tool::kPaint, true},
                              {"plane", Tool::kFlatten, false}, {"move", Tool::kGrab, false}, {"roughen", Tool::kNoise, false},
                              {"simplify", Tool::kOptimize, false}};
    for (const auto& a : k) {
        if (s == a.n) {
            *t = a.t, *inv = a.inv;
            return true;
        }
    }
    return false;
}

// The op of a tool, Ctrl-inverted or not. Extrude <-> dig, inflate <-> deflate, pinch -> crease (pinch + groove), tunnel <-> fill (a bore
// of solid: the kernel's union with the capsule), flatten -> wall (an upright plane), paint <-> erase. Smooth, grab, noise and optimize have no inverse (Ctrl = the same).
inline Op OpOf(Tool t, bool inv) {
    switch (t) {
        case Tool::kAdd: return inv ? Op::kDig : Op::kExtrude;
        case Tool::kDig: return inv ? Op::kExtrude : Op::kDig;
        case Tool::kSmooth: return Op::kSmooth;
        case Tool::kFlatten: return inv ? Op::kWall : Op::kFlatten;
        case Tool::kInflate: return inv ? Op::kDeflate : Op::kInflate;
        case Tool::kPinch: return inv ? Op::kCrease : Op::kPinch;
        case Tool::kGrab: return Op::kGrab;
        case Tool::kNoise: return Op::kNoise;
        case Tool::kTunnel: return inv ? Op::kFill : Op::kTunnel;
        case Tool::kOptimize: return Op::kOptimize;
        case Tool::kPaint: return inv ? Op::kErase : Op::kPaint;
        default: return Op::kSmooth;
    }
}
inline bool HasInverse(Tool t) { return OpOf(t, true) != OpOf(t, false); }

// Tool colour (brush wireframe + the button's accent), rgba 0..1. Material-ish: green adds, red removes, blue shapes.
inline void OpColour(Op o, float rgba[4]) {
    float c[3] = {0.9f, 0.9f, 0.9f};
    switch (o) {
        case Op::kAdd: case Op::kExtrude: case Op::kInflate: case Op::kFill: c[0] = 0.35f, c[1] = 0.95f, c[2] = 0.45f; break;
        case Op::kDig: case Op::kDeflate: case Op::kTunnel: case Op::kCarve: c[0] = 1.0f, c[1] = 0.35f, c[2] = 0.3f; break;
        case Op::kSmooth: c[0] = 0.45f, c[1] = 0.75f, c[2] = 1.0f; break;
        case Op::kFlatten: case Op::kWall: c[0] = 1.0f, c[1] = 0.85f, c[2] = 0.3f; break;
        case Op::kPinch: case Op::kCrease: c[0] = 0.85f, c[1] = 0.5f, c[2] = 1.0f; break;
        case Op::kGrab: c[0] = 1.0f, c[1] = 0.6f, c[2] = 0.15f; break;
        case Op::kNoise: c[0] = 0.75f, c[1] = 0.65f, c[2] = 0.5f; break;
        case Op::kOptimize: c[0] = 0.3f, c[1] = 0.95f, c[2] = 0.95f; break;
        default: break;
    }
    rgba[0] = c[0], rgba[1] = c[1], rgba[2] = c[2], rgba[3] = 0.95f;
}

// Hotkey of a tool button: '1'..'9', '0' for the tenth, P = Paint.
inline int ToolHotkey(Tool t) {
    const int i = static_cast<int>(t);
    return t == Tool::kPaint ? 'P' : i == 9 ? '0' : '1' + i;
}
// The tool of a key (vk '0'..'9', 'P'), false for other keys.
inline bool ToolOfKey(int vk, Tool* t) {
    if (vk == 'P') {
        *t = Tool::kPaint;
        return true;
    }
    if (vk < '0' || vk > '9') return false;
    *t = static_cast<Tool>(vk == '0' ? 9 : vk - '1');
    return true;
}

// --- falloff -------------------------------------------------------------------------------------------------------------

// The kernel's falloff curves (brush.rs `Falloff`, same numbers); the kernel owns their maths, the tool only names them.
enum class Falloff : int { kSmooth = 0, kLinear, kSharp, kConstant, kCount };
inline const char* FalloffName(Falloff f) {
    static const char* const k[] = {"smooth", "linear", "sharp", "constant"};
    const int i = static_cast<int>(f);
    return i >= 0 && i < static_cast<int>(Falloff::kCount) ? k[i] : "?";
}
inline bool FalloffFromName(const std::string& s, Falloff* f) {
    for (int i = 0; i < static_cast<int>(Falloff::kCount); ++i) {
        if (s == FalloffName(static_cast<Falloff>(i))) {
            *f = static_cast<Falloff>(i);
            return true;
        }
    }
    return false;
}
inline Falloff NextFalloff(Falloff f) { return static_cast<Falloff>((static_cast<int>(f) + 1) % static_cast<int>(Falloff::kCount)); }

// --- brush size / strength ----------------------------------------------------------------------------------------------

struct Limits {
    float r_min = 0.5f, r_max = 64.0f;  // wheel range; typed values may go past (with a warning)
    float s_min = 0.02f, s_max = 1.0f;
};
// Paint has one value every 2 m: no finer brush, and larger ones cost no rock.
inline Limits LimitsOf(Tool t) {
    Limits l;
    if (t == Tool::kPaint) l.r_min = 2.0f, l.r_max = 128.0f;
    return l;
}
// Paint and the sculpt tools have a brush each: a change between them swaps the two.
struct BrushSize {
    float radius = 12, strength = 1;  // (Paint's to begin with)
    Falloff falloff = Falloff::kSmooth;
};

// --- the ground's extent (S3D-G): the kernel knows heights only inside the grid it was given -------------------------------------
// On a big world the editor sends ONE cell (`terrain_sculpt3d.py preview --cell`); a stroke that starts outside it would sculpt on
// heights the kernel does not have. The tool refuses it and says which square it has.
struct GroundBox {
    bool valid = false;
    double x0 = 0, z0 = 0, x1 = 0, z1 = 0;
};
inline GroundBox GroundBoxOf(double x0, double z0, long long cols, long long rows, double step) {
    GroundBox b;
    if (cols < 2 || rows < 2 || !(step > 0)) return b;
    b.valid = true, b.x0 = x0, b.z0 = z0, b.x1 = x0 + static_cast<double>(cols - 1) * step, b.z1 = z0 + static_cast<double>(rows - 1) * step;
    return b;
}
inline bool InGround(const GroundBox& b, double x, double z) { return !b.valid || (x >= b.x0 && x <= b.x1 && z >= b.z0 && z <= b.z1); }
inline std::string OutsideGroundText(const GroundBox& b) {
    char t[200];
    snprintf(t, sizeof t, "OUTSIDE THE SCULPT GROUND (X %.0f TO %.0f, Z %.0f TO %.0f): THE EDITOR SENDS THE GROUND OF ONE CELL", b.x0, b.x1, b.z0, b.z1);
    return t;
}
// A number after "key": in a JSON text (the preview file's ground block), false when missing.
inline bool JsonNumberAfter(const std::string& j, size_t from, const char* key, double* out) {
    const std::string k = std::string("\"") + key + "\"";
    size_t p = j.find(k, from);
    if (p == std::string::npos) return false;
    p = j.find(':', p + k.size());
    if (p == std::string::npos) return false;
    char* end = nullptr;
    *out = std::strtod(j.c_str() + p + 1, &end);
    return end != j.c_str() + p + 1;
}
// The ground box of a preview.json ({"ground": {cols, rows, x0, z0, step, ...}}).
inline GroundBox GroundBoxOfPreview(const std::string& json) {
    const size_t g = json.find("\"ground\"");
    double cols = 0, rows = 0, x0 = 0, z0 = 0, step = 0;
    if (g == std::string::npos || !JsonNumberAfter(json, g, "cols", &cols) || !JsonNumberAfter(json, g, "rows", &rows) ||
        !JsonNumberAfter(json, g, "x0", &x0) || !JsonNumberAfter(json, g, "z0", &z0) || !JsonNumberAfter(json, g, "step", &step)) {
        return GroundBox{};
    }
    return GroundBoxOf(x0, z0, static_cast<long long>(cols), static_cast<long long>(rows), step);
}

// --- placed objects after a stroke (S3D-G): they stay where they are; the tool says which ones the stroke buried or undercut -------
// The volume's field (m, + = air) at two points of an object's pivot (props stand with their pivot on their base): just above it
// (inside the object's foot) and under it. Rock above the foot = buried; air under it = floating; else resting.
enum class ObjectRest : int { kResting = 0, kBuried, kFloating };
constexpr float kRestProbeUp = 0.3f, kRestProbeDown = 0.8f, kRestMargin = 0.3f;
inline ObjectRest ClassifyRest(float field_above, float field_below) {
    if (field_above < -kRestMargin) return ObjectRest::kBuried;
    if (field_below > kRestMargin) return ObjectRest::kFloating;
    return ObjectRest::kResting;
}
// The HUD warning for a stroke's counts ("" = nothing to say).
inline std::string RestWarning(int buried, int floating) {
    if (!buried && !floating) return "";
    char b[160];
    if (buried && floating) {
        snprintf(b, sizeof b, "THIS STROKE BURIED %d OBJECT%s AND LEFT %d FLOATING (THEY STAY WHERE THEY ARE: MOVE THEM WITH G)", buried,
                 buried == 1 ? "" : "S", floating);
    } else if (buried) {
        snprintf(b, sizeof b, "THIS STROKE BURIED %d OBJECT%s IN ROCK (%s STAY%s WHERE %s: MOVE WITH G)", buried, buried == 1 ? "" : "S",
                 buried == 1 ? "IT" : "THEY", buried == 1 ? "S" : "", buried == 1 ? "IT IS" : "THEY ARE");
    } else {
        snprintf(b, sizeof b, "THIS STROKE LEFT %d OBJECT%s FLOATING (%s STAY%s WHERE %s: MOVE WITH G)", floating, floating == 1 ? "" : "S",
                 floating == 1 ? "IT" : "THEY", floating == 1 ? "S" : "", floating == 1 ? "IT IS" : "THEY ARE");
    }
    return b;
}

// How far (m) a stroke has to move the surface somewhere for the user to see it (s3d_stroke_moved): a step much lower than the brush is no wall.
constexpr double LeastSeen(Op op, double radius) { return op != Op::kWall ? 0.04 : radius > 4.0 ? 0.15 * radius : 0.6; }
// The HUD warning for a stroke that did less: what to do instead. up: the first point's normal, y (0 = an upright face); road: s3d_stroke_moved said that a road's bed lies there.
inline std::string NoChangeWarning(Op op, double up, bool road = false) {
    if (road) return "THE ROAD KEEPS ITS GROUND HERE: MOVE THE ROAD TO SHAPE THE ROCK UNDER IT";
    if (op == Op::kWall && std::abs(up) < 0.5) return "NOTHING CHANGED: IT IS UPRIGHT HERE ALREADY";
    if (op == Op::kWall) return "TOO LEVEL HERE FOR A WALL: START ON A SLOPE OR A CLIFF (THE FIRST POINT SETS WHERE THE WALL STANDS)";
    if (op == Op::kFlatten || op == Op::kSmooth) return "NOTHING CHANGED: IT IS " + std::string(op == Op::kSmooth ? "SMOOTH" : "FLAT") + " HERE ALREADY";
    return "NOTHING CHANGED HERE: TRY A BIGGER BRUSH OR MORE STRENGTH";
}

// A text in quotes for a JSON line (control characters left out).
inline std::string Q(const std::string& s) {
    std::string o = "\"";
    for (char c : s) {
        if (c == '"' || c == '\\') o += '\\';
        if (static_cast<unsigned char>(c) >= 0x20) o += c;
    }
    return o + "\"";
}

// --- the F1 help panel's rows (pure: the panel draws them, s3dg_test checks them) -------------------------------------------------
struct HelpRow {
    std::string key, what, extra;  // the key chip, what it does, a dim note (the Ctrl inverse)
};
// "EXTRUDE" -> "Extrude" (the panel speaks the editor's sentence case; the HUD keeps the game's capitals).
inline std::string SentenceCase(const std::string& s) {
    std::string o = s;
    for (size_t i = 1; i < o.size(); ++i) o[i] = static_cast<char>(o[i] >= 'A' && o[i] <= 'Z' ? o[i] - 'A' + 'a' : o[i]);
    return o;
}
// One row per tool, from the tool table itself (hotkey, label, Ctrl inverse): a new tool shows up here without touching the help.
inline std::vector<HelpRow> HelpToolRows() {
    std::vector<HelpRow> out;
    for (int i = 0; i < kToolCount; ++i) {
        const Tool t = static_cast<Tool>(i);
        HelpRow r;
        r.key = std::string(1, static_cast<char>(ToolHotkey(t)));
        r.what = SentenceCase(OpLabel(OpOf(t, false)));
        if (HasInverse(t)) r.extra = "Ctrl: " + SentenceCase(OpLabel(OpOf(t, true)));
        out.push_back(r);
    }
    return out;
}
// What surprises a first-time user (one line each, no key): the panel's "Good to know" section.
inline std::vector<std::string> HelpNotes() {
    return {"Objects stay put: the HUD warns if a stroke buries one or lifts its ground.",
            "Strokes start inside the ground the editor sent (one 4 km cell on big worlds).",
            "With the editor connected, undo / redo use its history; the settle saves strokes."};
}
// The keys and the mouse (docs/sculpt3d.md "Keys and mouse"); the ranges come from Limits, the falloffs from their names.
inline std::vector<HelpRow> HelpKeyRows(const Limits& l, int toggle_vk) {
    char rr[64], sr[64];
    snprintf(rr, sizeof rr, "Radius, %g to %g m (x1.15 per notch)", l.r_min, l.r_max);
    snprintf(sr, sizeof sr, "Strength, %g to %g", l.s_min, l.s_max);
    std::string fall;
    for (int i = 0; i < static_cast<int>(Falloff::kCount); ++i) fall += (i ? ", " : "") + std::string(FalloffName(static_cast<Falloff>(i)));
    const std::string tk = toggle_vk >= 'A' && toggle_vk <= 'Z' ? std::string(1, static_cast<char>(toggle_vk)) : "B";
    return {{tk, "Sculpt mode on / off", ""},
            {"Left button", "Sculpt (hold): at the crosshair, or under the cursor in mouse mode", ""},
            {"Ctrl", "Hold for the tool's inverse", "Extrude / dig, tunnel / fill ..."},
            {"Extrude / dig", "Hold still: grows on. Move: draws the shape on", "one smooth shape"},
            {"Ctrl + flatten", "Wipe along a slope: a flat, upright wall", "through the point you press"},
            {"Wheel, drawing", "Down: towards you, up: away (dig: shallower, deeper)", ""},
            {"Wheel", rr, "Paint: 2 to 128 m"},
            {"Shift + wheel", sr, ""},
            {"[  ]", "Radius smaller / larger", ""},
            {"F", "Falloff: " + fall, ""},
            {"V", "Hide / show plants and trees", "back on when sculpt mode ends"},
            {"Q", "Paint: the next layer (Shift + Q: the one before)", "or click it in the list"},
            {"I", "Paint: the layer painted under the brush", ""},
            {"L", "Paint: let the layer grow here (steep, high ...)", "the red line says it"},
            {"Ctrl+Z  Ctrl+Y", "Undo / redo a whole stroke", "editor history when connected"},
            {"Ctrl+Alt", "Mouse mode: click the tool column", ""},
            {"F1", "Show / hide this help", ""}};
}
// One wheel notch = x1.15 radius (so 16 notches about doubles it four times), clamped to the wheel range. Typed `s3d radius` bypasses.
inline float WheelRadius(float r, float notches, const Limits& l) {
    if (!(r > 0.0f) || !std::isfinite(r)) r = 4.0f;
    const float v = r * std::pow(1.15f, notches);
    return std::min(std::max(v, std::min(l.r_min, r)), std::max(l.r_max, r));
}
// Shift+wheel: 0.05 per notch, clamped to the wheel range.
inline float WheelStrength(float s, float notches, const Limits& l) {
    if (!std::isfinite(s)) s = 0.5f;
    const float v = std::round((s + 0.05f * notches) * 100.0f) / 100.0f;
    return std::min(std::max(v, l.s_min), l.s_max);
}

// The kernel's strength of a dab (brush.rs units) from the user's 0..1: add / dig / inflate / deflate / noise / crease move the surface by
// metres per dab (12 % of the radius at full strength, at least 5 cm), optimize takes a tolerance in metres (0.1..2 m: the one mesher merges 4 m cells within it), the rest a
// fraction as given.
// The kernel's radius: typed radii past the wheel's 64 m are allowed (with a warning) up to 256 m; the kernel never sees more.
constexpr float kKernelRadiusMax = 256.0f;
inline float KernelStrength(Op op, float s, float radius) {
    switch (op) {
        case Op::kNoise:
            // roughen: every dab of a stroke adds the stroke's one noise pattern again (one seed per stroke), so a dab's amplitude has to
            // be small next to the pattern's feature size (radius / 4): 2.5 % of the radius at full strength. At the 12 % of add / dig,
            // 15 dabs piled ~14 m of noise onto 4 m features and tore the surface into shards (2026-11-21 user test).
            return std::min(s * std::max(0.02f, 0.025f * radius), 0.1f * radius);
        case Op::kAdd: case Op::kDig: case Op::kInflate: case Op::kDeflate: case Op::kCrease:
            // capped at half the radius per dab: a typed strength past 1 is allowed (with a warning) but must not make the kernel's
            // gather explode (S3D-R G-1: strength 1000 at r 4 aborted the process)
            return std::min(s * std::max(0.05f, 0.12f * radius), 0.5f * radius);
        case Op::kOptimize: return 0.1f + 1.9f * std::min(1.0f, std::max(0.0f, s));
        default: return s;
    }
}

// --- vectors ------------------------------------------------------------------------------------------------------------

struct V3 {
    float x = 0, y = 0, z = 0;
};
inline V3 Add(V3 a, V3 b) { return {a.x + b.x, a.y + b.y, a.z + b.z}; }
inline V3 Sub(V3 a, V3 b) { return {a.x - b.x, a.y - b.y, a.z - b.z}; }
inline V3 Mul(V3 a, float s) { return {a.x * s, a.y * s, a.z * s}; }
inline float Dot(V3 a, V3 b) { return a.x * b.x + a.y * b.y + a.z * b.z; }
inline V3 Cross(V3 a, V3 b) { return {a.y * b.z - a.z * b.y, a.z * b.x - a.x * b.z, a.x * b.y - a.y * b.x}; }
inline float Len(V3 a) { return std::sqrt(Dot(a, a)); }
inline V3 Norm(V3 a, V3 fallback = {0, 1, 0}) {
    const float l = Len(a);
    return l > 1e-6f && std::isfinite(l) ? Mul(a, 1.0f / l) : fallback;
}
inline V3 Lerp(V3 a, V3 b, float t) { return Add(a, Mul(Sub(b, a), t)); }
inline bool Finite(V3 a) { return std::isfinite(a.x) && std::isfinite(a.y) && std::isfinite(a.z); }

// Two unit vectors perpendicular to n and to each other (any n, also straight up / down).
inline void Basis(V3 n, V3* u, V3* w) {
    n = Norm(n);
    const V3 ref = std::fabs(n.y) < 0.9f ? V3{0, 1, 0} : V3{1, 0, 0};
    *u = Norm(Cross(ref, n));
    *w = Cross(n, *u);
}

// Ray (o + t d) against the plane through p with normal n; false when parallel or behind.
inline bool RayPlane(V3 o, V3 d, V3 p, V3 n, V3* hit) {
    const float den = Dot(d, n);
    if (std::fabs(den) < 1e-5f) return false;
    const float t = Dot(Sub(p, o), n) / den;
    if (!(t > 0.0f) || !std::isfinite(t)) return false;
    *hit = Add(o, Mul(d, t));
    return true;
}

// --- stroke sampling ----------------------------------------------------------------------------------------------------

// One dab: where, oriented how, and (grab) the move it makes; (tunnel) the bore segment a -> b.
struct Dab {
    V3 p, n;
    V3 a, b;        // tunnel: segment; grab: from (a) to (b)
    float w = 1.0f; // strength factor of this dab (spacing / dwell share), multiplies the brush strength
};

// The stroke sampler: the brush follows a lazily smoothed cursor hit, dabs are laid every `spacing` x radius along the path (each one
// interpolated, so a fast drag leaves no gaps) and, while the cursor rests, at `dwell_hz` (add / dig keep building up). Per tick the
// caller feeds the newest hit and takes the dabs. Times in seconds.
struct SamplerConfig {
    float spacing = 0.25f;   // dab distance as a share of the radius
    float dwell_hz = 12.0f;  // dabs per second while the cursor rests
    float lazy_tau = 0.035f; // cursor smoothing time constant (0 = none)
    int max_per_tick = 24;   // a jump does not flood the kernel
};
class StrokeSampler {
public:
    void Begin(V3 p, V3 n, float t) {
        have_ = true, p_ = p, n_ = Norm(n), last_dab_ = p, last_t_ = t, carry_ = 0.0f;
        first_ = true;
    }
    void End() { have_ = false; }
    bool Active() const { return have_; }
    V3 Point() const { return p_; }
    V3 Normal() const { return n_; }
    // Feed the cursor hit at time t; appends this tick's dabs. radius = current brush radius.
    void Feed(V3 raw_p, V3 raw_n, float t, float radius, const SamplerConfig& c, std::vector<Dab>* out) {
        if (!have_ || !Finite(raw_p)) return;
        const float dt = std::max(0.0f, t - last_t_);
        const float k = c.lazy_tau > 0.0f ? 1.0f - std::exp(-dt / c.lazy_tau) : 1.0f;
        const V3 prev = p_;
        p_ = Lerp(p_, raw_p, std::min(1.0f, std::max(0.0f, k)));
        n_ = Norm(Lerp(n_, Norm(raw_n, n_), std::min(1.0f, std::max(0.0f, k))), n_);
        last_t_ = t;
        const float step = std::max(0.05f, c.spacing * std::max(radius, 0.05f));
        int emitted = 0;
        if (first_) {  // the press itself always lays one dab
            first_ = false;
            out->push_back(MakeDab(p_, n_, 1.0f));
            last_dab_ = p_, dwell_ = 0.0f;
            return;
        }
        const float seg = Len(Sub(p_, prev));
        // along the path: walk from the last dab position
        float travelled = Len(Sub(p_, last_dab_));
        if (travelled >= step) {
            const V3 from = last_dab_;
            const int n = std::min(c.max_per_tick, static_cast<int>(travelled / step));
            for (int i = 1; i <= n; ++i) {
                const V3 q = Lerp(from, p_, static_cast<float>(i) * step / travelled);
                out->push_back(MakeDab(q, n_, 1.0f));
                ++emitted;
            }
            last_dab_ = n < static_cast<int>(travelled / step) ? p_ : Lerp(from, p_, static_cast<float>(n) * step / travelled);
            dwell_ = 0.0f;
        } else if (c.dwell_hz > 0.0f) {  // resting or moving slower than a spacing per tick: dabs in time, so the effect builds up as
            // long as the button is held (it used to need a still cursor: a slow drag laid almost nothing, 2026-11-21 user test)
            (void)seg;
            dwell_ += dt * c.dwell_hz;
            while (dwell_ >= 1.0f && emitted < c.max_per_tick) {
                dwell_ -= 1.0f;
                out->push_back(MakeDab(p_, n_, 1.0f));
                ++emitted;
            }
        }
    }

private:
    static Dab MakeDab(V3 p, V3 n, float w) {
        Dab d;
        d.p = p, d.n = n, d.a = p, d.b = p, d.w = w;
        return d;
    }
    bool have_ = false, first_ = false;
    V3 p_, n_{0, 1, 0}, last_dab_;
    float last_t_ = 0, carry_ = 0, dwell_ = 0;
};

// The wheel during a stroke: metres farther (+) or nearer (-) still to go, eased, so a notch leaves no kink in the shape.
struct DepthEase {
    float left = 0;
    // A notch = half a radius, or 4 % of the distance where that is more (far away half a radius is a pixel).
    void Add(float notches, float r, float depth) { left += notches * std::max(0.5f * r, 0.04f * depth); }
    float Take(float dt) {
        const float t = std::fabs(left) < 0.01f ? left : left * (1.0f - std::exp(-std::max(0.0f, dt) / 0.1f));
        left -= t;
        return t;
    }
};

// Grab: the point under the cursor at the press moves with the cursor on the plane through it facing the camera. Each tick gives the
// move since the last tick (the kernel's grab applies deltas, so the stroke is the sum of its dabs).
// The wheel moves that plane nearer or farther.
struct GrabState {
    bool on = false;
    V3 anchor, plane_n, last;
    float away = 0;   // the plane from the anchor, along plane_n (m)
    DepthEase depth;  // the wheel
};
inline void GrabBegin(GrabState* g, V3 hit, V3 cam_fwd) {
    g->on = true, g->anchor = hit, g->last = hit, g->plane_n = Norm(cam_fwd, {0, 0, 1});
}
// cursor ray o + t d; false when the ray misses the plane (nothing moves).
inline bool GrabStep(GrabState* g, V3 o, V3 d, float dt, Dab* out) {
    V3 q;
    if (!g->on) return false;
    const float ahead = Dot(Sub(g->anchor, o), g->plane_n);  // (the plane stays in front of the viewer)
    g->away = std::max(g->away + g->depth.Take(dt), std::min(0.0f, 0.1f * ahead - ahead));
    if (!RayPlane(o, d, Add(g->anchor, Mul(g->plane_n, g->away)), g->plane_n, &q)) return false;
    out->a = g->last, out->b = q, out->p = g->last, out->n = Norm(Sub(q, g->last), g->plane_n), out->w = 1.0f;
    const bool moved = Len(Sub(q, g->last)) > 1e-3f;
    if (moved) g->last = q;
    return moved;
}

// Where the grabbed surface point is when the cursor is at `cursor`: the anchor plus the cursor's move scaled by the strength (0..1).
// The kernel's grab warps the field around its dab's centre; that centre must be this point, not the cursor: with strength < 1 the
// cursor runs ahead of the surface, and once it is a radius ahead the pull stopped (2026-11-21: a long pull topped out at 0.6 radius;
// kernel test grab_probe). So the dabs carry surface moves and the kernel's strength is 1.
inline V3 GrabSurface(const GrabState& g, V3 cursor, float strength) {
    const float s = std::min(1.0f, std::max(0.0f, strength));
    return Add(g.anchor, Mul(Sub(cursor, g.anchor), s));
}

// Tunnel: a bore whose head starts at the press hit (pushed in by half the radius so the mouth opens) and advances along the cursor
// ray direction while the button is held, at `speed` m/s; each tick's capsule = old head -> new head. max_len stops a runaway bore.
struct TunnelState {
    bool on = false;
    V3 head;
    float length = 0;
};
inline void TunnelBegin(TunnelState* s, V3 hit, V3 dir, float radius) {
    s->on = true, s->length = 0;
    s->head = Add(hit, Mul(Norm(dir), -0.5f * radius));  // start a little in front of the face: the mouth is carved, not just a pit
}
inline bool TunnelStep(TunnelState* s, V3 dir, float speed, float dt, float max_len, Dab* out) {
    if (!s->on || !(dt > 0.0f) || !(speed > 0.0f)) return false;
    const float step = std::min(speed * dt, std::max(0.0f, max_len - s->length));
    if (!(step > 1e-4f)) return false;
    const V3 d = Norm(dir);
    const V3 next = Add(s->head, Mul(d, step));
    out->a = s->head, out->b = next, out->p = next, out->n = Mul(d, -1.0f), out->w = 1.0f;
    s->head = next, s->length += step;
    return true;
}

// Extrude and dig: the stroke is the path of a ball; the kernel makes ONE shape of the whole path and joins it to the ground as it was before the stroke
// (sculpt3d crate tube.rs: rock along it, or a cut), so the shape never builds on itself. This state turns the cursor into that path:
// * on the ground the ball follows the surface under the cursor (the surface from before the stroke), standing out of it (extrude) or sunk into it (dig);
//   held still it goes on along the surface's normal, out or in;
// * past an edge (the cursor leaves the surface for the sky or for ground far behind it), or (extrude) moved once it has grown out by a radius, the ball
//   is in the air: it keeps its distance from the camera and moves as the cursor and the camera move. Held still there it stays;
// * an air ball that comes to the surface in front of it stands on it from there on: pulled down towards the viewer it lands on the near ground and
//   comes closer along it, instead of going on into the ground where nobody sees it;
// * the wheel moves it nearer or farther along the line of sight (a dig on the ground: deeper or shallower).
struct RockHit {
    bool ok = false;
    V3 p, n;
};
// The way the surface around a hit faces: the plane that fits the hit and 24 points on three circles round it best, as seen from outside. The point's own normal
// follows every bump, and a plane laid by it lies askew. `r` = the brush's radius.
template <class Cast>
V3 AreaNormal(const Cast& cast, V3 p, V3 n, float r) {
    n = Norm(n);
    for (int round = 0; round < 2; ++round) {  // (the second time from straight above the plane found)
        const V3 s = Norm(Cross(n, std::fabs(n.y) < 0.9f ? V3{0, 1, 0} : V3{1, 0, 0})), t = Cross(n, s);
        // least squares: h = c + a x + b y over the plane through p
        double m = 1, x = 0, y = 0, h = 0, xx = 0, yy = 0, xy = 0, xh = 0, yh = 0;
        for (int i = 0; i < 24; ++i) {
            const float a = 6.2831853f * static_cast<float>(i) / 8.0f + 0.2618f * static_cast<float>(i / 8), away = r * (0.25f + 0.25f * static_cast<float>(i / 8));
            const float u = away * std::cos(a), v = away * std::sin(a);
            const RockHit k = cast(Add(Add(p, Mul(n, r)), Add(Mul(s, u), Mul(t, v))), Mul(n, -1.0f));
            const float up = Dot(Sub(k.p, p), n);
            if (!k.ok || std::fabs(up) > r) continue;  // (past an edge)
            m += 1, x += u, y += v, h += up, xx += u * u, yy += v * v, xy += u * v, xh += u * up, yh += v * up;
        }
        xx -= x * x / m, yy -= y * y / m, xy -= x * y / m, xh -= x * h / m, yh -= y * h / m;
        const double det = xx * yy - xy * xy;
        if (!(det > 1e-3 * r * r * r * r)) break;  // (hits on one line, or none)
        n = Norm(Sub(n, Add(Mul(s, static_cast<float>((xh * yy - yh * xy) / det)), Mul(t, static_cast<float>((yh * xx - xh * xy) / det)))), n);
    }
    return n;
}
// The way a wall through a surface that faces `n` looks: level, away from the rock; on ground so flat that it faces no side, towards the viewer.
inline V3 WallNormal(V3 n, V3 cam_fwd) {
    n = Norm(n);
    const bool side = n.x * n.x + n.z * n.z > 0.2f * 0.2f;
    return Norm(side ? V3{n.x, 0, n.z} : V3{-cam_fwd.x, 0, -cam_fwd.z}, {0, 0, 1});
}
// Where a wall's brush is: the cursor's ray on the plane through `p`. False where the ray passes it by, or meets it so far off that it runs almost along it.
inline bool WallStep(V3 o, V3 d, V3 p, V3 n, float r, V3* q) {
    return RayPlane(o, d, p, n, q) && Len(Sub(*q, o)) < 3.0f * Len(Sub(p, o)) + 4.0f * r;
}

// The thinnest arm the terrain mesh (4 m cells) holds: at 3 m 6 % of the arms on steep ground come out in pieces, at 4 m 1 % (kernel test random_arms).
constexpr float kExtrudeRadiusMin = 4.0f;
// A grab carries a ball of rock in the middle of its brush as it is (GrabCore), and what it draws out is as thick as that: at least an extrude's arm.
constexpr float kGrabRadiusMin = 7.0f;
inline float GrabCore(float r) { return std::max(0.5f * r, std::min(kExtrudeRadiusMin, 0.6f * r)); }
inline float RadiusMin(Op op) { return op == Op::kExtrude ? kExtrudeRadiusMin : op == Op::kGrab ? kGrabRadiusMin : 0.0f; }
// The radius an op works with (what the ring shows and the kernel gets).
inline float OpRadius(Op op, float radius) { return std::min(std::max(radius, RadiusMin(op)), kKernelRadiusMax); }
inline std::string ThinText(Op op) {
    return OpLabel(op) + " WORKS WITH AT LEAST " + std::to_string(static_cast<int>(RadiusMin(op))) + " M: THINNER ROCK BREAKS APART IN THE GAME'S TERRAIN MESH";
}
// The falloff of an extrude = the blend at its root (m).
inline float ExtrudeBlend(Falloff f, float r) { return r * (f == Falloff::kSmooth ? 0.75f : f == Falloff::kLinear ? 0.5f : f == Falloff::kSharp ? 0.25f : 0.1f); }

struct ExtrudeSpot {
    V3 p, n;          // the surface point under the ball
    V3 head;          // the ball's centre
    V3 laid;          // the last point given to the path
    V3 ray_o, ray_d;  // the aim of the last step
};
struct ExtrudeState : ExtrudeSpot {
    bool on = false;
    bool air = false;
    bool clear = false;  // in the air: nothing stands in front of the ball (behind a ridge something does)
    float side = 1;   // 1 = out of the surface (extrude), -1 = into it (dig)
    float r = 4;      // the ball
    float off = 0;    // on the ground: its centre from the surface, towards `side` (the strength: from just touching it to half a radius past it)
    float rate = 0;   // how fast it goes on while held still (m/s)
    float farthest = 0;  // the ground further than this from the camera is not followed (m)
    float lift = 0;   // how far it has gone on
    float ahead = 0;  // how far the surface has run away from the cursor (m): the points since it began wait in `held`, `safe` = where it began
    V3 skew;          // the aim = the cursor's direction + this: a ball that landed beside the cursor's own ground point goes on from where it landed
    DepthEase depth;  // the wheel
    ExtrudeSpot safe;
    std::vector<Dab> held;
    V3 rest_o, rest_d;  // the ray the cursor rests at, and for how long (s)
    float rest = 0;
};
constexpr float kExtrudeHold = 0.35f;  // s of rest before it grows
constexpr float kExtrudeGraze = 8.0f;  // a surface seen flatter than 1 in 8 (7 degrees) runs away from the cursor

// The surface's normal over the ball's width: the mean of the hits around `h` (one voxel's normal would send a long arm off at an angle).
template <class Cast>
V3 BroadNormal(const Cast& cast, V3 o, const RockHit& h, float r) {
    V3 u, w, sum = h.n;
    Basis(h.n, &u, &w);
    for (int i = 0; i < 6; ++i) {
        const float a = 6.2831853f * static_cast<float>(i) / 6.0f;
        const V3 q = Add(h.p, Add(Mul(u, 0.7f * r * std::cos(a)), Mul(w, 0.7f * r * std::sin(a))));
        const RockHit s = cast(o, Norm(Sub(q, o)));
        if (s.ok && Len(Sub(s.p, h.p)) < 2.0f * r) sum = Add(sum, s.n);
    }
    return Norm(sum, h.n);
}

inline void ExtrudeLay(ExtrudeState* s, float gap, std::vector<Dab>* out) {
    if (Len(Sub(s->head, s->laid)) < gap) return;
    Dab d;
    d.p = d.a = d.b = s->laid = s->head, d.n = s->n;
    out->push_back(d);
}
// The points that waited belong to the path.
inline void ExtrudeKeep(ExtrudeState* s, std::vector<Dab>* out) {
    out->insert(out->end(), s->held.begin(), s->held.end());
    s->held.clear(), s->ahead = 0.0f, s->safe = *s;
}
inline V3 ExtrudeStand(const ExtrudeState& s) { return Add(s.p, Mul(s.n, s.side * (s.off + s.lift))); }
template <class Cast>
void ExtrudeOnGround(ExtrudeState* s, const Cast& cast, V3 o, const RockHit& h) {
    const V3 n = BroadNormal(cast, o, h, s->r);
    const float way = Len(Sub(h.p, s->p));
    // a long lift is a lever: the normal turns over as many metres of ground, or every bump would throw the ball about
    s->n = s->lift > 0.0f ? Norm(Lerp(s->n, n, way / (way + s->lift)), n) : n;
    s->p = h.p, s->head = ExtrudeStand(*s);
}

// The press at the hit `h`; appends the path's first point. radius = OpRadius, strength 0..1, dig = into the ground.
template <class Cast>
void ExtrudeBegin(ExtrudeState* s, const Cast& cast, V3 o, V3 d, const RockHit& h, float radius, float strength, bool dig, std::vector<Dab>* out) {
    const float k = std::min(1.0f, std::max(0.0f, strength));
    *s = ExtrudeState();
    s->on = true, s->side = dig ? -1.0f : 1.0f, s->r = radius, s->off = radius * (1.5f * k - 1.0f), s->rate = 1.44f * radius * k;
    s->farthest = 3.0f * Len(Sub(h.p, o)) + 6.0f * radius;
    s->ray_o = s->rest_o = o, s->ray_d = s->rest_d = d;
    ExtrudeOnGround(s, cast, o, h);
    s->laid = Add(s->head, {2.0f * radius, 0, 0});  // (nothing laid yet)
    ExtrudeLay(s, 0.0f, out);
    s->safe = *s;
}

// The cursor went from the state's last ray to (o, d): follow the surface it passed, in steps of at most half a radius. False = the surface ran away from
// the cursor (an edge, the sky, a face or a plain seen edge-on): the state then stands where that began.
template <class Cast>
bool ExtrudeFollow(ExtrudeState* s, const Cast& cast, V3 o, V3 d, std::vector<Dab>* out, int halved = 0) {
    RockHit h = cast(o, d);
    h.ok = h.ok && Len(Sub(h.p, o)) <= s->farthest;
    const float way = h.ok ? Len(Sub(h.p, s->p)) : 1e9f;
    if (way > 0.5f * s->r && halved < 12) {  // a slope closes, an edge stays open however fine the steps
        const V3 mo = Lerp(s->ray_o, o, 0.5f), md = Norm(Lerp(s->ray_d, d, 0.5f), d);
        return ExtrudeFollow(s, cast, mo, md, out, halved + 1) && ExtrudeFollow(s, cast, o, d, out, halved + 1);
    }
    const float depth = Len(Sub(s->p, s->ray_o));
    const float cursor = Len(Add(Mul(Sub(d, s->ray_d), depth), Sub(o, s->ray_o)));  // the cursor's own way at that distance
    const float ahead = std::max(0.0f, s->ahead + way - kExtrudeGraze * cursor);
    if (ahead > 1.5f * s->r) {
        static_cast<ExtrudeSpot&>(*s) = s->safe, s->held.clear();
        return false;
    }
    s->ahead = ahead, s->ray_o = o, s->ray_d = d;
    ExtrudeOnGround(s, cast, o, h);
    ExtrudeLay(s, 0.125f * s->r, &s->held);
    if (!(ahead > 0.0f)) ExtrudeKeep(s, out);
    return true;
}

// In the air: the ball goes to `to` while the aim goes to `a`. True = it came to the surface on the way and stands there (the rest of the aim's way is the
// ground's: ExtrudeFollow).
template <class Cast>
bool ExtrudeFly(ExtrudeState* s, const Cast& cast, V3 o, V3 a, V3 to, std::vector<Dab>* out) {
    const V3 step0 = Sub(to, s->head);
    const int n = std::min(64, std::max(1, static_cast<int>(std::ceil(Len(step0) / (0.5f * s->r)))));
    const V3 step = Mul(step0, 1.0f / static_cast<float>(n));
    // where it stands on a surface, from that surface (a cut goes on at its depth)
    const float height = s->side * (s->off + (s->side < 0.0f ? s->lift : 0.0f));
    for (int i = 1; i <= n; ++i) {
        const V3 was = s->head;
        s->head = Add(was, step);
        V3 foot = s->head;  // the point of the ball that would touch: it meets the surface where the ball would stand, however flat the surface is seen
        RockHit h = cast(o, Norm(Sub(foot, o)));
        if (h.ok) foot = Sub(s->head, Mul(h.n, height)), h = cast(o, Norm(Sub(foot, o)));
        const float room = h.ok ? Len(Sub(h.p, o)) - Len(Sub(foot, o)) : 1e9f;
        if (room > 0.01f) {
            s->clear = true;
            continue;
        }
        // the surface came up to it (seen flat it does so in long steps); one that is suddenly far in front is a ridge the ball went behind
        const bool meets = s->clear && room > -0.5f * kExtrudeGraze * s->r && Len(Sub(Add(h.p, Mul(h.n, height)), s->head)) < 4.0f * s->r;
        s->clear = false;
        if (meets) {
            s->skew = Add(s->skew, Sub(Norm(Sub(h.p, o)), Norm(Lerp(s->ray_d, a, static_cast<float>(i) / static_cast<float>(n)), a)));
            s->ray_o = o, s->ray_d = Norm(Sub(h.p, o)), s->ahead = 0.0f, s->air = false, s->depth.left = 0.0f;
            if (s->side > 0.0f) s->lift = 0.0f;
            ExtrudeOnGround(s, cast, o, h);
            ExtrudeLay(s, 0.125f * s->r, out);
            s->safe = *s;
            return true;
        }
        // behind something it does not go into the ground, where nobody would see what it does: it slides along it (its place on the ground does)
        const V3 at = Add(was, Mul(s->n, std::max(0.0f, 0.5f - height)));
        const auto into = [&](V3 by, V3* nrm) {
            const RockHit g = cast(at, Norm(by));
            *nrm = g.n;
            return g.ok && Len(Sub(g.p, at)) < Len(by) + 0.5f && Dot(by, g.n) < -1e-3f * Len(by);
        };
        V3 nrm, nrm2;
        if (Len(step) > 1e-4f && into(step, &nrm)) {
            const V3 slide = Sub(step, Mul(nrm, Dot(step, nrm)));
            s->head = Len(slide) > 1e-3f && !into(slide, &nrm2) ? Add(was, slide) : was;
        }
    }
    return false;
}

// One step to the cursor ray (o, d), `dt` s after the last one; `cast(o, d)` = the surface before the stroke. Appends the path's new points; `last` (the
// release) lays the head even when it moved less than the points' spacing.
template <class Cast>
void ExtrudeStep(ExtrudeState* s, const Cast& cast, V3 o, V3 d, float dt, bool last, std::vector<Dab>* out) {
    if (!s->on || !Finite(o) || !Finite(d)) return;
    const float depth = Len(Sub(s->head, s->ray_o));
    const float moved = Len(Add(Mul(Sub(d, s->rest_d), depth), Sub(o, s->rest_o)));
    const bool rests = moved <= std::max(0.03f * s->r, 0.002f * depth);  // (0.002: two pixels of a 1080p screen)
    if (!rests) s->rest_o = o, s->rest_d = d, s->rest = 0.0f;
    const auto aim = [&] { return Norm(Add(d, s->skew), d); };
    float away = s->depth.Take(dt);
    if (!s->air && s->side > 0.0f && (away < 0.0f || (!rests && s->lift >= s->r))) {
        ExtrudeKeep(s, out);
        s->air = true, s->clear = false, s->ray_o = o, s->ray_d = aim();
    }
    if (!s->air) {
        float on = -s->side * away;  // the wheel: deeper into the ground, or back until the ball barely touches the surface
        if (rests) {
            const float before = s->rest;
            s->rest += std::max(0.0f, dt);
            on += s->rate * std::max(0.0f, s->rest - std::max(before, kExtrudeHold));
        } else {
            s->air = !ExtrudeFollow(s, cast, o, aim(), out), s->clear = false;
        }
        if (!s->air && on != 0.0f) ExtrudeKeep(s, out), s->lift = std::max(-s->off - 0.97f * s->r, s->lift + on), s->head = ExtrudeStand(*s);
        away = 0.0f;
    }
    for (int i = 0; s->air && i < 2; ++i) {
        const V3 a = aim();
        V3 to = Add(s->head, Add(Mul(Sub(a, s->ray_d), Len(Sub(s->head, s->ray_o))), Sub(o, s->ray_o)));
        const float dist = Len(Sub(to, o)), least = std::min(dist, std::max(2.0f * s->r, 4.0f));  // (the wheel never brings it into the viewer's face)
        to = Add(o, Mul(Norm(Sub(to, o)), std::max(least, dist + away)));
        away = 0.0f;
        if (!ExtrudeFly(s, cast, o, a, to, out)) break;
        s->air = !ExtrudeFollow(s, cast, o, aim(), out), s->clear = false;
    }
    if (s->air || !rests) s->ray_o = o, s->ray_d = aim();
    if (last) ExtrudeKeep(s, out);
    if (s->held.empty()) ExtrudeLay(s, last ? 0.01f : 0.125f * s->r, out);
}

// --- brush wireframe ----------------------------------------------------------------------------------------------------

// Segments (world space) of the brush preview: a sphere = the ring in the tangent plane (first, drawn bold), two upright great circles
// and the normal tick; a capsule (tunnel) = rings at both ends, four side lines and the axis. `segs` per ring. Returns the bold count.
struct Seg {
    V3 a, b;
};
inline int SphereWire(V3 c, V3 n, float r, int segs, std::vector<Seg>* out) {
    V3 u, w;
    n = Norm(n);
    Basis(n, &u, &w);
    const V3 axes[3][2] = {{u, w}, {u, n}, {w, n}};
    int bold = 0;
    for (int ring = 0; ring < 3; ++ring) {
        for (int i = 0; i < segs; ++i) {
            const float a0 = 6.2831853f * static_cast<float>(i) / static_cast<float>(segs);
            const float a1 = 6.2831853f * static_cast<float>(i + 1) / static_cast<float>(segs);
            const V3 p0 = Add(c, Add(Mul(axes[ring][0], r * std::cos(a0)), Mul(axes[ring][1], r * std::sin(a0))));
            const V3 p1 = Add(c, Add(Mul(axes[ring][0], r * std::cos(a1)), Mul(axes[ring][1], r * std::sin(a1))));
            out->push_back({p0, p1});
        }
        if (ring == 0) bold = segs;
    }
    out->push_back({c, Add(c, Mul(n, r * 0.6f))});
    return bold;
}
inline int CapsuleWire(V3 a, V3 b, float r, int segs, std::vector<Seg>* out) {
    const V3 ax = Norm(Sub(b, a), {0, 0, 1});
    V3 u, w;
    Basis(ax, &u, &w);
    for (int end = 0; end < 2; ++end) {
        const V3 c = end ? b : a;
        for (int i = 0; i < segs; ++i) {
            const float a0 = 6.2831853f * static_cast<float>(i) / static_cast<float>(segs);
            const float a1 = 6.2831853f * static_cast<float>(i + 1) / static_cast<float>(segs);
            out->push_back({Add(c, Add(Mul(u, r * std::cos(a0)), Mul(w, r * std::sin(a0)))), Add(c, Add(Mul(u, r * std::cos(a1)), Mul(w, r * std::sin(a1))))});
        }
    }
    const V3 sides[4] = {u, w, Mul(u, -1), Mul(w, -1)};
    for (const V3& s : sides) out->push_back({Add(a, Mul(s, r)), Add(b, Mul(s, r))});
    out->push_back({a, b});
    return 2 * segs;
}

// --- stroke metadata ------------------------------------------------------------------------------------------------------

// The op-log record itself is the kernel's (`s3d_stroke_end`, io::stroke_json). The tool adds two keys the editor reads and the
// kernel ignores: "n" (the stroke number) and "bbox" [x0, z0, x1, z1] (the touched x/z area, world m). WithMeta puts them first.
inline std::string WithMeta(const std::string& kernel_line, uint64_t n, const float bbox[4]) {
    if (kernel_line.size() < 2 || kernel_line[0] != '{') return kernel_line;
    char b[160];
    snprintf(b, sizeof b, "{\"n\":%llu,\"bbox\":[%.2f,%.2f,%.2f,%.2f],", static_cast<unsigned long long>(n), bbox[0], bbox[1], bbox[2], bbox[3]);
    return b + kernel_line.substr(1);
}

// --- patches ------------------------------------------------------------------------------------------------------------

// The LOD 9 patches (512 m) a world box touches, inclusive index ranges, clamped to the world square (origin, size in metres).
// False when the box lies outside the square.
struct PatchRange {
    int x0 = 0, z0 = 0, x1 = -1, z1 = -1;
    int Count() const { return x1 < x0 || z1 < z0 ? 0 : (x1 - x0 + 1) * (z1 - z0 + 1); }
};
inline bool PatchesOfBox(float minx, float minz, float maxx, float maxz, float origin_x, float origin_z, int size, PatchRange* out) {
    const int n = size / 512;
    if (n <= 0 || !(maxx >= minx) || !(maxz >= minz)) return false;
    auto idx = [&](float w, float o) { return static_cast<int>(std::floor((w - o) / 512.0f)); };
    int x0 = idx(minx, origin_x), x1 = idx(maxx, origin_x), z0 = idx(minz, origin_z), z1 = idx(maxz, origin_z);
    if (x1 < 0 || z1 < 0 || x0 >= n || z0 >= n) return false;
    out->x0 = std::max(0, x0), out->z0 = std::max(0, z0), out->x1 = std::min(n - 1, x1), out->z1 = std::min(n - 1, z1);
    return true;
}
// The box a dab changes: the sphere (or capsule a -> b, or grab from a to b) grown by one voxel for the surface's band.
inline void DabBox(const Dab& d, Op op, float radius, float voxel, float mn[3], float mx[3]) {
    const bool seg = op == Op::kTunnel || op == Op::kFill || op == Op::kGrab;
    const V3 a = seg ? d.a : d.p, b = seg ? d.b : d.p;
    const float r = radius + 2.0f * voxel;
    mn[0] = std::min(a.x, b.x) - r, mn[1] = std::min(a.y, b.y) - r, mn[2] = std::min(a.z, b.z) - r;
    mx[0] = std::max(a.x, b.x) + r, mx[1] = std::max(a.y, b.y) + r, mx[2] = std::max(a.z, b.z) + r;
}

// The x/z box of what the kernel changed for a stroke = its record's "bbox". Only the kernel knows it: how far a stroke reaches past its radius (the blend at a
// root or a rim) is the tool's own.
struct BoxXZ {
    double x0 = 1e30, z0 = 1e30, x1 = -1e30, z1 = -1e30;
    // `b`: x0, y0, z0, x1, y1, z1 as s3d_stroke_dabs gives it (x0 > x1: nothing changed)
    void Add(const double b[6]) {
        if (b[0] > b[3]) return;
        x0 = std::min(x0, b[0]), z0 = std::min(z0, b[2]), x1 = std::max(x1, b[3]), z1 = std::max(z1, b[5]);
    }
    // false and `out` as it was while nothing changed
    bool Get(float out[4]) const {
        if (x0 > x1) return false;
        out[0] = static_cast<float>(x0), out[1] = static_cast<float>(z0), out[2] = static_cast<float>(x1), out[3] = static_cast<float>(z1);
        return true;
    }
};

// The x/z box of all dabs of a stroke, grown by the radius (the "bbox" of a stroke that changes no rock); false when there are none.
inline bool DabsBox(const std::vector<Dab>& dabs, Op op, float radius, float out[4]) {
    if (dabs.empty()) return false;
    for (size_t i = 0; i < dabs.size(); ++i) {
        float mn[3], mx[3];
        DabBox(dabs[i], op, radius, 0.0f, mn, mx);
        if (!i) out[0] = mn[0], out[1] = mn[2], out[2] = mx[0], out[3] = mx[2];
        out[0] = std::min(out[0], mn[0]), out[1] = std::min(out[1], mn[2]), out[2] = std::max(out[2], mx[0]), out[3] = std::max(out[3], mx[2]);
    }
    return true;
}

// --- tool column (screen layout) ------------------------------------------------------------------------------------------

// The sculpt column at the left edge of the screen in level design mode: the tool buttons (hotkeys 1..0, P), a gap, the falloff button.
// The sculpt toggle sits right of the level design icon bar (bar_x1 / bar_y0 / size from ld_draw's MakeBarLayout).
constexpr int kColButtons = kToolCount + 1;  // + falloff
constexpr int kBtnFalloff = kToolCount;
struct Column {
    float toggle[4];               // the sculpt on/off button next to the LD bar
    float btn[kColButtons][4];     // x0, y0, x1, y1
    float x0, y0, x1, y1;          // the column's background
    float hud_x, hud_y;            // where the HUD text starts (under the column)
    float size;
};
inline Column MakeColumn(float w, float h, float bar_x1, float bar_y0, float bar_size) {
    Column c{};
    const float s = std::max(24.0f, std::round(h * 0.032f));
    const float gap = std::round(s * 0.1f), pad = std::round(s * 0.2f);
    c.size = s;
    c.toggle[0] = bar_x1 + gap * 2, c.toggle[1] = bar_y0 + std::round((bar_size + 2 * pad - s) * 0.5f);
    c.toggle[2] = c.toggle[0] + s, c.toggle[3] = c.toggle[1] + s;
    const float x = std::round(w * 0.012f) + pad;
    float y = std::round(h * 0.36f);  // under the coords overlay (top-left, about 0.3-0.35 of the height)
    c.x0 = x - pad, c.y0 = y - pad;
    for (int i = 0; i < kColButtons; ++i) {
        if (i == kBtnFalloff) y += gap * 3;
        c.btn[i][0] = x, c.btn[i][1] = y, c.btn[i][2] = x + s, c.btn[i][3] = y + s;
        y += s + gap;
    }
    c.x1 = x + s + std::round(s * 0.55f) + pad, c.y1 = y - gap + pad;  // the hotkey digits stand inside, right of the buttons
    c.hud_x = c.x0, c.hud_y = c.y1 + gap * 2;
    return c;
}
// -1 = none; 0..kColButtons-1 = a column button; kColButtons = the toggle.
inline int ColumnHit(const Column& c, float x, float y, bool column_shown) {
    auto in = [&](const float r[4]) { return x >= r[0] && x <= r[2] && y >= r[1] && y <= r[3]; };
    if (in(c.toggle)) return kColButtons;
    if (!column_shown) return -1;
    for (int i = 0; i < kColButtons; ++i) {
        if (in(c.btn[i])) return i;
    }
    return -1;
}
inline bool ColumnContains(const Column& c, float x, float y) { return x >= c.x0 && x <= c.x1 && y >= c.y0 && y <= c.y1; }

// --- HUD ----------------------------------------------------------------------------------------------------------------

inline std::string KiloCount(double n) {
    char b[32];
    if (n >= 10000) {
        snprintf(b, sizeof b, "%.0fK", n / 1000.0);
    } else if (n >= 1000) {
        snprintf(b, sizeof b, "%.1fK", n / 1000.0);
    } else {
        snprintf(b, sizeof b, "%.0f", n);
    }
    return b;
}
// Budget share 0..1+ -> "18.2K / 65.5K TRIS (28 %)". cap <= 0 = unknown cap.
inline std::string BudgetText(double used, double cap, const char* what) {
    if (cap <= 0) return KiloCount(used) + " " + what;
    char pct[16];
    snprintf(pct, sizeof pct, "%.0f", 100.0 * used / cap);
    return KiloCount(used) + " / " + KiloCount(cap) + " " + what + " (" + pct + " %)";
}

}  // namespace jc3mod::s3d
