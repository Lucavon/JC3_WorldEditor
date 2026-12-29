//! The tools that wear the surface or build it up under the hand. The stroke keeps running sums over its points, and the rock is worked out once from those and the
//! field **as it was before the stroke** (b): the order and the number of steps leave no trace, and nothing is quantised more than once.
//!
//! With w = the falloff of a point (its capsule from the point before it, or its ball) and s = `strength`:
//!
//! * inflate, deflate: `b ∓ Σ s w`.
//! * flatten: each point takes the value `s w` of the way to its plane, so `b · Π(1 − s w)` + the planes' share; the flags cut only and fill only as without the flag.
//!   With `param` = e, what is left of b counts from e on: `(Π − e) / (1 − e)`, so the middle of a stroke gets truly flat. As a wall the value goes to `step_at` instead, the shape with the plane as its face.
//! * smooth: the same towards G, the field blurred by one Gaussian of half the radius (`blurred`). However long the hand stays, the ground becomes G and no smoother;
//!   the next stroke starts from there.
//! * noise: `b + a · noise`, a = Σ s w bent to stay under `ROUGH` feature sizes. More than that and the noise climbs faster than the distance to the surface: crumbs
//!   come loose.
//! * pinch, crease: b read at a point pushed sideways, away from the mean of the points' places (`Σ w x / Σ w`). The push tends to a limit (`PULL`) at which
//!   it still folds nowhere, so the rock keeps its pieces. Crease also digs a groove, at most `GROOVE` radii deep.
//!
//! The sums stand on a lattice as coarse as the brush allows (`Nodes`) and are brought up to date where a brick needs them, points in order.

use crate::brush::{closest, falloff, noise3, Brush, Dab, Shape, Tool, FLATTEN_CUT_ONLY, FLATTEN_FILL_ONLY, FLATTEN_WALL};
use crate::grab::{moves_far_off, read_moved, slopes};
use crate::hash::{FxMap, FxSet};
use crate::nodes::{stride, Nodes, Place, Trail};
use crate::volume::{Brick, Volume};
use crate::whole::{band, far_off, fits, metres, near_surface, soft, Change, Cols};
use crate::{cross, dot, fdiv, len, norm, scale, sub, B, B3};
use rayon::prelude::*;

/// The most a point can count for (m): twice the field's range.
const MAX_STRENGTH: f64 = 128.0;
/// Noise's largest amplitude, in feature sizes.
const ROUGH: f64 = 0.4;
/// Pinch's largest pull, a part of the one at which the first samples would pass each other; at most 1.5 times the way to the stroke's middle.
const PULL: f64 = 0.7;
/// Crease's deepest groove, in radii.
const GROOVE: f64 = 1.0;
/// The width of a wall's blunt upper edge (m).
const EDGE: f64 = 2.0;
/// How deep behind a wall's plane hollows are filled, in radii. A whole radius put thick slabs beside a round body.
const FILL: f64 = 0.5;

/// The channels of the sums.
const SUM: usize = 0; // inflate, deflate, noise: Σ s w; pinch, crease: too
const LEFT: usize = 0; // smooth, flatten: Π (1 − s w)
const PLANES: usize = 1; // flatten: the planes' share
const SQUARE: usize = 1; // pinch, crease: Σ s w²
const TOWARDS: usize = 2; // .. Σ s w (the point's place − the node), three channels
const NORMAL: usize = 5; // .. Σ s w n
const PUSH: usize = 8; // .. what follows from them: where b is read (− the node), three channels, and the groove
const DENT: usize = 11;

/// A stroke of these tools being drawn.
pub(crate) struct Expose {
    brush: Brush,
    vs: f64,
    /// Strength of a point, as the sums take it.
    s: f64,
    /// Pinch, crease: the largest push for this falloff.
    pull: f64,
    trail: Trail,
    /// The points the bricks have.
    drawn: usize,
    wall: Option<Wall>,
    /// How far from its points a stroke works (m).
    reach: f64,
    sums: Nodes,
    blur: Option<Blur>,
}

