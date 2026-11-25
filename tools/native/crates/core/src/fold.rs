//! T6c: the fold of the ground sheet (`terrain_carve.FoldField`) at patch time. The field itself (cross sections, rasters, column tops, self-intersection checks) is built once by
//! `terrain_carve.py` and handed over as arrays; this is what the kernels do with it, point by point: the delta, the fold surface `M`, its frame and normal, the column top the
//! far LODs and the classes read, the region that forces 4 m quads, and the solve of the texels along the vertex directions.
//!
//! Everything but the 3 x 3 solve is the Python's arithmetic. `np.linalg.solve` and `det` were LAPACK's, whose rounding depends on the CPU; here the same factorisation (partial
//! pivoting) in plain arithmetic.

use crate::crt::hypot;
use crate::npmath::{clip_np, max_np, trunc_i64};
use crate::sampler::HeightSampler;

/// `terrain_carve.RES`: metres between the raster's nodes.
pub const RES: f64 = 0.5;
const DU: f64 = 1.0;
const EPS: f64 = 1e-6;

pub type V3 = [f64; 3];

/// One carve's raster: `d` = delta (nz x nx x 3 float64, row = z), `top` = the column top (nz x nx float64, NaN where no fold covers the node).
#[derive(Clone, Copy)]
pub struct Raster<'a> {
    pub x0: f64,
    pub z0: f64,
    pub nx: usize,
    pub nz: usize,
    pub d: &'a [f64],
    pub top: &'a [f64],
}

impl Raster<'_> {
    #[inline(always)]
    fn inbox(&self, x: f64, z: f64) -> bool {
        x >= self.x0 && x <= self.x0 + (self.nx - 1) as f64 * RES && z >= self.z0 && z <= self.z0 + (self.nz - 1) as f64 * RES
    }

    /// (i, j, fu, fv) of `_bilin`.
    #[inline(always)]
    fn cell(&self, x: f64, z: f64) -> (usize, usize, f64, f64) {
        let u = clip_np((x - self.x0) / RES, 0.0, (self.nx - 1) as f64 - 1e-9);
        let v = clip_np((z - self.z0) / RES, 0.0, (self.nz - 1) as f64 - 1e-9);
        let (i, j) = (trunc_i64(u), trunc_i64(v));
        (i as usize, j as usize, u - i as f64, v - j as f64)
    }
}

/// One cliff's line, for `near`: its box, strip half width and the (n x 2) smoothed line.
#[derive(Clone, Copy)]
pub struct Line<'a> {
    pub bbox: [f64; 4],
    pub w: f64,
    pub c: &'a [f64],
}

/// `terrain_carve.FoldField`, as the kernels read it.
pub struct FoldLayer<'a> {
    pub rasters: Vec<Raster<'a>>,
    pub lines: Vec<Line<'a>>,
}

impl FoldLayer<'_> {
    /// `FoldField.delta`: the sum over the rasters that hold the point.
    pub fn delta(&self, x: f64, z: f64) -> V3 {
        let mut o = [0.0f64; 3];
        for r in &self.rasters {
            if !r.inbox(x, z) {
                continue;
            }
            let (i, j, fu, fv) = r.cell(x, z);
            let a = |jj: usize, ii: usize, c: usize| r.d[(jj * r.nx + ii) * 3 + c];
            for (c, v) in o.iter_mut().enumerate() {
                *v += (a(j, i, c) * (1.0 - fu) + a(j, i + 1, c) * fu) * (1.0 - fv) + (a(j + 1, i, c) * (1.0 - fu) + a(j + 1, i + 1, c) * fu) * fv;
            }
        }
        o
    }

    /// `FoldField.influence`, one point.
    #[inline]
    pub fn influence(&self, x: f64, z: f64, tol: f64) -> bool {
        let d = self.delta(x, z);
        (d[0] * d[0] + d[1] * d[1] + d[2] * d[2]).sqrt() > tol
    }

    /// `FoldField.near`, `margin` 4 m as the mesher asks it: does the world box come within `margin` of a fold?
    pub fn near(&self, x0: f64, z0: f64, x1: f64, z1: f64, margin: f64) -> bool {
        let (cx, cz, hd) = ((x0 + x1) / 2.0, (z0 + z1) / 2.0, hypot(x1 - x0, z1 - z0) / 2.0);
        for l in &self.lines {
            if !(l.bbox[0] - margin - hd <= cx && cx <= l.bbox[2] + margin + hd && l.bbox[1] - margin - hd <= cz && cz <= l.bbox[3] + margin + hd) {
                continue;
            }
            let mut m = f64::INFINITY;
            for c in l.c.chunks(2) {
                let d = hypot(c[0] - cx, c[1] - cz);
                if d < m {
                    m = d;
                }
            }
            if m <= l.w + margin + hd + DU {
                return true;
            }
        }
        false
    }

    /// `FoldField.column_top` given H at the point: the fold's top where a raster's node values cover the column, else `y`.
    pub fn column_top(&self, y: f64, x: f64, z: f64) -> f64 {
        let mut out = y;
        for r in &self.rasters {
            if !r.inbox(x, z) {
                continue;
            }
            let (i, j, fu, fv) = r.cell(x, z);
            let t = |jj: usize, ii: usize| r.top[jj * r.nx + ii];
            let c4 = [t(j, i), t(j, i + 1), t(j + 1, i), t(j + 1, i + 1)];
            if c4.iter().all(|v| v.is_finite()) {
                let w4 = [(1.0 - fu) * (1.0 - fv), fu * (1.0 - fv), (1.0 - fu) * fv, fu * fv];
                // np.sum of four: 0 + a + b + c + d
                out = 0.0 + c4[0] * w4[0] + c4[1] * w4[1] + c4[2] * w4[2] + c4[3] * w4[3];
            }
        }
        out
    }
}

