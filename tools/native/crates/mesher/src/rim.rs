//! `_cut` and `rim_cuts` (terrain_mesh_adaptive.py): the four patch sides cut into segments of 16 / 8 / 4 / 2 lattice steps from the world heights alone, so every patch on a
//! border or corner cuts it the same way.

use crate::consts::{N_LAT, ROOT};
use crate::lattice::{dequant, quad_bad, yraw, Lat};

/// `{side: segment length [256]}`: for each lattice step along the side, the length of the segment it belongs to.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Rims {
    pub s: Vec<u16>,
    pub n: Vec<u16>,
    pub w: Vec<u16>,
    pub e: Vec<u16>,
}

impl Rims {
    /// The sides in the order of the Python dict: s, n, w, e.
    pub fn sides(&self) -> [(&'static str, &[u16]); 4] {
        [("s", &self.s), ("n", &self.n), ("w", &self.w), ("e", &self.e)]
    }
}

/// What `_cut` reads besides the line: the lattice heights `hx` and their quantised heights `yq`, the tolerance and `diagonal == "best"`.
pub struct CutCtx<'a> {
    pub hx: &'a Lat,
    pub yq: &'a Lat,
    pub tol: f64,
    pub best: bool,
}

/// `_cut(Hx, yq, axis, f, a, n, tol, diagonal, lim)`: the segments [(start, length)] of the lattice line (axis 0: row `f`, along X; 1: column `f`, along Z) from `a` to `a + n` in
/// `hx` indices. A segment is halved while either square quad on it (both sides of the line) needs a split, or `lim(start, length)`. The Python pops its todo list from the
/// end; so does this, and the order of the result is the same.
pub fn cut(cx: &CutCtx, axis: u8, f: usize, a: usize, n: usize, lim: &dyn Fn(usize, usize) -> bool) -> Vec<(usize, usize)> {
    let mut out = Vec::new();
    let mut todo = vec![(a, n)];
    while let Some((a, n)) = todo.pop() {
        // the two square quads (i, j) on the line, as `sq`
        let sq = if axis == 0 { [(a, f - n), (a, f)] } else { [(f - n, a), (f, a)] };
        if n > 2 && (lim(a, n) || sq.iter().any(|&(i, j)| quad_bad(cx.hx, cx.yq, i, j, n, cx.tol, cx.best))) {
            todo.push((a, n / 2));
            todo.push((a + n / 2, n / 2));
        } else {
            out.push((a, n));
        }
    }
    out
}

/// `rim_cuts(Hx, E, tol, diagonal)`: `hx` is the lattice heights with `e` = `ROOT` extra points round the patch.
pub fn rim_cuts(hx: &Lat, e: usize, tol: f64, best: bool) -> Rims {
    let mut yq = Lat { w: hx.w, v: Vec::with_capacity(hx.v.len()) };
    yq.v.extend(hx.v.iter().map(|&y| dequant(yraw(y))));
    let nn = e + N_LAT;
    let cx = CutCtx { hx, yq: &yq, tol, best };

    // shortest first segment of the 4 arms at the corner (ci, cj)
    let corner = |ci: usize, cj: usize| -> usize {
        let arms = [(0u8, cj, ci - ROOT, ci), (0, cj, ci, ci), (1, ci, cj - ROOT, cj), (1, ci, cj, cj)];
        let mut best_n = usize::MAX;
        for (axis, f, a0, at) in arms {
            for (a, n) in cut(&cx, axis, f, a0, ROOT, &|_, _| false) {
                if (at == a || at == a + n) && n < best_n {
                    best_n = n;
                }
            }
        }
        best_n
    };
    let mut m = std::collections::HashMap::new();
    for ci in [e, nn] {
        for cj in [e, nn] {
            m.insert((ci, cj), corner(ci, cj));
        }
    }
    let side = |axis: u8, f: usize| -> Vec<u16> {
        let (c0, c1) = if axis == 0 { ((e, f), (nn, f)) } else { ((f, e), (f, nn)) };
        let (m0, m1) = (m[&c0], m[&c1]);
        let lim = move |a: usize, n: usize| (a == e && n > m0) || (a + n == nn && n > m1);
        let mut seg = vec![0u16; N_LAT];
        let mut k = e;
        while k < nn {
            for (a, n) in cut(&cx, axis, f, k, ROOT, &lim) {
                for x in &mut seg[a - e..a - e + n] {
                    *x = n as u16;
                }
            }
            k += ROOT;
        }
        seg
    };
    Rims { s: side(0, e), n: side(0, nn), w: side(1, e), e: side(1, nn) }
}
