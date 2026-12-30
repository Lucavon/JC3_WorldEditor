//! The sculpt mesher's layers high over the ground (`sculpt.rs`): where rock stands or hangs more than `HIGH` m over the ground, the layers above the ground's own
//! two turn level instead of leaning with the ground below them.
//!
//! The cells of `sculpt.rs` are index-regular and sheared by the ground, so the plain ground is exactly layer -1 and the sculpt stitches to the height field.
//! Far over the ground that shear only harms: over a cliff of slope 2.5 a 2 m layer climbs 10 m from one 4 m column to the next, two neighbouring columns of a
//! level arm 8 m thick share no layer inside the rock, and the arm fell apart into one shard per column.
//!
//! Levels -1 and 0 (1 m under and over the ground) stay as they are. Each column's higher levels follow one slowly varying stack of targets,
//! `base(c) + 2 (k - 1)`: `base` is the lowest sculpted surface along the sculpt around the column, `SLOPE` higher per metre on the way there (`bases`), however far
//! that is: with a limit, a bridge 80 m over a small bump tore where the bump went out of sight. A column may jump to its targets through empty air, waits for them
//! in hair-thin layers where nothing is near, and moves 0.75 .. 4 m a layer where a surface is. Everything comes from world data around the column (`reach`), so both
//! patches of a border build the same levels; a column without high rock within `WINDOW` cells keeps the ground's layers bit for bit.

use crate::sculpt::{CELL, LAYER};
use jc3_core::memo;
use jc3_core::solid::Solid;
use jc3_core::HeightSampler;
use rayon::prelude::*;
use std::cmp::Reverse;
use std::collections::BinaryHeap;
use std::sync::Arc;

/// Rock this far over the ground (m) turns the layers around it level; lower sculpts keep the ground's layers.
pub const HIGH: f64 = 7.0;
/// How far around high rock the columns leave the ground's layers, in cells.
const WINDOW: i64 = 10;
/// The columns this close to a sculpted one (cells) belong to the sculpt: every column `sculpt.rs` samples does (its cells' MARGIN and a cell).
const EDGE: i64 = 2;
/// What a column's levels depend on at least (m around it): the window and the surfaces' own neighbours (`reach`: the lower rock further out).
const NEAR: f64 = (WINDOW as f64 + 2.0) * CELL;
/// The steepest the levels lean (m per m): 3.2 m over a cell, so rock as thick as the extrude brush's least arm (7 m) still shares a level between two columns.
/// (This and the layers' thickness: chosen on 1200 random arms over slopes 1 .. 3, `sculpt3d/tests/extrude.rs`. The ground's layers tore 106 of them, these 4.)
const SLOPE: f64 = 0.8;
/// The thinnest and the thickest layer where a surface is (m).
const THIN: f64 = 0.75;
const THICK: f64 = 4.0;
/// The layers of a column waiting for its neighbours' levels where no surface is near (m).
const WAIT: f64 = 0.05;
/// A step of `SLOPE` to the next column and to the one across the corner, in 1/1024 m: whole numbers, so a way's sum does not depend on where it was begun.
const UNIT: f64 = 1024.0;
const STEP: i64 = (SLOPE * CELL * UNIT) as i64;
const STEP_ACROSS: i64 = (SLOPE * CELL * std::f64::consts::SQRT_2 * UNIT) as i64;
/// More levels than any sculpt needs (the 65 km world is 2 km high): a guard, not a limit.
const MAX_LEVELS: usize = 4096;

/// The levels of a patch's node columns (`nn` x `nn`, the grid of `sculpt.rs`).
pub struct HighFrame {
    nn: usize,
    /// Per node column: does it leave the ground's layers?
    on: Vec<bool>,
    /// Per node column: the heights of the levels 1 ..= n.
    y: Vec<f64>,
    n: usize,
}

/// One node column of the solid: its ground and the field at whole metres over it (empty: never sculpted).
#[derive(Clone, Default)]
struct Col {
    g: f64,
    y0: i64,
    f: Arc<Vec<f32>>,
}

impl Col {
    #[inline(always)]
    fn rock(&self, y: i64) -> bool {
        let i = y - self.y0;
        if i >= 0 && (i as usize) < self.f.len() {
            self.f[i as usize] <= 0.0
        } else {
            y as f64 <= self.g
        }
    }
    fn top(&self) -> i64 {
        self.y0 + self.f.len() as i64
    }
}

