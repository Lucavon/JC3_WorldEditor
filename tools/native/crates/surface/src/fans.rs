//! Fan quads (terrain_mesh_adaptive.py "sliver fix part 2"): a quad with vertices of smaller neighbours strictly inside its edges is written as a centre fan.
//! `fan_polygons`, `_fan_tris`, `_fan_map`, `_fan_base`.

use crate::consts::{xz_pack, YQ};
use crate::geom::V3;
use jc3_core::{min_np, ControlMesh, ControlVertex};
use std::collections::{HashMap, HashSet};

pub use jc3_buffers::{FanKind, FanVertex};

/// `terrain_mesh.ControlMesh.pos` of a raw vertex.
#[inline]
pub fn vert_pos(v: &ControlVertex, lod: u32) -> V3 {
    let (off, rng, div) = xz_pack(lod);
    [v.xr as f64 * rng / div + off, v.yr as f64 * YQ - 128.0, v.zr as f64 * rng / div + off]
}

/// `ControlMesh.dirv`: the s8 direction over 127.
#[inline]
pub fn vert_dir(v: &ControlVertex) -> V3 {
    [v.dir[0] as f64 / 127.0, v.dir[1] as f64 / 127.0, v.dir[2] as f64 / 127.0]
}

/// A fan quad's centre vertex (corners `q` in engine order 00, 10, 01, 11): halfway between corners 00 and 11, the raw coordinates rounded up, the
/// direction rounded half to even. One definition for the writer's plan, the live converter (`jc3_patchmesh`) and the tests.
pub fn fan_centre(cm: &ControlMesh, q: &[u32; 4]) -> ControlVertex {
    let (v0, v3) = (&cm.verts[q[0] as usize], &cm.verts[q[3] as usize]);
    let mid = |a: i8, b: i8| ((a as i32 + b as i32) as f64 / 2.0).round_ties_even() as i8;
    ControlVertex {
        xr: (v0.xr + v3.xr + 1).div_euclid(2),
        yr: (v0.yr + v3.yr + 1).div_euclid(2),
        zr: (v0.zr + v3.zr + 1).div_euclid(2),
        dir: [mid(v0.dir[0], v3.dir[0]), mid(v0.dir[1], v3.dir[1]), mid(v0.dir[2], v3.dir[2])],
    }
}

/// `_fan_tris(poly)`: triangle `i` of an m-gon is (centre, P_i, P_i+1), as indices into [polygon vertices..., centre].
#[inline]
pub fn fan_tri(m: usize, i: usize) -> (usize, usize, usize) {
    (m, i, (i + 1) % m)
}

/// `fan_polygons(cm)` the way `jc3_buffers::plan_adaptive` takes it: one list per quad, empty for a quad that stays two triangles.
pub fn fan_polygon_lists(cm: &ControlMesh) -> Vec<Vec<FanVertex>> {
    fan_polygons(cm).into_iter().map(Option::unwrap_or_default).collect()
}

/// `fan_polygons(cm)`: for every quad with vertices strictly inside its edges, its perimeter in the order 00, 01, 11, 10 (the winding of the two-triangle
/// quad). `None` for a quad that stays two triangles: no T vertex, or T vertices off the lattice, or not axis-aligned. Vertices at the same raw (X, Z) count
/// once, the first one (a dict `setdefault` in Python).
/// LOD 10+: how far (raw X/Z steps) a T vertex may sit from a texel of the long edge and still be that texel (vertices re-quantised from LOD 9's
/// 4 m lattice: rounding of the corners and the vertex, at most 1.5 steps; texels are >= 85 steps apart).
pub const FAN_RAW_TOL: f64 = 1.5;

