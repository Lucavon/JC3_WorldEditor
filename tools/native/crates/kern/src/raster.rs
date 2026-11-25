//! The raster kernels of `jc3-raster` (RS-10) behind `tools/re/native_raster.py`: `terrain_shape.noise`, `earth_relief.detail`, `terrain_coast.waterline_limit`, the filters of
//! `earth_vec`, the horizon lines / values / BC4 tail and the two block encoders of `terrain_gen_maps_world`. Plain C-order arrays in, the caller's own buffer out (nothing is
//! allocated for the caller), every entry in `guard`: a refusal is code 2 (Python does that call), a panic code 1. `jobs` is the thread count (1: the calling thread, which is what a
//! pool worker wants); it changes the speed and never a byte (tests of `jc3-raster`).

use crate::guard;
use jc3_core::KernelError;
use jc3_raster::detail::{detail, DetailParams};
use jc3_raster::horizon::line_dims;
use jc3_raster::{
    bc1_encode_blocks, bc4_encode_blocks, box_mean, closing, horizon_encode, horizon_lines_into, horizon_values_into, local_std, square_filter, waterline_limit, Opts,
};
use std::ffi::c_void;

fn bad(m: &str) -> KernelError {
    KernelError::BadInput(m.into())
}

unsafe fn input<'a, T>(p: *const T, n: i64, what: &str) -> Result<&'a [T], KernelError> {
    if n < 0 {
        return Err(bad(&format!("{what}: negative length")));
    }
    if n == 0 {
        return Ok(&[]);
    }
    if p.is_null() {
        return Err(bad(&format!("{what}: null pointer")));
    }
    Ok(std::slice::from_raw_parts(p, n as usize))
}

unsafe fn output<'a, T>(p: *mut T, n: i64, what: &str) -> Result<&'a mut [T], KernelError> {
    if n < 0 {
        return Err(bad(&format!("{what}: negative length")));
    }
    if n == 0 {
        return Ok(&mut []);
    }
    if p.is_null() {
        return Err(bad(&format!("{what}: null pointer")));
    }
    Ok(std::slice::from_raw_parts_mut(p, n as usize))
}

/// `rows * cols` with the shape checked.
fn area(rows: i64, cols: i64) -> Result<i64, KernelError> {
    if rows < 0 || cols < 0 {
        return Err(bad("negative shape"));
    }
    rows.checked_mul(cols).ok_or_else(|| bad("shape overflows"))
}

fn opts(jobs: i32) -> Opts {
    Opts::jobs(jobs.max(1) as usize)
}

fn window(k: i64) -> Result<usize, KernelError> {
    if k < 1 {
        return Err(bad("window size below 1"));
    }
    Ok(k as usize)
}

/// `terrain_shape.noise(x, z, seed)` for `n` float64 points.
#[no_mangle]
pub unsafe extern "C" fn jc3_raster_noise(x: *const f64, z: *const f64, n: i64, seed: i64, out: *mut f64, jobs: i32) -> i32 {
    guard(|| {
        let (x, z, out) = (input(x, n, "x")?, input(z, n, "z")?, output(out, n, "out")?);
        jc3_raster::noise::noise_slice(x, z, seed, out, opts(jobs));
        Ok(())
    })
}

/// `earth_relief.detail(x, z, rough, p)`: float64 `x`, `z`, float32 `rough` (null: `rough is None`), `nlam` wavelengths, the hurst exponent and the seed.
#[no_mangle]
pub unsafe extern "C" fn jc3_raster_detail(
    x: *const f64,
    z: *const f64,
    rough: *const f32,
    n: i64,
    lam: *const f64,
    nlam: i64,
    hurst: f64,
    seed: i64,
    out: *mut f32,
    jobs: i32,
) -> i32 {
    guard(|| {
        let (x, z, out) = (input(x, n, "x")?, input(z, n, "z")?, output(out, n, "out")?);
        let rough = if rough.is_null() { None } else { Some(input(rough, n, "rough")?) };
        let p = DetailParams { wavelengths: input(lam, nlam, "wavelengths")?.to_vec(), hurst, seed };
        detail(x, z, rough, &p, out, opts(jobs))
    })
}

