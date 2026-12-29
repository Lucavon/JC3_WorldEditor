//! jc3kern.dll: the C ABI over the kernels. Every entry runs in `guard` (catch_unwind): a panic never crosses the ABI, it comes back as code 1 with
//! a message from `jc3kern_last_error`, and the caller fails that unit with it (tools/re/native.py: the kernels are the only implementation). Codes: 0 done,
//! 1 a panic, 2 the kernel refuses this input, 3 bad input, 4 io. One module here per group of kernels.

#![allow(clippy::missing_safety_doc)]

pub mod coastwin;
pub mod landmark;
pub mod nav;
pub mod patch;
pub mod raster;
pub mod solid;
pub mod tex;
pub mod vanilla;
pub mod whole;

use jc3_core::envelope;
use jc3_core::fold::{FoldLayer, Line, Raster};
use jc3_core::sampler::{Base, Grid, HeightSampler, Island, Sculpt};
use jc3_core::{crt, npmath, npy, zlib, KernelError, Noise};
use rayon::prelude::*;
use std::cell::RefCell;
use std::ffi::{c_char, c_void, CStr};
use std::panic::{self, AssertUnwindSafe};
use std::path::Path;
use std::sync::atomic::{AtomicI32, Ordering};
use std::sync::Once;

const OK: i32 = 0;
const PANIC: i32 = 1;

thread_local! {
    static LAST_ERROR: RefCell<String> = const { RefCell::new(String::new()) };
}
static HOOK: Once = Once::new();
static FAULT: AtomicI32 = AtomicI32::new(0);

const FAULT_PANIC: i32 = 1;
const FAULT_CRASH: i32 = 2;
const FAULT_ABORT: i32 = 3;

fn set_error(m: String) {
    LAST_ERROR.with(|e| *e.borrow_mut() = m);
}

/// Run a kernel: its code, or 1 for a panic. The message goes to `jc3kern_last_error`, nothing to stderr.
fn guard(f: impl FnOnce() -> Result<(), KernelError>) -> i32 {
    guard_with(true, f)
}

/// `guard` without the injected faults: the calls that only set a worker up (RS-9: `jc3_whole_config`, `jc3_whole_skeleton`), so that a fault armed "after the worker is open" fires
/// inside a patch and not in the set-up.
fn guard_quiet(f: impl FnOnce() -> Result<(), KernelError>) -> i32 {
    guard_with(false, f)
}

fn guard_with(faults: bool, f: impl FnOnce() -> Result<(), KernelError>) -> i32 {
    HOOK.call_once(|| {
        panic::set_hook(Box::new(|info| {
            let at = info.location().map(|l| format!(" at {}:{}", l.file(), l.line())).unwrap_or_default();
            let m = info.payload().downcast_ref::<&str>().map(|s| s.to_string()).or_else(|| info.payload().downcast_ref::<String>().cloned()).unwrap_or_else(|| "a panic".into());
            set_error(format!("{m}{at}"));
        }))
    });
    match panic::catch_unwind(AssertUnwindSafe(|| {
        if faults {
            inject();
        }
        f()
    })) {
        Ok(Ok(())) => OK,
        Ok(Err(e)) => {
            set_error(e.to_string());
            e.code()
        }
        Err(_) => PANIC,
    }
}

/// `guard` for a thread that has no Python waiting on `jc3kern_last_error`: the code, and the message of a refusal or a panic.
pub(crate) fn guard_msg(f: impl FnOnce() -> Result<(), KernelError>) -> (i32, String) {
    let code = guard(f);
    let msg = if code == OK { String::new() } else { LAST_ERROR.with(|e| e.borrow().clone()) };
    (code, msg)
}

