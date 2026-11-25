//! The island horizon bake of `tools/re/terrain_gen_maps.py` (not the world maps' line sweeps of `horizon.rs`): `_horizon_rect` over one pixel rectangle of one slice,
//! with `IslandGrid.sample` and `bc4_encode_block`. Python decodes the vanilla map (`old`, float32) and keeps the slices, the dirty tiles and the files.
//!
//! dtypes, as numpy has them: the pixel centres `c`, the slab range `s0` / `s1` (float32 zeros and inf promoted by the float64 slab values), the rays and `sample` are
//! float64, the grid `h` is float32 read into float64 maths; `new = f32(maximum(old, best))`, `changed = new > old + 0.5` in float32; `vals = new / 4096 * 255` in
//! float32; the BC4 palette in float32. `np.sort` of the two slab ends is "swap when the second is less" (a signed zero may come out either way there: it never reaches
//! a byte, since it is only ever added to a pixel centre or subtracted from a height). Rays are independent: threads change nothing.

use crate::par::Opts;
use jc3_core::npmath::{clip_np, max_np, min_np};
use rayon::prelude::*;

/// The layer's 8 m grid (`IslandGrid`): `h` is (nz, nx) float32, row j = z.
pub struct Grid<'a> {
    pub h: &'a [f32],
    pub nx: usize,
    pub nz: usize,
    pub gx0: f64,
    pub gz0: f64,
    pub gw: f64,
    pub gd: f64,
    pub grid: f64,
    pub bias: f64,
}

impl Grid<'_> {
    /// `IslandGrid.sample(x, z)` for one point.
    #[inline(always)]
    pub fn sample(&self, x: f64, z: f64) -> f64 {
        let fx = clip_np((x - self.gx0) / self.grid, 0.0, self.nx as f64 - 1.001);
        let fz = clip_np((z - self.gz0) / self.grid, 0.0, self.nz as f64 - 1.001);
        let (i, j) = (fx as i32 as usize, fz as i32 as usize); // astype(int32): fx >= 0
        let (ax, az) = (fx - i as f64, fz - j as f64);
        let r0 = j * self.nx;
        let r1 = r0 + self.nx;
        let (h00, h01, h10, h11) = (self.h[r0 + i] as f64, self.h[r0 + i + 1] as f64, self.h[r1 + i] as f64, self.h[r1 + i + 1] as f64);
        (h00 * (1.0 - ax) + h01 * ax) * (1.0 - az) + (h10 * (1.0 - ax) + h11 * ax) * az
    }
}

/// One slice's sun and the bake's settings (`ctx` of `horizon_slice`).
pub struct Sun {
    pub ux: f64,
    pub uz: f64,
    pub tan_e: f64,
    pub step: f64,
    pub hmax: f64,
    pub cap: bool,
}

/// What `_horizon_rect` returns: pixels raised, the largest rise (float32 as f64), blocks written.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct RectResult {
    pub px: i64,
    pub max_rise: f64,
    pub blocks: i64,
}

/// numpy's `<` for floats in a sort: NaN goes last.
#[inline(always)]
#[allow(clippy::eq_op)]
fn sort_lt(a: f64, b: f64) -> bool {
    a < b || (b != b && a == a)
}

/// `np.sort(np.stack([p, q]), 0)` for one pixel.
#[inline(always)]
fn sort2(p: f64, q: f64) -> (f64, f64) {
    if sort_lt(q, p) {
        (q, p)
    } else {
        (p, q)
    }
}

/// `bc4_encode_block(v)`: 16 float32 values in row order -> 8 bytes.
#[allow(clippy::eq_op)]
pub fn bc4_encode_block(v: &[f32; 16]) -> [u8; 8] {
    let (mut mx, mut mn) = (v[0], v[0]);
    for &x in &v[1..] {
        mx = max_np(mx, x);
        mn = min_np(mn, x);
    }
    let mut hi = (mx as f64).ceil().min(255.0) as i64; // int(min(255, math.ceil(v.max())))
    let mut lo = (mn as f64).floor().max(0.0) as i64;
    if hi == lo {
        if lo > 0 {
            lo -= 1;
        } else {
            hi += 1;
        }
    }
    let (fh, fl) = (hi as f32, lo as f32);
    let mut pal = [0f32; 8];
    for (k, p) in pal.iter_mut().enumerate() {
        let k = k as f32;
        *p = ((8.0 - k) * fh + (k - 1.0) * fl) / 7.0;
    }
    pal[0] = fh;
    pal[1] = fl;
    let mut bits: u64 = 0;
    for (p, &x) in v.iter().enumerate() {
        // np.argmin over |v - pal| (float32): the first minimum, a NaN wins
        let (mut bi, mut bd) = (0usize, (x - pal[0]).abs());
        for (k, &pk) in pal.iter().enumerate().skip(1) {
            if bd != bd {
                break;
            }
            let d = (x - pk).abs();
            if d != d || d < bd {
                bi = k;
                bd = d;
            }
        }
        bits |= (bi as u64) << (3 * p);
    }
    let mut out = [0u8; 8];
    out[0] = hi as u8;
    out[1] = lo as u8;
    out[2..8].copy_from_slice(&bits.to_le_bytes()[..6]);
    out
}

