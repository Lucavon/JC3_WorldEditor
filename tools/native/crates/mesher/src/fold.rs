//! `terrain_carve.fold_mesh`, `rim_keys` and `terrain_mesh_adaptive.open_edges`: the adaptive control mesh with the fold applied, and the check that the folded sheet has no holes.

use crate::lattice::yraw;
use jc3_core::hash::{FxMap as HashMap, FxSet as HashSet};
use jc3_core::fold::{m as fold_m, normal as fold_normal, FoldLayer};
use jc3_core::{clip_np, ControlMesh, ControlVertex, HeightSampler, KernelError};
use jc3_surface::{vert_pos, xz_pack};
use rayon::prelude::*;

fn refuse(m: String) -> KernelError {
    KernelError::Refused(m)
}

/// Moves the vertices the fold reaches onto M (raw-quantised), gives them the fold's normals as directions, and marks every quad that has a moved corner or touches a fold (param
/// samples) as a fold quad (`cm.fold`). Returns the moved count.
pub fn fold_mesh(cm: &mut ControlMesh, h: &HeightSampler<'_>, f: &FoldLayer<'_>) -> Result<usize, KernelError> {
    let lod = cm.lod as u32;
    let (off, rng, div) = xz_pack(lod);
    let (ox, oz) = (cm.ox, cm.oz);
    let name = format!("patch 9_{}_{}", cm.px, cm.pz);
    let mut moved = vec![false; cm.verts.len()];
    for (k, v) in cm.verts.iter().enumerate() {
        let p = vert_pos(v, lod);
        moved[k] = f.influence(p[0] + ox, p[2] + oz, 1e-6);
    }
    let count = moved.iter().filter(|&&b| b).count();
    if count == 0 {
        return Ok(0);
    }
    for k in 0..cm.verts.len() {
        if !moved[k] {
            continue;
        }
        let p = vert_pos(&cm.verts[k], lod);
        let (xw, zw) = (p[0] + ox, p[2] + oz);
        let mp = fold_m(h, f, xw, zw);
        let n = fold_normal(h, f, xw, zw);
        let xr = ((mp[0] - ox - off) * div / rng).round_ties_even() as i64;
        let zr = ((mp[2] - oz - off) * div / rng).round_ties_even() as i64;
        if !(0..=65535).contains(&xr) || !(0..=65535).contains(&zr) {
            return Err(refuse(format!("{name}: a fold vertex leaves the patch's position range")));
        }
        let dn = |c: f64| clip_np((c * 127.0).round_ties_even(), -127.0, 127.0) as i8;
        cm.verts[k] = ControlVertex { xr: xr as i32, yr: yraw(mp[1]) as i32, zr: zr as i32, dir: [dn(n[0]), dn(n[1]), dn(n[2])] };
    }
    let unique: HashSet<(i32, i32, i32, [i8; 3])> = cm.verts.iter().map(|v| (v.xr, v.yr, v.zr, v.dir)).collect();
    if unique.len() != cm.verts.len() {
        return Err(refuse(format!("{name}: two fold vertices quantise to one position")));
    }
    let t: [f64; 5] = [0.0, 0.25, 0.5, 0.75, 1.0];
    let mut fold = vec![false; cm.quads.len()];
    for (k, q) in cm.quads.iter().enumerate() {
        if q.v.iter().any(|&v| moved[v as usize]) {
            fold[k] = true;
            continue;
        }
        let pc = q.param;
        'samples: for &tt in &t {
            for &ss in &t {
                let px = pc[0][0] + (pc[1][0] - pc[0][0]) * ss + (pc[2][0] - pc[0][0]) * tt;
                let pz = pc[0][1] + (pc[1][1] - pc[0][1]) * ss + (pc[2][1] - pc[0][1]) * tt;
                if f.influence(px, pz, 1e-6) {
                    fold[k] = true;
                    break 'samples;
                }
            }
        }
    }
    cm.fold = fold;
    Ok(count)
}

/// `terrain_carve.rim_keys`: patch-local positions of the patch rim's lattice points (2 m) as the fold moved them (rim edges stay open).
pub fn rim_keys(h: &HeightSampler<'_>, f: &FoldLayer<'_>, ox: f64, oz: f64, size: f64) -> Vec<[f64; 3]> {
    let n = (size / 2.0).round_ties_even() as i64;
    let g: Vec<f64> = (0..=n).map(|k| k as f64 * 2.0).collect();
    let mut out = Vec::new();
    let mut add = |x: f64, z: f64| {
        let (xw, zw) = (x + ox, z + oz);
        if f.influence(xw, zw, 1e-6) {
            let p = fold_m(h, f, xw, zw);
            out.push([p[0] - ox, p[1], p[2] - oz]);
        }
    };
    for &v in &g {
        add(v, 0.0);
    }
    for &v in &g {
        add(v, size);
    }
    for &v in &g {
        add(0.0, v);
    }
    for &v in &g {
        add(size, v);
    }
    out
}

