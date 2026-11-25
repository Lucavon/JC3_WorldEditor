//! S3D on vanilla land (`build/s3d/board/b-vanilla-sculpt-plan.md`): the control mesh that replaces a hole cut into a vanilla LOD 9 patch around a 3D sculpt.
//!
//! * **Inner box** B: the sculpt quads' extent + one cell, snapped to the patch's 4 m lattice. `sculpt::FINE` keeps every quad there a 4 m quad, so the
//!   mesher's quads inside B ([`patch_mesh`](crate::patch_mesh) over the layer's ground and solid) tile B exactly and their boundary is B's lattice loop.
//! * **Band**: the polygon between vanilla's hole loop (the caller cuts whole vanilla quad groups, see `kern/src/vanilla.rs`) and B's loop, triangulated
//!   (bridge + ear clipping + Delaunay flips that keep both loops). Each triangle is a **sliver quad** (00, 10, 01, 11) = (X, Z, X, Y): the real triangle
//!   (X, Y, Z) faces up, the other one (X, X, Y) has no area in 3-D (as vanilla's slivers) and holds displacement 0. A triangle's loop edges sit on its
//!   two axis edges, the row (t = 0, X -> Z) and the column (s = max, Z -> Y), so their texels can be copied from the neighbour across.
//! * **Tiles**: a band triangle on vanilla's loop takes that edge's step count (vanilla's own tile), one on B's loop the lattice quad's tile; the rest
//!   by length. Every edge that is not a loop edge stays straight (displacement 0), so two sides with different step counts still meet on one line.

use crate::{patch_mesh, MeshParams, Patch};
use jc3_core::{ControlMesh, ControlQuad, ControlVertex, HeightSampler, KernelError};
use jc3_surface::{vert_pos, V3};
use std::collections::HashMap;

/// The lattice cell (m).
pub const CELL: f64 = 4.0;
/// How far around the sculpt quads B reaches (m), before snapping: one cell. B then stays within `sculpt::FINE` of the change.
pub const REACH: f64 = 4.0;
/// The shortest texel step a band triangle's free edges may have (m): `MIN_TEXEL_SPACING`.
pub const MIN_STEP: f64 = 1.33;
/// The texel step the free band triangles aim for (m): vanilla's ~2.1 m.
pub const AIM_STEP: f64 = 2.2;

fn refuse(m: String) -> KernelError {
    KernelError::Refused(m)
}

/// What constrains one axis edge of a band quad.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Edge {
    /// Not a loop edge: straight (displacement 0 along it).
    Straight,
    /// No neighbour to agree with but a quad of the same kind solved the same way (a lattice quad's edge to another lattice quad or inside it).
    Free,
    /// Vanilla's loop edge `i` (`outer[i] -> outer[i + 1]`), copied from the kept quad.
    Outer(usize),
    /// B's loop edge, shared with lattice quad `k` of the fill mesh.
    Lattice(usize),
}

/// One band triangle as a sliver quad of the fill mesh.
#[derive(Clone, Debug)]
pub struct Band {
    /// The quad in `Fill::cm`.
    pub k: usize,
    /// The row (t = 0, from X at s = 0 to Z at s = max) and the column (s = max, from Z at t = 0 to Y at t = max).
    pub row: Edge,
    pub col: Edge,
}

/// The fill of one hole.
#[derive(Clone, Debug)]
pub struct Fill {
    /// The mesher's sculpt quads first (`n_sculpt`), then the 4 m ground lattice (`lattice`), then one sliver quad per strip triangle (`band`).
    pub cm: ControlMesh,
    pub n_sculpt: usize,
    /// The ground lattice quads and what each of their edges (row t = 0, column s = max, row t = max, column s = 0) must agree with: a sculpt quad
    /// (`Edge::Lattice(k)`, its pass-1 texels) or nothing (`Edge::Free`).
    pub lattice: Vec<(usize, [Edge; 4])>,
    pub band: Vec<Band>,
    /// The fill mesh's vertex of each loop vertex (vanilla's and the T vertices).
    pub outer_vid: Vec<u32>,
    /// The lattice region's box (world x0, z0, x1, z1).
    pub inner: [f64; 4],
    /// The T vertices on the coarse blocks' edges: (vertex, block quad, the block tile's texel s, t that shows it). `lattice` lists the blocks first,
    /// larger first, so a block's T vertices get their value before any quad that uses them.
    pub tpoints: Vec<(u32, usize, usize, usize)>,
}

/// Vanilla's hole loop: its vertices (raw, as `Vertices2` holds them) in loop order and the texel steps of each edge `i -> i + 1`.
pub struct Outer {
    pub verts: Vec<ControlVertex>,
    pub steps: Vec<u32>,
}

/// The tile of a band triangle without loop edges: the texel step aims at `AIM_STEP` along its longest edge, but no edge may get one under `MIN_STEP`.
fn free_tile(lens: &[f64; 3]) -> u32 {
    let (longest, shortest) = (lens.iter().cloned().fold(0.0, f64::max), lens.iter().cloned().fold(f64::INFINITY, f64::min));
    let aim = *[3u32, 5, 9, 17].iter().find(|&&t| longest / (t - 1) as f64 <= AIM_STEP).unwrap_or(&17);
    *[17u32, 9, 5, 3].iter().find(|&&t| t <= aim && shortest / (t - 1) as f64 >= MIN_STEP - 1e-6).unwrap_or(&3)
}

