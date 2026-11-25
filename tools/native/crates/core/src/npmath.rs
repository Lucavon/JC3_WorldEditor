//! numpy's elementwise semantics where they are not plain IEEE (measured on numpy 2.5.4, tools/native/parity/prove_math.py).

use core::arch::x86_64::{_mm_cvttsd_si64, _mm_set_sd};
use core::ops::{Add, AddAssign};

/// `np.minimum(a, b)` for one element: NaN in either gives that NaN (`a`'s when both), and two equal values, +0 and -0 included, give `b`.
/// `np.minimum.accumulate` is this with `a` = the running value. numpy's SIMD loops and scalar tails agree.
#[inline(always)]
pub fn min_np<T: PartialOrd + Copy>(a: T, b: T) -> T {
    #[allow(clippy::eq_op)]
    if a < b || a != a {
        a
    } else {
        b
    }
}

/// `np.maximum(a, b)` for one element: the same rule as `min_np`.
#[inline(always)]
pub fn max_np<T: PartialOrd + Copy>(a: T, b: T) -> T {
    #[allow(clippy::eq_op)]
    if a > b || a != a {
        a
    } else {
        b
    }
}

/// `np.clip(x, lo, hi)`. Not `min_np(max_np(x, lo), hi)`: clip keeps `x` on a tie, so `np.clip(-0.0, 0, 1)` is -0.0 (measured), and NaN stays NaN.
#[inline(always)]
pub fn clip_np<T: PartialOrd + Copy>(x: T, lo: T, hi: T) -> T {
    if x < lo {
        lo
    } else if x > hi {
        hi
    } else {
        x
    }
}

/// `.astype(np.int64)`, the C cast numpy compiles to `cvttsd2si`: out of range and NaN give `i64::MIN`, where Rust's `as` would saturate.
#[inline(always)]
pub fn trunc_i64(v: f64) -> i64 {
    unsafe { _mm_cvttsd_si64(_mm_set_sd(v)) }
}

/// A float type numpy sums pairwise.
pub trait NpFloat: Copy + Add<Output = Self> + AddAssign {
    const ZERO: Self;
    const NEG_ZERO: Self;
}

impl NpFloat for f64 {
    const ZERO: Self = 0.0;
    const NEG_ZERO: Self = -0.0;
}

impl NpFloat for f32 {
    const ZERO: Self = 0.0;
    const NEG_ZERO: Self = -0.0;
}

const PW_BLOCKSIZE: usize = 128;

/// numpy's `DOUBLE_pairwise_sum` / `FLOAT_pairwise_sum`, in numpy's order: below 8 elements left to right from -0, up to 128 with eight
/// accumulators, above that two halves whose split is a multiple of 8.
pub fn pairwise_sum<T: NpFloat>(a: &[T]) -> T {
    let n = a.len();
    if n < 8 {
        let mut res = T::NEG_ZERO;
        for &v in a {
            res += v;
        }
        res
    } else if n <= PW_BLOCKSIZE {
        let mut r = [a[0], a[1], a[2], a[3], a[4], a[5], a[6], a[7]];
        let mut i = 8;
        while i < n - (n % 8) {
            for k in 0..8 {
                r[k] += a[i + k];
            }
            i += 8;
        }
        let mut res = ((r[0] + r[1]) + (r[2] + r[3])) + ((r[4] + r[5]) + (r[6] + r[7]));
        while i < n {
            res += a[i];
            i += 1;
        }
        res
    } else {
        let mut n2 = n / 2;
        n2 -= n2 % 8;
        pairwise_sum(&a[..n2]) + pairwise_sum(&a[n2..])
    }
}

/// `a.sum(-1)` of one contiguous row: 0 + the pairwise sum of every element, so a row of only -0 sums to +0.
/// `a.sum(0)` over an interleaved axis is NOT this: there numpy adds whole rows, left to right.
#[inline]
pub fn np_sum<T: NpFloat>(a: &[T]) -> T {
    T::ZERO + pairwise_sum(a)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn min_max_take_b_on_equal_zeros() {
        assert!(min_np(0.0f64, -0.0f64).is_sign_negative());
        assert!(min_np(-0.0f64, 0.0f64).is_sign_positive());
        assert!(max_np(0.0f32, -0.0f32).is_sign_negative());
        assert!(min_np(f64::NAN, 1.0).is_nan());
        assert!(min_np(1.0, f64::NAN).is_nan());
        assert!(clip_np(-0.0f64, 0.0, 1.0).is_sign_negative());
        assert!(clip_np(f64::NAN, 0.0, 1.0).is_nan());
        assert_eq!(clip_np(-5e-324f64, 0.0, 1.0), 0.0);
    }

    #[test]
    fn cast_is_cvttsd2si() {
        assert_eq!(trunc_i64(-1.5), -1);
        assert_eq!(trunc_i64(f64::NAN), i64::MIN);
        assert_eq!(trunc_i64(1e300), i64::MIN);
    }

    #[test]
    fn sum_of_negative_zeros_is_positive_zero() {
        assert!(np_sum(&[-0.0f64, -0.0]).is_sign_positive());
        assert_eq!(np_sum::<f64>(&[]), 0.0);
    }
}