impl Expose {
    pub fn new(b: &Brush, vs: f64) -> Expose {
        let warp = matches!(b.tool, Tool::Pinch | Tool::Crease);
        let b = soft(b, vs, if warp { 0.5 } else { 0.75 });
        // (a sample at t reads t (1 + pull w(t)): that must keep growing with t)
        let pull = PULL / slopes(&b).map(|(t, s)| t * s - falloff(b.falloff, b.hardness, t)).fold(PULL / 1.5, f64::max);
        let s = match b.tool {
            Tool::Smooth | Tool::Flatten | Tool::Pinch => b.strength.clamp(0.0, 1.0),
            Tool::Crease if b.param > 0.0 => b.param.min(MAX_STRENGTH),
            _ => b.strength.clamp(-MAX_STRENGTH, MAX_STRENGTH),
        };
        let init = match b.tool {
            Tool::Smooth => vec![1.0],
            Tool::Flatten => vec![1.0, 0.0],
            _ if warp => vec![0.0; 12],
            _ => vec![0.0],
        };
        let sums = Nodes::new(stride(b.radius, vs, if warp { 8.0 } else { 16.0 }), init);
        let blur = (b.tool == Tool::Smooth).then(|| Blur::new(0.5 * b.radius, vs));
        let n = [b.plane[0], b.plane[1], b.plane[2]];
        let wall = (b.tool == Tool::Flatten && b.flags & FLATTEN_WALL != 0 && len(n) > 1e-6).then(|| Wall::new(scale(n, 1.0 / len(n)), b.plane[3] / len(n), b.radius));
        let reach = b.radius * if wall.is_some() { std::f64::consts::SQRT_2 } else { 1.0 };
        Expose { brush: b, vs, s, pull, trail: Trail::default(), drawn: 0, wall, reach, sums, blur }
    }

    pub fn take(&mut self, d: &Dab, dabs: &mut Vec<Dab>) -> Result<(), String> {
        let from = match (self.brush.shape, dabs.last()) {
            (Shape::Capsule, Some(p)) => p.p,
            _ => d.p,
        };
        fits(&self.brush, self.vs, len(sub(d.p, from)))?;
        let n = self.trail.segs.len();
        self.trail.replace(n, [(self.foot(from), self.foot(d.p))]);
        dabs.push(*d);
        Ok(())
    }

    pub fn step(&mut self, vol: &Volume, cols: &mut Cols, dabs: &[Dab]) -> Vec<Change> {
        let keys = vol.bricks_near(&self.trail, self.drawn..dabs.len(), self.reach + self.sums.cell(self.vs));
        self.drawn = dabs.len();
        cols.ready(vol, &keys);
        let mut out = Vec::new();
        for lot in self.sums.lots(&keys) {
            let mut sums = std::mem::replace(&mut self.sums, Nodes::new(1, Vec::new()));
            sums.ready(vol, lot, dabs.len(), |at, v, from| self.add(dabs, from, at, v));
            self.sums = sums;
            if let Some(b) = &mut self.blur {
                b.ready(vol, lot);
            }
            if let Some(w) = &mut self.wall {
                w.ready(vol, lot);
            }
            if matches!(self.brush.tool, Tool::Pinch | Tool::Crease) {
                cols.unpack(vol, lot, band(self.brush.radius));
            }
            out.extend(vol.changes(lot, |k| self.brick(vol, cols, k)));
        }
        out
    }

