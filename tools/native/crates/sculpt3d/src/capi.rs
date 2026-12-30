//! The `s3d_*` C ABI (header `mod/src/sdk/sculpt3d_api.h`, documented in `docs/sculpt3d.md` §kernel). Exported by
//! `jc3_sculpt3d.dll` (the game DLL loads it) and by `jc3kern.dll` (Python, `tools/re/native_sculpt3d.py`).
//!
//! Every entry runs in `catch_unwind`: a panic never crosses the ABI. Codes: 0 done, 1 a panic, 2 refused (a snapshot that
//! does not match, a stroke of another voxel size), 3 bad input, 4 io. The message of the last failure on this thread:
//! `s3d_last_error`. A volume and a preview are not thread-safe: one thread at a time per object.

#![allow(clippy::missing_safety_doc)]

use crate::brush::{Brush, Dab, Falloff, Shape, Tool};
use crate::ground::{Ground, HeightsFn};
use crate::volume::Volume;
use crate::{io, V3};
use jc3_core::KernelError;
use std::cell::RefCell;
use std::ffi::{c_char, c_void, CStr};
use std::panic::{self, AssertUnwindSafe};

thread_local! {
    static LAST: RefCell<String> = const { RefCell::new(String::new()) };
}

fn set_err(m: String) {
    LAST.with(|e| *e.borrow_mut() = m);
}

fn guard(f: impl FnOnce() -> Result<(), KernelError>) -> i32 {
    match panic::catch_unwind(AssertUnwindSafe(f)) {
        Ok(Ok(())) => 0,
        Ok(Err(e)) => {
            set_err(e.to_string());
            e.code()
        }
        Err(p) => {
            let m = p.downcast_ref::<&str>().map(|s| s.to_string()).or_else(|| p.downcast_ref::<String>().cloned()).unwrap_or_else(|| "a panic".into());
            set_err(format!("panic: {m}"));
            1
        }
    }
}

fn bad(m: &str) -> KernelError {
    KernelError::BadInput(m.into())
}

unsafe fn obj<'a, T>(p: *mut T, what: &str) -> Result<&'a mut T, KernelError> {
    p.as_mut().ok_or_else(|| bad(&format!("{what}: null")))
}

/// `obj` to read only: calls that take the volume this way may run at the same time on several threads, while none changes it.
unsafe fn shared<'a, T>(p: *const T, what: &str) -> Result<&'a T, KernelError> {
    p.as_ref().ok_or_else(|| bad(&format!("{what}: null")))
}

unsafe fn v3(p: *const f64, what: &str) -> Result<V3, KernelError> {
    if p.is_null() {
        return Err(bad(&format!("{what}: null")));
    }
    Ok([*p, *p.add(1), *p.add(2)])
}

unsafe fn cstr<'a>(p: *const c_char, what: &str) -> Result<&'a str, KernelError> {
    if p.is_null() {
        return Err(bad(&format!("{what}: null")));
    }
    CStr::from_ptr(p).to_str().map_err(|_| bad(&format!("{what}: not UTF-8")))
}

#[repr(C)]
#[derive(Clone, Copy)]
pub struct S3dBrush {
    pub tool: i32,
    pub shape: i32,
    pub falloff: i32,
    pub flags: u32,
    pub radius: f64,
    pub strength: f64,
    pub hardness: f64,
    pub param: f64,
    pub seed: u32,
    pub pad: u32,
    pub plane: [f64; 4],
}

#[repr(C)]
#[derive(Clone, Copy)]
pub struct S3dDab {
    pub p: [f64; 3],
    pub n: [f64; 3],
    pub d: [f64; 3],
}

#[repr(C)]
#[derive(Clone, Copy, Default)]
pub struct S3dStats {
    pub bricks: u64,
    pub bytes: u64,
    pub undo: u64,
    pub redo: u64,
    pub regions: u64,
    pub stroke_active: u32,
    pub pad: u32,
    pub voxel: f64,
}

fn brush_of(b: &S3dBrush) -> Result<Brush, KernelError> {
    let tool = Tool::from_i32(b.tool).ok_or_else(|| bad("brush: unknown tool"))?;
    let shape = match b.shape {
        0 => Shape::Sphere,
        1 => Shape::Capsule,
        _ => return Err(bad("brush: unknown shape")),
    };
    let falloff = match b.falloff {
        0 => Falloff::Smooth,
        1 => Falloff::Linear,
        2 => Falloff::Sharp,
        3 => Falloff::Constant,
        _ => return Err(bad("brush: unknown falloff")),
    };
    let br = Brush { tool, shape, falloff, radius: b.radius, strength: b.strength, hardness: b.hardness, param: b.param, seed: b.seed, plane: b.plane, flags: b.flags };
    br.check().map_err(|m| bad(&m))?;
    Ok(br)
}

#[no_mangle]
pub extern "C" fn s3d_abi() -> u32 {
    crate::ABI
}

/// Copies the last error of this thread (UTF-8, at most `cap` bytes, not terminated); returns its full length.
#[no_mangle]
pub unsafe extern "C" fn s3d_last_error(buf: *mut c_char, cap: usize) -> usize {
    LAST.with(|e| {
        let e = e.borrow();
        let n = e.len().min(cap);
        if n > 0 && !buf.is_null() {
            std::ptr::copy_nonoverlapping(e.as_ptr(), buf as *mut u8, n);
        }
        e.len()
    })
}