/// The tests of tools/native/parity/test_native.py: a panic; a memory fault (ctypes catches that one and raises OSError); an abort, which nothing can catch.
fn inject() {
    extern "system" {
        fn SetErrorMode(mode: u32) -> u32;
    }
    match FAULT.load(Ordering::Relaxed) {
        FAULT_PANIC => panic!("injected panic (JC3_NATIVE_FAULT)"),
        FAULT_CRASH => unsafe { std::ptr::null_mut::<u8>().write_volatile(1) },
        FAULT_ABORT => unsafe {
            SetErrorMode(0x0002); // SEM_NOGPFAULTERRORBOX: no Windows dialog for this one, it is on purpose
            std::process::abort()
        },
        _ => {}
    }
}

#[no_mangle]
pub extern "C" fn jc3kern_abi() -> u32 {
    jc3_core::ABI
}

/// The highest patch mesh kind the whole-patch task takes (`whole::RungDesc::kind`): 3 = LOD 10 .. 12 with a 3D sculpt in reach. A kernel without
/// this export takes kinds 0-2; `tools/re/native_patch.py` asks before it sends kind 3.
#[no_mangle]
pub extern "C" fn jc3kern_mesh_kinds() -> u32 {
    3
}

/// Copies the last error of this thread as UTF-8 (at most `cap` bytes); returns its full length.
#[no_mangle]
pub unsafe extern "C" fn jc3kern_last_error(buf: *mut u8, cap: usize) -> usize {
    LAST_ERROR.with(|e| {
        let e = e.borrow();
        let n = e.len().min(cap);
        if n > 0 {
            std::ptr::copy_nonoverlapping(e.as_ptr(), buf, n);
        }
        e.len()
    })
}

#[no_mangle]
pub extern "C" fn jc3kern_set_fault(kind: i32) {
    FAULT.store(kind, Ordering::Relaxed);
}

/// The chamfer lower envelope (`earth_vec.lower_envelope`) on a C-order float32 block, in place. `a1`, `a2`, `a5` are Python's float32 steps; `col0` is the global column of column 0.
#[no_mangle]
pub unsafe extern "C" fn jc3_lower_envelope(h: *mut f32, rows: i64, cols: i64, a1: f32, a2: f32, a5: f32, rounds: i32, col0: f64) -> i32 {
    guard(|| {
        if rows < 0 || cols < 0 || rounds < 0 {
            return Err(KernelError::BadInput("negative shape".into()));
        }
        let (r, c) = (rows as usize, cols as usize);
        let n = r * c;
        if n == 0 {
            return Ok(());
        }
        envelope::lower_envelope(std::slice::from_raw_parts_mut(h, n), r, c, a1, a2, a5, rounds as u32, col0);
        Ok(())
    })
}

/// `HeightmapIsland`'s fields for `jc3_h_open`. `grid_kind`: 0 = float64 array, row 0 south, SEA added (`hm`); 1 = float32 in file order plus `sea` (`Flipped`'s map); 2 = map the `.npy` at `path` (float32, as 1).
#[repr(C)]
pub struct HParams {
    pub grid_kind: i32,
    pub lowers: i32,
    pub grid: *const c_void,
    pub rows: i64,
    pub cols: i64,
    pub path: *const c_char,
    pub sea: f64,
    pub x0: f64,
    pub z0: f64,
    pub w: f64,
    pub d: f64,
    pub fade: f64,
    /// Non-null: `base "vanilla"`, float64 with row 0 south.
    pub base_grid: *const f64,
    pub base_rows: i64,
    pub base_cols: i64,
    /// `Island.hf`, 512 x 512 float32.
    pub hf: *const f32,
    pub maps_x: f64,
    pub maps_z: f64,
    /// `sculpt_stack` not null: `terrain_sculpt.Deltas` (`sculpt_n` tiles; index `sculpt_rows * sculpt_cols` int32; lo, hi = `sea + LIMITS`).
    pub sculpt_stack: *const f32,
    pub sculpt_n: i64,
    pub sculpt_index: *const i32,
    pub sculpt_rows: i64,
    pub sculpt_cols: i64,
    pub sculpt_x0: f64,
    pub sculpt_z0: f64,
    pub sculpt_lo: f64,
    pub sculpt_hi: f64,
    /// `grid_kind` 3 (`Island`): the noise table (256 x 256 float64) and its constants.
    pub noise: *const f64,
    pub island_cx: f64,
    pub island_cz: f64,
    pub island_radius: f64,
    pub island_peak: f64,
    pub island_sea: f64,
    pub spike: f64,
    pub spike_sigma: f64,
    pub spike_x: f64,
    pub spike_z: f64,
    /// `terrain_carve.FoldField` of a `CliffField`: `n_rasters` of `FoldRasterIn`, `n_lines` of `FoldLineIn` (0: no folds).
    pub n_rasters: i64,
    pub rasters: *const FoldRasterIn,
    pub n_lines: i64,
    pub lines: *const FoldLineIn,
    /// S3D: a sculpt3d layer's op log (`strokes.jsonl`, UTF-8, `s3d_log_len` bytes) replayed into a volume at voxel size `s3d_vs`, or null (`solid::VolSolid`).
    pub s3d_log: *const u8,
    pub s3d_log_len: i64,
    pub s3d_vs: f64,
}

