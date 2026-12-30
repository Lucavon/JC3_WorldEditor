//! The game's rock rule on sculpted faces (docs/sculpt3d.md "Rock on sculpted faces"). Avalanche's terrain compiler picked the rock material of a mountain by its
//! shape (climate/terrainsystem, meta 161 `master_mountain`, the first line that holds): curvature over 0.05 = chipped, under -0.02 = rough; else by slope: under 75 degrees
//! eroded, 80 smooth, 95 stripes, steeper rough again. It also stored a darker tint in the hollows. This is that rule for a texel of a sculpted solid: one implementation for the build
//! (`kern::whole`), sculpts on the shipped land (`kern::vanilla`) and the game's quick view (`sculpt3d`'s `s3d_ground_texels`).
//!
//! Two things differ from the game's. The steps are short ramps, so two rocks meet in a graded border; and slope and curvature are shifted by a few metres' worth of noise first,
//! because a sculpted wall is far more regular than a mountain from a height map: without it a straight wall is one material, the look this rule is there to end.

use jc3_core::memo;
use jc3_core::solid::{roofed, Ground, Solid, V3};
use std::sync::Arc;

/// The forms of rock, in the order of a rule's material rows (`RockRule`).
pub const FORMS: usize = 6;
pub const CONVEX: usize = 0;
pub const CONCAVE: usize = 1;
pub const ERODED: usize = 2;
pub const SMOOTH: usize = 3;
pub const STRIPES: usize = 4;
pub const ROUGH: usize = 5;

/// The values of a [`Texel`] as numbers (`Texel::to_row`), for the C ABI.
pub const ROW: usize = 4 + FORMS;

/// How far a sculpt must have moved the surface (m, up or down) for the rule to start and to hold fully: ground it left alone keeps its materials, to the byte.
const MOVED: (f64, f64) = (0.5, 2.0);
/// Radius (m) of the ring the curvature is read on (the game's fits the points within 5 m).
const RING: f64 = 4.0;
/// The most the noise shifts the slope (degrees) and the curvature (1/m) before the rule reads them.
const VARY_SLOPE: f64 = 26.0;
const VARY_CURV: f64 = 0.075;
/// What of a bore's curvature counts (`texel`).
const UNDER_ROOF: f64 = 0.35;
/// The tint in a deep hollow, relative to flat rock (the shipped cliffs: 95 / 99 / 102 against 130 / 137 / 145).
const HOLLOW: [f64; 3] = [0.73, 0.725, 0.70];

/// The materials of each form where the sky is open, and those of the same rock that grow nothing (under a roof; everywhere on a palette without plants).
#[derive(Clone, Debug, PartialEq)]
pub struct RockRule {
    pub open: [i64; FORMS],
    pub bare: [i64; FORMS],
}

/// What the rule says of one texel.
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct Texel {
    /// How much of the texel's rock follows the rule: 0 where the sculpt did not move the surface.
    pub share: f64,
    /// The weight of each form (sum 1; all 0 in the default).
    pub w: [f64; FORMS],
    /// Factor on the patch's colour texture.
    pub shade: [f64; 3],
}

impl Default for Texel {
    fn default() -> Self {
        Texel { share: 0.0, w: [0.0; FORMS], shade: [1.0; 3] }
    }
}

impl Texel {
    pub fn to_row(&self) -> [f64; ROW] {
        let mut r = [0.0; ROW];
        r[0] = self.share;
        r[1..4].copy_from_slice(&self.shade);
        r[4..].copy_from_slice(&self.w);
        r
    }
    pub fn from_row(r: [f64; ROW]) -> Texel {
        Texel { share: r[0], shade: [r[1], r[2], r[3]], w: std::array::from_fn(|k| r[4 + k]) }
    }
}

fn ramp(from: f64, to: f64, x: f64) -> f64 {
    let t = ((x - from) / (to - from)).clamp(0.0, 1.0);
    t * t * (3.0 - 2.0 * t)
}

