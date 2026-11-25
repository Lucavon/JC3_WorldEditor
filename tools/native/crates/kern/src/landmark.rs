//! The landmark bake's source lookup (`jc3-landmark`) behind `tools/re/native_landmark.py`: `landmark.source_lookup` for one atlas. C-order float64 / int64 arrays in, the
//! caller's `out` (int64, n) and `q` (float64, n x 3) out, in `guard`: a refusal is code 2 (Python does that call), a panic code 1. `jobs` is the thread count; it changes the
//! speed and never a byte (points are independent).

use crate::guard;
use jc3_core::KernelError;
use jc3_landmark::{source_lookup, Lookup};

unsafe fn slice<'a, T>(p: *const T, n: usize, what: &str) -> Result<&'a [T], KernelError> {
    if n == 0 {
        return Ok(&[]);
    }
    if p.is_null() {
        return Err(KernelError::BadInput(format!("{what}: null pointer")));
    }
    Ok(std::slice::from_raw_parts(p, n))
}

unsafe fn slice_mut<'a, T>(p: *mut T, n: usize, what: &str) -> Result<&'a mut [T], KernelError> {
    if n == 0 {
        return Ok(&mut []);
    }
    if p.is_null() {
        return Err(KernelError::BadInput(format!("{what}: null pointer")));
    }
    Ok(std::slice::from_raw_parts_mut(p, n))
}

/// `source_lookup(P, N, B, src, radius, w_normal, w_bit)` with `tn` (the unit triangle normals) computed by the caller: `n` points `p`, `nrm` (n x 3), `b` (n); `m` triangles
/// `t` (m x 3 x 3), `tn` (m x 3), `bits` (m); `nr` radii.
#[no_mangle]
pub unsafe extern "C" fn jc3_landmark_lookup(
    p: *const f64,
    nrm: *const f64,
    b: *const i64,
    n: i64,
    t: *const f64,
    tn: *const f64,
    bits: *const i64,
    m: i64,
    radius: *const f64,
    nr: i64,
    w_normal: f64,
    w_bit: f64,
    out: *mut i64,
    q: *mut f64,
    jobs: i32,
) -> i32 {
    guard(|| {
        if n < 0 || m < 0 || nr < 0 {
            return Err(KernelError::BadInput("negative length".into()));
        }
        let (n, m, nr) = (n as usize, m as usize, nr as usize);
        let l = Lookup {
            p: slice(p, 3 * n, "p")?,
            n: slice(nrm, 3 * n, "nrm")?,
            b: slice(b, n, "b")?,
            t: slice(t, 9 * m, "t")?,
            tn: slice(tn, 3 * m, "tn")?,
            bits: slice(bits, m, "bits")?,
            radius: slice(radius, nr, "radius")?,
            w_normal,
            w_bit,
        };
        let (out, q) = (slice_mut(out, n, "out")?, slice_mut(q, 3 * n, "q")?);
        source_lookup(&l, out, q, jobs.max(1) as usize).map_err(KernelError::BadInput)
    })
}