/// `open_edges`: how many triangle edges are used by one triangle only, once T-junction edges are matched against the collinear pieces of the other side, excluding the patch rim
/// (and `rim_extra`, rim lattice points a fold moved off the 512 m line). 0 for a closed surface.
pub fn open_edges(cm: &ControlMesh, tol: f64, rim_extra: &[[f64; 3]]) -> usize {
    let lod = cm.lod as u32;
    let p: Vec<[f64; 3]> = cm.verts.iter().map(|v| vert_pos(v, lod)).collect();
    // vertices in 8 m X / Z buckets: an edge meets only the vertices within 0.05 m of it, so it reads the buckets its box (+ 0.05 m) covers
    const G: f64 = 8.0;
    let key = |x: f64, z: f64| ((x / G).floor() as i64, (z / G).floor() as i64);
    let mut buckets: HashMap<(i64, i64), Vec<u32>> = HashMap::default();
    for (k, q2) in p.iter().enumerate() {
        buckets.entry(key(q2[0], q2[2])).or_default().push(k as u32);
    }
    // each quad's pieces on its own thread (the counts are sums: their order does not matter)
    let per_quad: Vec<Vec<(u32, u32)>> = cm
        .quads
        .par_iter()
        .map(|q| {
            let mut out: Vec<(u32, u32)> = Vec::new();
            let mut cuts: Vec<(f64, u32)> = Vec::new();
            let [a, b, c, d] = q.v;
            for (u, v) in [(a, c), (c, d), (d, a), (a, d), (d, b), (b, a)] {
                // (always from the lower vertex: the two triangles of an edge must cut it alike, also at two vertices the same way along it, whose order the
                // vertex number decides; walked from both ends such an edge read as two open ones)
                let (u, v) = (u.min(v), u.max(v));
                let (pa, pb) = (p[u as usize], p[v as usize]);
                let ab = [pb[0] - pa[0], pb[1] - pa[1], pb[2] - pa[2]];
                let l2 = ab[0] * ab[0] + ab[1] * ab[1] + ab[2] * ab[2];
                if l2 == 0.0 {
                    continue;
                }
                cuts.clear();
                let (k0, k1) = (key(pa[0].min(pb[0]) - 0.05, pa[2].min(pb[2]) - 0.05), key(pa[0].max(pb[0]) + 0.05, pa[2].max(pb[2]) + 0.05));
                for bx in k0.0..=k1.0 {
                    for bz in k0.1..=k1.1 {
                        for &k in buckets.get(&(bx, bz)).map_or(&[][..], |v| &v[..]) {
                            let q2 = p[k as usize];
                            let w = ((q2[0] - pa[0]) * ab[0] + (q2[1] - pa[1]) * ab[1] + (q2[2] - pa[2]) * ab[2]) / l2;
                            if w > tol && w < 1.0 - tol {
                                let e = [pa[0] + w * ab[0] - q2[0], pa[1] + w * ab[1] - q2[1], pa[2] + w * ab[2] - q2[2]];
                                if (e[0] * e[0] + e[1] * e[1] + e[2] * e[2]).sqrt() < 0.05 {
                                    cuts.push((w, k));
                                }
                            }
                        }
                    }
                }
                // (by w, then vertex number: the order a scan over all vertices in turn gave)
                cuts.sort_by(|x, y| x.0.partial_cmp(&y.0).unwrap_or(std::cmp::Ordering::Equal).then(x.1.cmp(&y.1)));
                let mut prev = u;
                for &(_, k) in cuts.iter() {
                    out.push((prev.min(k), prev.max(k)));
                    prev = k;
                }
                out.push((prev.min(v), prev.max(v)));
            }
            out
        })
        .collect();
    let mut pieces: HashMap<(u32, u32), u32> = HashMap::default();
    for e in per_quad.into_iter().flatten() {
        *pieces.entry(e).or_insert(0) += 1;
    }
    let rim = |x: &[f64; 3]| {
        x[0].min(x[2]).min(cm.size - x[0]).min(cm.size - x[2]) < 1e-3
            || rim_extra.iter().any(|e| {
                let d = [e[0] - x[0], e[1] - x[1], e[2] - x[2]];
                (d[0] * d[0] + d[1] * d[1] + d[2] * d[2]).sqrt() < 0.05
            })
    };
    pieces.iter().filter(|(e, c)| **c == 1 && !(rim(&p[e.0 as usize]) && rim(&p[e.1 as usize]))).count()
}
