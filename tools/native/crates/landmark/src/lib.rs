//! `tools/re/landmark.py` `source_lookup` with its `_closest`: for every sample point of a landmark's atlas, the source triangle that minimises
//! distance + w_normal x (1 - cos of the normal angle) + w_bit x (other visibility bit) within a radius, on a uniform grid, one pass per radius for
//! what the passes before left. The order of the operations is the contract (tools/native/PORTING.md): numpy's elementwise rules from
//! `jc3_core::npmath`, `a.sum(-1)` of three as `np_sum`, `np.cross` as written there, no `mul_add`, and `argmin`'s first minimum (a NaN wins).
//!
//! Points are independent of each other, so the split over threads never changes a byte. The candidate triangles of a cell are kept in the order
//! Python's stable sort gives them (ascending triangle index; Python's duplicates of one triangle, from colliding cell keys, are adjacent and
//! cost the same, so dropping them keeps argmin's answer).

use jc3_core::npmath::{clip_np, max_np, min_np, np_sum, trunc_i64};
use rayon::prelude::*;
use rayon::ThreadPool;
use std::collections::HashMap;
use std::sync::{Arc, Mutex, OnceLock};

type V3 = [f64; 3];

#[inline(always)]
fn sub(a: &V3, b: &V3) -> V3 {
    [a[0] - b[0], a[1] - b[1], a[2] - b[2]]
}

/// `(a * b).sum(-1)` for one row of three.
#[inline(always)]
fn dot(a: &V3, b: &V3) -> f64 {
    np_sum(&[a[0] * b[0], a[1] * b[1], a[2] * b[2]])
}

/// `np.cross(a, b)`.
#[inline(always)]
fn cross(a: &V3, b: &V3) -> V3 {
    [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]]
}

/// `((p - q) ** 2).sum(-1)`.
#[inline(always)]
fn dist2(p: &V3, q: &V3) -> f64 {
    let d = sub(p, q);
    np_sum(&[d[0] * d[0], d[1] * d[1], d[2] * d[2]])
}

/// One triangle's values that `_closest` computes from its corners alone.
struct Tri {
    a: V3,
    b: V3,
    c: V3,
    ab: V3,
    ac: V3,
    nrm: V3,
    nn: f64,
    d00: f64,
    d01: f64,
    d11: f64,
    den: f64,
    e: [(V3, V3, f64); 3], // (start, edge, max(|edge|^2, 1e-18)) for (a, b), (b, c), (c, a)
}

impl Tri {
    fn new(a: V3, b: V3, c: V3) -> Tri {
        let (ab, ac) = (sub(&b, &a), sub(&c, &a));
        let nrm = cross(&ab, &ac);
        let nn = max_np(dot(&nrm, &nrm), 1e-18);
        let (d00, d01, d11) = (dot(&ab, &ab), dot(&ab, &ac), dot(&ac, &ac));
        let den = d00 * d11 - d01 * d01;
        let den = if den.abs() > 1e-18 { den } else { 1e-18 };
        let edge = |s0: &V3, s1: &V3| {
            let e = sub(s1, s0);
            (*s0, e, max_np(dot(&e, &e), 1e-18))
        };
        let e = [edge(&a, &b), edge(&b, &c), edge(&c, &a)];
        Tri { a, b, c, ab, ac, nrm, nn, d00, d01, d11, den, e }
    }

    /// `_closest(p, a, b, c)` for one point and this triangle: (closest point, distance).
    #[inline]
    fn closest(&self, p: &V3) -> (V3, f64) {
        let s = dot(&sub(p, &self.a), &self.nrm);
        let f = s / self.nn;
        let q = [p[0] - f * self.nrm[0], p[1] - f * self.nrm[1], p[2] - f * self.nrm[2]];
        let aq = sub(&q, &self.a);
        let (d20, d21) = (dot(&aq, &self.ab), dot(&aq, &self.ac));
        let v = (self.d11 * d20 - self.d01 * d21) / self.den;
        let w = (self.d00 * d21 - self.d01 * d20) / self.den;
        let inside = v >= 0.0 && w >= 0.0 && v + w <= 1.0;
        let (mut best, mut bd) = (q, if inside { dist2(p, &q) } else { f64::INFINITY });
        for (s0, e, ee) in &self.e {
            let tt = clip_np(dot(&sub(p, s0), e) / *ee, 0.0, 1.0);
            let qe = [s0[0] + tt * e[0], s0[1] + tt * e[1], s0[2] + tt * e[2]];
            let de = dist2(p, &qe);
            if de < bd {
                best = qe;
                bd = de;
            }
        }
        (best, bd.sqrt())
    }
}

/// Python's cell key: `(c0 + 2^20) << 42 | (c1 + 2^20) << 21 | (c2 + 2^20)` in int64 (wrapping, as numpy's).
#[inline(always)]
fn key(c: [i64; 3]) -> i64 {
    let o = 1i64 << 20;
    (c[0].wrapping_add(o).wrapping_shl(42)) | (c[1].wrapping_add(o).wrapping_shl(21)) | c[2].wrapping_add(o)
}

