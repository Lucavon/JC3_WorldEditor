//! S3D: a sculpted solid (`docs/terrain.md` "3D sculpt: baked terrain"). The cliff fold of [`crate::fold`] moves the ground sheet; a solid replaces it with the zero set of a
//! signed distance field where it was sculpted, so tunnels (a handle through a hill), caves and overhangs of any shape bake into the patch mesh. The field is the sculpt
//! kernel's (`crates/sculpt3d`, which implements [`Solid`]); the patch crates only see this trait, so they never depend on the kernel crate.
//!
//! Sign: negative = rock, positive = air (above plain ground the field is about `y - H(x, z)`). Where nothing was sculpted the field is the ground itself: the kernel reads it
//! through [`Ground`], which the builder's [`crate::HeightSampler`] provides (its ground without folds or solid).

use crate::memo::{self, Memo};
use std::sync::Arc;

pub type V3 = [f64; 3];

/// The ground under the sculpt: the height field a missing brick stands for.
pub trait Ground {
    fn ground(&self, x: f64, z: f64) -> f64;
}

/// A sculpted solid.
pub trait Solid: Sync {
    /// Signed distance at a world point (metres; it need not be exact away from the surface, only continuous with the right sign).
    fn dist(&self, p: V3, g: &dyn Ground) -> f64;
    /// Does any sculpted change reach the world box `x0..x1` x `z0..z1` (all heights)? False means the field there is the ground.
    fn changed(&self, x0: f64, z0: f64, x1: f64, z1: f64) -> bool;
    /// World box of every change (x0, y0, z0, x1, y1, z1), or None when nothing was sculpted.
    fn bounds(&self) -> Option<[f64; 6]>;
    /// The highest Y any change reaches in the column at (x, z) (the top of its brick column), when the solid knows it cheaply. Scans stop there
    /// instead of at the top of every change. None: use `bounds`.
    fn top(&self, _x: f64, _z: f64) -> Option<f64> {
        None
    }
    /// The lowest Y any change reaches in the column at (x, z) (the bottom of its brick column), like `top`. Under it the field is the ground's. A
    /// patch's result must depend only on the changes that reach it (S3D-B2: with the whole log's lowest change a stroke 3 km away re-shaped a patch),
    /// so the scans and the mesher stop here, never at `bounds`. None: use `bounds`.
    fn bottom(&self, _x: f64, _z: f64) -> Option<f64> {
        None
    }
    /// The field is surely over 0 (air) in the column at (x, z) from `y` up to the returned height, looked for no higher than `top`; `y` itself: nothing is known. What a
    /// scan of the column may jump over (`roofed`).
    fn air(&self, _x: f64, y: f64, _z: f64, _top: f64) -> f64 {
        y
    }
    /// The optimize tolerance (m) at a world point: the mesher may coarsen the sculpted surface there while it stays within it of the zero set (the sculpt
    /// tool Optimize). None (the default): mesh it at full detail.
    fn coarse(&self, _p: V3) -> Option<f64> {
        None
    }
    /// A number that is another one when `coarse` changed anywhere in the world box `x0..x1` x `z0..z1`, for a solid that keeps its answers (`memo`).
    fn coarse_key(&self, _x0: f64, _z0: f64, _x1: f64, _z1: f64) -> u64 {
        0
    }
    /// The answers this solid keeps between two meshings of a live edit (`memo.rs`). None (the default, the builder's): every search asks the field.
    fn memo(&self) -> Option<&Memo> {
        None
    }
}

/// A solid 1 : `f` (a power of two, so no value is rounded), as [`crate::HeightSampler::shrunk`] is its ground: what the far LODs mesh with the one LOD 9 mesher, so
/// their cells are `f` times as large. It keeps no answers (`memo`): the kept ones are filed by world points.
pub struct Shrunk<'a> {
    pub solid: &'a dyn Solid,
    pub f: f64,
}

/// The shrunk world's ground at world size, for the solid that is asked at world size.
struct Grown<'a> {
    g: &'a dyn Ground,
    f: f64,
}

impl Ground for Grown<'_> {
    fn ground(&self, x: f64, z: f64) -> f64 {
        self.g.ground(x / self.f, z / self.f) * self.f
    }
}

