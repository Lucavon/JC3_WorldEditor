//! Terrain to polygons: `navmesh_gen.terrain_polys` with the footprint cutter (`subtract_rect`, `subtract_rects`) and `ear_clip`, over rectangles and merged outlines (`navmesh_gen.merge_cuts`).
//!
//! Walkable terrain polygons of one tile: grid triangles clipped to Y >= floor, steep ones dropped, building and prop footprints cut out. Clip points
//! are keyed by their grid edge, so neighbouring triangles and tiles share them exactly. The order in which vertices are created is part of the result
//! (the unused ones are dropped at the end, the rest keeps creation order), and so is the `repr` order of two vertex keys: it decides which end of a grid
//! edge a crossing is measured from. The arithmetic follows the Python expression by expression; `numpy.float64` scalars there are plain IEEE doubles.

use crate::maketile::{FxMap, PolyList};
use crate::pyfloat::{hypot2, py_fmod, py_sum};
use jc3_core::crt::{cos, sin};
use jc3_core::KernelError;

/// An oriented rectangle's 4 corners (x, z), counter-clockwise.
pub type Rect = [[f64; 2]; 4];

/// A vertex key. `G` grid vertex, `W` water-line crossing of a grid edge, `X` crossing of a triangle edge with a rectangle edge, `R` rectangle corner,
/// `C` the centre split point of a rectangle lying wholly inside one triangle.
#[derive(Clone, PartialEq, Eq, Hash, Debug)]
pub enum Key {
    G(i32, i32),
    W(i32, i32, i32, i32),
    X(Box<(Key, Key)>, u32, u32),
    R(u32, u32),
    C(u32),
}

impl Key {
    /// Python's `repr` of the key tuple, which is what `sorted(..., key=repr)` orders by.
    pub fn repr(&self) -> String {
        match self {
            Key::G(i, j) => format!("('g', {i}, {j})"),
            Key::W(a, b, c, d) => format!("('c', {a}, {b}, {c}, {d})"),
            Key::X(e, rid, k) => format!("('x', ({}, {}), {rid}, {k})", e.0.repr(), e.1.repr()),
            Key::R(rid, k) => format!("('r', {rid}, {k})"),
            Key::C(rid) => format!("('c', {rid})"),
        }
    }
}

/// A polygon vertex: its key and (x, z).
pub type KP = (Key, [f64; 2]);

fn refused(m: &str) -> KernelError {
    KernelError::Refused(format!("navmesh footprint cut: {m}"))
}

/// `navmesh_gen.rect_corners`: (cx, cz, yaw degrees from +X towards +Z, length, width).
pub fn rect_corners(r: [f64; 5]) -> Rect {
    let [cx, cz, yaw, l, w] = r;
    let a = yaw * (std::f64::consts::PI / 180.0); // math.radians
    let (u, v) = ((cos(a), sin(a)), (-sin(a), cos(a)));
    let mut out = [[0.0; 2]; 4];
    for (k, (su, sv)) in [(-1.0, -1.0), (1.0, -1.0), (1.0, 1.0), (-1.0, 1.0)].into_iter().enumerate() {
        out[k] = [cx + su * l / 2.0 * u.0 + sv * w / 2.0 * v.0, cz + su * l / 2.0 * u.1 + sv * w / 2.0 * v.1];
    }
    out
}

/// `navmesh_gen._inside`: p strictly inside the convex counter-clockwise polygon.
pub fn inside(c: &Rect, p: [f64; 2], eps: f64) -> bool {
    (0..4).all(|k| (c[(k + 1) % 4][0] - c[k][0]) * (p[1] - c[k][1]) - (c[(k + 1) % 4][1] - c[k][1]) * (p[0] - c[k][0]) > eps)
}

/// One footprint of `navmesh_gen.build`: a rectangle, the outline of footprints merged into one (`merge_cuts`: any simple ccw polygon, the walk is the same), or a footprint an outline
/// absorbed (terrain_polys skips it; its index stays, because the keys carry the indices).
#[derive(Clone, Debug, PartialEq)]
pub enum Cut {
    Rect(Rect),
    Outline { corners: Vec<[f64; 2]>, centre: [f64; 2] },
    Absorbed,
}