/// `np.floor(x / h).astype(np.int64)` per axis.
#[inline(always)]
fn cell(x: &V3, h: f64) -> [i64; 3] {
    [trunc_i64((x[0] / h).floor()), trunc_i64((x[1] / h).floor()), trunc_i64((x[2] / h).floor())]
}

/// Inputs of one lookup (C-order float64 rows of three; `t` is `src["T"]`, (m, 3, 3)).
pub struct Lookup<'a> {
    pub p: &'a [f64],
    pub n: &'a [f64],
    pub b: &'a [i64],
    pub t: &'a [f64],
    pub tn: &'a [f64],
    pub bits: &'a [i64],
    pub radius: &'a [f64],
    pub w_normal: f64,
    pub w_bit: f64,
}

fn v3(a: &[f64], i: usize) -> V3 {
    [a[3 * i], a[3 * i + 1], a[3 * i + 2]]
}

fn pool(jobs: usize) -> Arc<ThreadPool> {
    static POOLS: OnceLock<Mutex<HashMap<usize, Arc<ThreadPool>>>> = OnceLock::new();
    let mut m = POOLS.get_or_init(|| Mutex::new(HashMap::new())).lock().unwrap();
    m.entry(jobs).or_insert_with(|| Arc::new(rayon::ThreadPoolBuilder::new().num_threads(jobs).build().expect("thread pool"))).clone()
}

/// `source_lookup`: fills `out` (triangle index or -1) and `q` (closest point, (n, 3); rows of points with no triangle stay as given: zeros in Python).
pub fn source_lookup(l: &Lookup, out: &mut [i64], q: &mut [f64], jobs: usize) -> Result<(), String> {
    let np = l.b.len();
    let mt = l.bits.len();
    if l.p.len() != 3 * np || l.n.len() != 3 * np || out.len() != np || q.len() != 3 * np {
        return Err("point arrays of different lengths".into());
    }
    if l.t.len() != 9 * mt || l.tn.len() != 3 * mt {
        return Err("triangle arrays of different lengths".into());
    }
    let tris: Vec<Tri> = (0..mt).map(|i| Tri::new(v3(l.t, 3 * i), v3(l.t, 3 * i + 1), v3(l.t, 3 * i + 2))).collect();
    out.iter_mut().for_each(|o| *o = -1);
    let mut todo: Vec<usize> = (0..np).collect();
    for &r in l.radius {
        if todo.is_empty() {
            break;
        }
        let h = 2.0 * r;
        // the grid: cell key -> triangles whose box (corners -/+ r) covers it, ascending
        let mut grid: HashMap<i64, Vec<u32>> = HashMap::new();
        for (ti, tr) in tris.iter().enumerate() {
            let (mut lo, mut hi) = ([0i64; 3], [0i64; 3]);
            for k in 0..3 {
                let mn = min_np(min_np(tr.a[k], tr.b[k]), tr.c[k]); // T.min(1) / T.max(1): only the value matters (-0 and +0 give one cell)
                let mx = max_np(max_np(tr.a[k], tr.b[k]), tr.c[k]);
                lo[k] = trunc_i64(((mn - r) / h).floor());
                hi[k] = trunc_i64(((mx + r) / h).floor());
            }
            for cz in lo[2]..=hi[2] {
                for cy in lo[1]..=hi[1] {
                    for cx in lo[0]..=hi[0] {
                        let v = grid.entry(key([cx, cy, cz])).or_default();
                        if v.last() != Some(&(ti as u32)) {
                            v.push(ti as u32);
                        }
                    }
                }
            }
        }
        let found: Vec<(usize, i64, V3)> = {
            let one = |&pi: &usize| -> Option<(usize, i64, V3)> {
                let p = v3(l.p, pi);
                let ts = grid.get(&key(cell(&p, h)))?;
                let nv = v3(l.n, pi);
                let (mut bi, mut bc, mut bq) = (usize::MAX, f64::NAN, [0.0; 3]);
                for (j, &t) in ts.iter().enumerate() {
                    let t = t as usize;
                    let (qq, d) = tris[t].closest(&p);
                    let cos = dot(&nv, &v3(l.tn, t));
                    let bit = if l.b[pi] != l.bits[t] { 1.0 } else { 0.0 };
                    let mut cost = d + l.w_normal * (1.0 - cos) + l.w_bit * bit;
                    if d > r {
                        cost = f64::INFINITY;
                    }
                    // np.argmin: the first minimum; a NaN is the minimum (the first one)
                    #[allow(clippy::eq_op)]
                    let take = if j == 0 { true } else if bc != bc { false } else { cost != cost || cost < bc };
                    if take {
                        bi = t;
                        bc = cost;
                        bq = qq;
                    }
                }
                if bi != usize::MAX && bc.is_finite() {
                    Some((pi, bi as i64, bq))
                } else {
                    None
                }
            };
            if jobs <= 1 {
                todo.iter().filter_map(one).collect()
            } else {
                pool(jobs).install(|| todo.par_iter().with_min_len(256).filter_map(one).collect())
            }
        };
        for (pi, t, qq) in found {
            out[pi] = t;
            q[3 * pi..3 * pi + 3].copy_from_slice(&qq);
        }
        todo.retain(|&pi| out[pi] < 0);
    }
    Ok(())
}
