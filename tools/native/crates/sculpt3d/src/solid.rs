//! The volume as the patch kernels' `jc3_core::solid::Solid` (moved here from `kern/src/solid.rs`, S3D-B's adapter): the one field the
//! bake, the editor's worker and the game's preview mesh read. Everything it answers comes from the stored bricks only (not from the
//! history), so a volume after any edits and undos answers like a fresh replay of the same log.
//!
//! Where no brick column stands within one voxel the field is the caller's ground (`Ground::ground`, the builder's own heights), not the
//! volume's quantised copy of it: a patch the sculpt never reached is meshed exactly as without the volume.

use crate::volume::Volume;
use crate::B;
use jc3_core::memo::Memo;
use jc3_core::solid::{Ground, Solid, V3};

impl Volume {
    /// Brick edge (m).
    #[inline]
    fn bw(&self) -> f64 {
        self.vs * B as f64
    }

    #[inline]
    fn brick_col(&self, x: f64, z: f64) -> [i32; 2] {
        let bw = self.bw();
        [(x / bw).floor() as i32, (z / bw).floor() as i32]
    }

    /// How far (m) from a change in the box (x0, z0, x1, z1) that reaches down to `low` the meshes can alter (`jc3_mesher::high_reach`).
    pub fn mesh_reach(&self, b: [f64; 4], low: f64) -> f64 {
        let bw = self.bw();
        let (lo, hi) = (self.brick_col(b[0], b[1]), self.brick_col(b[2], b[3]));
        let ends = || self.columns.iter().filter_map(|(c, l)| Some((c, *l.iter().next()?, *l.iter().next_back()?)));
        let inside = |c: &[i32; 2]| (lo[0]..=hi[0]).contains(&c[0]) && (lo[1]..=hi[1]).contains(&c[1]);
        let low = ends().filter(|e| inside(e.0)).map(|e| e.1 as f64 * bw).fold(low, f64::min);
        let out = |k: usize, c: i32| (lo[k] - c).max(c - hi[k]).max(0) as f64 * bw;
        let far = ends().map(|(c, _, top)| (out(0, c[0]).max(out(1, c[1])), (top + 1) as f64 * bw)).filter(|&(d, top)| jc3_mesher::rock_reach(low, top, d));
        jc3_mesher::high_reach(far.map(|f| f.0).fold(0.0, f64::max))
    }

    /// The brick box of every stored brick (bx0, by0, bz0, bx1, by1, bz1, inclusive), cached until a brick changes.
    pub fn brick_box(&self) -> Option<[i32; 6]> {
        // (a lock-free read once known: every `changed` of the mesher's threads asks it)
        *self.bbox.get_or_init(|| {
            let mut b: Option<[i32; 6]> = None;
            for (col, layers) in &self.columns {
                let (Some(&lo), Some(&hi)) = (layers.iter().next(), layers.iter().next_back()) else { continue };
                let n = [col[0], lo, col[1], col[0], hi, col[1]];
                b = Some(match b {
                    None => n,
                    Some(a) => [a[0].min(n[0]), a[1].min(n[1]), a[2].min(n[2]), a[3].max(n[3]), a[4].max(n[4]), a[5].max(n[5])],
                });
            }
            b
        })
    }

    /// Is there a brick column within one voxel of (x, z)? (Where the field is the volume's, not the ground's.)
    fn near_column(&self, x: f64, z: f64) -> Option<impl Iterator<Item = &std::collections::BTreeSet<i32>> + '_> {
        let vs = self.vs;
        let (a, b) = (self.brick_col(x - vs, z - vs), self.brick_col(x + vs, z + vs));
        let mut any = false;
        for bx in a[0]..=b[0] {
            for bz in a[1]..=b[1] {
                any |= self.columns.contains_key(&[bx, bz]);
            }
        }
        any.then(move || (a[0]..=b[0]).flat_map(move |bx| (a[1]..=b[1]).filter_map(move |bz| self.columns.get(&[bx, bz]))))
    }
}