impl Cut {
    pub fn corners(&self) -> &[[f64; 2]] {
        match self {
            Cut::Rect(r) => r,
            Cut::Outline { corners, .. } => corners,
            Cut::Absorbed => &[],
        }
    }

    /// p strictly inside (`_inside` / `_inside_poly`, `eps` 1e-9).
    fn contains(&self, p: [f64; 2]) -> bool {
        match self {
            Cut::Rect(r) => inside(r, p, 1e-9),
            Cut::Outline { corners, .. } => inside_poly(corners, p, 1e-9),
            Cut::Absorbed => false,
        }
    }

    /// (min x, min z, max x, max z); an absorbed one reaches nothing (the empty folds give +inf, -inf).
    fn bounds(&self) -> [f64; 4] {
        let c = self.corners();
        [
            c.iter().map(|p| p[0]).fold(f64::INFINITY, f64::min),
            c.iter().map(|p| p[1]).fold(f64::INFINITY, f64::min),
            c.iter().map(|p| p[0]).fold(f64::NEG_INFINITY, f64::max),
            c.iter().map(|p| p[1]).fold(f64::NEG_INFINITY, f64::max),
        ]
    }

    /// The split point of a cut lying wholly inside one triangle.
    fn centre(&self) -> [f64; 2] {
        match self {
            Cut::Outline { centre, .. } => *centre,
            other => {
                let c = other.corners();
                [py_sum(c.iter().map(|p| p[0])) / 4.0, py_sum(c.iter().map(|p| p[1])) / 4.0]
            }
        }
    }
}

/// `navmesh_gen._inside_poly`: p strictly inside the simple ccw polygon c: crossing number; a point on an edge (cross product within eps) is not inside.
fn inside_poly(c: &[[f64; 2]], p: [f64; 2], eps: f64) -> bool {
    let m = c.len();
    let mut ins = false;
    for k in 0..m {
        let (a, b) = (c[k], c[(k + 1) % m]);
        let cr = (b[0] - a[0]) * (p[1] - a[1]) - (b[1] - a[1]) * (p[0] - a[0]);
        if cr.abs() <= eps && a[0].min(b[0]) - 1e-9 <= p[0] && p[0] <= a[0].max(b[0]) + 1e-9 && a[1].min(b[1]) - 1e-9 <= p[1] && p[1] <= a[1].max(b[1]) + 1e-9 {
            return false;
        }
        if (a[1] > p[1]) != (b[1] > p[1]) && a[0] + (p[1] - a[1]) * (b[0] - a[0]) / (b[1] - a[1]) > p[0] {
            ins = !ins;
        }
    }
    ins
}

/// `navmesh_gen._seg_cross`: (t on p-q, s on a-b) of the proper crossing of two segments.
fn seg_cross(p: [f64; 2], q: [f64; 2], a: [f64; 2], b: [f64; 2]) -> Option<(f64, f64)> {
    let d = (q[0] - p[0]) * (b[1] - a[1]) - (q[1] - p[1]) * (b[0] - a[0]);
    if d.abs() < 1e-12 {
        return None;
    }
    let t = ((a[0] - p[0]) * (b[1] - a[1]) - (a[1] - p[1]) * (b[0] - a[0])) / d;
    let s = ((a[0] - p[0]) * (q[1] - p[1]) - (a[1] - p[1]) * (q[0] - p[0])) / d;
    if 0.0 < t && t < 1.0 && 0.0 < s && s < 1.0 {
        Some((t, s))
    } else {
        None
    }
}

#[derive(Clone, Copy)]
enum Kind {
    V,
    In(usize),
    Out,
}

struct Cross {
    rpos: f64,
    entering: bool,
    ring: usize,
}

