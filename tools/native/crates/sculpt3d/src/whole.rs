//! Whole strokes: the rock is one function of the field from **before the stroke** and of all the stroke's points, not a row of dabs that each work on what the
//! last one left. Extrude is always one, the other tools with `WHOLE_STROKE` (`Brush::whole`):
//!
//! * `tube`: dig, tunnel, fill, extrude. The points are a ball's path.
//! * `expose`: smooth, flatten, inflate, deflate, noise, pinch, crease. Each point adds to running sums, and the rock is worked out once from those.
//! * `grab`: only where the hand took hold and where it is now count.
//!
//! `Volume::dabs` appends points and rebuilds the bricks they can change. A brick depends on the points alone, whichever call brought them and whatever ran on
//! which thread, so a stroke drawn point by point, in lots, in one go or replayed gives the same bits. Last, `loose` takes out the specks the stroke cut loose.

use crate::brush::{Brush, Dab, Falloff, Tool};
use crate::expose::Expose;
use crate::grab::Grab;
use crate::ground::{dequant, quant, Columns, Ground};
use crate::hash::{FxMap, FxSet};
use crate::loose::{Specks, LEAST_RADIUS};
use crate::tube::Tube;
use crate::volume::{Brick, Dense, Volume};
use crate::{B, B3, V3};
use rayon::prelude::*;
use std::borrow::Cow;

/// The largest radius of a whole stroke (m), the game's own limit.
pub const MAX_WHOLE_RADIUS: f64 = 256.0;
/// The most bricks a tube or a grab may sweep from its first to its last point, or any other tool from one point to the next (2 GiB of samples if all of them were
/// stored; a 64 m ball over 9 km, a 256 m ball over 300 m).
pub const MAX_STROKE_BRICKS: f64 = (1u64 << 21) as f64;

/// The longest path of a tube, the longest way of a grab, and of any other tool from one point to the next (m).
pub const MAX_PATH: f64 = 4000.0;

/// The stroke's working state. All of it follows from the recorded points: without it (a panic took it) it is made again.
pub(crate) struct Whole {
    cols: Cols,
    kind: Kind,
    /// None for extrude (its logs are older) and for a brush whose shapes are as small as a speck.
    specks: Option<Specks>,
}

enum Kind {
    Tube(Tube),
    Expose(Expose),
    Grab(Grab),
}

/// A brick and what it is from now on (None = the ground).
pub(crate) type Change = ([i32; 3], Option<Brick>);

impl Whole {
    fn new(b: &Brush, vs: f64) -> Whole {
        let kind = match b.tool {
            Tool::Extrude | Tool::Dig | Tool::Tunnel | Tool::Fill => Kind::Tube(Tube::new(b, vs)),
            Tool::Grab => Kind::Grab(Grab::new(b, vs)),
            _ => Kind::Expose(Expose::new(b, vs)),
        };
        let specks = b.tool != Tool::Extrude && b.radius >= LEAST_RADIUS * vs;
        Whole { cols: Cols::default(), kind, specks: specks.then(Specks::default) }
    }

    /// Record a point, or say why not.
    fn take(&mut self, d: &Dab, dabs: &mut Vec<Dab>) -> Result<(), String> {
        d.check()?;
        match &mut self.kind {
            Kind::Tube(t) => t.take(d, dabs),
            Kind::Expose(e) => e.take(d, dabs),
            Kind::Grab(g) => g.take(d, dabs),
        }
    }

    /// What the points taken since the last step change: the bricks to store, and which of them the points alone make otherwise (`Stroke::raw`).
    fn step(&mut self, vol: &Volume, dabs: &[Dab]) -> (Vec<Change>, Vec<Change>) {
        let made = match &mut self.kind {
            Kind::Tube(t) => t.step(vol, &mut self.cols, dabs),
            Kind::Expose(e) => e.step(vol, &mut self.cols, dabs),
            Kind::Grab(g) => g.step(vol, &mut self.cols),
        };
        match &mut self.specks {
            Some(s) => s.take_out(vol, &mut self.cols, made),
            None => (made, Vec::new()),
        }
    }
}

