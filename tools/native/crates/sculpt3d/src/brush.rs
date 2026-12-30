//! The sculpt tools. A dab reads the field as it was before the dab (one dense gather) and computes every touched brick from
//! that alone, so bricks are independent: the thread split never changes a byte, and replaying the op log gives the same
//! bricks bit for bit. A brick whose values the dab does not change is not stored (an untouched ground stays free).
//!
//! Units: radius, strength of add / dig / inflate / deflate / noise / crease in metres per dab; smooth / flatten / pinch /
//! fill / carve / tunnel / grab strength is a fraction (0..1). `hardness` (0..1) is the part of the radius at full weight.
//!
//! That is a stroke without `WHOLE_STROKE`; with it (and always for extrude) the stroke is one shape: `whole.rs`.

use crate::ground::quant;
use crate::volume::{Dense, OptRegion, Volume};
use crate::{add, dot, fdiv, len, norm, scale, sub, B, B3, V3};
use rayon::prelude::*;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
#[repr(i32)]
pub enum Tool {
    /// Move the surface out along the dab normal, a step per dab.
    Add = 0,
    /// Push it in along the dab normal (the opposite of add).
    Dig = 1,
    /// Move the surface out along its own normals.
    Inflate = 2,
    Deflate = 3,
    Smooth = 4,
    /// Pull towards the brush plane (`plane`; flags 1 = only cut, 2 = only fill, 4 = a wall in whole strokes: `FLATTEN_WALL`). `param` (whole strokes) = the
    /// part of the way that may be left: where a stroke comes that close, the surface lies on the plane.
    Flatten = 5,
    /// Pull the surface towards the stroke axis (sideways).
    Pinch = 6,
    /// Pinch plus a groove (`param` = depth per dab, 0 = 0.1·radius·strength).
    Crease = 7,
    /// Drag the region by the dab's `d` (the cursor's move since the last dab). `param` (whole strokes) = the core in m that is carried as it is, a ball of rock (`grab.rs`;
    /// the first point's `n` is then the surface's normal there); 0 = none.
    Grab = 8,
    /// Add value noise (`param` = feature size in m, 0 = radius/4; `seed`).
    Noise = 9,
    /// Union with the brush shape (sphere / capsule), soft by (1 - hardness).
    Fill = 10,
    /// Subtract the brush shape.
    Carve = 11,
    /// Subtract a capsule along the stroke with an optional flat floor (`param` = floor depth below the axis as a fraction of
    /// the radius, 0 = round bore). Flag `TUNNEL_BED`: also fill under that floor, so a road bed lies flat over bumps and hollows alike.
    Tunnel = 12,
    /// Mark the region (a sphere of the radius) where the one mesher may use fewer quads, staying within `strength` metres of the surface (no
    /// field change; `Solid::coarse`, `jc3_mesher::sculpt` "coarsen").
    Optimize = 13,
    /// Rock along the stroke's path: one tube of the radius, built whole from the field before the stroke (`tube.rs`; `param` = the blend at the root in m).
    Extrude = 14,
}

pub const TOOL_NAMES: [&str; 15] =
    ["add", "dig", "inflate", "deflate", "smooth", "flatten", "pinch", "crease", "grab", "noise", "fill", "carve", "tunnel", "optimize", "extrude"];

