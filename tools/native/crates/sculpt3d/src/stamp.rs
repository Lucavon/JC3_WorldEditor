//! S3D-X: stamp a triangle mesh into the volume (the Blender import "into the terrain", `docs/sculpt3d.md` "Mesh stamp").
//!
//! The mesh (model space, any triangle soup that is closed) goes through a 4x4 matrix into world space and becomes a signed distance
//! on the lattice around it: the unsigned distance to the nearest triangle (exact, within `band` metres) and the sign from the parity of
//! the surface crossings along the lattice line in +x (an open mesh gives patchy signs: `Stats::open_edges` says how many edges are not
//! shared by exactly two triangles). `Add` unions it with the field (min), `Sub` carves it out (max of the field and -sdf). Deeper than
//! `band` inside the value is `-band`; farther than `band` outside nothing changes.
//!
//! One stamp is ONE op-log line (`stamp_json`): the mesh is inside the record (f32 vertices and u32 indices, base64), so a replay, the
//! game's `s3d load` and the builder need nothing else. It goes on the undo stack like a stroke. Every brick is computed from the field as
//! it was before the stamp and independently of the others, so the thread count changes nothing and a replay is bit-identical.

use crate::brush::{Brush, Tool};
use crate::ground::{dequant, quant};
use crate::hash::FxMap;
use crate::volume::{Brick, Volume};
use crate::{B, B3, V3};
use jc3_core::KernelError;
use rayon::prelude::*;
use serde_json::{json, Value};

pub const MAX_TRIS: usize = 2_000_000;
pub const MAX_BRICKS: usize = 1 << 20;
const MAX_LINES: usize = 1 << 23;

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Op {
    Add,
    Sub,
}

#[derive(Clone, Debug)]
pub struct Stamp {
    pub op: Op,
    /// Model-space vertices (f32 as they are stored in the record).
    pub verts: Vec<[f32; 3]>,
    pub tris: Vec<[u32; 3]>,
    /// Row-major 4x4: world = M · (x, y, z, 1).
    pub m: [f64; 16],
    /// How far (m) the distance is computed from the surface; 0 = 4 voxels (at least 2 m).
    pub band: f64,
}

#[derive(Clone, Debug, Default)]
pub struct Stats {
    pub bricks: usize,
    pub tris: usize,
    /// Edges not shared by exactly two triangles (0 = closed).
    pub open_edges: usize,
    pub box_lo: V3,
    pub box_hi: V3,
}

fn bad(m: impl Into<String>) -> KernelError {
    KernelError::BadInput(m.into())
}

// ---- base64 (standard alphabet, padded): a few lines instead of a dependency ----
const B64: &[u8; 64] = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";

pub fn b64_encode(d: &[u8]) -> String {
    let mut o = String::with_capacity(d.len().div_ceil(3) * 4);
    for c in d.chunks(3) {
        let n = (c[0] as u32) << 16 | (*c.get(1).unwrap_or(&0) as u32) << 8 | *c.get(2).unwrap_or(&0) as u32;
        o.push(B64[(n >> 18) as usize & 63] as char);
        o.push(B64[(n >> 12) as usize & 63] as char);
        o.push(if c.len() > 1 { B64[(n >> 6) as usize & 63] as char } else { '=' });
        o.push(if c.len() > 2 { B64[n as usize & 63] as char } else { '=' });
    }
    o
}

pub fn b64_decode(s: &str) -> Result<Vec<u8>, KernelError> {
    let mut o = Vec::with_capacity(s.len() / 4 * 3);
    let (mut acc, mut bits) = (0u32, 0);
    for ch in s.bytes() {
        let v = match ch {
            b'A'..=b'Z' => ch - b'A',
            b'a'..=b'z' => ch - b'a' + 26,
            b'0'..=b'9' => ch - b'0' + 52,
            b'+' => 62,
            b'/' => 63,
            b'=' | b'\n' | b'\r' | b' ' => continue,
            _ => return Err(bad("stamp: bad base64")),
        };
        acc = acc << 6 | v as u32;
        bits += 6;
        if bits >= 8 {
            bits -= 8;
            o.push((acc >> bits) as u8);
            acc &= (1 << bits) - 1;
        }
    }
    Ok(o)
}