/// Where a column's layers must resolve a surface: whole metres `y0 ..`, true = its own surface or one between it and a neighbour column.
#[derive(Clone, Default)]
struct Events {
    y0: i64,
    at: Vec<bool>,
    /// The lowest surface (m), infinite without one.
    low: f64,
    /// A neighbour is sculpted below this column's ground: the surface between them starts at the ground.
    from_ground: bool,
}

impl Events {
    /// The lowest surface at `y` or higher (m).
    fn next(&self, y: f64) -> f64 {
        let from = (y.floor() as i64 - self.y0).max(0) as usize;
        self.at.iter().skip(from).position(|&e| e).map_or(f64::INFINITY, |i| (self.y0 + (from + i) as i64) as f64)
    }
}

impl HighFrame {
    /// The levels over a patch's node columns, None when no rock stands `HIGH` over the ground within reach (every column keeps the ground's layers).
    /// `near` / `hn`: the columns next to the sculpt and their ground, `nn` a side, column (i, j) at (ox + 4 i - 2, oz + 4 j - 2).
    pub fn new(h: &HeightSampler<'_>, s: &dyn Solid, ox: f64, oz: f64, nn: usize, near: &[bool], hn: &[f64]) -> Option<HighFrame> {
        // node column (i, j) of the patch, i and j also outside 0 .. nn
        let xz = |i: i64, j: i64| (ox + CELL * i as f64 - CELL / 2.0, oz + CELL * j as f64 - CELL / 2.0);
        // the sculpted columns up to `pad` cells around the patch, in blocks of 8 so an empty part costs one question
        let sculpted = |pad: i64| -> Vec<(i64, i64)> {
            let (from, to) = (-pad, nn as i64 + pad);
            let blocks: Vec<(i64, i64)> = (from..to).step_by(8).flat_map(|j| (from..to).step_by(8).map(move |i| (i, j))).collect();
            blocks
                .par_iter()
                .flat_map_iter(|&(bi, bj)| {
                    let ((x0, z0), (x1, z1)) = (xz(bi, bj), xz(bi + 7, bj + 7));
                    let n = if s.changed(x0, z0, x1, z1) { 8 } else { 0 };
                    (bj..(bj + n).min(to)).flat_map(move |j| (bi..(bi + n).min(to)).map(move |i| (i, j)))
                })
                .filter(|&(i, j)| {
                    let (x, z) = xz(i, j);
                    s.changed(x, z, x, z)
                })
                .collect()
        };
        let bounds = s.bounds()?;
        let top = |x: f64, z: f64| s.top(x, z).map_or(bounds[4], |t| t.min(bounds[4]));
        let bottom = |x: f64, z: f64| s.bottom(x, z).map_or(bounds[1], |b| b.max(bounds[1]));
        // rock over HIGH anywhere the patch's columns look? (from the top down: the first rock ends the scan)
        let mine = sculpted(WINDOW + 1);
        let tall: Vec<bool> = mine
            .par_iter()
            .map(|&(i, j)| {
                let (x, z) = xz(i, j);
                let lo = (h.base_height(x, z) + HIGH).ceil() as i64;
                (lo..=top(x, z).ceil() as i64).rev().any(|y| s.dist([x, y as f64, z], h) <= 0.0)
            })
            .collect();
        if !tall.iter().any(|&t| t) {
            return None;
        }
        // how far out a surface can lie that sets a level here: `STEP` a cell up from it, still under the patch's highest rock
        let highest = mine.iter().map(|&(i, j)| xz(i, j)).map(|(x, z)| top(x, z)).fold(f64::MIN, f64::max) + 3.0;
        let cells = |low: f64| ((highest - low) / (SLOPE * CELL)).ceil().max(0.0) as i64;
        let pad = sculpted(cells(bounds[1] - 2.0) + 1)
            .iter()
            .filter_map(|&(i, j)| {
                let (x, z) = xz(i, j);
                let (out, far) = ((-i).max(-j).max(i + 1 - nn as i64).max(j + 1 - nn as i64), cells(bottom(x, z) - 2.0));
                (out <= far + 1).then_some(far)
            })
            .max()
            .unwrap_or(0)
            .max(WINDOW)
            + EDGE
            + 2;
        let m = nn as i64 + 2 * pad;
        let id = |i: i64, j: i64| ((j + pad) * m + i + pad) as usize;
        let cols = sculpted(pad);

        // the sculpted columns' fields, every other column's ground where it is next to one
        let mut grid: Vec<Col> = vec![Col { g: f64::NAN, y0: 0, f: Arc::default() }; (m * m) as usize];
        let made: Vec<Col> = cols
            .par_iter()
            .map(|&(i, j)| {
                let (x, z) = xz(i, j);
                let g = h.base_height(x, z);
                let y0 = ((g + 1.0).max(bottom(x, z) - 1.0)).floor() as i64;
                let y1 = top(x, z).ceil() as i64 + 1;
                let column = || -> Vec<f32> { (y0..=y1).map(|y| s.dist([x, y as f64, z], h) as f32).collect() };
                let f = match s.memo() {
                    Some(m) => m.keep([x, 0.0, z], [x.to_bits(), z.to_bits(), y0 as u64, y1 as u64].into_iter(), || (column(), memo::column(x, z))),
                    None => Arc::new(column()),
                };
                Col { g, y0, f }
            })
            .collect();
        for (&(i, j), c) in cols.iter().zip(made) {
            grid[id(i, j)] = c;
        }
        for &(i, j) in &cols {
            for (dj, di) in (-2i64..=2).flat_map(|dj| (-2i64..=2).map(move |di| (dj, di))) {
                let (a, b) = (i + di, j + dj);
                if (-pad..m - pad).contains(&a) && (-pad..m - pad).contains(&b) && grid[id(a, b)].g.is_nan() {
                    let (x, z) = xz(a, b);
                    grid[id(a, b)].g = h.base_height(x, z);
                }
            }
        }

        // the surfaces each column next to a sculpted one must resolve
        let mut next: Vec<(i64, i64)> = cols.iter().flat_map(|&(i, j)| (-1i64..=1).flat_map(move |dj| (-1i64..=1).map(move |di| (i + di, j + dj)))).collect();
        next.retain(|&(i, j)| i.min(j) > -pad && i.max(j) < m - pad - 1);
        next.sort_unstable();
        next.dedup();
        let ev: Vec<Events> = next.par_iter().map(|&(i, j)| events(&grid, m, i + pad, j + pad)).collect();
        let mut at: Vec<u32> = vec![u32::MAX; (m * m) as usize];
        for (n, &(i, j)) in next.iter().enumerate() {
            at[id(i, j)] = n as u32;
        }
        let mut is_tall = vec![false; (m * m) as usize];
        for (&(i, j), &t) in mine.iter().zip(&tall) {
            is_tall[id(i, j)] = t;
        }

        let base = bases(m, cols.iter().map(|&(i, j)| id(i, j)), next.iter().zip(&ev).map(|(&(i, j), e)| (id(i, j), e.low)));

        // per patch column: how much it leaves the ground's layers (1 within half the window of high rock, 0 at its end) and its lowest target
        let plan: Vec<Option<(f64, f64)>> = (0..nn * nn)
            .into_par_iter()
            .map(|c| {
                if !near[c] {
                    return None;
                }
                let (i, j) = ((c % nn) as i64, (c / nn) as i64);
                let (mut d2, mut peak) = (i64::MAX, f64::MIN);
                for dj in -WINDOW..=WINDOW {
                    for di in -WINDOW..=WINDOW {
                        let r2 = di * di + dj * dj;
                        if r2 > WINDOW * WINDOW {
                            continue;
                        }
                        let n = id(i + di, j + dj);
                        if is_tall[n] {
                            d2 = d2.min(r2);
                            peak = peak.max(grid[n].top() as f64);
                        }
                    }
                }
                if d2 == i64::MAX {
                    return None;
                }
                let w = WINDOW as f64;
                let a = ((w - (d2 as f64).sqrt()) / (w / 2.0)).clamp(0.0, 1.0);
                // (a column without a surface of its own may lie far from any along the sculpt: it needs no more than the high rock's top)
                let e = at[id(i, j)];
                let own = if e == u32::MAX { f64::INFINITY } else { ev[e as usize].low };
                let base = (base[id(i, j)] as f64 / UNIT).min(if own.is_finite() { own } else { peak });
                (a > 0.0).then_some((a, base + LAYER / 2.0))
            })
            .collect();

        // the levels, column by column, up past the highest surface
        let none = Events { low: f64::INFINITY, ..Default::default() };
        let made: Vec<Vec<f64>> = plan
            .par_iter()
            .enumerate()
            .map(|(c, p)| {
                let Some((a, base)) = *p else { return Vec::new() };
                let e = at[id((c % nn) as i64, (c / nn) as i64)];
                levels(hn[c], a, base, if e == u32::MAX { &none } else { &ev[e as usize] })
            })
            .collect();
        let n = made.iter().map(Vec::len).max().unwrap_or(0);
        if n == 0 {
            return None;
        }
        let on: Vec<bool> = plan.iter().map(Option::is_some).collect();
        let mut y = vec![0.0f64; nn * nn * n];
        for (c, l) in made.iter().enumerate() {
            let out = &mut y[c * n..(c + 1) * n];
            if !on[c] {
                for (k, v) in out.iter_mut().enumerate() {
                    *v = hn[c] + LAYER * (k + 1) as f64 + LAYER / 2.0;
                }
                continue;
            }
            // (a column done early goes on along its targets: nothing is up there, only the order of its levels counts)
            let mut last = hn[c] + LAYER / 2.0;
            for (k, v) in out.iter_mut().enumerate() {
                last = l.get(k).copied().unwrap_or_else(|| (plan[c].expect("on").1 + LAYER * k as f64).max(last + WAIT));
                *v = last;
            }
        }
        Some(HighFrame { nn, on, y, n })
    }

