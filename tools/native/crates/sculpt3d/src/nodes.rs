//! What a whole stroke works with (`whole.rs`): the segments it is made of (`Trail`), and values on a lattice as coarse as the brush allows (`Nodes`).
//!
//! What a brush does changes over its radius, not from one sample to the next: a weight, the distance to the path or the way a point moved is worked out at every
//! `st`-th sample (`stride`) and read between them (`between`). A step then costs about the same for a brush of 16 m and one of 256 m, up to the bricks themselves.

use crate::brush::closest;
use crate::hash::{FxMap, FxSet};
use crate::volume::Volume;
use crate::whole::own_frame;
use crate::{add, fdiv, len, scale, sub, B, B3, V3};
use rayon::prelude::*;
use std::ops::Range;

pub(crate) type Seg = (V3, V3);

/// Distance from `p` to the segment a-b.
#[inline(always)]
pub(crate) fn seg_dist(p: V3, (a, b): Seg) -> f64 {
    len(sub(p, closest(p, a, b).0))
}

/// Segments in a row, with a ball round every `GROUP` of them: what lies near a point is found without asking each.
#[derive(Default)]
pub(crate) struct Trail {
    pub segs: Vec<Seg>,
    balls: Vec<(V3, f64)>,
}

const GROUP: usize = 16;

impl Trail {
    pub fn of(segs: Vec<Seg>) -> Trail {
        let mut t = Trail::default();
        t.replace(0, segs);
        t
    }

    /// Keep the first `keep` segments, then `tail`.
    pub fn replace(&mut self, keep: usize, tail: impl IntoIterator<Item = Seg>) {
        self.segs.truncate(keep);
        self.segs.extend(tail);
        self.balls.truncate(keep / GROUP);
        for g in self.segs[self.balls.len() * GROUP..].chunks(GROUP) {
            let ends = || g.iter().flat_map(|s| [s.0, s.1]);
            let lo: V3 = std::array::from_fn(|c| ends().map(|p| p[c]).fold(f64::INFINITY, f64::min));
            let hi: V3 = std::array::from_fn(|c| ends().map(|p| p[c]).fold(f64::NEG_INFINITY, f64::max));
            let mid = scale(add(lo, hi), 0.5);
            self.balls.push((mid, ends().map(|p| len(sub(p, mid))).fold(0.0, f64::max)));
        }
    }

    /// The segments of `range` within `lim` of `p`, in order: (index, distance).
    pub fn near(&self, range: Range<usize>, p: V3, lim: f64) -> impl Iterator<Item = (usize, f64)> + '_ {
        let (from, to) = (range.start, range.end);
        (from / GROUP..to.div_ceil(GROUP)).filter(move |&g| len(sub(p, self.balls[g].0)) <= lim + self.balls[g].1).flat_map(move |g| {
            (from.max(g * GROUP)..to.min((g + 1) * GROUP)).map(move |i| (i, seg_dist(p, self.segs[i]))).filter(move |&(_, d)| d <= lim)
        })
    }
}

impl Volume {
    /// The bricks with a sample within `r` of a segment of `range`, in order.
    pub(crate) fn bricks_near(&self, t: &Trail, range: Range<usize>, r: f64) -> Vec<[i32; 3]> {
        let diag = self.brick_rad();
        let mut slabs = Vec::new(); // (a group's segments, the brick box round them, one layer in x)
        for g in range.start / GROUP..range.end.div_ceil(GROUP) {
            let part = range.start.max(g * GROUP)..range.end.min((g + 1) * GROUP);
            let ends = || t.segs[part.clone()].iter().flat_map(|s| [s.0, s.1]);
            let lo: [i32; 3] = std::array::from_fn(|c| fdiv(((ends().map(|p| p[c]).fold(f64::INFINITY, f64::min) - r) / self.vs).floor() as i32, B));
            let hi: [i32; 3] = std::array::from_fn(|c| fdiv(((ends().map(|p| p[c]).fold(f64::NEG_INFINITY, f64::max) + r) / self.vs).ceil() as i32, B));
            slabs.extend((lo[0]..=hi[0]).map(|bx| (part.clone(), lo, hi, bx)));
        }
        let mut keys: Vec<[i32; 3]> = slabs
            .into_par_iter()
            .flat_map_iter(|(part, lo, hi, bx)| {
                (lo[1]..=hi[1]).flat_map(move |by| (lo[2]..=hi[2]).map(move |bz| [bx, by, bz])).filter(move |&k| {
                    let mid = self.brick_mid(k);
                    t.segs[part.clone()].iter().any(|&s| seg_dist(mid, s) <= r + diag)
                })
            })
            .collect();
        keys.par_sort_unstable();
        keys.dedup();
        keys
    }