/// `navmesh_gen.subtract_rect`: convex counter-clockwise polygon `tri` minus the rectangle or merged outline `cut` (m corners, ccw), Weiler-Atherton walk. `None` = untouched, an
/// empty list = fully covered. Along a simple polygon the crossings with a convex tri alternate entering / leaving, as on a rectangle; only the inside test is the general one.
pub fn subtract_rect(tri: &[KP], cut: &Cut, rid: u32) -> Result<Option<Vec<Vec<KP>>>, KernelError> {
    let n = tri.len();
    let rect = cut.corners();
    let m = rect.len();
    let all_out = tri.iter().all(|(_, p)| !cut.contains(*p));
    let mut ring: Vec<(Key, [f64; 2], Kind)> = Vec::new();
    let mut cross: Vec<Cross> = Vec::new();
    for i in 0..n {
        let (ka, pa) = (&tri[i].0, tri[i].1);
        let (kb, pb) = (&tri[(i + 1) % n].0, tri[(i + 1) % n].1);
        ring.push((ka.clone(), pa, Kind::V));
        let mut hits: Vec<(f64, usize, f64)> = Vec::new();
        for k in 0..m {
            if let Some((t, s)) = seg_cross(pa, pb, rect[k], rect[(k + 1) % m]) {
                hits.push((t, k, s));
            }
        }
        hits.sort_by(|a, b| a.partial_cmp(b).unwrap_or(std::cmp::Ordering::Equal));
        for (t, k, s) in hits {
            let xz = [pa[0] + t * (pb[0] - pa[0]), pa[1] + t * (pb[1] - pa[1])];
            let ek = if ka.repr() <= kb.repr() { (ka.clone(), kb.clone()) } else { (kb.clone(), ka.clone()) };
            let key = Key::X(Box::new(ek), rid, k as u32);
            let entering = (rect[(k + 1) % m][0] - rect[k][0]) * (pb[1] - pa[1]) - (rect[(k + 1) % m][1] - rect[k][1]) * (pb[0] - pa[0]) > 0.0;
            cross.push(Cross { rpos: k as f64 + s, entering, ring: ring.len() });
            let kind = if entering { Kind::In(cross.len() - 1) } else { Kind::Out };
            ring.push((key, xz, kind));
        }
    }
    if cross.is_empty() {
        // no boundary crossing: untouched (all outside; a rectangle inside one 8 m triangle doesn't occur) or covered
        return Ok(if all_out { None } else { Some(Vec::new()) });
    }
    if cross.len() % 2 != 0 {
        return Err(refused("crossing through a vertex (move the rectangle a little)"));
    }
    let mut polys: Vec<Vec<KP>> = Vec::new();
    let mut done: Vec<usize> = Vec::new();
    for ci in 0..cross.len() {
        let c0 = &cross[ci];
        if c0.entering || done.contains(&c0.ring) {
            continue;
        }
        let mut poly: Vec<KP> = Vec::new();
        let mut i = c0.ring;
        let mut guard = 0usize;
        loop {
            guard += 1;
            if guard > 100_000 {
                return Err(refused("the walk does not end"));
            }
            let (key, xz, kind) = (&ring[i].0, ring[i].1, ring[i].2);
            if let Kind::Out = kind {
                if done.contains(&i) {
                    break;
                }
                done.push(i);
            }
            poly.push((key.clone(), xz));
            if let Kind::In(ci) = kind {
                let c = &cross[ci];
                // nxt = min((x for x in cross if x is not c), key=(c.rpos - x.rpos) % m): the first of equal distances
                let mut nxt: Option<(usize, f64)> = None;
                for (xi, x) in cross.iter().enumerate() {
                    if xi == ci {
                        continue;
                    }
                    let d = py_fmod(c.rpos - x.rpos, m as f64);
                    if nxt.is_none_or(|(_, bd)| d < bd) {
                        nxt = Some((xi, d));
                    }
                }
                let (ni, d) = nxt.ok_or_else(|| refused("no other crossing"))?;
                let nxt = &cross[ni];
                let mut j = c.rpos.ceil() as i64 - 1; // rect corners strictly behind c, nearest first
                while c.rpos - (j as f64) < d {
                    let kk = j.rem_euclid(m as i64) as usize;
                    poly.push((Key::R(rid, kk as u32), rect[kk]));
                    j -= 1;
                }
                if nxt.entering {
                    return Err(refused("rectangle walk reached an entering crossing"));
                }
                i = nxt.ring;
                continue;
            }
            i = (i + 1) % ring.len();
        }
        polys.push(poly);
    }
    Ok(Some(polys))
}