/// `terrain_coast.waterline_limit(h, step, band, sweeps)` on a float32 block.
#[no_mangle]
pub unsafe extern "C" fn jc3_raster_waterline(h: *const f32, rows: i64, cols: i64, step: f64, band: f64, sweeps: i32, out: *mut f32, jobs: i32) -> i32 {
    guard(|| {
        let n = area(rows, cols)?;
        let (h, out) = (input(h, n, "h")?, output(out, n, "out")?);
        if sweeps < 0 {
            return Err(bad("negative sweeps"));
        }
        out.copy_from_slice(&waterline_limit(h, rows as usize, cols as usize, step, band, sweeps as u32, opts(jobs))?);
        Ok(())
    })
}

/// `earth_vec.box_mean(a, k)`: float32 (`is_f64` 0) or float64 input, float64 output.
#[no_mangle]
pub unsafe extern "C" fn jc3_raster_box_mean(a: *const c_void, is_f64: i32, rows: i64, cols: i64, k: i64, out: *mut f64, jobs: i32) -> i32 {
    guard(|| {
        let n = area(rows, cols)?;
        let (r, c, k, out) = (rows as usize, cols as usize, window(k)?, output(out, n, "out")?);
        let v = if is_f64 != 0 { box_mean(input(a as *const f64, n, "a")?, r, c, k, opts(jobs))? } else { box_mean(input(a as *const f32, n, "a")?, r, c, k, opts(jobs))? };
        out.copy_from_slice(&v);
        Ok(())
    })
}

/// `earth_vec.local_std(a, k)`: float32 in and out.
#[no_mangle]
pub unsafe extern "C" fn jc3_raster_local_std(a: *const f32, rows: i64, cols: i64, k: i64, out: *mut f32, jobs: i32) -> i32 {
    guard(|| {
        let n = area(rows, cols)?;
        let (a, out) = (input(a, n, "a")?, output(out, n, "out")?);
        out.copy_from_slice(&local_std(a, rows as usize, cols as usize, window(k)?, opts(jobs))?);
        Ok(())
    })
}

/// `earth_vec.square_filter(a, k, op)` (`is_max` 1: `np.maximum`, 0: `np.minimum`) on float32 (`is_f64` 0) or float64; the output has the input's type.
#[no_mangle]
pub unsafe extern "C" fn jc3_raster_square_filter(a: *const c_void, is_f64: i32, rows: i64, cols: i64, k: i64, is_max: i32, out: *mut c_void, jobs: i32) -> i32 {
    guard(|| {
        let n = area(rows, cols)?;
        let (r, c, k) = (rows as usize, cols as usize, window(k)?);
        if is_f64 != 0 {
            output(out as *mut f64, n, "out")?.copy_from_slice(&square_filter(input(a as *const f64, n, "a")?, r, c, k, is_max != 0, opts(jobs))?);
        } else {
            output(out as *mut f32, n, "out")?.copy_from_slice(&square_filter(input(a as *const f32, n, "a")?, r, c, k, is_max != 0, opts(jobs))?);
        }
        Ok(())
    })
}

/// `earth_vec.closing(a, k)`.
#[no_mangle]
pub unsafe extern "C" fn jc3_raster_closing(a: *const c_void, is_f64: i32, rows: i64, cols: i64, k: i64, out: *mut c_void, jobs: i32) -> i32 {
    guard(|| {
        let n = area(rows, cols)?;
        let (r, c, k) = (rows as usize, cols as usize, window(k)?);
        if is_f64 != 0 {
            output(out as *mut f64, n, "out")?.copy_from_slice(&closing(input(a as *const f64, n, "a")?, r, c, k, opts(jobs))?);
        } else {
            output(out as *mut f32, n, "out")?.copy_from_slice(&closing(input(a as *const f32, n, "a")?, r, c, k, opts(jobs))?);
        }
        Ok(())
    })
}