impl Tool {
    pub fn from_i32(v: i32) -> Option<Tool> {
        use Tool::*;
        [Add, Dig, Inflate, Deflate, Smooth, Flatten, Pinch, Crease, Grab, Noise, Fill, Carve, Tunnel, Optimize, Extrude].get(v as usize).copied()
    }
    pub fn name(self) -> &'static str {
        TOOL_NAMES[self as usize]
    }
    pub fn from_name(s: &str) -> Option<Tool> {
        TOOL_NAMES.iter().position(|&n| n == s).and_then(|i| Tool::from_i32(i as i32))
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
#[repr(i32)]
pub enum Shape {
    /// A sphere at each dab.
    Sphere = 0,
    /// A capsule from the previous dab to this one (continuous strokes).
    Capsule = 1,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
#[repr(i32)]
pub enum Falloff {
    Smooth = 0,
    Linear = 1,
    Sharp = 2,
    Constant = 3,
}

pub const FALLOFF_NAMES: [&str; 4] = ["smooth", "linear", "sharp", "constant"];

#[derive(Clone, Copy, Debug, PartialEq)]
pub struct Brush {
    pub tool: Tool,
    pub shape: Shape,
    pub falloff: Falloff,
    pub radius: f64,
    pub strength: f64,
    pub hardness: f64,
    pub param: f64,
    pub seed: u32,
    /// Flatten's plane: unit normal (x, y, z) and offset w (points with n·p = w lie on it). A zero normal = the plane through
    /// each dab's point with its normal.
    pub plane: [f64; 4],
    pub flags: u32,
}

impl Default for Brush {
    fn default() -> Self {
        Brush { tool: Tool::Add, shape: Shape::Capsule, falloff: Falloff::Smooth, radius: 4.0, strength: 0.25, hardness: 0.0, param: 0.0, seed: 0, plane: [0.0; 4], flags: 0 }
    }
}

/// One dab: the point on the surface, its normal (add / dig / pinch direction; up if zero) and, for grab, the cursor's move.
#[derive(Clone, Copy, Debug, PartialEq, Default)]
pub struct Dab {
    pub p: V3,
    pub n: V3,
    pub d: V3,
}

pub const FLATTEN_CUT_ONLY: u32 = 1;
/// The largest box of bricks one dab may touch (~ a 120 m radius sphere at 0.5 m voxels; 1 GiB of gather at most).
pub const MAX_DAB_BRICKS: i64 = 1 << 20;
/// Samples one dab may read (its box plus the warp margin): 2^27 = 256 MiB of field. A 110 m sphere at 0.5 m voxels is 85 M.
pub const MAX_DAB_SAMPLES: i64 = 1 << 27;
/// Sub-steps of one grab dab (each a quarter radius).
pub const MAX_GRAB_STEPS: usize = 256;
/// World coordinates a dab may use (m; the lattice is i32 at the voxel size).
pub const MAX_COORD: f64 = 1.0e6;
/// Brush radius limit (m).
pub const MAX_RADIUS: f64 = 1.0e4;

impl Brush {
    /// The brush values the kernel takes: finite numbers, 0 < radius <= MAX_RADIUS. A refusal says why.
    pub fn check(&self) -> Result<(), String> {
        for (v, w) in [(self.radius, "radius"), (self.strength, "strength"), (self.hardness, "hardness"), (self.param, "param")] {
            if !v.is_finite() {
                return Err(format!("brush: {w} is not finite"));
            }
        }
        if self.plane.iter().any(|x| !x.is_finite()) {
            return Err("brush: plane is not finite".into());
        }
        if !(self.radius > 0.0 && self.radius <= MAX_RADIUS) {
            return Err(format!("brush: radius {} m (0 < radius <= {MAX_RADIUS})", self.radius));
        }
        Ok(())
    }

    /// Whether the stroke is one function of the field before it and all its points (`whole.rs`). A tunnel with a bed never is: the build lays it dab by dab.
    pub fn whole(&self) -> bool {
        use Tool::*;
        match self.tool {
            Extrude => true,
            Add | Carve | Optimize => false,
            Tunnel if self.flags & TUNNEL_BED != 0 => false,
            _ => self.flags & WHOLE_STROKE != 0,
        }
    }

    /// Whether the hand works on the surface from before the stroke while it draws, not on the growing shape (`capi::raycast`).
    pub fn on_old_surface(&self) -> bool {
        self.whole() && matches!(self.tool, Tool::Extrude | Tool::Dig | Tool::Tunnel | Tool::Fill)
    }

    /// Flatten's plane for a dab: (normal, offset).
    pub(crate) fn plane_at(&self, dab: &Dab) -> (V3, f64) {
        let n = [self.plane[0], self.plane[1], self.plane[2]];
        if len(n) > 0.0 {
            (norm(n), self.plane[3])
        } else {
            (dab.normal(), dot(dab.normal(), dab.p))
        }
    }

    /// Noise's feature size (m).
    pub(crate) fn feature(&self) -> f64 {
        if self.param > 0.0 {
            self.param
        } else {
            self.radius * 0.25
        }
    }
}

impl Dab {
    /// Its unit normal, up if it has none.
    pub(crate) fn normal(&self) -> V3 {
        if len(self.n) > 0.0 {
            norm(self.n)
        } else {
            [0.0, 1.0, 0.0]
        }
    }

    pub fn check(&self) -> Result<(), String> {
        if self.p.iter().chain(self.n.iter()).chain(self.d.iter()).any(|x| !x.is_finite()) {
            return Err("dab: not finite".into());
        }
        if self.p.iter().chain(self.d.iter()).any(|x| x.abs() > MAX_COORD) {
            return Err(format!("dab: a coordinate or move beyond {MAX_COORD} m"));
        }
        Ok(())
    }
}
pub const FLATTEN_FILL_ONLY: u32 = 2;
/// Whole strokes with a `plane`: a step instead of a cut through everything. The ground a radius behind the plane goes on at its height up to the plane, the ground
/// a radius in front of it at its own, and between the two stands the plane (`expose.rs`).
pub const FLATTEN_WALL: u32 = 4;
/// Tunnel with a floor: what lies under the floor between the stroke's dabs becomes rock too, as wide as the floor and a radius deep, its
/// sides leaning in by `BED_LEAN` m per m (a keel: it meets a slope beside it and does not stick out of the rock it lies on).
pub const TUNNEL_BED: u32 = 4;
/// Dig, tunnel, fill, smooth, flatten, inflate, deflate, noise, pinch, crease, grab: the stroke is one shape made from the field before it (`whole.rs`). Without the
/// flag each dab works on what the last one left, as in every log from before it.
pub const WHOLE_STROKE: u32 = 8;
const BED_LEAN: f64 = 0.3;
/// A bed's fill goes this far (m) past its segment's ends: no wedge stays open on the outside of a bend.
const BED_OVER: f64 = 0.5;

/// (no early way out: a row of them runs in the vector unit)
#[inline(always)]
pub fn falloff(f: Falloff, hardness: f64, t: f64) -> f64 {
    let h = hardness.clamp(0.0, 0.999);
    let u = (t - h) / (1.0 - h);
    let w = match f {
        Falloff::Smooth => 1.0 - u * u * (3.0 - 2.0 * u),
        Falloff::Linear => 1.0 - u,
        Falloff::Sharp => (1.0 - u) * (1.0 - u),
        Falloff::Constant => 1.0,
    };
    if t >= 1.0 {
        0.0
    } else if t <= h {
        1.0
    } else {
        w
    }
}

/// Polynomial smooth minimum (k = blend width, m).
#[inline]
pub fn smin(a: f64, b: f64, k: f64) -> f64 {
    if k <= 0.0 {
        return a.min(b);
    }
    let h = (k - (a - b).abs()).max(0.0) / k;
    a.min(b) - h * h * k * 0.25
}

#[inline]
pub fn smax(a: f64, b: f64, k: f64) -> f64 {
    -smin(-a, -b, k)
}

/// Closest point on segment [a, b] to p, and its parameter.
#[inline]
pub(crate) fn closest(p: V3, a: V3, b: V3) -> (V3, f64) {
    let ab = sub(b, a);
    let l2 = dot(ab, ab);
    if l2 <= 0.0 {
        return (a, 0.0);
    }
    let t = (dot(sub(p, a), ab) / l2).clamp(0.0, 1.0);
    (add(a, scale(ab, t)), t)
}

#[inline]
fn hash3(x: i64, y: i64, z: i64, seed: u32) -> f64 {
    let mut h = (x as u64).wrapping_mul(0x9E37_79B9_7F4A_7C15)
        ^ (y as u64).wrapping_mul(0xC2B2_AE3D_27D4_EB4F)
        ^ (z as u64).wrapping_mul(0x1656_67B1_9E37_79F9)
        ^ (seed as u64).wrapping_mul(0x27D4_EB2F_1656_67C5);
    h ^= h >> 31;
    h = h.wrapping_mul(0xBF58_476D_1CE4_E5B9);
    h ^= h >> 29;
    (h >> 11) as f64 / (1u64 << 53) as f64 * 2.0 - 1.0
}

/// Value noise in [-1, 1] at p (units of the feature size).
pub fn noise3(p: V3, seed: u32) -> f64 {
    let (fx, fy, fz) = (p[0].floor(), p[1].floor(), p[2].floor());
    let (x, y, z) = (fx as i64, fy as i64, fz as i64);
    let s = |t: f64| t * t * (3.0 - 2.0 * t);
    let (tx, ty, tz) = (s(p[0] - fx), s(p[1] - fy), s(p[2] - fz));
    let mut acc = [0.0; 4];
    for (n, (dy, dz)) in [(0, 0), (1, 0), (0, 1), (1, 1)].into_iter().enumerate() {
        let a = hash3(x, y + dy, z + dz, seed);
        let b = hash3(x + 1, y + dy, z + dz, seed);
        acc[n] = a * (1.0 - tx) + b * tx;
    }
    let b0 = acc[0] * (1.0 - ty) + acc[1] * ty;
    let b1 = acc[2] * (1.0 - ty) + acc[3] * ty;
    b0 * (1.0 - tz) + b1 * tz
}

/// Where p lies along a→b seen from above (0 = a, 1 = b, past them outside 0..1; a vertical or empty segment: 1).
#[inline]
fn along(p: V3, a: V3, b: V3) -> f64 {
    let (dx, dz) = (b[0] - a[0], b[2] - a[2]);
    let l2 = dx * dx + dz * dz;
    if l2 > 1e-12 {
        ((p[0] - a[0]) * dx + (p[2] - a[2]) * dz) / l2
    } else {
        1.0
    }
}

/// What one dab does: the segment it acts along, the reach, the read margin.
#[derive(Clone, Copy)]
struct Geo {
    a: V3,
    b: V3,
    n: V3,
    reach: f64,
    k: f64,
    margin: i32,
}

/// Apply one dab to the volume (the stroke's `prev` dab makes the capsule). A dab too large for the limits is refused before
/// anything is allocated or changed (Err: why); so is a brush or dab that fails its check.
pub fn apply(vol: &mut Volume, brush: &Brush, dab: &Dab, prev: Option<&Dab>) -> Result<(), String> {
    brush.check()?;
    dab.check()?;
    let r = brush.radius;
    match brush.tool {
        Tool::Optimize => {
            let reg = OptRegion { c: dab.p, r, tol: brush.strength.max(0.0) };
            vol.opt.push(reg);
            let bm = vol.vs * B as f64;
            if let Some(s) = &mut vol.stroke {
                s.opt.push(reg);
                s.touched(dab.p.map(|c| ((c - r) / bm).floor() as i32), dab.p.map(|c| ((c + r) / bm).floor() as i32));
            }
            vol.dirty_box(sub(dab.p, [r, r, r]), add(dab.p, [r, r, r]));
            Ok(())
        }
        Tool::Grab => {
            // big moves in steps of at most a quarter radius; each step drags what lies around where the cursor was
            let dl = len(dab.d) * brush.strength.clamp(0.0, 1.0);
            if dl <= 0.0 {
                return Ok(());
            }
            let steps = (dl / (r * 0.25)).ceil().max(1.0);
            if steps > MAX_GRAB_STEPS as f64 {
                return Err(format!("grab: a move of {dl:.1} m is {steps} steps of a quarter radius; at most {MAX_GRAB_STEPS}"));
            }
            let steps = steps as usize;
            let step = scale(dab.d, brush.strength.clamp(0.0, 1.0) / steps as f64);
            let start = sub(dab.p, dab.d);
            for s in 0..steps {
                let c = add(start, scale(dab.d, s as f64 / steps as f64));
                let sub_dab = Dab { p: c, n: dab.n, d: step };
                let m = (len(step) / vol.vs).ceil() as i32 + 2;
                // every step has the same size, so the first one refuses before anything changed
                run(vol, brush, &sub_dab, Geo { a: c, b: c, n: norm(dab.n), reach: r, k: 0.0, margin: m })?;
            }
            Ok(())
        }
        _ => run(vol, brush, dab, geo(vol.vs, brush, dab, prev)?),
    }
}

/// The geometry of a dab of every tool but grab and optimize.
fn geo(vs: f64, brush: &Brush, dab: &Dab, prev: Option<&Dab>) -> Result<Geo, String> {
    let r = brush.radius;
    let a = match (brush.shape, prev) {
        (Shape::Capsule, Some(p)) => p.p,
        _ => dab.p,
    };
    let k = match brush.tool {
        Tool::Fill | Tool::Carve => r * (1.0 - brush.hardness.clamp(0.0, 1.0)) * 0.5,
        Tool::Tunnel => r * (1.0 - brush.hardness.clamp(0.0, 1.0)) * 0.25,
        _ => 0.0,
    };
    // (as f64 first: a huge strength must reach the size check, not wrap in i32)
    let margin = match brush.tool {
        Tool::Add | Tool::Dig => (brush.strength.abs() / vs).ceil() + 2.0,
        Tool::Pinch | Tool::Crease => (brush.strength.clamp(0.0, 0.5) * r / vs).ceil() + 2.0,
        Tool::Smooth => 1.0,
        _ => 0.0,
    };
    if margin > MAX_COORD / vs {
        return Err(format!("{}: strength {} m moves the surface too far for one dab", brush.tool.name(), brush.strength));
    }
    let mut reach = r + k;
    if brush.tool == Tool::Tunnel && brush.flags & TUNNEL_BED != 0 {
        let f = brush.param.clamp(0.0, 1.0);
        reach = reach.max(r * ((1.0 - f * f) + (1.0 + f) * (1.0 + f)).sqrt()); // (the keel's corner from the axis)
    }
    Ok(Geo { a, b: dab.p, n: dab.normal(), reach, k, margin: margin as i32 })
}

/// The dabs of a tunnel stroke, for the roads' beds (`beds.rs`): a tunnel reads nothing beside the sample it writes, so each works on one brick at a time.
pub(crate) fn tunnel_dabs(vs: f64, brush: &Brush, dabs: &[Dab]) -> Result<Vec<Work>, String> {
    brush.check()?;
    if brush.tool != Tool::Tunnel || brush.whole() {
        return Err(format!("{}: only a tunnel's dabs work on one brick alone", brush.tool.name()));
    }
    let mut prev = None;
    dabs.iter()
        .map(|d| {
            d.check()?;
            let g = geo(vs, brush, d, prev.replace(d))?;
            Ok(Work::new(vs, brush, d, g))
        })
        .collect()
}

fn run(vol: &mut Volume, brush: &Brush, dab: &Dab, g: Geo) -> Result<(), String> {
    let w = Work::new(vol.vs, brush, dab, g);
    let (keys, [bx0, by0, bz0, bx1, by1, bz1]) = w.keys()?;
    if keys.is_empty() {
        return Ok(());
    }
    let m = g.margin;
    let (i0, j0, k0) = (bx0 * B - m, by0 * B - m, bz0 * B - m);
    let (nx, ny, nz) = (((bx1 - bx0 + 1) * B + 2 * m) as usize, ((by1 - by0 + 1) * B + 2 * m) as usize, ((bz1 - bz0 + 1) * B + 2 * m) as usize);
    let old = vol.gather_own(i0, j0, k0, nx, ny, nz);
    let one = |key: &[i32; 3]| w.brick(*key, &old).map(|v| (*key, Some(crate::volume::Brick::from_values(&v))));
    let made: Vec<_> = vol.run(|| keys.par_iter().with_min_len(4).filter_map(one).collect());
    vol.put(made);
    Ok(())
}

/// One dab, ready to work out the bricks it reaches.
#[derive(Clone, Copy)]
pub(crate) struct Work {
    brush: Brush,
    dab: Dab,
    g: Geo,
    vs: f64,
    plane: (V3, f64),
    crease_depth: f64,
    noise_size: f64,
    bed_len: f64,
}

impl Work {
    fn new(vs: f64, brush: &Brush, dab: &Dab, g: Geo) -> Work {
        let crease_depth = if brush.param > 0.0 { brush.param } else { 0.1 * brush.radius * brush.strength };
        let bed_len = (g.b[0] - g.a[0]).hypot(g.b[2] - g.a[2]);
        Work { brush: *brush, dab: *dab, g, vs, plane: brush.plane_at(dab), crease_depth, noise_size: brush.feature(), bed_len }
    }

    /// The bricks the dab can change, and the brick box around them (inclusive).
    pub(crate) fn keys(&self) -> Result<(Vec<[i32; 3]>, [i32; 6]), String> {
        let Work { brush, g, vs, .. } = *self;
        let lo = [g.a[0].min(g.b[0]) - g.reach, g.a[1].min(g.b[1]) - g.reach, g.a[2].min(g.b[2]) - g.reach];
        let hi = [g.a[0].max(g.b[0]) + g.reach, g.a[1].max(g.b[1]) + g.reach, g.a[2].max(g.b[2]) + g.reach];
        let lat = |v: f64, up: bool| if up { (v / vs).ceil() as i32 } else { (v / vs).floor() as i32 };
        let (bx0, by0, bz0) = (fdiv(lat(lo[0], false), B), fdiv(lat(lo[1], false), B), fdiv(lat(lo[2], false), B));
        let (bx1, by1, bz1) = (fdiv(lat(hi[0], true), B), fdiv(lat(hi[1], true), B), fdiv(lat(hi[2], true), B));
        // a dab past these is an input error (a radius or a capsule of kilometres, a huge strength), not a sculpt: refuse it before
        // allocating (an allocation failure aborts the process, which no catch_unwind stops)
        let span = ((bx1 - bx0 + 1) as i64) * ((by1 - by0 + 1) as i64) * ((bz1 - bz0 + 1) as i64);
        let m = g.margin as i64;
        let samples = ((bx1 - bx0 + 1) as i64 * B as i64 + 2 * m) * ((by1 - by0 + 1) as i64 * B as i64 + 2 * m) * ((bz1 - bz0 + 1) as i64 * B as i64 + 2 * m);
        if span > MAX_DAB_BRICKS || samples > MAX_DAB_SAMPLES {
            return Err(format!(
                "{}: dab too large ({span} bricks, {samples} samples; at most {MAX_DAB_BRICKS} and {MAX_DAB_SAMPLES}): radius {} m, capsule {:.1} m, strength {}",
                brush.tool.name(),
                brush.radius,
                len(sub(g.b, g.a)),
                brush.strength
            ));
        }
        // the bricks the shape (plus its reach) can touch
        let half = (B as f64) * vs * 0.5;
        let diag = half * 3f64.sqrt();
        let mut keys = Vec::new();
        for bz in bz0..=bz1 {
            for by in by0..=by1 {
                for bx in bx0..=bx1 {
                    let c = [(bx * B) as f64 * vs + half - 0.5 * vs, (by * B) as f64 * vs + half - 0.5 * vs, (bz * B) as f64 * vs + half - 0.5 * vs];
                    let (q, _) = closest(c, g.a, g.b);
                    if len(sub(c, q)) <= g.reach + diag {
                        keys.push([bx, by, bz]);
                    }
                }
            }
        }
        Ok((keys, [bx0, by0, bz0, bx1, by1, bz1]))
    }

    /// The samples of brick `key` after the dab, from `old` (the field before it, the brick and the dab's margin around it at least); None: it changes none.
    pub(crate) fn brick(&self, key: [i32; 3], old: &Dense) -> Option<Vec<i16>> {
        let Work { brush, dab, g, vs, plane, crease_depth, noise_size, bed_len } = *self;
        let (i0, j0, k0) = (old.i0, old.j0, old.k0);
        let qs = vs / crate::Q; // stored unit → m
        let tool = brush.tool;
        let r = brush.radius;
        let s = brush.strength;
        let frac = s.clamp(0.0, 1.0);
        let mut out = vec![0i16; B3];
        let mut changed = false;
        for z in 0..B {
            for y in 0..B {
                for x in 0..B {
                    let (i, j, k) = (key[0] * B + x, key[1] * B + y, key[2] * B + z);
                    let (lx, ly, lz) = ((i - i0) as usize, (j - j0) as usize, (k - k0) as usize);
                    let q_old = old.at(lx, ly, lz);
                    let bi = (x + B * y + B * B * z) as usize;
                    out[bi] = q_old;
                    let p = [i as f64 * vs, j as f64 * vs, k as f64 * vs];
                    let (c, t_seg) = closest(p, g.a, g.b);
                    let dist = len(sub(p, c));
                    if dist >= g.reach {
                        continue;
                    }
                    let d = q_old as f64 * qs;
                    let w = falloff(brush.falloff, brush.hardness, dist / r);
                    let warp = |off: V3| -> f64 {
                        let lp = [i as f64 + off[0] / vs, j as f64 + off[1] / vs, k as f64 + off[2] / vs];
                        old.trilinear(lp) * qs
                    };
                    let nd = match tool {
                        Tool::Add | Tool::Dig => {
                            if w <= 0.0 {
                                continue;
                            }
                            let mv = if tool == Tool::Add { s } else { -s } * w;
                            warp(scale(g.n, -mv))
                        }
                        Tool::Inflate => d - s * w,
                        Tool::Deflate => d + s * w,
                        Tool::Smooth => {
                            if w <= 0.0 {
                                continue;
                            }
                            let mut acc = 0i64;
                            for dz in 0..3 {
                                for dy in 0..3 {
                                    for dx in 0..3 {
                                        acc += old.at(lx + dx - 1, ly + dy - 1, lz + dz - 1) as i64;
                                    }
                                }
                            }
                            let avg = acc as f64 / 27.0 * qs;
                            d + (frac * w) * (avg - d)
                        }
                        Tool::Flatten => {
                            let target = dot(plane.0, p) - plane.1;
                            let v = d + (frac * w) * (target - d);
                            if brush.flags & FLATTEN_CUT_ONLY != 0 {
                                v.max(d)
                            } else if brush.flags & FLATTEN_FILL_ONLY != 0 {
                                v.min(d)
                            } else {
                                v
                            }
                        }
                        Tool::Pinch | Tool::Crease => {
                            if w <= 0.0 {
                                continue;
                            }
                            let v = sub(p, c);
                            let vt = sub(v, scale(g.n, dot(g.n, v)));
                            let kk = s.clamp(0.0, 0.5) * w;
                            let base = warp(scale(vt, kk));
                            if tool == Tool::Crease {
                                base + crease_depth * w
                            } else {
                                base
                            }
                        }
                        Tool::Grab => {
                            if w <= 0.0 {
                                continue;
                            }
                            warp(scale(dab.d, -w))
                        }
                        Tool::Noise => d + s * w * noise3(scale(p, 1.0 / noise_size), brush.seed),
                        Tool::Fill => {
                            let sh = dist - r;
                            d + frac * (smin(d, sh, g.k) - d)
                        }
                        Tool::Carve => {
                            let sh = dist - r;
                            d + frac * (smax(d, -sh, g.k) - d)
                        }
                        Tool::Tunnel => {
                            let round = dist - r;
                            let f = brush.param.min(1.0);
                            let slope = g.b[1] - g.a[1];
                            let cut = if f > 0.0 && brush.flags & TUNNEL_BED != 0 {
                                // (the bed's floor goes on at its slope past the segment's ends, and is exact: the next dab must not step or
                                // sink the bed before it; only the walls are soft)
                                let t = along(p, g.a, g.b);
                                let up = p[1] - (g.a[1] + slope * t - f * r);
                                let past = (-t).max(t - 1.0) * bed_len - BED_OVER;
                                let side = ((p[0] - g.a[0]) * (g.b[2] - g.a[2]) - (p[2] - g.a[2]) * (g.b[0] - g.a[0])).abs() / bed_len.max(1e-9);
                                let wall = (side - BED_LEAN * up - r * (1.0 - f * f).sqrt()) / (1.0 + BED_LEAN * BED_LEAN).sqrt();
                                let fill = if bed_len > 0.0 { wall.max(up).max(-up - r).max(past) } else { f64::INFINITY };
                                smax(d, -round, g.k).min(d.max(up)).min(d.max(-past)).min(fill)
                            } else {
                                let mut sh = round;
                                if f > 0.0 {
                                    let floor = g.a[1] + slope * t_seg - f * r;
                                    sh = sh.max(floor - p[1]);
                                }
                                smax(d, -sh, g.k)
                            };
                            d + frac.max(if s == 0.0 { 1.0 } else { 0.0 }) * (cut - d)
                        }
                        Tool::Optimize | Tool::Extrude => continue, // (no field of a dab's own)
                    };
                    let nq = quant(nd, vs);
                    if nq != q_old {
                        out[bi] = nq;
                        changed = true;
                    }
                }
            }
        }
        changed.then_some(out)
    }
}
