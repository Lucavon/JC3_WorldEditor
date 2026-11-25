//! numpy functions the texel path uses that `jc3_core::npmath` does not have: `np.interp`, `argmax`, `np.mod` (float64), `np.degrees`.
//! Each mirrors numpy's C loop element by element (numpy 2.5.4).

use jc3_core::npmath::max_np;

/// `np.interp(x, xp, fp)` for one float64 element: the slope of the segment times the distance from its left end, plus its left value. Beyond the ends it
/// holds `fp[0]` / `fp[-1]`; exactly on `xp[j]` it is `fp[j]`; NaN stays NaN. `xp` must not decrease (the caller's table is a percentile list).
/// numpy's `binary_search_with_guess` finds the last `j` with `xp[j] <= x` however it gets there, so a partition point is the same index.
#[inline]
pub fn interp(x: f64, xp: &[f64], fp: &[f64]) -> f64 {
    let n = xp.len();
    if x.is_nan() {
        return x;
    }
    if x < xp[0] {
        return fp[0];
    }
    if x > xp[n - 1] {
        return fp[n - 1];
    }
    let j = xp.partition_point(|&v| v <= x) - 1;
    if j == n - 1 {
        return fp[j];
    }
    if xp[j] == x {
        return fp[j];
    }
    let slope = (fp[j + 1] - fp[j]) / (xp[j + 1] - xp[j]);
    let mut r = slope * (x - xp[j]) + fp[j];
    if r.is_nan() {
        r = slope * (x - xp[j + 1]) + fp[j + 1];
        if r.is_nan() && fp[j] == fp[j + 1] {
            r = fp[j];
        }
    }
    r
}

/// `a.argmax(-1)` of one row of float64: the first of equal maxima; the first NaN wins over everything (numpy's `DOUBLE_argmax`).
#[inline]
pub fn argmax(a: &[f64]) -> usize {
    let mut best = 0;
    let mut mp = a[0];
    if mp.is_nan() {
        return 0;
    }
    for (i, &v) in a.iter().enumerate().skip(1) {
        if !(v <= mp) {
            mp = v;
            best = i;
            if mp.is_nan() {
                break;
            }
        }
    }
    best
}

/// `np.mod(a, b)` on float64 for a positive `b`: `fmod`, plus `b` when the remainder is negative, and +0 for a zero remainder (numpy's `npy_remainder`).
#[inline]
pub fn mod_pos(a: f64, b: f64) -> f64 {
    let m = a % b;
    if m != 0.0 {
        if m < 0.0 {
            m + b
        } else {
            m
        }
    } else {
        0.0f64.copysign(b)
    }
}

/// `np.degrees(x)`: `x * (180 / pi)`.
#[inline]
pub fn degrees(x: f64) -> f64 {
    x * (180.0 / std::f64::consts::PI)
}

/// Python's `max(a, b)` on floats: `a` unless `b` is greater.
#[inline]
pub fn py_max(a: f64, b: f64) -> f64 {
    if b > a {
        b
    } else {
        a
    }
}

/// Python's `min(a, b)` on floats: `a` unless `b` is smaller.
#[inline]
pub fn py_min(a: f64, b: f64) -> f64 {
    if b < a {
        b
    } else {
        a
    }
}

/// `np.max` of a float64 array: NaN if any element is NaN (numpy propagates it), else the largest; an empty array is the caller's business.
#[inline]
pub fn np_max(a: &[f64]) -> f64 {
    let mut m = a[0];
    for &v in &a[1..] {
        m = max_np(m, v);
    }
    m
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn interp_edges() {
        let xp = [0.0, 1.0, 2.0];
        let fp = [0.0, 0.5, 1.0];
        assert_eq!(interp(-1.0, &xp, &fp), 0.0);
        assert_eq!(interp(0.0, &xp, &fp), 0.0);
        assert_eq!(interp(0.5, &xp, &fp), 0.25);
        assert_eq!(interp(2.0, &xp, &fp), 1.0);
        assert_eq!(interp(3.0, &xp, &fp), 1.0);
        assert!(interp(f64::NAN, &xp, &fp).is_nan());
    }

    #[test]
    fn argmax_first_wins() {
        assert_eq!(argmax(&[0.0, 2.0, 2.0, 1.0]), 1);
        assert_eq!(argmax(&[1.0, f64::NAN, 5.0]), 1);
        assert_eq!(argmax(&[f64::NAN, 5.0]), 0);
    }

    #[test]
    fn mod_matches_python_rule() {
        assert_eq!(mod_pos(-1.0, 3.0), 2.0);
        assert!(mod_pos(-0.0, 3.0).is_sign_positive());
        assert_eq!(mod_pos(7.5, 3.0), 1.5);
    }
}