impl Solid for Shrunk<'_> {
    fn dist(&self, p: V3, g: &dyn Ground) -> f64 {
        self.solid.dist(p.map(|c| c * self.f), &Grown { g, f: self.f }) / self.f
    }
    fn changed(&self, x0: f64, z0: f64, x1: f64, z1: f64) -> bool {
        self.solid.changed(x0 * self.f, z0 * self.f, x1 * self.f, z1 * self.f)
    }
    fn bounds(&self) -> Option<[f64; 6]> {
        self.solid.bounds().map(|b| b.map(|c| c / self.f))
    }
    fn top(&self, x: f64, z: f64) -> Option<f64> {
        self.solid.top(x * self.f, z * self.f).map(|y| y / self.f)
    }
    fn bottom(&self, x: f64, z: f64) -> Option<f64> {
        self.solid.bottom(x * self.f, z * self.f).map(|y| y / self.f)
    }
    fn air(&self, x: f64, y: f64, z: f64, top: f64) -> f64 {
        self.solid.air(x * self.f, y * self.f, z * self.f, top * self.f) / self.f
    }
    fn coarse(&self, p: V3) -> Option<f64> {
        self.solid.coarse(p.map(|c| c * self.f)).map(|t| t / self.f)
    }
}

/// Where a column scan at (x, z) starts: over the column's own changes (`Solid::top`) or over all of them, and over the ground `y`.
fn scan_top(s: &dyn Solid, b: &[f64; 6], y: f64, x: f64, z: f64) -> f64 {
    s.top(x, z).unwrap_or(b[4]).max(y)
}

/// Step of the column-top scan (m): finer than the kernel's voxels are not needed, a surface between two samples is found by bisection.
const SCAN: f64 = 0.5;

/// The highest surface over (x, z): what LOD 10-12, plants and the material classes read (as the fold's `column_top`). `y` = the ground there.
pub fn column_top(s: &dyn Solid, g: &dyn Ground, y: f64, x: f64, z: f64) -> f64 {
    let Some(b) = s.bounds() else { return y };
    if x < b[0] || x > b[3] || z < b[2] || z > b[5] || !s.changed(x, z, x, z) {
        return y;
    }
    match s.memo() {
        Some(m) => m.top(x, z, y, || top_scan(s, g, &b, y, x, z)),
        None => top_scan(s, g, &b, y, x, z),
    }
}

/// `column_top`'s scan of a changed column.
fn top_scan(s: &dyn Solid, g: &dyn Ground, b: &[f64; 6], y: f64, x: f64, z: f64) -> f64 {
    // from above the column's changes (and the ground) down to its lowest change: the first sign change from air to rock
    let mut hi = scan_top(s, b, y, x, z) + SCAN;
    let lo = s.bottom(x, z).unwrap_or(b[1]).min(y) - SCAN;
    let mut fh = s.dist([x, hi, z], g);
    while hi > lo {
        let y1 = hi - SCAN;
        let f1 = s.dist([x, y1, z], g);
        if fh > 0.0 && f1 <= 0.0 {
            return bisect(s, g, [x, y1, z], [x, hi, z], f1, fh);
        }
        hi = y1;
        fh = f1;
    }
    y
}

/// How far over a surface point rock must start for the point to count as roofed (m): more than the approximate texels' error on the sample, less than a bore's height.
pub const ROOF_GAP: f64 = 1.5;

/// Is there rock over the surface point (x, y, z), from `y + ROOF_GAP` up past every change? A bore's floor and walls and the ground under an overhang are; the column top
/// (open sky) is not. The material classes give a roofed texel bare ground, so no near vegetation grows inside a bore or under a lip.
pub fn roofed(s: &dyn Solid, g: &dyn Ground, x: f64, y: f64, z: f64) -> bool {
    let Some(b) = s.bounds() else { return false };
    if x < b[0] || x > b[3] || z < b[2] || z > b[5] || !s.changed(x, z, x, z) {
        return false;
    }
    let top = scan_top(s, &b, g.ground(x, z), x, z) + SCAN;
    let (mut h, mut air) = (y + ROOF_GAP, f64::MIN);
    while h < top {
        // (a live stroke asks this of 60,000 texels a patch: under an arch most of the way up is air)
        if h > air {
            air = s.air(x, h, z, top);
            if h >= air && s.dist([x, h, z], g) <= 0.0 {
                return true;
            }
        }
        h += SCAN;
    }
    false
}