/// `FoldField.M`: the fold surface point of the lattice point (x, z), over the ground without the folds.
#[inline]
pub fn m(h: &HeightSampler<'_>, f: &FoldLayer<'_>, x: f64, z: f64) -> V3 {
    let d = f.delta(x, z);
    [x + d[0], h.base_height(x, z) + d[1], z + d[2]]
}

/// `FoldField.frame`: (M, dM/dx, dM/dz), central differences of 0.05 m.
pub fn frame(h: &HeightSampler<'_>, f: &FoldLayer<'_>, x: f64, z: f64) -> (V3, V3, V3) {
    let e = 0.05f64;
    let p = m(h, f, x, z);
    let (a, b) = (m(h, f, x + e, z), m(h, f, x - e, z));
    let (c, d) = (m(h, f, x, z + e), m(h, f, x, z - e));
    let de = 2.0 * e;
    let mx = [(a[0] - b[0]) / de, (a[1] - b[1]) / de, (a[2] - b[2]) / de];
    let mz = [(c[0] - d[0]) / de, (c[1] - d[1]) / de, (c[2] - d[2]) / de];
    (p, mx, mz)
}

#[inline(always)]
fn cross(a: V3, b: V3) -> V3 {
    [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]]
}

#[inline(always)]
fn norm(a: V3) -> f64 {
    (a[0] * a[0] + a[1] * a[1] + a[2] * a[2]).sqrt()
}

/// The unit normal of a frame's tangents (`cross(Mz, Mx)`, +Y on unfolded ground).
#[inline]
pub fn unit_normal(mx: V3, mz: V3) -> V3 {
    let n = cross(mz, mx);
    let l = max_np(norm(n), EPS);
    [n[0] / l, n[1] / l, n[2] / l]
}

/// `FoldField.normal`.
pub fn normal(h: &HeightSampler<'_>, f: &FoldLayer<'_>, x: f64, z: f64) -> V3 {
    let (_, mx, mz) = frame(h, f, x, z);
    unit_normal(mx, mz)
}

/// LU with partial pivoting of a 3 x 3 (the first of equal pivots): (determinant, the solution of `a x = b`). What `det` and `solve` did through LAPACK.
fn solve3(mut a: [V3; 3], mut b: V3) -> (f64, V3) {
    let mut det = 1.0f64;
    for c in 0..3 {
        let mut p = c;
        for r in c + 1..3 {
            if a[r][c].abs() > a[p][c].abs() {
                p = r;
            }
        }
        if p != c {
            a.swap(p, c);
            b.swap(p, c);
            det = -det;
        }
        det *= a[c][c];
        if a[c][c] == 0.0 {
            return (0.0, [0.0; 3]);
        }
        for r in c + 1..3 {
            let f = a[r][c] / a[c][c];
            for k in c + 1..3 {
                a[r][k] -= f * a[c][k];
            }
            b[r] -= f * b[c];
        }
    }
    let mut x = [0.0f64; 3];
    for c in (0..3).rev() {
        let mut v = b[c];
        for k in c + 1..3 {
            v -= a[c][k] * x[k];
        }
        x[c] = v / a[c][c];
    }
    (det, x)
}