    /// A number for the levels: another frame of the same patch has another one.
    pub fn key(&self) -> u64 {
        let on = (0..self.on.len()).filter(|&c| self.on[c]); // (the other columns' levels are the ground's)
        memo::key_of([self.n as u64].into_iter().chain(on.flat_map(|c| [c as u64].into_iter().chain(self.y[c * self.n..(c + 1) * self.n].iter().map(|y| y.to_bits())))))
    }

    /// The highest level the frame holds.
    pub fn top(&self) -> i64 {
        self.n as i64
    }

    /// The height of level `k` >= 1 at node column `at`; None where the column keeps the ground's layers.
    #[inline(always)]
    pub fn level(&self, at: usize, k: i64) -> Option<f64> {
        (k >= 1 && self.on[at]).then(|| self.raw(at, k))
    }

    #[inline(always)]
    fn raw(&self, at: usize, k: i64) -> f64 {
        let n = self.n as i64;
        self.y[at * self.n + (k.min(n) - 1) as usize] + LAYER * (k - n).max(0) as f64
    }

    /// Level `k` >= 1 inside the cell between the node columns (i, j) and (i + 1, j + 1), at the fractions (u, v): bilinear. None where all four keep the
    /// ground's layers (they lean with the ground itself, not with its corners).
    #[inline]
    pub fn between(&self, i: usize, j: usize, u: f64, v: f64, k: i64) -> Option<f64> {
        let c = [j * self.nn + i, j * self.nn + i + 1, (j + 1) * self.nn + i, (j + 1) * self.nn + i + 1];
        if k < 1 || !c.iter().any(|&a| self.on[a]) {
            return None;
        }
        let y = c.map(|a| self.raw(a, k));
        Some((y[0] * (1.0 - u) + y[1] * u) * (1.0 - v) + (y[2] * (1.0 - u) + y[3] * u) * v)
    }
}