/// The zero between `a` (rock, fa <= 0) and `b` (air, fb > 0) on their segment: regula falsi with bisection fallback, 2 mm.
fn bisect(s: &dyn Solid, g: &dyn Ground, a: V3, b: V3, fa: f64, fb: f64) -> f64 {
    let (mut a, mut b, mut fa, mut fb) = (a, b, fa, fb);
    for it in 0..40 {
        let len = ((b[0] - a[0]).powi(2) + (b[1] - a[1]).powi(2) + (b[2] - a[2]).powi(2)).sqrt();
        if len < 0.002 {
            break;
        }
        let t = if it % 3 == 2 || fb == fa { 0.5 } else { (-fa / (fb - fa)).clamp(0.05, 0.95) };
        let m = [a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t, a[2] + (b[2] - a[2]) * t];
        let fm = s.dist(m, g);
        if fm <= 0.0 {
            a = m;
            fa = fm;
        } else {
            b = m;
            fb = fm;
        }
    }
    let t = if fb == fa { 0.5 } else { (-fa / (fb - fa)).clamp(0.0, 1.0) };
    a[1] + (b[1] - a[1]) * t
}

/// Unit gradient of the field (central differences of `e`): the outward normal (rock to air).
pub fn normal(s: &dyn Solid, g: &dyn Ground, p: V3, e: f64) -> V3 {
    let d = |dx: f64, dy: f64, dz: f64| s.dist([p[0] + dx, p[1] + dy, p[2] + dz], g);
    let n = [d(e, 0.0, 0.0) - d(-e, 0.0, 0.0), d(0.0, e, 0.0) - d(0.0, -e, 0.0), d(0.0, 0.0, e) - d(0.0, 0.0, -e)];
    let l = (n[0] * n[0] + n[1] * n[1] + n[2] * n[2]).sqrt();
    if l < 1e-12 {
        return [0.0, 1.0, 0.0];
    }
    [n[0] / l, n[1] / l, n[2] / l]
}

/// The nearest zero crossing from `p` among 26 + 2 rays (the 26 cube directions and the field's normal both ways), up to `reach` m: (distance, unit direction towards
/// it). Sign steps of 0.25 m, then bisection, so the nearest ray wins and not the first of a tie. `fixed` (x, z): rays that would leave a border plane are skipped.
pub fn nearest(s: &dyn Solid, h: &dyn Ground, p: V3, reach: f64, fixed: (bool, bool)) -> Option<(f64, V3)> {
    search(s, h, p, reach, fixed, false)
}

/// `nearest(..).is_some()`: is there a zero crossing within `reach` along those rays? It stops at the first crossing instead of measuring them all.
pub fn reaches(s: &dyn Solid, h: &dyn Ground, p: V3, reach: f64, fixed: (bool, bool)) -> bool {
    search(s, h, p, reach, fixed, true).is_some()
}

/// `nearest`'s rays; `first`: return at the first crossing found (unmeasured), for `reaches`. From the solid's memo where it has the answer.
fn search(s: &dyn Solid, h: &dyn Ground, p: V3, reach: f64, fixed: (bool, bool), first: bool) -> Option<(f64, V3)> {
    let what = fixed.0 as u8 + 2 * fixed.1 as u8 + if first { memo::REACHES } else { 0 };
    match s.memo() {
        Some(m) => m.point(what, p, reach, || search_rays(s, h, p, reach, fixed, first)),
        None => search_rays(s, h, p, reach, fixed, first),
    }
}

fn search_rays(s: &dyn Solid, h: &dyn Ground, p: V3, reach: f64, fixed: (bool, bool), first: bool) -> Option<(f64, V3)> {
    let g = normal(s, h, p, 0.25);
    let mut dirs: Vec<V3> = vec![g, [-g[0], -g[1], -g[2]]];
    for a in -1i32..=1 {
        for b in -1i32..=1 {
            for c in -1i32..=1 {
                if a != 0 || b != 0 || c != 0 {
                    let v = [a as f64, b as f64, c as f64];
                    let l = (v[0] * v[0] + v[1] * v[1] + v[2] * v[2]).sqrt();
                    dirs.push([v[0] / l, v[1] / l, v[2] / l]);
                }
            }
        }
    }
    let air = s.dist(p, h) > 0.0;
    let mut best: Option<(f64, V3)> = None;
    for d in dirs {
        if (fixed.0 && d[0].abs() > 1e-9) || (fixed.1 && d[2].abs() > 1e-9) {
            continue;
        }
        let at = |t: f64| s.dist([p[0] + d[0] * t, p[1] + d[1] * t, p[2] + d[2] * t], h) > 0.0;
        let mut t = 0.0;
        while t + 0.25 <= reach && best.is_none_or(|b| t < b.0) {
            if at(t + 0.25) != air {
                if first {
                    return Some((t + 0.25, d));
                }
                let (mut lo, mut hi) = (t, t + 0.25);
                for _ in 0..12 {
                    let m = 0.5 * (lo + hi);
                    if at(m) != air {
                        hi = m;
                    } else {
                        lo = m;
                    }
                }
                if best.is_none_or(|b| hi < b.0) {
                    best = Some((hi, d));
                }
                break;
            }
            t += 0.25;
        }
    }
    best
}

