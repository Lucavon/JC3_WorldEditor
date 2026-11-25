//! `terrain_paint.Paint`: the painted ground layers (M1, V1) that `painted_weights` mixes over the material weights, and the painted canopy of
//! `forest_cover`. Per texel; the block-wide `.any()` shortcuts of the Python only skip layers whose share is zero everywhere in the call, and adding a
//! zero share changes no bit (`out + 0 * look`, `1 * c + 0 * land`), so a texel with no share from a layer skips it here.

use jc3_core::crt;
use jc3_core::npmath::{clip_np, min_np, trunc_i64};
use jc3_core::sampler::smoothstep;
use jc3_core::Noise;

/// `terrain_paint.TILE`, `STEP`: a tile is 256 x 256 samples, 2 m apart.
pub const TILE: i64 = 256;
pub const STEP: f64 = 2.0;

/// One layer's tiles: `index[tj - j0][ti - i0]` is the tile number in `stack` (-1: none); `stack` is `[tiles, 256, 256]` uint8.
#[derive(Clone, Copy)]
pub struct PaintStack<'a> {
    pub i0: i64,
    pub j0: i64,
    pub icols: usize,
    pub irows: usize,
    pub index: &'a [i32],
    pub stack: &'a [u8],
}

/// What a layer paints: the weights its class gets from `material_weights`, or a fixed ground mix `[(material id, weight)]` whose weights are divided by `total`
/// (Python's `sum`, passed in because CPython's float `sum` is compensated).
#[derive(Clone, Debug)]
pub enum Look {
    Class(usize),
    Ground { items: Vec<(i64, f64)>, total: f64 },
}

#[derive(Clone)]
pub struct PaintLayer<'a> {
    pub stack: Option<PaintStack<'a>>,
    pub slope: [f64; 2],
    pub height: [f64; 2],
    pub look: Look,
    /// `Paint.veg(k)["canopy"]`: 0.0 or 1.0.
    pub canopy: f64,
}

#[derive(Clone)]
pub struct PaintTables<'a> {
    pub x0: f64,
    pub z0: f64,
    pub layers: Vec<PaintLayer<'a>>,
    /// `_noise(seed + 909)`: the clump noise.
    pub clump: Noise<'a>,
}

impl PaintStack<'_> {
    /// `Paint._nodes` for one sample (gi, gj): the stored share 0..255, 0 outside the tiles.
    #[inline]
    fn node(&self, gi: i64, gj: i64) -> f64 {
        let (ti, tj) = (gi.div_euclid(TILE) - self.i0, gj.div_euclid(TILE) - self.j0);
        if ti < 0 || tj < 0 || ti >= self.icols as i64 || tj >= self.irows as i64 {
            return 0.0;
        }
        let n = self.index[tj as usize * self.icols + ti as usize];
        if n < 0 {
            return 0.0;
        }
        let (r, c) = (gj.rem_euclid(TILE) as usize, gi.rem_euclid(TILE) as usize);
        self.stack[(n as usize * 256 + r) * 256 + c] as f64
    }
}

impl PaintTables<'_> {
    /// `Paint.share(k, x, z)`: the layer's bilinear share 0..1.
    #[inline]
    pub fn share(&self, k: usize, x: f64, z: f64) -> f64 {
        let Some(st) = &self.layers[k].stack else { return 0.0 };
        let (u, v) = ((x - self.x0) / STEP, (z - self.z0) / STEP);
        let (i0, j0) = (trunc_i64(u.floor()), trunc_i64(v.floor()));
        let (fu, fv) = (u - i0 as f64, v - j0 as f64);
        let s = (st.node(i0, j0) * (1.0 - fu) + st.node(i0 + 1, j0) * fu) * (1.0 - fv) + (st.node(i0, j0 + 1) * (1.0 - fu) + st.node(i0 + 1, j0 + 1) * fu) * fv;
        s / 255.0
    }

    /// `Paint._clump_noise`.
    #[inline]
    pub fn clump_noise(&self, x: f64, z: f64) -> f64 {
        let u = 0.5 + 0.5 * clip_np(self.clump.fbm(x / 10.0, z / 10.0, 3, 2.0, 0.5) * 1.6, -1.0, 1.0);
        clip_np(u, 0.1, 0.9)
    }

    /// `Paint._clumped(k, x, z, h, slope, u)` with the share `s` of the layer at the texel.
    #[inline]
    pub fn clumped(&self, k: usize, s: f64, h: f64, slope: f64, u: f64) -> f64 {
        if s == 0.0 {
            return 0.0;
        }
        let l = &self.layers[k];
        let [lo, hi] = l.slope;
        let s = if lo > 0.0 { s * smoothstep(lo - 5.0, lo, slope) * (1.0 - smoothstep(hi, hi + 5.0, slope)) } else { s * (1.0 - smoothstep(hi, hi + 5.0, slope)) };
        let [lo, hi] = l.height;
        let s = s * smoothstep(lo - 5.0, lo, h) * (1.0 - smoothstep(hi, hi + 5.0, h));
        smoothstep(-0.1, 0.1, s - u) * if s > 0.0 { 1.0 } else { 0.0 }
    }

    /// `Paint.cover(c, x, z, h, slope, seed)` for one texel: the far-forest coverage with the painted canopy (on land).
    #[inline]
    pub fn cover(&self, c: f64, x: f64, z: f64, h: f64, slope: f64) -> f64 {
        let u = self.clump_noise(x, z);
        // veg_shares: the clumped shares, scaled to a sum of at most 1 (layers with a zero share add nothing)
        let mut sh = [0.0f64; crate::MAX_LAYERS];
        let mut any = false;
        let nl = self.layers.len().min(crate::MAX_LAYERS);
        let mut tot = 0.0f64;
        for k in 0..nl {
            let s = self.clumped(k, self.share(k, x, z), h, slope, u);
            if s != 0.0 {
                any = true;
            }
            sh[k] = s;
            tot = tot + s;
        }
        if !any {
            return c;
        }
        let scale = if tot > 1.0 { 1.0 / jc3_core::npmath::max_np(tot, 1e-9) } else { 1.0 };
        let mut s_sum = 0.0f64;
        let mut cv = 0.0f64;
        for k in 0..nl {
            let s = sh[k] * scale;
            s_sum = s_sum + s;
            cv = cv + s * self.layers[k].canopy;
        }
        let land = smoothstep(0.0, 2.0, h);
        (1.0 - s_sum) * c + cv * land
    }

    /// `Paint.apply`'s scalar parts for one texel: `free` and the slope in degrees.
    #[inline]
    pub fn free_slope(m: &[f64], ny: f64) -> (f64, f64) {
        use crate::{PAD, ROAD, SEA, YARD};
        let locked = ((0.0 + m[PAD]) + m[YARD]) + m[ROAD];
        let free = clip_np(1.0 - m[SEA] - locked, 0.0, 1.0);
        let slope = crate::npx::degrees(crt::acos(clip_np(ny, -1.0, 1.0)));
        (free, slope)
    }

    /// `scale` and `min(tot, 1)` of the layers' shares.
    #[inline]
    pub fn scale(tot: f64) -> (f64, f64) {
        let scale = if tot > 1.0 { 1.0 / jc3_core::npmath::max_np(tot, 1e-9) } else { 1.0 };
        (scale, min_np(tot, 1.0))
    }
}
