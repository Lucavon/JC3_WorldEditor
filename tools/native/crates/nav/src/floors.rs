//! S3D: the navmesh under and over a 3D sculpt (`docs/terrain.md` "3D sculpt: baked terrain"). Vanilla's navmesh covers its bore floors and both levels of a cave
//! (`T6_terrain_mesh.md` §5), so ours does too:
//!
//! * the ground grid keeps its triangles where the ground is still a surface (rock just under it, air just over it); ground a fill buries or a carve takes away is dropped
//!   ([`gone`]);
//! * every other walkable surface of a node's column (a bore floor, the top of a fill or of an overhang) is a vertex of its own, found by scanning the column down for an
//!   air-to-rock crossing with [`HEAD`] of air over it ([`surfaces`]);
//! * a grid triangle is laid on every level its corners share: per extra surface, each other corner takes its candidate nearest in height (the ground or an extra), so a bore
//!   floor meets the ground at the mouths through the ground's own vertices and the AI walks in ([`add`]).
//!
//! Everything is read from the solid and the ground (world data), so two tiles build the same vertices on their shared border.

use crate::maketile::polygon_area_xz;
use crate::polys::TileGeometry;
use crate::tile::{tile_bounds, TILE};
use jc3_core::solid::{Ground, Solid};
use std::collections::{HashMap, HashSet};

/// A 3D sculpt as the navmesh sees it.
#[derive(Clone, Copy)]
pub struct Sculpt<'a> {
    pub s: &'a dyn Solid,
    pub g: &'a dyn Ground,
}

/// Rock this far under a ground point and air this far over it make it a surface (m).
pub const CLEAR: f64 = 0.5;
/// Air a walkable surface needs over it (m): Rico stands 1.8 m.
pub const HEAD: f64 = 2.0;
/// How far a face's middle may lie under the surface it stands for (m).
const SAG: f64 = 1.5;
/// Scan step down a column (m); a crossing between two samples is bisected.
const SCAN: f64 = 0.25;
/// An extra surface this close to a ground that is a surface is that ground (m): the sculpt kernel samples the ground at its 0.5 m voxels, so on a steep slope its
/// surface sits up to ~0.4 m off the heightmap's (two voxels).
const SAME: f64 = 1.0;

impl Sculpt<'_> {
    fn air(&self, x: f64, y: f64, z: f64) -> bool {
        self.s.dist([x, y, z], self.g) > 0.0
    }

    /// The ground at (x, y, z) is still a surface: rock under, air over.
    fn ground_ok(&self, x: f64, y: f64, z: f64) -> bool {
        !self.air(x, y - CLEAR, z) && self.air(x, y + CLEAR, z)
    }

    fn reaches(&self, x0: f64, z0: f64, x1: f64, z1: f64) -> bool {
        self.s.bounds().is_some() && self.s.changed(x0, z0, x1, z1)
    }
}

/// Per grid triangle of tile (x, z) (`terrain_polys`' order: row-major quads, [(a, b, c), (a, c, d)]): 1 where a corner's ground is no longer a surface or rock covers the
/// triangle's centre. None: the sculpt does not reach the tile.
pub fn gone(sc: &Sculpt, step: f64, origin: (f64, f64), x: i32, z: i32, y: &[f64]) -> Option<[Vec<u8>; 2]> {
    let (x0, z0, x1, z1) = tile_bounds(x, z, origin);
    if !sc.reaches(x0 - step, z0 - step, x1 + step, z1 + step) {
        return None;
    }
    let n = (TILE / step).round_ties_even() as usize;
    let n1 = n + 1;
    let gx = |i: usize| x0 + i as f64 * step;
    let gz = |j: usize| z0 + j as f64 * step;
    let ok: Vec<bool> = (0..n1 * n1)
        .map(|k| {
            let (i, j) = (k % n1, k / n1);
            !sc.s.changed(gx(i), gz(j), gx(i), gz(j)) || sc.ground_ok(gx(i), y[k], gz(j))
        })
        .collect();
    let mut out = [vec![0u8; n * n], vec![0u8; n * n]];
    for j in 0..n {
        for i in 0..n {
            let (a, b, c, d) = (j * n1 + i, j * n1 + i + 1, (j + 1) * n1 + i + 1, (j + 1) * n1 + i);
            // the centres `navmesh_gen._buried_arrays` uses: (a, b, c) at 2/3, 1/3 of the quad, (a, c, d) at 1/3, 2/3
            for (half, (corners, (fx, fz))) in [([a, b, c], (2.0 / 3.0, 1.0 / 3.0)), ([a, c, d], (1.0 / 3.0, 2.0 / 3.0))].into_iter().enumerate() {
                let (cx, cz) = (gx(i) + fx * step, gz(j) + fz * step);
                let covered = sc.s.changed(cx, cz, cx, cz) && !sc.air(cx, sc.g.ground(cx, cz) + CLEAR, cz);
                if covered || corners.iter().any(|&k| !ok[k]) {
                    out[half][j * n + i] = 1;
                }
            }
        }
    }
    Some(out)
}