/// How far a sculpt texel may stay off the surface (m) when its direction cannot reach it: the writer counts it as approximate, not as a miss, up to this.
/// 4 m: the mesher's vertices are gated at 2.5 m (3.5 m in a patch-border plane, `jc3_mesher::sculpt::OFF_*`), so a texel kept flat on its quad by
/// `REACH` / `FACING` stays within that plus the quad's sag (S3D-R pass 7). Was 3 (with a 12 m reach far texels jumped instead), then 6 for a day.
pub const APPROX: f64 = 4.0;

/// At most this share of a patch's sculpt texels may be more than `FAR` m off the surface: the build's checker's rule too (terrain_gen_check.py `SOLID_FAR`,
/// `SOLID_FAR_SHARE`). While only the checker had it, a stroke the writer took could fail the build later (2026-12-29).
pub const FAR: f64 = 1.0;
pub const FAR_SHARE: f64 = 0.04;

/// The far LODs solve a sculpt's texels, and hold them to their limits (`REACH`, `APPROX`, `FAR`), in the world shrunk to 1 : this ([`Shrunk`]): 1 at LOD 9 and 10, 2 at
/// LOD 11, 4 at LOD 12, half of what their quads grow by. terrain_gen_check.py `check_far_sculpt` holds the files to the same. (LOD 10 at world size: the game's live
/// patches ask the volume itself, `s3d_solve_texels`.)
pub fn scale(lod: u8) -> f64 {
    f64::from(1u32 << lod.saturating_sub(10))
}

/// Texel search range along the direction (m): one 4 m cell. The control mesh lies within a cell of its own surface, so a crossing further away is
/// another sheet (an overhang's top seen from the floor under it, the back of thin rock): taking it made S3D-G's fins and plates. Was 12.
pub const REACH: f64 = 4.0;
/// A crossing is the texel's own surface only if the field's normal there points along the texel's direction at least this much (cosine): a
/// surface seen edge-on or from behind is another sheet. The texel then stays on its control quad (a miss, smooth), not on a spike. Not on ground no
/// stroke changed (`Solid::changed` false at the crossing): there the surface is the height field, one sheet, which the plain texels reach at any slope;
/// a vertical texel of a sculpt quad on a slope over 73 deg stayed flat 0.2 m under it there, and the check (plain ground: 0.05 m) failed the build.
pub const FACING: f64 = 0.3;
const STEP: f64 = 0.25;

/// How far a texel's residual is measured when its direction finds no surface (m). It was `APPROX + 1` with `REACH` (= `APPROX`) for "nothing within
/// it", which passed the writer's limit exactly: a texel with no surface within 5 m counted as approximate (S3D-K2, orchestrator R pass 8c item 2).
pub const RESID_REACH: f64 = 12.0;

/// The residual of a texel that stays on its control quad: its distance from the surface, or `RESID_REACH` when none is within it (over `APPROX` either
/// way, so the writer refuses it). Also the build's checker's distance of a point from the sculpted surface (`jc3_h_solid_resid`,
/// `terrain_sculpt3d.Solid.dist`): one rule for the writer and the gate (S3D-K2, 2026-11-17: a Python copy with 26 rays only failed texels this passed).
pub fn resid_far(s: &dyn Solid, g: &dyn Ground, p: V3) -> f64 {
    nearest(s, g, p, RESID_REACH, (false, false)).map_or(RESID_REACH, |(t, _)| t)
}

