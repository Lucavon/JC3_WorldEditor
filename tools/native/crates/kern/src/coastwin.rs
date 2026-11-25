//! The coast windows (RS-9): `terrain_coast.Coast._window` and `_kind_window` for the box of one patch, in Rust. RS-6 built them in Python (`native_patch._windows`) and measured
//! them at 49 % of the Europe LOD 10-12 time; this is the same arithmetic on `jc3_core::sampler` (the `H` reads of `_water`), `jc3_core::envelope` (`earth_vec.distance_to`),
//! `jc3_raster::filters` (`earth_vec.square_filter`) and `jc3_texel::waters` (`Waters.mask`).
//!
//! One window per patch, as `Coast.begin_patch` makes it: the first query of the patch builds the window for the whole patch box (the patch plus 8 m) when the query lies inside
//! it, else for the query's own box. A window answers a query only if the query box plus its pad lies inside it (OP-2a), which the texel kernel checks against `bbox`.

use jc3_core::envelope::lower_envelope;
use jc3_core::npmath::min_np;
use jc3_core::sampler::HeightSampler;
use jc3_core::KernelError;
use jc3_raster::filters::square_filter;
use jc3_raster::Opts;
use jc3_texel::coast::{pads, FAR, PROBE, STEP};
use jc3_texel::waters::Waters;

/// `terrain_coast.BLOCK`, `SEA`, `RIVER_HALF` and `earth_vec.BIG`.
const BLOCK: f64 = 512.0;
const SEA: f64 = 1024.0;
const RIVER_HALF: f64 = 48.0;
const BIG: f32 = 1e7;

/// One `Coast` object of the run: `H.coast` (the sea, rivers, lake basins and water boxes) or `H.coast_boxes` (the water boxes only, `level=-1e9`).
#[derive(Clone, Debug)]
pub struct CoastCfg {
    pub reach: f64,
    pub level: f64,
}

/// What the run has: the coast, whether the climate asks for the river-or-sea window and for the boxes' window, and the water boxes.
#[derive(Clone, Debug, Default)]
pub struct Cfg {
    pub coast: Option<CoastCfg>,
    pub boxes: Option<CoastCfg>,
    /// `climate.has_bank or climate.has_bed`.
    pub kinds: bool,
    /// `climate.has_bank` (with `H.coast_boxes`).
    pub bank: bool,
    pub waters: Option<Waters>,
}

pub struct Dist {
    pub bbox: [f64; 4],
    pub i0: i64,
    pub j0: i64,
    pub ni: usize,
    pub nj: usize,
    pub d: Vec<f32>,
}

pub struct Kind {
    pub bbox: [f64; 4],
    pub i0: i64,
    pub j0: i64,
    pub ni: usize,
    pub nj: usize,
    pub river: Vec<f32>,
    pub d_river: Vec<f32>,
    pub d_other: Vec<f32>,
}

#[derive(Default)]
pub struct Windows {
    pub coast: Vec<Dist>,
    pub boxes: Vec<Dist>,
    pub kinds: Vec<Kind>,
}

/// `Coast.__init__`: the cap of a distance.
fn cap_of(reach: f64) -> f64 {
    let a = FAR * reach;
    let b = 4.0 * STEP;
    if a >= b {
        a
    } else {
        b
    }
}

/// `Coast._lattice`: the block-aligned box that covers the query plus `pad`, its first node and its size in nodes.
fn lattice(pad: f64, q: [f64; 4]) -> ([f64; 4], i64, i64, usize, usize) {
    let bx0 = ((q[0] - pad) / BLOCK).floor() * BLOCK;
    let bz0 = ((q[1] - pad) / BLOCK).floor() * BLOCK;
    let bx1 = ((q[2] + pad) / BLOCK).ceil() * BLOCK;
    let bz1 = ((q[3] + pad) / BLOCK).ceil() * BLOCK;
    let i0 = (bx0 / STEP).round_ties_even() as i64;
    let j0 = (bz0 / STEP).round_ties_even() as i64;
    let ni = ((bx1 - bx0) / STEP).round_ties_even() as usize + 1;
    let nj = ((bz1 - bz0) / STEP).round_ties_even() as usize + 1;
    ([bx0, bz0, bx1, bz1], i0, j0, ni, nj)
}

/// `Coast._water`: ground below `level` metres above sea, or under a water box (`Waters.mask > 0.5`), on the nodes of the lattice. `H` is read at `(i0 + i) * STEP`, `(j0 + j) * STEP`.
fn water(hs: &HeightSampler<'_>, waters: Option<&Waters>, level: f64, i0: i64, j0: i64, ni: usize, nj: usize) -> Vec<bool> {
    let xs: Vec<f64> = (0..ni).map(|i| (i0 + i as i64) as f64 * STEP).collect();
    let mut out = Vec::with_capacity(ni * nj);
    let mut ys = vec![0.0f64; ni * nj];
    for j in 0..nj {
        let z = (j0 + j as i64) as f64 * STEP;
        for (i, &x) in xs.iter().enumerate() {
            let y = hs.height(x, z);
            ys[j * ni + i] = y;
            out.push((y - SEA) < level);
        }
    }
    if let Some(w) = waters {
        if !w.boxes.is_empty() {
            let (zx0, zx1) = (xs[0], xs[ni - 1]);
            let (zz0, zz1) = (j0 as f64 * STEP, (j0 + nj as i64 - 1) as f64 * STEP);
            let mut reach = Vec::new();
            w.reach(zx0.min(zx1), zz0.min(zz1), zx0.max(zx1), zz0.max(zz1), &mut reach);
            if !reach.is_empty() {
                for j in 0..nj {
                    let z = (j0 + j as i64) as f64 * STEP;
                    for (i, &x) in xs.iter().enumerate() {
                        if w.mask(&reach, x, z, ys[j * ni + i]) > 0.5 {
                            out[j * ni + i] = true;
                        }
                    }
                }
            }
        }
    }
    out
}

