//! The C ABI of jc3_patchmesh.dll (header: mod/src/features/sculpt3d_live.cpp's `PmIn` / `PmOut`, kept in step by hand; bump `PM_ABI` on any change).
//! Every entry runs under catch_unwind: a panic comes back as code 1 with its message in `pm_last_error`.

use crate::{convert, MeshIn, PatchArrays, Projections, RockRow, SolveOut, V3, LEAF_MARGIN};
use jc3_core::KernelError;
use jc3_texel::rock::{Texel, ROW};
use std::ffi::c_void;
use std::cell::RefCell;
use std::panic::{self, AssertUnwindSafe};
use std::sync::{Arc, RwLock};

pub const PM_ABI: u32 = 9;
// The C++ mirror asserts the same size (sculpt3d_live_math.h).
const _: () = assert!(std::mem::size_of::<PmIn>() == 0x100);

/// The texel solve over the sculpt volume (the kernel's `s3d_solve_texels`, `user` = its volume): `n` texels of `nquads` quads (`off` = nquads + 1
/// offsets into them), `b` / `dv` 3 x n world bases and directions in; `d` n, `nrm` 3 x n, `res` n out. 0 = ok.
pub type PmSolveFn = unsafe extern "C" fn(user: *mut c_void, n: u64, nquads: u64, off: *const u64, b: *const f64, dv: *const f64, d: *mut f64, nrm: *mut f64, res: *mut f64) -> i32;

/// The ground quads' texels over the same kernel sampler (the kernel's `s3d_ground_texels`, `user` = `solve_user`; see `GroundTexels`).
/// op 0 = displace: `a` / `b` = 3 x n patch-local bases / directions, `tile_off` = ntiles + 1 offsets, `out` = d (n).
/// op 1 = normals: `a` = 3 x n patch-local points, `b` = eps (n), `out` = 3 x n unit normals. `ox` / `oz` make the points world. 0 = ok.
/// op 2 = LOD 10+ colours, op 3 = the rock of sculpted faces (`b` = 3 x n unit normals, `tile_off` as op 0's, `out` = 11 x n: `RockRow`).
pub type PmGroundFn = unsafe extern "C" fn(user: *mut c_void, op: u32, n: u64, ntiles: u64, tile_off: *const u64, ox: f64, oz: f64, a: *const f64, b: *const f64, out: *mut f64) -> i32;

/// `GroundTexels` over a C `PmGroundFn`.
pub struct CGround {
    pub f: PmGroundFn,
    pub user: *mut c_void,
}

impl crate::GroundTexels for CGround {
    fn displace(&self, tile_off: &[usize], ox: f64, oz: f64, b: &[V3], dv: &[V3]) -> Result<Vec<f64>, KernelError> {
        let off: Vec<u64> = tile_off.iter().map(|&o| o as u64).collect();
        let mut d = vec![0.0f64; b.len()];
        let rc = unsafe { (self.f)(self.user, 0, b.len() as u64, (off.len() - 1) as u64, off.as_ptr(), ox, oz, b.as_ptr() as *const f64, dv.as_ptr() as *const f64, d.as_mut_ptr()) };
        if rc != 0 {
            return Err(KernelError::Refused(format!("patchmesh: the ground displace failed (code {rc})")));
        }
        Ok(d)
    }
    fn normals(&self, ox: f64, oz: f64, p: &[V3], eps: &[f64]) -> Result<Vec<V3>, KernelError> {
        let mut n = vec![[0.0f64; 3]; p.len()];
        let rc = unsafe { (self.f)(self.user, 1, p.len() as u64, 0, std::ptr::null(), ox, oz, p.as_ptr() as *const f64, eps.as_ptr(), n.as_mut_ptr() as *mut f64) };
        if rc != 0 {
            return Err(KernelError::Refused(format!("patchmesh: the ground normals failed (code {rc})")));
        }
        Ok(n)
    }
    fn colours(&self, ox: f64, oz: f64, p: &[V3], flags: &[V3]) -> Result<Option<Vec<u32>>, KernelError> {
        let mut c = vec![0.0f64; p.len()];
        let rc = unsafe { (self.f)(self.user, 2, p.len() as u64, 0, std::ptr::null(), ox, oz, p.as_ptr() as *const f64, flags.as_ptr() as *const f64, c.as_mut_ptr()) };
        // a kernel without a colour grid (or before op 2) refuses: the converter keeps its neutral colour
        Ok((rc == 0).then(|| c.iter().map(|&x| x as u32).collect()))
    }
    fn rock(&self, tile_off: &[usize], ox: f64, oz: f64, p: &[V3], n: &[V3]) -> Result<Option<Vec<RockRow>>, KernelError> {
        let off: Vec<u64> = tile_off.iter().map(|&o| o as u64).collect();
        let mut c = vec![[0.0f64; 1 + ROW]; p.len()];
        let rc = unsafe { (self.f)(self.user, 3, p.len() as u64, (off.len() - 1) as u64, off.as_ptr(), ox, oz, p.as_ptr() as *const f64, n.as_ptr() as *const f64, c.as_mut_ptr() as *mut f64) };
        // a kernel before op 3 refuses: the file's rock is carried on, as it was
        Ok((rc == 0).then(|| c.iter().map(|r| (r[0] != 0.0, Texel::from_row(std::array::from_fn(|k| r[1 + k])))).collect()))
    }
}

