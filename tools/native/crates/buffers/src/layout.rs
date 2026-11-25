//! The quad order, the atlas places, the groups and the per-triangle bookkeeping of a patch: everything `write_mesh` (adaptive LOD 9) and `build_patch`
//! (the grid, every LOD) decide before their per-quad loop and that the loop then reads. RS-3's loop takes `place`, `local`, `rank`, `tstart`, `ntri_q`,
//! `polys` and `ext` from here; `assemble` (buffers.rs) takes the whole `Layout` and the loop's per-quad results.
//!
//! Mirrors terrain_mesh_adaptive.write_mesh (up to the loop), `_pack`, `fan_polygons`' consumers, and terrain_gen.build_patch (up to the loop). Every float
//! expression is written in the order of the Python (tools/native/PORTING.md): the metric decides the rank, and one rounding flip reorders a patch.

use crate::Params;
use jc3_core::types::CellKey;
use jc3_core::{ControlMesh, ControlVertex, KernelError, VertexRaw, VertexRef};

/// A vertex of a fan quad's perimeter: `fan_polygons`' `(kind, ref, s, t)`.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct FanVertex {
    pub kind: FanKind,
    /// `Corner`: the corner index 0..3 in the quad's `v`. `T`: the vertex index in `ControlMesh.verts`.
    pub r: u32,
    /// The vertex's texel in the quad's tile.
    pub s: i32,
    pub t: i32,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum FanKind {
    /// `"c"`
    Corner,
    /// `"t"`
    T,
}

/// What a fan quad's vertex records are: `recs[j]` is the record (index into the quad's `VertexRef`s) of the polygon's j-th vertex, `ctr` the centre's record,
/// `ext` the centre's index among the fan centres appended to `Vertices2`.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct FanRec {
    pub recs: Vec<u32>,
    pub ctr: u32,
    pub ext: u32,
}

/// Everything the writer needs of the layout. Indexed by the quad's index `k` in the control mesh unless the name says rank.
#[derive(Clone, Debug)]
pub struct Layout {
    pub lod: u8,
    pub px: i32,
    pub pz: i32,
    pub ox: f64,
    pub oz: f64,
    pub size: f64,
    pub nq: usize,
    /// Quad index by rank: descending metric, stable.
    pub order: Vec<u32>,
    pub rank: Vec<u32>,
    /// The sort key, float64.
    pub metrics: Vec<f64>,
    pub tile: Vec<u8>,
    pub quad_v: Vec<[u32; 4]>,
    /// Bucket keys, finest first; empty: the quad is its own bucket.
    pub cells: Vec<Vec<CellKey>>,
    /// Triangles of the quad (2, or the fan polygon's length).
    pub ntri_q: Vec<u32>,
    /// First triangle of each rank's quad (`QuadStart`), `nq + 1` entries.
    pub tstart: Vec<u32>,
    pub aw: u32,
    pub ah: u32,
    /// The quad's tile origin in the atlas: `place[k]`.
    pub place: Vec<[u32; 2]>,
    /// (group, first triangle of this quad inside its group).
    pub local: Vec<(u32, u32)>,
    pub groups: Vec<Vec<u32>>,
    /// First entry of each group in `TriangleIndices`.
    pub gstart: Vec<u32>,
    /// `TriangleIndices`.
    pub ti: Vec<u32>,
    /// The fan polygons that survived the 256-triangle budget (empty: a plain quad).
    pub polys: Vec<Vec<FanVertex>>,
    pub fan: Vec<Option<FanRec>>,
    /// The fan centres, appended to `Vertices2` after the mesh's vertices.
    pub ext: Vec<VertexRaw>,
    /// The `Vertices` records of each quad (its corners, then a fan's T vertices and centre).
    pub vrefs: Vec<Vec<VertexRef>>,
    /// `Vertices2`: the mesh's vertices, then `ext`.
    pub verts2: Vec<VertexRaw>,
    /// LOD 9 only: the vanilla limits apply.
    pub limits: bool,
}

impl Layout {
    /// Index into the per-triangle lists (`prims`, `tri_boxes`) of triangle `m` of quad `k`.
    pub fn tri_index(&self, k: usize, m: usize) -> usize {
        self.tstart[self.rank[k] as usize] as usize + m
    }

    pub fn ntri(&self) -> usize {
        *self.tstart.last().unwrap() as usize
    }
}

