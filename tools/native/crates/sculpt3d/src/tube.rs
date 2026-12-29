//! The tools that are a tube: the stroke only records the path of a ball, and the rock is a function of the whole path, joined to the field **as it was before the
//! stroke**. Dab by dab such a stroke chases its own growing surface and comes out thin, lumpy and dependent on the frame rate.
//!
//! * The path (`path_of`): the dabs' points joined by straight lines, resampled every quarter radius and smoothed (`SMOOTH` binomial passes, the ends stay). How
//!   densely the hand's path was sampled does not matter, a shake shorter than half a radius goes.
//! * Rock along it (extrude, fill): `smin(before, distance to the path - radius, blend)`. Air along it (dig, tunnel): the same with rock and air swapped. A tunnel
//!   has a flat floor `param` radii below the path. The path's height there is a mean over its parts, the near ones counting by far the most: where the path comes
//!   back at another height one floor runs over into the other.
//! * `blend`, the width at the root or rim: `param` in metres for extrude and dig (0 = half the radius), from the hardness for fill and tunnel as those tools had
//!   it. `strength` does nothing here (the caller sets the points' height or the pace with it).
//! * A step rebuilds the path's end, as far back as the smoothing reaches. The distance to the part that no later point can move is kept (`Nodes`), so scrubbing
//!   over the same place for minutes costs no more than the first pass.

use crate::brush::{closest, smin, Brush, Dab, Tool, MAX_DAB_BRICKS};
use crate::nodes::{stride, Nodes, Place, Seg, Trail};
use crate::volume::{Brick, Volume};
use crate::whole::{band, far_off, fits, metres, near_surface, too_long, Change, Cols, MAX_PATH};
use crate::{add, len, scale, sub, B, B3, V3};

/// Smoothing passes over the resampled path: a spread of half a radius.
const SMOOTH: usize = 8;
/// The field round the tube is written at least this far out of it (m), so the mesher's normals read the tube and not the ground's distance.
const SKIN: f64 = 2.0;
/// The widest blend (m; not extrude's). The field stops at 64 m: near that, deep rock would look close enough to the tube to be blended with it.
const MAX_BLEND: f64 = 48.0;
/// The squared distance (m²) of a node with no segment near it.
const FAR: f64 = 1e12;

/// The blend width at the root or rim (m).
pub fn blend(b: &Brush) -> f64 {
    let soft = b.radius * (1.0 - b.hardness.clamp(0.0, 1.0));
    match b.tool {
        Tool::Fill => (0.5 * soft).min(MAX_BLEND),
        Tool::Tunnel => (0.25 * soft).min(MAX_BLEND),
        Tool::Dig if b.param > 0.0 => b.param.min(b.radius).min(MAX_BLEND),
        Tool::Dig => (0.5 * b.radius).min(MAX_BLEND),
        _ if b.param > 0.0 => b.param,
        _ => 0.5 * b.radius,
    }
}

/// How far from its path a stroke may change the field (m).
pub fn reach(b: &Brush) -> f64 {
    b.radius + blend(b).max(SKIN)
}

/// The ball's path: the points resampled every quarter radius along their lines, then smoothed with the ends kept.
pub fn path_of(dabs: &[Dab], radius: f64) -> Vec<V3> {
    let Some(first) = dabs.first() else { return Vec::new() };
    let step = radius * 0.25;
    let mut p = vec![first.p];
    let mut gone = 0.0; // from the last sample to the current point, along the lines
    for w in dabs.windows(2) {
        let (a, b) = (w[0].p, w[1].p);
        let l = len(sub(b, a));
        let mut t = step - gone;
        while t < l {
            p.push(add(a, scale(sub(b, a), t / l)));
            t += step;
        }
        gone = l - (t - step);
    }
    let last = dabs[dabs.len() - 1].p;
    if last != p[p.len() - 1] {
        p.push(last);
    }
    let n = p.len();
    for _ in 0..SMOOTH {
        let q = p.clone();
        for i in 1..n.saturating_sub(1) {
            p[i] = std::array::from_fn(|c| 0.25 * q[i - 1][c] + 0.5 * q[i][c] + 0.25 * q[i + 1][c]);
        }
    }
    p
}

fn segments(path: &[V3]) -> Vec<Seg> {
    match path {
        [] => Vec::new(),
        [p] => vec![(*p, *p)],
        _ => path.windows(2).map(|w| (w[0], w[1])).collect(),
    }
}

/// A tube stroke being drawn.
pub(crate) struct Tube {
    brush: Brush,
    vs: f64,
    /// The length of the recorded points' lines (m).
    len: f64,
    path: Vec<V3>,
    trail: Trail,
    /// The distance to the path, squared over the segments that are final and plain over all; with a floor also the path's height, as weights and weighted sums.
    near: Nodes,
}