    /// Put the points `from..` into a tile's sums.
    fn add(&self, dabs: &[Dab], from: usize, at: &Place, v: &mut [f64]) {
        let (b, r, s) = (&self.brush, self.brush.radius, self.s);
        let warp = v.len() > PUSH * B3;
        let mut any = false;
        for (i, _) in self.trail.near(from..dabs.len(), at.mid, self.reach + at.rad) {
            any = true;
            let ((p0, p1), n) = (self.trail.segs[i], dabs[i].normal());
            let plane = b.plane_at(&dabs[i]);
            for row in 0..64 {
                let (py, pz) = (at.x[1][row % 8], at.x[2][row / 8]);
                let (mut w, mut to) = ([0.0; 8], [[0.0; 8]; 3]);
                for x in 0..8 {
                    let p = [at.x[0][x], py, pz];
                    let d = sub(closest(p, p0, p1).0, p);
                    w[x] = match &self.wall {
                        None => falloff(b.falloff, b.hardness, len(d) / r),
                        // a disc on the plane, as deep to both sides as it is wide: a ball would cut before the plane and leave what stands farther out hanging
                        Some(wall) => {
                            let off = dot(wall.n, d);
                            if off.abs() < r { falloff(b.falloff, b.hardness, len(sub(d, scale(wall.n, off))) / r) } else { 0.0 }
                        }
                    };
                    for c in 0..3 {
                        to[c][x] = d[c];
                    }
                }
                let ch = |c: usize| c * B3 + row * 8;
                if warp {
                    for x in 0..8 {
                        let sw = s * w[x];
                        v[ch(SUM) + x] += sw;
                        v[ch(SQUARE) + x] += sw * w[x];
                        for c in 0..3 {
                            v[ch(TOWARDS + c) + x] += sw * to[c][x];
                            v[ch(NORMAL + c) + x] += sw * n[c];
                        }
                    }
                } else if b.tool == Tool::Flatten {
                    for x in 0..8 {
                        let a = s * w[x];
                        let target = dot(plane.0, [at.x[0][x], py, pz]) - plane.1;
                        v[ch(PLANES) + x] = v[ch(PLANES) + x] * (1.0 - a) + a * target;
                        v[ch(LEFT) + x] *= 1.0 - a;
                    }
                } else if b.tool == Tool::Smooth {
                    for x in 0..8 {
                        v[ch(LEFT) + x] *= 1.0 - s * w[x];
                    }
                } else {
                    for x in 0..8 {
                        v[ch(SUM) + x] += s * w[x];
                    }
                }
            }
        }
        if warp && any {
            for i in 0..B3 {
                let push = self.push(std::array::from_fn(|c| v[c * B3 + i]));
                for (c, p) in push.into_iter().enumerate() {
                    v[(PUSH + c) * B3 + i] = p;
                }
            }
        }
    }

    /// Where a point of the stroke counts: for a wall its foot on the plane.
    fn foot(&self, p: [f64; 3]) -> [f64; 3] {
        self.wall.as_ref().map_or(p, |w| sub(p, scale(w.n, w.off(p))))
    }

    /// Pinch, crease: from a node's sums to where b is read for it and the depth of the groove there.
    fn push(&self, s: [f64; PUSH]) -> [f64; 4] {
        if s[SUM].abs() < 1e-9 {
            return [0.0; 4];
        }
        let deep = GROOVE * self.brush.radius;
        // how much of the stroke's effect is reached: it grows with every point, and a point held for long only tends to its falloff `e`
        let e = s[SQUARE] / s[SUM];
        let sum = if self.brush.tool == Tool::Crease { s[SUM].abs() / deep } else { s[SUM] };
        let part = e * sum / (sum + e);
        let to = scale([s[TOWARDS], s[TOWARDS + 1], s[TOWARDS + 2]], 1.0 / s[SUM]);
        let n = norm(scale([s[NORMAL], s[NORMAL + 1], s[NORMAL + 2]], 1.0 / s[SUM]));
        let side = scale(sub(to, scale(n, dot(n, to))), -self.pull * part);
        let groove = if self.brush.tool == Tool::Crease { deep * part * e * s[SUM].signum() } else { 0.0 };
        [side[0], side[1], side[2], groove]
    }