/// B for a mesh: the extent of its sculpt quads + `REACH`, snapped outward to the 4 m lattice of the patch. None: no sculpt quad.
pub fn inner_box(cm: &ControlMesh) -> Option<[f64; 4]> {
    let lod = cm.lod as u32;
    let mut b = [f64::INFINITY, f64::INFINITY, f64::NEG_INFINITY, f64::NEG_INFINITY];
    for (k, q) in cm.quads.iter().enumerate() {
        if !cm.is_solid(k) {
            continue;
        }
        for &v in &q.v {
            let p = vert_pos(&cm.verts[v as usize], lod);
            b = [b[0].min(p[0]), b[1].min(p[2]), b[2].max(p[0]), b[3].max(p[2])];
        }
    }
    if !b[0].is_finite() {
        return None;
    }
    // local -> lattice lines -> world
    let lo = |v: f64| ((v - REACH) / CELL).floor() * CELL;
    let hi = |v: f64| ((v + REACH) / CELL).ceil() * CELL;
    let mut bw = [lo(b[0]) + cm.ox, lo(b[1]) + cm.oz, hi(b[2]) + cm.ox, hi(b[3]) + cm.oz];
    // grow it over every quad that straddles it, so that its sides run along quad edges (the adaptive mesh's quads there may be 8 m and more)
    let boxes: Vec<[f64; 4]> = cm
        .quads
        .iter()
        .map(|q| {
            let mut r = [f64::INFINITY, f64::INFINITY, f64::NEG_INFINITY, f64::NEG_INFINITY];
            for &v in &q.v {
                let p = vert_pos(&cm.verts[v as usize], lod);
                r = [r[0].min(p[0] + cm.ox), r[1].min(p[2] + cm.oz), r[2].max(p[0] + cm.ox), r[3].max(p[2] + cm.oz)];
            }
            r
        })
        .collect();
    let e = 1e-3;
    loop {
        let mut grown = false;
        for r in &boxes {
            let meets = r[0] < bw[2] - e && r[2] > bw[0] + e && r[1] < bw[3] - e && r[3] > bw[1] + e;
            let within = r[0] >= bw[0] - e && r[2] <= bw[2] + e && r[1] >= bw[1] - e && r[3] <= bw[3] + e;
            if meets && !within {
                bw = [bw[0].min(r[0]), bw[1].min(r[1]), bw[2].max(r[2]), bw[3].max(r[3])];
                grown = true;
            }
        }
        if !grown {
            break;
        }
    }
    Some(bw)
}

/// 2 x the signed area of (a, b, c) in X / Z (counter-clockwise with X right, Z up: positive).
#[inline]
fn area2(a: [f64; 2], b: [f64; 2], c: [f64; 2]) -> f64 {
    (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])
}

fn poly_area2(p: &[[f64; 2]]) -> f64 {
    (0..p.len()).map(|i| area2([0.0, 0.0], p[i], p[(i + 1) % p.len()])).sum()
}

fn inside(p: &[[f64; 2]], q: [f64; 2]) -> bool {
    let mut c = false;
    let n = p.len();
    for i in 0..n {
        let (a, b) = (p[i], p[(i + 1) % n]);
        if (a[1] > q[1]) != (b[1] > q[1]) && q[0] < (b[0] - a[0]) * (q[1] - a[1]) / (b[1] - a[1]) + a[0] {
            c = !c;
        }
    }
    c
}

/// Triangulates the thin ring between `outer` and the hole `inner` (both closed, any orientation) in X / Z by zipping the two loops together (each
/// triangle one loop edge and a vertex of the other loop; at each step the shorter new leg, as two-contour stitching does). Returns triangles of
/// indices into `outer ++ inner`, counter-clockwise. `ok(a, b, c)` may forbid a triangle (the other choice is taken; a dead end refuses).
pub fn zipper(outer: &[[f64; 2]], inner: &[[f64; 2]], ok: &dyn Fn(usize, usize, usize) -> bool) -> Result<Vec<[usize; 3]>, KernelError> {
    let no = outer.len();
    let pts: Vec<[f64; 2]> = outer.iter().chain(inner.iter()).copied().collect();
    let mut o: Vec<usize> = (0..no).collect();
    if poly_area2(outer) < 0.0 {
        o.reverse();
    }
    let mut h: Vec<usize> = (no..pts.len()).collect();
    if poly_area2(inner) < 0.0 {
        h.reverse();
    }
    let d2 = |a: usize, b: usize| (pts[a][0] - pts[b][0]).powi(2) + (pts[a][1] - pts[b][1]).powi(2);
    // start at the closest pair
    let (mut i0, mut j0, mut best) = (0usize, 0usize, f64::INFINITY);
    for (i, &a) in o.iter().enumerate() {
        for (j, &b) in h.iter().enumerate() {
            if d2(a, b) < best {
                best = d2(a, b);
                (i0, j0) = (i, j);
            }
        }
    }
    let (n_o, n_h) = (o.len(), h.len());
    let at_o = |k: usize| o[(i0 + k) % n_o];
    let at_h = |k: usize| h[(j0 + k) % n_h];
    // the triangle of each move, wound counter-clockwise, when it is allowed (a positive area and `ok`)
    let tri_o = |i: usize, j: usize| -> Option<[usize; 3]> {
        let t = [at_o(i), at_o(i + 1), at_h(j)];
        (area2(pts[t[0]], pts[t[1]], pts[t[2]]) > 1e-6 && ok(t[0], t[1], t[2])).then_some(t)
    };
    let tri_h = |i: usize, j: usize| -> Option<[usize; 3]> {
        let t = [at_o(i), at_h(j + 1), at_h(j)];
        (area2(pts[t[0]], pts[t[1]], pts[t[2]]) > 1e-6 && ok(t[0], t[1], t[2])).then_some(t)
    };
    // the cheapest path from (0, 0) to (n_o, n_h): advancing the outer loop adds the leg O_i+1 - H_j, the inner one O_i - H_j+1 (the classic optimal
    // stitching of two contours; every triangle one loop edge, the legs as short as the pair of loops allows)
    // a leg past `MAX_STRIP_EDGE` costs `LONG_LEG_COST` times its excess: such a leg only where no short one reaches (the tip of a hole spike
    // narrower than two pieces, on a knife ridge), and the fewest of them there
    let leg = |l: f64| l + LONG_LEG_COST * (l - MAX_STRIP_EDGE).max(0.0);
    let w = n_h + 1;
    let mut cost = vec![f64::INFINITY; (n_o + 1) * w];
    let mut from = vec![0u8; (n_o + 1) * w]; // 1: came by an outer move, 2: by an inner move
    cost[0] = 0.0;
    for i in 0..=n_o {
        for j in 0..=n_h {
            let c = cost[i * w + j];
            if !c.is_finite() {
                continue;
            }
            if i < n_o && tri_o(i, j).is_some() {
                let nc = c + leg(d2(at_o(i + 1), at_h(j)).sqrt());
                if nc < cost[(i + 1) * w + j] {
                    cost[(i + 1) * w + j] = nc;
                    from[(i + 1) * w + j] = 1;
                }
            }
            if j < n_h && tri_h(i, j).is_some() {
                let nc = c + leg(d2(at_o(i), at_h(j + 1)).sqrt());
                if nc < cost[i * w + j + 1] {
                    cost[i * w + j + 1] = nc;
                    from[i * w + j + 1] = 2;
                }
            }
        }
    }
    if !cost[n_o * w + n_h].is_finite() {
        // where the cheapest partial paths stop: the furthest reachable state
        let (mut bi, mut bj) = (0usize, 0usize);
        for i in 0..=n_o {
            for j in 0..=n_h {
                if cost[i * w + j].is_finite() && i + j > bi + bj {
                    (bi, bj) = (i, j);
                }
            }
        }
        return Err(refuse(format!("vanilla sculpt: the strip cannot be zipped near ({:.0}, {:.0})", pts[at_o(bi)][0], pts[at_o(bi)][1])));
    }
    let (mut i, mut j) = (n_o, n_h);
    let mut tris = Vec::with_capacity(n_o + n_h);
    while i > 0 || j > 0 {
        match from[i * w + j] {
            1 => {
                i -= 1;
                tris.push(tri_o(i, j).unwrap());
            }
            2 => {
                j -= 1;
                tris.push(tri_h(i, j).unwrap());
            }
            _ => return Err(KernelError::BadInput("vanilla sculpt: the strip's path is broken".into())),
        }
    }
    tris.reverse();
    Ok(tris)
}