/// A new volume over a flat ground at height 0 (set the real ground before the first stroke). `*out` = NULL on failure.
#[no_mangle]
pub unsafe extern "C" fn s3d_create(voxel: f64, out: *mut *mut Volume) -> i32 {
    guard(|| {
        if out.is_null() {
            return Err(bad("out: null"));
        }
        *out = std::ptr::null_mut();
        let v = Volume::new(voxel, Ground::Flat(0.0)).map_err(KernelError::BadInput)?;
        *out = Box::into_raw(Box::new(v));
        Ok(())
    })
}

#[no_mangle]
pub unsafe extern "C" fn s3d_destroy(v: *mut Volume) {
    if !v.is_null() {
        let _ = panic::catch_unwind(AssertUnwindSafe(|| drop(Box::from_raw(v))));
    }
}

/// Worker threads for brushes and meshing (0 = rayon's global pool, one per core).
#[no_mangle]
pub unsafe extern "C" fn s3d_set_threads(v: *mut Volume, n: i32) -> i32 {
    guard(|| {
        if !(0..=crate::volume::MAX_THREADS as i32).contains(&n) {
            return Err(bad(&format!("threads {n}: 0 (the global pool) .. {}", crate::volume::MAX_THREADS)));
        }
        obj(v, "volume")?.set_threads(n as usize);
        Ok(())
    })
}

/// The ground as a height grid (copied). See `ground::Grid`: (x0, z0) = the minimum-x, minimum-z sample; north_up = row 0
/// holds the largest z (the builder's heightmaps). `key` fingerprints it for snapshots.
#[no_mangle]
pub unsafe extern "C" fn s3d_ground_grid(v: *mut Volume, h: *const f32, cols: i64, rows: i64, x0: f64, z0: f64, step: f64, north_up: i32, key: u64) -> i32 {
    guard(|| {
        let v = obj(v, "volume")?;
        if h.is_null() || cols < 2 || rows < 2 || cols.checked_mul(rows).is_none() {
            return Err(bad("ground grid: needs at least 2 x 2 samples"));
        }
        let data = std::slice::from_raw_parts(h, (cols * rows) as usize).to_vec();
        v.set_ground_grid(data, cols as usize, rows as usize, x0, z0, step, north_up != 0, key).map_err(|e| bad(&e))
    })
}

/// Overwrite part of the grid ground in place (`Volume::set_ground_region`): `cols` x `rows` f32 heights, row 0 at the minimum z,
/// sample (c, r) at (x0 + c·step, z0 + r·step) on the ground's own lattice and step; `key` = the new fingerprint (0 keeps it). `changed` (4
/// doubles, may be NULL) = the world box (x0, z0, x1, z1) of the samples whose height changed, x1 < x0 when none did; `stale` (may be
/// NULL) = 1 when a stored brick was made over one of them (replay the log to rebuild it over the new ground).
#[no_mangle]
pub unsafe extern "C" fn s3d_ground_region(
    v: *mut Volume, h: *const f32, cols: i64, rows: i64, x0: f64, z0: f64, step: f64, key: u64, changed: *mut f64, stale: *mut i32,
) -> i32 {
    guard(|| {
        let v = obj(v, "volume")?;
        if h.is_null() || cols < 1 || rows < 1 || cols.checked_mul(rows).is_none() {
            return Err(bad("ground region: needs at least 1 x 1 samples"));
        }
        let data = std::slice::from_raw_parts(h, (cols * rows) as usize);
        let (b, s) = v.set_ground_region(data, cols as usize, rows as usize, x0, z0, step, key).map_err(|e| bad(&e))?;
        if !changed.is_null() {
            let b = b.unwrap_or([0.0, 0.0, -1.0, -1.0]);
            for (i, x) in b.iter().enumerate() {
                *changed.add(i) = *x;
            }
        }
        if !stale.is_null() {
            *stale = s as i32;
        }
        Ok(())
    })
}

/// The ground from a callback `heights(user, xz, out, n)`, called from the thread that calls the kernel (and from its
/// worker threads while meshing: it must be thread-safe and pure).
#[no_mangle]
pub unsafe extern "C" fn s3d_ground_callback(v: *mut Volume, f: Option<HeightsFn>, user: *mut c_void, key: u64) -> i32 {
    guard(|| {
        let v = obj(v, "volume")?;
        let f = f.ok_or_else(|| bad("callback: null"))?;
        v.ground = Ground::Callback { f, user };
        v.ground_key = key;
        v.new_ground(None);
        Ok(())
    })
}

#[no_mangle]
pub unsafe extern "C" fn s3d_ground_flat(v: *mut Volume, h: f64, key: u64) -> i32 {
    guard(|| {
        let v = obj(v, "volume")?;
        v.ground = Ground::Flat(h);
        v.ground_key = key;
        v.new_ground(None);
        Ok(())
    })
}

#[no_mangle]
pub unsafe extern "C" fn s3d_stroke_begin(v: *mut Volume, b: *const S3dBrush) -> i32 {
    guard(|| {
        let v = obj(v, "volume")?;
        let b = b.as_ref().ok_or_else(|| bad("brush: null"))?;
        v.begin_stroke(brush_of(b)?);
        Ok(())
    })
}