/// Smooth value noise in 3-D, -1..1, one lattice point every `size` m.
fn noise(p: V3, size: f64, seed: u32) -> f64 {
    let q = p.map(|c| c / size);
    let i = q.map(|c| c.floor());
    let f: V3 = std::array::from_fn(|a| {
        let t = q[a] - i[a];
        t * t * t * (t * (t * 6.0 - 15.0) + 10.0)
    });
    let at = |dx: i32, dy: i32, dz: i32| {
        let mut h = seed ^ 0x9e37_79b9;
        for (c, m) in [(i[0] as i32 + dx, 0x85eb_ca6bu32), (i[1] as i32 + dy, 0xc2b2_ae35), (i[2] as i32 + dz, 0x27d4_eb2f)] {
            h = (h ^ (c as u32).wrapping_mul(m)).rotate_left(13).wrapping_mul(0x1656_67b1);
        }
        h = (h ^ h >> 15).wrapping_mul(0x85eb_ca6b);
        h = (h ^ h >> 13).wrapping_mul(0xc2b2_ae35);
        (h ^ h >> 16) as f64 / u32::MAX as f64 * 2.0 - 1.0
    };
    let mix = |a: f64, b: f64, t: f64| a + (b - a) * t;
    let row = |dy: i32, dz: i32| mix(at(0, dy, dz), at(1, dy, dz), f[0]);
    mix(mix(row(0, 0), row(1, 0), f[1]), mix(row(0, 1), row(1, 1), f[1]), f[2])
}

/// Curvature of the solid's surface at `p` (unit normal `n`), 1/m, + = a bulge: the mean over eight directions of `2 h / r^2`, h = how far the surface has fallen away from the
/// tangent plane at `RING` m. Heights are crossings along `n`, not field values: beside a sculpt's bricks the field is the height over the ground, not a distance.
pub fn curvature(s: &dyn Solid, g: &dyn Ground, p: V3, n: V3) -> f64 {
    let cross = |a: V3, b: V3| [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]];
    let u = cross(if n[1].abs() < 0.9 { [0.0, 1.0, 0.0] } else { [1.0, 0.0, 0.0] }, n);
    let l = (u[0] * u[0] + u[1] * u[1] + u[2] * u[2]).sqrt();
    if !(l > 1e-9) {
        return 0.0;
    }
    let u = u.map(|c| c / l);
    let v = cross(n, u);
    // how far under q (along n) the surface lies: one Newton step with the field's own rate there
    let depth = |q: V3| {
        let f = s.dist(q, g);
        let to = if f > 0.0 { -1.0 } else { 1.0 };
        let rate = (f - s.dist([q[0] + n[0] * to, q[1] + n[1] * to, q[2] + n[2] * to], g)) * -to;
        (f / rate.max(0.3)).clamp(-RING, RING)
    };
    let here = depth(p);
    let mut sum = 0.0;
    for k in 0..8 {
        let (c, d) = DIRS[k];
        let (c, d) = (c * RING, d * RING);
        sum += depth([p[0] + u[0] * c + v[0] * d, p[1] + u[1] * c + v[1] * d, p[2] + u[2] * c + v[2] * d]) - here;
    }
    sum / 8.0 * 2.0 / (RING * RING)
}

const D: f64 = std::f64::consts::FRAC_1_SQRT_2;
const DIRS: [(f64, f64); 8] = [(1.0, 0.0), (D, D), (0.0, 1.0), (-D, D), (-1.0, 0.0), (-D, -D), (0.0, -1.0), (D, -D)];

/// The weight of each form at a slope (degrees, over 90 = leaning out) and a curvature.
pub fn weights(slope: f64, curv: f64) -> [f64; FORMS] {
    let convex = ramp(0.038, 0.062, curv);
    let concave = ramp(-0.012, -0.028, curv);
    let rest = 1.0 - convex - concave;
    let (a, b, c) = (ramp(73.0, 77.0, slope), ramp(78.5, 81.5, slope), ramp(92.0, 98.0, slope));
    let mut w = [0.0; FORMS];
    w[CONVEX] = convex;
    w[CONCAVE] = concave;
    w[ERODED] = rest * (1.0 - a);
    w[SMOOTH] = rest * a * (1.0 - b);
    w[STRIPES] = rest * b * (1.0 - c);
    w[ROUGH] = rest * c;
    w
}