/// One carve's raster: delta (`nz * nx * 3` float64), column top (`nz * nx` float64, NaN = no fold).
#[repr(C)]
pub struct FoldRasterIn {
    pub x0: f64,
    pub z0: f64,
    pub nx: i64,
    pub nz: i64,
    pub d: *const f64,
    pub top: *const f64,
}

/// One cliff's line: its box, strip half width, `n` points (x, z).
#[repr(C)]
pub struct FoldLineIn {
    pub bbox: [f64; 4],
    pub w: f64,
    pub n: i64,
    pub c: *const f64,
}

/// A sampler with what it borrows: the arrays stay Python's, the caller keeps them alive until `jc3_h_close`. Only the map of kind 2 lives here.
pub struct HHandle {
    map: Option<npy::NpyMap>,
    p: HParams,
    /// The folds; the arrays stay Python's (`native.HSampler` keeps them alive until `jc3_h_close`).
    folds: Option<FoldLayer<'static>>,
    /// S3D: the sculpted solid (its volume reads the ground through this handle: the handle stays boxed while it lives).
    solid: Option<Box<solid::VolSolid>>,
}

impl HHandle {
    unsafe fn sampler(&self) -> Result<HeightSampler<'_>, KernelError> {
        let p = &self.p;
        let (rows, cols) = (p.rows as usize, p.cols as usize);
        let n = rows * cols;
        let grid = match p.grid_kind {
            3 => Grid::Island(Island {
                noise: Noise::new(std::slice::from_raw_parts(p.noise, 256 * 256)).ok_or_else(|| KernelError::BadInput("the noise table".into()))?,
                cx: p.island_cx,
                cz: p.island_cz,
                radius: p.island_radius,
                peak: p.island_peak,
                sea: p.island_sea,
                spike: p.spike,
                spike_sigma: p.spike_sigma,
                spike_x: p.spike_x,
                spike_z: p.spike_z,
            }),
            0 => Grid::F64 { data: std::slice::from_raw_parts(p.grid as *const f64, n), rows, cols },
            1 => Grid::F32Flipped { data: std::slice::from_raw_parts(p.grid as *const f32, n), rows, cols, sea: p.sea },
            2 => {
                let m = self.map.as_ref().ok_or_else(|| KernelError::BadInput("no map".into()))?;
                Grid::F32Flipped { data: m.data::<f32>()?, rows, cols, sea: p.sea }
            }
            k => return Err(KernelError::BadInput(format!("grid kind {k}"))),
        };
        let base = if !p.sculpt_stack.is_null() {
            Base::Sculpted(Sculpt {
                stack: std::slice::from_raw_parts(p.sculpt_stack, p.sculpt_n as usize * 256 * 256),
                index: std::slice::from_raw_parts(p.sculpt_index, (p.sculpt_rows * p.sculpt_cols) as usize),
                rows: p.sculpt_rows,
                cols: p.sculpt_cols,
                x0: p.sculpt_x0,
                z0: p.sculpt_z0,
                lo: p.sculpt_lo,
                hi: p.sculpt_hi,
            })
        } else if p.base_grid.is_null() {
            Base::Seabed
        } else {
            let (r, c) = (p.base_rows as usize, p.base_cols as usize);
            Base::Vanilla { grid: std::slice::from_raw_parts(p.base_grid, r * c), rows: r, cols: c }
        };
        Ok(HeightSampler {
            grid,
            x0: p.x0,
            z0: p.z0,
            w: p.w,
            d: p.d,
            fade: p.fade,
            lowers: p.lowers != 0,
            base,
            hf: std::slice::from_raw_parts(p.hf, 512 * 512),
            maps_x: p.maps_x,
            maps_z: p.maps_z,
            folds: self.folds.as_ref(),
            solid: self.solid.as_deref().map(|s| &s.vol as &dyn jc3_core::solid::Solid),
            view: None,
        })
    }

    /// The sampler the sculpt volume reads its ground from (`base_height` reads neither folds nor solid).
    pub(crate) unsafe fn ground_sampler(&self) -> Result<HeightSampler<'_>, KernelError> {
        self.sampler()
    }
}

