//! The lattice maths of the mesher: `yraw`, `_plane`, the deviation of a quad from its control surface, and `_quad_bad`. One IEEE operation at a time, in the order of the
//! Python (tools/native/PORTING.md): no `mul_add`, no reordering.

use crate::consts::{top_code, LATTICE};
use jc3_core::{clip_np, trunc_i64};
use jc3_surface::{sphere_code, YQ};

/// A row-major array of f64 (`[j, i]`: j along Z).
#[derive(Clone, Debug)]
pub struct Lat {
    pub w: usize,
    pub v: Vec<f64>,
}

impl Lat {
    #[inline(always)]
    pub fn at(&self, j: usize, i: usize) -> f64 {
        self.v[j * self.w + i]
    }

    /// The sub-array `[j0..j0 + h, i0..i0 + h]` as a new array (`Hx[E:E + n + 1, E:E + n + 1]`).
    pub fn window(&self, j0: usize, i0: usize, h: usize) -> Lat {
        let mut v = Vec::with_capacity(h * h);
        for j in j0..j0 + h {
            v.extend_from_slice(&self.v[j * self.w + i0..j * self.w + i0 + h]);
        }
        Lat { w: h, v }
    }
}

/// `yraw(y)` of one value: `np.clip(np.round((y + 128) * 65535 / 4352), 0, 65535).astype(np.int64)`.
#[inline(always)]
pub fn yraw(y: f64) -> i64 {
    let v = ((y + 128.0) * 65535.0 / 4352.0).round_ties_even();
    trunc_i64(clip_np(v, 0.0, 65535.0))
}

/// `yraw(a) * YQ - 128` of one raw value.
#[inline(always)]
pub fn dequant(r: i64) -> f64 {
    r as f64 * YQ - 128.0
}

/// `_plane` at the lattice point (row `r`, column `c`) of the (n + 1)^2 points of a quad whose corners are `c4` = (y00, y10, y01, y11): triangles (00, 01, 11), (00, 11, 10),
/// or with `flip` the other diagonal. `S = c / n` along X, `T = r / n` along Z, as `np.meshgrid(arange(n + 1) / n, ...)` gives them.
#[inline(always)]
pub fn plane_at(c4: &[f64; 4], n: usize, r: usize, c: usize, flip: bool) -> f64 {
    let [y00, y10, y01, y11] = *c4;
    let s = c as f64 / n as f64;
    let t = r as f64 / n as f64;
    if flip {
        if s + t <= 1.0 {
            y00 + (y10 - y00) * s + (y01 - y00) * t
        } else {
            y11 + (y01 - y11) * (1.0 - s) + (y10 - y11) * (1.0 - t)
        }
    } else if s <= t {
        y00 + (y11 - y01) * s + (y01 - y00) * t
    } else {
        y00 + (y10 - y00) * s + (y11 - y10) * t
    }
}

/// `float(np.abs(h - _plane(*c4, flip)).max())` over the (n + 1)^2 lattice points of the quad at (i, j) of `h`.
pub fn max_dev(h: &Lat, i: usize, j: usize, n: usize, c4: &[f64; 4], flip: bool) -> f64 {
    let mut m = f64::NEG_INFINITY;
    for r in 0..=n {
        for c in 0..=n {
            let d = (h.at(j + r, i + c) - plane_at(c4, n, r, c, flip)).abs();
            if d > m {
                m = d;
            }
        }
    }
    m
}

/// The deviation `dev` of the quad (i, j, n): `float(np.abs(h - _plane(*c4)).max())`, and with `best` the smaller of it and the flipped one (`min` takes the first on a tie).
pub fn deviation(h: &Lat, i: usize, j: usize, n: usize, c4: &[f64; 4], best: bool) -> f64 {
    let dev = max_dev(h, i, j, n, c4, false);
    if best {
        let d1 = max_dev(h, i, j, n, c4, true);
        if d1 < dev {
            return d1;
        }
    }
    dev
}

/// `c4` of the quad (i, j, n) from the quantised heights `yq`.
#[inline(always)]
pub fn corners(yq: &Lat, i: usize, j: usize, n: usize) -> [f64; 4] {
    [yq.at(j, i), yq.at(j, i + n), yq.at(j + n, i), yq.at(j + n, i + n)]
}

/// `_sphere_code` of the heights of the quad (i, j, n) at 2 m spacing with the quad's corner as the origin (`rim_cuts` / `_quad_bad`: "i, j even: same 4 m quantisation as
/// patch-local"), or at the patch-local position (`origin` = the quad's X, Z in m; `heightfield_mesh.info`).
pub fn code_of(h: &Lat, i: usize, j: usize, n: usize, x0: f64, z0: f64) -> i64 {
    let m = n + 1;
    let pts = (0..m * m).map(move |k| {
        let (r, c) = (k / m, k % m);
        [x0 + c as f64 * LATTICE, h.at(j + r, i + c), z0 + r as f64 * LATTICE]
    });
    sphere_code(pts, 9).0
}

/// `_quad_bad(Hx, yq, i, j, n, tol, diagonal)`: does the square quad (i, j, n) of lattice heights need a split: deviation > tol, or a sphere code above vanilla's largest for
/// its tile? The points are relative to the quad's corner (X, Z = `arange(n + 1) * LATTICE`).
pub fn quad_bad(hx: &Lat, yq: &Lat, i: usize, j: usize, n: usize, tol: f64, best: bool) -> bool {
    let c4 = corners(yq, i, j, n);
    let dev = deviation(hx, i, j, n, &c4, best);
    dev > tol || code_of(hx, i, j, n, 0.0, 0.0) > top_code(n)
}