/// How far (m, x and z) from a change of the sculpt it can alter the meshes: `d` = the distance to the farthest rock that stands higher than the change's lowest
/// point (`rock_reach`), 0 when there is none.
pub fn reach(d: f64) -> f64 {
    NEAR + d
}

/// Can rock up to `top` (m), `d` m away from a change that reaches down to `low`, take its levels from there?
#[inline(always)]
pub fn rock_reach(low: f64, top: f64, d: f64) -> bool {
    low - 2.0 + SLOPE * (d - CELL) < top + 3.0
}

/// Per column of an `m` x `m` grid the lowest target of its levels (1/1024 m, i64::MAX: none): the lowest of the surfaces `low`, each `STEP` higher per column on
/// the shortest way to it over the sculpt (`cols` and the columns within EDGE of them). Along the sculpt and not across the open: only rock that hangs together has
/// to share its layers, and a sculpt beside it changes nothing.
fn bases(m: i64, cols: impl Iterator<Item = usize>, low: impl Iterator<Item = (usize, f64)>) -> Vec<i64> {
    let mut on = vec![false; (m * m) as usize];
    for c in cols {
        let (i, j) = (c as i64 % m, c as i64 / m);
        for b in (j - EDGE).max(0)..=(j + EDGE).min(m - 1) {
            on[(b * m + (i - EDGE).max(0)) as usize..=(b * m + (i + EDGE).min(m - 1)) as usize].fill(true);
        }
    }
    let mut base = vec![i64::MAX; (m * m) as usize];
    let mut open = BinaryHeap::new();
    for (c, y) in low.filter(|l| l.1.is_finite()) {
        base[c] = (y * UNIT).round() as i64;
        open.push(Reverse((base[c], c)));
    }
    while let Some(Reverse((y, c))) = open.pop() {
        if y > base[c] {
            continue;
        }
        let (i, j) = (c as i64 % m, c as i64 / m);
        for (di, dj) in (-1i64..=1).flat_map(|dj| (-1i64..=1).map(move |di| (di, dj))) {
            let (a, b) = (i + di, j + dj);
            let n = (b * m + a) as usize;
            let to = y + if di == 0 || dj == 0 { STEP } else { STEP_ACROSS };
            if (0..m).contains(&a) && (0..m).contains(&b) && on[n] && to < base[n] {
                base[n] = to;
                open.push(Reverse((to, n)));
            }
        }
    }
    base
}