/// The longest edge a strip piece should have across the ground (X / Z, m): the strip is a few metres wide and meets 4 m lattice edges and ~4 m loop
/// pieces. Longer legs (up to `MAX_LEG`) cost `LONG_LEG_COST` per metre over it in the zipper: only a hole spike too narrow for the lattice needs them.
pub const MAX_STRIP_EDGE: f64 = 24.0;
/// The longest leg a strip piece may have at all (X / Z, m).
pub const MAX_LEG: f64 = 64.0;
/// The zipper's cost per metre of a leg past `MAX_STRIP_EDGE` (beside its length).
pub const LONG_LEG_COST: f64 = 20.0;
/// The largest coarse ground block, in 4 m cells per side (8: 32 m on a 17-texel tile, as vanilla's own quads); then 16, 8 m.
pub const BLOCK_MAX: i64 = 8;
/// How far inside vanilla's loop the ground lattice stops (m): the strip between keeps 2-step pieces at the 1.33 m texel step (legs >= 2.66 m).
pub const MARGIN: f64 = 3.0;

fn seg_dist(p: [f64; 2], a: [f64; 2], b: [f64; 2]) -> f64 {
    let (dx, dz) = (b[0] - a[0], b[1] - a[1]);
    let l2 = dx * dx + dz * dz;
    let t = if l2 > 0.0 { (((p[0] - a[0]) * dx + (p[1] - a[1]) * dz) / l2).clamp(0.0, 1.0) } else { 0.0 };
    ((p[0] - a[0] - t * dx).powi(2) + (p[1] - a[1] - t * dz).powi(2)).sqrt()
}

