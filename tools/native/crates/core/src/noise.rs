//! `terrain_gen.Noise`: smooth 2D value noise over a 256 x 256 random lattice, and fBm. The table comes from Python
//! (`np.random.default_rng(seed).random((256, 256)) * 2 - 1`): no PCG64 here.

use crate::npmath::trunc_i64;

pub const TABLE: usize = 256 * 256;

#[derive(Clone, Copy)]
pub struct Noise<'a> {
    t: &'a [f64; TABLE],
}

impl<'a> Noise<'a> {
    pub fn new(t: &'a [f64]) -> Option<Self> {
        Some(Noise { t: t.try_into().ok()? })
    }

    /// `Noise.value`.
    #[inline]
    pub fn value(&self, x: f64, z: f64) -> f64 {
        let (xi, zi) = (x.floor(), z.floor());
        let (fx, fz) = (x - xi, z - zi);
        let (xi, zi) = ((trunc_i64(xi) & 255) as usize, (trunc_i64(zi) & 255) as usize);
        let (x1, z1) = ((xi + 1) & 255, (zi + 1) & 255);
        let sx = fx * fx * fx * (fx * (fx * 6.0 - 15.0) + 10.0);
        let sz = fz * fz * fz * (fz * (fz * 6.0 - 15.0) + 10.0);
        let at = |j: usize, i: usize| self.t[(j << 8 | i) & (TABLE - 1)];
        let a = at(zi, xi) + (at(zi, x1) - at(zi, xi)) * sx;
        let b = at(z1, xi) + (at(z1, x1) - at(z1, xi)) * sx;
        a + (b - a) * sz
    }

    /// `Noise.fbm`.
    #[inline]
    pub fn fbm(&self, mut x: f64, mut z: f64, octaves: u32, lac: f64, gain: f64) -> f64 {
        let (mut s, mut amp, mut norm) = (0.0f64, 1.0f64, 0.0f64);
        for o in 0..octaves {
            let o = o as f64;
            s += amp * self.value(x + o * 31.7, z - o * 17.3);
            norm += amp;
            x *= lac;
            z *= lac;
            amp *= gain;
        }
        s / norm
    }
}
