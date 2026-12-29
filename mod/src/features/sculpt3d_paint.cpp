// The Paint tool of the in-game sculpt mode: sculpt3d_paint.h says what it does; the maths and texts are in sculpt3d_paint_math.h.
#include "features/sculpt3d_paint.h"

#include <Windows.h>

#include <atomic>
#include <mutex>

#include "features/editor_link_server.h"
#include "log.h"

namespace jc3mod::features::sculpt3d_paint {
namespace {
using s3d::V3;

struct Fresh {  // a stroke whose ground is not on screen yet
    int n = 0;
    Dots dots;
};

std::mutex g_m;  // everything below
bool g_linked = false;
std::vector<s3d::PaintRow> g_rows;
std::string g_active;  // the row painted now (its id)
s3d::PaintBlocked g_blocked;
std::vector<Fresh> g_fresh;
int g_refused = 0;  // the stroke the editor refused last

std::atomic<bool> g_drawing{false};

struct Stroke {  // worker only
    bool on = false, sent = false;
    int n = 0;
    Tick set;  // the brush it started with
    s3d::StrokeSampler sampler;
    std::set<s3d::DotCell> cells;
    double t0 = 0;
};
Stroke g_st;
int g_n = 0;  // strokes begun

struct Told {  // the hover the editor knows (worker only)
    bool have = false;
    s3d::PaintPoint at;
    double when = 0;
} g_told;

std::string Err(const std::string& m) { return "{\"ok\":false,\"error\":" + s3d::Q(m) + "}"; }

s3d::PaintPoint Measure(V3 p, V3 n, const Cast& cast) {
    return {p, s3d::Norm(n).y, cast({p.x, p.y + s3d::kRoofGap, p.z}, {0, 1, 0}).ok};
}

// The painted cells of these points as dots on the ground (or on the points' plane where the kernel has no rock).
void AddDots(const std::vector<s3d::Dab>& dabs, const Cast& cast) {
    std::vector<V3> at;
    const float r = g_st.set.radius, s = s3d::DotStep(r);
    for (const auto& d : dabs) {
        for (const auto& c : s3d::FreshCells(d.p, r, &g_st.cells)) {
            V3 q = s3d::OnGroundPlane(d.p, s3d::Norm(d.n), static_cast<float>(c.first) * s - d.p.x, static_cast<float>(c.second) * s - d.p.z);
            const float over = std::max(q.y, d.p.y) + std::min(r, 8.0f);
            if (const auto h = cast({q.x, over, q.z}, {0, -1, 0}); h.ok) q.y = h.p.y;
            at.push_back(q);
        }
    }
    std::lock_guard<std::mutex> l(g_m);
    if (g_fresh.empty() || g_fresh.back().n != g_st.n) return;  // (refused)
    auto& to = g_fresh.back().dots.at;
    to.insert(to.end(), at.begin(), at.end());
    size_t all = 0;
    for (const auto& f : g_fresh) all += f.dots.at.size();
    while (all > s3d::kPaintDotsMax) {  // the oldest go
        auto& v = g_fresh.front().dots.at;
        const size_t cut = std::min(v.size(), all - s3d::kPaintDotsMax);
        v.erase(v.begin(), v.begin() + static_cast<std::ptrdiff_t>(cut));
        all -= cut;
        if (!v.empty() || g_fresh.size() == 1) break;
        g_fresh.erase(g_fresh.begin());
    }
}

void Begin(const Tick& t) {
    g_st = Stroke();
    g_st.on = true, g_st.n = ++g_n, g_st.set = t, g_st.t0 = t.now;
    g_st.sampler.Begin(t.p, t.n, 0.0f);
    g_told.have = false;
    Fresh f;
    f.n = g_st.n;
    std::lock_guard<std::mutex> l(g_m);
    const int row = s3d::PaintRowOf(g_rows, g_active);
    for (int i = 0; i < 3; ++i) f.dots.rgb[i] = t.erase || row < 0 ? 0.92f : g_rows[static_cast<size_t>(row)].rgb[i];
    g_fresh.push_back(f);
    g_drawing = true;
    LOG("sculpt3d_paint: stroke %d %s '%s' at (%.1f %.1f %.1f) r %.1f s %.2f", g_st.n, t.erase ? "erases" : "paints", g_active.c_str(), t.p.x, t.p.y, t.p.z,
        t.radius, t.strength);
}

void Send(const char* phase, const std::vector<s3d::PaintPoint>& pts) {
    char b[200];
    if (g_st.sent) {
        snprintf(b, sizeof b, "\"n\":%d,\"pts\":", g_st.n);
    } else {
        const auto& s = g_st.set;
        snprintf(b, sizeof b, "\"n\":%d,\"erase\":%s,\"radius\":%.3f,\"strength\":%.3f,\"falloff\":\"%s\",\"pts\":", g_st.n, s.erase ? "true" : "false", s.radius,
                 s.strength, s3d::FalloffName(s.falloff));
    }
    editor_link::PushEvent(s3d::PaintEvent(phase, b + s3d::PaintPoints(pts)));
    g_st.sent = true;
}

void Step(const Tick& t, const Cast& cast) {
    std::vector<s3d::Dab> dabs;
    if (t.valid) g_st.sampler.Feed(t.p, t.n, static_cast<float>(t.now - g_st.t0), g_st.set.radius, s3d::SamplerConfig(), &dabs);
    bool refused;
    {
        std::lock_guard<std::mutex> l(g_m);
        refused = g_refused == g_st.n;
    }
    if (!refused && !dabs.empty()) {
        std::vector<s3d::PaintPoint> pts;
        for (const auto& d : dabs) pts.push_back(Measure(d.p, d.n, cast));
        Send(g_st.sent ? "dabs" : "begin", pts);
        AddDots(dabs, cast);
    }
    if (t.lmb) return;
    if (!refused && g_st.sent) Send("end", {});
    g_st.on = false, g_drawing = false;
}

// Between strokes the editor says whether the layer grows under the brush: it hears where that is, at most ten times a second and only when it moved.
void Hover(const Tick& t, const Cast& cast) {
    if (!t.valid || t.now - g_told.when < 0.1) return;
    const float moved = s3d::Len(s3d::Sub(t.p, g_told.at.p));
    if (g_told.have && moved < std::max(0.5f, 0.05f * t.radius) && std::abs(s3d::Norm(t.n).y - g_told.at.ny) < 0.03f) return;
    g_told = {true, Measure(t.p, t.n, cast), t.now};
    const std::string at = s3d::PaintPoints({g_told.at});
    editor_link::PushEvent(s3d::PaintEvent("hover", "\"at\":" + at.substr(1, at.size() - 2)));
}

void PushPick(const std::string& id) { editor_link::PushEvent(s3d::PaintEvent("pick", "\"layer\":" + s3d::Q(id))); }

// The rest of the words from `i`, joined again.
std::string Rest(const std::vector<std::string>& a, size_t i) {
    std::string o;
    for (; i < a.size(); ++i) o += (o.empty() ? "" : " ") + a[i];
    return o;
}

}  // namespace

bool Drawing() { return g_drawing; }

std::string OnTick(const Tick& t, const Cast& cast) {
    if (!g_st.on && t.pressed) {
        bool linked;
        {
            std::lock_guard<std::mutex> l(g_m);
            linked = g_linked;
        }
        if (!linked) return "PAINT NEEDS THE EDITOR: OPEN YOUR PROJECT IN IT (THE PAINT LAYERS ARE THE PROJECT'S)";
        if (!t.valid) return "NOTHING UNDER THE CURSOR";
        Begin(t);
    }
    if (g_st.on) Step(t, cast);
    else Hover(t, cast);
    return "";
}

void EndNow() {
    if (!g_st.on) return;
    if (g_st.sent) Send("end", {});
    g_st.on = false, g_drawing = false;
}

bool OnKey(int vk, bool shift, const V3* at, std::string* note) {
    std::string id;
    if (vk == 'Q') {  // (not Tab: the game opens its map with it, and Shift+Tab is Steam's overlay, which keeps every key and the mouse from the game)
        std::lock_guard<std::mutex> l(g_m);
        const int row = s3d::NextPaintRow(static_cast<int>(g_rows.size()), s3d::PaintRowOf(g_rows, g_active), shift);
        if (row < 0) return true;
        const auto& r = g_rows[static_cast<size_t>(row)];
        id = g_active = r.id;
        *note = (r.New() ? "NEW LAYER: " : "PAINT LAYER: ") + r.name;
    } else if (vk == 'I') {
        if (at) editor_link::PushEvent(s3d::PaintEvent("pick_at", "\"at\":" + [&] {
            char b[80];
            snprintf(b, sizeof b, "[%.2f,%.2f,%.2f]", at->x, at->y, at->z);
            return std::string(b);
        }()));
        else *note = "NOTHING UNDER THE CURSOR";
        return true;
    } else if (vk == 'L') {
        std::lock_guard<std::mutex> l(g_m);
        if (g_blocked.label.empty()) *note = g_blocked.text.empty() ? "NO LIMIT IS IN THE WAY HERE" : "THAT IS NO LIMIT OF THE LAYER: L CANNOT LIFT IT";
        else editor_link::PushEvent(s3d::PaintEvent("allow", ""));
        return true;
    } else {
        return false;
    }
    PushPick(id);
    return true;
}

void Pick(int row) {
    std::string id;
    {
        std::lock_guard<std::mutex> l(g_m);
        if (row < 0 || row >= static_cast<int>(g_rows.size())) return;
        id = g_active = g_rows[static_cast<size_t>(row)].id;
    }
    PushPick(id);
}

void OnOwnerLost() {
    std::lock_guard<std::mutex> l(g_m);
    g_linked = false;
    g_rows.clear(), g_fresh.clear(), g_active.clear();
    g_blocked = {};
}

View Look(bool with_dots) {
    std::lock_guard<std::mutex> l(g_m);
    View v;
    v.linked = g_linked, v.rows = g_rows, v.active = s3d::PaintRowOf(g_rows, g_active), v.blocked = g_blocked;
    if (with_dots) {
        for (const auto& f : g_fresh) v.dots.push_back(f.dots);
    }
    return v;
}

std::string StateJson() {
    const View v = Look(true);
    size_t dots = 0;
    for (const auto& d : v.dots) dots += d.at.size();
    std::string rows;
    for (const auto& r : v.rows) rows += (rows.empty() ? "" : ",") + s3d::Q(r.id);
    const std::string active = v.active >= 0 ? v.rows[static_cast<size_t>(v.active)].id : "";
    return "{\"linked\":" + std::string(v.linked ? "true" : "false") + ",\"drawing\":" + (g_drawing ? "true" : "false") + ",\"active\":" + s3d::Q(active) + ",\"rows\":[" + rows +
           "],\"blocked\":" + s3d::Q(v.blocked.text) + ",\"allow\":" + s3d::Q(v.blocked.label) + ",\"fresh\":" +
           std::to_string(v.dots.size()) + ",\"dots\":" + std::to_string(dots) + "}";
}

std::string Handle(const std::vector<std::string>& a, std::string* say, std::string* warn) {
    const std::string v = a.size() > 2 ? a[2] : "";
    std::lock_guard<std::mutex> l(g_m);
    if (v == "layers" && a.size() >= 4) {
        std::vector<s3d::PaintRow> rows;
        for (size_t i = 4; i < a.size(); ++i) {
            s3d::PaintRow r;
            if (!s3d::ParsePaintRow(a[i], &r)) return Err("not ID|NAME|RRGGBB: word " + std::to_string(i));
            rows.push_back(r);
        }
        g_rows = std::move(rows), g_active = a[3] == "-" ? "" : place::Dec(a[3]), g_linked = true;
        return "{\"ok\":true,\"rows\":" + std::to_string(g_rows.size()) + "}";
    }
    if (v == "blocked" && a.size() >= 4) {
        g_blocked = {};
        if (a[3] == "-") return "{\"ok\":true}";
        if (a.size() != 6) return Err("usage: s3d paint blocked KIND LABEL TEXT | s3d paint blocked -");
        g_blocked = {a[3], a[4] == "-" ? "" : place::Dec(a[4]), place::Dec(a[5])};
        return "{\"ok\":true}";
    }
    if ((v == "refused" && a.size() >= 5) || (v == "shown" && a.size() == 4)) {
        const int n = atoi(a[3].c_str());
        const bool refused = v == "refused";
        for (size_t i = g_fresh.size(); i-- > 0;) {
            const bool drawn = g_drawing && i + 1 == g_fresh.size();
            if (refused ? g_fresh[i].n == n : (g_fresh[i].n <= n && !drawn)) g_fresh.erase(g_fresh.begin() + static_cast<std::ptrdiff_t>(i));
        }
        if (refused) g_refused = n, *warn = Rest(a, 4);
        return "{\"ok\":true}";
    }
    if (v == "say" && a.size() >= 4) {
        *say = Rest(a, 3);
        return "{\"ok\":true}";
    }
    return Err("usage: s3d paint layers ACTIVE ROW ... | blocked KIND LABEL TEXT | blocked - | refused N TEXT | shown N | say TEXT | other RADIUS STRENGTH FALLOFF");
}

}  // namespace jc3mod::features::sculpt3d_paint