/// The fill of the hole whose loop is `outer` (vanilla's vertices with T vertices every few texel steps): the mesher's sculpt quads of `cm`, a 4 m ground
/// lattice over the rest of the hole (`MARGIN` inside the loop; its vertices on `ground`, vanilla's own 3-D surface, the heightmap where it has none) and
/// the strip between the lattice's staircase and the loop.
pub fn fill(cm: &ControlMesh, h: &HeightSampler<'_>, ground: Option<&jc3_core::trisurf::TriSurface>, outer: &Outer) -> Result<Fill, KernelError> {
    let lod = cm.lod as u32;
    let name = format!("patch {}_{}_{}", cm.lod, cm.px, cm.pz);
    let pw = |v: &ControlVertex| {
        let p = vert_pos(v, lod);
        [p[0] + cm.ox, p[1], p[2] + cm.oz]
    };
    let lp: Vec<[f64; 2]> = outer.verts.iter().map(|v| {
        let p = pw(v);
        [p[0], p[2]]
    }).collect();
    let nl = lp.len();
    let near_loop = |q: [f64; 2]| (0..nl).map(|i| seg_dist(q, lp[i], lp[(i + 1) % nl])).fold(f64::INFINITY, f64::min);
    let (mut bx0, mut bz0, mut bx1, mut bz1) = (f64::INFINITY, f64::INFINITY, f64::NEG_INFINITY, f64::NEG_INFINITY);
    for q in &lp {
        bx0 = bx0.min(q[0]);
        bz0 = bz0.min(q[1]);
        bx1 = bx1.max(q[0]);
        bz1 = bz1.max(q[1]);
    }
    let gi = |x: f64| ((x - cm.ox) / CELL).floor() as i64;
    let gj = |z: f64| ((z - cm.oz) / CELL).floor() as i64;
    let corner = |i: i64, j: i64| [cm.ox + CELL * i as f64, cm.oz + CELL * j as f64];
    // the cells the mesher's height-field quads cover (a sculpt cell has none: `sculpt_mesh` removed them)
    let mut covered: std::collections::HashSet<(i64, i64)> = std::collections::HashSet::new();
    for (k, q) in cm.quads.iter().enumerate() {
        if cm.is_solid(k) {
            continue;
        }
        let ps: Vec<V3> = q.v.iter().map(|&v| pw(&cm.verts[v as usize])).collect();
        let (x0, x1) = (ps.iter().map(|p| p[0]).fold(f64::INFINITY, f64::min), ps.iter().map(|p| p[0]).fold(f64::NEG_INFINITY, f64::max));
        let (z0, z1) = (ps.iter().map(|p| p[2]).fold(f64::INFINITY, f64::min), ps.iter().map(|p| p[2]).fold(f64::NEG_INFINITY, f64::max));
        if x1 < bx0 || x0 > bx1 || z1 < bz0 || z0 > bz1 {
            continue;
        }
        for i in gi(x0 + 0.5)..=gi(x1 - 0.5) {
            for j in gj(z0 + 0.5)..=gj(z1 - 0.5) {
                covered.insert((i, j));
            }
        }
    }
    // the cells of the hole: inside the loop with all four corners MARGIN from it
    let mut cells: std::collections::HashSet<(i64, i64)> = std::collections::HashSet::new();
    let mut sculpt_cells = 0usize;
    for i in gi(bx0)..=gi(bx1) {
        for j in gj(bz0)..=gj(bz1) {
            let cs = [corner(i, j), corner(i + 1, j), corner(i, j + 1), corner(i + 1, j + 1)];
            let ctr = [cs[0][0] + CELL / 2.0, cs[0][1] + CELL / 2.0];
            if !inside(&lp, ctr) {
                continue;
            }
            let ok = cs.iter().all(|&c| inside(&lp, c) && near_loop(c) >= MARGIN);
            if !covered.contains(&(i, j)) {
                // a sculpt cell: the sculpt quads fill it; it must lie inside the lattice region
                if !ok {
                    return Err(refuse(format!("{name}: the 3D sculpt reaches within {MARGIN} m of the hole's loop at ({:.0}, {:.0})", ctr[0], ctr[1])));
                }
                sculpt_cells += 1;
            }
            if ok {
                cells.insert((i, j));
            }
        }
    }
    if sculpt_cells == 0 {
        return Err(refuse(format!("{name}: no sculpt cell inside the hole")));
    }
    // no pinch: where two region cells meet at a corner only (diagonally), the lattice cell with fewer neighbours in the region goes (a sculpt cell
    // never: then the sculpt reaches the region's edge)
    for _round in 0..64 {
        let mut drop: Option<(i64, i64)> = None;
        let mut ks: Vec<(i64, i64)> = cells.iter().copied().collect();
        ks.sort_unstable();
        'find: for &(i, j) in &ks {
            for (di, dj) in [(1i64, 1i64), (1, -1)] {
                let (a, b) = ((i, j), (i + di, j + dj));
                let (c1, c2) = ((i + di, j), (i, j + dj));
                if cells.contains(&b) && !cells.contains(&c1) && !cells.contains(&c2) {
                    let nb = |c: (i64, i64)| [(1i64, 0i64), (-1, 0), (0, 1), (0, -1)].iter().filter(|d| cells.contains(&(c.0 + d.0, c.1 + d.1))).count();
                    let cand: Vec<(i64, i64)> = [a, b].into_iter().filter(|c| covered.contains(c)).collect();
                    let Some(&pick) = cand.iter().min_by_key(|c| (nb(**c), **c)) else {
                        return Err(refuse(format!("{name}: the 3D sculpt's cells touch the hole's edge corner to corner")));
                    };
                    drop = Some(pick);
                    break 'find;
                }
            }
        }
        match drop {
            Some(c) => {
                cells.remove(&c);
            }
            None => break,
        }
    }
    // the fill mesh: the sculpt quads with their vertices renumbered; their lattice-point vertices (the ring) are the lattice's too
    let mut f = ControlMesh { lod: cm.lod, px: cm.px, pz: cm.pz, size: cm.size, ox: cm.ox, oz: cm.oz, ..Default::default() };
    let mut vmap: HashMap<u32, u32> = HashMap::new();
    let mut lat: HashMap<(i64, i64), u32> = HashMap::new();
    let on_lattice = |p: V3| {
        let (a, b) = ((p[0] - cm.ox) / CELL, (p[2] - cm.oz) / CELL);
        ((a - a.round()).abs() < 1e-3 && (b - b.round()).abs() < 1e-3).then(|| (a.round() as i64, b.round() as i64))
    };
    for k in (0..cm.quads.len()).filter(|&k| cm.is_solid(k)) {
        let q = &cm.quads[k];
        let mut v4 = [0u32; 4];
        for c in 0..4 {
            let v = q.v[c];
            v4[c] = *vmap.entry(v).or_insert_with(|| {
                f.verts.push(cm.verts[v as usize]);
                f.verts.len() as u32 - 1
            });
            if let Some(l) = on_lattice(pw(&cm.verts[v as usize])) {
                lat.entry(l).or_insert(v4[c]);
            }
        }
        f.quads.push(ControlQuad { v: v4, ..q.clone() });
        f.solid.push(true);
    }
    let n_sculpt = f.quads.len();
    // coarse ground blocks (atlas: a 4 m quad on a 3-texel tile costs ~3x vanilla's texels per m2; 8 m on 5 and 16 m on 9 texels keep the 2 m texel
    // step at about half and a third of that): aligned s x s cells of the ground lattice whose ring of one cell is ground lattice too, so a block
    // never meets a sculpt quad or the strip (those stay 4 m: same tiles on shared edges). Largest first.
    let ground_cell = |c: &(i64, i64)| cells.contains(c) && covered.contains(c);
    let mut in_block: std::collections::HashSet<(i64, i64)> = std::collections::HashSet::new();
    let mut blocks: Vec<(i64, i64, i64)> = Vec::new();
    {
        let mut ks: Vec<(i64, i64)> = cells.iter().copied().filter(|c| covered.contains(c)).collect();
        ks.sort_unstable();
        for s in std::iter::successors(Some(BLOCK_MAX), |&s| (s > 2).then_some(s / 2)) {
            for &(i, j) in &ks {
                if i.rem_euclid(s) != 0 || j.rem_euclid(s) != 0 {
                    continue;
                }
                let inner_ok = (i..i + s).all(|a| (j..j + s).all(|b| ground_cell(&(a, b)) && !in_block.contains(&(a, b))));
                let ring_ok = (i - 1..=i + s).all(|a| (j - 1..=j + s).all(|b| ground_cell(&(a, b))));
                if inner_ok && ring_ok {
                    blocks.push((i, j, s));
                    for a in i..i + s {
                        for b in j..j + s {
                            in_block.insert((a, b));
                        }
                    }
                }
            }
        }
    }
    // the lattice points strictly inside a block's edge (largest block first): T vertices on that edge's base line, at its texel steps
    let mut on_edge: HashMap<(i64, i64), ((i64, i64), (i64, i64), i64, i64)> = HashMap::new();
    for &(bi, bj, s) in &blocks {
        for (a, b) in [((bi, bj), (bi + s, bj)), ((bi, bj + s), (bi + s, bj + s)), ((bi, bj), (bi, bj + s)), ((bi + s, bj), (bi + s, bj + s))] {
            for k in 1..s {
                on_edge.entry((a.0 + (b.0 - a.0) * k / s, a.1 + (b.1 - a.1) * k / s)).or_insert((a, b, k, s));
            }
        }
    }
    // a lattice point's vertex: vanilla's surface straight above / below the heightmap's ground (the hit nearest to it), its normal as the direction;
    // on a block's edge, the point of that edge's base line (X / Z on the lattice, height and direction interpolated) so the block's own texels show it
    let (off, rng, div) = jc3_surface::xz_pack(lod);
    let qxz = |v: f64| ((v - off) * div / rng).round_ties_even() as i32;
    let dn = |c: f64| c.clamp(-1.0, 1.0).mul_add(127.0, 0.0).round_ties_even() as i8;
    let mut point = |i: i64, j: i64, f: &mut ControlMesh| -> u32 {
        if let Some(&v) = lat.get(&(i, j)) {
            return v;
        }
        let c = corner(i, j);
        let (lx, lz) = (c[0] - cm.ox, c[1] - cm.oz);
        let cv = match on_edge.get(&(i, j)) {
            Some(&(a, b, k, s)) => {
                // its edge's corners exist already: blocks are made corners first, larger blocks first
                let (va, vb) = (f.verts[lat[&a] as usize], f.verts[lat[&b] as usize]);
                let u = k as f64 / s as f64;
                let ld = |x: i8, y: i8| (x as f64 + (y as f64 - x as f64) * u).round_ties_even().clamp(-127.0, 127.0) as i8;
                ControlVertex {
                    xr: qxz(lx),
                    yr: (va.yr as f64 + (vb.yr - va.yr) as f64 * u).round_ties_even() as i32,
                    zr: qxz(lz),
                    dir: [ld(va.dir[0], vb.dir[0]), ld(va.dir[1], vb.dir[1]), ld(va.dir[2], vb.dir[2])],
                }
            }
            None => {
                let g = h.base_height(c[0], c[1]);
                let (y, n) = match ground.and_then(|t| t.ray([lx, g, lz], [0.0, 1.0, 0.0], 80.0)) {
                    Some((t, n)) => (g + t, if n[1] < 0.0 { [-n[0], -n[1], -n[2]] } else { n }),
                    None => (g, [0.0, 1.0, 0.0]),
                };
                ControlVertex { xr: qxz(lx), yr: crate::lattice::yraw(y) as i32, zr: qxz(lz), dir: [dn(n[0]), dn(n[1]), dn(n[2])] }
            }
        };
        f.verts.push(cv);
        let v = f.verts.len() as u32 - 1;
        lat.insert((i, j), v);
        v
    };
    // the ground lattice: blocks (largest first), then one 4 m quad per other hole cell the mesher's height field covered (00, 10, 01, 11 as the
    // mesher's quads); cull keys as the adaptive mesher's (i, j, n) in 2 m units
    let mut lq: HashMap<(i64, i64), usize> = HashMap::new();
    let mut bq: HashMap<(i64, i64, i64), usize> = HashMap::new();
    let mut tpoints: Vec<(u32, usize, usize, usize)> = Vec::new();
    for &(bi, bj, s) in &blocks {
        for (i, j) in [(bi, bj), (bi + s, bj), (bi, bj + s), (bi + s, bj + s)] {
            if !on_edge.contains_key(&(i, j)) {
                point(i, j, &mut f);
            }
        }
    }
    for &(bi, bj, s) in &blocks {
        let v = [point(bi, bj, &mut f), point(bi + s, bj, &mut f), point(bi, bj + s, &mut f), point(bi + s, bj + s, &mut f)];
        let param = [corner(bi, bj), corner(bi + s, bj), corner(bi, bj + s), corner(bi + s, bj + s)];
        let n = 2 * s as i32;
        let (li, lj) = ((bi * 2).clamp(0, 255) as i32, (bj * 2).clamp(0, 255) as i32);
        bq.insert((bi, bj, s), f.quads.len());
        f.quads.push(ControlQuad { v, tile: (n + 1) as u8, cells: vec![(li, lj, n), (li / 8, lj / 8, 8), (li / 16, lj / 16, 16)], leaf: (li, lj, n), param });
        f.solid.push(false);
    }
    let mut keys: Vec<(i64, i64)> = cells.iter().copied().filter(|c| covered.contains(c)).collect();
    keys.sort_unstable();
    let cell_keys: Vec<(i64, i64)> = keys.iter().copied().filter(|c| !in_block.contains(c)).collect();
    for &(i, j) in &cell_keys {
        let v = [point(i, j, &mut f), point(i + 1, j, &mut f), point(i, j + 1, &mut f), point(i + 1, j + 1, &mut f)];
        let param = [corner(i, j), corner(i + 1, j), corner(i, j + 1), corner(i + 1, j + 1)];
        let (li, lj) = ((i * 2).clamp(0, 255) as i32 & !1, (j * 2).clamp(0, 255) as i32 & !1);
        lq.insert((i, j), f.quads.len());
        f.quads.push(ControlQuad { v, tile: 3, cells: vec![(li, lj, 2), (li / 8, lj / 8, 8), (li / 16, lj / 16, 16)], leaf: (li, lj, 2), param });
        f.solid.push(false);
    }
    // what each lattice quad's edges meet: a sculpt quad (copy its texels, take its tile) or another lattice quad / the strip (free)
    let mut sedges: HashMap<(u32, u32), usize> = HashMap::new();
    for k in 0..n_sculpt {
        let v = f.quads[k].v;
        for (a, b) in [(v[0], v[1]), (v[1], v[3]), (v[3], v[2]), (v[2], v[0])] {
            sedges.insert((a.min(b), a.max(b)), k);
        }
    }
    let mut lattice = Vec::with_capacity(keys.len());
    for &(bi, bj, s) in &blocks {
        lattice.push((bq[&(bi, bj, s)], [Edge::Free; 4]));
    }
    for &(i, j) in &cell_keys {
        let k = lq[&(i, j)];
        let v = f.quads[k].v;
        // row t = 0 (00 -> 10), column s = max (10 -> 11), row t = max (01 -> 11), column s = 0 (00 -> 01)
        let es = [(v[0], v[1]), (v[1], v[3]), (v[2], v[3]), (v[0], v[2])];
        let e4: [Edge; 4] = es.map(|(a, b)| sedges.get(&(a.min(b), a.max(b))).map_or(Edge::Free, |&ks| Edge::Lattice(ks)));
        // (it takes its sculpt neighbours' tile, so the shared edge has one texel grid; a 4 m quad on tile 5 has 1 m steps, under the floor: to fix with
        // the shared-edge rule, when a 3-texel quad can meet a larger-tile one without a slit; `vanilla.rs` already resamples nested tiles)
        if let Some(t) = e4.iter().filter_map(|e| if let Edge::Lattice(ks) = e { Some(f.quads[*ks].tile) } else { None }).max() {
            f.quads[k].tile = t;
        }
        lattice.push((k, e4));
    }
    // the region's boundary (lattice and sculpt cells together): cell edges whose cell across is not in it, wound as the cells
    let region = |c: (i64, i64)| cells.contains(&c);
    let mut next: HashMap<u32, (u32, usize)> = HashMap::new();
    for &(i, j) in &cell_keys {
        // (a block's cells never reach the boundary: its ring is ground lattice)
        let k = lq[&(i, j)];
        // counter-clockwise around the cell in (x, z): (i, j) -> (i + 1, j) -> (i + 1, j + 1) -> (i, j + 1)
        let sides = [((i, j), (i + 1, j), (i, j - 1)), ((i + 1, j), (i + 1, j + 1), (i + 1, j)), ((i + 1, j + 1), (i, j + 1), (i, j + 1)), ((i, j + 1), (i, j), (i - 1, j))];
        for (a, b, across) in sides {
            if !region(across) {
                let (va, vb) = (point(a.0, a.1, &mut f), point(b.0, b.1, &mut f));
                if next.insert(va, (vb, k)).is_some() {
                    return Err(refuse(format!("{name}: the ground lattice around the sculpt pinches (one corner on two boundary runs)")));
                }
            }
        }
    }
    let Some(&start) = next.keys().min() else {
        return Err(refuse(format!("{name}: the ground lattice has no boundary")));
    };
    let mut iloop: Vec<(u32, usize)> = vec![];
    let mut v = start;
    loop {
        let Some(&(w, k)) = next.get(&v) else {
            return Err(refuse(format!("{name}: the ground lattice's boundary is not one loop")));
        };
        iloop.push((v, k));
        v = w;
        if v == start || iloop.len() > next.len() {
            break;
        }
    }
    if iloop.len() != next.len() {
        return Err(refuse(format!("{name}: the ground lattice is not one piece (its boundary is {} loops)", 1 + (next.len() > iloop.len()) as usize)));
    }
    let n_lattice = f.quads.len();
    let inner_vid: Vec<u32> = iloop.iter().map(|&(v, _)| v).collect();
    let inner_q: Vec<usize> = iloop.iter().map(|&(_, k)| k).collect();
    let outer_vid: Vec<u32> = outer
        .verts
        .iter()
        .map(|v| {
            f.verts.push(*v);
            f.verts.len() as u32 - 1
        })
        .collect();
    let inner = [corner(keys.iter().map(|c| c.0).min().unwrap_or(0), 0)[0], corner(0, keys.iter().map(|c| c.1).min().unwrap_or(0))[1],
                 corner(keys.iter().map(|c| c.0).max().unwrap_or(0) + 1, 0)[0], corner(0, keys.iter().map(|c| c.1).max().unwrap_or(0) + 1)[1]];
    let no = outer_vid.len();
    let ni = inner_vid.len();
    let vid = |i: usize| if i < no { outer_vid[i] } else { inner_vid[i - no] };
    let pos: Vec<V3> = (0..no + ni).map(|i| pw(&f.verts[vid(i) as usize])).collect();
    let xz: Vec<[f64; 2]> = pos.iter().map(|p| [p[0], p[2]]).collect();
    // loop edges: (a, b) in either direction -> the constraint
    let mut cons: HashMap<(usize, usize), (Edge, u32)> = HashMap::new();
    for i in 0..no {
        let (a, b) = (i, (i + 1) % no);
        cons.insert((a.min(b), a.max(b)), (Edge::Outer(i), outer.steps[i]));
    }
    for i in 0..ni {
        let (a, b) = (no + i, no + (i + 1) % ni);
        let k = inner_q[i];
        cons.insert((a.min(b), a.max(b)), (Edge::Lattice(k), f.quads[k].tile as u32 - 1));
    }
    let con = |a: usize, b: usize| cons.get(&(a.min(b), a.max(b))).copied();
    // a triangle may carry loop edges of one step count only (its tile)
    let len3 = |a: usize, b: usize| ((pos[a][0] - pos[b][0]).powi(2) + (pos[a][1] - pos[b][1]).powi(2) + (pos[a][2] - pos[b][2]).powi(2)).sqrt();
    // a triangle may carry loop edges of one step count only (its tile), and its free edges must keep the texel step that tile gives them
    // (`MIN_STEP`): the ear clipper and the flips pick other triangles rather than refuse the band (a free triangle takes the tile its
    // shortest edge allows, `free_tile`)
    let ok = |a: usize, b: usize, c: usize| {
        let es = [(a, b), (b, c), (c, a)];
        // a strip piece is short: its texels stay close wherever the ground is (a long thin triangle fans them out metres apart); the zipper
        // prices legs past MAX_STRIP_EDGE, this is the hard end
        let lenxz = |x: usize, y: usize| ((pos[x][0] - pos[y][0]).powi(2) + (pos[x][2] - pos[y][2]).powi(2)).sqrt();
        if es.iter().any(|&(x, y)| lenxz(x, y) > MAX_LEG) {
            return false;
        }
        let s: Vec<u32> = es.iter().filter_map(|&(x, y)| con(x, y)).map(|c| c.1).collect();
        if !(s.windows(2).all(|w| w[0] == w[1]) && s.len() < 3) {
            return false;
        }
        let steps = match s.first() {
            Some(&st) => st as f64,
            None => return es.iter().all(|&(x, y)| len3(x, y) >= 2.0 * MIN_STEP - 1e-6),
        };
        es.iter().all(|&(x, y)| con(x, y).is_some() || len3(x, y) / steps >= MIN_STEP - 1e-6)
    };
    if let Some(p) = std::env::var_os("JC3_S3D_DUMP") {
        // the strip's two loops (x, z per vertex) and each loop edge's step count, for a look at a refusal
        let j = |v: &[[f64; 2]]| v.iter().map(|q| format!("[{:.3},{:.3}]", q[0], q[1])).collect::<Vec<_>>().join(",");
        let st: Vec<String> = (0..no + ni).map(|i| con(i, if i < no { (i + 1) % no } else { no + (i - no + 1) % ni }).map_or(0, |c| c.1).to_string()).collect();
        let _ = std::fs::write(p, format!("{{\"outer\":[{}],\"inner\":[{}],\"steps\":[{}]}}", j(&xz[..no]), j(&xz[no..]), st.join(",")));
    }
    let tris = zipper(&xz[..no], &xz[no..], &ok)?;
    // up: the mesher's quads face up with triangle (00, 01, 11); take the band's sense from a plain lattice quad
    let up_sign = {
        let k = (n_sculpt..n_lattice).next().ok_or_else(|| refuse(format!("{name}: no ground quad in the hole")))?;
        let q = &f.quads[k];
        let (a, b, c) = (pw(&f.verts[q.v[0] as usize]), pw(&f.verts[q.v[2] as usize]), pw(&f.verts[q.v[3] as usize]));
        area2([a[0], a[2]], [b[0], b[2]], [c[0], c[2]]).signum()
    };
    let mut band = Vec::with_capacity(tris.len());
    // strip quads: two consecutive pieces that share a leg and carry an outer and an inner loop edge of one step count make one quad (half the atlas of
    // two sliver tiles, no zero-area half): rows = the two loop edges, columns = the straight legs; the writer's diagonal (00, 11) must keep both halves
    // facing up, else the pair stays two slivers
    let pair = |t1: [usize; 3], t2: [usize; 3]| -> Option<([usize; 4], [Edge; 4], u32)> {
        let e = (0..3).find(|&e| t2.contains(&t1[e]) && t2.contains(&t1[(e + 1) % 3]))?;
        let w = *t2.iter().find(|x| !t1.contains(x))?;
        let cyc = [t1[e], w, t1[(e + 1) % 3], t1[(e + 2) % 3]];
        let r = (0..4).find(|&r| cyc[r] < no && cyc[(r + 1) % 4] < no && cyc[(r + 2) % 4] >= no && cyc[(r + 3) % 4] >= no)?;
        let p = [cyc[r], cyc[(r + 1) % 4], cyc[(r + 2) % 4], cyc[(r + 3) % 4]]; // O_a, O_b, H_d, H_c counter-clockwise
        let (ro, ri) = (con(p[0], p[1])?, con(p[3], p[2])?);
        if ro.1 != ri.1 || ![3u32, 5, 9, 17].contains(&(ro.1 + 1)) {
            return None;
        }
        // 00 = O_a, 10 = O_b, 01 = H_c, 11 = H_d
        let (c00, c10, c01, c11) = (xz[p[0]], xz[p[1]], xz[p[3]], xz[p[2]]);
        let (a1, a2) = (area2(c00, c01, c11), area2(c00, c11, c10));
        if a1.signum() != up_sign || a2.signum() != up_sign || a1.abs() < 1e-3 || a2.abs() < 1e-3 {
            return None;
        }
        Some(([p[0], p[1], p[3], p[2]], [ro.0, Edge::Straight, ri.0, Edge::Straight], ro.1 + 1))
    };
    let mut strip_quads: Vec<(usize, [Edge; 4])> = Vec::new();
    let mut ti = 0usize;
    while ti < tris.len() {
        if let Some((c4, e4, tile)) = (ti + 1 < tris.len()).then(|| pair(tris[ti], tris[ti + 1])).flatten() {
            let v = c4.map(vid);
            let ctr = [(0..4).map(|c| pos[c4[c]][0]).sum::<f64>() / 4.0 - cm.ox, (0..4).map(|c| pos[c4[c]][2]).sum::<f64>() / 4.0 - cm.oz];
            let (li, lj) = (((ctr[0] / 2.0).floor().clamp(0.0, 255.0) as i32) & !1, ((ctr[1] / 2.0).floor().clamp(0.0, 255.0) as i32) & !1);
            let param = c4.map(|c| xz[c]);
            strip_quads.push((f.quads.len(), e4));
            f.quads.push(ControlQuad { v, tile: tile as u8, cells: vec![(li, lj, 2), (li / 8, lj / 8, 8), (li / 16, lj / 16, 16)], leaf: (li, lj, 2), param });
            f.solid.push(false);
            f.fold.push(false);
            ti += 2;
            continue;
        }
        let t = tris[ti];
        ti += 1;
        // wind as the lattice: X, Y, Z with area2(X, Y, Z) of up_sign (the real triangle is (00, 11, 10) = (X, Y, Z))
        let mut w = t;
        if area2(xz[w[0]], xz[w[1]], xz[w[2]]).signum() != up_sign {
            w.swap(1, 2);
        }
        // the edges in winding order: X->Y (diagonal), Y->Z (column), Z->X (row); rotate so the loop edges are the column and the row
        let edge_c = |r: [usize; 3]| [con(r[0], r[1]), con(r[1], r[2]), con(r[2], r[0])];
        let rots = [w, [w[1], w[2], w[0]], [w[2], w[0], w[1]]];
        let r = *rots.iter().find(|r| edge_c(**r)[0].is_none()).ok_or_else(|| refuse(format!("{name}: a band triangle on three loop edges")))?;
        let c = edge_c(r);
        let (x, y, z) = (r[0], r[1], r[2]);
        let lens = [(x, y), (y, z), (z, x)].map(|(a, b)| {
            let (p, q) = (pos[a], pos[b]);
            ((p[0] - q[0]).powi(2) + (p[1] - q[1]).powi(2) + (p[2] - q[2]).powi(2)).sqrt()
        });
        let steps = c.iter().flatten().map(|c| c.1).next();
        let tile = match steps {
            Some(s) => s + 1,
            None => free_tile(&lens),
        };
        if ![3, 5, 9, 17].contains(&tile) {
            return Err(refuse(format!("{name}: a vanilla loop edge of {} texel steps (tiles are 3, 5, 9, 17)", tile - 1)));
        }
        // free edges keep the 1.33 m texel step; a loop edge has its neighbour's own
        for (i, l) in lens.iter().enumerate() {
            if c[i].is_none() && l / ((tile - 1) as f64) < MIN_STEP - 1e-6 {
                return Err(refuse(format!(
                    "{name}: a band triangle near ({:.0}, {:.0}) has a {:.1} m edge on a {tile}-texel tile (texel step < {MIN_STEP} m)",
                    pos[x][0], pos[x][2], l
                )));
            }
        }
        let (vx, vy, vz) = (vid(x), vid(y), vid(z));
        let px = |v: u32| {
            let p = pw(&f.verts[v as usize]);
            [p[0], p[2]]
        };
        band.push(Band { k: f.quads.len(), row: c[2].map_or(Edge::Straight, |c| c.0), col: c[1].map_or(Edge::Straight, |c| c.0) });
        // cull keys as the sculpt quads': the 2 m lattice cell of its centre and its 16 m / 32 m ancestors, so the writer can merge band quads
        let ctr = [(pos[x][0] + pos[y][0] + pos[z][0]) / 3.0 - cm.ox, (pos[x][2] + pos[y][2] + pos[z][2]) / 3.0 - cm.oz];
        let (li, lj) = (((ctr[0] / 2.0).floor().clamp(0.0, 255.0) as i32) & !1, ((ctr[1] / 2.0).floor().clamp(0.0, 255.0) as i32) & !1);
        let cells = vec![(li, lj, 2), (li / 8, lj / 8, 8), (li / 16, lj / 16, 16)];
        f.quads.push(ControlQuad { v: [vx, vz, vx, vy], tile: tile as u8, cells, leaf: (li, lj, 2), param: [px(vx), px(vz), px(vx), px(vy)] });
        f.solid.push(false);
        f.fold.push(false);
    }
    // the strip quads are solved as the lattice's quads are (constrained rows, straight legs), after them
    lattice.extend(strip_quads);
    // the T vertices a block's texels must show: (vertex, block quad, its texel s, t) on each of its edges
    for &(bi, bj, s) in &blocks {
        let k = bq[&(bi, bj, s)];
        let m = 2 * s as usize; // the tile's last texel
        for (a, along, fixed) in [((bi, bj), (1i64, 0i64), (None, Some(0usize))), ((bi, bj + s), (1, 0), (None, Some(m))), ((bi, bj), (0, 1), (Some(0usize), None)), ((bi + s, bj), (0, 1), (Some(m), None))] {
            for kk in 1..s {
                let p = (a.0 + along.0 * kk, a.1 + along.1 * kk);
                if let Some(&v) = lat.get(&p) {
                    let step = 2 * kk as usize;
                    tpoints.push((v, k, fixed.0.unwrap_or(step), fixed.1.unwrap_or(step)));
                }
            }
        }
    }
    // atlas groups: lattice cells paired along Z (the second's t = 0 edge is the first's t = max edge: one rectangle for two), every other quad alone
    let mut grouped = vec![false; f.quads.len()];
    f.groups = Vec::with_capacity(f.quads.len());
    for &(i, j) in &keys {
        let (Some(&ka), Some(&kb)) = (lq.get(&(i, j)), lq.get(&(i, j + 1))) else { continue };
        if f.quads[ka].tile == f.quads[kb].tile && !grouped[ka] && !grouped[kb] {
            f.groups.push((ka as u32, Some(kb as u32)));
            grouped[ka] = true;
            grouped[kb] = true;
        }
    }
    for &(bi, bj, s) in &blocks {
        let (Some(&ka), Some(&kb)) = (bq.get(&(bi, bj, s)), bq.get(&(bi, bj + s, s))) else { continue };
        if !grouped[ka] && !grouped[kb] {
            f.groups.push((ka as u32, Some(kb as u32)));
            grouped[ka] = true;
            grouped[kb] = true;
        }
    }
    for k in 0..f.quads.len() {
        if !grouped[k] {
            f.groups.push((k as u32, None));
        }
    }
    f.fold.clear();
    Ok(Fill { cm: f, n_sculpt, lattice, band, outer_vid, inner, tpoints })
}