#[no_mangle]
pub unsafe extern "C" fn s3d_stroke_dab(v: *mut Volume, d: *const S3dDab) -> i32 {
    guard(|| {
        let v = obj(v, "volume")?;
        let d = d.as_ref().ok_or_else(|| bad("dab: null"))?;
        if v.stroke.is_none() {
            return Err(bad("dab without a stroke"));
        }
        // refused (code 2, the reason in s3d_last_error): the stroke goes on without this dab
        v.dab(Dab { p: d.p, n: d.n, d: d.d }).map_err(KernelError::Refused)?;
        Ok(())
    })
}

/// `n` points of the running stroke in order: the same as `n` calls of `s3d_stroke_dab`, but a whole stroke's field (`WHOLE_STROKE`, extrude) is rebuilt once.
/// `box` (6 doubles x0, y0, z0, x1, y1, z1; may be NULL) = the world box of what this call changed, bricks that went back to their old state included; x0 > x1 when
/// nothing did. Code 2: at least one point was refused (`s3d_last_error`: the last one's reason) and left out; the others are in, and `box` holds.
#[no_mangle]
pub unsafe extern "C" fn s3d_stroke_dabs(v: *mut Volume, n: u64, d: *const S3dDab, changed: *mut f64) -> i32 {
    guard(|| {
        let v = obj(v, "volume")?;
        if !changed.is_null() {
            for i in 0..6 {
                *changed.add(i) = if i < 3 { 1.0 } else { -1.0 };
            }
        }
        if v.stroke.is_none() {
            return Err(bad("dabs without a stroke"));
        }
        if n == 0 {
            return Ok(());
        }
        if d.is_null() || n > isize::MAX as u64 / std::mem::size_of::<S3dDab>() as u64 {
            return Err(bad(&format!("dabs: null, or {n} of them")));
        }
        let dabs: Vec<Dab> = std::slice::from_raw_parts(d, n as usize).iter().map(|d| Dab { p: d.p, n: d.n, d: d.d }).collect();
        let res = v.dabs(&dabs);
        if let (Some(b), false) = (v.changed_box(), changed.is_null()) {
            for (i, x) in b.iter().enumerate() {
                *changed.add(i) = *x;
            }
        }
        res.map_err(KernelError::Refused)
    })
}

/// End the stroke. One that changed nothing is none: no undo step, an empty line (`s3d_last_stroke_json` has it all the same). Else its op-log line (UTF-8, no newline, NUL-terminated if it fits) goes to `json` (may be NULL) and its
/// length to `*len` (may be NULL); a buffer too small gets nothing (call again is not possible: use `s3d_last_stroke_json`).
#[no_mangle]
pub unsafe extern "C" fn s3d_stroke_end(v: *mut Volume, json: *mut c_char, cap: usize, len: *mut usize) -> i32 {
    guard(|| {
        let v = obj(v, "volume")?;
        let was = v.pushed;
        let line = v.end_stroke().map_or(String::new(), |(b, dabs)| io::stroke_json(v.vs, &b, &dabs));
        write_str(if v.pushed > was { &line } else { "" }, json, cap, len);
        LAST_STROKE.with(|s| *s.borrow_mut() = line);
        Ok(())
    })
}

thread_local! {
    static LAST_STROKE: RefCell<String> = const { RefCell::new(String::new()) };
}

unsafe fn write_str(s: &str, buf: *mut c_char, cap: usize, len: *mut usize) {
    if !len.is_null() {
        *len = s.len();
    }
    if !buf.is_null() && s.len() < cap {
        std::ptr::copy_nonoverlapping(s.as_ptr(), buf as *mut u8, s.len());
        *buf.add(s.len()) = 0;
    }
}

/// The op-log line of the last stroke this thread ended, whether it changed something or not.
#[no_mangle]
pub unsafe extern "C" fn s3d_last_stroke_json(json: *mut c_char, cap: usize, len: *mut usize) -> i32 {
    guard(|| {
        LAST_STROKE.with(|s| write_str(&s.borrow(), json, cap, len));
        Ok(())
    })
}

/// Apply one op-log line as a stroke (replay, or a stroke the editor sends).
#[no_mangle]
pub unsafe extern "C" fn s3d_apply_json(v: *mut Volume, line: *const c_char) -> i32 {
    guard(|| {
        let v = obj(v, "volume")?;
        io::apply_stroke(v, cstr(line, "line")?)?;
        Ok(())
    })
}

/// Replay a whole op log (the text of strokes.jsonl). `*strokes` = the strokes applied (may be NULL).
#[no_mangle]
pub unsafe extern "C" fn s3d_replay(v: *mut Volume, text: *const c_char, strokes: *mut u32) -> i32 {
    guard(|| {
        let v = obj(v, "volume")?;
        let n = io::replay(v, cstr(text, "text")?)?;
        if !strokes.is_null() {
            *strokes = n;
        }
        Ok(())
    })
}

/// The roads' beds that lie over the strokes from now on, in place of the last ones: an op log (text) of tunnel strokes, "" or null = none. Every stroke, undo
/// and redo ends up under them, as in the build, which lays them last; they are no strokes (no undo, not in a snapshot), and `s3d_clear` drops them. The field is the
/// one a replay of the strokes' log and then of this one gives, bit for bit. `s3d_changed_chunks` names what it changed. Refused: any other tool, another voxel size
/// (the last beds stay).
#[no_mangle]
pub unsafe extern "C" fn s3d_beds(v: *mut Volume, text: *const c_char) -> i32 {
    guard(|| {
        let v = obj(v, "volume")?;
        v.set_beds(if text.is_null() { "" } else { cstr(text, "text")? })
    })
}

