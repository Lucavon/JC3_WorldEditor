//! CPython's float arithmetic where it is not plain IEEE (optimization-plan section 5): `sum()` on floats, `math.dist`, `math.hypot`, float `%`
//! and the `f32` round trip of `struct.pack("<f")`. Python 3.13 is the reference (build/opt/env.json).
//!
//! The navmesh generator calls these on its own float lists (`polygon_area_xz`, `centroid`, the cluster mean and pick, the graph cost), so the
//! bytes only match if the port gives the bits of CPython. `tools/native/parity/dump_nav_math.py` records them and `tests/parity_nav_math.rs`
//! compares.

/// `sum(iterable_of_python_floats)`: the start is the int 0, the first float becomes `0 + x`, and from the second item on CPython (3.12+) adds with
/// Neumaier compensation and adds the compensation once at the end. A `numpy.float64` item is *not* an exact float to CPython: such a sum is plain
/// left-to-right addition, see `plain_sum`.
#[inline]
pub fn py_sum(mut it: impl Iterator<Item = f64>) -> f64 {
    let Some(first) = it.next() else { return 0.0 };
    let mut f = 0.0 + first;
    let mut c = 0.0f64;
    for x in it {
        let t = f + x;
        if f.abs() >= x.abs() {
            c += (f - t) + x;
        } else {
            c += (x - t) + f;
        }
        f = t;
    }
    // "Avoid losing the sign on a negative result, and don't let adding the compensation convert an infinite or overflowed sum to a NaN."
    if c != 0.0 && c.is_finite() {
        f += c;
    }
    f
}

/// `sum(...)` of `numpy.float64` items: `0 + a + b + ...` left to right (the int 0 start gives `0.0 + a`).
#[inline]
pub fn plain_sum(it: impl Iterator<Item = f64>) -> f64 {
    let mut s = 0.0f64;
    let mut first = true;
    for x in it {
        s = if first { 0.0 + x } else { s + x };
        first = false;
    }
    s
}

#[derive(Clone, Copy)]
struct Dl {
    hi: f64,
    lo: f64,
}

/// `dl_fast_sum`: x = a + b; y = (a - x) + b.
#[inline(always)]
fn dl_fast_sum(a: f64, b: f64) -> Dl {
    let x = a + b;
    Dl { hi: x, lo: (a - x) + b }
}

/// `dl_mul`: z = x * y; zz = fma(x, y, -z).
#[inline(always)]
fn dl_mul(x: f64, y: f64) -> Dl {
    let z = x * y;
    Dl { hi: z, lo: x.mul_add(y, -z) }
}

/// `frexp(max)` exponent: max = m * 2^e with 0.5 <= |m| < 1.
fn frexp_exp(x: f64) -> i32 {
    let b = x.to_bits();
    let e = ((b >> 52) & 0x7ff) as i32;
    if e == 0 {
        // subnormal: normalise
        let m = b & 0x000f_ffff_ffff_ffff;
        let lz = m.leading_zeros() as i32 - 12; // leading zeros inside the 52 bit mantissa field
        return -1022 - lz;
    }
    e - 1022
}

/// `ldexp(1.0, e)` for the exponent range that occurs here (|e| <= 1074).
fn pow2(e: i32) -> f64 {
    if e >= -1022 {
        f64::from_bits(((e + 1023) as u64) << 52)
    } else {
        f64::from_bits(1u64 << (e + 1074))
    }
}