fn in_tri(t: &[[f64; 2]; 3], p: [f64; 2]) -> bool {
    let s: Vec<f64> = (0..3).map(|k| (t[(k + 1) % 3][0] - t[k][0]) * (p[1] - t[k][1]) - (t[(k + 1) % 3][1] - t[k][1]) * (p[0] - t[k][0])).collect();
    s.iter().all(|&v| v > 0.0) || s.iter().all(|&v| v < 0.0)
}

/// `navmesh_gen.ear_clip`: triangulate a simple counter-clockwise polygon by ear clipping (no new vertices).
pub fn ear_clip(poly: &[KP]) -> Vec<[KP; 3]> {
    let area2 = |a: [f64; 2], b: [f64; 2], c: [f64; 2]| (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0]);
    let mut idx: Vec<usize> = (0..poly.len()).collect();
    let p: Vec<[f64; 2]> = poly.iter().map(|(_, p)| *p).collect();
    let mut tris: Vec<[KP; 3]> = Vec::new();
    let mut guard = 0;
    while idx.len() > 3 && guard < 10000 {
        guard += 1;
        let mut found = false;
        for m in 0..idx.len() {
            let (a, b, c) = (idx[(m + idx.len() - 1) % idx.len()], idx[m], idx[(m + 1) % idx.len()]);
            if area2(p[a], p[b], p[c]) <= 1e-9 {
                continue;
            }
            if idx.iter().any(|&q| q != a && q != b && q != c && area2(p[a], p[b], p[q]) >= 0.0 && area2(p[b], p[c], p[q]) >= 0.0 && area2(p[c], p[a], p[q]) >= 0.0) {
                continue;
            }
            tris.push([poly[a].clone(), poly[b].clone(), poly[c].clone()]);
            idx.remove(m);
            found = true;
            break;
        }
        if !found {
            break;
        }
    }
    if idx.len() == 3 {
        tris.push([poly[idx[0]].clone(), poly[idx[1]].clone(), poly[idx[2]].clone()]);
    }
    tris
}

/// `navmesh_gen.subtract_rects`: triangle minus the cuts `rects[i]` for i in `ids` (ascending), or `None` if untouched. Each cut is subtracted from the triangles left so far, each
/// result ear-clipped; a cut wholly inside a triangle splits it into three at its centre.
pub fn subtract_rects(tri: &[KP; 3], rects: &[Cut], ids: &[usize]) -> Result<Option<Vec<[KP; 3]>>, KernelError> {
    let mut tris: Vec<[KP; 3]> = vec![tri.clone()];
    let mut changed = false;
    let mut ids = ids.to_vec();
    ids.sort_unstable();
    for r in ids {
        let rect = &rects[r];
        let c = rect.centre();
        let mut nxt: Vec<[KP; 3]> = Vec::new();
        for t3 in &tris {
            let mut res = subtract_rect(t3, rect, r as u32)?;
            if res.is_none() && in_tri(&[t3[0].1, t3[1].1, t3[2].1], c) {
                let mut all: Vec<Vec<KP>> = Vec::new();
                for a in 0..3 {
                    let sub = [t3[a].clone(), t3[(a + 1) % 3].clone(), (Key::C(r as u32), c)];
                    let rr = subtract_rect(&sub, rect, r as u32)?.ok_or_else(|| refused("centre split did not cross the rectangle"))?;
                    all.extend(rr);
                }
                res = Some(all);
            }
            match res {
                None => nxt.push(t3.clone()),
                Some(polys) => {
                    changed = true;
                    for poly in &polys {
                        nxt.extend(ear_clip(poly));
                    }
                }
            }
        }
        tris = nxt;
    }
    Ok(if changed { Some(tris) } else { None })
}

// ---------------------------------------------------------------- terrain_polys