/// The rule at the surface point `p` with the unit normal `n`; `Texel::default()` where the sculpt left the ground alone. Not so under a roof of the sculpt (`roofed`), where rock
/// takes the place of plants: the forms are given there too. And a bore is a hollow all round, which says nothing of its rock, so its curvature counts for a third: the relief of
/// the walls picks.
pub fn texel(s: &dyn Solid, g: &dyn Ground, p: V3, n: V3, roofed: bool) -> Texel {
    let share = ramp(MOVED.0, MOVED.1, (p[1] - g.ground(p[0], p[2])).abs());
    if share <= 0.0 && !roofed {
        return Texel::default();
    }
    let slope = n[1].clamp(-1.0, 1.0).acos().to_degrees() + VARY_SLOPE * (0.7 * noise(p, 26.0, 1) + 0.3 * noise(p, 8.0, 2));
    let curv = curvature(s, g, p, n) * if roofed { UNDER_ROOF } else { 1.0 } + VARY_CURV * (0.65 * noise(p, 17.0, 3) + 0.35 * noise(p, 6.0, 4));
    // (steep ground only: the colour of a meadow in a hollow is the plants' business)
    let dark = ramp(0.0, -0.05, curv) * (1.0 - ramp(0.64, 0.76, n[1])) * share;
    Texel { share, w: weights(slope, curv), shade: HOLLOW.map(|h| 1.0 - dark * (1.0 - h)) }
}

/// Does the surface point `p` lie under a roof of the sculpt (`roofed`), and what the rule says there.
pub type Row = (bool, Texel);

/// The row of the surface point `p` with the unit normal `n`; the default where no sculpt reaches its column.
pub fn row(s: &dyn Solid, g: &dyn Ground, p: V3, n: V3) -> Row {
    if !s.changed(p[0], p[2], p[0], p[2]) {
        return Default::default();
    }
    let r = roofed(s, g, p[0], p[1], p[2]);
    (r, texel(s, g, p, n, r))
}