/// ABI 9: the build's projection tables (`pm_preview`), for every conversion after it.
static PROJECTIONS: RwLock<Option<Arc<Projections>>> = RwLock::new(None);

thread_local! {
    static LAST_ERROR: RefCell<String> = const { RefCell::new(String::new()) };
}

#[repr(C)]
pub struct PmIn {
    pub abi: u32,
    pub lod: i32,
    pub px: i32,
    pub pz: i32,
    pub ox: f64,
    pub oz: f64,
    pub bbox_xz: [f64; 4],
    pub pos: *const f32,
    pub nrm: *const f32,
    pub mat: *const u32,
    pub nverts: u32,
    pub quads: *const u32,
    pub nquads: u32,
    pub tris: *const u32,
    pub ntris: u32,
    pub default_mat: u32,
    pub template_: *const u8,
    pub template_len: u32,
    /// <= 0: the builder's 1 m.
    pub margin: f64,
    /// `MeshIn::skirt_sides` (bits 1 / 2 / 4 / 8 = X min / X max / Z min / Z max), depth and lip in metres.
    pub skirt_sides: u32,
    pub skirt_pad: u32,
    pub skirt_depth: f64,
    pub skirt_lip: f64,
    /// ABI 3: `MeshIn::quad_tiles` / `quad_solid` (nquads each, or null) and the texel solve (null: displacement 0).
    pub quad_tiles: *const u8,
    pub quad_solid: *const u8,
    pub solve_fn: Option<PmSolveFn>,
    pub solve_user: *mut c_void,
    /// ABI 4: the ground quads' texels (null: displacement 0 there), user = `solve_user`.
    pub ground_fn: Option<PmGroundFn>,
    /// ABI 6: `MeshIn::old_xz` / `old_word` (the file's material texels: 2 x n_old world x, z and n_old words; null / 0 = none) and
    /// `MeshIn::bare` (nverts, or null).
    pub old_xz: *const f64,
    pub old_word: *const u32,
    pub n_old: u64,
    pub bare: *const u8,
    /// ABI 8: `MeshIn::old_yn` (2 x n_old world y and normal y, with `old_xz`).
    pub old_yn: *const f64,
}

/// Pointers stay valid until `pm_free`. Element layouts: see `PatchArrays`.
#[repr(C)]
pub struct PmOut {
    pub abi: u32,
    pub index_size: u32,
    pub nindices: u32,
    pub nrecords: u32,
    pub npositions: u32,
    pub nquads: u32,
    pub ntris: u32,
    pub nbuckets: u32,
    pub indices: *const u8,
    pub vertices: *const u8,
    pub positions: *const u8,
    pub quad_infos: *const u8,
    pub triangle_indices: *const u32,
    pub group_tri_indices: *const u8,
    pub prims: *const f32,
    pub buckets: *const u8,
    pub quad_buffer: *const u16,
    pub bbox: [f32; 6],
    pub aw: u32,
    pub ah: u32,
    pub tmap: *const u8,
    pub disp: *const u16,
    pub normal: *const u32,
    pub mw: u32,
    pub mh: u32,
    pub material: *const u32,
    pub color: *const u32,
    pub baked: *const u16,
    pub iw: u32,
    pub ih: u32,
    pub indirection: *const f32,
    pub ssdf: *const u8,
    pub collision: *const u8,
    pub collision_len: u32,
    pub paired: u32,
    pub singles: u32,
    pub fine: u32,
    pub code_max: u32,
    pub collision_tris: u32,
    pub min_edge: f64,
    /// Owner (private).
    pub owner: *mut PatchArrays,
    pub skirt_quads: u32,
    pub skirt_dropped: u32,
    /// ABI 3: `Stats::solved_quads`, `solved_texels`, `solve_far`, `solve_miss`, `solve_ms`.
    pub solved_quads: u32,
    pub solved_texels: u32,
    pub solve_far: u32,
    pub solve_miss: u32,
    pub solve_ms: f64,
    /// ABI 4: `Stats::ground_quads`, `ground_texels`, `ground_ms`.
    pub ground_quads: u32,
    pub ground_texels: u32,
    pub ground_ms: f64,
    /// ABI 5: a LOD 10+ patch coloured from the kernel's LOD 10 colour grid (`PatchArrays::colour_only`): the caller builds it without a material
    /// (no MaterialDuplex, no material texture), as `TerrainPatchSetup` does a file whose duplex is 0 x 0; and how many colour texels came from the grid.
    pub colour_only: u32,
    pub colour_texels: u32,
}

