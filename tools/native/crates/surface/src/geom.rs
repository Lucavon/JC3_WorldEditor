//! The canonical forms of PORTING.md for 3-vectors: written out, left to right, one IEEE operation at a time (`tg.dot3`, `tg.norm3`, `tg.plane_dots`,
//! `np.cross`). Never `mul_add`.

pub type V3 = [f64; 3];

/// `terrain_gen.dot3`: `a0*b0 + a1*b1 + a2*b2`.
#[inline(always)]
pub fn dot3(a: V3, b: V3) -> f64 {
    a[0] * b[0] + a[1] * b[1] + a[2] * b[2]
}

/// `terrain_gen.norm3`: `sqrt(dot3(a, a))`. Also `np.linalg.norm(x, axis=-1)` of 3 components (a plain `add.reduce` of the squares).
#[inline(always)]
pub fn norm3(a: V3) -> f64 {
    dot3(a, a).sqrt()
}

#[inline(always)]
pub fn sub(a: V3, b: V3) -> V3 {
    [a[0] - b[0], a[1] - b[1], a[2] - b[2]]
}

/// `np.cross(u, v)` of two 3-vectors, as measured: `u1*v2 - u2*v1, u2*v0 - u0*v2, u0*v1 - u1*v0`.
#[inline(always)]
pub fn cross(u: V3, v: V3) -> V3 {
    [u[1] * v[2] - u[2] * v[1], u[2] * v[0] - u[0] * v[2], u[0] * v[1] - u[1] * v[0]]
}

/// `terrain_gen.plane_dots` for one point: `P.x*n.x + P.y*n.y + P.z*n.z`.
#[inline(always)]
pub fn plane_dot(p: V3, n: V3) -> f64 {
    p[0] * n[0] + p[1] * n[1] + p[2] * n[2]
}