/// Undo the last stroke (`*done` = 0 if there was none).
#[no_mangle]
pub unsafe extern "C" fn s3d_undo(v: *mut Volume, done: *mut i32) -> i32 {
    guard(|| {
        let r = obj(v, "volume")?.undo();
        if !done.is_null() {
            *done = r as i32;
        }
        Ok(())
    })
}

#[no_mangle]
pub unsafe extern "C" fn s3d_redo(v: *mut Volume, done: *mut i32) -> i32 {
    guard(|| {
        let r = obj(v, "volume")?.redo();
        if !done.is_null() {
            *done = r as i32;
        }
        Ok(())
    })
}

/// Drop all bricks, regions and history (back to the bare ground).
#[no_mangle]
pub unsafe extern "C" fn s3d_clear(v: *mut Volume) -> i32 {
    guard(|| {
        obj(v, "volume")?.clear();
        Ok(())
    })
}

#[no_mangle]
pub unsafe extern "C" fn s3d_stats(v: *mut Volume, out: *mut S3dStats) -> i32 {
    guard(|| {
        let v = obj(v, "volume")?;
        let o = out.as_mut().ok_or_else(|| bad("out: null"))?;
        *o = S3dStats {
            bricks: v.bricks.len() as u64,
            bytes: v.bytes() as u64,
            undo: v.undo.len() as u64,
            redo: v.redo.len() as u64,
            regions: v.opt.len() as u64,
            stroke_active: v.stroke.is_some() as u32,
            pad: 0,
            voxel: v.vs,
        };
        Ok(())
    })
}

unsafe fn write_chunks(list: &[[i32; 2]], out: *mut i32, cap: i64, n: *mut i64) {
    if !n.is_null() {
        *n = list.len() as i64;
    }
    if !out.is_null() {
        for (i, c) in list.iter().take(cap.max(0) as usize).enumerate() {
            *out.add(2 * i) = c[0];
            *out.add(2 * i + 1) = c[1];
        }
    }
}

/// The chunk columns (cx, cz pairs; chunk = 32 m, x from cx·32) whose surface differs from the ground. `*n` = how many
/// (the first `cap` are written).
#[no_mangle]
pub unsafe extern "C" fn s3d_sculpted_chunks(v: *mut Volume, out: *mut i32, cap: i64, n: *mut i64) -> i32 {
    guard(|| {
        let v = obj(v, "volume")?;
        write_chunks(&v.sculpted_chunks(), out, cap, n);
        Ok(())
    })
}

/// The field (m, + = air) and its gradient at a world point (`grad` may be NULL).
#[no_mangle]
pub unsafe extern "C" fn s3d_field(v: *mut Volume, p: *const f64, d: *mut f64, grad: *mut f64) -> i32 {
    guard(|| {
        let v = obj(v, "volume")?;
        let p = v3(p, "p")?;
        if !d.is_null() {
            *d = v.field(p);
        }
        if !grad.is_null() {
            let g = v.gradient(p);
            for i in 0..3 {
                *grad.add(i) = g[i];
            }
        }
        Ok(())
    })
}

/// March a ray through the field: the first point where it enters rock, within `max_dist`. `*hit` = 1 if found; `pos` and
/// `nrm` (unit, rock → air) are written then. While an extrude or a whole dig, tunnel or fill stroke is drawn the ray meets the rock as it
/// was before the stroke: the hand works on the surface it started from, not on the growing shape.
#[no_mangle]
pub unsafe extern "C" fn s3d_raycast(v: *mut Volume, o: *const f64, dir: *const f64, max_dist: f64, pos: *mut f64, nrm: *mut f64, hit: *mut i32) -> i32 {
    guard(|| {
        let v = obj(v, "volume")?;
        let (o, d) = (v3(o, "origin")?, crate::norm(v3(dir, "dir")?));
        if !(o.iter().all(|c| c.is_finite() && c.abs() < 1e6) && d.iter().all(|c| c.is_finite()) && max_dist.is_finite() && max_dist <= crate::volume::MAX_RAY) {
            return Err(bad(&format!("raycast: origin, dir or max_dist {max_dist} out of range (max {} m)", crate::volume::MAX_RAY)));
        }
        let r = raycast(v, o, d, max_dist);
        if !hit.is_null() {
            *hit = r.is_some() as i32;
        }
        if let Some((p, n)) = r {
            for i in 0..3 {
                if !pos.is_null() {
                    *pos.add(i) = p[i];
                }
                if !nrm.is_null() {
                    *nrm.add(i) = n[i];
                }
            }
        }
        Ok(())
    })
}

/// Sphere-trace (steps of 0.9·|d|, at least half a voxel, at most 4 m), then bisect the crossing.
pub fn raycast(v: &Volume, o: V3, d: V3, max_dist: f64) -> Option<(V3, V3)> {
    if v.stroke.as_ref().is_some_and(|s| s.brush.on_old_surface()) {
        let f = |p: V3| v.field_seen_before(p);
        let e = 0.5 * v.vs;
        march(v.vs, o, d, max_dist, f, |p| {
            std::array::from_fn(|c| {
                let (mut a, mut b) = (p, p);
                a[c] += e;
                b[c] -= e;
                f(a) - f(b)
            })
        })
    } else {
        march(v.vs, o, d, max_dist, |p| v.field(p), |p| v.gradient(p))
    }
}