    /// The middle of a brick's samples, and how far the farthest lies from it.
    pub(crate) fn brick_mid(&self, k: [i32; 3]) -> V3 {
        k.map(|c| ((c * B) as f64 + 0.5 * (B - 1) as f64) * self.vs)
    }

    pub(crate) fn brick_rad(&self) -> f64 {
        0.5 * self.vs * (B - 1) as f64 * 3f64.sqrt() + 1e-6
    }
}

/// The lattice step (samples, a power of two) that gives a brush at least `per` nodes on its radius.
pub(crate) fn stride(radius: f64, vs: f64, per: f64) -> i32 {
    let mut st = 1;
    while (2 * st) as f64 * vs * per <= radius && st < 64 {
        st *= 2;
    }
    st
}

/// Reading a lattice at `u` (in steps): the first of three nodes and their weights, the quadratic B-spline. Unlike a straight line from node to node it leaves no
/// crease along the lattice, and it never goes past the nodes' values.
#[inline(always)]
pub(crate) fn between(u: f64) -> (i32, V3) {
    let n = (u + 0.5).floor();
    let f = u - n;
    (n as i32 - 1, [0.5 * (0.5 - f) * (0.5 - f), 0.75 - f * f, 0.5 * (0.5 + f) * (0.5 + f)])
}

/// Memory of one `Nodes`: past it the tiles the current step does not need go (they are made again when asked for).
const MEMORY: usize = 64 << 20;

/// Values at the lattice points (i, j, k)·st, in tiles of 8³ nodes: `init.len()` channels, channel c of node (x, y, z) at `512 c + x + 8 y + 64 z`.
pub(crate) struct Nodes {
    pub st: i32,
    /// What a channel holds before anything was put in.
    init: Vec<f64>,
    tiles: FxMap<[i32; 3], Tile>,
    step: u32,
}

struct Tile {
    /// How many of the stroke's segments are in it.
    upto: usize,
    used: u32,
    v: Vec<f64>,
}

/// A tile's place in the world.
pub(crate) struct Place {
    /// Lattice sample of its first node.
    pub at: [i32; 3],
    /// World coordinates of its nodes along x, y and z.
    pub x: [[f64; 8]; 3],
    pub mid: V3,
    /// The farthest node from `mid` (m).
    pub rad: f64,
}

impl Nodes {
    pub fn new(st: i32, init: Vec<f64>) -> Nodes {
        Nodes { st, init, tiles: FxMap::default(), step: 0 }
    }

    /// How far (m) a node may lie from a sample that is read from it.
    pub fn cell(&self, vs: f64) -> f64 {
        if self.st == 1 {
            0.0
        } else {
            1.5 * self.st as f64 * vs * 3f64.sqrt()
        }
    }

    /// The first node and how many a brick needs along one axis.
    #[inline]
    fn span(&self, b: i32) -> (i32, usize) {
        if self.st == 1 {
            return (b * B, 8);
        }
        let near = |i: i32| fdiv(2 * i + self.st, 2 * self.st);
        let lo = near(b * B) - 1;
        (lo, (near(b * B + B - 1) + 2 - lo) as usize)
    }