/// `horizon_lines(g, plan, ux, uz, tan_e)`: the `gn` x `gn` float32 grid in, the `nq` x `ns` line field out. The caller computed `(s_lo, q_lo, ns, nq)` as Python does; the kernel
/// computes them again and refuses (code 2, Python does the lines) if they are not the same bits.
#[no_mangle]
pub unsafe extern "C" fn jc3_raster_horizon_lines(
    g: *const f32,
    gn: i64,
    side: f64,
    ux: f64,
    uz: f64,
    tan_e: f64,
    out: *mut f32,
    nq: i64,
    ns: i64,
    s_lo: f64,
    q_lo: f64,
    jobs: i32,
) -> i32 {
    guard(|| {
        let g = input(g, area(gn, gn)?, "g")?;
        let out = output(out, area(nq, ns)?, "lines")?;
        let (l_lo, ql_lo, lns, lnq) = line_dims(side, ux, uz);
        if (l_lo.to_bits(), ql_lo.to_bits(), lns as i64, lnq as i64) != (s_lo.to_bits(), q_lo.to_bits(), ns, nq) {
            return Err(KernelError::Refused("horizon_lines: the caller's frame is not the kernel's".into()));
        }
        horizon_lines_into(g, gn as usize, side, ux, uz, tan_e, out, opts(jobs)).map(|_| ())
    })
}

/// `horizon_values(H, s_lo, q_lo, plan, ux, uz, tan_e, g)`: the `n` x `n` float32 heights at the texel centres.
#[no_mangle]
pub unsafe extern "C" fn jc3_raster_horizon_values(
    lines: *const f32,
    nq: i64,
    ns: i64,
    s_lo: f64,
    q_lo: f64,
    side: f64,
    n: i64,
    ux: f64,
    uz: f64,
    tan_e: f64,
    g: *const f32,
    gn: i64,
    out: *mut f32,
    jobs: i32,
) -> i32 {
    guard(|| {
        let (lines, g, out) = (input(lines, area(nq, ns)?, "lines")?, input(g, area(gn, gn)?, "g")?, output(out, area(n, n)?, "out")?);
        horizon_values_into(lines, nq as usize, ns as usize, s_lo, q_lo, side, n as usize, ux, uz, tan_e, g, gn as usize, out, opts(jobs))
    })
}

/// The tail of `horizon_slice`: `vals - bias`, 0..255, 4 x 4 blocks, BC4: `(n / 4)^2` blocks of 8 bytes.
#[no_mangle]
pub unsafe extern "C" fn jc3_raster_horizon_encode(vals: *const f32, n: i64, bias: f64, out: *mut u8, jobs: i32) -> i32 {
    guard(|| {
        let vals = input(vals, area(n, n)?, "vals")?;
        let blocks = horizon_encode(vals, n as usize, bias, opts(jobs))?;
        output(out, blocks.len() as i64, "out")?.copy_from_slice(&blocks);
        Ok(())
    })
}

/// `bc4_encode_blocks(v)`: `blocks` x 16 float32 in, `blocks` x 8 bytes out.
#[no_mangle]
pub unsafe extern "C" fn jc3_raster_bc4(v: *const f32, blocks: i64, out: *mut u8, jobs: i32) -> i32 {
    guard(|| {
        let n = blocks.checked_mul(16).ok_or_else(|| bad("shape overflows"))?;
        bc4_encode_blocks(input(v, n, "v")?, output(out, blocks * 8, "out")?, opts(jobs))
    })
}

/// `bc1_encode_blocks(px)`: `blocks` x 16 x 3 float32 in, `blocks` x 8 bytes out. Code 2 for a block whose covariance is not finite (numpy would raise or give NaN there).
#[no_mangle]
pub unsafe extern "C" fn jc3_raster_bc1(px: *const f32, blocks: i64, out: *mut u8, jobs: i32) -> i32 {
    guard(|| {
        let n = blocks.checked_mul(48).ok_or_else(|| bad("shape overflows"))?;
        bc1_encode_blocks(input(px, n, "px")?, output(out, blocks * 8, "out")?, opts(jobs))
    })
}

