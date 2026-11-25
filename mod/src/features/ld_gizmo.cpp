#include "features/ld_gizmo.h"

#include <cmath>
#include <cstdio>
#include <cstring>

namespace jc3mod::gizmo {

namespace {
constexpr uint64_t kXfIntervalMs = 50;  // <= 20 Hz
}

void Gizmo::SetCallbacks(Callbacks cb) {
    std::lock_guard<std::recursive_mutex> l(m_);
    cb_ = std::move(cb);
}

void Gizmo::SetView(const View& v) {
    std::lock_guard<std::recursive_mutex> l(m_);
    view_ = v;
    have_view_ = true;
}

bool Gizmo::SetSelection(const Item* items, int n, int primary, bool editable) {
    std::lock_guard<std::recursive_mutex> l(m_);
    if (drag_.active) return false;
    sel_.assign(items, items + (items ? (n > 0 ? n : 0) : 0));
    for (int i = 0; i < 3; ++i) allowed_[i] = true, reason_[i][0] = 0;
    primary_ = (primary >= 0 && primary < static_cast<int>(sel_.size())) ? primary : 0;
    editable_ = editable && !sel_.empty();
    hover_ = HandleId{};
    return true;
}

void Gizmo::ClearSelection() {
    std::lock_guard<std::recursive_mutex> l(m_);
    if (drag_.active) FinishLocked(false);
    sel_.clear();
    editable_ = false;
    hover_ = HandleId{};
}

bool Gizmo::HasSelection() const {
    std::lock_guard<std::recursive_mutex> l(m_);
    return !sel_.empty();
}

void Gizmo::SetLabel(const char* text) {
    std::lock_guard<std::recursive_mutex> l(m_);
    snprintf(label_, sizeof label_, "%s", text ? text : "");
}

void Gizmo::SetNotice(const char* text) {
    std::lock_guard<std::recursive_mutex> l(m_);
    snprintf(notice_, sizeof notice_, "%s", text ? text : "");
}

void Gizmo::SetInputMouse(bool mouse) {
    std::lock_guard<std::recursive_mutex> l(m_);
    mouse_mode_ = mouse;
    if (!mouse) {
        if (drag_.active) FinishLocked(false);
        hover_ = HandleId{};
        bar_hover_ = kBtnNone;
    }
}

void Gizmo::SetMode(Mode m) {
    std::lock_guard<std::recursive_mutex> l(m_);
    if (drag_.active) return;
    mode_ = m;
}
void Gizmo::SetSpace(Space s) {
    std::lock_guard<std::recursive_mutex> l(m_);
    if (drag_.active) return;
    space_ = s;
}
void Gizmo::SetSnap(const Snap& s) {
    std::lock_guard<std::recursive_mutex> l(m_);
    snap_ = s;
}
void Gizmo::SetSnapOn(bool on) {
    std::lock_guard<std::recursive_mutex> l(m_);
    snap_on_ = on;
}
Mode Gizmo::GetMode() const { std::lock_guard<std::recursive_mutex> l(m_); return mode_; }
Space Gizmo::GetSpace() const { std::lock_guard<std::recursive_mutex> l(m_); return space_; }
bool Gizmo::SnapOn() const { std::lock_guard<std::recursive_mutex> l(m_); return snap_on_; }
Snap Gizmo::GetSnap() const { std::lock_guard<std::recursive_mutex> l(m_); return snap_; }
bool Gizmo::Dragging() const { std::lock_guard<std::recursive_mutex> l(m_); return drag_.active; }

void Gizmo::SetModeAllowed(Mode m, bool allowed, const char* reason) {
    std::lock_guard<std::recursive_mutex> l(m_);
    const int i = static_cast<int>(m);
    allowed_[i] = allowed;
    snprintf(reason_[i], sizeof reason_[i], "%s", allowed || !reason ? "" : reason);
    if (!allowed && static_cast<int>(mode_) == i && !drag_.active) FixModeLocked();
}
bool Gizmo::ModeAllowed(Mode m) const { std::lock_guard<std::recursive_mutex> l(m_); return allowed_[static_cast<int>(m)]; }

// Falls back to the first allowed mode when the current one is not allowed.
void Gizmo::FixModeLocked() {
    if (allowed_[static_cast<int>(mode_)]) return;
    for (int i = 0; i < 3; ++i) {
        if (allowed_[i]) {
            mode_ = static_cast<Mode>(i);
            FireChangedLocked();
            return;
        }
    }
}

bool Gizmo::ModeUsableLocked() const { return allowed_[static_cast<int>(mode_)]; }

Snap Gizmo::EffectiveSnapLocked() const { return snap_on_ ? snap_ : Snap{}; }

// The frame the handles follow; scale always works in the local frame (a world-axis scale would shear).
Frame Gizmo::FrameLocked() const {
    return ComputeFrame(sel_.data(), static_cast<int>(sel_.size()), primary_, mode_ == Mode::Scale ? Space::Local : space_);
}

// While dragging a move the handles ride along with the objects; rotate / scale keep the start frame.
Frame Gizmo::DrawFrameLocked() const {
    if (!drag_.active) return FrameLocked();
    Frame f = drag_.frame;
    if (drag_.mode == Mode::Move) {
        for (int i = 0; i < 3; ++i) f.pivot[i] += drag_.delta[i];
    }
    return f;
}

void Gizmo::FireChangedLocked() {
    if (cb_.on_changed) cb_.on_changed(mode_, space_, snap_on_);
}

void Gizmo::EmitXfLocked(Phase ph, const Item* items) {
    xf_pending_ = false;
    last_xf_ms_ = last_now_ms_;
    if (!cb_.on_xf) return;
    XfEvent e{ph, drag_.mode, static_cast<int>(start_.size()), items, drag_.mode == Mode::Scale};
    cb_.on_xf(e);
}

// commit = release (End), otherwise cancel (restore the start transforms).
void Gizmo::FinishLocked(bool commit) {
    if (!drag_.active) return;
    const int n = static_cast<int>(start_.size());
    if (commit && moved_) {
        sel_ = cur_;
        if (cb_.on_apply) cb_.on_apply(cur_.data(), n, true);
        EmitXfLocked(Phase::End, cur_.data());
    } else if (!commit) {
        if (moved_) {
            if (cb_.on_apply) cb_.on_apply(start_.data(), n, true);
            EmitXfLocked(Phase::Cancel, start_.data());
        }
        sel_ = start_;
    }
    drag_ = DragState{};
    moved_ = false;
    xf_pending_ = false;
}

void Gizmo::Cancel() {
    std::lock_guard<std::recursive_mutex> l(m_);
    FinishLocked(false);
}

bool Gizmo::BarClickLocked(int button) {
    switch (button) {
        case kBtnInput:
            if (cb_.on_input_toggle) cb_.on_input_toggle();
            return true;
        case kBtnMove:
        case kBtnRotate:
        case kBtnScale: {
            const int mi = button - kBtnMove;
            if (!allowed_[mi]) return true;  // greyed: the click is eaten
            mode_ = static_cast<Mode>(mi);
            break;
        }
        case kBtnSpace: space_ = space_ == Space::World ? Space::Local : Space::World; break;
        case kBtnSnap: snap_on_ = !snap_on_; break;
        default: return true;
    }
    FireChangedLocked();
    return true;
}

bool Gizmo::OnMouseMove(float x, float y, uint64_t now_ms) {
    std::lock_guard<std::recursive_mutex> l(m_);
    mx_ = x, my_ = y;
    last_now_ms_ = now_ms;
    if (!mouse_mode_ || !have_view_) return false;
    if (drag_.active) {
        if (UpdateDrag(&drag_, view_, x, y)) {
            const int n = static_cast<int>(start_.size());
            cur_.resize(start_.size());
            Apply(drag_, start_.data(), n, cur_.data());
            moved_ = true;
            if (cb_.on_apply) cb_.on_apply(cur_.data(), n, false);
            if (now_ms - last_xf_ms_ >= kXfIntervalMs) {
                EmitXfLocked(Phase::Drag, cur_.data());
            } else {
                xf_pending_ = true;
            }
        }
        return true;
    }
    const BarLayout bar = MakeBarLayout(view_.w, view_.h);
    bar_hover_ = BarHit(bar, x, y);
    hover_ = HandleId{};
    if (bar_hover_ == kBtnNone && !BarContains(bar, x, y) && editable_ && ModeUsableLocked()) {
        hover_ = HitTest(BuildLayout(mode_, FrameLocked(), view_), x, y);
    }
    return bar_hover_ != kBtnNone || BarContains(bar, x, y) || hover_.Valid();
}

bool Gizmo::OnMouseButton(int button, bool down, float x, float y, uint64_t now_ms) {
    std::lock_guard<std::recursive_mutex> l(m_);
    last_now_ms_ = now_ms;
    mx_ = x, my_ = y;
    if (!mouse_mode_ || !have_view_) return false;
    if (button == 1) return drag_.active && down ? (FinishLocked(false), true) : false;
    if (button != 0) return false;
    if (!down) {
        if (!drag_.active) return false;
        FinishLocked(true);
        return true;
    }
    if (drag_.active) FinishLocked(true);  // a stale drag (its release never came): end it here, then this press is a new click
    const BarLayout bar = MakeBarLayout(view_.w, view_.h);
    if (BarContains(bar, x, y)) {
        const int b = BarHit(bar, x, y);
        if (b != kBtnNone) BarClickLocked(b);
        return true;
    }
    if (!editable_ || !ModeUsableLocked()) return false;
    const Layout lay = BuildLayout(mode_, FrameLocked(), view_);
    const HandleId h = HitTest(lay, x, y);
    if (!h.Valid()) return false;
    if (!BeginDrag(&drag_, h, mode_, FrameLocked(), view_, x, y, EffectiveSnapLocked())) return true;  // degenerate: eat the click
    start_ = sel_;
    cur_ = sel_;
    moved_ = false;
    xf_pending_ = false;
    last_xf_ms_ = 0;
    hover_ = h;
    return true;
}

bool Gizmo::OnKey(Key k, uint64_t now_ms) {
    std::lock_guard<std::recursive_mutex> l(m_);
    last_now_ms_ = now_ms;
    if (k == Key::Escape) {
        if (!drag_.active) return false;
        FinishLocked(false);
        return true;
    }
    if (drag_.active) return true;  // mode keys are ignored mid-drag
    switch (k) {
        case Key::Num1:
        case Key::Num2:
        case Key::Num3: {
            const int mi = k == Key::Num1 ? 0 : (k == Key::Num2 ? 1 : 2);
            if (!allowed_[mi]) return true;
            mode_ = static_cast<Mode>(mi);
            break;
        }
        case Key::Tab: {
            int mi = static_cast<int>(mode_);
            for (int step = 0; step < 3; ++step) {
                mi = (mi + 1) % 3;
                if (allowed_[mi]) break;
            }
            if (!allowed_[mi]) return true;
            mode_ = static_cast<Mode>(mi);
            break;
        }
        case Key::Q: space_ = space_ == Space::World ? Space::Local : Space::World; break;
        default: return false;
    }
    FireChangedLocked();
    return true;
}

void Gizmo::Tick(uint64_t now_ms) {
    std::lock_guard<std::recursive_mutex> l(m_);
    last_now_ms_ = now_ms;
    if (drag_.active && xf_pending_ && now_ms - last_xf_ms_ >= kXfIntervalMs) EmitXfLocked(Phase::Drag, cur_.data());
}

bool Gizmo::WantsMouseAt(float x, float y) const {
    std::lock_guard<std::recursive_mutex> l(m_);
    if (!have_view_) return false;
    if (drag_.active) return true;
    const BarLayout bar = MakeBarLayout(view_.w, view_.h);
    if (BarContains(bar, x, y)) return true;
    return editable_ && ModeUsableLocked() && HitTest(BuildLayout(mode_, FrameLocked(), view_), x, y).Valid();
}

void Gizmo::Draw(Canvas& c) {
    std::lock_guard<std::recursive_mutex> l(m_);
    if (!have_view_) return;
    // live objects while dragging, else the mirrored selection
    BarState bs;
    bs.mouse_mode = mouse_mode_;
    bs.mode = mode_;
    bs.space = space_;
    bs.snap_on = snap_on_;
    bs.hover = mouse_mode_ ? bar_hover_ : kBtnNone;
    bs.label = label_;
    bs.notice = notice_;
    for (int i = 0; i < 3; ++i) bs.mode_allowed[i] = allowed_[i], bs.mode_reason[i] = reason_[i];
    DrawBar(c, bs);
    if (sel_.empty() || !editable_ || !ModeUsableLocked()) return;
    Frame f;
    if (drag_.active) {
        f = DrawFrameLocked();
    } else {
        f = FrameLocked();
        if (mouse_mode_ && mx_ >= 0) {
            const BarLayout bar = MakeBarLayout(view_.w, view_.h);
            hover_ = BarContains(bar, mx_, my_) ? HandleId{} : HitTest(BuildLayout(mode_, f, view_), mx_, my_);
        }
    }
    const Layout lay = BuildLayout(mode_, f, view_);
    char readout[64];
    Readout(drag_, readout, sizeof readout);
    DrawGizmo(c, lay, mouse_mode_ ? hover_ : HandleId{}, drag_.active ? drag_.handle : HandleId{}, readout);
}

}  // namespace jc3mod::gizmo