unsafe fn slice<'a, T>(p: *const T, n: usize) -> &'a [T] {
    if p.is_null() || n == 0 {
        &[]
    } else {
        std::slice::from_raw_parts(p, n)
    }
}

fn set_error(m: String) {
    LAST_ERROR.with(|e| *e.borrow_mut() = m);
}

/// 0 ok (`*out` set), 1 panic, 2 refused (the mesh breaks a rule), 3 bad input, 4 ABI mismatch. Message: `pm_last_error`.
///
/// # Safety
/// `inp` points to a valid `PmIn` whose arrays hold the counts it names; `out` is writable.
#[no_mangle]
pub unsafe extern "C" fn pm_convert(inp: *const PmIn, out: *mut *mut PmOut) -> i32 {
    if inp.is_null() || out.is_null() {
        set_error("null argument".into());
        return 3;
    }
    let r = panic::catch_unwind(AssertUnwindSafe(|| -> Result<*mut PmOut, (i32, String)> {
        let i = &*inp;
        if i.abi != PM_ABI {
            return Err((4, format!("ABI {} != {}", i.abi, PM_ABI)));
        }
        let projections = PROJECTIONS.read().unwrap_or_else(|e| e.into_inner()).clone();
        let nv = i.nverts as usize;
        let (fun, user) = (i.solve_fn, i.solve_user);
        let solve_c = move |off: &[u64], b: &[V3], dv: &[V3]| -> Result<SolveOut, KernelError> {
            let f = fun.expect("solve_fn");
            let n = b.len();
            let (mut d, mut nrm, mut res) = (vec![0.0f64; n], vec![[0.0f64; 3]; n], vec![0.0f64; n]);
            // V3 = [f64; 3]: a slice of them is 3 x n contiguous doubles
            let rc = f(user, n as u64, off.len() as u64 - 1, off.as_ptr(), b.as_ptr() as *const f64, dv.as_ptr() as *const f64, d.as_mut_ptr(), nrm.as_mut_ptr() as *mut f64, res.as_mut_ptr());
            if rc != 0 {
                return Err(KernelError::Refused(format!("patchmesh: the texel solve failed (code {rc})")));
            }
            Ok((d, nrm, res))
        };
        let cg = i.ground_fn.map(|f| CGround { f, user });
        let n_old = if i.old_xz.is_null() || i.old_yn.is_null() || i.old_word.is_null() { 0 } else { i.n_old as usize };
        let m = MeshIn {
            lod: i.lod as u8,
            px: i.px,
            pz: i.pz,
            ox: i.ox,
            oz: i.oz,
            bbox_xz: i.bbox_xz,
            pos: slice(i.pos, nv * 3),
            nrm: slice(i.nrm, nv * 3),
            mat: slice(i.mat, nv),
            default_mat: i.default_mat,
            quads: slice(i.quads, i.nquads as usize * 4),
            tris: slice(i.tris, i.ntris as usize * 3),
            template: if i.template_.is_null() || i.template_len == 0 { None } else { Some(slice(i.template_, i.template_len as usize)) },
            margin: if i.margin > 0.0 { i.margin } else { LEAF_MARGIN },
            skirt_sides: i.skirt_sides,
            skirt_depth: i.skirt_depth,
            skirt_lip: i.skirt_lip,
            quad_tiles: slice(i.quad_tiles, if i.quad_tiles.is_null() { 0 } else { i.nquads as usize }),
            quad_solid: slice(i.quad_solid, if i.quad_solid.is_null() { 0 } else { i.nquads as usize }),
            solve: if i.solve_fn.is_some() { Some(&solve_c) } else { None },
            ground: cg.as_ref().map(|g| g as &dyn crate::GroundTexels),
            old_xz: slice(i.old_xz, 2 * n_old),
            old_yn: slice(i.old_yn, 2 * n_old),
            projections: projections.as_deref(),
            old_word: slice(i.old_word, n_old),
            bare: slice(i.bare, if i.bare.is_null() { 0 } else { nv }),
        };
        let a = convert(&m).map_err(|e| (e.code(), format!("{e:?}")))?;
        let a = Box::into_raw(Box::new(a));
        let r = &*a;
        let o = PmOut {
            abi: PM_ABI,
            index_size: r.index_size as u32,
            nindices: r.nindices,
            nrecords: r.nrecords,
            npositions: r.npositions,
            nquads: r.nquads,
            ntris: r.ntris,
            nbuckets: (r.buckets.len() / 18) as u32,
            indices: r.indices.as_ptr(),
            vertices: r.vertices.as_ptr(),
            positions: r.positions.as_ptr(),
            quad_infos: r.quad_infos.as_ptr(),
            triangle_indices: r.triangle_indices.as_ptr(),
            group_tri_indices: r.group_tri_indices.as_ptr(),
            prims: r.prims.as_ptr() as *const f32,
            buckets: r.buckets.as_ptr(),
            quad_buffer: r.quad_buffer.as_ptr(),
            bbox: r.bbox,
            aw: r.aw,
            ah: r.ah,
            tmap: r.tmap.as_ptr(),
            disp: r.disp.as_ptr(),
            normal: r.normal.as_ptr(),
            mw: r.mw,
            mh: r.mh,
            material: r.material.as_ptr(),
            color: r.color.as_ptr(),
            baked: r.baked.as_ptr(),
            iw: r.iw,
            ih: r.ih,
            indirection: r.indirection.as_ptr(),
            ssdf: r.ssdf.as_ptr(),
            collision: r.collision.as_ptr(),
            collision_len: r.collision.len() as u32,
            paired: r.stats.paired,
            singles: r.stats.singles,
            fine: r.stats.fine,
            code_max: r.stats.code_max,
            collision_tris: r.stats.collision_tris,
            min_edge: r.stats.min_edge,
            owner: a,
            skirt_quads: r.stats.skirt_quads,
            skirt_dropped: r.stats.skirt_dropped,
            solved_quads: r.stats.solved_quads,
            solved_texels: r.stats.solved_texels,
            solve_far: r.stats.solve_far,
            solve_miss: r.stats.solve_miss,
            solve_ms: r.stats.solve_ms,
            ground_quads: r.stats.ground_quads,
            ground_texels: r.stats.ground_texels,
            ground_ms: r.stats.ground_ms,
            colour_only: r.colour_only as u32,
            colour_texels: r.stats.colour_texels,
        };
        Ok(Box::into_raw(Box::new(o)))
    }));
    match r {
        Ok(Ok(p)) => {
            *out = p;
            0
        }
        Ok(Err((code, m))) => {
            set_error(m);
            code
        }
        Err(e) => {
            let m = e.downcast_ref::<String>().cloned().or_else(|| e.downcast_ref::<&str>().map(|s| s.to_string())).unwrap_or_else(|| "panic".into());
            set_error(format!("panic: {m}"));
            1
        }
    }
}