/// `raycast` over any field: `f` its distance, `grad` its gradient, `vs` the voxel size.
fn march(vs: f64, o: V3, d: V3, max_dist: f64, f: impl Fn(V3) -> f64, grad: impl Fn(V3) -> V3) -> Option<(V3, V3)> {
    // bad input: no hit (s3d_raycast refuses it first); the march is at most MAX_RAY / (vs / 2) steps
    let unit = (crate::dot(d, d) - 1.0).abs() < 1e-6;
    if !(unit && o.iter().all(|c| c.is_finite() && c.abs() < 1e6) && max_dist.is_finite() && max_dist <= crate::volume::MAX_RAY) {
        return None;
    }
    let at = |t: f64| crate::add(o, crate::scale(d, t));
    let mut t = 0.0;
    let mut f0 = f(o);
    if f0 < 0.0 {
        return Some((o, crate::norm(grad(o))));
    }
    while t < max_dist {
        let step = (f0.abs() * 0.9).clamp(vs * 0.5, 4.0);
        let t1 = (t + step).min(max_dist);
        let f1 = f(at(t1));
        if f1 < 0.0 {
            let (mut a, mut b) = (t, t1);
            for _ in 0..24 {
                let m = 0.5 * (a + b);
                if f(at(m)) < 0.0 {
                    b = m;
                } else {
                    a = m;
                }
            }
            let p = at(b);
            return Some((p, crate::norm(grad(p))));
        }
        if t1 >= max_dist {
            break;
        }
        t = t1;
        f0 = f1;
    }
    None
}

/// How far (m, x and z) a change of the field in the world box x0..x1, z0..z1 that reaches down to `y0` (or to the sculpt's lowest point there now, whichever is
/// lower) can alter the meshes of the sculpted LOD 9 patches: the patches within it are previewed again, so both sides of a border stay equal. High rock takes its
/// layers from the lowest rock it hangs together with, so this grows with the rock's height over the change.
#[no_mangle]
pub unsafe extern "C" fn s3d_mesh_reach(v: *mut Volume, x0: f64, y0: f64, z0: f64, x1: f64, z1: f64, out: *mut f64) -> i32 {
    guard(|| {
        let v: &Volume = shared(v, "volume")?;
        if out.is_null() {
            return Err(bad("mesh_reach: null out"));
        }
        *out = v.mesh_reach([x0, z0, x1, z1], y0).max(jc3_mesher::sculpt::FINE);
        Ok(())
    })
}

/// The chunk columns (cx, cz pairs; chunk = 32 m) whose field may have changed since the last call (the boxes of strokes, undo / redo, replay, optimize
/// regions; the first call: all of them), and clears that set: the patches to preview again. `*n` = how many (the first `cap` are
/// written; the rest are cleared too, so give `cap` >= `s3d_sculpted_chunks`' count or call again after a full refresh).
#[no_mangle]
pub unsafe extern "C" fn s3d_changed_chunks(v: *mut Volume, out: *mut i32, cap: i64, n: *mut i64) -> i32 {
    guard(|| {
        let v = obj(v, "volume")?;
        write_chunks(&v.take_dirty(), out, cap, n);
        Ok(())
    })
}

// ---- project files ----

fn log_of(text: *const c_char) -> Result<Option<(u64, u32)>, KernelError> {
    if text.is_null() {
        return Ok(None);
    }
    Ok(Some(io::log_hash(unsafe { cstr(text, "log")? })))
}

/// Write `bricks.bin` (UTF-8 path) for the op log `log_text` (the text of strokes.jsonl the volume was replayed from; NULL =
/// no log, hash 0).
#[no_mangle]
pub unsafe extern "C" fn s3d_snapshot_save(v: *mut Volume, path: *const c_char, log_text: *const c_char) -> i32 {
    guard(|| {
        let v = obj(v, "volume")?;
        let path = cstr(path, "path")?;
        let b = io::snapshot(v, log_of(log_text)?.unwrap_or((0, 0)));
        let tmp = format!("{path}.tmp");
        std::fs::write(&tmp, &b).map_err(|e| KernelError::Io(format!("{tmp}: {e}")))?;
        std::fs::rename(&tmp, path).map_err(|e| KernelError::Io(format!("{path}: {e}")))?;
        Ok(())
    })
}

/// Load `bricks.bin`; refused (code 2) when it does not match the volume's voxel size and ground key, or the op log
/// `log_text` (NULL = do not check the log). On a refusal, replay the log.
#[no_mangle]
pub unsafe extern "C" fn s3d_snapshot_load(v: *mut Volume, path: *const c_char, log_text: *const c_char) -> i32 {
    guard(|| {
        let v = obj(v, "volume")?;
        let path = cstr(path, "path")?;
        let b = std::fs::read(path).map_err(|e| KernelError::Io(format!("{path}: {e}")))?;
        io::load_snapshot(v, &b, log_of(log_text)?)
    })
}

// ---- live preview: the build's LOD 9 mesher over the volume (`preview.rs`)

/// The preview mesher's knobs (NULL = the build's defaults: budget 2048, tol 4 m, directions 0 = vertical, tan 20 / 35 degrees; a
/// build's own: `s3d_preview_load`).
#[repr(C)]
#[derive(Clone, Copy)]
pub struct S3dPreviewOpts {
    pub budget: i64,
    pub tol: f64,
    pub directions: i32,
    pub pad: i32,
    pub tan_from: f64,
    pub tan_to: f64,
}