/// The mesher's mesh of the patch over `h` (ground + solid) and its inner box: None when the patch has no sculpt quad.
pub fn sculpt_mesh_box(h: &HeightSampler<'_>, patch: &Patch, p: &MeshParams) -> Result<Option<(ControlMesh, [f64; 4])>, KernelError> {
    let cm = patch_mesh(h, patch, p)?;
    Ok(inner_box(&cm).map(|b| (cm, b)))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn zipper_covers_the_ring() {
        // an octagon around a square hole
        let outer: Vec<[f64; 2]> = (0..8).map(|i| {
            let a = i as f64 * std::f64::consts::PI / 4.0;
            [100.0 * a.cos(), 100.0 * a.sin()]
        }).collect();
        let mut inner = Vec::new();
        for i in 0..5 { inner.push([-20.0 + 8.0 * i as f64, -20.0]); }
        for i in 0..5 { inner.push([20.0, -20.0 + 8.0 * i as f64]); }
        for i in 0..5 { inner.push([20.0 - 8.0 * i as f64, 20.0]); }
        for i in 0..5 { inner.push([-20.0, 20.0 - 8.0 * i as f64]); }
        let t = zipper(&outer, &inner, &|_, _, _| true).unwrap();
        let pts: Vec<[f64; 2]> = outer.iter().chain(inner.iter()).copied().collect();
        let area: f64 = t.iter().map(|t| area2(pts[t[0]], pts[t[1]], pts[t[2]]) / 2.0).sum();
        let ring = poly_area2(&outer) / 2.0 - 40.0 * 40.0;
        assert!((area - ring).abs() < 1e-6, "{area} vs {ring}");
        assert!(t.iter().all(|t| area2(pts[t[0]], pts[t[1]], pts[t[2]]) > 0.0));
        // every loop edge once, every inner edge twice
        let mut c: HashMap<(usize, usize), i32> = HashMap::new();
        for tr in &t {
            for e in 0..3 {
                let (a, b) = (tr[e], tr[(e + 1) % 3]);
                *c.entry((a.min(b), a.max(b))).or_default() += 1;
            }
        }
        let n = pts.len();
        let lp = |a: usize, b: usize| (a < 8 && b < 8 && ((a + 1) % 8 == b || (b + 1) % 8 == a)) || (a >= 8 && b >= 8 && ((a - 8 + 1) % 20 == b - 8 || (b - 8 + 1) % 20 == a - 8));
        for (&(a, b), &k) in &c {
            assert_eq!(k, if lp(a, b) { 1 } else { 2 }, "edge {a}-{b} of {n}");
        }
        assert_eq!(t.len(), 8 + 20);
    }
}