/// `solve` for one sculpt quad's texels, from the solid's memo where it has them (a quad no change came near keeps its answer).
pub fn solve_quad(s: &dyn Solid, g: &dyn Ground, b: &[V3], dv: &[V3]) -> Arc<(Vec<f64>, Vec<V3>, Vec<f64>)> {
    let (Some(m), Some(&at)) = (s.memo(), b.first()) else { return Arc::new(solve(s, g, b, dv)) };
    m.keep(at, std::iter::once(b.len() as u64).chain(b.iter().chain(dv).flatten().map(|v| v.to_bits())), || {
        let v = solve(s, g, b, dv);
        // (how far it looked: `REACH` along a direction, no longer than 1 but for its rounding; a texel that stayed on its quad was measured further)
        let far = v.0.iter().zip(&v.2).any(|(&d, &r)| d == 0.0 && r != 0.0);
        let l = dv.iter().map(|v| (v[0] * v[0] + v[1] * v[1] + v[2] * v[2]).sqrt()).fold(1.0, f64::max);
        (v, memo::around(b, if far { RESID_REACH } else { REACH * l }))
    })
}

/// The texels `b` (world) along their directions `dv` (out of the rock) onto the zero set: per texel the rock-to-air crossing nearest to `d = 0` within [`REACH`]; (d, normal, residual m). A texel with no
/// crossing in reach keeps d = 0 and reports its distance as the residual (the writer refuses over 5 cm: `TEXEL_MISS`).
pub fn solve(s: &dyn Solid, g: &dyn Ground, b: &[V3], dv: &[V3]) -> (Vec<f64>, Vec<V3>, Vec<f64>) {
    let n = b.len();
    let (mut ds, mut ns, mut rs) = (vec![0.0f64; n], vec![[0.0f64, 1.0, 0.0]; n], vec![0.0f64; n]);
    for i in 0..n {
        let (p, v) = (b[i], dv[i]);
        let at = |d: f64| [p[0] + v[0] * d, p[1] + v[1] * d, p[2] + v[2] * d];
        let f0 = s.dist(p, g);
        let mut found: Option<(f64, f64, f64, f64)> = None; // (d_rock, d_air, f_rock, f_air)
        if f0 == 0.0 {
            found = Some((0.0, 0.0, 0.0, 0.0));
        } else {
            // walk out both ways at once, nearest crossing first. Directions point out of the rock, so the texel's own surface has rock on the
            // near side and air on the far side along them: going out (+d) a crossing from rock to air, going back (-d) one from air to rock. A
            // crossing the other way (the underside of an overhang above a floor, the back of thin rock) is walked past (S3D-K's fins, k-to-b-g-t8-fins.md).
            let (mut up, mut fup, mut dn, mut fdn) = (0.0f64, f0, 0.0f64, f0);
            let mut k = 0.0;
            while k < REACH && found.is_none() {
                k += STEP;
                let fu = s.dist(at(k), g);
                if fup <= 0.0 && fu > 0.0 {
                    found = Some((up, k, fup, fu));
                    break;
                }
                up = k;
                fup = fu;
                let fd = s.dist(at(-k), g);
                if fdn > 0.0 && fd <= 0.0 {
                    found = Some((-k, dn, fd, fdn));
                    break;
                }
                dn = -k;
                fdn = fd;
            }
        }
        match found {
            None => {
                // no surface along the direction (between a floor and a wall where the dual mesh folds, the directions of a quad's corners can miss both): the texel
                // stays on its control quad; its residual is its distance from the surface (the field is a distance only near the strokes: measured, not read)
                rs[i] = resid_far(s, g, p);
                ns[i] = normal(s, g, p, 0.25);
            }
            Some((dr, da, fr, fa)) => {
                let (mut dr, mut da, mut fr, mut fa) = (dr, da, fr, fa);
                for it in 0..60 {
                    if (da - dr).abs() < 0.001 {
                        break;
                    }
                    let t = if it % 3 == 2 || fa == fr { 0.5 } else { (-fr / (fa - fr)).clamp(0.05, 0.95) };
                    let dm = dr + (da - dr) * t;
                    let fm = s.dist(at(dm), g);
                    if fm <= 0.0 {
                        dr = dm;
                        fr = fm;
                    } else {
                        da = dm;
                        fa = fm;
                    }
                }
                let t = if fa == fr { 0.5 } else { (-fr / (fa - fr)).clamp(0.0, 1.0) };
                let d = dr + (da - dr) * t;
                let q = at(d);
                let nq = normal(s, g, q, 0.25);
                let vl = (v[0] * v[0] + v[1] * v[1] + v[2] * v[2]).sqrt();
                if vl > 0.0 && (nq[0] * v[0] + nq[1] * v[1] + nq[2] * v[2]) / vl < FACING && s.changed(q[0], q[2], q[0], q[2]) {
                    // another sheet's surface: the texel stays on its control quad, as a miss does
                    rs[i] = resid_far(s, g, p);
                    ns[i] = normal(s, g, p, 0.25);
                    continue;
                }
                ds[i] = d;
                // the residual: the bracket the zero lies in (the field's value is no distance away from the strokes)
                rs[i] = (da - dr).abs() * vl;
                ns[i] = nq;
            }
        }
    }
    (ds, ns, rs)
}