const _: () = assert!(std::mem::size_of::<S3dPreviewOpts>() == 40);

/// The control mesh of LOD `lod` patch (px, pz), origin (ox, oz) world metres, over the volume and its ground grid: the same mesher
/// as the build (`jc3_mesher::patch_mesh`). `*out` = a mesh handle (free with `s3d_preview_free`).
#[no_mangle]
pub unsafe extern "C" fn s3d_patch_preview(v: *mut Volume, lod: i32, px: i32, pz: i32, ox: f64, oz: f64, o: *const S3dPreviewOpts, out: *mut *mut crate::preview::PreviewMesh) -> i32 {
    guard(|| {
        let v: &Volume = shared(v, "volume")?;
        if out.is_null() {
            return Err(bad("out: null"));
        }
        *out = std::ptr::null_mut();
        let opts = match o.as_ref() {
            None => crate::preview::PreviewOpts::default(),
            Some(o) => crate::preview::PreviewOpts { budget: o.budget, tol: o.tol, directions: o.directions, tan_from: o.tan_from, tan_to: o.tan_to },
        };
        let lod = u8::try_from(lod).map_err(|_| bad("lod"))?;
        let m = crate::preview::patch_preview(v, lod, px, pz, ox, oz, &opts)?;
        *out = Box::into_raw(Box::new(m));
        Ok(())
    })
}

/// `*out` = 1 when `s3d_patch_preview` would make the mesh of the LOD 9 patch at (ox, oz) again that it made last, bit for bit, with the same options: nothing to mesh. 0: another
/// one, or none was made, or the volume keeps no searches (`s3d_keep_searches`). A stroke at tall rock has far patches asked for again (`s3d_mesh_reach`) that mostly stay
/// as they are.
#[no_mangle]
pub unsafe extern "C" fn s3d_patch_same(v: *mut Volume, ox: f64, oz: f64, out: *mut i32) -> i32 {
    guard(|| {
        let v: &Volume = shared(v, "volume")?;
        *out.as_mut().ok_or_else(|| bad("out: null"))? = crate::preview::patch_same(v, ox, oz)? as i32;
        Ok(())
    })
}

#[no_mangle]
pub unsafe extern "C" fn s3d_preview_free(p: *mut crate::preview::PreviewMesh) {
    if !p.is_null() {
        let _ = panic::catch_unwind(AssertUnwindSafe(|| drop(Box::from_raw(p))));
    }
}

#[no_mangle]
pub unsafe extern "C" fn s3d_preview_counts(p: *const crate::preview::PreviewMesh, nv: *mut i64, nq: *mut i64) -> i32 {
    guard(|| {
        let p = p.as_ref().ok_or_else(|| bad("preview: null"))?;
        if !nv.is_null() {
            *nv = p.pos.len() as i64;
        }
        if !nq.is_null() {
            *nq = p.quads.len() as i64;
        }
        Ok(())
    })
}

/// Copy the preview out; every pointer may be NULL. `pos` = float x3 relative to `origin` (NULL = world 0); `quads` = u32 x4, corners
/// 00, 10, 01, 11 (triangles (00, 01, 11), (00, 11, 10)), outward; `solid` = u8 per quad (1 = sculpted surface).
#[no_mangle]
pub unsafe extern "C" fn s3d_preview_read(p: *const crate::preview::PreviewMesh, origin: *const f64, pos: *mut f32, quads: *mut u32, solid: *mut u8) -> i32 {
    guard(|| {
        let p = p.as_ref().ok_or_else(|| bad("preview: null"))?;
        let o = if origin.is_null() { [0.0; 3] } else { v3(origin, "origin")? };
        if !pos.is_null() {
            for (i, q) in p.pos.iter().enumerate() {
                for a in 0..3 {
                    *pos.add(3 * i + a) = (q[a] - o[a]) as f32;
                }
            }
        }
        for (i, q) in p.quads.iter().enumerate() {
            if !quads.is_null() {
                for a in 0..4 {
                    *quads.add(4 * i + a) = q[a];
                }
            }
            if !solid.is_null() {
                *solid.add(i) = p.solid[i];
            }
        }
        Ok(())
    })
}

/// The preview's vertex directions (`dirs`: float x3 per vertex, exactly the mesher's s8 over 127) and quad tiles (`tiles`: u8 per quad, 3 / 5 / 9
/// / 17); either may be NULL. Fed to the live converter (`PmIn::nrm`, `quad_tiles`), they give the bake's texel grid (S3D-ENG).
#[no_mangle]
pub unsafe extern "C" fn s3d_preview_read_dirs(p: *const crate::preview::PreviewMesh, dirs: *mut f32, tiles: *mut u8) -> i32 {
    guard(|| {
        let p = p.as_ref().ok_or_else(|| bad("preview: null"))?;
        if !dirs.is_null() {
            for (i, d) in p.dirs.iter().enumerate() {
                for a in 0..3 {
                    *dirs.add(3 * i + a) = (d[a] as f64 / 127.0) as f32;
                }
            }
        }
        if !tiles.is_null() {
            for (i, &t) in p.tiles.iter().enumerate() {
                *tiles.add(i) = t;
            }
        }
        Ok(())
    })
}

