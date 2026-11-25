// Feature "coords": draw the player's world position on screen (docs/debug-overlay.md).
//
// Retail still has the engine's debug *primitive* renderer (CDebugRenderer at 0x142d39de8; road and
// AI debug code calls it), but not its text: Debug::Print jumps through function pointers
// (0x142e5ab40..50) that nothing sets. So we draw our own 5x7 pixel font from filled triangles,
// the same primitive jc3-console-thingy uses for its background on this exe.
//
// Drawing happens right before the frame's present: the one call to it in FUN_1400b89d0 (render
// thread, inside Graphics::AcquireThreadOwnership) is redirected to PresentHook. The harness's last commands are drawn
// smaller in the top-right corner (hidden with the overlay, or by `history off`). The player position
// comes from CCharacter::GetLocalPlayerCharacter and the character's m_WorldMatrixT1 (jc3vr's
// jc3gi bindings for this exe). Reads are wrapped in SEH because the render thread doesn't own them.
#include "features/coords.h"

#include <Windows.h>

#include <algorithm>
#include <atomic>
#include <cctype>
#include <cmath>
#include <cstdio>
#include <cstring>

#include "code_patch.h"
#include "config.h"
#include "features/camera.h"
#include "features/harness.h"
#include "features/ld_select.h"
#include "features/fpv_hud.h"
#include "features/place_tool.h"
#include "features/ui_hd.h"
#include "features/level_design.h"
#include "features/level_design_math.h"
#include "features/ld_hd.h"
#include "features/sculpt3d_tool.h"
#include "features/world_size.h"
#include "features/world_size_math.h"
#include "log.h"