/// The polygons of one tile.
#[derive(Clone, Debug, Default, PartialEq)]
pub struct TileGeometry {
    pub verts: Vec<[f64; 3]>,
    pub polys: PolyList,
    /// The grid quad (i, j) each polygon came from.
    pub quad_of: Vec<(i32, i32)>,
}

/// What `terrain_polys` takes besides the height grid.
pub struct PolyInput<'a> {
    pub step: f64,
    pub max_slope: f64,
    /// The footprint cuts, ascending original index as `cuts`.
    pub rects: &'a [Cut],
    pub floor: f64,
    /// Tile grid origin (ox, oz) and the tile (x, z).
    pub origin: (f64, f64),
    pub x: i32,
    pub z: i32,
    /// Heights at the (n + 1)^2 grid nodes, row j = z index.
    pub y: &'a [f64],
    /// `buried(cx, cz)` per grid triangle, row-major n x n, [triangle (a, b, c), triangle (a, c, d)] (T6c).
    pub gone: Option<[&'a [u8]; 2]>,
}

/// `navmesh_gen.terrain_polys` minus the height evaluation. `stop_at_first`: return as soon as one polygon exists (phase 1: the existence bit).
pub fn terrain_polys(inp: &PolyInput, stop_at_first: bool) -> Result<TileGeometry, KernelError> {
    let (x0, z0, _, _) = crate::tile::tile_bounds(inp.x, inp.z, inp.origin);
    let n = (crate::tile::TILE / inp.step).round_ties_even() as usize;
    let n1 = n + 1;
    if inp.y.len() != n1 * n1 {
        return Err(KernelError::BadInput(format!("terrain_polys: {} heights for a {n1} x {n1} grid", inp.y.len())));
    }
    let gx: Vec<f64> = (0..n1).map(|i| x0 + i as f64 * inp.step).collect();
    let gz: Vec<f64> = (0..n1).map(|i| z0 + i as f64 * inp.step).collect();
    let floor = inp.floor;
    let y = |i: i32, j: i32| inp.y[j as usize * n1 + i as usize];
    if !inp.y.iter().any(|&v| v >= floor) {
        return Ok(TileGeometry { polys: PolyList::new(), ..Default::default() });
        // all sea
    }
    let cos_max = cos(inp.max_slope * (std::f64::consts::PI / 180.0));
    // rectangles that can touch this tile (original indices kept: the keys carry them)
    let (tx0, tx1, tz0, tz1) = (gx[0], gx[n], gz[0], gz[n]);
    let cand: Vec<usize> = inp
        .rects
        .iter()
        .enumerate()
        .filter(|(_, c)| {
            let [mnx, mnz, mxx, mxz] = c.bounds();
            mnx < tx1 && mxx > tx0 && mnz < tz1 && mxz > tz0
        })
        .map(|(r, _)| r)
        .collect();
    let mut st = State { index: FxMap::default(), verts: Vec::new() };
    let mut polys = PolyList::new();
    let mut quad_of: Vec<(i32, i32)> = Vec::new();
    let ni = n as i32;
    for j in 0..ni {
        for i in 0..ni {
            let (a, b, c, d) = ((i, j), (i + 1, j), (i + 1, j + 1), (i, j + 1));
            for (half, tri) in [[a, b, c], [a, c, d]].into_iter().enumerate() {
                let ys = [y(tri[0].0, tri[0].1), y(tri[1].0, tri[1].1), y(tri[2].0, tri[2].1)];
                let (maxy, miny) = (ys.iter().cloned().fold(f64::NEG_INFINITY, f64::max), ys.iter().cloned().fold(f64::INFINITY, f64::min));
                if maxy < floor || inp.gone.is_some_and(|g| g[half][(j * ni + i) as usize] != 0) {
                    continue;
                }
                // slope of the full triangle
                let p: Vec<[f64; 3]> = tri.iter().map(|q| [gx[q.0 as usize], y(q.0, q.1), gz[q.1 as usize]]).collect();
                let u = [p[1][0] - p[0][0], p[1][1] - p[0][1], p[1][2] - p[0][2]];
                let v = [p[2][0] - p[0][0], p[2][1] - p[0][1], p[2][2] - p[0][2]];
                let nrm = [u[1] * v[2] - u[2] * v[1], u[2] * v[0] - u[0] * v[2], u[0] * v[1] - u[1] * v[0]];
                // sum() of numpy float64 items: plain left to right
                if nrm[1].abs() < cos_max * (nrm[0] * nrm[0] + nrm[1] * nrm[1] + nrm[2] * nrm[2]).sqrt() {
                    continue;
                }
                if !cand.is_empty() && miny >= floor {
                    let xz: Vec<[f64; 2]> = tri.iter().map(|q| [gx[q.0 as usize], gz[q.1 as usize]]).collect();
                    let (txmin, txmax) = (xz.iter().map(|t| t[0]).fold(f64::INFINITY, f64::min), xz.iter().map(|t| t[0]).fold(f64::NEG_INFINITY, f64::max));
                    let (tzmin, tzmax) = (xz.iter().map(|t| t[1]).fold(f64::INFINITY, f64::min), xz.iter().map(|t| t[1]).fold(f64::NEG_INFINITY, f64::max));
                    let hit: Vec<usize> = cand
                        .iter()
                        .cloned()
                        .filter(|&r| {
                            let [mnx, mnz, mxx, mxz] = inp.rects[r].bounds();
                            mnx < txmax && mxx > txmin && mnz < tzmax && mxz > tzmin
                        })
                        .collect();
                    let mut pieces = None;
                    if !hit.is_empty() {
                        let t3: [KP; 3] = [(Key::G(tri[0].0, tri[0].1), xz[0]), (Key::G(tri[1].0, tri[1].1), xz[1]), (Key::G(tri[2].0, tri[2].1), xz[2])];
                        pieces = subtract_rects(&t3, inp.rects, &hit)?;
                    }
                    if let Some(pieces) = pieces {
                        for t3 in &pieces {
                            let poly: Vec<u32> = t3.iter().map(|(k, q)| st.cut_vertex(k, *q, &tri, &p, &gx, &gz, &y)).collect();
                            let pts: Vec<[f64; 3]> = poly.iter().map(|&v| st.verts[v as usize]).collect();
                            if crate::maketile::polygon_area_xz(&pts).abs() < 1e-3 {
                                continue;
                            }
                            polys.push(&poly);
                            quad_of.push((i, j));
                            if stop_at_first {
                                return Ok(st.finish(polys, quad_of));
                            }
                        }
                        continue;
                    }
                }
                let mut poly: Vec<u32> = Vec::new();
                for k in 0..3 {
                    let (pp, qq) = (tri[k], tri[(k + 1) % 3]);
                    let (yp, yq) = (y(pp.0, pp.1), y(qq.0, qq.1));
                    if yp >= floor {
                        poly.push(st.gv(pp.0, pp.1, &gx, &gz, &y));
                    }
                    if (yp >= floor) != (yq >= floor) {
                        poly.push(st.cut(pp, qq, floor, &gx, &gz, &y));
                    }
                }
                // poly = [v for k, v in enumerate(poly) if v != poly[k - 1]]
                let len = poly.len();
                let poly: Vec<u32> = (0..len).filter(|&k| poly[k] != poly[(k + len - 1) % len]).map(|k| poly[k]).collect();
                if poly.len() < 3 {
                    continue;
                }
                let pts: Vec<[f64; 3]> = poly.iter().map(|&v| st.verts[v as usize]).collect();
                if crate::maketile::polygon_area_xz(&pts).abs() < 1e-3 {
                    continue; // sliver at a vertex touching the water line
                }
                polys.push(&poly);
                quad_of.push((i, j));
                if stop_at_first {
                    return Ok(st.finish(polys, quad_of));
                }
            }
        }
    }
    Ok(st.finish(polys, quad_of))
}