/// `terrain_gen_maps._horizon_rect` (the island horizon, `jc3_raster::island_horizon`): grid `h` (nz x nx float32) with its box and bias, the slice's sun (`ux`, `uz`,
/// `tan_e`, `step`, `hmax`, `cap`), the 2,048 pixel centres `c`, `old` ((j1 - j0) x (i1 - i0) float32), `band` (null: none; else 3 float64), the file `raw` (written in
/// place) and the slice's `vanilla` file (both `nraw` bytes), `row` bytes per block row. `out` = [pixels raised, blocks written] (int64), `rise` = the largest rise.
#[no_mangle]
pub unsafe extern "C" fn jc3_raster_island_horizon(
    h: *const f32,
    nx: i64,
    nz: i64,
    grid_box: *const f64, // gx0, gz0, gw, gd, grid, bias
    sun: *const f64,      // ux, uz, tan_e, step, hmax
    cap: i32,
    c: *const f64,
    nc: i64,
    old: *const f32,
    rect: *const i64, // j0, j1, i0, i1
    band: *const f64,
    raw: *mut u8,
    vanilla: *const u8,
    nraw: i64,
    row: i64,
    out: *mut i64,
    rise: *mut f64,
    jobs: i32,
) -> i32 {
    use jc3_raster::island_horizon::{horizon_rect, Grid, Sun};
    guard(|| {
        let n = area(nz, nx)?;
        let gb = input(grid_box, 6, "grid_box")?;
        let sv = input(sun, 5, "sun")?;
        let r = input(rect, 4, "rect")?;
        if r.iter().any(|&v| v < 0) || r[1] < r[0] || r[3] < r[2] || row < 0 {
            return Err(bad("bad rectangle"));
        }
        let (j0, j1, i0, i1) = (r[0] as usize, r[1] as usize, r[2] as usize, r[3] as usize);
        let g = Grid { h: input(h, n, "h")?, nx: nx as usize, nz: nz as usize, gx0: gb[0], gz0: gb[1], gw: gb[2], gd: gb[3], grid: gb[4], bias: gb[5] };
        let s = Sun { ux: sv[0], uz: sv[1], tan_e: sv[2], step: sv[3], hmax: sv[4], cap: cap != 0 };
        if !(s.step > 0.0) {
            return Err(bad("step must be positive"));
        }
        let c = input(c, nc, "c")?;
        let old = input(old, ((j1 - j0) * (i1 - i0)) as i64, "old")?;
        let band = if band.is_null() {
            None
        } else {
            let b = input(band, 3, "band")?;
            Some((b[0], b[1], b[2]))
        };
        let raw = output(raw, nraw, "raw")?;
        let vanilla = input(vanilla, nraw, "vanilla")?;
        let o = output(out, 2, "out")?;
        let res = horizon_rect(&g, &s, c, old, (j0, j1, i0, i1), band, raw, vanilla, row as usize, opts(jobs)).map_err(|m| bad(&m))?;
        o[0] = res.px;
        o[1] = res.blocks;
        *output(rise, 1, "rise")?.first_mut().unwrap() = res.max_rise;
        Ok(())
    })
}

/// `terrain_gen_maps.bc4_encode_block` of 16 float32 values (row order) into `out` (8 bytes): the island horizon's encoder on its own, for tests.
#[no_mangle]
pub unsafe extern "C" fn jc3_raster_island_bc4(v: *const f32, out: *mut u8) -> i32 {
    guard(|| {
        let v = input(v, 16, "v")?;
        let mut a = [0f32; 16];
        a.copy_from_slice(v);
        output(out, 8, "out")?.copy_from_slice(&jc3_raster::island_horizon::bc4_encode_block(&a));
        Ok(())
    })
}