impl Volume {
    /// Append points to the stroke being drawn (none: nothing happens): the same as `dab` for each of them, but a whole stroke's bricks are rebuilt once. A refused
    /// point (bad numbers, too large) changes nothing and is not recorded; the others are done, and Err says why the last one was refused.
    pub fn dabs(&mut self, more: &[Dab]) -> Result<(), String> {
        let Some(s) = &mut self.stroke else { return Ok(()) };
        s.changed = None;
        let brush = s.brush;
        let mut res = Ok(());
        if !brush.whole() {
            for d in more {
                let prev = self.stroke.as_ref().and_then(|s| s.dabs.last().copied());
                match crate::brush::apply(self, &brush, d, prev.as_ref()) {
                    Ok(()) => self.stroke.as_mut().expect("the stroke").dabs.push(*d),
                    e => res = e,
                }
            }
            return res;
        }
        brush.check()?;
        let mut dabs = std::mem::take(&mut s.dabs);
        let had = s.whole.take();
        let mut w = had.unwrap_or_else(|| {
            let mut w = Box::new(Whole::new(&brush, self.vs));
            for d in std::mem::take(&mut dabs) {
                let _ = w.take(&d, &mut dabs);
            }
            w
        });
        for d in more {
            if let Err(e) = w.take(d, &mut dabs) {
                res = Err(e);
            }
        }
        s.dabs = dabs;
        let (made, raw) = self.run(|| w.step(self, &self.stroke.as_ref().expect("the stroke").dabs));
        let s = self.stroke.as_mut().expect("the stroke");
        if !s.raw.is_empty() {
            for (k, _) in &made {
                s.raw.remove(k);
            }
        }
        s.raw.extend(raw);
        s.whole = Some(w);
        self.put(made);
        res
    }

    /// The world box (x0, y0, z0, x1, y1, z1) of what the last `dabs` changed in the running stroke, bricks that went back to their old state included.
    pub fn changed_box(&self) -> Option<[f64; 6]> {
        // (the field between a brick and the next one changes with it)
        let b = self.stroke.as_ref()?.changed?;
        Some(std::array::from_fn(|c| if c < 3 { (b[c] * B - 1) as f64 * self.vs } else { ((b[c] + 1) * B) as f64 * self.vs }))
    }

    /// The strokes' own brick `k` as it was before the one being drawn (None = not stored, the ground).
    pub(crate) fn brick_before(&self, k: &[i32; 3]) -> Option<&Brick> {
        match self.stroke.as_ref().and_then(|s| s.before.get(k)) {
            Some(b) => b.as_ref(),
            None => self.own(k),
        }
    }

    /// Brick `k` as the points of the stroke being drawn make it, specks and all (`loose.rs`).
    pub(crate) fn brick_raw(&self, k: &[i32; 3]) -> Option<&Brick> {
        match self.stroke.as_ref().and_then(|s| s.raw.get(k)) {
            Some(b) => b.as_ref(),
            None => self.own(k),
        }
    }

    /// `gather` of the strokes' own field as it was before the one being drawn.
    pub(crate) fn gather_before(&self, lo: [i32; 3], n: [usize; 3], st: i32) -> Dense {
        let cols = Columns::strided(&self.ground, self.vs, lo[0], lo[2], n[0], n[2], st);
        // (a stroke's `put` drops no brick that stood before it, so the column index still names them all)
        self.gather_of(&cols, lo, n, st, |k| self.brick_before(k))
    }

    /// The bricks of `keys` that `make` changes.
    pub(crate) fn changes(&self, keys: &[[i32; 3]], make: impl Fn([i32; 3]) -> Option<Brick> + Sync) -> Vec<Change> {
        keys.par_iter().with_min_len(4).map(|&k| (k, own_frame(&make, k))).filter(|(k, b)| self.brick_raw(k) != b.as_ref()).collect()
    }
}

/// `f(x)` in a stack frame of its own. A waiting rayon job runs others on top of itself: a brick's arrays, inlined into every level of that, overflow the stack.
#[inline(never)]
pub(crate) fn own_frame<A, R>(f: &impl Fn(A) -> R, x: A) -> R {
    f(x)
}