/// One footprint's window of the 8 m lattice for `cut_failures`: the (ni + 1) x (nj + 1) heights of lattice nodes i0 .. i0 + ni, j0 .. j0 + nj, row j = z.
pub struct CutGrid<'a> {
    pub i0: i64,
    pub j0: i64,
    pub ni: usize,
    pub nj: usize,
    pub y: &'a [f64],
}

/// What `navmesh_gen.settle_cuts` asks of the cutter: the indices of the cuts `subtract_rects` refuses somewhere, over the triangles of every footprint's own lattice window (`None` for
/// an absorbed footprint), with terrain_polys' floor and slope tests. A rectangle whose edge runs through a grid vertex gives an odd number of crossings and the kernel refuses it.
pub fn cut_failures(cuts: &[Cut], grids: &[Option<CutGrid>], origin: (f64, f64), step: f64, max_slope: f64, floor: f64) -> Vec<bool> {
    let cos_max = cos(max_slope * (std::f64::consts::PI / 180.0));
    let bounds: Vec<[f64; 4]> = cuts.iter().map(Cut::bounds).collect();
    let mut bad = vec![false; cuts.len()];
    for g in grids.iter().flatten() {
        let gx: Vec<f64> = (0..=g.ni as i64).map(|i| origin.0 + (g.i0 + i) as f64 * step).collect();
        let gz: Vec<f64> = (0..=g.nj as i64).map(|j| origin.1 + (g.j0 + j) as f64 * step).collect();
        let n1 = g.ni + 1;
        let y = |i: i32, j: i32| g.y[j as usize * n1 + i as usize];
        for j in 0..g.nj as i32 {
            for i in 0..g.ni as i32 {
                let (a, b, c, d) = ((i, j), (i + 1, j), (i + 1, j + 1), (i, j + 1));
                for tri in [[a, b, c], [a, c, d]] {
                    if tri.iter().map(|q| y(q.0, q.1)).fold(f64::INFINITY, f64::min) < floor {
                        continue;
                    }
                    let p: Vec<[f64; 3]> = tri.iter().map(|q| [gx[q.0 as usize], y(q.0, q.1), gz[q.1 as usize]]).collect();
                    let u = [p[1][0] - p[0][0], p[1][1] - p[0][1], p[1][2] - p[0][2]];
                    let v = [p[2][0] - p[0][0], p[2][1] - p[0][1], p[2][2] - p[0][2]];
                    let nrm = [u[1] * v[2] - u[2] * v[1], u[2] * v[0] - u[0] * v[2], u[0] * v[1] - u[1] * v[0]];
                    if nrm[1].abs() < cos_max * (nrm[0] * nrm[0] + nrm[1] * nrm[1] + nrm[2] * nrm[2]).sqrt() {
                        continue;
                    }
                    let xz: Vec<[f64; 2]> = tri.iter().map(|q| [gx[q.0 as usize], gz[q.1 as usize]]).collect();
                    let (tx0, tx1) = (xz.iter().map(|t| t[0]).fold(f64::INFINITY, f64::min), xz.iter().map(|t| t[0]).fold(f64::NEG_INFINITY, f64::max));
                    let (tz0, tz1) = (xz.iter().map(|t| t[1]).fold(f64::INFINITY, f64::min), xz.iter().map(|t| t[1]).fold(f64::NEG_INFINITY, f64::max));
                    let hit: Vec<usize> = (0..cuts.len()).filter(|&r| bounds[r][0] < tx1 && bounds[r][2] > tx0 && bounds[r][1] < tz1 && bounds[r][3] > tz0).collect();
                    if hit.is_empty() {
                        continue;
                    }
                    let t3: [KP; 3] = [(Key::G(tri[0].0, tri[0].1), xz[0]), (Key::G(tri[1].0, tri[1].1), xz[1]), (Key::G(tri[2].0, tri[2].1), xz[2])];
                    if subtract_rects(&t3, cuts, &hit).is_err() {
                        for r in hit {
                            bad[r] = true;
                        }
                    }
                }
            }
        }
    }
    bad
}