/// Opens a sampler. `*out` is the handle; free it with `jc3_h_close`.
#[no_mangle]
pub unsafe extern "C" fn jc3_h_open(params: *const HParams, out: *mut *mut HHandle) -> i32 {
    guard(|| {
        let mut p = std::ptr::read(params);
        let mut map = None;
        if p.grid_kind == 2 {
            let path = CStr::from_ptr(p.path).to_str().map_err(|_| KernelError::BadInput("path is not UTF-8".into()))?;
            let m = npy::NpyMap::open(Path::new(path))?;
            if m.header.shape.len() != 2 {
                return Err(KernelError::BadInput("the heightmap is not 2-D".into()));
            }
            p.rows = m.header.shape[0] as i64;
            p.cols = m.header.shape[1] as i64;
            map = Some(m);
        }
        p.path = std::ptr::null();
        let folds = if p.n_rasters > 0 {
            let rasters = std::slice::from_raw_parts(p.rasters, p.n_rasters as usize)
                .iter()
                .map(|r| {
                    let (nx, nz) = (r.nx as usize, r.nz as usize);
                    Raster { x0: r.x0, z0: r.z0, nx, nz, d: std::slice::from_raw_parts(r.d, nz * nx * 3), top: std::slice::from_raw_parts(r.top, nz * nx) }
                })
                .collect();
            let lines = std::slice::from_raw_parts(p.lines, p.n_lines as usize).iter().map(|l| Line { bbox: l.bbox, w: l.w, c: std::slice::from_raw_parts(l.c, l.n as usize * 2) }).collect();
            Some(FoldLayer { rasters, lines })
        } else {
            None
        };
        let (log, log_len, vs) = (p.s3d_log, p.s3d_log_len, p.s3d_vs);
        let hh = Box::into_raw(Box::new(HHandle { map, p, folds, solid: None }));
        if !log.is_null() && log_len > 0 {
            let text = std::str::from_utf8(std::slice::from_raw_parts(log, log_len as usize)).map_err(|_| KernelError::BadInput("the sculpt3d log is not UTF-8".into()));
            match text.and_then(|t| solid::VolSolid::open(hh, t, vs)) {
                Ok(v) => (*hh).solid = Some(Box::new(v)),
                Err(e) => {
                    drop(Box::from_raw(hh));
                    return Err(e);
                }
            }
        }
        (*hh).p.s3d_log = std::ptr::null();
        *out = hh;
        Ok(())
    })
}