/// The rows of a quad's texels, from the solid's memo where it has them (a quad no change came near keeps its rock). Empty: all are the default.
pub fn rows(s: &dyn Solid, g: &dyn Ground, p: &[V3], n: &[V3]) -> Arc<Vec<Row>> {
    let make = || {
        let v: Vec<Row> = p.iter().zip(n).map(|(&p, &n)| row(s, g, p, n)).collect();
        if v.iter().all(|r| *r == Row::default()) { Vec::new() } else { v }
    };
    let (Some(m), Some(&at)) = (s.memo(), p.first()) else { return Arc::new(make()) };
    // (told apart from a quad's solve, whose question is as long: `solve_quad`)
    m.keep(at, std::iter::once(!(p.len() as u64)).chain(p.iter().chain(n).flatten().map(|v| v.to_bits())), || {
        // the curvature reads the ring and a step of 1 m, the roof the column
        let mut b = memo::around(p, RING + 1.0);
        (b[1], b[4]) = (f64::MIN, f64::MAX);
        (make(), b)
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    struct Flat;
    impl Ground for Flat {
        fn ground(&self, _: f64, _: f64) -> f64 {
            0.0
        }
    }
    /// A ball of radius `.0` (rock inside; `.1` = -1: a hollow), or with radius 0 the slab under the plane x = 0.
    struct Ball(f64, f64);
    impl Solid for Ball {
        fn dist(&self, p: V3, _: &dyn Ground) -> f64 {
            if self.0 == 0.0 {
                return p[0];
            }
            ((p[0] * p[0] + p[1] * p[1] + p[2] * p[2]).sqrt() - self.0) * self.1
        }
        fn changed(&self, _: f64, _: f64, _: f64, _: f64) -> bool {
            true
        }
        fn bounds(&self) -> Option<[f64; 6]> {
            None
        }
    }

    #[test]
    fn curvature_is_the_balls() {
        for r in [12.0, 30.0, 80.0] {
            let out = curvature(&Ball(r, 1.0), &Flat, [r, 0.0, 0.0], [1.0, 0.0, 0.0]);
            let hole = curvature(&Ball(r, -1.0), &Flat, [r, 0.0, 0.0], [-1.0, 0.0, 0.0]);
            assert!((out * r - 1.0).abs() < 0.06, "ball of {r} m: {out}");
            assert!((hole * r + 1.0).abs() < 0.06, "hollow of {r} m: {hole}");
        }
        assert!(curvature(&Ball(0.0, 1.0), &Flat, [0.0, 50.0, 0.0], [1.0, 0.0, 0.0]).abs() < 1e-9);
        // a point off the surface (a texel lies up to some decimetres beside it) says the same
        let off = curvature(&Ball(30.0, 1.0), &Flat, [30.6, 0.0, 0.0], [1.0, 0.0, 0.0]);
        assert!((off * 30.0 - 1.0).abs() < 0.1, "{off}");
    }

    #[test]
    fn the_steps_are_the_games() {
        let top = |s: f64, c: f64| {
            let w = weights(s, c);
            assert!((w.iter().sum::<f64>() - 1.0).abs() < 1e-12 && w.iter().all(|&v| v >= 0.0), "{w:?}");
            (0..FORMS).max_by(|&a, &b| w[a].total_cmp(&w[b])).unwrap()
        };
        assert_eq!([top(50.0, 0.0), top(72.0, 0.0), top(77.8, 0.0), top(85.0, 0.0), top(110.0, 0.0)], [ERODED, ERODED, SMOOTH, STRIPES, ROUGH]);
        assert_eq!([top(85.0, 0.08), top(85.0, 0.04), top(85.0, -0.01), top(85.0, -0.03)], [CONVEX, STRIPES, STRIPES, CONCAVE]);
    }

    #[test]
    fn a_plain_wall_is_not_one_rock() {
        let wall = Ball(0.0, 1.0);
        let mut seen = [0usize; FORMS];
        let mut dark = 0;
        for y in (10..90).step_by(2) {
            for z in (0..200).step_by(2) {
                let t = texel(&wall, &Flat, [0.0, y as f64, z as f64], [1.0, 0.0, 0.0], false);
                assert_eq!(t.share, 1.0);
                assert!(t.shade.iter().all(|&v| (0.69..=1.0).contains(&v)));
                seen[(0..FORMS).max_by(|&a, &b| t.w[a].total_cmp(&t.w[b])).unwrap()] += 1;
                dark += (t.shade[0] < 0.9) as usize;
            }
        }
        let n: usize = seen.iter().sum();
        println!("forms of a plain wall: {seen:?}, {dark} dark, of {n}");
        assert!(seen.iter().all(|&k| k < n * 6 / 10) && seen.iter().filter(|&&k| k > n / 50).count() >= 4, "{seen:?} of {n}");
        assert!(dark > n / 50 && dark < n / 2, "{dark} of {n} dark");
    }

    #[test]
    fn ground_the_sculpt_left_alone_is_not_the_rules() {
        let near = texel(&Ball(0.0, 1.0), &Flat, [0.0, 0.4, 3.0], [1.0, 0.0, 0.0], false);
        assert_eq!(near, Texel::default());
        let under = texel(&Ball(0.0, 1.0), &Flat, [0.0, 0.0, 3.0], [1.0, 0.0, 0.0], true);
        assert!(under.share == 0.0 && under.shade == [1.0; 3] && (under.w.iter().sum::<f64>() - 1.0).abs() < 1e-12);
        assert_eq!(Texel::from_row(under.to_row()), under);
    }
}
