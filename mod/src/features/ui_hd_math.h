#pragma once
// ui_hd (S3D-P, docs/ui-hd.md): the game-independent part of the high-resolution in-game UI: colours (the editor's palette tokens), boxes and
// the small layout helpers, the UI scale, the hit map and the NDC rectangle of a layer's quad. Tested by mod/tests/ui_hd_test.cpp. No D3D here.
#include <algorithm>
#include <cmath>
#include <cstdint>
#include <string>
#include <vector>

namespace jc3mod::ui_hd {

struct Color {
    float r = 0, g = 0, b = 0, a = 1;
};
// 0xRRGGBB + alpha.
constexpr Color Rgb(uint32_t rgb, float a = 1.0f) {
    return Color{static_cast<float>((rgb >> 16) & 255) / 255.0f, static_cast<float>((rgb >> 8) & 255) / 255.0f, static_cast<float>(rgb & 255) / 255.0f, a};
}
constexpr Color WithAlpha(Color c, float a) { return Color{c.r, c.g, c.b, a}; }

// The editor's tokens (godot/editor/ui/theme/editor_theme.gd, docs/ui-guidelines.md): the game's panels look like the editor's.
namespace tok {
constexpr Color bg = Rgb(0x1e1f22), panel = Rgb(0x26282c), header = Rgb(0x2b2d31), border = Rgb(0x3a3d42), input = Rgb(0x1b1c1f), button = Rgb(0x34373c),
                hover = Rgb(0x3d4046), text = Rgb(0xd6d8db), dim = Rgb(0x9aa0a7), faint = Rgb(0x5d6168), accent = Rgb(0x4fa3ff), ok = Rgb(0x60d080),
                warn = Rgb(0xe8a050), error = Rgb(0xee6a5f), live = Rgb(0xb48cff);
}  // namespace tok

// A rectangle, top-left origin, y down. Logical pixels inside a layer, device pixels on the screen.
struct Box {
    float x = 0, y = 0, w = 0, h = 0;
    float x1() const { return x + w; }
    float y1() const { return y + h; }
    bool Contains(float px, float py) const { return px >= x && px < x + w && py >= y && py < y + h; }
    float cx() const { return x + w * 0.5f; }
    float cy() const { return y + h * 0.5f; }
};
inline Box Inset(const Box& b, float l, float t, float r, float bt) { return Box{b.x + l, b.y + t, std::max(0.0f, b.w - l - r), std::max(0.0f, b.h - t - bt)}; }
inline Box Inset(const Box& b, float pad) { return Inset(b, pad, pad, pad, pad); }
// Cut a strip off an edge of *b: the strip is returned, b shrinks (plus `gap` after the strip).
inline Box CutTop(Box* b, float h, float gap = 0) {
    const Box s{b->x, b->y, b->w, std::min(h, b->h)};
    b->y += s.h + gap, b->h = std::max(0.0f, b->h - s.h - gap);
    return s;
}
inline Box CutBottom(Box* b, float h, float gap = 0) {
    const float hh = std::min(h, b->h);
    const Box s{b->x, b->y + b->h - hh, b->w, hh};
    b->h = std::max(0.0f, b->h - hh - gap);
    return s;
}
inline Box CutLeft(Box* b, float w, float gap = 0) {
    const Box s{b->x, b->y, std::min(w, b->w), b->h};
    b->x += s.w + gap, b->w = std::max(0.0f, b->w - s.w - gap);
    return s;
}
inline Box CutRight(Box* b, float w, float gap = 0) {
    const float ww = std::min(w, b->w);
    const Box s{b->x + b->w - ww, b->y, ww, b->h};
    b->w = std::max(0.0f, b->w - ww - gap);
    return s;
}
// The i-th of n equal rows / columns of a box with `gap` between them.
inline Box Row(const Box& b, int i, int n, float gap = 0) {
    const float h = (b.h - gap * static_cast<float>(n - 1)) / static_cast<float>(std::max(1, n));
    return Box{b.x, b.y + (h + gap) * static_cast<float>(i), b.w, h};
}
inline Box Column(const Box& b, int i, int n, float gap = 0) {
    const float w = (b.w - gap * static_cast<float>(n - 1)) / static_cast<float>(std::max(1, n));
    return Box{b.x + (w + gap) * static_cast<float>(i), b.y, w, b.h};
}
// A box of size (w, h) centred in b / aligned to its bottom centre.
inline Box Centered(const Box& b, float w, float h) { return Box{b.x + (b.w - w) * 0.5f, b.y + (b.h - h) * 0.5f, w, h}; }

// Logical pixels are 1080p pixels: the scale is the window's height over 1080, times the user's `[ui_hd] scale`, kept in sane bounds.
inline float UiScale(float window_h, float user = 1.0f) {
    const float s = window_h / 1080.0f * (user > 0 ? user : 1.0f);
    return std::min(4.0f, std::max(0.5f, s));
}
// Device pixels of a layer's texture: the logical size times the scale, rounded up, at least 1 and capped (a texture is never bigger than the screen needs).
inline int TexSize(float logical, float scale, int cap = 8192) { return std::min(cap, std::max(1, static_cast<int>(std::ceil(logical * scale)))); }

// Where a layer sits: an anchor on the screen and an offset in device pixels (so it stays put when the window changes size).
enum class Anchor { TopLeft, TopCenter, TopRight, Left, Center, Right, BottomLeft, BottomCenter, BottomRight };
// The top-left device pixel of a w x h box anchored in a sw x sh screen, then moved by (dx, dy). Whole pixels (the texture is not resampled).
inline void Place(Anchor a, float sw, float sh, float w, float h, float dx, float dy, float* x, float* y) {
    const int ai = static_cast<int>(a);
    const int col = ai % 3, row = ai / 3;
    *x = std::floor((col == 0 ? 0.0f : (col == 1 ? (sw - w) * 0.5f : sw - w)) + dx + 0.5f);
    *y = std::floor((row == 0 ? 0.0f : (row == 1 ? (sh - h) * 0.5f : sh - h)) + dy + 0.5f);
}

// The rectangle a quad covers, in NDC (x right, y up) for a target of tw x th pixels: (x0, y0) top-left, (x1, y1) bottom-right.
inline void Ndc(float px, float py, float pw, float ph, float tw, float th, float out[4]) {
    out[0] = px / tw * 2.0f - 1.0f;
    out[1] = 1.0f - py / th * 2.0f;
    out[2] = (px + pw) / tw * 2.0f - 1.0f;
    out[3] = 1.0f - (py + ph) / th * 2.0f;
}

// Hit rectangles a paint callback registers (logical pixels); the last one added that contains the point wins (later = drawn on top).
class HitMap {
public:
    void Clear() { items_.clear(); }
    void Add(int id, const Box& b) { items_.push_back({id, b}); }
    int At(float x, float y) const {
        for (size_t i = items_.size(); i-- > 0;) {
            if (items_[i].box.Contains(x, y)) return items_[i].id;
        }
        return -1;
    }
    size_t Size() const { return items_.size(); }
    // The box registered for an id (the last one), false when none.
    bool Find(int id, Box* out) const {
        for (size_t i = items_.size(); i-- > 0;) {
            if (items_[i].id == id) {
                *out = items_[i].box;
                return true;
            }
        }
        return false;
    }

private:
    struct Item {
        int id;
        Box box;
    };
    std::vector<Item> items_;
};

// UTF-8 <-> UTF-16 without the OS (BMP and surrogate pairs; invalid bytes become U+FFFD). For the text of labels.
inline std::u16string Utf16(const std::string& s) {
    std::u16string o;
    for (size_t i = 0; i < s.size();) {
        const unsigned char c = static_cast<unsigned char>(s[i]);
        uint32_t cp = 0xFFFD;
        size_t n = 1;
        if (c < 0x80) {
            cp = c;
        } else if ((c >> 5) == 6 && i + 1 < s.size() && (s[i + 1] & 0xC0) == 0x80) {
            cp = static_cast<uint32_t>((c & 31) << 6 | (s[i + 1] & 63)), n = 2;
        } else if ((c >> 4) == 14 && i + 2 < s.size() && (s[i + 1] & 0xC0) == 0x80 && (s[i + 2] & 0xC0) == 0x80) {
            cp = static_cast<uint32_t>((c & 15) << 12 | (s[i + 1] & 63) << 6 | (s[i + 2] & 63)), n = 3;
        } else if ((c >> 3) == 30 && i + 3 < s.size() && (s[i + 1] & 0xC0) == 0x80 && (s[i + 2] & 0xC0) == 0x80 && (s[i + 3] & 0xC0) == 0x80) {
            cp = static_cast<uint32_t>((c & 7) << 18 | (s[i + 1] & 63) << 12 | (s[i + 2] & 63) << 6 | (s[i + 3] & 63)), n = 4;
        }
        if (cp >= 0x10000) {
            cp -= 0x10000;
            o.push_back(static_cast<char16_t>(0xD800 + (cp >> 10)));
            o.push_back(static_cast<char16_t>(0xDC00 + (cp & 0x3FF)));
        } else {
            o.push_back(static_cast<char16_t>(cp));
        }
        i += n;
    }
    return o;
}

}  // namespace jc3mod::ui_hd