struct State {
    index: FxMap<Key, u32>,
    verts: Vec<[f64; 3]>,
}

impl State {
    fn gv(&mut self, i: i32, j: i32, gx: &[f64], gz: &[f64], y: &dyn Fn(i32, i32) -> f64) -> u32 {
        let k = Key::G(i, j);
        if let Some(&v) = self.index.get(&k) {
            return v;
        }
        let v = self.verts.len() as u32;
        self.verts.push([gx[i as usize], y(i, j), gz[j as usize]]);
        self.index.insert(k, v);
        v
    }

    /// Crossing of the water line on grid edge p-q (canonical order: the same point from both sides).
    fn cut(&mut self, p: (i32, i32), q: (i32, i32), floor: f64, gx: &[f64], gz: &[f64], y: &dyn Fn(i32, i32) -> f64) -> u32 {
        let (p, q) = (p.min(q), p.max(q));
        let k = Key::W(p.0, p.1, q.0, q.1);
        if let Some(&v) = self.index.get(&k) {
            return v;
        }
        let (ya, yb) = (y(p.0, p.1), y(q.0, q.1));
        let t = (floor - ya) / (yb - ya);
        let v = self.verts.len() as u32;
        self.verts.push([gx[p.0 as usize] + t * (gx[q.0 as usize] - gx[p.0 as usize]), floor, gz[p.1 as usize] + t * (gz[q.1 as usize] - gz[p.1 as usize])]);
        self.index.insert(k, v);
        v
    }