fn refuse(m: impl Into<String>) -> KernelError {
    KernelError::Refused(format!("buffers: {}", m.into()))
}

fn sub3(a: [f64; 3], b: [f64; 3]) -> [f64; 3] {
    [a[0] - b[0], a[1] - b[1], a[2] - b[2]]
}

/// `tg.dot3`: `a0*b0 + a1*b1 + a2*b2`, left to right.
fn dot3(a: [f64; 3], b: [f64; 3]) -> f64 {
    a[0] * b[0] + a[1] * b[1] + a[2] * b[2]
}

/// `metric()` of `write_mesh` and `build_patch`: the longest of the five edges, squared. `max()` keeps the first of equal values.
pub fn quad_metric(p00: [f64; 3], p10: [f64; 3], p01: [f64; 3], p11: [f64; 3]) -> f64 {
    let edges = [sub3(p10, p00), sub3(p01, p00), sub3(p11, p10), sub3(p11, p01), sub3(p11, p00)];
    let mut m = dot3(edges[0], edges[0]);
    for e in &edges[1..] {
        let d = dot3(*e, *e);
        if d > m {
            m = d;
        }
    }
    m
}

/// `sorted(range(n), key=lambda k: -metrics[k])`: descending, ties keep the order of `k`. A NaN has no place in a Python sort either: refuse.
fn rank_order(metrics: &[f64]) -> Result<Vec<u32>, KernelError> {
    if metrics.iter().any(|m| m.is_nan()) {
        return Err(refuse("a quad metric is NaN"));
    }
    let neg: Vec<f64> = metrics.iter().map(|m| -m).collect();
    let mut order: Vec<u32> = (0..metrics.len() as u32).collect();
    order.sort_by(|&a, &b| neg[a as usize].partial_cmp(&neg[b as usize]).unwrap());
    Ok(order)
}

/// `_pack`: shelf packing. `rects` are (width, height); returns the positions (S, T) and the atlas height, a multiple of 8.
pub fn pack(rects: &[(u32, u32)], width: u32) -> (Vec<(u32, u32)>, u32) {
    let mut order: Vec<usize> = (0..rects.len()).collect();
    order.sort_by_key(|&k| (std::cmp::Reverse(rects[k].1), std::cmp::Reverse(rects[k].0), k));
    let mut pos = vec![(0u32, 0u32); rects.len()];
    let (mut x, mut y, mut shelf) = (0u32, 0u32, 0u32);
    for k in order {
        let (w, h) = rects[k];
        if x + w > width {
            x = 0;
            y += shelf;
            shelf = 0;
        }
        pos[k] = (x, y);
        x += w;
        shelf = shelf.max(h);
    }
    (pos, (y + shelf).div_ceil(8) * 8)
}

/// The atlas texel of `(s, t)` as the `uv` lambda writes it: `min(65535, int((s + 0.5) * 65536 / aw))`.
pub fn uv(s: i64, t: i64, aw: u32, ah: u32) -> (u16, u16) {
    let f = |v: i64, n: u32| (((v as f64 + 0.5) * 65536.0) / n as f64) as i64;
    (f(s, aw).min(65535) as u16, f(t, ah).min(65535) as u16)
}

/// `ControlMesh.pos` without the numpy array: the corner as the engine decodes it.
fn pos(p: &Params, lod: u8, v: &ControlVertex) -> [f64; 3] {
    let (off, rng, div) = p.xz_pack(lod);
    [v.xr as f64 * rng / div + off, v.yr as f64 * p.yq - 128.0, v.zr as f64 * rng / div + off]
}

/// The layout of an adaptive control mesh (`write_mesh` up to its loop). `polys_in` is `fan_polygons(cm)`: one entry per quad, empty for a plain quad (and
/// all empty when `JC3_FANS=0`). Refusals: more than `max_quads` quads, a tile edge outside `SPHERE_CODES`, a group of two with different tiles, an atlas
/// over the vanilla limits at LOD 9, or an index that does not fit 16 bits.
pub fn plan_adaptive(cm: &ControlMesh, polys_in: &[Vec<FanVertex>], p: &Params) -> Result<Layout, KernelError> {
    plan_adaptive_with(cm, polys_in, p, false)
}