    fn brick(&self, vol: &Volume, cols: &Cols, k: [i32; 3]) -> Option<Brick> {
        let (b, band) = (&self.brush, band(self.brush.radius));
        if matches!(b.tool, Tool::Pinch | Tool::Crease) {
            let to: [(f64, f64); 4] = std::array::from_fn(|c| self.sums.range(k, PUSH + c));
            if to == [(0.0, 0.0); 4] || moves_far_off(vol, cols, k, &to, band) {
                return cols.before(vol, k).as_it_was();
            }
            return read_moved(vol, cols, k, &[0, 1, 2].map(|c| self.sums.read(k, PUSH + c)), &self.sums.read(k, DENT), band);
        }
        let before = cols.before(vol, k);
        let (was, sum) = (before.range(), self.sums.range(k, 0));
        if sum.0 == sum.1 && sum.0 == (if matches!(b.tool, Tool::Smooth | Tool::Flatten) { 1.0 } else { 0.0 }) {
            return before.as_it_was();
        }
        let size = b.feature();
        // noise's amplitude, and the values that rock at `x` m can have after a part `sum` of it is left
        let bent = |a: f64| a / (1.0 + a.abs() / (ROUGH * size));
        let left = |x: f64| (x * sum.0, x * sum.1);
        // bounds of the new values, to leave a brick far from the surface alone
        let to = match b.tool {
            Tool::Inflate => (was.0 - sum.1, was.1 - sum.0),
            Tool::Deflate => (was.0 + sum.0, was.1 + sum.1),
            Tool::Noise => {
                let a = bent(sum.0.abs().max(sum.1.abs()));
                (was.0 - a, was.1 + a)
            }
            Tool::Smooth => {
                let g = self.blur.as_ref().map_or(was, |g| g.nodes.range(k, 0));
                (was.0.min(g.0), was.1.max(g.1))
            }
            _ if self.wall.is_some() => {
                let w = self.wall.as_ref().expect("the wall");
                let (mid, half) = (w.off(vol.brick_mid(k)), vol.brick_rad());
                (was.0.min(mid - half), was.1.max(mid + half) + 0.25 * EDGE)
            }
            _ => {
                let (p, a, z) = (self.sums.range(k, PLANES), left(was.0), left(was.1));
                // (`param` takes at most a part `near` of the way more to the planes)
                let more = 1.0 / (1.0 - b.param.clamp(0.0, 0.5));
                ((p.0 * more).min(p.0) + a.0.min(a.1).min(0.0), (p.1 * more).max(p.1) + z.0.max(z.1).max(0.0))
            }
        };
        if far_off(was, to, band) {
            return before.as_it_was();
        }
        let q = before.samples();
        let old = metres(&q, self.vs);
        let mut sum = self.sums.read(k, 0);
        let mut planes = if b.tool == Tool::Flatten { self.sums.read(k, PLANES) } else { [0.0; B3] };
        let near = if b.tool == Tool::Flatten { b.param.clamp(0.0, 0.5) } else { 0.0 };
        if near > 0.0 {
            for (s, p) in sum.iter_mut().zip(&mut planes) {
                // (the planes' share is their mean times what is not left)
                *p /= 1.0 - near.min(*s);
                *s = ((*s - near) / (1.0 - near)).max(0.0);
            }
        }
        let mut v = [0.0; B3];
        match b.tool {
            Tool::Inflate => (0..B3).for_each(|i| v[i] = old[i] - sum[i]),
            Tool::Deflate => (0..B3).for_each(|i| v[i] = old[i] + sum[i]),
            Tool::Noise => {
                for i in 0..B3 {
                    let p = [k[0] * B + i as i32 % B, k[1] * B + i as i32 / B % B, k[2] * B + i as i32 / (B * B)].map(|c| c as f64 * self.vs);
                    let a = bent(sum[i]);
                    v[i] = if a != 0.0 { old[i] + a * noise3(scale(p, 1.0 / size), b.seed) } else { old[i] };
                }
            }
            Tool::Smooth => {
                let g = self.blur.as_ref().expect("smooth's blur").nodes.read(k, 0);
                (0..B3).for_each(|i| v[i] = g[i] + (old[i] - g[i]) * sum[i]);
            }
            Tool::Flatten if self.wall.is_some() => {
                let w = self.wall.as_ref().expect("the wall");
                for i in 0..B3 {
                    v[i] = old[i];
                    if sum[i] < 1.0 {
                        let p = [k[0] * B + i as i32 % B, k[1] * B + i as i32 / B % B, k[2] * B + i as i32 / (B * B)].map(|c| c as f64 * self.vs);
                        let t = w.step_at(self.vs, p, old[i]);
                        v[i] = t + (old[i] - t) * sum[i];
                    }
                }
            }
            _ => {
                let (cut, fill) = (b.flags & FLATTEN_CUT_ONLY != 0, b.flags & FLATTEN_FILL_ONLY != 0);
                for i in 0..B3 {
                    let t = planes[i] + old[i] * sum[i];
                    v[i] = if cut { t.max(old[i]) } else if fill { t.min(old[i]) } else { t };
                }
            }
        }
        for i in 0..B3 {
            v[i] = near_surface(old[i], v[i], band);
        }
        before.with(&q, &v)
    }
}