/// The walkable surfaces of the column at (x, z) other than the ground: air-to-rock crossings with `HEAD` of air over them, top down. `ground_y` is skipped when the ground
/// is itself a surface (`ground_ok`).
pub fn surfaces(sc: &Sculpt, x: f64, z: f64, ground_y: f64, ground_ok: bool) -> Vec<f64> {
    let mut out = Vec::new();
    let Some(b) = sc.s.bounds() else { return out };
    if !sc.s.changed(x, z, x, z) {
        return out;
    }
    let mut h = sc.s.top(x, z).unwrap_or(b[4]).max(ground_y) + SCAN;
    // (down to the column's own lowest change: under it the field is the ground's, `Solid::bottom`)
    let lo = sc.s.bottom(x, z).unwrap_or(b[1]).min(ground_y) - SCAN;
    let mut fh = sc.s.dist([x, h, z], sc.g);
    // the lowest point of the air run the scan is in (open sky over the first sample)
    let mut ceiling = f64::INFINITY;
    while h > lo {
        let h1 = h - SCAN;
        let f1 = sc.s.dist([x, h1, z], sc.g);
        if fh <= 0.0 && f1 > 0.0 {
            ceiling = h;
        }
        if fh > 0.0 && f1 <= 0.0 {
            let (mut a, mut c) = (h1, h);
            for _ in 0..20 {
                let m = 0.5 * (a + c);
                if sc.air(x, m, z) {
                    c = m;
                } else {
                    a = m;
                }
            }
            let y = 0.5 * (a + c);
            if ceiling - y >= HEAD && !(ground_ok && (y - ground_y).abs() < SAME) {
                out.push(y);
            }
        }
        h = h1;
        fh = f1;
    }
    out
}