/// `plan_adaptive`; `one_metric`: every quad gets the patch's largest metric (kind-3 LOD 10 patches: the engine then draws the whole patch displaced
/// or flat at once, never a big displaced quad beside a small flat one, which opens a crack along their edge). The rank is then the mesh order.
pub fn plan_adaptive_with(cm: &ControlMesh, polys_in: &[Vec<FanVertex>], p: &Params, one_metric: bool) -> Result<Layout, KernelError> {
    let nq = cm.quads.len();
    if nq == 0 {
        return Err(refuse("no quads"));
    }
    if nq > p.max_quads {
        return Err(refuse(format!("{nq} quads > {}", p.max_quads)));
    }
    if polys_in.len() != nq {
        return Err(KernelError::BadInput(format!("buffers: {} fan polygon lists for {nq} quads", polys_in.len())));
    }
    if cm.verts.iter().any(|v| [v.xr, v.yr, v.zr].iter().any(|&c| !(0..=65535).contains(&c))) {
        return Err(refuse("a raw vertex coordinate does not fit 16 bits"));
    }
    let nv = cm.verts.len();
    let bad_group = cm.groups.iter().any(|g| g.0 as usize >= nq || g.1.is_some_and(|b| b as usize >= nq));
    let bad_fan = polys_in.iter().flatten().any(|f| match f.kind {
        FanKind::Corner => f.r > 3,
        FanKind::T => f.r as usize >= nv,
    });
    if cm.quads.iter().any(|q| q.v.iter().any(|&v| v as usize >= nv)) || bad_group || bad_fan {
        return Err(KernelError::BadInput("buffers: a quad, group or fan polygon refers past the mesh".into()));
    }
    let metrics: Vec<f64> = cm
        .quads
        .iter()
        .map(|q| {
            let c: Vec<[f64; 3]> = q.v.iter().map(|&v| pos(p, cm.lod, &cm.verts[v as usize])).collect();
            quad_metric(c[0], c[1], c[2], c[3])
        })
        .collect();
    let metrics = if one_metric {
        let top = metrics.iter().cloned().fold(0.0f64, |a, b| if b > a { b } else { a });
        vec![top; nq]
    } else {
        metrics
    };
    let order = rank_order(&metrics)?;
    let mut rank = vec![0u32; nq];
    for (r, &k) in order.iter().enumerate() {
        rank[k as usize] = r as u32;
    }
    for q in &cm.quads {
        if !p.sphere_tiles.contains(&q.tile) {
            return Err(refuse(format!("tile {} (LOD 9 tiles are 3, 5, 9, 17)", q.tile)));
        }
    }
    let covered: usize = cm.groups.iter().map(|g| 1 + g.1.is_some() as usize).sum();
    let groups: Vec<Vec<u32>> =
        if covered == nq { cm.groups.iter().map(|g| std::iter::once(g.0).chain(g.1).collect()).collect() } else { (0..nq as u32).map(|k| vec![k]).collect() };
    let mut polys: Vec<Vec<FanVertex>> = polys_in.to_vec();
    let mut ntri_q: Vec<u32> = polys.iter().map(|f| if f.is_empty() { 2 } else { f.len() as u32 }).collect();
    for gq in &groups {
        // a group holds at most 256 triangles (u8 GroupTriIndices): its fans turn back into two triangles
        if gq.iter().map(|&k| ntri_q[k as usize]).sum::<u32>() > 256 {
            for &k in gq {
                polys[k as usize].clear();
                ntri_q[k as usize] = 2;
            }
        }
    }
    let mut tstart = vec![0u32];
    for &k in &order {
        tstart.push(tstart.last().unwrap() + ntri_q[k as usize]);
    }
    let mut rects = Vec::with_capacity(groups.len());
    for gq in &groups {
        let tl = cm.quads[gq[0] as usize].tile;
        if gq.len() == 2 && cm.quads[gq[1] as usize].tile != tl {
            return Err(refuse("a group mixes tile sizes"));
        }
        let tl = tl as u32;
        rects.push((tl + 1, if gq.len() == 1 { tl + 1 } else { 2 * tl }));
    }
    let aw = p.atlas_w;
    let (gpos, ah) = pack(&rects, aw);
    let limits = cm.lod == 9;
    if limits && (ah > p.limit_atlas_h || aw * ah > p.limit_texels) {
        return Err(refuse(format!("atlas {aw}x{ah} exceeds the vanilla limits (height {}, {} texels)", p.limit_atlas_h, p.limit_texels)));
    }
    let mut gorder: Vec<usize> = (0..groups.len()).collect();
    gorder.sort_by_key(|&g| groups[g].iter().map(|&k| rank[k as usize]).min().unwrap());
    let mut gstart = vec![0u32; groups.len()];
    let mut local = vec![(0u32, 0u32); nq];
    let mut ti: Vec<u32> = Vec::new();
    for &g in &gorder {
        gstart[g] = ti.len() as u32;
        let mut base = 0u32;
        for &k in &groups[g] {
            let t0 = tstart[rank[k as usize] as usize];
            ti.extend(t0..t0 + ntri_q[k as usize]);
            local[k as usize] = (g as u32, base);
            base += ntri_q[k as usize];
        }
    }
    let mut place = vec![[0u32; 2]; nq];
    for (g, gq) in groups.iter().enumerate() {
        let (s, t) = gpos[g];
        for (m, &k) in gq.iter().enumerate() {
            place[k as usize] = [s, t + m as u32 * (cm.quads[k as usize].tile as u32 - 1)];
        }
    }
    // The records of each quad, in the order the loop visits them (group by group): the fan centres are appended to Vertices2 in that order.
    let mut ext: Vec<VertexRaw> = Vec::new();
    let mut vrefs: Vec<Vec<VertexRef>> = vec![Vec::new(); nq];
    let mut fan: Vec<Option<FanRec>> = vec![None; nq];
    for gq in &groups {
        for &k in gq {
            let k = k as usize;
            let q = &cm.quads[k];
            let (s0, t0) = (place[k][0] as i64, place[k][1] as i64);
            let sg = q.tile as i64 - 1;
            let mut vr = Vec::with_capacity(4 + polys[k].len());
            for (a, b) in [(0i64, 0i64), (1, 0), (0, 1), (1, 1)] {
                let (u, v) = uv(s0 + a * sg, t0 + b * sg, aw, ah);
                vr.push(VertexRef { vid: q.v[(2 * b + a) as usize], u, v });
            }
            if !polys[k].is_empty() {
                let mut recs = Vec::with_capacity(polys[k].len());
                for fv in &polys[k] {
                    match fv.kind {
                        FanKind::Corner => recs.push(fv.r),
                        FanKind::T => {
                            let (u, v) = uv(s0 + fv.s as i64, t0 + fv.t as i64, aw, ah);
                            vr.push(VertexRef { vid: fv.r, u, v });
                            recs.push(vr.len() as u32 - 1);
                        }
                    }
                }
                let (v0, v3) = (&cm.verts[q.v[0] as usize], &cm.verts[q.v[3] as usize]);
                let d = [0usize, 1, 2].map(|a| ((v0.dir[a] as i32 + v3.dir[a] as i32) as f64 / 2.0).round_ties_even() as i8);
                let dir = [d[0], d[1], d[2], 0];
                let mid = |a: i32, b: i32| (a + b + 1).div_euclid(2);
                ext.push(VertexRaw { x: mid(v0.xr, v3.xr) as u16, y: mid(v0.yr, v3.yr) as u16, z: mid(v0.zr, v3.zr) as u16, w: 0, dir });
                let (u, v) = uv(s0 + sg / 2, t0 + sg / 2, aw, ah);
                vr.push(VertexRef { vid: (nv + ext.len() - 1) as u32, u, v });
                fan[k] = Some(FanRec { recs, ctr: vr.len() as u32 - 1, ext: ext.len() as u32 - 1 });
            }
            vrefs[k] = vr;
        }
    }
    let mut verts2: Vec<VertexRaw> = cm.verts.iter().map(|v| VertexRaw { x: v.xr as u16, y: v.yr as u16, z: v.zr as u16, w: 0, dir: [v.dir[0], v.dir[1], v.dir[2], 0] }).collect();
    verts2.extend_from_slice(&ext);
    Ok(Layout {
        lod: cm.lod,
        px: cm.px,
        pz: cm.pz,
        ox: cm.ox,
        oz: cm.oz,
        size: cm.size,
        nq,
        order,
        rank,
        metrics,
        tile: cm.quads.iter().map(|q| q.tile).collect(),
        quad_v: cm.quads.iter().map(|q| q.v).collect(),
        cells: cm.quads.iter().map(|q| q.cells.clone()).collect(),
        ntri_q,
        tstart,
        aw,
        ah,
        place,
        local,
        groups,
        gstart,
        ti,
        polys,
        fan,
        ext,
        vrefs,
        verts2,
        limits,
    })
}