/// `FoldField.solve`: d along `dv` and the surface normal for the texels `b` (world) with directions `dv`, starting from their param points `p0` (world X, Z). Damped Newton on
/// `B + D d = M(p)`, all texels together (one iteration count for the batch): a step that does not lower the residual is halved, up to 5 times. Returns (d, normal, residual m).
pub fn solve(h: &HeightSampler<'_>, f: &FoldLayer<'_>, b: &[V3], dv: &[V3], p0: &[[f64; 2]]) -> (Vec<f64>, Vec<V3>, Vec<f64>) {
    let n = b.len();
    let mut d = vec![0.0f64; n];
    let mut p: Vec<[f64; 2]> = p0.to_vec();
    let frames = |p: &[[f64; 2]]| -> Vec<(V3, V3, V3)> { p.iter().map(|q| frame(h, f, q[0], q[1])).collect() };
    let res = |b: V3, dv: V3, d: f64, m: V3| norm([b[0] + dv[0] * d - m[0], b[1] + dv[1] * d - m[1], b[2] + dv[2] * d - m[2]]);
    let mut fr = frames(&p);
    let mut rn: Vec<f64> = (0..n).map(|i| res(b[i], dv[i], d[i], fr[i].0)).collect();
    let mut step = vec![[0.0f64; 3]; n];
    let (mut d2, mut p2, mut r2) = (vec![0.0f64; n], vec![[0.0f64; 2]; n], vec![0.0f64; n]);
    let mut lam = vec![1.0f64; n];
    for _ in 0..30 {
        let mx = rn.iter().fold(f64::NEG_INFINITY, |a, &v| if v > a || v.is_nan() { v } else { a });
        if mx < 1e-5 {
            break;
        }
        for i in 0..n {
            let (m, mx, mz) = fr[i];
            let r = [b[i][0] + dv[i][0] * d[i] - m[0], b[i][1] + dv[i][1] * d[i] - m[1], b[i][2] + dv[i][2] * d[i] - m[2]];
            // the columns D, -Mx, -Mz, the right side -R
            let j = [[dv[i][0], -mx[0], -mz[0]], [dv[i][1], -mx[1], -mz[1]], [dv[i][2], -mx[2], -mz[2]]];
            let (det, x) = solve3(j, [-r[0], -r[1], -r[2]]);
            let good = det.abs() > 1e-9;
            step[i] = if good { [clip_np(x[0], -8.0, 8.0), clip_np(x[1], -8.0, 8.0), clip_np(x[2], -8.0, 8.0)] } else { [0.0; 3] };
            lam[i] = 1.0;
        }
        for _ in 0..6 {
            let mut any = false;
            for i in 0..n {
                d2[i] = d[i] + lam[i] * step[i][0];
                p2[i] = [p[i][0] + lam[i] * step[i][1], p[i][1] + lam[i] * step[i][2]];
                r2[i] = res(b[i], dv[i], d2[i], m(h, f, p2[i][0], p2[i][1]));
                any |= r2[i] >= rn[i];
            }
            if !any {
                break;
            }
            for i in 0..n {
                if r2[i] >= rn[i] {
                    lam[i] *= 0.5;
                }
            }
        }
        for i in 0..n {
            if r2[i] < rn[i] {
                d[i] = d2[i];
                p[i] = p2[i];
            }
        }
        fr = frames(&p);
        for i in 0..n {
            rn[i] = res(b[i], dv[i], d[i], fr[i].0);
        }
    }
    let nrm: Vec<V3> = fr.iter().map(|&(_, mx, mz)| unit_normal(mx, mz)).collect();
    (d, nrm, rn)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn solve3_inverts_a_matrix_that_needs_pivoting() {
        let (det, x) = solve3([[0.0, 2.0, 1.0], [1.0, 0.0, 0.0], [3.0, 0.0, 1.0]], [5.0, 1.0, 6.0]);
        assert!((det + 2.0).abs() < 1e-12, "{det}");
        for (a, b) in x.iter().zip([1.0, 1.0, 3.0]) {
            assert!((a - b).abs() < 1e-12, "{x:?}");
        }
    }

    #[test]
    fn a_singular_matrix_has_no_determinant() {
        assert_eq!(solve3([[1.0, 2.0, 3.0], [2.0, 4.0, 6.0], [0.0, 1.0, 1.0]], [1.0, 1.0, 1.0]).0.abs() < 1e-12, true);
    }

    #[test]
    fn the_layer_reads_delta_and_top_in_its_box_only() {
        // 3 x 2 nodes, 0.5 m apart, from (10, 20): delta 2 on x, top 5 where finite
        let (nx, nz) = (3usize, 2usize);
        let d: Vec<f64> = (0..nx * nz).flat_map(|_| [2.0, 0.0, 0.0]).collect();
        let mut top = vec![5.0; nx * nz];
        top[5] = f64::NAN;
        let f = FoldLayer { rasters: vec![Raster { x0: 10.0, z0: 20.0, nx, nz, d: &d, top: &top }], lines: vec![] };
        assert_eq!(f.delta(10.25, 20.25), [2.0, 0.0, 0.0]);
        assert_eq!(f.delta(9.0, 20.25), [0.0, 0.0, 0.0]);
        assert_eq!(f.column_top(1.0, 10.25, 20.25), 5.0, "every node of the cell is finite");
        assert_eq!(f.column_top(1.0, 10.75, 20.25), 1.0, "a node of the cell has no top: the ground");
        assert_eq!(f.column_top(1.0, 9.0, 20.25), 1.0, "outside the raster");
        assert!(f.influence(10.25, 20.25, 1e-4));
    }
}