#[cfg(test)]
pub mod tests {
    use super::*;

    /// Flat ground at 100 m with a horizontal capsule bore along X at y 100, z 0, radius 6 (air), from x -20 to 20.
    pub struct Bore;
    pub struct Flat(pub f64);
    impl Ground for Flat {
        fn ground(&self, _x: f64, _z: f64) -> f64 {
            self.0
        }
    }
    impl Solid for Bore {
        fn dist(&self, p: V3, g: &dyn Ground) -> f64 {
            // air = above the ground or inside the capsule (axis y 90: its top at 96 stays under the 100 m ground)
            let ground = p[1] - g.ground(p[0], p[2]);
            let cx = p[0].clamp(-20.0, 20.0);
            let inside = 6.0 - ((p[0] - cx).powi(2) + (p[1] - 90.0).powi(2) + p[2].powi(2)).sqrt();
            ground.max(inside)
        }
        fn changed(&self, x0: f64, z0: f64, x1: f64, z1: f64) -> bool {
            x1 >= -26.0 && x0 <= 26.0 && z1 >= -6.0 && z0 <= 6.0
        }
        fn bounds(&self) -> Option<[f64; 6]> {
            Some([-26.0, 83.0, -6.0, 26.0, 97.0, 6.0])
        }
    }

    #[test]
    fn the_column_top_is_the_ground_over_a_bore() {
        let t = column_top(&Bore, &Flat(100.0), 100.0, 0.0, 0.0);
        assert!((t - 100.0).abs() < 0.01, "{t}");
    }

    #[test]
    fn texels_land_on_the_bore_ceiling_and_floor() {
        // from the axis, directions out of the rock as the mesher gives them: the floor's (up) finds the floor at 90 - sqrt(36 - 9) going back,
        // the ceiling's (down) the ceiling; the crossing the other way (the ceiling for the floor's texel) is walked past
        // (texels within a cell of their surface, as a control quad's are: the floor's 2 m over the floor, the ceiling's 2 m under the ceiling)
        let w0 = (36.0f64 - 9.0).sqrt();
        let (y0, y1) = (90.0 - w0 + 2.0, 90.0 + w0 - 2.0);
        let (d, n, r) = solve(&Bore, &Flat(100.0), &[[0.0, y0, 3.0], [0.0, y1, 3.0]], &[[0.0, 1.0, 0.0], [0.0, -1.0, 0.0]]);
        assert!(r[0] < 0.01 && r[1] < 0.01, "{r:?}");
        let (floor, ceil) = (y0 + d[0], y1 - d[1]);
        let w = (36.0f64 - 9.0).sqrt();
        assert!((floor - (90.0 - w)).abs() < 0.01, "floor at {floor}");
        assert!((ceil - (90.0 + w)).abs() < 0.01, "ceiling at {ceil}");
        assert!(n[0][1] > 0.5 && n[1][1] < -0.5, "floor up, ceiling down: {n:?}");
    }

    #[test]
    fn the_bore_floor_is_roofed_the_hill_is_not() {
        let floor = 90.0 - (36.0f64).sqrt();
        assert!(roofed(&Bore, &Flat(100.0), 0.0, floor, 0.0), "the bore floor");
        assert!(!roofed(&Bore, &Flat(100.0), 0.0, 100.0, 0.0), "the hill over it");
        assert!(!roofed(&Bore, &Flat(100.0), 40.0, 100.0, 0.0), "outside the change");
    }
}