/// The lattice of `build_patch` (its control vertices and quads, which the caller made from the height sampler): `raws` the N + 1 raw positions along one
/// side, `yraw` the (N + 1)^2 raw heights, row j (Z) by column i (X), after the T-junction fix-ups; `quads` the (I, J, s) cells in the order `build_patch`
/// lists them; `ftile` the tile edge of the fine quads (s == 1) of a split patch (`f == 2`; `split.get("tile", TILE)`), ignored when `f == 1`.
pub struct GridMesh<'a> {
    pub lod: u8,
    pub px: i32,
    pub pz: i32,
    pub f: usize,
    pub raws: &'a [i32],
    pub yraw: &'a [i32],
    pub quads: &'a [(i32, i32, i32)],
    pub ftile: u8,
}

/// The layout of a grid patch (`build_patch` up to its loop): one quad per group, placement by rank.
pub fn plan_grid(m: &GridMesh, p: &Params) -> Result<Layout, KernelError> {
    let nq = m.quads.len();
    let n1 = m.raws.len();
    if nq == 0 {
        return Err(refuse("no quads"));
    }
    if m.yraw.len() != n1 * n1 || m.quads.iter().any(|&(i, j, s)| i < 0 || j < 0 || s < 1 || (i.max(j) + s) as usize >= n1) {
        return Err(KernelError::BadInput(format!("buffers: yraw has {} entries for {n1} raws", m.yraw.len())));
    }
    if m.raws.iter().chain(m.yraw).any(|&c| !(0..=65535).contains(&c)) {
        return Err(refuse("a raw lattice coordinate does not fit 16 bits"));
    }
    let size = 512.0 * (1u64 << (m.lod - 9)) as f64;
    let (ox, oz) = p.patch_origin(m.px, m.pz, size);
    let (off, rng, div) = p.xz_pack(m.lod);
    let lx: Vec<f64> = m.raws.iter().map(|&r| r as f64 * rng / div + off).collect();
    let gy: Vec<f64> = m.yraw.iter().map(|&y| (y as f64 * 4352.0) / 65535.0 - 128.0).collect();
    let corners = |&(i, j, s): &(i32, i32, i32)| {
        let (i, j, s) = (i as usize, j as usize, s as usize);
        let c = |a: usize, b: usize| [lx[i + a], gy[(j + b) * n1 + i + a], lx[j + b]];
        [c(0, 0), c(s, 0), c(0, s), c(s, s)]
    };
    let metrics: Vec<f64> = m
        .quads
        .iter()
        .map(|q| {
            let c = corners(q);
            quad_metric(c[0], c[1], c[2], c[3])
        })
        .collect();
    let order = rank_order(&metrics)?;
    let mut rank = vec![0u32; nq];
    for (r, &k) in order.iter().enumerate() {
        rank[k as usize] = r as u32;
    }
    let per_row = p.atlas_w / p.pitch;
    let mut place = vec![[0u32; 2]; nq];
    let mut tiles = vec![p.tile; nq];
    let ah;
    let ftile = if m.f == 2 { m.ftile } else { p.tile };
    if ftile == p.tile {
        // one row of `per_row` tiles after another, by rank
        ah = ((nq as u32).div_ceil(per_row) * p.pitch).div_ceil(8) * 8;
        for (r, &k) in order.iter().enumerate() {
            let r = r as u32;
            place[k as usize] = [(r % per_row) * p.pitch, (r / per_row) * p.pitch];
        }
    } else {
        // the coarse quads (full tiles) first, the fine ones (`ftile` texels) in their own rows below
        let (big, small): (Vec<u32>, Vec<u32>) = (0..nq as u32).partition(|&r| m.quads[order[r as usize] as usize].2 != 1);
        for (n, &r) in big.iter().enumerate() {
            let n = n as u32;
            place[order[r as usize] as usize] = [(n % per_row) * p.pitch, (n / per_row) * p.pitch];
        }
        let top = (big.len() as u32).div_ceil(per_row) * p.pitch;
        let ft = ftile as u32;
        let sp = p.atlas_w / (ft + 1);
        for (n, &r) in small.iter().enumerate() {
            let n = n as u32;
            let k = order[r as usize] as usize;
            place[k] = [(n % sp) * (ft + 1), top + (n / sp) * (ft + 1)];
            tiles[k] = ftile;
        }
        ah = (top + (small.len() as u32).div_ceil(sp) * (ft + 1)).div_ceil(8) * 8;
    }
    finish_grid(m, p, metrics, order, rank, place, tiles, ah, size, ox, oz)
}