pub fn fan_polygons(cm: &ControlMesh) -> Vec<Option<Vec<FanVertex>>> {
    let mut byx: HashMap<i32, Vec<(i32, u32)>> = HashMap::new(); // x -> [(z, vertex)]
    let mut byz: HashMap<i32, Vec<(i32, u32)>> = HashMap::new(); // z -> [(x, vertex)]
    let mut seen: HashSet<(i32, i32)> = HashSet::new();
    for (i, v) in cm.verts.iter().enumerate() {
        if seen.insert((v.xr, v.zr)) {
            byx.entry(v.xr).or_default().push((v.zr, i as u32));
            byz.entry(v.zr).or_default().push((v.xr, i as u32));
        }
    }
    let lod9 = cm.lod == 9;
    let empty: Vec<(i32, u32)> = Vec::new();
    let mut out = vec![None; cm.quads.len()];
    for (k, q) in cm.quads.iter().enumerate() {
        if cm.off_ground(k) {
            continue; // only height-field quads
        }
        let tl = q.tile as i32;
        let c: Vec<&ControlVertex> = q.v.iter().map(|&i| &cm.verts[i as usize]).collect();
        // [(vertex, texel j)] of the vertices strictly inside the edge from corner a to corner b, nearest to a first; None = unusable
        let along = |a: usize, b: usize| -> Option<Vec<(u32, i32)>> {
            let (pa, pb) = (c[a], c[b]);
            let (line, ca, cb) = if pa.xr == pb.xr && pa.zr != pb.zr {
                (byx.get(&pa.xr).unwrap_or(&empty), pa.zr, pb.zr)
            } else if pa.zr == pb.zr && pa.xr != pb.xr {
                (byz.get(&pa.zr).unwrap_or(&empty), pa.xr, pb.xr)
            } else {
                return None;
            };
            let (lo, hi) = (ca.min(cb), ca.max(cb));
            let mut res: Vec<(u32, i32)> = Vec::new();
            for &(coord, i) in line {
                if lo < coord && coord < hi {
                    let jf = (coord - ca) as f64 / (cb - ca) as f64 * (tl - 1) as f64;
                    let j = jf.round_ties_even() as i32;
                    // LOD 9: exactly on the texel; LOD 10+: within FAN_RAW_TOL raw steps (re-quantised vertices: 4 m is not a whole number of steps)
                    let off = if lod9 { (jf - j as f64).abs() } else { ((coord - ca) as f64 - j as f64 * (cb - ca) as f64 / (tl - 1) as f64).abs() };
                    if off > if lod9 { 1e-6 } else { FAN_RAW_TOL } || !(0 < j && j < tl - 1) {
                        return None;
                    }
                    res.push((i, j));
                }
            }
            res.sort_by_key(|e| e.1);
            Some(res)
        };
        let (e1, e2, e3, e4) = (along(0, 2), along(2, 3), along(1, 3), along(0, 1));
        let (Some(e1), Some(e2), Some(e3), Some(e4)) = (e1, e2, e3, e4) else { continue };
        if e1.is_empty() && e2.is_empty() && e3.is_empty() && e4.is_empty() {
            continue;
        }
        let corner = |r: u32, s: i32, t: i32| FanVertex { kind: FanKind::Corner, r, s, t };
        let tv = |r: u32, s: i32, t: i32| FanVertex { kind: FanKind::T, r, s, t };
        let mut poly = vec![corner(0, 0, 0)];
        poly.extend(e1.iter().map(|&(i, j)| tv(i, 0, j)));
        poly.push(corner(2, 0, tl - 1));
        poly.extend(e2.iter().map(|&(i, j)| tv(i, j, tl - 1)));
        poly.push(corner(3, tl - 1, tl - 1));
        poly.extend(e3.iter().rev().map(|&(i, j)| tv(i, tl - 1, j)));
        poly.push(corner(1, tl - 1, 0));
        poly.extend(e4.iter().rev().map(|&(i, j)| tv(i, j, 0)));
        out[k] = Some(poly);
    }
    out
}

/// The barycentric weights of the texel (ss, tt) in the fan triangle with vertices `a` (centre), `b`, `c` of `uv`: `w0`, `w1`, `w2 = 1 - w0 - w1`.
#[inline(always)]
fn weights(a: [f64; 2], b: [f64; 2], c: [f64; 2], ss: f64, tt: f64) -> (f64, f64, f64) {
    let den = (b[1] - c[1]) * (a[0] - c[0]) + (c[0] - b[0]) * (a[1] - c[1]);
    let w0 = ((b[1] - c[1]) * (ss - c[0]) + (c[0] - b[0]) * (tt - c[1])) / den;
    let w1 = ((c[1] - a[1]) * (ss - c[0]) + (a[0] - c[0]) * (tt - c[1])) / den;
    let w2 = 1.0 - w0 - w1;
    (w0, w1, w2)
}