    /// Vertex for a footprint cut key: a grid vertex, a crossing on a grid edge (Y linear along the edge, the same from both triangles) or a rectangle
    /// corner (Y on the triangle's plane).
    #[allow(clippy::too_many_arguments)]
    fn cut_vertex(&mut self, k: &Key, q: [f64; 2], _tri: &[(i32, i32); 3], p: &[[f64; 3]], gx: &[f64], gz: &[f64], y: &dyn Fn(i32, i32) -> f64) -> u32 {
        if let Key::G(i, j) = k {
            return self.gv(*i, *j, gx, gz, y);
        }
        if let Some(&v) = self.index.get(k) {
            return v;
        }
        let yy = match k {
            Key::X(e, _, _) if matches!((&e.0, &e.1), (Key::G(..), Key::G(..))) => {
                let (Key::G(i0, j0), Key::G(i1, j1)) = (&e.0, &e.1) else { unreachable!() };
                let (a, b) = ([gx[*i0 as usize], gz[*j0 as usize]], [gx[*i1 as usize], gz[*j1 as usize]]);
                let t = hypot2(q[0] - a[0], q[1] - a[1]) / hypot2(b[0] - a[0], b[1] - a[1]);
                y(*i0, *j0) + t * (y(*i1, *j1) - y(*i0, *j0))
            }
            _ => {
                let ((x0, y0, z0), (x1, y1, z1), (x2, y2, z2)) = ((p[0][0], p[0][1], p[0][2]), (p[1][0], p[1][1], p[1][2]), (p[2][0], p[2][1], p[2][2]));
                let d = (x1 - x0) * (z2 - z0) - (x2 - x0) * (z1 - z0);
                let u = ((q[0] - x0) * (z2 - z0) - (x2 - x0) * (q[1] - z0)) / d;
                let v = ((x1 - x0) * (q[1] - z0) - (q[0] - x0) * (z1 - z0)) / d;
                y0 + u * (y1 - y0) + v * (y2 - y0)
            }
        };
        let v = self.verts.len() as u32;
        self.verts.push([q[0], yy, q[1]]);
        self.index.insert(k.clone(), v);
        v
    }

    /// Drop the unused vertices (clip points of dropped slivers), keep creation order.
    fn finish(self, polys: PolyList, quad_of: Vec<(i32, i32)>) -> TileGeometry {
        let mut used = vec![false; self.verts.len()];
        for &v in &polys.idx {
            used[v as usize] = true;
        }
        let mut remap = vec![u32::MAX; self.verts.len()];
        let mut verts = Vec::new();
        for (v, &u) in used.iter().enumerate() {
            if u {
                remap[v] = verts.len() as u32;
                verts.push(self.verts[v]);
            }
        }
        let polys = PolyList { start: polys.start, idx: polys.idx.iter().map(|&v| remap[v as usize]).collect() };
        TileGeometry { verts, polys, quad_of }
    }
}