#[allow(clippy::too_many_arguments)]
fn finish_grid(
    m: &GridMesh,
    p: &Params,
    metrics: Vec<f64>,
    order: Vec<u32>,
    rank: Vec<u32>,
    place: Vec<[u32; 2]>,
    tiles: Vec<u8>,
    ah: u32,
    size: f64,
    ox: f64,
    oz: f64,
) -> Result<Layout, KernelError> {
    let nq = m.quads.len();
    let n1 = m.raws.len();
    let aw = p.atlas_w;
    let limits = m.lod == 9;
    if limits && (ah > p.limit_atlas_h || aw * ah > p.limit_texels) {
        return Err(refuse(format!("atlas {aw}x{ah} exceeds the vanilla limits (height {}, {} texels)", p.limit_atlas_h, p.limit_texels)));
    }
    // vertices: the sorted set of (J + b*s, I + a*s) lattice points
    let mut used: Vec<(i32, i32)> = Vec::with_capacity(nq * 4);
    for &(i, j, s) in m.quads {
        for a in 0..2 {
            for b in 0..2 {
                used.push((j + b * s, i + a * s));
            }
        }
    }
    used.sort_unstable();
    used.dedup();
    let vid = |jj: i32, ii: i32| used.binary_search(&(jj, ii)).unwrap() as u32;
    let mut vrefs: Vec<Vec<VertexRef>> = vec![Vec::new(); nq];
    for (k, &(i, j, s)) in m.quads.iter().enumerate() {
        let (s0, t0) = (place[k][0] as i64, place[k][1] as i64);
        let sg = tiles[k] as i64 - 1;
        let mut vr = Vec::with_capacity(4);
        for (a, b) in [(0i32, 0i32), (1, 0), (0, 1), (1, 1)] {
            let (u, v) = uv(s0 + a as i64 * sg, t0 + b as i64 * sg, aw, ah);
            vr.push(VertexRef { vid: vid(j + b * s, i + a * s), u, v });
        }
        vrefs[k] = vr;
    }
    let verts2: Vec<VertexRaw> = used
        .iter()
        .map(|&(jj, ii)| VertexRaw { x: m.raws[ii as usize] as u16, y: m.yraw[jj as usize * n1 + ii as usize] as u16, z: m.raws[jj as usize] as u16, w: 0, dir: [0, 127, 0, 0] })
        .collect();
    let mut local = vec![(0u32, 0u32); nq];
    for (r, &k) in order.iter().enumerate() {
        local[k as usize] = (r as u32, 0);
    }
    Ok(Layout {
        lod: m.lod,
        px: m.px,
        pz: m.pz,
        ox,
        oz,
        size,
        nq,
        rank,
        metrics,
        tile: tiles,
        quad_v: vec![[0; 4]; nq],
        cells: m.quads.iter().map(|&(i, j, _)| vec![(i / m.f as i32, j / m.f as i32, 0)]).collect(),
        ntri_q: vec![2; nq],
        tstart: (0..=nq as u32).map(|r| 2 * r).collect(),
        aw,
        ah,
        place,
        local,
        groups: order.iter().map(|&k| vec![k]).collect(),
        gstart: (0..nq as u32).map(|g| 2 * g).collect(),
        ti: (0..2 * nq as u32).collect(),
        polys: vec![Vec::new(); nq],
        fan: vec![None; nq],
        ext: Vec::new(),
        vrefs,
        verts2,
        limits,
        order,
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn pack_is_a_shelf_by_height_then_width() {
        // 18x18 tiles and one 10x36 on a 40 wide atlas: the tall one first, then the tiles in index order
        let (pos, h) = pack(&[(18, 18), (10, 36), (18, 18), (18, 18)], 40);
        assert_eq!(pos, vec![(10, 0), (0, 0), (0, 36), (18, 36)]);
        assert_eq!(h, 56);
    }

    #[test]
    fn uv_truncates_and_clamps() {
        assert_eq!(uv(0, 0, 512, 512), (64, 64));
        assert_eq!(uv(511, 511, 512, 512), (65472, 65472));
        assert_eq!(uv(3, 0, 500, 300), (458, 109)); // 458.752 and 109.2 truncate
        assert_eq!(uv(100000, 0, 512, 512).0, 65535);
    }

    #[test]
    fn metric_keeps_the_first_of_equal_edges() {
        let m = quad_metric([0.0; 3], [2.0, 0.0, 0.0], [0.0, 0.0, 2.0], [2.0, 0.0, 2.0]);
        assert_eq!(m, 8.0);
    }
    fn grid_quads(g: i32) -> Vec<(i32, i32, i32)> {
        (0..g).flat_map(|j| (0..g).map(move |i| (i, j, 1))).collect()
    }

    #[test]
    fn the_tile_of_fine_quads_only_counts_in_a_split_patch() {
        let p = Params::reference([-16384.0, -16384.0, 16384.0, 16384.0]);
        let raws: Vec<i32> = (0..5).map(|i| i * 16000).collect();
        let yraw = vec![3000; 25];
        let quads = grid_quads(4);
        let m = |f, ftile| GridMesh { lod: 10, px: 0, pz: 0, f, raws: &raws, yraw: &yraw, quads: &quads, ftile };
        let a = plan_grid(&m(1, 17), &p).unwrap();
        let b = plan_grid(&m(1, 9), &p).unwrap(); // `ftile = split.get("tile", TILE) if f == 2 else TILE`
        assert_eq!((a.place.clone(), a.tile.clone(), a.ah), (b.place.clone(), b.tile.clone(), b.ah));
        // a split patch: the quads of size 1 take the 9-texel tiles below the full ones
        let raws2: Vec<i32> = (0..9).map(|i| i * 8000).collect();
        let yraw2 = vec![3000; 81];
        let mut quads2 = vec![(0, 0, 2)];
        quads2.extend([(2, 0, 1), (3, 0, 1), (2, 1, 1), (3, 1, 1)]);
        let c = plan_grid(&GridMesh { lod: 10, px: 0, pz: 0, f: 2, raws: &raws2, yraw: &yraw2, quads: &quads2, ftile: 9 }, &p).unwrap();
        assert_eq!(c.tile.iter().filter(|&&t| t == 9).count(), 4);
        assert_eq!(c.tile.iter().filter(|&&t| t == 17).count(), 1);
    }

    #[test]
    fn an_empty_mesh_is_refused_and_a_bad_index_is_a_bad_input() {
        let p = Params::reference([-16384.0, -16384.0, 16384.0, 16384.0]);
        assert!(matches!(plan_adaptive(&ControlMesh { lod: 9, ..Default::default() }, &[], &p), Err(KernelError::Refused(_))));
        let mut cm = ControlMesh { lod: 9, size: 512.0, ..Default::default() };
        cm.verts = vec![ControlVertex { xr: 0, yr: 0, zr: 0, dir: [0, 127, 0] }; 4];
        cm.quads.push(jc3_core::ControlQuad { v: [0, 1, 2, 9], tile: 17, cells: vec![], leaf: (0, 0, 0), param: [[0.0; 2]; 4] });
        cm.groups.push((0, None));
        assert!(matches!(plan_adaptive(&cm, &[Vec::new()], &p), Err(KernelError::BadInput(_))));
        cm.quads[0].v = [0, 1, 2, 3];
        assert!(plan_adaptive(&cm, &[Vec::new()], &p).is_ok());
        cm.groups[0] = (5, None);
        assert!(matches!(plan_adaptive(&cm, &[Vec::new()], &p), Err(KernelError::BadInput(_))));
        cm.groups[0] = (0, None);
        let fan = vec![FanVertex { kind: FanKind::T, r: 77, s: 0, t: 3 }];
        assert!(matches!(plan_adaptive(&cm, &[fan], &p), Err(KernelError::BadInput(_))));
        let m = GridMesh { lod: 10, px: 0, pz: 0, f: 1, raws: &[0, 100], yraw: &[0; 4], quads: &[(1, 0, 1)], ftile: 17 };
        assert!(matches!(plan_grid(&m, &p), Err(KernelError::BadInput(_))));
    }
}
