//! S3D bake: the sculpt kernel's volume (`jc3_sculpt3d::Volume`, replayed from a layer's `strokes.jsonl`) as the patch kernels' `jc3_core::solid::Solid` (the impl is the kernel's own,
//! `jc3_sculpt3d::solid`: one field for the bake, the editor's worker and the game's preview). The volume reads the
//! ground a missing brick stands for through a callback into this handle's own sampler (`HeightSampler::base_height`), so volume and patches agree on the ground.

use crate::HHandle;
use jc3_core::KernelError;
use jc3_sculpt3d::{ground::Ground as KGround, io, Volume};
use std::ffi::c_void;

pub struct VolSolid {
    pub vol: Volume,
    pub strokes: u32,
}

/// The volume's ground: `n` heights at the (x, z) pairs, from the handle's sampler without folds or solid.
unsafe extern "C" fn ground_cb(user: *mut c_void, xz: *const f64, out: *mut f64, n: i64) {
    let hh = &*(user as *const HHandle);
    let s = hh.ground_sampler().expect("the sampler opened before the volume");
    for i in 0..n as usize {
        *out.add(i) = s.base_height(*xz.add(2 * i), *xz.add(2 * i + 1));
    }
}

impl VolSolid {
    /// Replays the op log over the ground of `hh` (which must stay at its address while the volume lives: the handle owns it).
    pub unsafe fn open(hh: *const HHandle, log: &str, vs: f64) -> Result<VolSolid, KernelError> {
        let ground = KGround::Callback { f: ground_cb, user: hh as *mut c_void };
        let mut vol = Volume::new(vs, ground).map_err(KernelError::BadInput)?;
        let strokes = io::replay(&mut vol, log)?;
        Ok(VolSolid { vol, strokes })
    }
}