/// The surfaces column (i, j) must resolve: its own crossings and the heights where it and one of its 8 neighbours differ, over both their grounds (the plain
/// ground's own steps between two columns are the ground layers' business).
fn events(grid: &[Col], m: i64, i: i64, j: i64) -> Events {
    let c = &grid[(j * m + i) as usize];
    let nb: Vec<&Col> = (-1i64..=1).flat_map(|dj| (-1i64..=1).map(move |di| (di, dj))).filter(|&d| d != (0, 0)).map(|(di, dj)| &grid[((j + dj) * m + i + di) as usize]).collect();
    let sculpted = || nb.iter().copied().chain([c]).filter(|c| !c.f.is_empty());
    let (Some(lo), Some(hi)) = (sculpted().map(|c| c.y0).min(), sculpted().map(Col::top).max()) else {
        return Events { low: f64::INFINITY, ..Default::default() };
    };
    let lo = lo.max(c.g.floor() as i64);
    let mut e = Events { y0: lo, at: vec![false; (hi - lo).max(0) as usize], low: f64::INFINITY, from_ground: false };
    for y in lo..hi {
        let r = c.rock(y);
        let own = y as f64 > c.g && r != c.rock(y + 1);
        let side = y as f64 > c.g && nb.iter().any(|n| y as f64 > n.g && n.rock(y) != r);
        if own || side {
            e.at[(y - lo) as usize] = true;
            if e.low.is_infinite() {
                // (a crossing of its own to a part of a metre, so the levels do not step with the samples)
                let k = y - c.y0;
                let part = if own && !side && k >= 0 && (k as usize) + 1 < c.f.len() {
                    let (a, b) = (c.f[k as usize] as f64, c.f[k as usize + 1] as f64);
                    if a == b { 0.0 } else { (a / (a - b)).clamp(0.0, 1.0) }
                } else {
                    0.0
                };
                e.low = y as f64 + part;
            }
        }
    }
    e.from_ground = nb.iter().any(|n| n.g < c.g && ((n.g + 1.0).ceil() as i64..=(c.g + LAYER).floor() as i64).any(|y| !n.f.is_empty() && n.rock(y)));
    e
}

/// The levels 1, 2, ... of a column over the ground `g`: `base`, `base + 2`, ... as far as its surfaces allow, blended by `a` into the ground's own layers.
fn levels(g: f64, a: f64, base: f64, e: &Events) -> Vec<f64> {
    let (thin, thick) = (LAYER + (THIN - LAYER) * a, LAYER + (THICK - LAYER) * a);
    let mut y = g + LAYER / 2.0;
    let mut out = Vec::new();
    let mut waiting = e.from_ground;
    while out.len() < MAX_LEVELS {
        let ahead = e.next(y - 1.0);
        let t = base + LAYER * out.len() as f64;
        waiting &= y > t;
        if ahead.is_infinite() && !waiting && y >= t - LAYER {
            break;
        }
        let at_surface = ahead <= y + thick || waiting;
        let lo = y + if at_surface { thin } else { WAIT };
        let hi = if at_surface { y + thick } else { ahead + 1.0 };
        y = t.clamp(lo, hi.max(lo));
        out.push(y);
    }
    out
}