// ---- the op-log line ----

/// The record: {"v":1,"vs":..,"tool":"stamp","op":"add"|"sub","m":[16],"nv":N,"nt":M,"verts":b64,"idx":b64,"band":..}.
pub fn stamp_json(vs: f64, s: &Stamp) -> String {
    let mut vb = Vec::with_capacity(s.verts.len() * 12);
    for v in &s.verts {
        for c in v {
            vb.extend_from_slice(&c.to_le_bytes());
        }
    }
    let mut ib = Vec::with_capacity(s.tris.len() * 12);
    for t in &s.tris {
        for i in t {
            ib.extend_from_slice(&i.to_le_bytes());
        }
    }
    let o = json!({
        "v": crate::io::STROKE_VERSION,
        "vs": vs,
        "tool": "stamp",
        "op": if s.op == Op::Add { "add" } else { "sub" },
        "m": s.m,
        "nv": s.verts.len(),
        "nt": s.tris.len(),
        "verts": b64_encode(&vb),
        "idx": b64_encode(&ib),
        "band": s.band,
    });
    serde_json::to_string(&o).unwrap()
}

/// (voxel size the record was made at, the stamp). Errors for anything that is not a well-formed stamp record.
pub fn parse_stamp(line: &str) -> Result<(f64, Stamp), KernelError> {
    let v: Value = serde_json::from_str(line).map_err(|e| bad(format!("stamp json: {e}")))?;
    let o = v.as_object().ok_or_else(|| bad("stamp: not an object"))?;
    if o.get("tool").and_then(|x| x.as_str()) != Some("stamp") {
        return Err(bad("stamp: tool is not stamp"));
    }
    let ver = o.get("v").and_then(|x| x.as_i64()).unwrap_or(1);
    if ver > crate::io::STROKE_VERSION {
        return Err(KernelError::Refused(format!("stamp version {ver} is newer than this kernel")));
    }
    let op = match o.get("op").and_then(|x| x.as_str()).unwrap_or("add") {
        "add" => Op::Add,
        "sub" => Op::Sub,
        s => return Err(bad(format!("stamp: unknown op {s:?}"))),
    };
    let mut m = [0.0; 16];
    let ma = o.get("m").and_then(|x| x.as_array()).filter(|a| a.len() == 16).ok_or_else(|| bad("stamp: m is 16 numbers"))?;
    for (i, x) in ma.iter().enumerate() {
        m[i] = x.as_f64().ok_or_else(|| bad("stamp: m"))?;
    }
    let vb = b64_decode(o.get("verts").and_then(|x| x.as_str()).ok_or_else(|| bad("stamp: no verts"))?)?;
    let ib = b64_decode(o.get("idx").and_then(|x| x.as_str()).ok_or_else(|| bad("stamp: no idx"))?)?;
    if vb.len() % 12 != 0 || ib.len() % 12 != 0 {
        return Err(bad("stamp: verts / idx are 12 bytes per vertex / triangle"));
    }
    let f = |b: &[u8]| f32::from_le_bytes([b[0], b[1], b[2], b[3]]);
    let verts: Vec<[f32; 3]> = vb.chunks_exact(12).map(|c| [f(&c[0..4]), f(&c[4..8]), f(&c[8..12])]).collect();
    let u = |b: &[u8]| u32::from_le_bytes([b[0], b[1], b[2], b[3]]);
    let tris: Vec<[u32; 3]> = ib.chunks_exact(12).map(|c| [u(&c[0..4]), u(&c[4..8]), u(&c[8..12])]).collect();
    let band = o.get("band").and_then(|x| x.as_f64()).unwrap_or(0.0);
    let vs = o.get("vs").and_then(|x| x.as_f64()).unwrap_or(0.0);
    Ok((vs, Stamp { op, verts, tris, m, band }))
}