/// S3D: gives an open sampler with a solid another op log (UTF-8, `len` bytes) over the same ground, replaying only what differs from the log it has (an edit appends a
/// stroke or takes one off). `*done` = 0 when its undo history does not reach that far: open a new one. After an error only `jc3_h_close` is allowed. No call may use the
/// handle meanwhile.
#[no_mangle]
pub unsafe extern "C" fn jc3_h_relog(h: *mut HHandle, log: *const u8, len: i64, done: *mut i32) -> i32 {
    guard(|| {
        let text = std::str::from_utf8(std::slice::from_raw_parts(log, len as usize)).map_err(|_| KernelError::BadInput("the sculpt3d log is not UTF-8".into()))?;
        // (the volume reads its ground through the handle, never the solid: `ground_cb`)
        let s: *mut solid::VolSolid = (*h).solid.as_deref_mut().ok_or_else(|| KernelError::BadInput("no solid to replay into".into()))?;
        *done = (*s).relog(text)? as i32;
        Ok(())
    })
}

#[no_mangle]
pub unsafe extern "C" fn jc3_h_close(h: *mut HHandle) {
    if !h.is_null() {
        drop(Box::from_raw(h));
    }
}

/// Points of one piece of `pieces`.
const PIECE: usize = 64;

/// A handle for the threads of one call: nothing writes to it while it is open, and what it borrows stays Python's.
struct Shared<'a>(&'a HHandle);
unsafe impl Sync for Shared<'_> {}

impl Shared<'_> {
    /// Does a query deserve all threads? With a sculpted solid a column costs microseconds, on the plain ground nanoseconds.
    fn wide(&self, n: usize) -> bool {
        self.0.solid.is_some() && n > PIECE
    }

    unsafe fn sampler(&self) -> Result<HeightSampler<'_>, KernelError> {
        self.0.sampler()
    }
}

/// `H(x, z)` for `n` points.
#[no_mangle]
pub unsafe extern "C" fn jc3_h_sample(h: *const HHandle, x: *const f64, z: *const f64, n: i64, out: *mut f64) -> i32 {
    guard(|| {
        let (hh, n) = (Shared(&*h), n as usize);
        let (x, z, out) = (std::slice::from_raw_parts(x, n), std::slice::from_raw_parts(z, n), std::slice::from_raw_parts_mut(out, n));
        if hh.wide(n) {
            return (out.par_chunks_mut(PIECE), x.par_chunks(PIECE), z.par_chunks(PIECE)).into_par_iter().try_for_each(|(o, x, z)| {
                hh.sampler()?.heights(x, z, o);
                Ok(())
            });
        }
        hh.sampler()?.heights(x, z, out);
        Ok(())
    })
}

/// `H.seabed(x, z)` for `n` points.
#[no_mangle]
pub unsafe extern "C" fn jc3_h_seabed(h: *const HHandle, x: *const f64, z: *const f64, n: i64, out: *mut f64) -> i32 {
    guard(|| {
        let s = (*h).sampler()?;
        for k in 0..n as usize {
            *out.add(k) = s.seabed(*x.add(k), *z.add(k));
        }
        Ok(())
    })
}

/// S3D: the sculpted solid at `n` points: its signed distance (`dist`, m, negative = rock) and whether a change reaches the column (`changed`, 0 / 1). Without a solid: the
/// ground's vertical distance and 0.
#[no_mangle]
pub unsafe extern "C" fn jc3_h_solid(h: *const HHandle, x: *const f64, y: *const f64, z: *const f64, n: i64, dist: *mut f64, changed: *mut u8) -> i32 {
    guard(|| {
        let (hh, n) = (Shared(&*h), n as usize);
        let (x, y, z) = (std::slice::from_raw_parts(x, n), std::slice::from_raw_parts(y, n), std::slice::from_raw_parts(z, n));
        let (dist, changed) = (std::slice::from_raw_parts_mut(dist, n), std::slice::from_raw_parts_mut(changed, n));
        let one = |s: &HeightSampler, k: usize, d: &mut f64, c: &mut u8| match s.solid {
            Some(v) => {
                *d = v.dist([x[k], y[k], z[k]], s);
                *c = v.changed(x[k], z[k], x[k], z[k]) as u8;
            }
            None => {
                *d = y[k] - s.base_height(x[k], z[k]);
                *c = 0;
            }
        };
        let piece = if hh.wide(n) { PIECE } else { n.max(1) };
        (dist.par_chunks_mut(piece), changed.par_chunks_mut(piece)).into_par_iter().enumerate().try_for_each(|(i, (d, c))| {
            let s = hh.sampler()?;
            for (j, (d, c)) in d.iter_mut().zip(c).enumerate() {
                one(&s, i * piece + j, d, c);
            }
            Ok(())
        })
    })
}