/// `*out` = 1 when the stroke ended last moved the surface anywhere by `least` m or more, 0 when it did not, 2 when it shows nothing since a road's bed lies there
/// (`s3d_beds`): what the tool tells a user whose stroke did nothing.
#[no_mangle]
pub unsafe extern "C" fn s3d_stroke_moved(v: *mut Volume, least: f64, out: *mut i32) -> i32 {
    guard(|| {
        let v = obj(v, "volume")?;
        *out.as_mut().ok_or_else(|| bad("out: null"))? = v.outcome(least);
        Ok(())
    })
}

/// Keep the mesher's searches of the field from one `s3d_patch_preview` / `s3d_solve_texels` to the next (0 = off, the default): a live edit's step then
/// costs what it changed, not the whole patch. The meshes and texels are the same, bit for bit; up to some 200 MB.
#[no_mangle]
pub unsafe extern "C" fn s3d_keep_searches(v: *mut Volume, on: i32) -> i32 {
    guard(|| {
        obj(v, "volume")?.keep_searches(on != 0);
        Ok(())
    })
}

/// The bake's texel solve over this volume and its ground (`jc3_core::solid::solve`, as the writer's `mesh_loop` calls it): `n` texels, `b` / `dv`
/// = 3 x n world bases and directions; out `d` (n, along the direction), `nrm` (3 x n, unit) and `res` (n, residual m). `off` = `nquads` + 1 offsets
/// into the texels: a quad's are solved together and kept with the volume's searches (`s3d_keep_searches`); null: chunks of 1024 (the solve is per
/// texel, so any split gives the same values). Runs on the volume's pool. The live converter's `PmSolveFn`
/// (`PmIn::solve_fn`, `solve_user` = the volume): call it on the thread that owns the volume, between strokes.
#[no_mangle]
pub unsafe extern "C" fn s3d_solve_texels(v: *mut Volume, n: u64, nquads: u64, off: *const u64, b: *const f64, dv: *const f64, d: *mut f64, nrm: *mut f64, res: *mut f64) -> i32 {
    guard(|| {
        let v: &Volume = shared(v, "volume")?;
        let n = n as usize;
        if n == 0 {
            return Ok(());
        }
        if b.is_null() || dv.is_null() || d.is_null() || nrm.is_null() || res.is_null() {
            return Err(bad("solve_texels: null array"));
        }
        // (the results are allocated by n: a failed allocation aborts, which catch_unwind cannot catch; a patch has at most 8192 quads x 18 x 18)
        if n > 1 << 26 {
            return Err(bad(&format!("solve_texels: {n} texels (at most 2^26)")));
        }
        let bb = std::slice::from_raw_parts(b as *const V3, n);
        let dd = std::slice::from_raw_parts(dv as *const V3, n);
        let mut flat = [0f32; 4];
        let h = crate::preview::ground_sampler(v, &mut flat)?;
        let cuts: Vec<usize> = match (off.is_null(), nquads as usize) {
            (true, _) | (_, 0) => (0..n).step_by(1024).chain([n]).collect(),
            (_, q) if q <= n => std::slice::from_raw_parts(off, q + 1).iter().map(|&o| o as usize).collect(),
            (_, q) => return Err(bad(&format!("solve_texels: {q} quads for {n} texels"))),
        };
        if cuts[0] != 0 || cuts[cuts.len() - 1] != n || cuts.windows(2).any(|w| w[0] > w[1]) {
            return Err(bad("solve_texels: the quads' offsets do not split the texels"));
        }
        let parts: Vec<_> = v.run(|| {
            use rayon::prelude::*;
            cuts.par_windows(2).with_min_len(8.min(cuts.len())).map(|w| jc3_core::solid::solve_quad(v, &h, &bb[w[0]..w[1]], &dd[w[0]..w[1]])).collect()
        });
        let mut at = 0usize;
        for part in parts {
            let (pd, pn, pr) = &*part;
            for i in 0..pd.len() {
                *d.add(at + i) = pd[i];
                *res.add(at + i) = pr[i];
                for a in 0..3 {
                    *nrm.add(3 * (at + i) + a) = pn[i][a];
                }
            }
            at += pd.len();
        }
        Ok(())
    })
}