impl Solid for Volume {
    fn dist(&self, p: V3, g: &dyn Ground) -> f64 {
        // (samples a voxel around `p` in bricks: then a brick column stands within one voxel)
        if let Some(d) = self.field_held(p) {
            return d;
        }
        if self.near_column(p[0], p[2]).is_some() {
            return self.field(p);
        }
        p[1] - g.ground(p[0], p[2])
    }

    fn changed(&self, x0: f64, z0: f64, x1: f64, z1: f64) -> bool {
        let Some(bb) = self.brick_box() else { return false };
        let vs = self.vs;
        let (a, b) = (self.brick_col(x0 - vs, z0 - vs), self.brick_col(x1 + vs, z1 + vs));
        if b[0] < bb[0] || a[0] > bb[3] || b[1] < bb[2] || a[1] > bb[5] {
            return false;
        }
        if ((b[0] - a[0] + 1) as i64) * ((b[1] - a[1] + 1) as i64) > self.columns.len() as i64 {
            return self.columns.keys().any(|c| c[0] >= a[0] && c[0] <= b[0] && c[1] >= a[1] && c[1] <= b[1]);
        }
        for bx in a[0]..=b[0] {
            for bz in a[1]..=b[1] {
                if self.columns.contains_key(&[bx, bz]) {
                    return true;
                }
            }
        }
        false
    }

    fn bounds(&self) -> Option<[f64; 6]> {
        let bw = self.bw();
        self.brick_box().map(|b| {
            [b[0] as f64 * bw, b[1] as f64 * bw, b[2] as f64 * bw, (b[3] + 1) as f64 * bw, (b[4] + 1) as f64 * bw, (b[5] + 1) as f64 * bw]
        })
    }

    fn memo(&self) -> Option<&Memo> {
        self.memo.as_deref().filter(|m| m.holds())
    }

    fn top(&self, x: f64, z: f64) -> Option<f64> {
        let bw = self.bw();
        self.near_column(x, z)?.filter_map(|l| l.iter().next_back()).max().map(|&hi| (hi + 1) as f64 * bw)
    }

    fn bottom(&self, x: f64, z: f64) -> Option<f64> {
        let bw = self.bw();
        self.near_column(x, z)?.filter_map(|l| l.iter().next()).min().map(|&lo| lo as f64 * bw)
    }

    fn air(&self, x: f64, y: f64, z: f64, top: f64) -> f64 {
        if self.near_column(x, z).is_none() {
            return y;
        }
        // the field is trilinear, so it is air wherever all four lattice columns around (x, z) are, up to the last height index before the first rock
        let at = |c: f64| (c / self.vs).floor() as i32;
        let (i, j, k) = (at(x), at(y), at(z));
        let mut to = at(top) + 1;
        for (di, dk) in [(0, 0), (1, 0), (0, 1), (1, 1)] {
            to = self.first_rock(i + di, k + dk, j, to) - 1;
            if to <= j {
                return y;
            }
        }
        to as f64 * self.vs
    }

    fn coarse_key(&self, x0: f64, z0: f64, x1: f64, z1: f64) -> u64 {
        let near = self.opt.iter().filter(|r| r.c[0] + r.r >= x0 && r.c[0] - r.r <= x1 && r.c[2] + r.r >= z0 && r.c[2] - r.r <= z1);
        jc3_core::memo::key_of(near.flat_map(|r| [r.c[0], r.c[1], r.c[2], r.r, r.tol].map(f64::to_bits)))
    }

    /// The largest tolerance of the optimize regions (the Optimize tool's spheres, restored by a replay too) that hold `p`; None outside them
    /// or where it is 0.
    fn coarse(&self, p: V3) -> Option<f64> {
        let mut t: Option<f64> = None;
        for r in &self.opt {
            let d = [p[0] - r.c[0], p[1] - r.c[1], p[2] - r.c[2]];
            if r.tol > 0.0 && d[0] * d[0] + d[1] * d[1] + d[2] * d[2] <= r.r * r.r {
                t = Some(t.map_or(r.tol, |v| v.max(r.tol)));
            }
        }
        t
    }
}