/// `max(a, b)`, the edge between the two taken off over `EDGE` m: a crest that sharp lies between the terrain mesh's cells and comes out as teeth.
fn blunt(a: f64, b: f64) -> f64 {
    let h = (EDGE - (a - b).abs()).max(0.0);
    a.max(b) + h * h / (4.0 * EDGE)
}

/// A wall: the plane that is to be its face.
struct Wall {
    /// The plane's unit normal, towards the open side, and its offset.
    n: [f64; 3],
    w: f64,
    /// The brush's radius (m).
    r: f64,
    /// Two directions in the plane.
    e: [[f64; 3]; 2],
    /// The field before the stroke `FILL` radii behind and a radius in front of the plane, at places on it as close as the samples: tiles of `SIDE`² cells with their
    /// far edges. It is the same for all samples on a line across the plane; looked up for each of them it made a step 30 times as slow.
    sides: FxMap<[i32; 2], Vec<[f64; 2]>>,
}

const SIDE: i32 = 16;

impl Wall {
    fn new(n: [f64; 3], w: f64, r: f64) -> Wall {
        let e = norm(cross(if n[1].abs() < 0.9 { [0.0, 1.0, 0.0] } else { [1.0, 0.0, 0.0] }, n));
        Wall { n, w, r, e: [e, cross(n, e)], sides: FxMap::default() }
    }

    /// How far `p` lies in front of the plane.
    fn off(&self, p: [f64; 3]) -> f64 {
        dot(self.n, p) - self.w
    }

    /// Look up what the bricks `keys` need.
    fn ready(&mut self, vol: &Volume, keys: &[[i32; 3]]) {
        let (vs, half) = (vol.vs, 0.5 * (B - 1) as f64 + 0.01);
        let mut need: FxSet<[i32; 2]> = FxSet::default();
        for &k in keys {
            let mid = vol.brick_mid(k);
            let [u, v] = self.e.map(|e| {
                let (m, h) = (dot(e, mid) / vs, half * e.iter().map(|c| c.abs()).sum::<f64>());
                [m - h, m + h].map(|x| fdiv(x.floor() as i32, SIDE))
            });
            need.extend((u[0]..=u[1]).flat_map(|i| (v[0]..=v[1]).map(move |j| [i, j])).filter(|t| !self.sides.contains_key(t)));
        }
        let make = |t: [i32; 2]| {
            let at = |i: i32, far: f64| -> [f64; 3] {
                let (u, v) = ((t[0] * SIDE + i % (SIDE + 1)) as f64 * vs, (t[1] * SIDE + i / (SIDE + 1)) as f64 * vs);
                std::array::from_fn(|c| self.e[0][c] * u + self.e[1][c] * v + self.n[c] * (self.w + far))
            };
            (0..(SIDE + 1).pow(2)).map(|i| [-FILL * self.r, self.r].map(|far| vol.field_before(at(i, far)))).collect::<Vec<_>>()
        };
        let made: Vec<_> = need.into_iter().collect::<Vec<_>>().into_par_iter().map(|t| (t, make(t))).collect();
        self.sides.extend(made);
    }