/// `Tube::near`'s channels.
const FINAL: usize = 0;
const ALL: usize = 1;
const WEIGHT: usize = 2; // + FINAL, + ALL
const HEIGHT: usize = 4; // .. (the sum over the final ones, the mean over all)

impl Tube {
    pub fn new(b: &Brush, vs: f64) -> Tube {
        // (extrude keeps the exact distance at every sample: its logs are older than the coarser lattice)
        let st = if b.tool == Tool::Extrude { 1 } else { stride(b.radius, vs, 16.0) };
        let init = if b.tool == Tool::Tunnel && b.param > 0.0 { vec![FAR, FAR, 0.0, 0.0, 0.0, 0.0] } else { vec![FAR; 2] };
        Tube { brush: *b, vs, len: 0.0, path: Vec::new(), trail: Trail::default(), near: Nodes::new(st, init) }
    }

    pub fn take(&mut self, d: &Dab, dabs: &mut Vec<Dab>) -> Result<(), String> {
        let b = &self.brush;
        let l = self.len + dabs.last().map_or(0.0, |a| len(sub(d.p, a.p)));
        if b.tool == Tool::Extrude {
            let side = (2.0 * reach(b) / (self.vs * B as f64)).ceil() + 1.0;
            if side.powi(3) > MAX_DAB_BRICKS as f64 {
                return Err(format!("extrude: radius {} m is too large", b.radius));
            }
            if l > MAX_PATH {
                return Err(too_long(b, l));
            }
        } else {
            fits(b, self.vs, l)?;
        }
        self.len = l;
        dabs.push(*d);
        Ok(())
    }

    pub fn step(&mut self, vol: &Volume, cols: &mut Cols, dabs: &[Dab]) -> Vec<Change> {
        let r = reach(&self.brush);
        let old = std::mem::replace(&mut self.path, path_of(dabs, self.brush.radius));
        // what changed: both paths from their first different point on (a single point is a segment of its own)
        let same = old.iter().zip(&self.path).take_while(|(a, b)| a == b).count();
        if same == old.len() && same == self.path.len() {
            return Vec::new();
        }
        let from = same.saturating_sub(1);
        let moved: Vec<Seg> = [&old, &self.path].into_iter().flat_map(|p| segments(&p[from.min(p.len())..])).collect();
        let moved = Trail::of(moved);
        // a node sees the path up to `lim`, and a sample reads nodes up to a cell away: a brick farther out knows nothing of the change
        let cell = self.near.cell(self.vs);
        let lim = r + if self.floor().is_some() { 2.0 * cell } else { cell };
        let keys = vol.bricks_near(&moved, 0..moved.segs.len(), lim + cell);
        // no later point moves a smoothed one that is `SMOOTH` samples and the irregular last one away from the end
        let done = self.path.len().saturating_sub(SMOOTH + 2);
        self.trail.replace(from.min(self.trail.segs.len()), segments(&self.path).into_iter().skip(from));
        cols.ready(vol, &keys);
        let mut out = Vec::new();
        for lot in self.near.lots(&keys) {
            let (trail, radius) = (&self.trail, self.brush.radius);
            self.near.ready(vol, lot, done, |at, v, from| nearest(trail, from, done, lim, radius, at, v));
            out.extend(vol.changes(lot, |k| self.brick(vol, cols, k)));
        }
        out
    }

    /// A tunnel's floor: how far it lies below the path (m).
    fn floor(&self) -> Option<f64> {
        let b = &self.brush;
        (b.tool == Tool::Tunnel && b.param > 0.0).then(|| b.radius * b.param.min(1.0))
    }

