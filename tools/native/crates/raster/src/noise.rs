//! `terrain_shape.noise`: value noise in 0..1 on the integer lattice, hashed (no table), quintic interpolation. Not `terrain_gen.Noise` (that one is jc3-core's, with a random table).
//!
//! The hash is `(ix * 374761393 + iz * 668265263 + seed_term) & 0xFFFFFFFF` on int64 arrays in numpy. Only the low 32 bits ever matter, and int64 wraps mod 2^64, so
//! u32 wrapping arithmetic gives the same bits, and so does an `ix` that `astype(np.int64)` made `i64::MIN` out of range (`trunc_i64`).

use jc3_core::trunc_i64;

/// `seed * 2246822519 & 0xFFFFFFFF` with Python's unbounded ints: the part of the hash that depends on the seed only.
#[inline]
pub fn seed_term(seed: i64) -> u32 {
    ((seed as i128 * 2_246_822_519i128) & 0xFFFF_FFFF) as u32
}

/// `_hash(ix, iz, seed)` with `seed_term(seed)`.
#[inline(always)]
pub fn hash(ix: i64, iz: i64, seed_term: u32) -> f64 {
    let mut h = (ix as u32).wrapping_mul(374_761_393).wrapping_add((iz as u32).wrapping_mul(668_265_263)).wrapping_add(seed_term);
    h = (h ^ (h >> 13)).wrapping_mul(1_274_126_177);
    ((h ^ (h >> 16)) as f64) / 4_294_967_295.0
}

/// `terrain_shape.noise(x, z, seed)` for one point.
#[inline(always)]
pub fn noise(x: f64, z: f64, seed_term: u32) -> f64 {
    let (xf, zf) = (x.floor(), z.floor());
    let (fx, fz) = (x - xf, z - zf);
    let (xi, zi) = (trunc_i64(xf), trunc_i64(zf));
    let ux = fx * fx * fx * (fx * (fx * 6.0 - 15.0) + 10.0);
    let uz = fz * fz * fz * (fz * (fz * 6.0 - 15.0) + 10.0);
    let (a, b) = (hash(xi, zi, seed_term), hash(xi.wrapping_add(1), zi, seed_term));
    let (c, d) = (hash(xi, zi.wrapping_add(1), seed_term), hash(xi.wrapping_add(1), zi.wrapping_add(1), seed_term));
    (a * (1.0 - ux) + b * ux) * (1.0 - uz) + (c * (1.0 - ux) + d * ux) * uz
}

/// `terrain_shape.noise(x, z, seed)` over arrays (the same length).
pub fn noise_slice(x: &[f64], z: &[f64], seed: i64, out: &mut [f64], opts: crate::par::Opts) {
    assert!(x.len() == z.len() && x.len() == out.len(), "noise: lengths");
    let st = seed_term(seed);
    let chunk = opts.chunk_or(1 << 14);
    crate::par::for_chunks(opts, out, chunk, |i, o| {
        let base = i * chunk;
        for (j, v) in o.iter_mut().enumerate() {
            *v = noise(x[base + j], z[base + j], st);
        }
    });
}
