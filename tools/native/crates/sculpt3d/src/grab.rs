//! Tools that move the rock: a sample reads the field before the stroke at the place its rock came from (`read_moved`; pinch and crease push it, `expose.rs`).
//!
//! Grab: the hand took hold at one point and is at another now; the way in between and the pace do not count, so going back gives the ground back exactly. The
//! rock is dragged along the straight line between the two by a ball that moves with the hand, and every sample is traced back through that, in steps short
//! enough that neighbours never pass each other: nothing tears. How far it moved depends on two numbers alone, how far beside the line it lies and how far along
//! it, so a small table (`Way`) holds it for the whole stroke, whatever the brush's size.
//!
//! With `param` = c > 0 the inner c metres of the ball are carried as they are, and the ball is not centred on the surface but beside it (`Hold`): pulled out, a ball
//! of rock under the surface, so that the horn it leaves is c thick to every side and ends in a dome, however long it gets; pushed in, a ball of air over it, so
//! that the pit has a round floor as wide. Without it (logs from before 2026-12-29) only the very middle goes the whole way: a long pull ends in a needle, which the
//! terrain mesh cannot hold in one piece.

use crate::brush::{falloff, Brush, Dab, Falloff, MAX_GRAB_STEPS};
use crate::nodes::{between, Trail};
use crate::volume::{Brick, Volume};
use crate::whole::{band, bounds, far_off, fits, metres, near_surface, soft, Change, Cols, Past};
use crate::{add, dot, fdiv, len, scale, sub, B, B3, V3};
use rayon::prelude::*;

/// How far neighbours may draw together in one step (1 = they meet).
const SQUEEZE: f64 = 0.375;
/// The largest core, in radii.
const MAX_CORE: f64 = 0.6;
/// How deep the ball's middle lies under the point held, in cores: a little less than one, so that the point is carried itself.
const SUNK: f64 = 0.9;
/// Rock less than this many cores thick is a body of its own.
const THIN: f64 = 4.0;
/// Entries of the table on a radius.
const FINE: usize = 32;

/// The falloff's slope, per radius, over its width: (how far out, the slope there).
pub(crate) fn slopes(b: &Brush) -> impl Iterator<Item = (f64, f64)> + '_ {
    let w = |i: usize| falloff(b.falloff, b.hardness, i as f64 / 64.0);
    (0..64).map(move |i| ((i as f64 + 0.5) / 64.0, (w(i) - w(i + 1)) * 64.0))
}

pub(crate) struct Grab {
    brush: Brush,
    vs: f64,
    /// Steps per radius of the way: at least four.
    pace: f64,
    /// Where the hand took hold.
    from: V3,
    /// The surface's normal there (the first point's).
    normal: V3,
    /// With a core: how it holds the rock there, once looked at.
    core: f64,
    hold: Option<Hold>,
    /// Its move since then: now, and as the bricks have it.
    d: V3,
    drawn: V3,
}

impl Grab {
    pub fn new(b: &Brush, vs: f64) -> Grab {
        // (a core leaves the falloff enough width to fade out without folding)
        let core = b.param.clamp(0.0, MAX_CORE * b.radius);
        let b = if core > 0.0 { soft(&Brush { hardness: core / b.radius, falloff: if b.falloff == Falloff::Constant { Falloff::Smooth } else { b.falloff }, ..*b }, vs, MAX_CORE) } else { soft(b, vs, 0.5) };
        let pace = (slopes(&b).map(|(_, s)| s).fold(0.0, f64::max) / SQUEEZE).max(4.0);
        Grab { brush: b, vs, pace, from: [0.0; 3], normal: [0.0, 1.0, 0.0], core, hold: None, d: [0.0; 3], drawn: [0.0; 3] }
    }

    /// Only the first and the last point are kept.
    pub fn take(&mut self, d: &Dab, dabs: &mut Vec<Dab>) -> Result<(), String> {
        let from = dabs.first().map_or(sub(d.p, d.d), |f| sub(f.p, f.d));
        let way = scale(sub(d.p, from), self.brush.strength.clamp(0.0, 1.0));
        let steps = self.steps(way);
        if steps > MAX_GRAB_STEPS as f64 {
            return Err(format!("grab: a move of {:.1} m is {steps} steps of at most a quarter radius; at most {MAX_GRAB_STEPS}", len(way)));
        }
        fits(&self.brush, self.vs, len(way))?;
        (self.from, self.d) = (from, way);
        self.normal = dabs.first().unwrap_or(d).normal();
        dabs.truncate(1);
        dabs.push(*d);
        Ok(())
    }