    /// Brick `k` with the tube joined to what stood there before the stroke; that itself where the tube does not reach.
    fn brick(&self, vol: &Volume, cols: &Cols, k: [i32; 3]) -> Option<Brick> {
        let before = cols.before(vol, k);
        let (b, vs, floor) = (&self.brush, self.vs, self.floor());
        let (reach, k_blend) = (reach(b), blend(b));
        let (lo, hi) = self.near.range(k, ALL);
        if lo >= reach {
            return before.as_it_was();
        }
        let old = b.tool == Tool::Extrude;
        // rock along the path; the tools that cut it away work on the field with its sign turned
        let sign = if matches!(b.tool, Tool::Dig | Tool::Tunnel) { -1.0 } else { 1.0 };
        let (band, deep) = if old { (f64::INFINITY, f64::INFINITY) } else { (band(b.radius), band(b.radius)) };
        if !old {
            let (p, r) = (before.range(), b.radius);
            let was = if sign < 0.0 { (-p.1, -p.0) } else { p };
            let shape = ((lo - r).max(-deep), if floor.is_some() { f64::INFINITY } else { (hi - r).max(-deep) });
            if far_off(was, (was.0.min(shape.0) - 0.25 * k_blend, was.1.min(shape.1)), band) || was.1 + k_blend <= shape.0 {
                return before.as_it_was();
            }
            if shape.1 == -deep && was.0 >= k_blend - deep && was.0 >= 0.0 {
                return Some(Brick::Uniform(crate::ground::quant(-sign * deep, vs)));
            }
        }
        let q = before.samples();
        let m = metres(&q, vs);
        let d = self.near.read(k, ALL);
        let floor = floor.map(|f| (self.near.read(k, HEIGHT + ALL), f));
        let mut v = m;
        for i in 0..B3 {
            let mut shape = d[i] - b.radius;
            if let Some((y, f)) = &floor {
                shape = shape.max(y[i] - f - (k[1] * B + i as i32 / B % B) as f64 * vs);
            }
            let n = if old { smin(m[i], shape, k_blend) } else { near_surface(m[i], sign * smin(sign * m[i], shape.max(-deep), k_blend), band) };
            v[i] = if d[i] >= reach { m[i] } else { n };
        }
        before.with(&q, &v)
    }
}

/// Bring a tile up to date: segments `from..done` go into what is kept, then the rest of the path on top of that.
fn nearest(trail: &Trail, from: usize, done: usize, lim: f64, radius: f64, at: &Place, v: &mut [f64]) {
    let end = trail.segs.len();
    let done = done.min(end);
    let floor = v.len() > 2 * B3;
    let put = |v: &mut [f64], ch: usize, range: std::ops::Range<usize>, mut least: f64| -> f64 {
        least = trail.near(range.clone(), at.mid, lim + at.rad).map(|(_, d)| d).fold(least, f64::min);
        // (a segment farther from the tile's middle than the nearest one by more than its width is no node's nearest; the floor's mean takes them all)
        let near = if floor { f64::INFINITY } else { least + 2.0 * at.rad };
        for (i, _) in trail.near(range, at.mid, (lim + at.rad).min(near)) {
            if floor {
                add_seg::<true>(trail.segs[i], radius, lim, at, v, ch);
            } else {
                add_seg::<false>(trail.segs[i], radius, lim, at, v, ch);
            }
        }
        least
    };
    let least = put(v, FINAL, from.min(done)..done, f64::INFINITY);
    for c in (0..v.len() / B3).step_by(2) {
        v.copy_within((c + FINAL) * B3..(c + FINAL + 1) * B3, (c + ALL) * B3);
    }
    put(v, ALL, done..end, least);
    v[ALL * B3..][..B3].iter_mut().for_each(|d| *d = d.sqrt());
    if floor {
        let (w, y) = v[(WEIGHT + ALL) * B3..].split_at_mut(HEIGHT * B3 - WEIGHT * B3);
        y.iter_mut().zip(w).filter(|(_, w)| **w > 0.0).for_each(|(y, w)| *y /= *w);
    }
}

/// One segment into channel `ch` (`FINAL` or `ALL`) of a tile: its squared distances where it is the nearest, and with a floor its share in the path's mean height,
/// none from `lim` on.
fn add_seg<const FLOOR: bool>(s: Seg, radius: f64, lim: f64, at: &Place, v: &mut [f64], ch: usize) {
    let (d2, rest) = v.split_at_mut(WEIGHT * B3);
    let d2 = &mut d2[ch * B3..][..B3];
    let l = len(sub(s.1, s.0)).max(1e-3 * radius);
    for row in 0..64 {
        let (py, pz) = (at.x[1][row % 8], at.x[2][row / 8]);
        let d2 = &mut d2[row * 8..][..8];
        let (mut n, mut y) = ([0.0; 8], [0.0; 8]);
        for x in 0..8 {
            let p = [at.x[0][x], py, pz];
            let c = closest(p, s.0, s.1).0;
            let e = sub(p, c);
            (n[x], y[x]) = (crate::dot(e, e), c[1]);
        }
        for x in 0..8 {
            d2[x] = d2[x].min(n[x]);
        }
        if FLOOR {
            let (w, h) = rest.split_at_mut((HEIGHT - WEIGHT) * B3);
            let (w, h) = (&mut w[ch * B3 + row * 8..][..8], &mut h[ch * B3 + row * 8..][..8]);
            for x in 0..8 {
                let q = radius * radius / (n[x] + 0.0625 * radius * radius);
                let end = (1.0 - n[x] / (lim * lim)).max(0.0);
                let q = l * (q * q) * (q * q) * end;
                w[x] += q;
                h[x] += q * y[x];
            }
        }
    }
}