/// Adds the triangles of every surface the sculpt makes in tile (x, z) beside the ground's (`terrain_polys`' output, built with [`gone`]). `y`: the ground grid.
pub fn add(sc: &Sculpt, step: f64, max_slope: f64, floor: f64, origin: (f64, f64), x: i32, z: i32, y: &[f64], geo: &mut TileGeometry) {
    let (x0, z0, x1, z1) = tile_bounds(x, z, origin);
    if !sc.reaches(x0, z0, x1, z1) {
        return;
    }
    let n = (TILE / step).round_ties_even() as usize;
    let n1 = n + 1;
    let gx = |i: usize| x0 + i as f64 * step;
    let gz = |j: usize| z0 + j as f64 * step;
    // the ground vertices terrain_polys made (`State::gv`: exactly [gx, y, gz])
    let mut ground_v: HashMap<usize, u32> = HashMap::new();
    for (v, p) in geo.verts.iter().enumerate() {
        let (fi, fj) = ((p[0] - x0) / step, (p[2] - z0) / step);
        let (i, j) = (fi.round() as i64, fj.round() as i64);
        if (0..n1 as i64).contains(&i) && (0..n1 as i64).contains(&j) {
            let k = j as usize * n1 + i as usize;
            if p[0] == gx(i as usize) && p[2] == gz(j as usize) && p[1] == y[k] {
                ground_v.insert(k, v as u32);
            }
        }
    }
    // candidates per node: (height, vertex, is the ground)
    let mut cand: Vec<Vec<(f64, u32, bool)>> = vec![Vec::new(); n1 * n1];
    let mut any = false;
    for (k, c) in cand.iter_mut().enumerate() {
        let (i, j) = (k % n1, k / n1);
        let (px, pz) = (gx(i), gz(j));
        let changed = sc.s.changed(px, pz, px, pz);
        let gok = !changed || sc.ground_ok(px, y[k], pz);
        if gok && y[k] >= floor {
            let v = *ground_v.entry(k).or_insert_with(|| {
                geo.verts.push([px, y[k], pz]);
                (geo.verts.len() - 1) as u32
            });
            c.push((y[k], v, true));
        }
        if changed {
            for s in surfaces(sc, px, pz, y[k], gok) {
                if s >= floor {
                    geo.verts.push([px, s, pz]);
                    c.push((s, (geo.verts.len() - 1) as u32, false));
                    any = true;
                }
            }
        }
    }
    if !any {
        return;
    }
    let cos_max = (max_slope * std::f64::consts::PI / 180.0).cos();
    let climb = step * (max_slope * std::f64::consts::PI / 180.0).tan();
    let mut seen: HashSet<[u32; 3]> = HashSet::new();
    // the directed edges of every face as make_tile winds it (clockwise in X / Z: reversed when the X / Z area is positive): a face may only take an edge whose
    // other side is free, or the tile gets an edge with three faces or two on one side (the checker's "opposite link not reciprocal")
    let wound = |p: &[u32], verts: &[[f64; 3]]| -> Vec<u32> {
        let pts: Vec<[f64; 3]> = p.iter().map(|&v| verts[v as usize]).collect();
        if polygon_area_xz(&pts) > 0.0 {
            p.iter().rev().copied().collect()
        } else {
            p.to_vec()
        }
    };
    let mut directed: HashSet<(u32, u32)> = HashSet::new();
    let mut faces_on: HashMap<(u32, u32), u32> = HashMap::new();
    let take = |p: &[u32], directed: &mut HashSet<(u32, u32)>, faces_on: &mut HashMap<(u32, u32), u32>| {
        for k in 0..p.len() {
            let (a, b) = (p[k], p[(k + 1) % p.len()]);
            directed.insert((a, b));
            *faces_on.entry((a.min(b), a.max(b))).or_default() += 1;
        }
    };
    for p in geo.polys.iter() {
        let w = wound(p, &geo.verts);
        take(&w, &mut directed, &mut faces_on);
    }
    for j in 0..n {
        for i in 0..n {
            let (a, b, c, d) = (j * n1 + i, j * n1 + i + 1, (j + 1) * n1 + i + 1, (j + 1) * n1 + i);
            for tri in [[a, b, c], [a, c, d]] {
                for (ki, &k) in tri.iter().enumerate() {
                    for &(sy, sv, ground) in &cand[k] {
                        if ground {
                            continue;
                        }
                        // the other corners: their candidate nearest in height, within a climb
                        let mut vs = [0u32; 3];
                        let mut ps = [[0.0f64; 3]; 3];
                        let mut all_ground = true;
                        let mut ok = true;
                        for (m, &q) in tri.iter().enumerate() {
                            let pick = if m == ki {
                                Some((sy, sv, false))
                            } else {
                                cand[q].iter().copied().filter(|c| (c.0 - sy).abs() <= climb).min_by(|p, r| (p.0 - sy).abs().total_cmp(&(r.0 - sy).abs()))
                            };
                            let Some((py, pv, pg)) = pick else {
                                ok = false;
                                break;
                            };
                            vs[m] = pv;
                            ps[m] = [gx(q % n1), py, gz(q / n1)];
                            all_ground &= pg;
                        }
                        if !ok || all_ground {
                            continue;
                        }
                        let mut key = vs;
                        key.sort_unstable();
                        if !seen.insert(key) {
                            continue;
                        }
                        let u = [ps[1][0] - ps[0][0], ps[1][1] - ps[0][1], ps[1][2] - ps[0][2]];
                        let w = [ps[2][0] - ps[0][0], ps[2][1] - ps[0][1], ps[2][2] - ps[0][2]];
                        let nrm = [u[1] * w[2] - u[2] * w[1], u[2] * w[0] - u[0] * w[2], u[0] * w[1] - u[1] * w[0]];
                        if nrm[1].abs() < cos_max * (nrm[0] * nrm[0] + nrm[1] * nrm[1] + nrm[2] * nrm[2]).sqrt() {
                            continue;
                        }
                        // air over the triangle's middle (not a face through a wall): an 8 m face between a carved floor and sloping ground lies up to ~1 m under the
                        // real surface, so the test starts SAG over it
                        let (cx, cy, cz) = ((ps[0][0] + ps[1][0] + ps[2][0]) / 3.0, (ps[0][1] + ps[1][1] + ps[2][1]) / 3.0, (ps[0][2] + ps[1][2] + ps[2][2]) / 3.0);
                        if !(sc.air(cx, cy + SAG, cz) && sc.air(cx, cy + SAG + 1.0, cz)) {
                            continue;
                        }
                        if polygon_area_xz(&ps).abs() < 1e-3 {
                            continue;
                        }
                        let w = wound(&vs, &geo.verts);
                        if (0..3).any(|k| {
                            let (a, b) = (w[k], w[(k + 1) % 3]);
                            directed.contains(&(a, b)) || faces_on.get(&(a.min(b), a.max(b))).is_some_and(|&c| c >= 2)
                        }) {
                            continue;
                        }
                        take(&w, &mut directed, &mut faces_on);
                        geo.polys.push(&vs);
                        geo.quad_of.push((i as i32, j as i32));
                    }
                }
            }
        }
    }
    // make_tile writes every vertex it is given: the extra surfaces no triangle took (a wall's crossing, a ledge too steep) are dropped here
    let mut used = vec![false; geo.verts.len()];
    for p in geo.polys.iter() {
        for &v in p {
            used[v as usize] = true;
        }
    }
    if used.iter().all(|&u| u) {
        return;
    }
    let mut map = vec![u32::MAX; geo.verts.len()];
    let mut verts = Vec::with_capacity(geo.verts.len());
    for (v, p) in geo.verts.iter().enumerate() {
        if used[v] {
            map[v] = verts.len() as u32;
            verts.push(*p);
        }
    }
    geo.verts = verts;
    for v in geo.polys.idx.iter_mut() {
        *v = map[*v as usize];
    }
}