    fn steps(&self, way: V3) -> f64 {
        (len(way) / self.brush.radius * self.pace).ceil()
    }

    pub fn step(&mut self, vol: &Volume, cols: &mut Cols) -> Vec<Change> {
        if self.d == self.drawn {
            return Vec::new();
        }
        if self.core > 0.0 && self.hold.is_none() {
            self.hold = Some(Hold::new(vol, self.from, self.normal, self.core));
        }
        let from = |d: V3| self.hold.as_ref().map_or(self.from, |h| h.middle(d));
        let ways = Trail::of([self.drawn, self.d].iter().filter(|&&d| d != [0.0; 3]).map(|&d| (from(d), add(from(d), d))).collect());
        self.drawn = self.d;
        // (reading between the table's entries reaches half a cell farther than the ball)
        let keys = vol.bricks_near(&ways, 0..ways.segs.len(), self.brush.radius * (1.0 + 1.0 / FINE as f64));
        cols.ready(vol, &keys);
        let band = band(self.brush.radius);
        cols.unpack(vol, &keys, band);
        let way = (self.d != [0.0; 3]).then(|| Way::new(&self.brush, add(from(self.d), self.d), self.d, self.steps(self.d) as usize));
        vol.changes(&keys, |k| match way.as_ref().and_then(|w| w.moved(k, vol)) {
            Some(m) if !moves_far_off(vol, cols, k, &[bounds(&m[0]), bounds(&m[1]), bounds(&m[2]), (0.0, 0.0)], band) => read_moved(vol, cols, k, &m, &[0.0; B3], band),
            _ => vol.brick_before(&k).cloned(),
        })
    }
}

/// How a ball with a core of `core` m holds the rock at a point of the surface.
struct Hold {
    at: V3,
    n: V3,
    core: f64,
    /// How thick the rock under the point is, where it is a thin body (an arm, an arch) and not the ground.
    thick: Option<f64>,
}

impl Hold {
    fn new(vol: &Volume, at: V3, n: V3, core: f64) -> Hold {
        // (from a voxel under the surface on, to where the air starts again)
        let most = THIN * core;
        let depth = |i: usize| (i as f64 + 2.0) * vol.vs;
        let far = (0..).map(depth).take_while(|&t| t < most).find(|&t| vol.field_before(sub(at, scale(n, t))) > 0.0);
        Hold { at, n, core, thick: far }
    }

    /// The ball's middle before a move by `d`.
    fn middle(&self, d: V3) -> V3 {
        // 1 = pulled out, −1 = pushed in; along the surface, in between
        let out = (3.0 * dot(d, self.n) / len(d).max(1e-9)).clamp(-1.0, 1.0);
        let deep = match self.thick {
            None => SUNK * self.core * out,
            // the whole body goes along; pulled out, the ball sits higher in it: behind it there must be rock for the horn
            Some(t) => {
                let (mid, high) = (0.5 * t, (t - self.core - 1.0).clamp(0.0, SUNK * self.core));
                mid + (high - mid) * out.max(0.0)
            }
        };
        sub(self.at, scale(self.n, deep))
    }
}

/// How far the rock at a place has come (m) when the hand has gone straight to `at`: entry (i, j) of the table lies j cells beside the line and i cells along it.
struct Way {
    at: V3,
    dir: V3,
    cell: f64,
    /// Along the line: the first entry, counted from the hand, and how many.
    first: i32,
    n: usize,
    /// Rows of `n`, one per cell away from the line, the first one cell on its other side.
    t: Vec<f64>,
}

impl Way {
    fn new(b: &Brush, at: V3, d: V3, steps: usize) -> Way {
        let (r, l) = (b.radius, len(d));
        let (cell, h) = (r / FINE as f64, l / steps as f64);
        let first = -((l + r) / cell).ceil() as i32 - 2;
        let n = (FINE as i32 + 3 - first) as usize;
        let mut t = vec![0.0; n * (FINE + 4)];
        t.par_chunks_mut(8).enumerate().for_each(|(c, out)| {
            // eight entries at once: how far beside the line (squared), how far along it
            let aside: [f64; 8] = std::array::from_fn(|i| (((c * 8 + i) / n) as f64 - 1.0) * cell).map(|a| a * a);
            let mut x: [f64; 8] = std::array::from_fn(|i| (first + ((c * 8 + i) % n) as i32) as f64 * cell);
            let mut gone = [0.0; 8];
            // seen from the hand on its way back: the rock comes past by a step less what the hand takes along (the midpoint rule)
            let w = |x: f64, a: f64| falloff(b.falloff, b.hardness, (a + x * x).sqrt() / r);
            for _ in 0..steps {
                for i in 0..8 {
                    let g = h * w(x[i] + 0.5 * h * (1.0 - w(x[i], aside[i])), aside[i]);
                    gone[i] += g;
                    x[i] += h - g;
                }
            }
            out.copy_from_slice(&gone[..out.len()]);
        });
        Way { at, dir: scale(d, 1.0 / l), cell, first, n, t }
    }