fn uv_points(poly: &[FanVertex], tl: usize) -> Vec<[f64; 2]> {
    let c = (tl - 1) as f64 / 2.0;
    let mut uv: Vec<[f64; 2]> = poly.iter().map(|v| [v.s as f64, v.t as f64]).collect();
    uv.push([c, c]);
    uv
}

/// `_fan_map(poly, tl, pl, masks=True)`: the fan triangle that holds every texel of the tile and its gutter (-1 where none does), and per triangle the mask of the
/// texels on or inside it (a texel on an edge belongs to both triangles). Both are `pl * pl`, row-major `[t][s]`.
pub fn fan_map(poly: &[FanVertex], tl: usize, pl: usize) -> (Vec<i64>, Vec<Vec<bool>>) {
    let m = poly.len();
    let uv = uv_points(poly, tl);
    let hi = (tl - 1) as f64;
    let mut out = vec![-1i64; pl * pl];
    let mut ms = Vec::with_capacity(m);
    for j in 0..m {
        let (a, b, d) = fan_tri(m, j);
        let (pa, pb, pc) = (uv[a], uv[b], uv[d]);
        let mut mask = vec![false; pl * pl];
        for t in 0..pl {
            for s in 0..pl {
                // meshgrid of arange(pl), clipped to the tile: the gutter continues from the edge texel
                let ss = jc3_core::clip_np(s as f64, 0.0, hi);
                let tt = jc3_core::clip_np(t as f64, 0.0, hi);
                let (w0, w1, w2) = weights(pa, pb, pc, ss, tt);
                let inside = min_np(min_np(w0, w1), w2);
                mask[t * pl + s] = inside > -1e-6;
                if inside > -1e-9 && out[t * pl + s] < 0 {
                    out[t * pl + s] = j as i64;
                }
            }
        }
        ms.push(mask);
    }
    (out, ms)
}

/// `_fan_base`: base position and direction of every texel of a fan quad's tile, read from the fan's own vertices (the T vertices and the centre are stored as raw
/// integers with s8 directions). `centre` is the fan centre vertex (`ext` of `write_mesh`). Texels no triangle holds stay zero, as in Python.
#[allow(clippy::too_many_arguments)]
pub fn fan_base(cm: &ControlMesh, q_corners: &[u32; 4], poly: &[FanVertex], centre: &ControlVertex, tl: usize, pl: usize, fmap: &[i64], b: &mut Vec<V3>, d: &mut Vec<V3>) {
    let m = poly.len();
    let lod = cm.lod as u32;
    let mut pos: Vec<V3> = Vec::with_capacity(m + 1);
    let mut dr: Vec<V3> = Vec::with_capacity(m + 1);
    for v in poly {
        let vi = if v.kind == FanKind::Corner { q_corners[v.r as usize] } else { v.r };
        pos.push(vert_pos(&cm.verts[vi as usize], lod));
        dr.push(vert_dir(&cm.verts[vi as usize]));
    }
    pos.push(vert_pos(centre, lod));
    dr.push([centre.dir[0] as f64 / 127.0, centre.dir[1] as f64 / 127.0, centre.dir[2] as f64 / 127.0]);
    let uv = uv_points(poly, tl);
    b.clear();
    b.resize(pl * pl, [0.0; 3]);
    d.clear();
    d.resize(pl * pl, [0.0; 3]);
    for j in 0..m {
        let (a, bi, di) = fan_tri(m, j);
        for t in 0..pl {
            for s in 0..pl {
                let idx = t * pl + s;
                if fmap[idx] != j as i64 {
                    continue;
                }
                // not clipped here: the gutter continues the plane of its nearest triangle
                let (w0, w1, w2) = weights(uv[a], uv[bi], uv[di], s as f64, t as f64);
                for k in 0..3 {
                    b[idx][k] = w0 * pos[a][k] + w1 * pos[bi][k] + w2 * pos[di][k];
                    d[idx][k] = w0 * dr[a][k] + w1 * dr[bi][k] + w2 * dr[di][k];
                }
            }
        }
    }
}
