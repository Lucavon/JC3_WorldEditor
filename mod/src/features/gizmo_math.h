#pragma once
// In-game gizmos (docs/work-plans/ingame-gizmos.md §2.4-2.6): the game-independent maths. No engine calls, no globals;
// mod/tests/gizmo_test.cpp checks everything here offline.
//
// Conventions (as pick_math.h / level_design_math.h): matrices are 16 floats, row-major with row vectors (rows = right, up, Z,
// translation); the camera looks along -Z (row 2 negated). Screen positions are in PIXELS from the top-left, y down.
//
// Flow: ComputeFrame(items) -> BuildLayout(mode, frame, view) -> HitTest(layout, mouse) -> BeginDrag -> UpdateDrag (every mouse
// move, with the current view) -> Apply(drag, start items) gives the new transforms of ALL items around the frame pivot.
#include <cstdint>

namespace jc3mod::gizmo {

enum class Mode { Move, Rotate, Scale };
enum class Space { World, Local };

struct View {
    float xf[16];      // camera world matrix
    float fov_v;       // vertical field of view, radians
    float aspect;      // width / height
    float w, h;        // screen size in pixels
};

// One selected object: its world matrix (orthonormal rotation rows + translation) and its scale along its own local axes.
struct Item {
    uint64_t oid = 0;
    float xf[16] = {1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1};
    float scale[3] = {1, 1, 1};
};

// The selection frame: the pivot every item moves / rotates / scales around, and the three unit axes the handles follow.
struct Frame {
    float pivot[3] = {0, 0, 0};
    float axes[3][3] = {{1, 0, 0}, {0, 1, 0}, {0, 0, 1}};
};

// Snap steps; 0 = off. move in metres, rot in degrees, scale = step of the factor (0.1 -> x1.0, x1.1, ...).
struct Snap {
    float move = 0, rot_deg = 0, scale = 0;
};

// Pivot = the item's position for one item, the mean of the positions for several. Axes: world = identity; local = the primary
// item's orientation (re-orthonormalised; identity if degenerate). Scale mode always wants local axes (a world-axis scale would
// shear), the caller passes Space::Local for it.
Frame ComputeFrame(const Item* items, int n, int primary, Space space);

// --- handles ---------------------------------------------------------------------------------------------------------------
enum class Kind : uint8_t {
    None,
    Axis,      // move / scale along axis `index`
    Plane,     // move in the plane whose normal is axis `index`
    Screen,    // move in the screen plane (the centre)
    Ring,      // rotate around axis `index`
    ViewRing,  // rotate around the view direction
    Uniform,   // uniform scale (the centre)
};
struct HandleId {
    Kind kind = Kind::None;
    int index = -1;
    bool Valid() const { return kind != Kind::None; }
    bool operator==(const HandleId& o) const { return kind == o.kind && index == o.index; }
    bool operator!=(const HandleId& o) const { return !(*this == o); }
};

constexpr int kRingPoints = 48;
constexpr int kMaxHandles = 8;

enum class Shape : uint8_t { Segment, Quad, Ring, Disc };

// Screen-space geometry of one handle. Segment: p[0] -> p[1], `tipr` = extra grab radius round p[1] (arrowhead / scale box).
// Quad: p[0..3] in order. Ring: p[0..kRingPoints-1] closed polyline (`back[i]` = the point lies behind the pivot as seen from the
// camera). Disc: p[0] = centre, r = radius.
struct Geom {
    HandleId id;
    Shape shape = Shape::Segment;
    float alpha = 0;  // 0 = hidden (not drawn, not hit)
    float p[kRingPoints][2];
    bool back[kRingPoints];
    float r = 0, tipr = 0;
};

struct Layout {
    Mode mode = Mode::Move;
    bool valid = false;        // false: the pivot is behind the camera (nothing to draw or hit)
    float pivot_px[2] = {0, 0};
    float depth = 0;           // pivot distance along the view direction, metres
    float size_px = 0;         // arm length in pixels (constant across distances)
    float px_scale = 1;        // h / 1080, clamped
    float tol_px = 8;          // grab tolerance
    float world_arm = 0;       // arm length in metres at the pivot depth
    int count = 0;
    Geom g[kMaxHandles];
};

// World -> pixels. False when behind the camera (depth <= 0.1). depth = distance along the view direction.
bool ProjectPx(const View& v, const float p[3], float* x, float* y, float* depth);
// Unit ray through pixel (x, y). False for a bad view.
bool RayPx(const View& v, float x, float y, float origin[3], float dir[3]);

Layout BuildLayout(Mode mode, const Frame& frame, const View& view);
// The handle under (x, y): the nearest within the tolerance; ties go Screen/Uniform > Axis > Ring > ViewRing > Plane.
HandleId HitTest(const Layout& layout, float x, float y);

// --- dragging --------------------------------------------------------------------------------------------------------------
struct DragState {
    bool active = false;
    Mode mode = Mode::Move;
    HandleId handle;
    Frame frame;
    Snap snap;
    // start data
    float axis[3] = {1, 0, 0};    // move/scale: line direction; rotate: ring axis; plane/screen: plane normal
    float basis_u[3] = {1, 0, 0}, basis_v[3] = {0, 1, 0};  // plane axes / ring basis (v = axis x u)
    float t0 = 0, hit0[3] = {0, 0, 0};
    float m0[2] = {0, 0};
    float pivot_px0[2] = {0, 0};
    float dir_px[2] = {1, 0};     // scale axis on screen (unit)
    float s0 = 1, size_px = 100;
    bool screen_angle = false;    // rotate by the cursor's screen angle (ring seen edge-on) instead of the plane hit
    float rot_sign = 1;
    double ang_prev = 0, ang_total = 0;
    // current result
    float delta[3] = {0, 0, 0};   // move: world translation
    float angle = 0;              // rotate: radians (snapped)
    float factor[3] = {1, 1, 1};  // scale: per frame axis (uniform: all equal)
};

// Starts a drag on `h` at mouse (mx, my). False when the geometry is degenerate right there.
bool BeginDrag(DragState* d, HandleId h, Mode mode, const Frame& frame, const View& view, float mx, float my, const Snap& snap);
// New mouse position / camera. False (result unchanged) when the mouse ray is parallel to the constraint.
bool UpdateDrag(DragState* d, const View& view, float mx, float my);
// Transforms of all items after the drag: translate by delta / rotate positions and orientations around the pivot about the frame
// axis / scale positions along the frame axis (or uniformly) about the pivot. Scale also multiplies each item's own scale (the
// item axis most aligned with the frame axis for a per-axis drag, all three for uniform). `start` = the items at BeginDrag.
void Apply(const DragState& d, const Item* start, int n, Item* out);
// "+1.25 M", "35.0 DEG", "X1.50 ...": the number shown next to the gizmo while dragging.
void Readout(const DragState& d, char* buf, int cap);

// Rotation matrix (row-vector convention, 16 floats) about unit `axis` by `angle` radians. A point p becomes (p - c) * R + c.
void RotationAbout(const float axis[3], float angle, float out[16]);

}  // namespace jc3mod::gizmo