namespace jc3mod::features::coords {
namespace {

// Retail addresses.
constexpr uintptr_t kCallPresent = 0x1400b8a22;          // in FUN_1400b89d0
constexpr uintptr_t kPresent = 0x14195a820;              // int64 (HDevice*)
constexpr uintptr_t kDebugRendererPtr = 0x142d39de8;     // CDebugRenderer*; +0x10 = primitive renderer
constexpr uintptr_t kGetLocalPlayerCharacter = 0x1407d5b00;
constexpr size_t kPrimitiveTriangleFilledSlot = 0x28;    // vtable offset (CDebugRenderer::DebugTriangleFilled forwards here)
constexpr size_t kCharacterWorldMatrixT1 = 0x2830;       // CMatrix4f, translation in elements 12..14
constexpr size_t kDeviceScreenWidth = 0x1a0;             // HDevice: int32 width, height (jc3-console-thingy)

constexpr uintptr_t kWaterBoxesBegin = 0x142ef53b0;      // std::vector<NWater::SWaterBox*> (begin, end)
constexpr uintptr_t kWaterBoxLock = 0x142ef5440;         // CRITICAL_SECTION* (NWater::WaterBoxAdd)
constexpr float kWaterBoxLogRadius = 3000.0f;

constexpr float kSeaLevel = 1024.0f;

struct V2 { float x, y; };
struct V4 { float x, y, z, w; };  // r, g, b, a

using PFN_Present = int64_t (*)(void*);
using PFN_GetLocalPlayerCharacter = void* (*)();
using PFN_TriangleFilled = void (*)(void*, const V2*, const V2*, const V2*, const V4*, const V4*, const V4*);

PFN_Present g_origPresent = nullptr;
std::atomic<bool> g_visible{true};
std::atomic<bool> g_logPosition{false};

// --- 5x7 font: one byte per row, bit 4 = leftmost column ---------------------------------------
struct Glyph {
    char c;
    uint8_t rows[7];
};
constexpr Glyph kFont[] = {
    {'0', {0x0E, 0x11, 0x13, 0x15, 0x19, 0x11, 0x0E}}, {'1', {0x04, 0x0C, 0x04, 0x04, 0x04, 0x04, 0x0E}},
    {'2', {0x0E, 0x11, 0x01, 0x02, 0x04, 0x08, 0x1F}}, {'3', {0x1F, 0x02, 0x04, 0x02, 0x01, 0x11, 0x0E}},
    {'4', {0x02, 0x06, 0x0A, 0x12, 0x1F, 0x02, 0x02}}, {'5', {0x1F, 0x10, 0x1E, 0x01, 0x01, 0x11, 0x0E}},
    {'6', {0x06, 0x08, 0x10, 0x1E, 0x11, 0x11, 0x0E}}, {'7', {0x1F, 0x01, 0x02, 0x04, 0x08, 0x08, 0x08}},
    {'8', {0x0E, 0x11, 0x11, 0x0E, 0x11, 0x11, 0x0E}}, {'9', {0x0E, 0x11, 0x11, 0x0F, 0x01, 0x02, 0x0C}},
    {'-', {0x00, 0x00, 0x00, 0x1F, 0x00, 0x00, 0x00}}, {'+', {0x00, 0x04, 0x04, 0x1F, 0x04, 0x04, 0x00}},
    {'.', {0x00, 0x00, 0x00, 0x00, 0x00, 0x0C, 0x0C}}, {'_', {0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x1F}},
    {':', {0x00, 0x0C, 0x0C, 0x00, 0x0C, 0x0C, 0x00}}, {'A', {0x0E, 0x11, 0x11, 0x1F, 0x11, 0x11, 0x11}},
    {'B', {0x1E, 0x11, 0x11, 0x1E, 0x11, 0x11, 0x1E}}, {'C', {0x0E, 0x11, 0x10, 0x10, 0x10, 0x11, 0x0E}},
    {'D', {0x1C, 0x12, 0x11, 0x11, 0x11, 0x12, 0x1C}}, {'E', {0x1F, 0x10, 0x10, 0x1E, 0x10, 0x10, 0x1F}},
    {'F', {0x1F, 0x10, 0x10, 0x1E, 0x10, 0x10, 0x10}}, {'G', {0x0E, 0x11, 0x10, 0x17, 0x11, 0x11, 0x0F}},
    {'H', {0x11, 0x11, 0x11, 0x1F, 0x11, 0x11, 0x11}}, {'I', {0x0E, 0x04, 0x04, 0x04, 0x04, 0x04, 0x0E}},
    {'J', {0x07, 0x02, 0x02, 0x02, 0x02, 0x12, 0x0C}}, {'K', {0x11, 0x12, 0x14, 0x18, 0x14, 0x12, 0x11}},
    {'L', {0x10, 0x10, 0x10, 0x10, 0x10, 0x10, 0x1F}}, {'M', {0x11, 0x1B, 0x15, 0x15, 0x11, 0x11, 0x11}},
    {'N', {0x11, 0x11, 0x19, 0x15, 0x13, 0x11, 0x11}}, {'O', {0x0E, 0x11, 0x11, 0x11, 0x11, 0x11, 0x0E}},
    {'P', {0x1E, 0x11, 0x11, 0x1E, 0x10, 0x10, 0x10}}, {'Q', {0x0E, 0x11, 0x11, 0x11, 0x15, 0x12, 0x0D}},
    {'R', {0x1E, 0x11, 0x11, 0x1E, 0x14, 0x12, 0x11}}, {'S', {0x0F, 0x10, 0x10, 0x0E, 0x01, 0x01, 0x1E}},
    {'T', {0x1F, 0x04, 0x04, 0x04, 0x04, 0x04, 0x04}}, {'U', {0x11, 0x11, 0x11, 0x11, 0x11, 0x11, 0x0E}},
    {'V', {0x11, 0x11, 0x11, 0x11, 0x11, 0x0A, 0x04}}, {'W', {0x11, 0x11, 0x11, 0x15, 0x15, 0x15, 0x0A}},
    {'X', {0x11, 0x11, 0x0A, 0x04, 0x0A, 0x11, 0x11}}, {'Y', {0x11, 0x11, 0x11, 0x0A, 0x04, 0x04, 0x04}},
    {'Z', {0x1F, 0x01, 0x02, 0x04, 0x08, 0x10, 0x1F}},
    // punctuation for the harness command history
    {'/', {0x01, 0x01, 0x02, 0x04, 0x08, 0x10, 0x10}}, {'\\', {0x10, 0x10, 0x08, 0x04, 0x02, 0x01, 0x01}},
    {',', {0x00, 0x00, 0x00, 0x00, 0x0C, 0x04, 0x08}}, {'=', {0x00, 0x00, 0x1F, 0x00, 0x1F, 0x00, 0x00}},
    {'(', {0x02, 0x04, 0x08, 0x08, 0x08, 0x04, 0x02}}, {')', {0x08, 0x04, 0x02, 0x02, 0x02, 0x04, 0x08}},
    {'[', {0x0E, 0x08, 0x08, 0x08, 0x08, 0x08, 0x0E}}, {']', {0x0E, 0x02, 0x02, 0x02, 0x02, 0x02, 0x0E}},
    {'#', {0x0A, 0x0A, 0x1F, 0x0A, 0x1F, 0x0A, 0x0A}}, {'\'', {0x04, 0x04, 0x08, 0x00, 0x00, 0x00, 0x00}},
    {'"', {0x0A, 0x0A, 0x00, 0x00, 0x00, 0x00, 0x00}}, {'%', {0x18, 0x19, 0x02, 0x04, 0x08, 0x13, 0x03}},
    {'?', {0x0E, 0x11, 0x01, 0x02, 0x04, 0x00, 0x04}}, {'!', {0x04, 0x04, 0x04, 0x04, 0x04, 0x00, 0x04}},
    {'<', {0x02, 0x04, 0x08, 0x10, 0x08, 0x04, 0x02}}, {'>', {0x08, 0x04, 0x02, 0x01, 0x02, 0x04, 0x08}},
    {'*', {0x00, 0x04, 0x15, 0x0E, 0x15, 0x04, 0x00}},
};

const Glyph* FindGlyph(char c) {
    if (c >= 'a' && c <= 'z') c = static_cast<char>(c - 'a' + 'A');
    for (const auto& g : kFont) {
        if (g.c == c) return &g;
    }
    return nullptr;  // space and unknown characters draw nothing
}

// --- drawing ---------------------------------------------------------------------------------
struct Painter {
    void* prim;
    PFN_TriangleFilled tri;
    float ux, uy;  // one font pixel in normalised screen units (0..1, y down)