    /// The value at `p` (`old` before the stroke) of the step a wall makes: behind the plane there is rock where there was, or, as deep as `FILL`, where
    /// there is at that depth; in front of it where there was and a radius in front there is. So the ground above and below the face stays, and a gap no brush reaches across too.
    fn step_at(&self, vs: f64, p: [f64; 3], old: f64) -> f64 {
        let [u, v] = self.e.map(|e| dot(e, p) / vs);
        let (i, j) = (u.floor() as i32, v.floor() as i32);
        let (fu, fv) = (u - i as f64, v - j as f64);
        let t = &self.sides[&[fdiv(i, SIDE), fdiv(j, SIDE)]];
        let c = (i.rem_euclid(SIDE) + (SIDE + 1) * j.rem_euclid(SIDE)) as usize;
        let d = (SIDE + 1) as usize;
        let [back, front] = [0, 1].map(|s| (t[c][s] * (1.0 - fu) + t[c + 1][s] * fu) * (1.0 - fv) + (t[c + d][s] * (1.0 - fu) + t[c + d + 1][s] * fu) * fv);
        let d = self.off(p);
        blunt(d, if d > -FILL * self.r { back.min(old) } else { old }).min(front.max(old))
    }
}

/// The field before the stroke under one Gaussian, on a lattice of about a quarter of its spread, made where a brick asks for it.
struct Blur {
    nodes: Nodes,
    /// The kernel from its middle out, on the lattice.
    w: Vec<f64>,
}

impl Blur {
    fn new(sigma: f64, vs: f64) -> Blur {
        let st = stride(sigma, vs, 3.0);
        let s = sigma / (st as f64 * vs);
        let half = (3.0 * s).ceil() as usize;
        let mut w: Vec<f64> = (0..=half).map(|i| gauss(0.5 * (i as f64 / s).powi(2))).collect();
        let all = w[0] + 2.0 * w[1..].iter().sum::<f64>();
        w.iter_mut().for_each(|w| *w /= all);
        Blur { nodes: Nodes::new(st, vec![0.0]), w }
    }

    fn ready(&mut self, vol: &Volume, keys: &[[i32; 3]]) {
        let (w, st) = (&self.w, self.nodes.st);
        self.nodes.ready(vol, keys, 1, |at, v, from| {
            if from == 0 {
                blurred(vol, at.at, st, w, v);
            }
        });
    }
}

/// e^-x for x in 0..5 from products alone: the C library's `exp` may differ from PC to PC.
fn gauss(x: f64) -> f64 {
    let h = x / 1024.0;
    let mut e = 1.0 - h + 0.5 * h * h;
    for _ in 0..10 {
        e *= e;
    }
    e
}

/// The 8³ nodes from lattice sample `at` on: each the weighted mean over `w.len() - 1` nodes to every side, one axis after the other.
fn blurred(vol: &Volume, at: [i32; 3], st: i32, w: &[f64], out: &mut [f64]) {
    let half = w.len() - 1;
    let n = 8 + 2 * half;
    let raw = vol.gather_before(at.map(|a| a - half as i32 * st), [n; 3], st);
    let mean = |src: &[f64], dst: &mut [f64], row: usize| {
        // (rows of `row` values, one output row from the 2·half + 1 around it)
        for (o, dst) in dst.chunks_exact_mut(row).enumerate() {
            dst.fill(0.0);
            for i in 0..=2 * half {
                let w = w[i.abs_diff(half)];
                for (d, s) in dst.iter_mut().zip(&src[(o + i) * row..][..row]) {
                    *d += w * s;
                }
            }
        }
    };
    let qs = vol.vs / crate::Q;
    let all: Vec<f64> = raw.v.iter().map(|&q| q as f64 * qs).collect();
    let mut z = vec![0.0; 8 * n * n];
    mean(&all, &mut z, n * n);
    let mut y = [0.0; 8 * 64];
    let (mut ny, mut col, mut line) = (vec![0.0; 8 * n], vec![0.0; 8 * n], [0.0; 64]);
    for (z, y) in z.chunks_exact(n * n).zip(y.chunks_exact_mut(64)) {
        mean(z, &mut ny, n);
        // (x last: turned, so that its rows run along y)
        col.iter_mut().enumerate().for_each(|(i, c)| *c = ny[i % 8 * n + i / 8]);
        mean(&col, &mut line, 8);
        y.iter_mut().enumerate().for_each(|(i, v)| *v = line[i % 8 * 8 + i / 8]);
    }
    out.copy_from_slice(&y);
}