    /// `keys` in lots whose tiles fit in `MEMORY`.
    pub fn lots<'a>(&self, keys: &'a [[i32; 3]]) -> impl Iterator<Item = &'a [[i32; 3]]> {
        let most = MEMORY / (self.init.len() * B3 * 8);
        keys.chunks(most * self.st.pow(3).min(64) as usize)
    }

    /// Make the tiles that the bricks `keys` read hold the first `upto` segments: `fill(place, values, from)` puts the ones from `from` on in.
    pub fn ready(&mut self, vol: &Volume, keys: &[[i32; 3]], upto: usize, fill: impl Fn(&Place, &mut [f64], usize) + Sync) {
        self.step += 1;
        let mut need: FxSet<[i32; 3]> = FxSet::default();
        let mut last = [[1, 0]; 3]; // (keys in order: neighbours mostly need the same tiles)
        for k in keys {
            let t = k.map(|c| {
                let (n, m) = self.span(c);
                [fdiv(n, 8), fdiv(n + m as i32 - 1, 8)]
            });
            if t != last {
                last = t;
                for x in t[0][0]..=t[0][1] {
                    for y in t[1][0]..=t[1][1] {
                        need.extend((t[2][0]..=t[2][1]).map(|z| [x, y, z]));
                    }
                }
            }
        }
        let mut got: Vec<([i32; 3], Tile)> = need
            .into_iter()
            .map(|k| {
                let new = || Tile { upto: 0, used: 0, v: Vec::new() };
                (k, self.tiles.remove(&k).unwrap_or_else(new))
            })
            .collect();
        let (st, step, vs) = (self.st, self.step, vol.vs);
        got.par_iter_mut().for_each(|(k, t)| {
            if t.v.is_empty() {
                t.v = self.init.iter().flat_map(|&v| std::iter::repeat_n(v, B3)).collect();
            }
            let at = k.map(|c| c * 8 * st);
            let x = at.map(|a| std::array::from_fn(|i| (a + i as i32 * st) as f64 * vs));
            let half = 3.5 * st as f64 * vs;
            let place = Place { at, x, mid: std::array::from_fn(|c| x[c][0] + half), rad: half * 3f64.sqrt() + 1e-6 };
            own_frame(&|v: &mut [f64]| fill(&place, v, t.upto), &mut t.v[..]);
            (t.upto, t.used) = (upto, step);
        });
        self.tiles.extend(got);
        if self.tiles.len() * self.init.len() * B3 * 8 > MEMORY {
            self.tiles.retain(|_, t| t.used == step);
        }
    }

    /// The nodes of channel `ch` round brick `k`, and how many along an axis.
    fn around(&self, k: [i32; 3], ch: usize) -> ([f64; B3], usize) {
        let mut out = [self.init[ch]; B3];
        let ([(x0, n), (y0, _), (z0, _)], mut last) = (k.map(|c| self.span(c)), ([i32::MIN; 3], None));
        for z in 0..n {
            for y in 0..n {
                for x in 0..n {
                    let p = [x0 + x as i32, y0 + y as i32, z0 + z as i32];
                    let t = p.map(|c| fdiv(c, 8));
                    if t != last.0 {
                        last = (t, self.tiles.get(&t));
                    }
                    if let Some(t) = last.1 {
                        let i = p.map(|c| c.rem_euclid(8) as usize);
                        out[(z * n + y) * n + x] = t.v[ch * B3 + i[0] + 8 * i[1] + 64 * i[2]];
                    }
                }
            }
        }
        (out, n)
    }

    /// The least and the greatest value channel `ch` takes in brick `k`.
    pub fn range(&self, k: [i32; 3], ch: usize) -> (f64, f64) {
        let (v, n) = self.around(k, ch);
        v[..n * n * n].iter().fold((f64::INFINITY, f64::NEG_INFINITY), |(lo, hi), &v| (lo.min(v), hi.max(v)))
    }

    /// Channel `ch` at the samples of brick `k`.
    pub fn read(&self, k: [i32; 3], ch: usize) -> [f64; B3] {
        let st = self.st;
        if st == 1 {
            return self.tiles.get(&k).map_or([self.init[ch]; B3], |t| t.v[ch * B3..][..B3].try_into().expect("a tile's channel"));
        }
        let (v, n) = self.around(k, ch);
        // along x, then y, then z
        let step = |b: i32| -> [(usize, V3); 8] {
            let lo = self.span(b).0;
            std::array::from_fn(|i| {
                let (n, w) = between((b * B + i as i32) as f64 / st as f64);
                ((n - lo) as usize, w)
            })
        };
        let (sx, sy, sz) = (step(k[0]), step(k[1]), step(k[2]));
        let (mut a, mut b, mut out) = ([0.0; 7 * 7 * 8], [0.0; 7 * 8 * 8], [0.0; B3]);
        for row in 0..n * n {
            for (x, &(i, w)) in sx.iter().enumerate() {
                let v = &v[row * n + i..][..3];
                a[row * 8 + x] = v[0] * w[0] + v[1] * w[1] + v[2] * w[2];
            }
        }
        for z in 0..n {
            for (y, &(i, w)) in sy.iter().enumerate() {
                let a = &a[(z * n + i) * 8..][..24];
                for x in 0..8 {
                    b[(z * 8 + y) * 8 + x] = a[x] * w[0] + a[8 + x] * w[1] + a[16 + x] * w[2];
                }
            }
        }
        for (z, &(i, w)) in sz.iter().enumerate() {
            let b = &b[i * 64..][..192];
            for x in 0..64 {
                out[z * 64 + x] = b[x] * w[0] + b[64 + x] * w[1] + b[128 + x] * w[2];
            }
        }
        out
    }
}
