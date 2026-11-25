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
        v.ground_gen += 1;
        Ok(())
    })
}

#[no_mangle]
pub unsafe extern "C" fn s3d_ground_flat(v: *mut Volume, h: f64, key: u64) -> i32 {
    guard(|| {
        let v = obj(v, "volume")?;
        v.ground = Ground::Flat(h);
        v.ground_key = key;
        v.ground_gen += 1;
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

/// End the stroke. Its op-log line (UTF-8, no newline, NUL-terminated if it fits) goes to `json` (may be NULL) and its
/// length to `*len` (may be NULL); a buffer too small gets nothing (call again is not possible: use `s3d_last_stroke_json`).
#[no_mangle]
pub unsafe extern "C" fn s3d_stroke_end(v: *mut Volume, json: *mut c_char, cap: usize, len: *mut usize) -> i32 {
    guard(|| {
        let v = obj(v, "volume")?;
        let line = match v.end_stroke() {
            Some((b, dabs)) => io::stroke_json(v.vs, &b, &dabs),
            None => String::new(),
        };
        LAST_STROKE.with(|s| *s.borrow_mut() = line.clone());
        write_str(&line, json, cap, len);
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

/// The op-log line of the last stroke this thread ended.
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
/// `nrm` (unit, rock → air) are written then.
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
    // bad input: no hit (s3d_raycast refuses it first); the march is at most MAX_RAY / (vs / 2) steps
    let unit = (crate::dot(d, d) - 1.0).abs() < 1e-6;
    if !(unit && o.iter().all(|c| c.is_finite() && c.abs() < 1e6) && max_dist.is_finite() && max_dist <= crate::volume::MAX_RAY) {
        return None;
    }
    let at = |t: f64| crate::add(o, crate::scale(d, t));
    let mut t = 0.0;
    let mut f0 = v.field(o);
    if f0 < 0.0 {
        return Some((o, crate::norm(v.gradient(o))));
    }
    while t < max_dist {
        let step = (f0.abs() * 0.9).clamp(v.vs * 0.5, 4.0);
        let t1 = (t + step).min(max_dist);
        let f1 = v.field(at(t1));
        if f1 < 0.0 {
            let (mut a, mut b) = (t, t1);
            for _ in 0..24 {
                let m = 0.5 * (a + b);
                if v.field(at(m)) < 0.0 {
                    b = m;
                } else {
                    a = m;
                }
            }
            let p = at(b);
            return Some((p, crate::norm(v.gradient(p))));
        }
        if t1 >= max_dist {
            break;
        }
        t = t1;
        f0 = f1;
    }
    None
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
        let v = obj(v, "volume")?;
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

/// The bake's texel solve over this volume and its ground (`jc3_core::solid::solve`, as the writer's `mesh_loop` calls it): `n` texels, `b` / `dv`
/// = 3 x n world bases and directions; out `d` (n, along the direction), `nrm` (3 x n, unit) and `res` (n, residual m). Runs on the volume's
/// pool in chunks of 1024 texels (the solve is per texel, so the chunks give the same values). The live converter's `PmSolveFn`
/// (`PmIn::solve_fn`, `solve_user` = the volume): call it on the thread that owns the volume, between strokes.
#[no_mangle]
pub unsafe extern "C" fn s3d_solve_texels(v: *mut Volume, n: u64, b: *const f64, dv: *const f64, d: *mut f64, nrm: *mut f64, res: *mut f64) -> i32 {
    guard(|| {
        let v: &Volume = obj(v, "volume")?;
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
        let parts: Vec<(Vec<f64>, Vec<V3>, Vec<f64>)> = v.run(|| {
            use rayon::prelude::*;
            bb.par_chunks(1024).zip(dd.par_chunks(1024)).map(|(b, d)| jc3_core::solid::solve(v, &h, b, d)).collect()
        });
        let mut at = 0usize;
        for (pd, pn, pr) in parts {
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
/// each point (`a` = 3 x n patch-local points, `b` = eps per point; `out` = 3 x n). `ox` / `oz` make the points world, as in the writer. Runs
/// on the calling thread (~10 ms for a whole LOD 9 patch; on the volume's pool it took 4x longer); call it on the thread that owns the volume,
/// between strokes.
#[no_mangle]
pub unsafe extern "C" fn s3d_ground_texels(v: *mut Volume, op: u32, n: u64, ntiles: u64, tile_off: *const u64, ox: f64, oz: f64, a: *const f64, b: *const f64, out: *mut f64) -> i32 {
    guard(|| {
        let v: &Volume = obj(v, "volume")?;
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
        match op {
            0 => {
                if tile_off.is_null() || ntiles == 0 {
                    return Err(bad("ground_texels: no tiles"));
                }
                let off = std::slice::from_raw_parts(tile_off, ntiles as usize + 1);
                if off[0] != 0 || off[ntiles as usize] as usize != n || off.windows(2).any(|w| w[1] < w[0]) {
                    return Err(bad("ground_texels: tile offsets"));
                }
                let dv = std::slice::from_raw_parts(b as *const V3, n);
                let mut d = Vec::new();
                for w in off.windows(2) {
                    let (s, e) = (w[0] as usize, w[1] as usize);
                    jc3_surface::displace(&h, ox, oz, &pa[s..e], &dv[s..e], &mut d);
                    std::ptr::copy_nonoverlapping(d.as_ptr(), out.add(s), d.len());
                }
            }
            1 => {
                let eps = std::slice::from_raw_parts(b, n);
                for i in 0..n {
                    let q = jc3_surface::normal(&h, ox, oz, pa[i], eps[i]);
                    for c in 0..3 {
                        *out.add(3 * i + c) = q[c];
                    }
                }
            }
            2 => {
                // the live LOD 10's colour: the build's LOD 10 colour grid, rock for a steep sculpt texel (b: per point [sculpt 1 / 0, normal y, 0])
                let c = v.colour10.as_ref().ok_or_else(|| KernelError::Refused("ground_texels: no LOD 10 colour grid (preview.json colour10)".into()))?;
                let fl = std::slice::from_raw_parts(b as *const V3, n);
                for i in 0..n {
                    *out.add(i) = c.colour(pa[i][0] + ox, pa[i][2] + oz, fl[i][0] != 0.0, fl[i][1]) as f64;
                }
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
