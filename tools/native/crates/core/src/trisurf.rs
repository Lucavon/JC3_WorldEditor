//! A surface given as triangles (S3D on vanilla land: the game's own displaced LOD 9 surface, one fine triangle pair per 2 x 2 texels), and where a ray
//! along a texel's direction meets it: the 3-D ground the band between vanilla's mesh and a sculpt is solved onto (`kern/src/vanilla.rs`), so a cliff stays
//! a cliff instead of the 2-D heightmap's one height per column.

use crate::solid::V3;
use std::collections::HashMap;

/// XZ cell of the lookup grid (m).
const CELL: f64 = 4.0;

pub struct TriSurface {
    pub tris: Vec<[V3; 3]>,
    grid: HashMap<(i64, i64), Vec<u32>>,
}

#[inline]
fn sub(a: V3, b: V3) -> V3 {
    [a[0] - b[0], a[1] - b[1], a[2] - b[2]]
}
#[inline]
fn cross(a: V3, b: V3) -> V3 {
    [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]]
}
#[inline]
fn dot(a: V3, b: V3) -> f64 {
    a[0] * b[0] + a[1] * b[1] + a[2] * b[2]
}

impl TriSurface {
    pub fn new(tris: Vec<[V3; 3]>) -> TriSurface {
        let mut grid: HashMap<(i64, i64), Vec<u32>> = HashMap::new();
        for (k, t) in tris.iter().enumerate() {
            let (x0, x1) = (t[0][0].min(t[1][0]).min(t[2][0]), t[0][0].max(t[1][0]).max(t[2][0]));
            let (z0, z1) = (t[0][2].min(t[1][2]).min(t[2][2]), t[0][2].max(t[1][2]).max(t[2][2]));
            for i in (x0 / CELL).floor() as i64..=(x1 / CELL).floor() as i64 {
                for j in (z0 / CELL).floor() as i64..=(z1 / CELL).floor() as i64 {
                    grid.entry((i, j)).or_default().push(k as u32);
                }
            }
        }
        TriSurface { tris, grid }
    }

    /// The hit of p + t d nearest to t = 0 with |t| <= reach (d need not be unit: t is in d's units), and the hit triangle's unit normal turned to d's side.
    pub fn ray(&self, p: V3, d: V3, reach: f64) -> Option<(f64, V3)> {
        let dl = dot(d, d).sqrt();
        if dl == 0.0 {
            return None;
        }
        // the cells the segment crosses in X / Z (sampled at half a cell)
        let n = ((2.0 * reach * dl) / (CELL / 2.0)).ceil().max(1.0) as i64;
        let mut cells: Vec<(i64, i64)> = Vec::new();
        for s in 0..=n {
            let t = -reach + 2.0 * reach * s as f64 / n as f64;
            let c = (((p[0] + d[0] * t) / CELL).floor() as i64, ((p[2] + d[2] * t) / CELL).floor() as i64);
            for di in -1..=1 {
                for dj in -1..=1 {
                    let cc = (c.0 + di, c.1 + dj);
                    if !cells.contains(&cc) {
                        cells.push(cc);
                    }
                }
            }
        }
        let mut best: Option<(f64, V3)> = None;
        let mut seen: Vec<u32> = Vec::new();
        for c in cells {
            for &k in self.grid.get(&c).map_or(&[][..], |v| &v[..]) {
                if seen.contains(&k) {
                    continue;
                }
                seen.push(k);
                let [a, b, cv] = self.tris[k as usize];
                let (e1, e2) = (sub(b, a), sub(cv, a));
                let h = cross(d, e2);
                let det = dot(e1, h);
                if det.abs() < 1e-12 {
                    continue;
                }
                let s = sub(p, a);
                let u = dot(s, h) / det;
                if !(-1e-9..=1.0 + 1e-9).contains(&u) {
                    continue;
                }
                let q = cross(s, e1);
                let v = dot(d, q) / det;
                if v < -1e-9 || u + v > 1.0 + 1e-9 {
                    continue;
                }
                let t = dot(e2, q) / det;
                if t.abs() > reach || best.is_some_and(|(bt, _)| bt.abs() <= t.abs()) {
                    continue;
                }
                let mut nrm = cross(e1, e2);
                let l = dot(nrm, nrm).sqrt();
                if l == 0.0 {
                    continue;
                }
                nrm = [nrm[0] / l, nrm[1] / l, nrm[2] / l];
                if dot(nrm, d) < 0.0 {
                    nrm = [-nrm[0], -nrm[1], -nrm[2]];
                }
                best = Some((t, nrm));
            }
        }
        best
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_vertical_ray_meets_a_tilted_plane_and_a_wall() {
        // the plane y = 10 + 0.5 x over x, z in 0..20, as two triangles
        let f = |x: f64, z: f64| [x, 10.0 + 0.5 * x, z];
        let s = TriSurface::new(vec![[f(0.0, 0.0), f(0.0, 20.0), f(20.0, 20.0)], [f(0.0, 0.0), f(20.0, 20.0), f(20.0, 0.0)]]);
        let (t, n) = s.ray([6.0, 0.0, 7.0], [0.0, 1.0, 0.0], 30.0).unwrap();
        assert!((t - 13.0).abs() < 1e-9, "{t}");
        assert!(n[1] > 0.8);
        // from above, looking down: t negative along +y
        let (t, _) = s.ray([6.0, 20.0, 7.0], [0.0, 1.0, 0.0], 30.0).unwrap();
        assert!((t + 7.0).abs() < 1e-9, "{t}");
        assert!(s.ray([6.0, 20.0, 7.0], [0.0, 1.0, 0.0], 5.0).is_none());
        // a vertical wall x = 5: a horizontal ray finds it, which no height field can hold
        let w = TriSurface::new(vec![[[5.0, 0.0, 0.0], [5.0, 30.0, 0.0], [5.0, 30.0, 30.0]], [[5.0, 0.0, 0.0], [5.0, 30.0, 30.0], [5.0, 0.0, 30.0]]]);
        let (t, _) = w.ray([1.0, 12.0, 9.0], [1.0, 0.0, 0.0], 10.0).unwrap();
        assert!((t - 4.0).abs() < 1e-9);
    }
}