/// S3D: the distance (m) of the points from the sculpted surface by the writer's own rule (`jc3_core::solid::resid_far`: the nearest zero crossing among
/// the 26 cube rays and the field's normal both ways, up to `RESID_REACH`, which it returns when none is within it); without a solid |y - ground|. The
/// build's checker measures sculpt texels with it (`terrain_sculpt3d.Solid.dist`), so the gate and the writer cannot disagree on a texel.
#[no_mangle]
pub unsafe extern "C" fn jc3_h_solid_resid(h: *const HHandle, x: *const f64, y: *const f64, z: *const f64, n: i64, out: *mut f64) -> i32 {
    guard(|| {
        let (hh, n) = (Shared(&*h), n as usize);
        let (x, y, z) = (std::slice::from_raw_parts(x, n), std::slice::from_raw_parts(y, n), std::slice::from_raw_parts(z, n));
        let piece = if hh.wide(n) { PIECE } else { n.max(1) };
        std::slice::from_raw_parts_mut(out, n).par_chunks_mut(piece).enumerate().try_for_each(|(i, o)| {
            let s = hh.sampler()?;
            for (j, o) in o.iter_mut().enumerate() {
                let k = i * piece + j;
                let p = [x[k], y[k], z[k]];
                *o = match s.solid {
                    Some(v) => jc3_core::solid::resid_far(v, &s, p),
                    None => (p[1] - s.base_height(p[0], p[2])).abs(),
                };
            }
            Ok(())
        })
    })
}

/// S3D: the solid's strokes and world box (x0, y0, z0, x1, y1, z1; NaN without a change). `*strokes` = -1 without a solid.
#[no_mangle]
pub unsafe extern "C" fn jc3_h_solid_info(h: *const HHandle, strokes: *mut i64, bounds: *mut f64) -> i32 {
    guard(|| {
        let hh = &*h;
        *strokes = hh.solid.as_ref().map_or(-1, |s| s.strokes as i64);
        let b = hh.solid.as_ref().and_then(|s| jc3_core::solid::Solid::bounds(&s.vol)).unwrap_or([f64::NAN; 6]);
        for (k, v) in b.iter().enumerate() {
            *bounds.add(k) = *v;
        }
        Ok(())
    })
}

unsafe fn noise_of<'a>(table: *const f64) -> Result<Noise<'a>, KernelError> {
    Noise::new(std::slice::from_raw_parts(table, jc3_core::noise::TABLE)).ok_or_else(|| KernelError::BadInput("noise table".into()))
}

/// `Noise.value(x, z)` for `n` points. `table` = `Noise.t`, 256 x 256 float64.
#[no_mangle]
pub unsafe extern "C" fn jc3_noise_value(table: *const f64, x: *const f64, z: *const f64, n: i64, out: *mut f64) -> i32 {
    guard(|| {
        let t = noise_of(table)?;
        for k in 0..n as usize {
            *out.add(k) = t.value(*x.add(k), *z.add(k));
        }
        Ok(())
    })
}

/// `Noise.fbm(x, z, octaves, lac, gain)` for `n` points.
#[no_mangle]
pub unsafe extern "C" fn jc3_noise_fbm(table: *const f64, x: *const f64, z: *const f64, n: i64, octaves: i32, lac: f64, gain: f64, out: *mut f64) -> i32 {
    guard(|| {
        let t = noise_of(table)?;
        for k in 0..n as usize {
            *out.add(k) = t.fbm(*x.add(k), *z.add(k), octaves as u32, lac, gain);
        }
        Ok(())
    })
}

