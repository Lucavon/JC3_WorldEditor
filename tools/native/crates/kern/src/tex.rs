//! The 4-key limit for the callers that do not go through the one-call patch path (`whole.rs`): the live ground, the checker and the vanilla painter (`limit_cell_keys`,
//! `count_cell_keys`). The arithmetic is `jc3_patch::textures`, one implementation for all.

use crate::patch::slice;
use jc3_core::KernelError;
use jc3_patch::textures::{count_cell_keys, limit_cell_keys, Consts, ProjLists};

/// `PTYPE`, `proj_slots.LISTS` (flattened (x, y, z), the length of each list), `WEIGHT_MAX`, `GRADE_K`.
#[repr(C)]
pub struct TexConsts {
    pub ptype: *const i64,
    pub nptype: i64,
    pub proj: *const f64,
    pub nproj: i64,
    pub proj_lens: *const i64,
    pub nlists: i64,
    pub weight_max: f64,
    pub grade_k: f64,
}

/// `mode` 0: `limit_cell_keys`, `mat` (`hh * hw` u32) in place, `*dropped` the B entries it dropped. 1: `count_cell_keys` into `count` (`(hh - 1) * (hw - 1)` bytes). `nw`, `nh`: the normal
/// texture's size in texels (rgba).
#[no_mangle]
#[allow(clippy::too_many_arguments)]
pub unsafe extern "C" fn jc3_cell_keys(c: *const TexConsts, mat: *mut u32, hh: i64, hw: i64, normal: *const u8, nh: i64, nw: i64, mode: i32, count: *mut u8, dropped: *mut i64) -> i32 {
    crate::guard(|| {
        let c = &*c;
        let lists = ProjLists::new(slice(c.proj, c.nproj), slice(c.proj_lens, c.nlists))?;
        let consts = Consts { ptype: slice(c.ptype, c.nptype), lists: &lists, weight_max: c.weight_max as f32, grade_k: c.grade_k as f32 };
        if consts.ptype.len() < 1024 {
            return Err(KernelError::BadInput("cell keys: the projection table".into()));
        }
        let (h, w) = (hh.max(0) as usize, hw.max(0) as usize);
        if h > 0 && w > 0 && (nh < 2 * hh - 1 || nw < 2 * hw - 1) {
            return Err(KernelError::BadInput("cell keys: the normal texture is smaller than the duplex".into()));
        }
        let n = slice(normal, nh * nw * 4);
        let m = std::slice::from_raw_parts_mut(mat, h * w);
        if mode == 0 {
            *dropped = limit_cell_keys(m, h, w, n, nw as usize, &consts);
        } else {
            let k = count_cell_keys(m, h, w, n, nw as usize, &consts);
            std::ptr::copy_nonoverlapping(k.as_ptr(), count, k.len());
        }
        Ok(())
    })
}
