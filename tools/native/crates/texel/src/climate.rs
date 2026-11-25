//! `earth_climate.Climate.weights` and `terrain_climate.Climate`: the zone shares of a texel (float32), the dither field, the one-hot `pick`, and the
//! share-weighted `blend`. The per-zone palettes live in `ZoneTables`; which zones are active and which materials a patch holds come with the patch.

use crate::{Palette, N_CLASSES};
use jc3_core::npmath::{clip_np, max_np, np_sum};
use jc3_core::{KernelError, Noise};

/// `terrain_climate.DITHER_SCALE`.
pub const DITHER_SCALE: f64 = 70.0;
/// `terrain_climate.BANK_EDGES`.
pub const BANK_EDGES: (f64, f64) = (2.0, 14.0);

/// One zone's palettes: `variants[class]` for the eight classes a zone repaints (the other entries are empty), and the optional bank and bed palettes.
#[derive(Clone, Debug)]
pub struct ZoneTables {
    pub variants: Vec<Palette>,
    pub bank: Option<Palette>,
    pub bed: Option<Palette>,
}

impl ZoneTables {
    pub fn new() -> Self {
        ZoneTables { variants: vec![Palette::default(); N_CLASSES], bank: None, bed: None }
    }
}

impl Default for ZoneTables {
    fn default() -> Self {
        Self::new()
    }
}

/// The raster of `earth_climate.Climate`: uint8 shares `[rows, cols, zones]`. A seam case holds only a window of it (`r0`, `c0` are the window's first row
/// and column in the full raster); the DLL passes the whole mapped file with both zero. A read outside the window is an error.
#[derive(Clone, Copy)]
pub struct Raster<'a> {
    pub data: &'a [u8],
    /// Rows and columns of the full raster.
    pub rows: usize,
    pub cols: usize,
    pub zones: usize,
    /// The window's own size and place.
    pub w_rows: usize,
    pub w_cols: usize,
    pub r0: usize,
    pub c0: usize,
    pub texel: f64,
    pub ox: f64,
    pub oz: f64,
}

impl Raster<'_> {
    /// `Climate._window`: the texel rows and columns (end exclusive) that `weights` reads for a box of world x / z.
    pub fn window(&self, x0: f64, z0: f64, x1: f64, z1: f64) -> (usize, usize, usize, usize) {
        // int(np.clip(np.floor(v) + plus, 0, n - 1)): the floor first, then the one added for the end, then the clip
        let cl = |v: f64, plus: f64, n: usize| clip_np(v.floor() + plus, 0.0, (n - 1) as f64) as i64 as usize;
        let c0 = cl((x0.min(x1) - self.ox) / self.texel - 0.5, 0.0, self.cols);
        let c1 = cl((x0.max(x1) - self.ox) / self.texel - 0.5, 1.0, self.cols) + 1;
        let r0 = cl((z0.min(z1) - self.oz) / self.texel - 0.5, 0.0, self.rows);
        let r1 = cl((z0.max(z1) - self.oz) / self.texel - 0.5, 1.0, self.rows) + 1;
        (r0, r1, c0, c1)
    }

    #[inline(always)]
    fn at(&self, r: usize, c: usize, k: usize) -> f32 {
        self.data[((r - self.r0) * self.w_cols + (c - self.c0)) * self.zones + k] as f32
    }

    /// `Climate.weights` for a call whose box is `win` (from `window`): the bilinear shares of one texel, float32, summing to 1. Written into `out[..zones]`.
    #[inline]
    pub fn weights(&self, win: (usize, usize, usize, usize), x: f64, z: f64, out: &mut [f32]) -> Result<(), KernelError> {
        let (r0, r1, c0, c1) = win;
        if r0 < self.r0 || c0 < self.c0 || r1 > self.r0 + self.w_rows || c1 > self.c0 + self.w_cols {
            return Err(KernelError::Refused("climate raster window does not hold the call".into()));
        }
        let (bw, bh) = (c1 - c0, r1 - r0);
        let u = clip_np((x - self.ox) / self.texel - 0.5, 0.0, (self.cols - 1) as f64) - c0 as f64;
        let v = clip_np((z - self.oz) / self.texel - 0.5, 0.0, (self.rows - 1) as f64) - r0 as f64;
        let iu = (jc3_core::npmath::trunc_i64(u.floor())).clamp(0, (bw as i64 - 2).max(0));
        let iv = (jc3_core::npmath::trunc_i64(v.floor())).clamp(0, (bh as i64 - 2).max(0));
        let fu = clip_np(u - iu as f64, 0.0, 1.0) as f32;
        let fv = clip_np(v - iv as f64, 0.0, 1.0) as f32;
        let iu1 = (iu + 1).min(bw as i64 - 1) as usize;
        let iv1 = (iv + 1).min(bh as i64 - 1) as usize;
        let (iu, iv) = (iu as usize, iv as usize);
        let nz = self.zones;
        let mut w = [0.0f32; crate::MAX_ZONES];
        for k in 0..nz {
            let a = self.at(r0 + iv, c0 + iu, k);
            let b = self.at(r0 + iv, c0 + iu1, k);
            let c = self.at(r0 + iv1, c0 + iu, k);
            let d = self.at(r0 + iv1, c0 + iu1, k);
            w[k] = (a * (1.0 - fu) + b * fu) * (1.0 - fv) + (c * (1.0 - fu) + d * fu) * fv;
        }
        let tot = max_np(np_sum(&w[..nz]), 1e-6f32);
        for k in 0..nz {
            out[k] = w[k] / tot;
        }
        Ok(())
    }
}

/// `Climate.shares` for the patch's active zones: the raster weights restricted to them and renormalised, all in float32. With every zone active
/// the raster weights stand as they are.
#[inline]
pub fn restrict(s: &mut [f32], active: &[bool], all_active: bool, lone: usize) {
    if all_active {
        return;
    }
    let nz = s.len();
    for k in 0..nz {
        s[k] *= if active[k] { 1.0 } else { 0.0 };
    }
    let tot = np_sum(&s[..]);
    if tot > 1e-6f32 {
        let d = max_np(tot, 1e-6f32);
        for v in s.iter_mut() {
            *v /= d;
        }
    } else {
        for (k, v) in s.iter_mut().enumerate() {
            *v = if k == lone { 1.0 } else { 0.0 };
        }
    }
}

/// `Climate.blend`: `s[0] * a[0] + s[1] * a[1] + ...` in float64, zone by zone, the first term first and every zone in (the shares widened exactly).
#[inline]
pub fn blend(s: &[f32], a: &[f64]) -> f64 {
    let mut v = s[0] as f64 * a[0];
    for k in 1..a.len() {
        v += s[k] as f64 * a[k];
    }
    v
}

/// `Climate.uniform`: the dither field in (0, 1) at a texel.
#[inline]
pub fn uniform(noise: &Noise, q: &[f64], fp: &[f64], x: f64, z: f64) -> f64 {
    let v = noise.fbm(x / DITHER_SCALE + 17.3, z / DITHER_SCALE - 4.1, 3, 2.0, 0.5);
    clip_np(crate::npx::interp(v, q, fp), 1e-6, 1.0 - 1e-6)
}

/// The zone `Climate.pick` chooses with dither `u`: the number of cumulative float32 shares below `u`, at most `nz - 1`.
#[inline]
pub fn pick_zone(s: &[f32], u: f64) -> usize {
    let mut cum = 0.0f32;
    let mut count = 0usize;
    for &v in s {
        cum += v;
        if u > cum as f64 {
            count += 1;
        }
    }
    count.min(s.len() - 1)
}