pub(crate) fn too_long(b: &Brush, l: f64) -> String {
    format!("{}: a path of {l:.0} m; at most {MAX_PATH} m in one stroke", b.tool.name())
}

/// Whether the brush's ball swept over `l` metres stays within the limits.
pub(crate) fn fits(b: &Brush, vs: f64, l: f64) -> Result<(), String> {
    let name = b.tool.name();
    if b.radius > MAX_WHOLE_RADIUS {
        return Err(format!("{name}: radius {} m is too large (at most {MAX_WHOLE_RADIUS} m)", b.radius));
    }
    if l > MAX_PATH {
        return Err(too_long(b, l));
    }
    let n = std::f64::consts::PI * b.radius.powi(2) * (4.0 / 3.0 * b.radius + l) / (vs * B as f64).powi(3);
    if n > MAX_STROKE_BRICKS {
        return Err(format!("{name}: too large, {l:.0} m at radius {} m sweep {n:.0} bricks (at most {MAX_STROKE_BRICKS})", b.radius));
    }
    Ok(())
}

/// The brush with a falloff that has a rim: full weight on at most `most` of the radius, and two voxels to fade out. A weight that ends in a step cuts the field, and
/// what the cut meets at a flat angle comes off as single voxels.
pub(crate) fn soft(b: &Brush, vs: f64, most: f64) -> Brush {
    let (falloff, hard) = if b.falloff == Falloff::Constant { (Falloff::Smooth, 1.0) } else { (b.falloff, b.hardness) };
    Brush { falloff, hardness: hard.clamp(0.0, most.min(1.0 - 2.0 * vs / b.radius).max(0.0)), ..*b }
}

/// How far from the surface (m) a stroke still writes. Farther out nothing reads the field, and a large brush would store every brick of its ball.
pub(crate) fn band(radius: f64) -> f64 {
    (2048.0 / radius).clamp(8.0, 63.0)
}

/// `v`, or `b` (the value before the stroke) where both say that the surface is at least `band` away: rock stays rock and air air. In between the one goes over
/// into the other.
#[inline(always)]
pub(crate) fn near_surface(b: f64, v: f64, band: f64) -> f64 {
    let far = if (b > 0.0) == (v > 0.0) { b.abs().min(v.abs()) } else { 0.0 };
    let u = ((band - far) * (2.0 / band)).clamp(0.0, 1.0);
    b + (v - b) * (u * u * (3.0 - 2.0 * u))
}

/// `near_surface` leaves a brick alone whose values lie in `b` before and in `v` after.
pub(crate) fn far_off(b: (f64, f64), v: (f64, f64), band: f64) -> bool {
    b.0.min(v.0) >= band || b.1.max(v.1) <= -band
}

/// The ground under one brick column, and the bounds of its height and slope factor.
pub(crate) struct Col {
    c: Columns,
    h: (f64, f64),
    inv: (f64, f64),
}

pub(crate) fn bounds(v: &[f64]) -> (f64, f64) {
    v.iter().fold((f64::INFINITY, f64::NEG_INFINITY), |(a, b), &x| (a.min(x), b.max(x)))
}

impl Col {
    fn new(g: &Ground, vs: f64, k: [i32; 2]) -> Col {
        let c = Columns::new(g, vs, k[0] * B, k[1] * B, B as usize, B as usize);
        Col { h: bounds(&c.h), inv: bounds(&c.inv), c }
    }
}

/// The ground a stroke has met: every step reads it again.
#[derive(Default)]
pub(crate) struct Cols {
    cols: FxMap<[i32; 2], Col>,
    /// Bricks of plain ground, unpacked, for the tools that read many of them for one of their own (`Past`).
    bricks: FxMap<[i32; 3], Box<[i16; B3]>>,
}

/// The most unpacked bricks kept (64 MB).
const MOST_UNPACKED: usize = 1 << 16;