/// The hook of `io::apply_stroke`: Some(result) when `line` is a stamp record, None for an ordinary stroke.
pub fn try_apply(vol: &mut Volume, line: &str) -> Option<Result<usize, KernelError>> {
    if !line.contains("\"stamp\"") {
        return None;
    }
    let (vs, st) = match parse_stamp(line) {
        Ok(x) => x,
        Err(e) => return Some(Err(e)),
    };
    if vs != 0.0 && vs != vol.vs {
        return Some(Err(KernelError::Refused(format!("stamp made at voxel size {vs}, this volume has {}", vol.vs))));
    }
    Some(apply(vol, &st).map(|s| s.bricks))
}

// ---- geometry ----
#[inline]
fn sub3(a: V3, b: V3) -> V3 {
    [a[0] - b[0], a[1] - b[1], a[2] - b[2]]
}
#[inline]
fn dot3(a: V3, b: V3) -> f64 {
    a[0] * b[0] + a[1] * b[1] + a[2] * b[2]
}

/// Squared distance from p to triangle (a, b, c) (Ericson, Real-Time Collision Detection 5.1.5).
fn dist2_point_tri(p: V3, a: V3, b: V3, c: V3) -> f64 {
    let (ab, ac, ap) = (sub3(b, a), sub3(c, a), sub3(p, a));
    let (d1, d2) = (dot3(ab, ap), dot3(ac, ap));
    let at = |q: V3| {
        let d = sub3(p, q);
        dot3(d, d)
    };
    if d1 <= 0.0 && d2 <= 0.0 {
        return at(a);
    }
    let bp = sub3(p, b);
    let (d3, d4) = (dot3(ab, bp), dot3(ac, bp));
    if d3 >= 0.0 && d4 <= d3 {
        return at(b);
    }
    let vc = d1 * d4 - d3 * d2;
    if vc <= 0.0 && d1 >= 0.0 && d3 <= 0.0 {
        let t = d1 / (d1 - d3);
        return at([a[0] + ab[0] * t, a[1] + ab[1] * t, a[2] + ab[2] * t]);
    }
    let cp = sub3(p, c);
    let (d5, d6) = (dot3(ab, cp), dot3(ac, cp));
    if d6 >= 0.0 && d5 <= d6 {
        return at(c);
    }
    let vb = d5 * d2 - d1 * d6;
    if vb <= 0.0 && d2 >= 0.0 && d6 <= 0.0 {
        let t = d2 / (d2 - d6);
        return at([a[0] + ac[0] * t, a[1] + ac[1] * t, a[2] + ac[2] * t]);
    }
    let va = d3 * d6 - d5 * d4;
    if va <= 0.0 && (d4 - d3) >= 0.0 && (d5 - d6) >= 0.0 {
        let t = (d4 - d3) / ((d4 - d3) + (d5 - d6));
        return at([b[0] + (c[0] - b[0]) * t, b[1] + (c[1] - b[1]) * t, b[2] + (c[2] - b[2]) * t]);
    }
    let den = 1.0 / (va + vb + vc);
    let (v, w) = (vb * den, vc * den);
    at([a[0] + ab[0] * v + ac[0] * w, a[1] + ab[1] * v + ac[1] * w, a[2] + ab[2] * v + ac[2] * w])
}

fn open_edges(tris: &[[u32; 3]]) -> usize {
    let mut e: FxMap<(u32, u32), u32> = FxMap::default();
    for t in tris {
        for k in 0..3 {
            let (a, b) = (t[k], t[(k + 1) % 3]);
            *e.entry((a.min(b), a.max(b))).or_insert(0) += 1;
        }
    }
    e.values().filter(|&&c| c != 2).count()
}