/// `earth_vec.distance_to(mask, spacing=STEP, limit, col0)`: float32, clipped to `limit`.
fn distance_to(mask: impl Iterator<Item = bool>, rows: usize, cols: usize, limit: f64, col0: i64) -> Vec<f32> {
    let mut h: Vec<f32> = mask.map(|m| if m { 0.0 } else { BIG }).collect();
    let slope = 1.0f64;
    let (a1, a2, a5) = ((slope * STEP) as f32, (slope * STEP * 2f64.sqrt()) as f32, (slope * STEP * 5f64.sqrt()) as f32);
    lower_envelope(&mut h, rows, cols, a1, a2, a5, 1, col0 as f64);
    let lim = limit as f32;
    for v in h.iter_mut() {
        *v = min_np(*v, lim);
    }
    h
}

/// `terrain_coast._smoothstep` on a float32 array with Python floats for the edges (weak: rounded to float32 first).
#[allow(clippy::manual_clamp)] // np.clip: NaN stays NaN and a tie keeps x, which is what the comparisons below do
fn smoothstep_f32(e0: f64, e1: f64, x: f32) -> f32 {
    let (e0f, den) = (e0 as f32, (e1 - e0) as f32);
    let v = (x - e0f) / den;
    let t = if v < 0.0 {
        0.0
    } else if v > 1.0 {
        1.0
    } else {
        v
    };
    t * t * (3.0 - 2.0 * t)
}

/// `Coast._window(x0, z0, x1, z1)` for the first query of a patch: the lattice for the patch box when the query lies inside it, else for the query.
fn dist_window(c: &CoastCfg, hs: &HeightSampler<'_>, waters: Option<&Waters>, patch: [f64; 4], q: [f64; 4]) -> Dist {
    let (pad, _) = pads(c.reach);
    let whole = patch[0] <= q[0] && patch[1] <= q[1] && q[2] <= patch[2] && q[3] <= patch[3];
    let (bbox, i0, j0, ni, nj) = lattice(pad, if whole { patch } else { q });
    let w = water(hs, waters, c.level, i0, j0, ni, nj);
    let d = distance_to(w.iter().copied(), nj, ni, cap_of(c.reach), i0);
    Dist { bbox, i0, j0, ni, nj, d }
}

/// `Coast._kind_window`: the river share, and the distances to river water and to other water.
fn kind_window(c: &CoastCfg, hs: &HeightSampler<'_>, waters: Option<&Waters>, patch: [f64; 4], q: [f64; 4]) -> Result<Kind, KernelError> {
    let (_, kpad) = pads(c.reach);
    let whole = patch[0] <= q[0] && patch[1] <= q[1] && q[2] <= patch[2] && q[3] <= patch[3];
    let (bbox, i0, j0, ni, nj) = lattice(kpad, if whole { patch } else { q });
    let w = water(hs, waters, c.level, i0, j0, ni, nj);
    let dl = distance_to(w.iter().map(|&b| !b), nj, ni, PROBE + STEP, i0);
    let k = 2 * (PROBE / STEP).round_ties_even() as usize + 1;
    let masked: Vec<f32> = w.iter().zip(&dl).map(|(&b, &d)| if b { d } else { 0.0 }).collect();
    let wide = square_filter::<f32>(&masked, nj, ni, k, true, Opts::default())?;
    let river: Vec<f32> = w.iter().zip(&wide).map(|(&b, &x)| (if b { 1.0f32 } else { 0.0 }) * (1.0 - smoothstep_f32(0.7 * RIVER_HALF, RIVER_HALF, x))).collect();
    let cap = cap_of(c.reach);
    let d_river = distance_to(river.iter().map(|&r| r > 0.5), nj, ni, cap, i0);
    let d_other = distance_to(w.iter().zip(&river).map(|(&b, &r)| b && !(r > 0.5)), nj, ni, cap, i0);
    Ok(Kind { bbox, i0, j0, ni, nj, river, d_river, d_other })
}

/// The windows `native_patch._windows` built: for `q`, the box of all the patch's texel calls, and `patch`, the patch box plus 8 m on every side (`climate_scope`).
pub fn build(cfg: &Cfg, hs: &HeightSampler<'_>, patch: [f64; 4], q: [f64; 4]) -> Result<Windows, KernelError> {
    let mut out = Windows::default();
    let Some(coast) = &cfg.coast else { return Ok(out) };
    let waters = cfg.waters.as_ref();
    out.coast.push(dist_window(coast, hs, waters, patch, q));
    if cfg.kinds {
        out.kinds.push(kind_window(coast, hs, waters, patch, q)?);
    }
    if cfg.bank {
        if let Some(b) = &cfg.boxes {
            out.boxes.push(dist_window(b, hs, waters, patch, q));
        }
    }
    Ok(out)
}