impl Cols {
    pub fn ready(&mut self, vol: &Volume, keys: &[[i32; 3]]) {
        let new: FxSet<[i32; 2]> = keys.iter().map(|k| [k[0], k[2]]).filter(|k| !self.cols.contains_key(k)).collect();
        let new: Vec<[i32; 2]> = new.into_iter().collect();
        let made: Vec<_> = new.par_iter().with_min_len(16).map(|&k| (k, Col::new(&vol.ground, vol.vs, k))).collect();
        self.cols.extend(made);
    }

    /// Unpack the ground's bricks among `keys` (after `ready`) that lie within `band` of the surface: the others are hardly asked for.
    pub fn unpack(&mut self, vol: &Volume, keys: &[[i32; 3]], band: f64) {
        if self.bricks.len() + keys.len() > MOST_UNPACKED {
            self.bricks.clear();
        }
        let near = |k: [i32; 3]| {
            let b = self.before(vol, k);
            (b.range().0 < band && b.range().1 > -band).then(|| (k, Box::new(b.samples())))
        };
        let new: Vec<_> = keys
            .par_iter()
            .with_min_len(16)
            .filter(|k| !self.bricks.contains_key(*k) && vol.brick_before(k).is_none())
            .filter_map(|&k| own_frame(&near, k))
            .collect();
        self.bricks.extend(new);
    }

    /// The samples of brick `k` before the stroke.
    pub fn samples<'a>(&'a self, vol: &'a Volume, k: [i32; 3]) -> Cow<'a, [i16; B3]> {
        match (vol.brick_before(&k), self.bricks.get(&k)) {
            (Some(Brick::Dense(a)), _) => Cow::Borrowed(a),
            (None, Some(b)) => Cow::Borrowed(b),
            _ => Cow::Owned(self.before(vol, k).samples()),
        }
    }

    /// Brick `k` before the stroke.
    pub fn before<'a>(&self, vol: &'a Volume, k: [i32; 3]) -> Before<'a, '_> {
        let col = match self.cols.get(&[k[0], k[2]]) {
            Some(c) => MaybeOwned::Kept(c),
            None => MaybeOwned::Made(Box::new(Col::new(&vol.ground, vol.vs, [k[0], k[2]]))),
        };
        Before { k, vs: vol.vs, brick: vol.brick_before(&k), col }
    }
}

enum MaybeOwned<'a> {
    Kept(&'a Col),
    Made(Box<Col>),
}

/// The samples of brick `k` that is stored as `b` (None: the ground).
pub(crate) fn unpacked(vol: &Volume, k: [i32; 3], b: Option<&Brick>) -> [i16; B3] {
    Before { k, vs: vol.vs, brick: b, col: MaybeOwned::Made(Box::new(Col::new(&vol.ground, vol.vs, [k[0], k[2]]))) }.samples()
}

/// One brick before the stroke.
pub(crate) struct Before<'a, 'b> {
    k: [i32; 3],
    vs: f64,
    brick: Option<&'a Brick>,
    col: MaybeOwned<'b>,
}

impl Before<'_, '_> {
    fn col(&self) -> &Col {
        match &self.col {
            MaybeOwned::Kept(c) => c,
            MaybeOwned::Made(c) => c,
        }
    }

    /// Bounds of its values (m).
    pub fn range(&self) -> (f64, f64) {
        match self.brick {
            Some(Brick::Uniform(q)) => (dequant(*q, self.vs), dequant(*q, self.vs)),
            Some(Brick::Dense(a)) => {
                let (lo, hi) = a.iter().fold((i16::MAX, i16::MIN), |(lo, hi), &q| (lo.min(q), hi.max(q)));
                (dequant(lo, self.vs), dequant(hi, self.vs))
            }
            None => {
                let c = self.col();
                let (y0, y1) = ((self.k[1] * B) as f64 * self.vs, (self.k[1] * B + B - 1) as f64 * self.vs);
                let (lo, hi) = (y0 - c.h.1, y1 - c.h.0);
                let q = |d: f64, a: f64, b: f64| dequant(quant(if d < 0.0 { d * b } else { d * a }, self.vs), self.vs);
                (q(lo, c.inv.0, c.inv.1), q(hi, c.inv.1, c.inv.0))
            }
        }
    }