/// The bake's height-field texels of the ground quads over this volume's sampler (the one `s3d_solve_texels` uses, the solid included): the
/// live converter's `PmGroundFn` (`PmIn::ground_fn`, user = the volume; S3D-ENG). op 0: `heightsurface::displace` per tile (`tile_off` =
/// ntiles + 1 offsets into the n texels; `a` / `b` = 3 x n patch-local bases / directions; `out` = d, n). op 1: `heightsurface::normal` at
/// each point (`a` = 3 x n patch-local points, `b` = eps per point; `out` = 3 x n). op 2: the live LOD 10's colour. op 3: what the build knows of the rock at each
/// drawn point (`b` = 3 x n unit normals; `tile_off` as in op 0, each tile's rows are kept with the volume's searches; `out` = 11 x n: 1 under a roof of the sculpt, then
/// `jc3_texel::rock::Texel::to_row`). `ox` / `oz` make the points world, as in the writer. Runs on the volume's pool, many tiles a thread; call it on the thread that owns the volume, between strokes.
#[no_mangle]
pub unsafe extern "C" fn s3d_ground_texels(v: *mut Volume, op: u32, n: u64, ntiles: u64, tile_off: *const u64, ox: f64, oz: f64, a: *const f64, b: *const f64, out: *mut f64) -> i32 {
    guard(|| {
        let v: &Volume = shared(v, "volume")?;
        let n = n as usize;
        if n == 0 {
            return Ok(());
        }
        if a.is_null() || b.is_null() || out.is_null() {
            return Err(bad("ground_texels: null array"));
        }
        if n > 1 << 26 {
            return Err(bad(&format!("ground_texels: {n} texels (at most 2^26)")));
        }
        let mut flat = [0f32; 4];
        let h = crate::preview::ground_sampler(v, &mut flat)?;
        let pa = std::slice::from_raw_parts(a as *const V3, n);
        let tiles = || {
            if tile_off.is_null() || ntiles == 0 {
                return Err(bad("ground_texels: no tiles"));
            }
            let off = std::slice::from_raw_parts(tile_off, ntiles as usize + 1);
            if off[0] != 0 || off[ntiles as usize] as usize != n || off.windows(2).any(|w| w[1] < w[0]) {
                return Err(bad("ground_texels: tile offsets"));
            }
            Ok(off)
        };
        match op {
            0 => {
                let off = tiles()?;
                let dv = std::slice::from_raw_parts(b as *const V3, n);
                let parts: Vec<Vec<f64>> = v.run(|| {
                    use rayon::prelude::*;
                    // (tiles by the hundred: one is a few texels)
                    (0..ntiles as usize)
                        .into_par_iter()
                        .step_by(128)
                        .map(|t| {
                            let (mut all, mut d) = (Vec::new(), Vec::new());
                            for w in off[t..=(t + 128).min(ntiles as usize)].windows(2) {
                                let (s, e) = (w[0] as usize, w[1] as usize);
                                jc3_surface::displace(&h, ox, oz, &pa[s..e], &dv[s..e], &mut d);
                                all.extend_from_slice(&d);
                            }
                            all
                        })
                        .collect()
                });
                let mut at = 0;
                for d in parts {
                    std::ptr::copy_nonoverlapping(d.as_ptr(), out.add(at), d.len());
                    at += d.len();
                }
            }
            1 => {
                let eps = std::slice::from_raw_parts(b, n);
                let to = std::slice::from_raw_parts_mut(out as *mut V3, n);
                v.run(|| {
                    use rayon::prelude::*;
                    to.par_iter_mut().enumerate().with_min_len(4096).for_each(|(i, q)| *q = jc3_surface::normal(&h, ox, oz, pa[i], eps[i]));
                });
            }
            2 => {
                // the live LOD 10's colour: the build's LOD 10 colour grid, rock for a steep sculpt texel (b: per point [sculpt 1 / 0, normal y, 0])
                let c = v.colour10.as_ref().ok_or_else(|| KernelError::Refused("ground_texels: no LOD 10 colour grid (preview.json colour10)".into()))?;
                let fl = std::slice::from_raw_parts(b as *const V3, n);
                for i in 0..n {
                    *out.add(i) = c.colour(pa[i][0] + ox, pa[i][2] + oz, fl[i][0] != 0.0, fl[i][1]) as f64;
                }
            }
            3 => {
                use jc3_texel::rock;
                let nv = std::slice::from_raw_parts(b as *const V3, n);
                let off = tiles()?;
                // (a tile's own part of `out`)
                let mut rest = std::slice::from_raw_parts_mut(out as *mut [f64; 1 + rock::ROW], n);
                let mut to = Vec::with_capacity(ntiles as usize);
                for w in off.windows(2) {
                    let (a, b) = rest.split_at_mut((w[1] - w[0]) as usize);
                    to.push((w[0] as usize, a));
                    rest = b;
                }
                v.run(|| {
                    use rayon::prelude::*;
                    to.into_par_iter().with_min_len(32).for_each(|(at, to)| {
                        let p: Vec<V3> = pa[at..at + to.len()].iter().map(|p| [p[0] + ox, p[1], p[2] + oz]).collect();
                        let rows = rock::rows(v, &h, &p, &nv[at..at + to.len()]);
                        for (i, q) in to.iter_mut().enumerate() {
                            let (r, t) = rows.get(i).copied().unwrap_or_default();
                            q[0] = r as u8 as f64;
                            q[1..].copy_from_slice(&t.to_row());
                        }
                    });
                });
            }
            _ => return Err(bad(&format!("ground_texels: op {op}"))),
        }
        Ok(())
    })
}

/// Read a build's `preview.json` (`terrain_sculpt3d.py preview BUILD OUT`): the volume's ground becomes its grid (`ground.raw`; a new
/// ground key, so snapshots of another ground are refused) and `*opts` (may be NULL) gets the build's LOD 9 mesher values for
/// `s3d_patch_preview`.
#[no_mangle]
pub unsafe extern "C" fn s3d_preview_load(v: *mut Volume, json_path_utf8: *const c_char, opts: *mut S3dPreviewOpts) -> i32 {
    guard(|| {
        let v = obj(v, "volume")?;
        let p = cstr(json_path_utf8, "path")?;
        let o = crate::preview::load_preview(v, std::path::Path::new(p))?;
        if !opts.is_null() {
            *opts = S3dPreviewOpts { budget: o.budget, tol: o.tol, directions: o.directions, pad: 0, tan_from: o.tan_from, tan_to: o.tan_to };
        }
        Ok(())
    })
}
