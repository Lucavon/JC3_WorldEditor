//! The heightfield under the volume: what a missing brick means. Either a height grid the caller hands in (copied), a C
//! callback (the game's own heights), or a flat plane (tests).
//!
//! The ground's signed distance at (x, y, z) is `(y - h) / sqrt(1 + |∇h|²)` (the vertical offset scaled to the slope, so the
//! field is close to a true distance on slopes); ∇h by central differences one voxel apart. A brick created by a brush starts
//! from exactly these values, so the field is continuous where stored and missing bricks meet.

use std::ffi::c_void;

/// `void heights(void* user, const double* xz, double* out, int64 n)`: n heights at the (x, z) pairs.
pub type HeightsFn = unsafe extern "C" fn(user: *mut c_void, xz: *const f64, out: *mut f64, n: i64);

pub enum Ground {
    Flat(f64),
    Grid(Grid),
    Callback { f: HeightsFn, user: *mut c_void },
}

// The callback's user pointer is the caller's business; the kernel calls it only from the thread that called the kernel.
unsafe impl Send for Ground {}
unsafe impl Sync for Ground {}

/// A height grid: `cols` x `rows` float32, sample (c, r) at world x = x0 + c·step and z = z0 + r·step, or, with `north_up`
/// (the builder's heightmaps: row 0 = Z max), z = z0 + (rows-1-r)·step. (x0, z0) is always the minimum-x, minimum-z
/// sample. Bilinear inside, clamped to the edge outside.
pub struct Grid {
    pub data: Vec<f32>,
    pub cols: usize,
    pub rows: usize,
    pub x0: f64,
    pub z0: f64,
    pub step: f64,
    pub north_up: bool,
}

impl Grid {
    #[inline]
    fn at(&self, c: usize, r: usize) -> f64 {
        let r = if self.north_up { self.rows - 1 - r } else { r };
        self.data[r * self.cols + c] as f64
    }

    pub fn height(&self, x: f64, z: f64) -> f64 {
        let fx = ((x - self.x0) / self.step).clamp(0.0, (self.cols - 1) as f64);
        let fz = ((z - self.z0) / self.step).clamp(0.0, (self.rows - 1) as f64);
        let c0 = (fx.floor() as usize).min(self.cols.saturating_sub(2));
        let r0 = (fz.floor() as usize).min(self.rows.saturating_sub(2));
        let (c1, r1) = ((c0 + 1).min(self.cols - 1), (r0 + 1).min(self.rows - 1));
        let tx = fx - c0 as f64;
        let tz = fz - r0 as f64;
        let a = self.at(c0, r0) * (1.0 - tx) + self.at(c1, r0) * tx;
        let b = self.at(c0, r1) * (1.0 - tx) + self.at(c1, r1) * tx;
        a * (1.0 - tz) + b * tz
    }
}

impl Ground {
    /// Heights at many (x, z) points.
    pub fn heights(&self, xz: &[[f64; 2]], out: &mut [f64]) {
        match self {
            Ground::Flat(h) => out.iter_mut().for_each(|o| *o = *h),
            Ground::Grid(g) => {
                for (o, p) in out.iter_mut().zip(xz) {
                    *o = g.height(p[0], p[1]);
                }
            }
            Ground::Callback { f, user } => {
                if !xz.is_empty() {
                    unsafe { f(*user, xz.as_ptr() as *const f64, out.as_mut_ptr(), xz.len() as i64) }
                }
            }
        }
    }
}

/// The ground over a rectangle of lattice columns [i0, i0+nx) x [k0, k0+nz): per column the height and 1/sqrt(1+|∇h|²).
pub struct Columns {
    pub i0: i32,
    pub k0: i32,
    pub nx: usize,
    pub nz: usize,
    pub h: Vec<f64>,
    pub inv: Vec<f64>,
}

impl Columns {
    pub fn new(g: &Ground, vs: f64, i0: i32, k0: i32, nx: usize, nz: usize) -> Columns {
        // heights with a one-column margin for the central differences
        let (mx, mz) = (nx + 2, nz + 2);
        let mut xz = Vec::with_capacity(mx * mz);
        for kz in 0..mz {
            for ix in 0..mx {
                xz.push([(i0 - 1 + ix as i32) as f64 * vs, (k0 - 1 + kz as i32) as f64 * vs]);
            }
        }
        let mut hh = vec![0.0; mx * mz];
        g.heights(&xz, &mut hh);
        let mut h = Vec::with_capacity(nx * nz);
        let mut inv = Vec::with_capacity(nx * nz);
        let inv2 = 1.0 / (2.0 * vs);
        for kz in 0..nz {
            for ix in 0..nx {
                let c = (kz + 1) * mx + ix + 1;
                let gx = (hh[c + 1] - hh[c - 1]) * inv2;
                let gz = (hh[c + mx] - hh[c - mx]) * inv2;
                h.push(hh[c]);
                inv.push(1.0 / (1.0 + gx * gx + gz * gz).sqrt());
            }
        }
        Columns { i0, k0, nx, nz, h, inv }
    }

    /// The ground's quantised value at lattice (i, j, k) (the column must be inside).
    #[inline]
    pub fn q(&self, i: i32, j: i32, k: i32, vs: f64) -> i16 {
        let c = (k - self.k0) as usize * self.nx + (i - self.i0) as usize;
        quant((j as f64 * vs - self.h[c]) * self.inv[c], vs)
    }

    #[inline]
    pub fn col(&self, i: i32, k: i32) -> (f64, f64) {
        let c = (k - self.k0) as usize * self.nx + (i - self.i0) as usize;
        (self.h[c], self.inv[c])
    }
}

/// Metres → stored units, rounded half away from zero, clamped to i16.
#[inline(always)]
pub fn quant(d: f64, vs: f64) -> i16 {
    let q = (d / vs * crate::Q).round();
    q.clamp(-32767.0, 32767.0) as i16
}

/// Stored units → metres.
#[inline(always)]
pub fn dequant(q: i16, vs: f64) -> f64 {
    q as f64 * (vs / crate::Q)
}
