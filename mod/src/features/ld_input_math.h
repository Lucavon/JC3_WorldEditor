#pragma once
// Level design input scheme (docs/work-plans/ingame-gizmos.md §2.3), game-independent so mod/tests/sel_test.cpp checks it: the
// Ctrl+Alt chord that toggles fly / mouse mode and the edge-triggered key actions. The caller reads the keys (GetAsyncKeyState) and
// the clock; nothing here touches Windows.
#include <cmath>
#include <cstdint>
#include <cstdlib>

namespace jc3mod::ld {

constexpr uint64_t kChordWindowMs = 300;

// Ctrl+Alt pressed together = toggle. "Together": the second key goes down within kChordWindowMs of the first (Ctrl held for
// seconds, then Alt, is not a chord). While a chord is held, Alt does not slow (Held()); the toggle happens on the frame the second
// key goes down.
class Chord {
public:
    // Feed the key states once per frame. True on the frame the chord completes (toggle now).
    bool Update(bool ctrl, bool alt, uint64_t now_ms) {
        if (ctrl && !ctrl_) ctrl_t_ = now_ms;
        if (alt && !alt_) alt_t_ = now_ms;
        const bool both = ctrl && alt;
        bool fired = false;
        if (both && !(ctrl_ && alt_)) {
            const uint64_t d = ctrl_t_ > alt_t_ ? ctrl_t_ - alt_t_ : alt_t_ - ctrl_t_;
            if (d <= kChordWindowMs) fired = held_ = true;
        }
        if (!both) held_ = false;
        ctrl_ = ctrl, alt_ = alt;
        return fired;
    }
    // True from the toggle until either key is released: the camera ignores Alt (slow).
    bool Held() const { return held_; }
    void Reset() { *this = Chord(); }

private:
    bool ctrl_ = false, alt_ = false, held_ = false;
    uint64_t ctrl_t_ = 0, alt_t_ = 0;
};

// Keys that trigger actions (state of the moment). Edge detection is Decode's job.
struct Keys {
    bool p = false, end = false, d = false, c = false, v = false;
    bool del = false, z = false, y = false, k1 = false, k2 = false, k3 = false, tab = false, q = false, esc = false;
    bool ctrl = false, shift = false, alt = false;
};

enum class Act { kNone, kDelete, kUndo, kRedo, kMove, kRotate, kScale, kCycle, kSpace, kEscape, kPhysics, kDrop, kDuplicate, kCopy, kPaste };

// The action of the first key that went down since `prev` (rising edge), or kNone. Fly mode: Del / End / P and the Ctrl shortcuts
// only. Mouse mode: also 1 / 2 / 3 / Tab / Q / Esc. Ctrl shortcuts: Ctrl+Z undo (Ctrl+Shift+Z redo), Ctrl+Y redo, Ctrl+D duplicate,
// Ctrl+C copy, Ctrl+V paste; Alt+Z does nothing. 1/2/3/Tab/Q need Ctrl and Alt up (Ctrl+1 is not a command).
inline Act Decode(const Keys& now, const Keys& prev, bool mouse_mode) {
    if (now.del && !prev.del) return Act::kDelete;
    if (now.ctrl && !now.alt) {
        if (now.z && !prev.z) return now.shift ? Act::kRedo : Act::kUndo;
        if (now.y && !prev.y) return Act::kRedo;
        if (now.d && !prev.d) return Act::kDuplicate;  // the editor's Ctrl+D (copy beside the original)
        if (now.c && !prev.c) return Act::kCopy;
        if (now.v && !prev.v) return Act::kPaste;  // at the point under the cursor (mouse mode) / the crosshair (fly mode)
    }
    if (now.end && !prev.end) return Act::kDrop;
    if (now.p && !prev.p && !now.ctrl && !now.alt) return Act::kPhysics;
    if (!mouse_mode) return Act::kNone;
    if (now.esc && !prev.esc) return Act::kEscape;
    if (now.ctrl || now.alt) return Act::kNone;
    if (now.k1 && !prev.k1) return Act::kMove;
    if (now.k2 && !prev.k2) return Act::kRotate;
    if (now.k3 && !prev.k3) return Act::kScale;
    if (now.tab && !prev.tab) return Act::kCycle;
    if (now.q && !prev.q) return Act::kSpace;
    return Act::kNone;
}

// The action keys come from the game window's key messages, not from a once-per-frame poll (role-play D2): a frame-time poll of "down
// now" misses a press and release that fall inside a parked frame (world_reload parks the game thread ~300 ms after each live edit),
// while messages wait in the window's queue and are read after the park. One down edge = one message, with the modifiers in step
// with it (GetKeyState in the message hook). Flying (WASD, Space, C, Shift, Alt) and the Ctrl+Alt chord stay polled: they are states.
constexpr int kVkTab = 0x09, kVkEscape = 0x1B, kVkEnd = 0x23, kVkDelete = 0x2E;
constexpr uint32_t kWmKeyDown = 0x0100, kWmSysKeyDown = 0x0104;
struct KeyEdge {
    int vk = 0;
    bool ctrl = false, shift = false, alt = false;
};

// A message that is a key's down edge: WM_KEYDOWN / WM_SYSKEYDOWN without the auto-repeat flag (lParam bit 30 = it was down already).
inline bool DownEdge(uint32_t message, uint64_t lparam) { return (message == kWmKeyDown || message == kWmSysKeyDown) && !(lparam & (1ull << 30)); }

// The Keys of one edge (that key down, the edge's modifiers), for Decode against nothing held: Decode stays the one rule.
inline Keys EdgeKeys(const KeyEdge& e) {
    Keys k;
    k.ctrl = e.ctrl, k.shift = e.shift, k.alt = e.alt;
    switch (e.vk) {
        case kVkDelete: k.del = true; break;
        case kVkEnd: k.end = true; break;
        case kVkEscape: k.esc = true; break;
        case kVkTab: k.tab = true; break;
        case 'Z': k.z = true; break;
        case 'Y': k.y = true; break;
        case 'D': k.d = true; break;
        case 'C': k.c = true; break;
        case 'V': k.v = true; break;
        case 'P': k.p = true; break;
        case 'Q': k.q = true; break;
        case '1': k.k1 = true; break;
        case '2': k.k2 = true; break;
        case '3': k.k3 = true; break;
        default: break;
    }
    return k;
}
inline Act DecodeEdge(const KeyEdge& e, bool mouse_mode) { return Decode(EdgeKeys(e), Keys{}, mouse_mode); }

// The edges the message hook queued since the frame loop last took them. Bounded (kMax; later ones are dropped, never older ones).
class EdgeQueue {
public:
    static constexpr int kMax = 16;
    void Push(const KeyEdge& e) {
        if (n_ < kMax) q_[n_++] = e;
    }
    // Moves the queued edges into out (count returned) and empties the queue.
    int Take(KeyEdge out[kMax]) {
        const int n = n_;
        for (int i = 0; i < n; ++i) out[i] = q_[i];
        n_ = 0;
        return n;
    }

private:
    KeyEdge q_[kMax];
    int n_ = 0;
};

// The edges one rendered frame acts on (rl-review2 #6). The frame loop takes the whole queue on EVERY rendered frame, also one in which
// the fly camera does not run (a `cam` override or the FPV matrix provider has the camera; not flying): such a frame acts on none, so
// a key pressed then does not act later, on the first fly frame. A parked frame is still one frame: its edges act after the park.
inline int FrameEdges(EdgeQueue& q, bool flying, KeyEdge out[EdgeQueue::kMax]) {
    const int n = q.Take(out);
    return flying ? n : 0;
}

// Arrow-key nudge (ingame-gizmos.md §8.1). n = {plain, Shift, Ctrl, Ctrl+Shift} steps in metres.
inline float NudgeStep(const float n[4], bool ctrl, bool shift) { return ctrl && shift ? n[3] : (shift ? n[1] : (ctrl ? n[2] : n[0])); }

// arrow: 0 Up, 1 Down, 2 Left, 3 Right. Up / Down go along the world axis closest to the camera's forward, Left / Right along the other
// one; each sign follows the camera (forward / right). Alt: Up / Down move along Y instead. yaw in degrees (0 = north = -Z, 90 = east = +X).
inline void NudgeDelta(int arrow, float yaw_deg, float step, bool alt, float d[3]) {
    const float y = yaw_deg * 0.017453292519943295f;
    const float fx = std::sin(y), fz = -std::cos(y), rx = std::cos(y), rz = std::sin(y);  // horizontal forward / right
    const bool fwd_is_x = std::fabs(fx) >= std::fabs(fz);
    d[0] = d[1] = d[2] = 0;
    const float s = (arrow == 0 || arrow == 3) ? 1.0f : -1.0f;  // Up / Right positive
    if (arrow <= 1) {
        if (alt) d[1] = s * step;
        else if (fwd_is_x) d[0] = (fx >= 0 ? s : -s) * step;
        else d[2] = (fz >= 0 ? s : -s) * step;
    } else if (fwd_is_x) {
        d[2] = (rz >= 0 ? s : -s) * step;
    } else {
        d[0] = (rx >= 0 ? s : -s) * step;
    }
}

// Cursor in client pixels -> (u, v) 0..1 from the top-left. False when outside the client area or the size is empty.
inline bool CursorUV(int x, int y, int w, int h, float* u, float* v) {
    if (w <= 0 || h <= 0 || x < 0 || y < 0 || x >= w || y >= h) return false;
    *u = (static_cast<float>(x) + 0.5f) / static_cast<float>(w);
    *v = (static_cast<float>(y) + 0.5f) / static_cast<float>(h);
    return true;
}

}  // namespace jc3mod::ld