/// CPython's `vector_norm(n, vec, max, found_nan)` (Modules/mathmodule.c, 3.12+). `vec` holds the absolute values.
fn vector_norm(vec: &mut [f64], max: f64, found_nan: bool) -> f64 {
    if max.is_infinite() {
        return max;
    }
    if found_nan {
        return f64::NAN;
    }
    if max == 0.0 || vec.len() <= 1 {
        return max;
    }
    let max_e = frexp_exp(max);
    if max_e < -1023 {
        // "When max_e < -1023, ldexp(1.0, -max_e) would overflow."
        for v in vec.iter_mut() {
            *v /= f64::MIN_POSITIVE;
        }
        return f64::MIN_POSITIVE * vector_norm(vec, max / f64::MIN_POSITIVE, found_nan);
    }
    let scale = pow2(-max_e);
    let (mut csum, mut frac1, mut frac2) = (1.0f64, 0.0f64, 0.0f64);
    for &v in vec.iter() {
        let x = v * scale; // lossless scaling
        let pr = dl_mul(x, x); // lossless squaring
        let sm = dl_fast_sum(csum, pr.hi); // lossless addition
        csum = sm.hi;
        frac1 += pr.lo; // lossy addition
        frac2 += sm.lo;
    }
    let mut h = (csum - 1.0 + (frac1 + frac2)).sqrt();
    let pr = dl_mul(-h, h);
    let sm = dl_fast_sum(csum, pr.hi);
    csum = sm.hi;
    frac1 += pr.lo;
    frac2 += sm.lo;
    let x = csum - 1.0 + (frac1 + frac2);
    h += x / (2.0 * h); // differential correction
    h / scale
}

/// `math.dist(p, q)` for 3 coordinates.
#[inline]
pub fn dist3(p: [f64; 3], q: [f64; 3]) -> f64 {
    let mut d = [0.0f64; 3];
    let (mut max, mut nan) = (0.0f64, false);
    for i in 0..3 {
        let x = (p[i] - q[i]).abs();
        d[i] = x;
        nan |= x.is_nan();
        if x > max {
            max = x;
        }
    }
    vector_norm(&mut d, max, nan)
}

/// `math.hypot(a, b)`.
#[inline]
pub fn hypot2(a: f64, b: f64) -> f64 {
    let mut d = [a.abs(), b.abs()];
    let nan = d[0].is_nan() || d[1].is_nan();
    let mut max = 0.0f64;
    for &x in &d {
        if x > max {
            max = x;
        }
    }
    vector_norm(&mut d, max, nan)
}

/// Python `a % b` for floats (the result has the sign of the divisor; an exact zero gets the divisor's sign).
#[inline]
pub fn py_fmod(a: f64, b: f64) -> f64 {
    let m = a % b;
    if m != 0.0 {
        if (b < 0.0) != (m < 0.0) {
            m + b
        } else {
            m
        }
    } else {
        0.0f64.copysign(b)
    }
}

/// `struct.unpack("<f", struct.pack("<f", v))[0]`. (`pack` raises OverflowError for a finite value beyond float range; here it saturates to
/// infinity, which no tile coordinate reaches.)
#[inline(always)]
pub fn f32r(v: f64) -> f64 {
    v as f32 as f64
}

/// `navmesh.float_to_half`: the upper 16 bits of the float32 after adding 0x8000 (round to nearest, bfloat16).
#[inline]
pub fn float_to_half(f: f64) -> u16 {
    let u = (f as f32).to_bits();
    (u.wrapping_add(0x8000) >> 16) as u16
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn sum_is_compensated_after_the_first_item() {
        // plain left-to-right gives 0.0, Neumaier gives 1.0
        assert_eq!(py_sum([1e16, 1.0, -1e16].into_iter()), 1.0);
        assert_eq!(plain_sum([1e16, 1.0, -1e16].into_iter()), 0.0);
        assert_eq!(py_sum([-0.0].into_iter()).to_bits(), 0.0f64.to_bits());
    }

    #[test]
    fn hypot_of_a_3_4_5() {
        assert_eq!(hypot2(3.0, 4.0), 5.0);
        assert_eq!(dist3([0.0, 0.0, 0.0], [2.0, 3.0, 6.0]), 7.0);
    }

    #[test]
    fn modulo_follows_python() {
        assert_eq!(py_fmod(-0.5, 4.0), 3.5);
        assert_eq!(py_fmod(4.0, 4.0).to_bits(), 0.0f64.to_bits());
        assert_eq!(py_fmod(-4.0, 4.0).to_bits(), 0.0f64.to_bits());
        assert_eq!(py_fmod(5.25, 4.0), 1.25);
    }
}