    pub fn samples(&self) -> [i16; B3] {
        match self.brick {
            Some(Brick::Uniform(q)) => [*q; B3],
            Some(Brick::Dense(a)) => **a,
            None => {
                let (c, mut out) = (&self.col().c, [0; B3]);
                for (row, o) in out.chunks_exact_mut(8).enumerate() {
                    let (y, z) = ((self.k[1] * B + row as i32 % 8) as f64 * self.vs, row / 8 * 8);
                    for (x, o) in o.iter_mut().enumerate() {
                        *o = quant((y - c.h[z + x]) * c.inv[z + x], self.vs);
                    }
                }
                out
            }
        }
    }

    pub fn as_it_was(&self) -> Option<Brick> {
        self.brick.cloned()
    }

    /// The brick with the values `v` (m) in place of `q`, `samples`.
    pub fn with(&self, q: &[i16; B3], v: &[f64; B3]) -> Option<Brick> {
        let mut out = [0i16; B3];
        for (o, &v) in out.iter_mut().zip(v) {
            *o = quant(v, self.vs);
        }
        if out == *q {
            self.as_it_was()
        } else {
            Some(Brick::from_values(&out))
        }
    }
}

/// Samples all over the place, from bricks that `get` unpacks.
pub(crate) struct Past<'a, F> {
    get: F,
    /// The bricks read last, by the lowest bit of their coordinates: the up to eight round one point never push each other out.
    near: [([i32; 3], Cow<'a, [i16; B3]>); 8],
}

impl<'a, F: Fn([i32; 3]) -> Cow<'a, [i16; B3]>> Past<'a, F> {
    pub fn of(get: F) -> Past<'a, F> {
        const NONE: &[i16; B3] = &[0; B3];
        Past { get, near: std::array::from_fn(|_| ([i32::MIN; 3], Cow::Borrowed(NONE))) }
    }

    #[inline(always)]
    fn brick(&mut self, k: [i32; 3]) -> &[i16; B3] {
        let slot = &mut self.near[(k[0] & 1 | (k[1] & 1) << 1 | (k[2] & 1) << 2) as usize];
        if slot.0 != k {
            *slot = (k, (self.get)(k));
        }
        &slot.1
    }

    #[inline(always)]
    pub fn sample(&mut self, l: [i32; 3]) -> i16 {
        let i = l.map(|c| c.rem_euclid(B) as usize);
        self.brick(l.map(|c| c.div_euclid(B)))[i[0] + 8 * i[1] + 64 * i[2]]
    }

    /// The value (stored units) at lattice coordinates `p`.
    pub fn at(&mut self, p: V3) -> f64 {
        let l = p.map(|c| c.floor());
        let (f, l) = ([p[0] - l[0], p[1] - l[1], p[2] - l[2]], l.map(|c| c as i32));
        let (k, i) = (l.map(|c| c.div_euclid(B)), l.map(|c| c.rem_euclid(B) as usize));
        let mut c = [0.0; 8];
        if i.iter().all(|&i| i < 7) {
            let q = self.brick(k);
            for (n, c) in c.iter_mut().enumerate() {
                *c = q[i[0] + (n & 1) + 8 * (i[1] + (n >> 1 & 1)) + 64 * (i[2] + (n >> 2))] as f64;
            }
        } else {
            for (n, c) in c.iter_mut().enumerate() {
                *c = self.sample([l[0] + (n & 1) as i32, l[1] + (n >> 1 & 1) as i32, l[2] + (n >> 2) as i32]) as f64;
            }
        }
        let x = |n: usize| c[n] + (c[n + 1] - c[n]) * f[0];
        let y = |n: usize| x(n) + (x(n + 2) - x(n)) * f[1];
        y(0) + (y(4) - y(0)) * f[2]
    }
}

/// Stored units to metres, a brick at a time.
pub(crate) fn metres(q: &[i16; B3], vs: f64) -> [f64; B3] {
    let mut out = [0.0; B3];
    for (o, &q) in out.iter_mut().zip(q) {
        *o = dequant(q, vs);
    }
    out
}