/// Stamps the mesh into `vol` as one undoable stroke. Returns what it did; refuses an unusable mesh.
pub fn apply(vol: &mut Volume, st: &Stamp) -> Result<Stats, KernelError> {
    if st.tris.is_empty() || st.verts.is_empty() {
        return Err(bad("stamp: the mesh has no triangles"));
    }
    if st.tris.len() > MAX_TRIS {
        return Err(KernelError::Refused(format!("stamp: {} triangles, at most {MAX_TRIS}", st.tris.len())));
    }
    let nv = st.verts.len() as u32;
    if st.tris.iter().any(|t| t.iter().any(|&i| i >= nv)) {
        return Err(bad("stamp: an index points past the vertices"));
    }
    if !st.m.iter().all(|x| x.is_finite()) {
        return Err(bad("stamp: the matrix is not finite"));
    }
    let vs = vol.vs;
    // world space
    let w: Vec<V3> = st
        .verts
        .iter()
        .map(|v| {
            let p = [v[0] as f64, v[1] as f64, v[2] as f64];
            let r = |i: usize| st.m[i * 4] * p[0] + st.m[i * 4 + 1] * p[1] + st.m[i * 4 + 2] * p[2] + st.m[i * 4 + 3];
            [r(0), r(1), r(2)]
        })
        .collect();
    if !w.iter().all(|p| p.iter().all(|x| x.is_finite())) {
        return Err(bad("stamp: a vertex is not finite"));
    }
    let band = if st.band > 0.0 { st.band } else { (4.0 * vs).max(2.0) };
    let mut lo = [f64::MAX; 3];
    let mut hi = [f64::MIN; 3];
    for p in &w {
        for k in 0..3 {
            lo[k] = lo[k].min(p[k]);
            hi[k] = hi[k].max(p[k]);
        }
    }
    let ri = |x: f64, up: bool| if up { (x / vs).ceil() as i32 } else { (x / vs).floor() as i32 };
    let (i0, j0, k0) = (ri(lo[0] - band, false), ri(lo[1] - band, false), ri(lo[2] - band, false));
    let (i1, j1, k1) = (ri(hi[0] + band, true), ri(hi[1] + band, true), ri(hi[2] + band, true));
    let (nj, nk) = ((j1 - j0 + 1) as usize, (k1 - k0 + 1) as usize);
    if nj * nk > MAX_LINES {
        return Err(KernelError::Refused("stamp: the mesh is too big for the lattice (more than 8M lines)".into()));
    }
    let (b0, b1) = ([i0.div_euclid(B), j0.div_euclid(B), k0.div_euclid(B)], [i1.div_euclid(B), j1.div_euclid(B), k1.div_euclid(B)]);
    let nbricks = ((b1[0] - b0[0] + 1) as usize) * ((b1[1] - b0[1] + 1) as usize) * ((b1[2] - b0[2] + 1) as usize);
    if nbricks > MAX_BRICKS {
        return Err(KernelError::Refused(format!("stamp: {nbricks} bricks, at most {MAX_BRICKS}")));
    }

    // sign: crossings of every lattice line (j, k) along +x with the surface, sorted
    let ey = vs * 1.2345e-4; // the lines are shifted a hair so none runs through an edge or a vertex
    let ez = vs * 2.3456e-4;
    let mut cross: Vec<Vec<f64>> = vec![Vec::new(); nj * nk];
    for t in &st.tris {
        let (a, b, c) = (w[t[0] as usize], w[t[1] as usize], w[t[2] as usize]);
        let n = [
            (b[1] - a[1]) * (c[2] - a[2]) - (b[2] - a[2]) * (c[1] - a[1]),
            (b[2] - a[2]) * (c[0] - a[0]) - (b[0] - a[0]) * (c[2] - a[2]),
            (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0]),
        ];
        if n[0].abs() < 1e-14 {
            continue; // edge-on to the lines
        }
        let (ymin, ymax) = (a[1].min(b[1]).min(c[1]), a[1].max(b[1]).max(c[1]));
        let (zmin, zmax) = (a[2].min(b[2]).min(c[2]), a[2].max(b[2]).max(c[2]));
        let (ja, jb) = (((ymin - ey) / vs).ceil() as i32, ((ymax - ey) / vs).floor() as i32);
        let (ka, kb) = (((zmin - ez) / vs).ceil() as i32, ((zmax - ez) / vs).floor() as i32);
        let d = dot3(n, a);
        let area2 = n[0]; // twice the signed area of the (y, z) projection
        for j in ja.max(j0)..=jb.min(j1) {
            let y = j as f64 * vs + ey;
            for k in ka.max(k0)..=kb.min(k1) {
                let z = k as f64 * vs + ez;
                // barycentric in the (y, z) plane
                let w0 = ((b[1] - y) * (c[2] - z) - (b[2] - z) * (c[1] - y)) / area2;
                let w1 = ((c[1] - y) * (a[2] - z) - (c[2] - z) * (a[1] - y)) / area2;
                let w2 = 1.0 - w0 - w1;
                if w0 >= 0.0 && w1 >= 0.0 && w2 >= 0.0 {
                    let x = (d - n[1] * y - n[2] * z) / n[0];
                    cross[(j - j0) as usize * nk + (k - k0) as usize].push(x);
                }
            }
        }
    }
    cross.par_iter_mut().for_each(|c| c.sort_by(|a, b| a.partial_cmp(b).unwrap()));

    // triangles per brick (a brick's reach = its box grown by the band)
    let mut bins: FxMap<[i32; 3], Vec<u32>> = FxMap::default();
    for (ti, t) in st.tris.iter().enumerate() {
        let (a, b, c) = (w[t[0] as usize], w[t[1] as usize], w[t[2] as usize]);
        let mut tl = [0i32; 3];
        let mut th = [0i32; 3];
        for k in 0..3 {
            let (mn, mx) = (a[k].min(b[k]).min(c[k]) - band, a[k].max(b[k]).max(c[k]) + band);
            tl[k] = ((mn / vs).floor() as i32).div_euclid(B).max(b0[k]);
            th[k] = ((mx / vs).ceil() as i32).div_euclid(B).min(b1[k]);
        }
        for x in tl[0]..=th[0] {
            for y in tl[1]..=th[1] {
                for z in tl[2]..=th[2] {
                    bins.entry([x, y, z]).or_default().push(ti as u32);
                }
            }
        }
    }
    let mut keys: Vec<[i32; 3]> = Vec::with_capacity(nbricks);
    for x in b0[0]..=b1[0] {
        for y in b0[1]..=b1[1] {
            for z in b0[2]..=b1[2] {
                keys.push([x, y, z]);
            }
        }
    }
    let band2 = band * band;
    let results: Vec<([i32; 3], Option<Vec<i16>>)> = keys
        .par_iter()
        .map(|&key| {
            let near = bins.get(&key);
            let mut out = vec![0i16; B3];
            let mut changed = false;
            for lk in 0..B {
                for lj in 0..B {
                    for li in 0..B {
                        let (i, j, k) = (key[0] * B + li, key[1] * B + lj, key[2] * B + lk);
                        let idx = (li + B * lj + B * B * lk) as usize;
                        let old = vol.sample_q(i, j, k);
                        out[idx] = old;
                        if i < i0 || i > i1 || j < j0 || j > j1 || k < k0 || k > k1 {
                            continue;
                        }
                        let p = [i as f64 * vs, j as f64 * vs, k as f64 * vs];
                        let mut d2 = f64::MAX;
                        if let Some(l) = near {
                            for &ti in l {
                                let t = st.tris[ti as usize];
                                d2 = d2.min(dist2_point_tri(p, w[t[0] as usize], w[t[1] as usize], w[t[2] as usize]));
                            }
                        }
                        let line = &cross[(j - j0) as usize * nk + (k - k0) as usize];
                        let inside = line.partition_point(|&x| x < p[0]) % 2 == 1;
                        let sdf = if d2 <= band2 {
                            let d = d2.sqrt();
                            if inside {
                                -d
                            } else {
                                d
                            }
                        } else if inside {
                            -band
                        } else {
                            continue;
                        };
                        let o = dequant(old, vs);
                        let nvl = match st.op {
                            Op::Add => o.min(sdf),
                            Op::Sub => o.max(-sdf),
                        };
                        let q = quant(nvl, vs);
                        if q != old {
                            out[idx] = q;
                            changed = true;
                        }
                    }
                }
            }
            (key, if changed { Some(out) } else { None })
        })
        .collect();

    let brush = Brush { tool: Tool::Fill, radius: 1.0, ..Default::default() };
    vol.begin_stroke(brush);
    let mut n = 0;
    for (key, vals) in results {
        if let Some(v) = vals {
            vol.put(key, Some(Brick::from_values(&v)));
            n += 1;
        }
    }
    vol.end_stroke();
    Ok(Stats { bricks: n, tris: st.tris.len(), open_edges: open_edges(&st.tris), box_lo: lo, box_hi: hi })
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::ground::Ground;

    /// A closed axis-aligned box (12 triangles, outward) with corners lo / hi.
    pub fn box_mesh(lo: [f32; 3], hi: [f32; 3]) -> (Vec<[f32; 3]>, Vec<[u32; 3]>) {
        let mut v = Vec::new();
        for z in [lo[2], hi[2]] {
            for y in [lo[1], hi[1]] {
                for x in [lo[0], hi[0]] {
                    v.push([x, y, z]);
                }
            }
        }
        // vertex index = x + 2 y + 4 z
        let q = [[0, 2, 3, 1], [4, 5, 7, 6], [0, 1, 5, 4], [2, 6, 7, 3], [0, 4, 6, 2], [1, 3, 7, 5]];
        let mut t = Vec::new();
        for f in q {
            t.push([f[0], f[1], f[2]]);
            t.push([f[0], f[2], f[3]]);
        }
        // fix orientation by the volume sign (the table above is not guaranteed outward): flip when the signed volume is negative
        let vol: f64 = t
            .iter()
            .map(|tr: &[u32; 3]| {
                let (a, b, c) = (v[tr[0] as usize], v[tr[1] as usize], v[tr[2] as usize]);
                let (a, b, c) = ([a[0] as f64, a[1] as f64, a[2] as f64], [b[0] as f64, b[1] as f64, b[2] as f64], [c[0] as f64, c[1] as f64, c[2] as f64]);
                dot3(a, [b[1] * c[2] - b[2] * c[1], b[2] * c[0] - b[0] * c[2], b[0] * c[1] - b[1] * c[0]])
            })
            .sum();
        if vol < 0.0 {
            for tr in &mut t {
                tr.swap(1, 2);
            }
        }
        (v, t)
    }

    fn ident() -> [f64; 16] {
        [1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0]
    }

    fn vol() -> Volume {
        Volume::new(0.5, Ground::Flat(0.0)).unwrap()
    }

    fn stamp(op: Op, lo: [f32; 3], hi: [f32; 3]) -> Stamp {
        let (verts, tris) = box_mesh(lo, hi);
        Stamp { op, verts, tris, m: ident(), band: 0.0 }
    }

    #[test]
    fn base64_round_trip() {
        for n in 0..40usize {
            let d: Vec<u8> = (0..n).map(|i| (i * 37 + 5) as u8).collect();
            assert_eq!(b64_decode(&b64_encode(&d)).unwrap(), d);
        }
    }

    #[test]
    fn add_box_makes_rock_above_flat_ground() {
        let mut v = vol();
        let s = stamp(Op::Add, [8.0, 3.0, 8.0], [12.0, 7.0, 12.0]); // a floating 4 m cube above the ground
        let st = apply(&mut v, &s).unwrap();
        assert!(st.bricks > 0 && st.open_edges == 0, "{st:?}");
        assert!(v.field([10.0, 5.0, 10.0]) < -1.5, "inside is rock: {}", v.field([10.0, 5.0, 10.0]));
        assert!(v.field([10.0, 9.0, 10.0]) > 1.5, "above is air: {}", v.field([10.0, 9.0, 10.0]));
        assert!(v.field([12.0, 5.0, 10.0]).abs() < 0.1, "the face is the surface: {}", v.field([12.0, 5.0, 10.0]));
        assert!(v.field([13.0, 5.0, 10.0]) > 0.5 && v.field([13.0, 5.0, 10.0]) < 1.5, "1 m outside the face");
        assert!(v.field([10.0, 1.5, 10.0]) > 0.0, "the air under the cube is not rock (above the ground at 0, below the cube at 3): {}", v.field([10.0, 1.5, 10.0]));
        // far away nothing changed
        assert!(v.field([30.0, 5.0, 30.0]) > 4.0);
    }

    #[test]
    fn sub_carves_a_hole_and_undo_restores() {
        let mut v = vol();
        let before = v.field([10.0, -1.0, 10.0]);
        assert!(before < 0.0);
        let s = stamp(Op::Sub, [8.0, -3.0, 8.0], [12.0, 1.0, 12.0]); // a pit under the flat ground
        apply(&mut v, &s).unwrap();
        assert!(v.field([10.0, -1.0, 10.0]) > 0.5, "the pit is air: {}", v.field([10.0, -1.0, 10.0]));
        assert!(v.undo());
        assert!((v.field([10.0, -1.0, 10.0]) - before).abs() < 1e-9, "undo gives the ground back");
    }

    #[test]
    fn line_round_trip_replays_identically_and_threads_do_not_matter() {
        let s = stamp(Op::Add, [8.0, 3.0, 8.0], [12.0, 7.0, 12.0]);
        let line = stamp_json(0.5, &s);
        let mut a = vol();
        a.set_threads(1);
        assert_eq!(crate::io::apply_stroke(&mut a, &line).unwrap() > 0, true);
        let mut b = vol();
        b.set_threads(8);
        apply(&mut b, &s).unwrap();
        for p in [[10.0, 5.0, 10.0], [12.1, 5.0, 9.7], [8.0, 3.0, 8.0], [10.0, 7.4, 10.0]] {
            assert_eq!(a.field(p).to_bits(), b.field(p).to_bits(), "{p:?}");
        }
        let (vs, back) = parse_stamp(&line).unwrap();
        assert_eq!((vs, back.verts.len(), back.tris.len(), back.op), (0.5, 8, 12, Op::Add));
        let mut c = vol();
        assert!(crate::io::apply_stroke(&mut c, &line.replace("\"vs\":0.5", "\"vs\":1.0")).is_err(), "another voxel size is refused");
    }

    /// A record written by the editor's importer (tools/editor/import_mesh.py terrain-record): S3DX_STAMP_LINE = its file. Skipped without it.
    #[test]
    fn python_written_record_applies() {
        let Ok(p) = std::env::var("S3DX_STAMP_LINE") else { return };
        let line = std::fs::read_to_string(p).unwrap();
        let (vs, s) = parse_stamp(line.trim()).unwrap();
        assert_eq!(vs, 0.5);
        let mut v = vol();
        assert!(crate::io::apply_stroke(&mut v, line.trim()).unwrap() > 0);
        // the model's origin is (20, 6, 20) and its pivot sits on the bottom, so the point 1 m above it is inside the rock
        assert!(v.field([20.0, 7.5, 20.0]) < 0.0, "inside the stamped rock: {} ({} tris)", v.field([20.0, 7.5, 20.0]), s.tris.len());
        assert!(v.field([20.0, 30.0, 20.0]) > 5.0);
    }

    #[test]
    fn matrix_moves_and_open_mesh_is_reported() {
        let mut s = stamp(Op::Add, [-2.0, -2.0, -2.0], [2.0, 2.0, 2.0]);
        s.m[3] = 20.0;
        s.m[7] = 6.0;
        s.m[11] = 20.0; // translate to (20, 6, 20)
        let mut v = vol();
        apply(&mut v, &s).unwrap();
        assert!(v.field([20.0, 6.0, 20.0]) < -1.0 && v.field([0.0, 6.0, 0.0]) > 1.0);
        let open = Stamp { op: Op::Add, verts: vec![[0.0, 1.0, 0.0], [4.0, 1.0, 0.0], [0.0, 1.0, 4.0]], tris: vec![[0, 1, 2]], m: ident(), band: 0.0 };
        let st = apply(&mut vol(), &open).unwrap();
        assert_eq!(st.open_edges, 3, "a lone triangle has three open edges");
        assert!(apply(&mut vol(), &Stamp { tris: vec![[0, 1, 9]], ..open.clone() }).is_err(), "an index past the vertices is refused");
        assert!(apply(&mut vol(), &Stamp { verts: vec![], tris: vec![], ..open }).is_err());
    }
}