    void Rect(float x0, float y0, float x1, float y1, const V4& c) const {
        const V2 tl{x0, y0}, bl{x0, y1}, tr{x1, y0}, br{x1, y1};
        tri(prim, &tl, &bl, &tr, &c, &c, &c);
        tri(prim, &tr, &bl, &br, &c, &c, &c);
    }

    // Text at (x, y), in font pixels from the top-left; each glyph row is drawn as horizontal runs.
    void Text(float x, float y, const char* s, const V4& c) const {
        for (; *s; ++s, x += 6 * ux) {
            const Glyph* g = FindGlyph(*s);
            if (!g) continue;
            for (int r = 0; r < 7; ++r) {
                for (int col = 0; col < 5;) {
                    if (!(g->rows[r] & (0x10 >> col))) {
                        ++col;
                        continue;
                    }
                    int end = col;
                    while (end < 5 && (g->rows[r] & (0x10 >> end))) ++end;
                    Rect(x + col * ux, y + r * uy, x + end * ux, y + (r + 1) * uy, c);
                    col = end;
                }
            }
        }
    }
};

struct Position {
    float x, y, z;
};

// SEH-only helpers: no C++ objects with destructors in these functions.
bool ReadPlayerPosition(Position* out) {
    __try {
        auto get = reinterpret_cast<PFN_GetLocalPlayerCharacter>(ExeAddress(kGetLocalPlayerCharacter));
        auto ch = static_cast<const uint8_t*>(get());
        if (!ch) return false;
        auto m = reinterpret_cast<const float*>(ch + kCharacterWorldMatrixT1);
        *out = {m[12], m[13], m[14]};
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
    return std::isfinite(out->x) && std::isfinite(out->y) && std::isfinite(out->z) && std::fabs(out->x) < 100000.0f &&
           std::fabs(out->z) < 100000.0f;
}

void ScreenSize(void* device, int* w, int* h) {
    *w = 1920;
    *h = 1080;
    __try {
        auto p = reinterpret_cast<const int32_t*>(static_cast<const uint8_t*>(device) + kDeviceScreenWidth);
        if (p[0] >= 320 && p[0] <= 16384 && p[1] >= 200 && p[1] <= 16384) {
            *w = p[0];
            *h = p[1];
        }
    } __except (EXCEPTION_EXECUTE_HANDLER) {
    }
}

bool DrawLines(const Painter& p, float x, float y, const char* line1, const char* line2) {
    __try {
        const float width = (static_cast<float>(std::max(strlen(line1), strlen(line2))) * 6 + 3) * p.ux;
        p.Rect(x, y, x + width, y + 21 * p.uy, V4{0.0f, 0.0f, 0.0f, 0.55f});
        p.Text(x + 2 * p.ux, y + 2 * p.uy, line1, V4{1.0f, 1.0f, 1.0f, 1.0f});
        p.Text(x + 2 * p.ux, y + 12 * p.uy, line2, V4{1.0f, 0.85f, 0.3f, 1.0f});
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
    return true;
}

// The harness's last commands, right-aligned in the top-right corner, oldest first; the newest one in yellow.
bool DrawHistory(const Painter& p, const char (*lines)[harness::kHistoryChars], int n) {
    __try {
        size_t longest = 0;
        for (int i = 0; i < n; ++i) longest = std::max(longest, strlen(lines[i]));
        const float right = 0.99f, top = 0.01f;
        p.Rect(right - (static_cast<float>(longest) * 6 + 3) * p.ux, top, right, top + (n * 9 + 3) * p.uy,
               V4{0.0f, 0.0f, 0.0f, 0.55f});
        for (int i = 0; i < n; ++i) {
            const float x = right - (static_cast<float>(strlen(lines[i])) * 6 + 1) * p.ux;
            p.Text(x, top + (2 + i * 9) * p.uy, lines[i],
                   i == n - 1 ? V4{1.0f, 0.85f, 0.3f, 1.0f} : V4{0.85f, 0.85f, 0.85f, 1.0f});
        }
    } __except (EXCEPTION_EXECUTE_HANDLER) {
        return false;
    }
    return true;
}

// Diagnostic: every water box (flat calm water volume; SWaterBox starts with an AABB min/max) near `pos`.
void LogWaterBoxesNear(const Position& pos) {
    auto lock = *reinterpret_cast<CRITICAL_SECTION**>(ExeAddress(kWaterBoxLock));
    if (!lock) return;
    EnterCriticalSection(lock);
    auto begin = *reinterpret_cast<float***>(ExeAddress(kWaterBoxesBegin));
    auto end = *reinterpret_cast<float***>(ExeAddress(kWaterBoxesBegin) + 8);
    int total = 0, nearby = 0;
    for (auto it = begin; it && it != end; ++it, ++total) {
        const float* b = *it;
        if (!b) continue;
        const float dx = std::max({b[0] - pos.x, 0.0f, pos.x - b[3]});
        const float dz = std::max({b[2] - pos.z, 0.0f, pos.z - b[5]});
        if (dx * dx + dz * dz > kWaterBoxLogRadius * kWaterBoxLogRadius) continue;
        ++nearby;
        LOG("coords: water box %p min (%.1f %.1f %.1f) max (%.1f %.1f %.1f)", static_cast<const void*>(b), b[0], b[1], b[2],
            b[3], b[4], b[5]);
    }
    LeaveCriticalSection(lock);
    LOG("coords: %d of %d water boxes within %.0f m", nearby, total, kWaterBoxLogRadius);
}

bool MakePainter(void* device, const Config::Coords& c, Painter* out, int* w, int* h) {
    auto renderer = *reinterpret_cast<uint8_t**>(ExeAddress(kDebugRendererPtr));
    void* prim = renderer ? *reinterpret_cast<void**>(renderer + 0x10) : nullptr;
    if (!prim) return false;
    auto vtable = *reinterpret_cast<uint8_t**>(prim);

    ScreenSize(device, w, h);
    const float px = std::max(1.0f, std::round(c.scale * static_cast<float>(*h) / 360.0f));  // device pixels per font pixel
    *out = Painter{prim, *reinterpret_cast<PFN_TriangleFilled*>(vtable + kPrimitiveTriangleFilledSlot),
                   px / static_cast<float>(*w), px / static_cast<float>(*h)};
    return true;
}

// fkeys' on-screen message (ShowMessage): one line, centred near the top, drawn even while the overlay is hidden.
char g_toast[96];
std::atomic<ULONGLONG> g_toastUntil{0};
SRWLOCK g_toastLock = SRWLOCK_INIT;

void DrawToast(void* device, const Config::Coords& c) {
    if (GetTickCount64() >= g_toastUntil.load(std::memory_order_relaxed)) return;
    char text[96];
    AcquireSRWLockShared(&g_toastLock);
    memcpy(text, g_toast, sizeof text);
    ReleaseSRWLockShared(&g_toastLock);
    Painter p;
    int w, h;
    if (!MakePainter(device, c, &p, &w, &h)) return;
    __try {
        const float width = (static_cast<float>(strlen(text)) * 6 + 3) * p.ux;
        const float x = 0.5f - width / 2, y = 0.06f;
        p.Rect(x, y, x + width, y + 11 * p.uy, V4{0.0f, 0.0f, 0.0f, 0.6f});
        p.Text(x + 2 * p.ux, y + 2 * p.uy, text, V4{1.0f, 0.85f, 0.3f, 1.0f});
    } __except (EXCEPTION_EXECUTE_HANDLER) {
    }
}

// LD-a `marker X Y Z [R]`: a red ring of radius R on the ground plane at the point, a centre cross and a pole, drawn in screen space
// (fallback A of docs/research/LD_level_design.md §8: 2-D triangles through the primitive renderer, always visible, no game
// objects). The point is projected with the camera that rendered the last frame; segments with an end behind the camera are skipped.
void DrawMarkerSegments(const Painter& p, int w, int h, const camera::RenderView& v, const float pos[3], float radius) {
    const float thick_px = std::max(2.0f, std::round(static_cast<float>(h) / 400.0f));
    const V4 red{1.0f, 0.12f, 0.12f, 0.95f};
    auto line = [&](const float a[3], const float b[3], float t_px) {
        float u0, v0, d0, u1, v1, d1;
        if (!ld::Project(v.xf, v.fov_rad, v.aspect, a, &u0, &v0, &d0) || !ld::Project(v.xf, v.fov_rad, v.aspect, b, &u1, &v1, &d1)) return;
        if (std::fabs(u0) > 4 || std::fabs(v0) > 4 || std::fabs(u1) > 4 || std::fabs(v1) > 4) return;
        const float dx = (u1 - u0) * static_cast<float>(w), dy = (v1 - v0) * static_cast<float>(h);  // pixels
        const float len = std::sqrt(dx * dx + dy * dy);
        if (len < 0.01f) return;
        const float nx = -dy / len * t_px * 0.5f / static_cast<float>(w), ny = dx / len * t_px * 0.5f / static_cast<float>(h);
        const V2 q0{u0 + nx, v0 + ny}, q1{u0 - nx, v0 - ny}, q2{u1 - nx, v1 - ny}, q3{u1 + nx, v1 + ny};
        p.tri(p.prim, &q0, &q1, &q2, &red, &red, &red);
        p.tri(p.prim, &q0, &q2, &q3, &red, &red, &red);
        p.tri(p.prim, &q0, &q2, &q1, &red, &red, &red);  // both windings: culling of the 2-D pass is not known
        p.tri(p.prim, &q0, &q3, &q2, &red, &red, &red);
    };
    constexpr int kSegments = 48;
    float prev[3], cur[3];
    for (int i = 0; i <= kSegments; ++i) {
        ld::RingPoint(pos, radius, i % kSegments, kSegments, cur);
        if (i) line(prev, cur, thick_px);
        memcpy(prev, cur, sizeof prev);
    }
    const float arm = std::max(0.3f, radius * 0.12f);
    const float cx0[3] = {pos[0] - arm, pos[1], pos[2]}, cx1[3] = {pos[0] + arm, pos[1], pos[2]};
    const float cz0[3] = {pos[0], pos[1], pos[2] - arm}, cz1[3] = {pos[0], pos[1], pos[2] + arm};
    const float top[3] = {pos[0], pos[1] + std::max(2.0f, radius), pos[2]};
    line(cx0, cx1, thick_px);
    line(cz0, cz1, thick_px);
    line(pos, top, thick_px);
}

void DrawMarker(void* device, const Config::Coords& c) {
    float pos[3], radius;
    if (!level_design::Marker(pos, &radius)) return;
    camera::RenderView v;
    if (!camera::LastRenderView(&v)) return;
    Painter p;
    int w, h;
    if (!MakePainter(device, c, &p, &w, &h)) return;
    __try {
        DrawMarkerSegments(p, w, h, v, pos, radius);
    } __except (EXCEPTION_EXECUTE_HANDLER) {
    }
}

// LD in-game gizmos + icon bar (ld_select::Draw): the gizmo module draws through a Canvas of two callbacks onto the Painter.
struct GizmoSink {
    const Painter* p;
    float w, h;
    mutable int tris = 0, texts = 0;
};
void CanvasTri(void* user, const float t[6], const float rgba[4]) {
    const auto* s = static_cast<const GizmoSink*>(user);
    ++s->tris;
    const V2 a{t[0] / s->w, t[1] / s->h}, b{t[2] / s->w, t[3] / s->h}, d{t[4] / s->w, t[5] / s->h};
    const V4 col{rgba[0], rgba[1], rgba[2], rgba[3]};
    s->p->tri(s->p->prim, &a, &b, &d, &col, &col, &col);
}
void CanvasText(void* user, float x, float y, const char* str, const float rgba[4]) {
    const auto* s = static_cast<const GizmoSink*>(user);
    ++s->texts;
    s->p->Text(x / s->w, y / s->h, str, V4{rgba[0], rgba[1], rgba[2], rgba[3]});
}
void DrawGizmosGuarded(const GizmoSink* sink, float font_px) {  // no C++ objects with destructors: SEH here
    __try {
        gizmo::Canvas canvas;
        canvas.user = const_cast<GizmoSink*>(sink);
        canvas.tri = CanvasTri;
        canvas.text = CanvasText;
        canvas.w = sink->w;
        canvas.h = sink->h;
        canvas.font_px = font_px;
        ld_select::Draw(canvas);
        sculpt3d_tool::Draw(canvas);  // S3D-G: sculpt toggle, tool column, brush, HUD
    } __except (EXCEPTION_EXECUTE_HANDLER) {
    }
}
void DrawGizmos(void* device, const Config::Coords& c) {
    if (!level_design::IsOn()) return;
    Painter p;
    int w, h;
    if (!MakePainter(device, c, &p, &w, &h)) return;
    GizmoSink sink{&p, static_cast<float>(w), static_cast<float>(h)};
    DrawGizmosGuarded(&sink, p.ux * static_cast<float>(w));
    ld_select::SetDrawStats(sink.tris, sink.texts);
}

// FPV drone HUD (fpv_hud::DrawOverlay): the renderer draws through a Canvas of two callbacks onto the Painter (text size per call).
struct FpvSink {
    const Painter* p;
    float w, h;
};
void FpvTri(void* user, const float t[6], const float rgba[4]) {
    const auto* s = static_cast<const FpvSink*>(user);
    const V2 a{t[0] / s->w, t[1] / s->h}, b{t[2] / s->w, t[3] / s->h}, d{t[4] / s->w, t[5] / s->h};
    const V4 col{rgba[0], rgba[1], rgba[2], rgba[3]};
    s->p->tri(s->p->prim, &a, &b, &d, &col, &col, &col);
}
void FpvText(void* user, float x, float y, const char* str, const float rgba[4], float px) {
    const auto* s = static_cast<const FpvSink*>(user);
    Painter q = *s->p;
    q.ux = px / s->w;
    q.uy = px / s->h;
    q.Text(x / s->w, y / s->h, str, V4{rgba[0], rgba[1], rgba[2], rgba[3]});
}
void DrawFpvGuarded(const FpvSink* sink) {  // no C++ objects with destructors: SEH here
    __try {
        ::jc3mod::fpv_hud::Canvas canvas;
        canvas.user = const_cast<FpvSink*>(sink);
        canvas.tri = FpvTri;
        canvas.text = FpvText;
        canvas.w = sink->w;
        canvas.h = sink->h;
        fpv_hud::DrawOverlay(canvas);
    } __except (EXCEPTION_EXECUTE_HANDLER) {
    }
}
void DrawFpvHud(void* device, const Config::Coords& c) {
    if (!config::Get().fpv_hud.hud) return;
    Painter p;
    int w, h;
    if (!MakePainter(device, c, &p, &w, &h)) return;
    FpvSink sink{&p, static_cast<float>(w), static_cast<float>(h)};
    DrawFpvGuarded(&sink);
}

// The coordinates box and the harness's command history on ui_hd (sharp text), when it is ready: two layers, repainted only when their text changes.
// While the object selector is open the coordinates box moves to the right of it, so nothing is drawn behind the panel.
struct HdOverlays {
    ui_hd::Layer *coords = nullptr, *history = nullptr;
    std::string l1, l2;
    std::vector<std::string> hist;
};
HdOverlays g_hdo;

void HideHdOverlays() {
    if (g_hdo.coords) g_hdo.coords->SetVisible(false), g_hdo.history->SetVisible(false);
}

void UpdateHdOverlays(const Config::Coords& c, int w, int h, const char* line1, const char* line2, const char (*hist)[harness::kHistoryChars], int n) {
    if (!g_hdo.coords) {
        g_hdo.coords = ui_hd::CreateLayer("coords");
        g_hdo.coords->SetZ(1);
        g_hdo.coords->SetPaint([](ui_hd::Canvas& cv) {
            const ui_hd::TextStyle mono{14, 600, false, true};
            const float width = static_cast<float>(std::max(g_hdo.l1.size(), g_hdo.l2.size())) * 8.6f + 20.0f;
            const ui_hd::Box all{0, 0, width, g_hdo.l2.empty() ? 30.0f : 50.0f};
            cv.Fill(all, ui_hd::Color{0, 0, 0, 0.58f}, 6);
            cv.Text(ui_hd::Box{10, 4, width - 12, 22}, g_hdo.l1, mono, ui_hd::tok::text);
            if (!g_hdo.l2.empty()) cv.Text(ui_hd::Box{10, 25, width - 12, 22}, g_hdo.l2, mono, ui_hd::tok::warn);
        });
        g_hdo.history = ui_hd::CreateLayer("history");
        g_hdo.history->SetZ(1);
        g_hdo.history->SetPaint([](ui_hd::Canvas& cv) {
            const ui_hd::TextStyle mono{12, 400, false, true};
            size_t longest = 0;
            for (const std::string& s : g_hdo.hist) longest = std::max(longest, s.size());
            const float width = static_cast<float>(longest) * 7.3f + 20.0f, height = static_cast<float>(g_hdo.hist.size()) * 17.0f + 10.0f;
            cv.Fill(ui_hd::Box{0, 0, width, height}, ui_hd::Color{0, 0, 0, 0.58f}, 6);
            for (size_t i = 0; i < g_hdo.hist.size(); ++i)
                cv.Text(ui_hd::Box{10, 5 + static_cast<float>(i) * 17.0f, width - 12, 17}, g_hdo.hist[i], mono, i + 1 == g_hdo.hist.size() ? ui_hd::tok::warn : ui_hd::tok::dim, ui_hd::Align::Right);
        });
    }
    const float s = ui_hd::Scale();
    // coordinates: the configured place, right of the selector panel when that is open
    const float clear = place_tool::PanelRightEdge();
    const float x = std::max(c.x * static_cast<float>(w), clear > 0 ? clear + 16.0f * s : 0.0f);
    const std::string a = line1, b = line2;
    if (a != g_hdo.l1 || b != g_hdo.l2) g_hdo.l1 = a, g_hdo.l2 = b, g_hdo.coords->Invalidate();
    const float cw = static_cast<float>(std::max(a.size(), b.size())) * 8.6f + 20.0f;
    g_hdo.coords->SetSize(cw, b.empty() ? 30.0f : 50.0f);
    g_hdo.coords->SetAnchor(ui_hd::Anchor::TopLeft, x, c.y * static_cast<float>(h));
    g_hdo.coords->SetVisible(true);
    // history: top right
    std::vector<std::string> hv;
    for (int i = 0; i < n; ++i) {
        std::string t = hist[i];
        for (char& ch : t) ch = static_cast<char>(tolower(static_cast<unsigned char>(ch)));  // the log keeps them upper case for the pixel font
        hv.push_back(t);
    }
    if (hv != g_hdo.hist) g_hdo.hist = hv, g_hdo.history->Invalidate();
    if (n > 0) {
        size_t longest = 0;
        for (const std::string& t : hv) longest = std::max(longest, t.size());
        g_hdo.history->SetSize(static_cast<float>(longest) * 7.3f + 20.0f, static_cast<float>(n) * 17.0f + 10.0f);
        g_hdo.history->SetAnchor(ui_hd::Anchor::TopRight, -10.0f * s, 10.0f * s);
    }
    g_hdo.history->SetVisible(n > 0);
}

void Draw(void* device, const Config::Coords& c) {
    Painter p;
    int w, h;
    if (!MakePainter(device, c, &p, &w, &h)) return;

    char line1[96], line2[96];
    Position pos;
    if (ReadPlayerPosition(&pos)) {
        snprintf(line1, sizeof line1, "X %.0f  Y %.0f  Z %.0f", pos.x, pos.y, pos.z);
        namespace wm = jc3mod::world_size_math;
        const world_size::Square sq = world_size::WorldSquare();
        snprintf(line2, sizeof line2, "SEA %+.0f  LOD9 %02d_%02d  LOD12 %02d_%02d", pos.y - kSeaLevel, wm::PatchIndex(pos.x, 9, sq.origin_x, sq.size),
                 wm::PatchIndex(pos.z, 9, sq.origin_z, sq.size), wm::PatchIndex(pos.x, 12, sq.origin_x, sq.size),
                 wm::PatchIndex(pos.z, 12, sq.origin_z, sq.size));
        if (g_logPosition.exchange(false)) {
            LOG("coords: X %.1f Y %.1f Z %.1f (%s)", pos.x, pos.y, pos.z, line2);
            LogWaterBoxesNear(pos);
        }
    } else {
        snprintf(line1, sizeof line1, "NO PLAYER");
        line2[0] = 0;
    }
    char history[harness::kHistory][harness::kHistoryChars];
    const int hn = harness::RecentCommands(history);
    if (ui_hd::Ready()) {
        UpdateHdOverlays(c, w, h, line1, line2, history, hn);
        return;
    }
    HideHdOverlays();
    static bool logged_failure = false;
    if (!DrawLines(p, c.x, c.y, line1, line2) && !logged_failure) {
        logged_failure = true;
        LOG("coords: drawing faulted (debug renderer not usable?)");
    }

    if (const int n = hn) {
        // smaller than the coordinates: 2 instead of 3 screen pixels per font pixel at 1080p
        const float hpx = std::max(1.0f, std::round(c.scale * static_cast<float>(h) / 540.0f));
        Painter hp = p;
        hp.ux = hpx / static_cast<float>(w);
        hp.uy = hpx / static_cast<float>(h);
        DrawHistory(hp, history, n);
    }
}

int64_t PresentHook(void* device) {
    harness::OnEnginePresent(device);  // installs the screenshot hook on the swap chain once
    const Config::Coords c = config::Get().coords;
    if (c.enabled && g_visible.load(std::memory_order_relaxed)) Draw(device, c);
    else HideHdOverlays();
    DrawToast(device, c);
    DrawMarker(device, c);  // LD-a marker, even with the overlay hidden
    DrawGizmos(device, c);  // LD in-game gizmos + icon bar
    ld_hd::AfterFrame();    // S3D-G: hide the ui_hd layers no tool showed this frame (LD off, sculpt off, a menu)
    DrawFpvHud(device, c);  // FPV drone HUD ([fpv] hud=1)
    ui_hd::OnPresent(device);  // S3D-P: the high-resolution layers (selector panel ...), after everything else
    return g_origPresent(device);
}

bool GameHasFocus() {
    DWORD pid = 0;
    GetWindowThreadProcessId(GetForegroundWindow(), &pid);
    return pid == GetCurrentProcessId();
}

DWORD WINAPI HotkeyThread(void*) {
    bool was_down = false;
    for (;;) {
        Sleep(30);
        const Config::Coords c = config::Get().coords;
        const bool down = c.enabled && GameHasFocus() && (GetAsyncKeyState(c.key) & 0x8000);
        if (down && !was_down) {
            const bool now = !g_visible.load();
            g_visible = now;
            g_logPosition = now;  // the next drawn frame writes the position to jc3mod.log
            LOG("coords: overlay %s", now ? "shown" : "hidden");
        }
        was_down = down;
    }
}

}  // namespace

bool PlayerPosition(float out[3]) {
    Position p;
    if (!ReadPlayerPosition(&p)) return false;
    out[0] = p.x;
    out[1] = p.y;
    out[2] = p.z;
    return true;
}

void SetVisible(bool visible) { g_visible = visible; }

void ShowMessage(const char* text, float seconds) {
    AcquireSRWLockExclusive(&g_toastLock);
    memset(g_toast, 0, sizeof g_toast);
    for (size_t i = 0; i + 1 < sizeof g_toast && text[i]; ++i) g_toast[i] = static_cast<char>(toupper(static_cast<unsigned char>(text[i])));
    ReleaseSRWLockExclusive(&g_toastLock);
    g_toastUntil = GetTickCount64() + static_cast<ULONGLONG>(seconds * 1000.0f);
}

void Install() {
    if (!RedirectCall(kCallPresent, kPresent, reinterpret_cast<void*>(&PresentHook),
                      reinterpret_cast<void**>(&g_origPresent))) {
        LOG("coords: not installed");
        return;
    }
    // Creating (not waiting on) a thread is fine under the loader lock.
    if (HANDLE t = CreateThread(nullptr, 0, HotkeyThread, nullptr, 0, nullptr)) CloseHandle(t);
    LOG("coords: installed");
}

}  // namespace jc3mod::features::coords
