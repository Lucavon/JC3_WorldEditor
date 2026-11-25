//! Two scalar things the Python reference does with plain Python floats, not numpy: `float ** float` and the builtin `sum()` of floats.

/// `x ** y` for Python floats: CPython's `float_pow` calls the C runtime's `pow` (here ucrtbase.dll, the library Rust's `powf` ends in too, named so the build says what it uses).
/// The special cases CPython handles before the call (`y == 0`, `x == 1`) give the same value from `pow`.
#[inline]
pub fn pow(x: f64, y: f64) -> f64 {
    jc3_core::crt::pow(x, y)
}

/// Builtin `sum(list of floats)`, CPython 3.12 and later: Neumaier's compensated sum. The first item is `0 + item`; the compensation is added at the end
/// when it is non-zero and finite (§5 of the plan: 10.9 % of ordinary sums differ from a left-to-right one).
pub fn py_sum(items: &[f64]) -> f64 {
    let mut it = items.iter();
    let first = match it.next() {
        Some(&v) => 0.0f64 + v, // int 0 + float: the sum of a lone -0.0 is +0.0
        None => return 0.0,
    };
    let (mut s, mut c) = (first, 0.0f64);
    for &x in it {
        let t = s + x;
        if s.abs() >= x.abs() {
            c += (s - t) + x;
        } else {
            c += (x - t) + s;
        }
        s = t;
    }
    if c != 0.0 && c.is_finite() {
        s += c;
    }
    s
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn compensated_where_a_plain_sum_loses() {
        // 1e16 + 1 + 1 + -1e16: a left-to-right sum gives 0 (each 1 is lost), the compensated one gives 2
        assert_eq!(py_sum(&[1e16, 1.0, 1.0, -1e16]), 2.0);
        assert_eq!(py_sum(&[]), 0.0);
        assert!(py_sum(&[-0.0]).is_sign_positive());
    }
}