/// The math proof (tools/native/parity/prove_math.py). `b` is ignored by the one-argument operations.
#[no_mangle]
pub unsafe extern "C" fn jc3_math(op: i32, a: *const f64, b: *const f64, n: i64, out: *mut f64) -> i32 {
    guard(|| {
        let (a, out) = (std::slice::from_raw_parts(a, n as usize), std::slice::from_raw_parts_mut(out, n as usize));
        let one = |f: &dyn Fn(f64) -> f64, out: &mut [f64]| out.iter_mut().zip(a).for_each(|(o, &v)| *o = f(v));
        let two = |f: &dyn Fn(f64, f64) -> f64, out: &mut [f64]| {
            let b = std::slice::from_raw_parts(b, a.len());
            out.iter_mut().zip(a.iter().zip(b)).for_each(|(o, (&v, &w))| *o = f(v, w))
        };
        match op {
            0 => one(&crt::exp, out),
            1 => two(&crt::hypot, out),
            2 => one(&crt::atan, out),
            3 => one(&crt::sin, out),
            4 => one(&crt::cos, out),
            5 => one(&|v: f64| v.exp(), out),
            6 => two(&|v: f64, w: f64| v.hypot(w), out),
            7 => one(&|v: f64| v.floor(), out),
            8 => one(&|v: f64| npmath::clip_np(v, 0.0, 1.0), out),
            9 => two(&npmath::min_np, out),
            10 => two(&npmath::max_np, out),
            11 => one(&|v: f64| npmath::trunc_i64(v) as f64, out),
            12 => one(&|v: f64| v.round_ties_even(), out),
            _ => return Err(KernelError::BadInput(format!("math op {op}"))),
        }
        Ok(())
    })
}

/// `a.sum(-1)` of `rows` x `cols` float64, C order.
#[no_mangle]
pub unsafe extern "C" fn jc3_sum_f64(a: *const f64, rows: i64, cols: i64, out: *mut f64) -> i32 {
    guard(|| {
        for r in 0..rows as usize {
            *out.add(r) = npmath::np_sum(std::slice::from_raw_parts(a.add(r * cols as usize), cols as usize));
        }
        Ok(())
    })
}

/// `a.sum(-1)` of `rows` x `cols` float32, C order.
#[no_mangle]
pub unsafe extern "C" fn jc3_sum_f32(a: *const f32, rows: i64, cols: i64, out: *mut f32) -> i32 {
    guard(|| {
        for r in 0..rows as usize {
            *out.add(r) = npmath::np_sum(std::slice::from_raw_parts(a.add(r * cols as usize), cols as usize));
        }
        Ok(())
    })
}

/// `zlib.compress(src, level)` into `dst` (`cap` bytes); `*written` is the stream's length. Code 3 if `dst` is too small.
#[no_mangle]
pub unsafe extern "C" fn jc3_zlib_compress(src: *const u8, n: i64, dst: *mut u8, cap: i64, level: i32, written: *mut i64) -> i32 {
    guard(|| {
        let src = if n == 0 { &[][..] } else { std::slice::from_raw_parts(src, n as usize) };
        let mut out = Vec::new();
        zlib::compress(src, level as u32, &mut out);
        if out.len() > cap as usize {
            return Err(KernelError::BadInput("zlib: output buffer too small".into()));
        }
        std::ptr::copy_nonoverlapping(out.as_ptr(), dst, out.len());
        *written = out.len() as i64;
        Ok(())
    })
}

/// The bundled zlib's version; returns its length.
#[no_mangle]
pub unsafe extern "C" fn jc3_zlib_version(buf: *mut u8, cap: usize) -> usize {
    let v = zlib::version();
    let n = v.len().min(cap);
    std::ptr::copy_nonoverlapping(v.as_ptr(), buf, n);
    v.len()
}
