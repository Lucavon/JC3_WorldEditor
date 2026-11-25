#pragma once
// In-game gizmo controller (docs/work-plans/ingame-gizmos.md §2.2-2.6): hover / press / drag / release state machine for the
// move / rotate / scale handles and the top icon bar. Game-independent (no engine calls): level_design.cpp feeds it input and the
// camera, the coords.cpp present hook calls Draw(), and the callbacks carry the effects out (live moves to the D1 `obj move`
// route, `xf` events to the editor).
//
// Threading: every method may be called from any thread (one recursive mutex); callbacks run on the caller's thread while the
// lock is held, so they must only queue work (they must not call back into the Gizmo from another thread).
//
// Typical wiring (gz-dll-select):
//   per frame (present hook):  g.SetView(view); g.Tick(now_ms); g.Draw(canvas);
//   selection changes:         g.SetSelection(items, n, primary, editable);  / g.ClearSelection();
//   mouse mode input:          if (g.OnMouseButton(0, down, x, y, now)) swallow the click (do NOT pick);
//                              g.OnMouseMove(x, y, now); g.OnKey(...) for Esc / 1 / 2 / 3 / Tab / Q.
#include <cstdint>
#include <functional>
#include <mutex>
#include <vector>

#include "features/gizmo_math.h"
#include "features/ld_draw.h"

namespace jc3mod::gizmo {

enum class Key { Escape, Num1, Num2, Num3, Tab, Q };
enum class Phase { Drag, End, Cancel };

// One `xf` event (§2.6): the transforms of all items. `has_scale` = a scale drag (items' scale changed too).
struct XfEvent {
    Phase phase;
    Mode mode;
    int count;
    const Item* items;  // valid during the callback only
    bool has_scale;
};

struct Callbacks {
    // `xf` events for the editor: phase Drag at <= 20 Hz while the mouse moves (plus one trailing one from Tick), End on release
    // after a real move, Cancel on Esc / right click (items = the start transforms).
    std::function<void(const XfEvent&)> on_xf;
    // The live effect: called for EVERY drag update (not throttled) with all items' current transforms, and once with the start
    // transforms on cancel (`final` = true on cancel and on release). Wire to the `obj move` route; it coalesces bursts per frame.
    std::function<void(const Item* items, int n, bool final)> on_apply;
    // Mode / space / snap changed through the icon bar or a key (the host mirrors it to the editor: {"ev":"gizmo",...}).
    std::function<void(Mode, Space, bool snap_on)> on_changed;
    // Optional: the user clicked the input-mode icon (host toggles fly / mouse mode).
    std::function<void()> on_input_toggle;
};

class Gizmo {
public:
    void SetCallbacks(Callbacks cb);

    // Camera of the last rendered frame + the screen size in pixels. Call every frame before Draw / input.
    void SetView(const View& v);

    // The selection (mirror of the editor's). `primary` picks the item whose orientation the local frame follows. editable=false:
    // no handles (grey / not editable). Ignored (returns false) while a drag is running; Cancel() first if the host must force it.
    bool SetSelection(const Item* items, int n, int primary, bool editable);
    void ClearSelection();
    bool HasSelection() const;
    void SetLabel(const char* text);   // shown right of the bar; "" = none
    void SetNotice(const char* text);  // shown under the bar; "" = none (the host clears it when its time is up)
    void SetInputMouse(bool mouse);    // the input mode indicator; handles are only interactive (hover / drag) in mouse mode

    void SetMode(Mode m);              // callers outside the icon bar / keys (editor `gizmo mode`) - does not fire on_changed
    void SetSpace(Space s);
    void SetSnap(const Snap& s);       // `gizmo snap MOVE ROT SCALE` (0 = off per axis)
    void SetSnapOn(bool on);
    // Per selection (reset to all allowed by SetSelection): a disallowed mode's icon is greyed with `reason` on hover, its handles are
    // neither drawn nor grabbable, and 1/2/3/Tab/the icon skip it. If it is the current mode the first allowed one takes over.
    void SetModeAllowed(Mode m, bool allowed, const char* reason);
    bool ModeAllowed(Mode m) const;
    Mode GetMode() const;
    Space GetSpace() const;
    bool SnapOn() const;
    Snap GetSnap() const;              // the stored steps (not zeroed by SnapOn(false))

    // Input (screen pixels from the top-left, y down). Return true when the gizmo / bar consumed the event.
    bool OnMouseMove(float x, float y, uint64_t now_ms);                    // true while hovering a handle / the bar, or dragging
    bool OnMouseButton(int button, bool down, float x, float y, uint64_t now_ms);  // 0 = left, 1 = right
    bool OnKey(Key k, uint64_t now_ms);                                     // Esc consumed only while dragging; 1/2/3/Tab/Q always
    void Tick(uint64_t now_ms);                                             // sends the trailing throttled `xf` drag event
    void Cancel();                                                          // abort a running drag (restores the start transforms)
    bool Dragging() const;
    // True when a click at (x, y) would hit the bar or a handle (the host must not pick there).
    bool WantsMouseAt(float x, float y) const;

    void Draw(Canvas& canvas);

private:
    void RefreshLayoutLocked();
    Frame FrameLocked() const;
    Frame DrawFrameLocked() const;
    Snap EffectiveSnapLocked() const;
    void FireChangedLocked();
    void FixModeLocked();
    bool ModeUsableLocked() const;
    void EmitXfLocked(Phase ph, const Item* items);
    void FinishLocked(bool commit);
    bool BarClickLocked(int button);

    mutable std::recursive_mutex m_;
    Callbacks cb_;
    View view_{};
    bool have_view_ = false;
    std::vector<Item> sel_, start_, cur_;
    int primary_ = 0;
    bool editable_ = false;
    bool allowed_[3] = {true, true, true};
    char reason_[3][64] = {{0}, {0}, {0}};
    char label_[64] = {0};
    char notice_[96] = {0};
    bool mouse_mode_ = false;
    Mode mode_ = Mode::Move;
    Space space_ = Space::World;
    Snap snap_{0.5f, 15.0f, 0.1f};
    bool snap_on_ = false;
    float mx_ = -1, my_ = -1;
    HandleId hover_;
    int bar_hover_ = kBtnNone;
    DragState drag_;
    bool moved_ = false;
    bool xf_pending_ = false;
    uint64_t last_xf_ms_ = 0;
    uint64_t last_now_ms_ = 0;
};

}  // namespace jc3mod::gizmo