/// `_horizon_rect(ctx, raw, j0, j1, i0, i1, band)`: `c` = the 2,048 pixel centres, `old` = (j1 - j0) x (i1 - i0) float32 decoded from the slice's vanilla map,
/// `band` = None or (along max, across min, across max). Writes the blocks into `raw` (the whole .ddsc, data at 0x80, `row` bytes per block row); `vanilla` is the
/// slice's vanilla file (the bytes a dirty block starts from).
#[allow(clippy::too_many_arguments)]
pub fn horizon_rect(
    g: &Grid,
    sun: &Sun,
    c: &[f64],
    old: &[f32],
    (j0, j1, i0, i1): (usize, usize, usize, usize),
    band: Option<(f64, f64, f64)>,
    raw: &mut [u8],
    vanilla: &[u8],
    row: usize,
    opts: Opts,
) -> Result<RectResult, String> {
    let (nj, ni) = (j1 - j0, i1 - i0);
    if nj % 4 != 0 || ni % 4 != 0 || j0 % 4 != 0 || i0 % 4 != 0 || j1 > c.len() || i1 > c.len() {
        return Err("rectangle not on 4-pixel blocks inside the map".into());
    }
    if old.len() != nj * ni || g.h.len() != g.nx * g.nz || g.nx < 2 || g.nz < 2 {
        return Err("array sizes do not match".into());
    }
    let (x0, x1, z0, z1) = (g.gx0, g.gx0 + g.gw, g.gz0, g.gz0 + g.gd);
    let (ux, uz, tan_e) = (sun.ux, sun.uz, sun.tan_e);
    let (nbj, nbi) = (nj / 4, ni / 4);
    // the blocks that may change (band): any pixel of the block inside the band
    let bd: Option<Vec<bool>> = band.map(|(amax, bmin, bmax)| {
        let mut m = vec![false; nbj * nbi];
        for jj in 0..nj {
            let z = c[j0 + jj];
            for ii in 0..ni {
                let x = c[i0 + ii];
                let a = x * ux + z * uz;
                let b = -x * uz + z * ux;
                if a <= amax && b >= bmin && b <= bmax {
                    m[(jj / 4) * nbi + ii / 4] = true;
                }
            }
        }
        m
    });
    // per pixel: the ray's best height, or None (not a candidate)
    let pixel = |jj: usize, ii: usize| -> Option<f64> {
        let (x, z) = (c[i0 + ii], c[j0 + jj]);
        let o = old[jj * ni + ii];
        let (mut s0, mut s1) = (0.0f64, f64::INFINITY); // float32 0 and inf, promoted
        if ux.abs() > 1e-9 {
            let (a, b) = sort2((x0 - x) / ux, (x1 - x) / ux);
            s0 = max_np(s0, a);
            s1 = min_np(s1, b);
        } else if !(x >= x0 && x <= x1) {
            s1 = -1.0;
        }
        if uz.abs() > 1e-9 {
            let (a, b) = sort2((z0 - z) / uz, (z1 - z) / uz);
            s0 = max_np(s0, a);
            s1 = min_np(s1, b);
        } else if !(z >= z0 && z <= z1) {
            s1 = -1.0;
        }
        let o_half = (o + 0.5f32) as f64;
        if !(s1 >= s0 && sun.hmax - s0 * tan_e - g.bias > o_half) {
            return None;
        }
        if let Some(m) = &bd {
            if !m[(jj / 4) * nbi + ii / 4] {
                return None;
            }
        }
        let mut b = s1;
        if sun.cap {
            b = min_np(b, (sun.hmax - g.bias - o as f64 - 0.5) / tan_e);
        }
        let mut best = -1e9f64;
        let mut s = s0;
        while s <= b {
            let v = g.sample(x + s * ux, z + s * uz) - s * tan_e - g.bias;
            best = max_np(best, v);
            s += sun.step;
        }
        Some(best)
    };
    // new heights (float32), per pixel row
    let mut new: Vec<f32> = old.to_vec();
    let fill = |jj: usize, rowv: &mut [f32]| {
        for (ii, n) in rowv.iter_mut().enumerate() {
            if let Some(best) = pixel(jj, ii) {
                *n = max_np(*n as f64, best) as f32;
            }
        }
    };
    if opts.jobs <= 1 {
        for (jj, r) in new.chunks_mut(ni).enumerate() {
            fill(jj, r);
        }
    } else {
        crate::par::install(opts.jobs, || new.par_chunks_mut(ni).enumerate().for_each(|(jj, r)| fill(jj, r)));
    }
    // changed pixels, the largest rise, the blocks
    let (mut px, mut rise) = (0i64, f32::NEG_INFINITY);
    let mut changed = vec![false; nbj * nbi];
    for k in 0..nj * ni {
        let d = new[k] - old[k];
        rise = if k == 0 { d } else { max_np(rise, d) };
        if new[k] > old[k] + 0.5f32 {
            px += 1;
            changed[(k / ni / 4) * nbi + (k % ni) / 4] = true;
        }
    }
    if let Some(m) = &bd {
        for (n, &on) in m.iter().enumerate() {
            if on {
                let off = 0x80 + (j0 / 4 + n / nbi) * row + (i0 / 4 + n % nbi) * 8;
                raw[off..off + 8].copy_from_slice(&vanilla[off..off + 8]);
            }
        }
    }
    let mut nb = 0i64;
    for (n, &on) in changed.iter().enumerate() {
        if !on {
            continue;
        }
        let (bj, bi) = (n / nbi, n % nbi);
        let mut v = [0f32; 16];
        for r in 0..4 {
            for q in 0..4 {
                let x = new[(bj * 4 + r) * ni + bi * 4 + q];
                v[r * 4 + q] = x / 4096.0f32 * 255.0f32;
            }
        }
        let off = 0x80 + (j0 / 4 + bj) * row + (i0 / 4 + bi) * 8;
        if off + 8 > raw.len() {
            return Err("block outside the file".into());
        }
        raw[off..off + 8].copy_from_slice(&bc4_encode_block(&v));
        nb += 1;
    }
    Ok(RectResult { px, max_rise: rise as f64, blocks: nb })
}