/// # Safety
/// `o` comes from `pm_convert` and is freed once.
#[no_mangle]
pub unsafe extern "C" fn pm_free(o: *mut PmOut) {
    if o.is_null() {
        return;
    }
    let o = Box::from_raw(o);
    if !o.owner.is_null() {
        drop(Box::from_raw(o.owner));
    }
}

/// Copies the last error of this thread into `buf` (NUL-terminated, cut to `len`); returns its full length.
///
/// # Safety
/// `buf` has `len` writable bytes (or is null).
#[no_mangle]
pub unsafe extern "C" fn pm_last_error(buf: *mut u8, len: u32) -> u32 {
    LAST_ERROR.with(|e| {
        let s = e.borrow();
        if !buf.is_null() && len > 0 {
            let n = s.len().min(len as usize - 1);
            std::ptr::copy_nonoverlapping(s.as_ptr(), buf, n);
            *buf.add(n) = 0;
        }
        s.len() as u32
    })
}

/// Take the material projections of a build's `preview.json` (UTF-8 path, NUL-terminated): from now on every converted patch keeps at most 4 materials per
/// texel cell, as the build's patches do. 0 ok (a file of an older version without them: the last ones stay), else as `pm_convert`.
///
/// # Safety
/// `path` is a NUL-terminated string.
#[no_mangle]
pub unsafe extern "C" fn pm_preview(path: *const std::ffi::c_char) -> i32 {
    if path.is_null() {
        set_error("null argument".into());
        return 3;
    }
    let r = panic::catch_unwind(AssertUnwindSafe(|| -> Result<(), String> {
        let p = std::ffi::CStr::from_ptr(path).to_str().map_err(|e| e.to_string())?;
        let text = std::fs::read_to_string(p).map_err(|e| format!("{p}: {e}"))?;
        if let Some(t) = Projections::of_preview(&text).map_err(|e| e.to_string())? {
            *PROJECTIONS.write().unwrap_or_else(|e| e.into_inner()) = Some(Arc::new(t));
        }
        Ok(())
    }));
    match r {
        Ok(Ok(())) => 0,
        Ok(Err(m)) => {
            set_error(m);
            3
        }
        Err(_) => {
            set_error("panic: pm_preview".into());
            1
        }
    }
}

#[no_mangle]
pub extern "C" fn pm_abi() -> u32 {
    PM_ABI
}