    /// Where the rock of each sample of brick `k` came from (− the sample, m). None: all of it is where it was.
    fn moved(&self, k: [i32; 3], vol: &Volume) -> Option<[[f64; B3]; 3]> {
        let mut gone = [0.0; B3];
        for (row, gone) in gone.chunks_exact_mut(8).enumerate() {
            let p = |x: usize| sub(scale([k[0] * B + x as i32, k[1] * B + row as i32 % B, k[2] * B + row as i32 / B].map(|c| c as f64), vol.vs), self.at);
            let (mut along, mut aside) = ([0.0; 8], [0.0; 8]);
            for x in 0..8 {
                let (p, l) = (p(x), dot(p(x), self.dir));
                (along[x], aside[x]) = (l / self.cell, (dot(p, p) - l * l).max(0.0).sqrt() / self.cell);
            }
            for x in 0..8 {
                let ((i, wi), (j, wj)) = (between(along[x]), between(aside[x]));
                let i = i - self.first;
                if j <= FINE as i32 && i >= 0 && i as usize + 3 <= self.n {
                    let t = &self.t[(j + 1) as usize * self.n + i as usize..][..2 * self.n + 3];
                    let at = |row: usize| t[row * self.n] * wi[0] + t[row * self.n + 1] * wi[1] + t[row * self.n + 2] * wi[2];
                    gone[x] = at(0) * wj[0] + at(1) * wj[1] + at(2) * wj[2];
                }
            }
        }
        (gone != [0.0; B3]).then(|| std::array::from_fn(|c| gone.map(|g| -g * self.dir[c])))
    }
}

/// Whether brick `k` lies far from the surface and takes its rock from bricks that do: it stays. `to` = the bounds of its samples' ways along x, y and z, and of what
/// is added to them (m).
pub(crate) fn moves_far_off(vol: &Volume, cols: &Cols, k: [i32; 3], to: &[(f64, f64); 4], band: f64) -> bool {
    let was = cols.before(vol, k).range();
    if was.0 < band && was.1 > -band {
        return false;
    }
    let lo: [i32; 3] = std::array::from_fn(|c| fdiv(((k[c] * B) as f64 + to[c].0 / vol.vs).floor() as i32, B));
    let hi: [i32; 3] = std::array::from_fn(|c| fdiv(((k[c] * B + B) as f64 + to[c].1 / vol.vs).ceil() as i32, B));
    let mut from = (lo[0]..=hi[0]).flat_map(|x| (lo[1]..=hi[1]).flat_map(move |y| (lo[2]..=hi[2]).map(move |z| [x, y, z])));
    from.all(|f| {
        let b = cols.before(vol, f).range();
        far_off(was, (b.0 + to[3].0, b.1 + to[3].1), band)
    })
}

/// Brick `k` with every sample reading the field before the stroke at its place + `m` (m), plus `dent`.
pub(crate) fn read_moved(vol: &Volume, cols: &Cols, k: [i32; 3], m: &[[f64; B3]; 3], dent: &[f64; B3], band: f64) -> Option<Brick> {
    let (before, vs) = (cols.before(vol, k), vol.vs);
    let q = before.samples();
    let old = metres(&q, vs);
    let (mut past, mut v) = (Past::of(|k| cols.samples(vol, k)), old);
    for (i, v) in v.iter_mut().enumerate() {
        let l = [k[0] * B + i as i32 % B, k[1] * B + i as i32 / B % B, k[2] * B + i as i32 / (B * B)];
        let to = m.each_ref().map(|m| m[i]);
        if to != [0.0; 3] || dent[i] != 0.0 {
            *v = near_surface(old[i], past.at(std::array::from_fn(|c| l[c] as f64 + to[c] / vs)) * (vs / crate::Q) + dent[i], band);
        }
    }
    before.with(&q, &v)
}
