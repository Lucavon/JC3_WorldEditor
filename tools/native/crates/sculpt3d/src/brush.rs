//! The sculpt tools. A dab reads the field as it was before the dab (one dense gather) and computes every touched brick from
//! that alone, so bricks are independent: the thread split never changes a byte, and replaying the op log gives the same
//! bricks bit for bit. A brick whose values the dab does not change is not stored (an untouched ground stays free).
//!
//! Units: radius, strength of add / dig / inflate / deflate / noise / crease in metres per dab; smooth / flatten / pinch /
//! fill / carve / tunnel / grab strength is a fraction (0..1). `hardness` (0..1) is the part of the radius at full weight.

use crate::ground::quant;
use crate::volume::{OptRegion, Volume};
use crate::{add, dot, fdiv, len, norm, scale, sub, B, B3, V3};
use rayon::prelude::*;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
#[repr(i32)]
pub enum Tool {
    /// Move the surface out along the dab normal (extrude / draw).
    Add = 0,
    /// Push it in along the dab normal (the opposite of add).
    Dig = 1,
    /// Move the surface out along its own normals.
    Inflate = 2,
    Deflate = 3,
    Smooth = 4,
    /// Pull towards the brush plane (`plane`; flags 1 = only cut, 2 = only fill).
    Flatten = 5,
    /// Pull the surface towards the stroke axis (sideways).
    Pinch = 6,
    /// Pinch plus a groove (`param` = depth per dab, 0 = 0.1·radius·strength).
    Crease = 7,
    /// Drag the region by the dab's `d` (the cursor's move since the last dab).
    Grab = 8,
    /// Add value noise (`param` = feature size in m, 0 = radius/4; `seed`).
    Noise = 9,
    /// Union with the brush shape (sphere / capsule), soft by (1 - hardness).
    Fill = 10,
    /// Subtract the brush shape.
    Carve = 11,
    /// Subtract a capsule along the stroke with an optional flat floor (`param` = floor depth below the axis as a fraction of
    /// the radius, 0 = round bore).
    Tunnel = 12,
    /// Mark the region (a sphere of the radius) where the one mesher may use fewer quads, staying within `strength` metres of the surface (no
    /// field change; `Solid::coarse`, `jc3_mesher::sculpt` "coarsen").
    Optimize = 13,
}

pub const TOOL_NAMES: [&str; 14] = ["add", "dig", "inflate", "deflate", "smooth", "flatten", "pinch", "crease", "grab", "noise", "fill", "carve", "tunnel", "optimize"];

impl Tool {
    pub fn from_i32(v: i32) -> Option<Tool> {
        use Tool::*;
        [Add, Dig, Inflate, Deflate, Smooth, Flatten, Pinch, Crease, Grab, Noise, Fill, Carve, Tunnel, Optimize].get(v as usize).copied()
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
}

impl Dab {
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

#[inline]
pub fn falloff(f: Falloff, hardness: f64, t: f64) -> f64 {
    if t >= 1.0 {
        return 0.0;
    }
    let h = hardness.clamp(0.0, 0.999);
    if t <= h {
        return 1.0;
    }
    let u = (t - h) / (1.0 - h);
    match f {
        Falloff::Smooth => 1.0 - u * u * (3.0 - 2.0 * u),
        Falloff::Linear => 1.0 - u,
        Falloff::Sharp => (1.0 - u) * (1.0 - u),
        Falloff::Constant => 1.0,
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
fn closest(p: V3, a: V3, b: V3) -> (V3, f64) {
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

/// What one dab does: the segment it acts along, the reach, the read margin.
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
            if let Some(s) = &mut vol.stroke {
                s.opt.push(reg);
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
        _ => {
            let a = match (brush.shape, prev) {
                (Shape::Capsule, Some(p)) => p.p,
                _ => dab.p,
            };
            let n = if len(dab.n) > 0.0 { norm(dab.n) } else { [0.0, 1.0, 0.0] };
            let vs = vol.vs;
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
            run(vol, brush, dab, Geo { a, b: dab.p, n, reach: r + k, k, margin: margin as i32 })
        }
    }
}

fn run(vol: &mut Volume, brush: &Brush, dab: &Dab, g: Geo) -> Result<(), String> {
    let vs = vol.vs;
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
    if keys.is_empty() {
        return Ok(());
    }
    let m = g.margin;
    let (i0, j0, k0) = (bx0 * B - m, by0 * B - m, bz0 * B - m);
    let (nx, ny, nz) = (((bx1 - bx0 + 1) * B + 2 * m) as usize, ((by1 - by0 + 1) * B + 2 * m) as usize, ((bz1 - bz0 + 1) * B + 2 * m) as usize);
    let old = vol.gather(i0, j0, k0, nx, ny, nz, 1);
    let qs = vs / crate::Q; // stored unit → m
    let tool = brush.tool;
    let r = brush.radius;
    let s = brush.strength;
    let frac = s.clamp(0.0, 1.0);
    let plane = if len([brush.plane[0], brush.plane[1], brush.plane[2]]) > 0.0 {
        let pn = norm([brush.plane[0], brush.plane[1], brush.plane[2]]);
        (pn, brush.plane[3])
    } else {
        (g.n, dot(g.n, dab.p))
    };
    let crease_depth = if brush.param > 0.0 { brush.param } else { 0.1 * r * s };
    let noise_size = if brush.param > 0.0 { brush.param } else { r * 0.25 };
    let one = |key: &[i32; 3]| -> Option<([i32; 3], Vec<i16>)> {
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
                            let mut sh = dist - r;
                            if brush.param > 0.0 {
                                let axis_y = g.a[1] + (g.b[1] - g.a[1]) * t_seg;
                                let floor = axis_y - brush.param.min(1.0) * r;
                                sh = sh.max(floor - p[1]);
                            }
                            d + frac.max(if s == 0.0 { 1.0 } else { 0.0 }) * (smax(d, -sh, g.k) - d)
                        }
                        Tool::Optimize => continue,
                    };
                    let nq = quant(nd, vs);
                    if nq != q_old {
                        out[bi] = nq;
                        changed = true;
                    }
                }
            }
        }
        changed.then_some((*key, out))
    };
    let results: Vec<Option<([i32; 3], Vec<i16>)>> = vol.run(|| keys.par_iter().with_min_len(4).map(one).collect());
    for (key, vals) in results.into_iter().flatten() {
        vol.put(key, Some(crate::volume::Brick::from_values(&vals)));
    }
    Ok(())
}
