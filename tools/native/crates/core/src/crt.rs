//! The C runtime's math functions: the same ucrtbase.dll entry points numpy calls (optimization-plan section 5). No +crt-static.
//!
//! Proved against numpy on 10^8 values (tools/native/parity/prove_math.py). `np.tanh` differs from UCRT by at most one ulp on 20 % of arguments: `tanh` here is the C runtime's, for the
//! procedural island only (its terrain is compared as bytes, not as heights).

extern "C" {
    #[link_name = "exp"]
    fn crt_exp(x: f64) -> f64;
    #[link_name = "_hypot"]
    fn crt_hypot(x: f64, y: f64) -> f64;
    #[link_name = "atan"]
    fn crt_atan(x: f64) -> f64;
    #[link_name = "sin"]
    fn crt_sin(x: f64) -> f64;
    #[link_name = "cos"]
    fn crt_cos(x: f64) -> f64;
    #[link_name = "acos"]
    fn crt_acos(x: f64) -> f64;
    #[link_name = "atan2"]
    fn crt_atan2(y: f64, x: f64) -> f64;
    #[link_name = "pow"]
    fn crt_pow(x: f64, y: f64) -> f64;
    #[link_name = "tanh"]
    fn crt_tanh(x: f64) -> f64;
}

/// `x ** y`: CPython's `float_pow` and numpy's float64 power both end in the C runtime's `pow` (0 of 200,000 values differ).
#[inline]
pub fn pow(x: f64, y: f64) -> f64 {
    unsafe { crt_pow(x, y) }
}

/// The C runtime's `tanh` (not `np.tanh`: the module's first lines).
#[inline]
pub fn tanh(x: f64) -> f64 {
    unsafe { crt_tanh(x) }
}

/// `np.exp` on float64.
#[inline]
pub fn exp(x: f64) -> f64 {
    unsafe { crt_exp(x) }
}

/// `np.hypot` on float64 (MSVC's `hypot` is an inline call of `_hypot`).
#[inline]
pub fn hypot(x: f64, y: f64) -> f64 {
    unsafe { crt_hypot(x, y) }
}

/// `np.arctan` on float64.
#[inline]
pub fn atan(x: f64) -> f64 {
    unsafe { crt_atan(x) }
}

/// `np.sin` on float64.
#[inline]
pub fn sin(x: f64) -> f64 {
    unsafe { crt_sin(x) }
}

/// `np.cos` on float64.
#[inline]
pub fn cos(x: f64) -> f64 {
    unsafe { crt_cos(x) }
}

/// `np.arccos` on float64 (moved here from the texel crate in RS-6; equal to numpy on 200,000 values, `parity_units`).
#[inline]
pub fn acos(x: f64) -> f64 {
    unsafe { crt_acos(x) }
}

/// `np.arctan2(y, x)` on float64 (moved here from the texel crate in RS-6).
#[inline]
pub fn atan2(y: f64, x: f64) -> f64 {
    unsafe { crt_atan2(y, x) }
}
