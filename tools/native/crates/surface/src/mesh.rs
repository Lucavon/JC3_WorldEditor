//! `write_mesh` (terrain_mesh_adaptive.py) without the classes: a `ControlMesh` of height-field quads in, the atlas arrays, the per-quad records and the buffers
//! out. Same order of operations as the Python loop: the guards fire in the same order, and every number is the same IEEE operation in the same order.
//!
//! Three parts, so that the layout can come from either side of the RS-3 / RS-5 seam:
//! 1. [`plan_mesh`]: everything `write_mesh` decides before its loop (metric, rank, groups, the 256-triangle budget, `ntri_q`, `tstart`, `_pack`, the atlas places,
//!    the vertex records, the fan centres). `jc3_buffers::plan_adaptive` does the same; [`Plan::from_layout`] reads its result. The two are bit-equal (tests).
//! 2. [`mesh_loop`]: the per-quad loop. It reads a [`Plan`] and leaves per quad `jc3_buffers::QuadOut { sphere, qbox }`, the W slabs and tri boxes by triangle,
//!    `ylo` / `yhi`, the atlas arrays and the stats.
//! 3. [`assemble_mesh`]: the buffers built from both. RS-5's `assemble` is the same work.
//!
//! [`write_mesh`] is the three in a row with this crate's own plan.

use crate::consts::*;
use crate::error::{guard, Guard, SurfaceError};
use crate::fans::{fan_base, fan_centre, fan_map, fan_polygons, fan_tri, vert_dir, vert_pos, FanKind, FanVertex};
use crate::geom::*;
use crate::heightsurface;
use crate::out::*;
use crate::tile::{base_dirs, Tile};
use jc3_buffers::{Layout, QuadOut};
use jc3_core::{clip_np, ControlMesh, ControlVertex, HeightSampler, QuadInfoRaw, QuadRecord, TerrainPrimitive, VertexRaw, VertexRef};
use rayon::prelude::*;
use std::collections::HashMap;

/// The switches `write_mesh` reads from its arguments and module globals.
#[derive(Clone, Copy, Debug)]
pub struct MeshOpts {
    /// `terrain_mesh_adaptive.FANS`.
    pub fans: bool,
    /// The `sphere_strict` argument: False for the uniform grid of `uniform_mesh`.
    pub sphere_strict: bool,
    /// `terrain_mesh_adaptive.RELAX` (the fallback ladder's `-spheres` rungs).
    pub relax: bool,
    /// Refuse more than `solid::FAR_SHARE` of the sculpt's texels off their surface, as `terrain_gen_check.py` does for a patch file. Off on vanilla land (`kern::vanilla`): the band
    /// between vanilla's quads and the sculpt has coarse tiles on steep faces, which that land's own check takes and the edit line warns about.
    pub solid_share: bool,
}

impl Default for MeshOpts {
    fn default() -> Self {
        MeshOpts { fans: true, sphere_strict: true, relax: false, solid_share: true }
    }
}

/// `_pack(rects)`: shelf packing of (w, h) rectangles into `ATLAS_W` wide rows, tallest first. Positions and the atlas height (a multiple of 8).
pub fn pack(rects: &[(usize, usize)]) -> (Vec<(usize, usize)>, usize) {
    let mut order: Vec<usize> = (0..rects.len()).collect();
    order.sort_by_key(|&k| (std::cmp::Reverse(rects[k].1), std::cmp::Reverse(rects[k].0), k));
    let mut pos = vec![(0, 0); rects.len()];
    let (mut x, mut y, mut shelf) = (0, 0, 0);
    for k in order {
        let (w, h) = rects[k];
        if x + w > ATLAS_W {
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

/// `_sphere_code(pts, lod)` and the bounding box of the points: (code, centre in units, lo, hi).
pub fn sphere_code(pts: impl Iterator<Item = V3> + Clone, lod: u32) -> (i64, [i64; 3], V3, V3) {
    let unit = sphere_unit(lod);
    let mut lo = [f64::INFINITY; 3];
    let mut hi = [f64::NEG_INFINITY; 3];
    for p in pts.clone() {
        for k in 0..3 {
            // ndarray.min(0) / max(0): plain comparisons here, NaN never occurs on a written tile
            if p[k] < lo[k] {
                lo[k] = p[k];
            }
            if p[k] > hi[k] {
                hi[k] = p[k];
            }
        }
    }
    let mut c = [0i64; 3];
    for k in 0..3 {
        c[k] = ((lo[k] + hi[k]) / 2.0 / unit as f64).round_ties_even() as i64;
    }
    let mut rmax = f64::NEG_INFINITY;
    for p in pts {
        let d = [p[0] - (c[0] * unit) as f64, p[1] - (c[1] * unit) as f64, p[2] - (c[2] * unit) as f64];
        let r = (d[0] * d[0] + d[1] * d[1] + d[2] * d[2]).sqrt();
        if r > rmax {
            rmax = r;
        }
    }
    let r = rmax + 0.5;
    let need = ((r / (unit as f64 * 3.0f64.sqrt())).ceil() as i64 - 1).max(0);
    (need, c, lo, hi)
}

/// `struct.pack("<IIHHHHIf", ...)`'s sphere word: `bx | c[1] << 8 | bz << 20 | max(need, floor) << 28`, after the range assertion of Python.
pub fn sphere_word(c: [i64; 3], code: i64) -> Result<u32, SurfaceError> {
    let (bx, bz) = (c[0] + 64, c[2] + 64);
    if !((0..256).contains(&bx) && (0..256).contains(&bz) && (0..4096).contains(&c[1])) {
        return guard(Guard::SphereCentre, format!("sphere centre {c:?} out of range"));
    }
    Ok((bx | c[1] << 8 | bz << 20 | code << 28) as u32)
}

/// A slab of one triangle: over the points `pts` (the texels of its mask), the distances along the face normal `fnv` and the box of the points.
/// Returns (lo_, hi_, box min, box max) with `lo_ = min - 2` and `hi_ = max + 2`.
pub fn slab(pts: impl Iterator<Item = V3>, fnv: V3) -> (f64, f64, V3, V3) {
    let (mut dmin, mut dmax) = (f64::INFINITY, f64::NEG_INFINITY);
    let (mut bmin, mut bmax) = ([f64::INFINITY; 3], [f64::NEG_INFINITY; 3]);
    for p in pts {
        let d = plane_dot(p, fnv);
        if d < dmin {
            dmin = d;
        }
        if d > dmax {
            dmax = d;
        }
        for k in 0..3 {
            if p[k] < bmin[k] {
                bmin[k] = p[k];
            }
            if p[k] > bmax[k] {
                bmax[k] = p[k];
            }
        }
    }
    (dmin - 2.0, dmax + 2.0, bmin, bmax)
}

fn prim(lo_: f64, hi_: f64) -> TerrainPrimitive {
    TerrainPrimitive { min_w: -lo_, max_w: -hi_, detail_min_w: -lo_, detail_max_w: -hi_ }
}

/// The `uv` lambda of the writers: an atlas texel's coordinates as the 16-bit pair of a vertex record.
#[inline]
pub fn atlas_uv(s: usize, t: usize, aw: usize, ah: usize) -> (u16, u16) {
    let u = (((s as f64 + 0.5) * 65536.0 / aw as f64) as i64).min(65535);
    let v = (((t as f64 + 0.5) * 65536.0 / ah as f64) as i64).min(65535);
    (u as u16, v as u16)
}

fn metric(c: &[V3; 4]) -> f64 {
    let es = [sub(c[1], c[0]), sub(c[2], c[0]), sub(c[3], c[1]), sub(c[3], c[2]), sub(c[3], c[0])];
    let mut m = dot3(es[0], es[0]);
    for e in &es[1..] {
        let v = dot3(*e, *e);
        if v > m {
            m = v;
        }
    }
    m
}

/// The group budget: a group holds at most `limit` triangles (u8 `GroupTriIndices`); a group over it turns its fans back into two triangles.
pub fn group_budget(groups: &[Vec<usize>], ntri_q: &mut [usize], polys: &mut [Option<Vec<FanVertex>>], limit: usize) {
    for gq in groups {
        if gq.iter().map(|&k| ntri_q[k]).sum::<usize>() > limit {
            for &k in gq {
                polys[k] = None;
                ntri_q[k] = 2;
            }
        }
    }
}

/// Everything `write_mesh` decides before its per-quad loop (and the loop's vertex records), indexed by the quad's index `k` unless the name says rank.
/// Made by [`plan_mesh`] or read from RS-5's layout ([`Plan::from_layout`]).
#[derive(Clone, Debug, Default)]
pub struct Plan {
    pub aw: usize,
    pub ah: usize,
    /// Quad index by rank (descending metric, stable) and the inverse; the sort key.
    pub order: Vec<usize>,
    pub rank: Vec<usize>,
    pub metrics: Vec<f64>,
    /// The groups as used (one quad or two, or one quad each when the lists do not cover the mesh).
    pub groups: Vec<Vec<usize>>,
    /// Triangles per quad, the first triangle of each rank's quad (`nq + 1` entries), the total.
    pub ntri_q: Vec<usize>,
    pub tstart: Vec<usize>,
    pub ntri: usize,
    /// The quad's tile origin in the atlas; its group and first triangle inside it; the groups' first `TriangleIndices` entry; `TriangleIndices`.
    pub place: Vec<(usize, usize)>,
    pub local: Vec<(usize, usize)>,
    pub gstart: Vec<usize>,
    pub ti: Vec<u32>,
    /// The fan polygons that survived the budget.
    pub polys: Vec<Option<Vec<FanVertex>>>,
    pub fan_info: Vec<Option<FanInfo>>,
    /// The fan centres, appended to the mesh's vertices.
    pub ext: Vec<ControlVertex>,
    /// The `Vertices` records of each quad.
    pub vrefs: Vec<Vec<VertexRef>>,
}

impl Plan {
    /// The plan RS-5's `plan_adaptive` made (it takes `fan_polygons(cm)` as input and applies the same budget).
    pub fn from_layout(l: &Layout) -> Plan {
        let us = |v: &[u32]| v.iter().map(|&x| x as usize).collect::<Vec<_>>();
        let nq = l.nq;
        let polys: Vec<Option<Vec<FanVertex>>> = l.polys.iter().map(|p| if p.is_empty() { None } else { Some(p.clone()) }).collect();
        let fan_info = (0..nq).map(|k| l.fan[k].as_ref().map(|f| FanInfo { poly: l.polys[k].clone(), recs: f.recs.clone(), ctr: f.ctr, ext: f.ext })).collect();
        Plan {
            aw: l.aw as usize,
            ah: l.ah as usize,
            order: us(&l.order),
            rank: us(&l.rank),
            metrics: l.metrics.clone(),
            groups: l.groups.iter().map(|g| us(g)).collect(),
            ntri_q: us(&l.ntri_q),
            tstart: us(&l.tstart),
            ntri: l.ntri(),
            place: l.place.iter().map(|p| (p[0] as usize, p[1] as usize)).collect(),
            local: l.local.iter().map(|&(g, b)| (g as usize, b as usize)).collect(),
            gstart: us(&l.gstart),
            ti: l.ti.clone(),
            polys,
            fan_info,
            ext: l.ext.iter().map(|v| ControlVertex { xr: v.x as i32, yr: v.y as i32, zr: v.z as i32, dir: [v.dir[0], v.dir[1], v.dir[2]] }).collect(),
            vrefs: l.vrefs.clone(),
        }
    }
}

/// This crate's layout of a control mesh: `write_mesh` up to its loop. Guards: too many quads, a tile outside `SPHERE_CODES`, a group of two tile sizes, the atlas.
pub fn plan_mesh(cm: &ControlMesh, opts: &MeshOpts, group_limit: usize) -> Result<Plan, SurfaceError> {
    let lod = cm.lod as u32;
    let name = format!("patch {}_{}_{}", cm.lod, cm.px, cm.pz);
    let nq = cm.quads.len();
    if nq > MAX_QUADS {
        return guard(Guard::TooManyQuads, format!("{name}: {nq} quads > {MAX_QUADS}"));
    }
    let vpos = |i: u32| vert_pos(&cm.verts[i as usize], lod);
    let corners: Vec<[V3; 4]> = cm.quads.iter().map(|q| [vpos(q.v[0]), vpos(q.v[1]), vpos(q.v[2]), vpos(q.v[3])]).collect();
    let metrics: Vec<f64> = corners.iter().map(metric).collect();
    // quad index by rank: descending metric, stable (sorted(key=-metric))
    let mut order: Vec<usize> = (0..nq).collect();
    order.sort_by(|&a, &b| (-metrics[a]).partial_cmp(&-metrics[b]).unwrap_or(std::cmp::Ordering::Equal));
    let mut rank = vec![0usize; nq];
    for (r, &k) in order.iter().enumerate() {
        rank[k] = r;
    }
    for q in &cm.quads {
        if sphere_codes(q.tile).is_none() {
            return guard(Guard::BadTile, format!("{name}: tile {} (LOD 9 tiles are 3, 5, 9, 17)", q.tile));
        }
    }
    let as_groups = |g: &(u32, Option<u32>)| -> Vec<usize> {
        let mut v = vec![g.0 as usize];
        v.extend(g.1.map(|k| k as usize));
        v
    };
    let listed: Vec<Vec<usize>> = cm.groups.iter().map(as_groups).collect();
    let groups: Vec<Vec<usize>> = if listed.iter().map(Vec::len).sum::<usize>() == nq { listed } else { (0..nq).map(|k| vec![k]).collect() };
    let mut polys = if opts.fans { fan_polygons(cm) } else { vec![None; nq] };
    let mut ntri_q: Vec<usize> = polys.iter().map(|p| p.as_ref().map_or(2, Vec::len)).collect();
    group_budget(&groups, &mut ntri_q, &mut polys, group_limit);
    let mut tstart = vec![0usize];
    for &k in &order {
        tstart.push(tstart.last().unwrap() + ntri_q[k]);
    }
    let ntri = *tstart.last().unwrap();
    let mut rects = Vec::with_capacity(groups.len());
    for gq in &groups {
        let tl = cm.quads[gq[0]].tile as usize;
        if gq.len() == 2 && cm.quads[gq[1]].tile as usize != tl {
            return guard(Guard::MixedGroup, format!("{name}: a group mixes tile sizes"));
        }
        rects.push((tl + 1, if gq.len() == 1 { tl + 1 } else { 2 * tl }));
    }
    let (gpos, ah) = pack(&rects);
    let aw = ATLAS_W;
    if lod == 9 && (ah > LIMIT_ATLAS_H || aw * ah > LIMIT_TEXELS) {
        return guard(Guard::AtlasLimit, format!("{name}: atlas {aw}x{ah} exceeds the vanilla limits (height {LIMIT_ATLAS_H}, {LIMIT_TEXELS} texels)"));
    }
    let mut place = vec![(0usize, 0usize); nq];
    let mut local = vec![(0usize, 0usize); nq];
    let mut gorder: Vec<usize> = (0..groups.len()).collect();
    gorder.sort_by_key(|&g| groups[g].iter().map(|&k| rank[k]).min().unwrap());
    let mut gstart = vec![0usize; groups.len()];
    let mut ti: Vec<u32> = Vec::new();
    for &g in &gorder {
        gstart[g] = ti.len();
        let mut base = 0;
        for &k in &groups[g] {
            let t0 = tstart[rank[k]];
            ti.extend((t0..t0 + ntri_q[k]).map(|v| v as u32));
            local[k] = (g, base);
            base += ntri_q[k];
        }
    }
    for (g, gq) in groups.iter().enumerate() {
        let (s, t) = gpos[g];
        for (m, &k) in gq.iter().enumerate() {
            place[k] = (s, t + m * (cm.quads[k].tile as usize - 1));
        }
    }
    // the vertex records and the fan centres, in the order the loop visits the quads (the centre's index among `ext` follows that order)
    let uv = |s: usize, t: usize| atlas_uv(s, t, aw, ah);
    let mut vrefs: Vec<Vec<VertexRef>> = vec![Vec::new(); nq];
    let mut fan_info: Vec<Option<FanInfo>> = vec![None; nq];
    let mut ext: Vec<ControlVertex> = Vec::new();
    for gq in &groups {
        for &k in gq {
            let q = &cm.quads[k];
            let sg = q.tile as usize - 1;
            let (s0, t0) = place[k];
            let vr = &mut vrefs[k];
            for (a, b) in [(0usize, 0usize), (1, 0), (0, 1), (1, 1)] {
                let (u, v) = uv(s0 + a * sg, t0 + b * sg);
                vr.push(VertexRef { vid: q.v[2 * b + a], u, v });
            }
            if let Some(poly) = &polys[k] {
                // fan: a record per T vertex (the small quads' corner, the atlas texel on THIS tile's edge) and one for the centre
                let mut recs = Vec::with_capacity(poly.len());
                for fv in poly {
                    if fv.kind == FanKind::Corner {
                        recs.push(fv.r);
                    } else {
                        let (u, v) = uv(s0 + fv.s as usize, t0 + fv.t as usize);
                        vr.push(VertexRef { vid: fv.r, u, v });
                        recs.push(vr.len() as u32 - 1);
                    }
                }
                ext.push(fan_centre(cm, &q.v));
                let (u, v) = uv(s0 + sg / 2, t0 + sg / 2);
                vr.push(VertexRef { vid: (cm.verts.len() + ext.len() - 1) as u32, u, v });
                fan_info[k] = Some(FanInfo { poly: poly.clone(), recs, ctr: vr.len() as u32 - 1, ext: ext.len() as u32 - 1 });
            }
        }
    }
    Ok(Plan { aw, ah, order, rank, metrics, groups, ntri_q, tstart, ntri, place, local, gstart, ti, polys, fan_info, ext, vrefs })
}

/// What the per-quad loop leaves: per quad `k` the packed sphere word and the floors / ceilings of its texels' box (what RS-5's `assemble` takes), the W slabs
/// and tri boxes by triangle (`tstart[rank] + m`), the atlas arrays and the stats.
#[derive(Clone, Debug, Default)]
pub struct LoopOut {
    pub quads: Vec<QuadOut>,
    pub prims: Vec<TerrainPrimitive>,
    pub tri_boxes: Vec<(V3, V3)>,
    pub disp: Vec<u16>,
    pub normal: Vec<u8>,
    pub tmap: Vec<u8>,
    /// `fans` stays 0 here: `assemble_mesh` counts them.
    pub stats: MeshStats,
    /// With `MeshOpts::relax`: what the same mesh without it is refused for (its first sphere code above vanilla's), None = it passes too.
    pub strict: Option<String>,
}

/// A quad's texel spacing (m) from its corners (00, 10, 01, 11) and its tile's segments `sg`: the longer quad edge across the ground (X / Z) per
/// texel step; a quad that stands on edge has none, there the 3-D edge counts, as for every fold / sculpt quad (`solid`). One rule for the
/// writer's loop and the live converter (S3D-ENG): it sets the normals' eps (half of it).
pub fn texel_spacing(cs: &[V3; 4], sg: usize, solid: bool) -> f64 {
    let (e10, e01) = (sub(cs[1], cs[0]), sub(cs[2], cs[0]));
    let (a1, a2) = ((e10[0] * e10[0] + e10[2] * e10[2]).sqrt(), (e01[0] * e01[0] + e01[2] * e01[2]).sqrt());
    let flat = if a2 > a1 { a2 } else { a1 };
    let (n10, n01) = (norm3(e10), norm3(e01));
    let full = if n01 > n10 { n01 } else { n10 };
    let sp = flat / sg as f64;
    if sp < 0.5 * full / sg as f64 || solid {
        full / sg as f64
    } else {
        sp
    }
}

/// Texels a caller solved itself, per quad (None: the loop solves them): d, the unit normal and the residual of each texel of the tile and its gutter
/// (`pl * pl`, row-major), as the fold and sculpt quads hold theirs.
pub type Given = Vec<Option<(Vec<f64>, Vec<V3>, Vec<f64>)>>;

/// The per-quad loop of `write_mesh`, in the order of its groups. `sink` sees the texels of every quad in the order the classes are called.
pub fn mesh_loop<S: TileSink>(h: &HeightSampler<'_>, cm: &ControlMesh, opts: &MeshOpts, plan: &Plan, sink: &mut S) -> Result<LoopOut, SurfaceError> {
    mesh_loop_given(h, cm, opts, plan, sink, vec![None; cm.quads.len()])
}

/// Quad `k`'s texel bases and directions (tile + gutter) as the writer lays them: along its fan when `plan` made it a fan quad, else over its two
/// triangles. Returns the fan's texel -> triangle map and per-triangle masks (empty for a two-triangle quad). A caller that gives texels (the vanilla
/// fill) solves them on these same bases.
pub fn quad_bases(cm: &ControlMesh, plan: &Plan, k: usize, tile: &Tile, corners: &[V3; 4], b: &mut Vec<V3>, d: &mut Vec<V3>) -> (Vec<i64>, Vec<Vec<bool>>) {
    let q = &cm.quads[k];
    let (tl, pl) = (q.tile as usize, q.tile as usize + 1);
    match &plan.polys[k] {
        Some(poly) => {
            let (m, ms) = fan_map(poly, tl, pl);
            let centre = &plan.ext[plan.fan_info[k].as_ref().expect("a fan quad has its record").ext as usize];
            fan_base(cm, &q.v, poly, centre, tl, pl, &m, b, d);
            (m, ms)
        }
        None => {
            let dirs = [vert_dir(&cm.verts[q.v[0] as usize]), vert_dir(&cm.verts[q.v[1] as usize]), vert_dir(&cm.verts[q.v[2] as usize]), vert_dir(&cm.verts[q.v[3] as usize])];
            base_dirs(tile, corners, &dirs, b, d);
            (Vec::new(), Vec::new())
        }
    }
}

/// The share of the solved sculpt quads' texels that lie more than `solid::FAR` m off the surface. Their residuals are an upper bound (`conform_sculpt_edges` adds
/// what it moved a texel by); where those pass the limit, the texels over it are measured as the checker measures them.
fn far_share(s: &dyn jc3_core::solid::Solid, g: &dyn jc3_core::solid::Ground, o: [f64; 2], quads: &[crate::seams::SolvedQuad<'_>]) -> f64 {
    use jc3_core::solid::{resid_far, FAR, FAR_SHARE};
    let all: usize = quads.iter().map(|q| q.tile * q.tile).sum();
    let far = |q: &crate::seams::SolvedQuad<'_>| -> Vec<usize> { (0..q.tile * q.tile).map(|i| i / q.tile * (q.tile + 1) + i % q.tile).filter(|&k| q.r[k] > FAR).collect() };
    let over: Vec<Vec<usize>> = quads.iter().map(far).collect();
    let share = |n: usize| n as f64 / all.max(1) as f64;
    let n = over.iter().map(Vec::len).sum();
    if share(n) <= FAR_SHARE {
        return share(n);
    }
    let at = |q: &crate::seams::SolvedQuad<'_>, k: usize| [q.b[k][0] + q.dv[k][0] * q.d[k] + o[0], q.b[k][1] + q.dv[k][1] * q.d[k], q.b[k][2] + q.dv[k][2] * q.d[k] + o[1]];
    share(quads.iter().zip(&over).map(|(q, ks)| ks.iter().filter(|&&k| resid_far(s, g, at(q, k)) > FAR).count()).sum())
}

/// `mesh_loop` with some quads' texels given (S3D on vanilla land: the band between vanilla's mesh and the sculpt, `jc3_mesher::stitch`). A given quad
/// skips the texel spacing guard (its caller checked its edges: a loop edge has the neighbour's own spacing).
pub fn mesh_loop_given<S: TileSink>(h: &HeightSampler<'_>, cm: &ControlMesh, opts: &MeshOpts, plan: &Plan, sink: &mut S, given: Given) -> Result<LoopOut, SurfaceError> {
    let lod = cm.lod as u32;
    let (ox, oz) = (cm.ox, cm.oz);
    let name = format!("patch {}_{}_{}", cm.lod, cm.px, cm.pz);
    let drange = disp_range(lod);
    let scale = jc3_core::solid::scale(cm.lod);
    let nq = cm.quads.len();
    let (aw, ah) = (plan.aw, plan.ah);
    let vpos = |i: u32| vert_pos(&cm.verts[i as usize], lod);
    let corners: Vec<[V3; 4]> = cm.quads.iter().map(|q| [vpos(q.v[0]), vpos(q.v[1]), vpos(q.v[2]), vpos(q.v[3])]).collect();
    let (rank, tstart, place, local, polys) = (&plan.rank, &plan.tstart, &plan.place, &plan.local, &plan.polys);
    let mut disp = vec![32768u16; ah * aw];
    let mut tmap = vec![0u8; ah * aw];
    let mut normal = vec![0u8; ah * aw * 4];
    let tiles: HashMap<usize, Tile> = [3usize, 5, 9, 17].into_iter().map(|tl| (tl, Tile::new(tl))).collect();
    let mut quads_out = vec![QuadOut::default(); nq];
    let mut prims = vec![TerrainPrimitive::default(); plan.ntri];
    let mut tri_boxes = vec![([0.0; 3], [0.0; 3]); plan.ntri];
    let mut strict = None;
    let (mut clamped, mut too_big, mut dev, mut spacing, mut miss) = (0i64, 0i64, 0.0f64, 1e9f64, 0.0f64);
    let (mut ylo, mut yhi) = (1e9f64, -1e9f64);
    let (mut bb, mut dd, mut d0) = (Vec::new(), Vec::new(), Vec::new());
    let (mut pp, mut nn) = (Vec::<V3>::new(), Vec::<V3>::new());
    let (mut xw, mut zw, mut yy) = (Vec::<f64>::new(), Vec::<f64>::new(), Vec::<f64>::new());
    let mut dfinal = Vec::<f64>::new();
    // the fold quads, solved together (terrain_carve.FoldSurface): (d, normal, residual) per texel of tile + gutter
    if given.len() != nq {
        return Err(SurfaceError::Unsupported(format!("{name}: {} given tiles for {nq} quads", given.len())));
    }
    let is_given: Vec<bool> = given.iter().map(|g| g.is_some()).collect();
    let mut pre: Vec<Option<(Vec<f64>, Vec<V3>, Vec<f64>)>> = given;
    if cm.fold.iter().any(|&b| b) {
        let f = h.folds.ok_or_else(|| SurfaceError::Unsupported("fold quads without a fold".into()))?;
        let (mut all_b, mut all_d, mut all_p, mut ks): (Vec<V3>, Vec<V3>, Vec<[f64; 2]>, Vec<usize>) = (Vec::new(), Vec::new(), Vec::new(), Vec::new());
        for k in 0..nq {
            if !cm.is_fold(k) {
                continue;
            }
            let q = &cm.quads[k];
            let tile = &tiles[&(q.tile as usize)];
            let dirs = [vert_dir(&cm.verts[q.v[0] as usize]), vert_dir(&cm.verts[q.v[1] as usize]), vert_dir(&cm.verts[q.v[2] as usize]), vert_dir(&cm.verts[q.v[3] as usize])];
            base_dirs(tile, &corners[k], &dirs, &mut bb, &mut dd);
            let pc: [V3; 4] = std::array::from_fn(|c| [q.param[c][0], q.param[c][1], 0.0]);
            for idx in 0..tile.pl * tile.pl {
                let p = crate::tile::bary(&pc, tile.s(idx), tile.t(idx), tile.lower[idx]);
                all_p.push([p[0], p[1]]);
                all_b.push([bb[idx][0] + ox, bb[idx][1], bb[idx][2] + oz]);
                all_d.push(dd[idx]);
            }
            ks.push(k);
        }
        let (ds, ns, rs) = jc3_core::fold::solve(h, f, &all_b, &all_d, &all_p);
        let mut at = 0usize;
        for k in ks {
            let pl = cm.quads[k].tile as usize + 1;
            let c = pl * pl;
            pre[k] = Some((ds[at..at + c].to_vec(), ns[at..at + c].to_vec(), rs[at..at + c].to_vec()));
            at += c;
        }
    }
    // the sculpt quads (S3D): each texel along its direction onto the solid's zero set (jc3_core::solid::solve)
    if cm.solid.iter().any(|&b| b) {
        let world = h.solid.ok_or_else(|| SurfaceError::Unsupported("sculpt quads without a solid".into()))?;
        // LOD 11 and 12: solved in the shrunk world, every reach and limit is a LOD 9 patch's there (`jc3_core::solid::scale`)
        let small = jc3_core::solid::Shrunk { solid: world, f: scale };
        let view = h.shrunk(scale, Some(&small));
        let (h, s): (&HeightSampler<'_>, &dyn jc3_core::solid::Solid) = if scale == 1.0 { (h, world) } else { (&view, &small) };
        let less = |p: V3| p.map(|c| c / scale);
        // (all quads at once: each is its own search for the surface, and most of a sculpted patch's time)
        type Solved = (Vec<f64>, Vec<V3>, Vec<f64>);
        let solved: Vec<(usize, Vec<V3>, Vec<V3>, Solved)> = (0..nq)
            .into_par_iter()
            .filter(|&k| cm.is_solid(k))
            .map(|k| {
                let q = &cm.quads[k];
                let tile = &tiles[&(q.tile as usize)];
                    let dirs = [vert_dir(&cm.verts[q.v[0] as usize]), vert_dir(&cm.verts[q.v[1] as usize]), vert_dir(&cm.verts[q.v[2] as usize]), vert_dir(&cm.verts[q.v[3] as usize])];
                let (mut b, mut d) = (Vec::new(), Vec::new());
                base_dirs(tile, &corners[k].map(less), &dirs, &mut b, &mut d);
                let wb: Vec<V3> = b.iter().map(|b| [b[0] + ox / scale, b[1], b[2] + oz / scale]).collect();
                let got = jc3_core::solid::solve(s, h, &wb, &d);
                (k, b, d, got)
            })
            .collect();
        let mut based: Vec<(usize, Vec<V3>, Vec<V3>)> = Vec::with_capacity(solved.len());
        for (k, b, d, got) in solved {
            pre[k] = Some(got);
            based.push((k, b, d));
        }
        // their shared edges: no slit between tiles of different size, the same texels on a patch border (`seams`, as the live converter does)
        let mut at = based.iter().map(|x| x.0).peekable();
        let mut sqs: Vec<crate::seams::SolvedQuad<'_>> = Vec::with_capacity(based.len());
        let mut bi = based.iter();
        for (k, p) in pre.iter_mut().enumerate() {
            if at.peek() != Some(&k) {
                continue;
            }
            at.next();
            let (_, b, dv) = bi.next().expect("based");
            let (d, n, r) = p.as_mut().expect("solved");
            sqs.push(crate::seams::SolvedQuad { cs: corners[k].map(less), tile: cm.quads[k].tile as usize, b, dv, d, n, r });
        }
        crate::seams::conform_sculpt_edges(cm.size / scale, &mut sqs);
        let share = far_share(s, h, [ox / scale, oz / scale], &sqs);
        if opts.solid_share && share > jc3_core::solid::FAR_SHARE {
            return guard(Guard::SolidShare, format!("{name}: {:.1} % of the sculpt texels more than {} m off their surface (> {} %)", share * 100.0, jc3_core::solid::FAR * scale, jc3_core::solid::FAR_SHARE * 100.0));
        }
        if scale != 1.0 {
            for (k, _, _) in &based {
                let (d, _, r) = pre[*k].as_mut().expect("solved");
                d.iter_mut().chain(r).for_each(|v| *v *= scale);
            }
        }
    }

    for gq in &plan.groups {
        // A before B: B's rows overwrite the shared row
        for &k in gq {
            let (q, cs) = (&cm.quads[k], &corners[k]);
            let tl = q.tile as usize;
            let (sg, pl) = (tl - 1, tl + 1);
            let (s0, t0) = place[k];
            let sp = texel_spacing(cs, sg, pre[k].is_some());
            if sp < spacing {
                spacing = sp;
            }
            if lod == 9 && sp < MIN_TEXEL_SPACING - 1e-6 && !is_given[k] {
                return guard(Guard::TexelSpacing, format!("{name}: texel spacing {sp:.2} m < {MIN_TEXEL_SPACING} m"));
            }
            let tile = &tiles[&tl];
            let (fmap, fmasks) = quad_bases(cm, plan, k, tile, cs, &mut bb, &mut dd);
            let sloped = dd.iter().any(|v| v[0] != 0.0 || v[2] != 0.0);
            if let Some(p) = &pre[k] {
                d0.clear();
                d0.extend_from_slice(&p.0);
            } else {
                heightsurface::displace(h, ox, oz, &bb, &dd, &mut d0);
            }
            for t in 0..tl {
                for s in 0..tl {
                    let v = d0[t * pl + s].abs();
                    if v > dev {
                        dev = v;
                    }
                }
            }
            // draw, count the clamp, then clip; everything after this uses the reconstructed d
            pp.clear();
            nn.clear();
            dfinal.clear();
            let gl = local[k].1;
            for t in 0..pl {
                for s in 0..pl {
                    let idx = t * pl + s;
                    let draw = ((d0[idx] / drange + 1.0) * 65535.0 / 2.0).round_ties_even();
                    if s < tl && t < tl && (draw < 0.0 || draw > 65535.0) {
                        clamped += 1;
                    }
                    let draw = clip_np(draw, 0.0, 65535.0) as u16;
                    let d = (draw as f64 * 2.0 / 65535.0 - 1.0) * drange;
                    dfinal.push(d);
                    let p = [bb[idx][0] + dd[idx][0] * d, bb[idx][1] + dd[idx][1] * d, bb[idx][2] + dd[idx][2] * d];
                    pp.push(p);
                    let at = (t0 + t) * aw + s0 + s;
                    disp[at] = draw;
                    tmap[at] = if polys[k].is_some() {
                        (gl as i64 + fmap[idx]) as u8
                    } else if tile.lower[idx] {
                        gl as u8
                    } else {
                        (gl + 1) as u8
                    };
                }
            }
            let eps = sp * 0.5;
            for t in 0..pl {
                for s in 0..pl {
                    let idx = t * pl + s;
                    let n = match &pre[k] {
                        Some(p) => p.1[idx],
                        None => heightsurface::normal(h, ox, oz, pp[idx], eps),
                    };
                    nn.push(n);
                    let at = ((t0 + t) * aw + s0 + s) * 4;
                    for c in 0..3 {
                        normal[at + c] = clip_np(((n[c] + 1.0) * 127.5).round_ties_even(), 0.0, 255.0) as u8;
                    }
                    normal[at + 3] = 128;
                }
            }
            if let Some(p) = &pre[k] {
                // fold: miss = residual + rounding
                for t in 0..tl {
                    for s in 0..tl {
                        let idx = t * pl + s;
                        let m = p.2[idx] + (dfinal[idx] - d0[idx]).abs() * norm3(dd[idx]);
                        // a sculpt texel its direction cannot bring onto the solid stays on its control quad: approximate up to solid::APPROX, a miss past it
                        let m = if cm.is_solid(k) && p.2[idx] <= jc3_core::solid::APPROX * scale { (dfinal[idx] - d0[idx]).abs() * norm3(dd[idx]) } else { m };
                        if m > 1.0 && std::env::var_os("JC3_S3D_DEBUG").is_some() {
                            eprintln!("{name}: quad {k} solid {} tile {tl} texel ({s},{t}) miss {m:.2} resid {:.2} d0 {:.2} dfinal {:.2} corners {:?} base {:?} dir {:?}", cm.is_solid(k), p.2[idx], d0[idx], dfinal[idx], cs, bb[idx], dd[idx]);
                        }
                        if m > miss {
                            miss = m;
                        }
                    }
                }
            } else if sloped {
                for t in 0..tl {
                    for s in 0..tl {
                        let m = heightsurface::miss(h, ox, oz, pp[t * pl + s]);
                        if m > miss {
                            miss = m;
                        }
                    }
                }
            }
            xw.clear();
            zw.clear();
            yy.clear();
            for p in &pp {
                xw.push(p[0] + ox);
                zw.push(p[2] + oz);
                yy.push(p[1]);
            }
            sink.tile(&TileView { k, s: s0, t: t0, pl, xw: &xw, zw: &zw, y: &yy, n: &nn });

            // W slabs, tri boxes
            let r = rank[k];
            let tile_pts = || (0..tl).flat_map(|t| (0..tl).map(move |s| t * pl + s));
            let up_mask = |idx: usize| tile.s(idx) >= tile.t(idx);
            if let Some(poly) = &polys[k] {
                let mut pts_c: Vec<V3> = poly.iter().map(|v| if v.kind == FanKind::Corner { cs[v.r as usize] } else { vpos(v.r) }).collect();
                pts_c.push([(cs[0][0] + cs[3][0]) / 2.0, (cs[0][1] + cs[3][1]) / 2.0, (cs[0][2] + cs[3][2]) / 2.0]);
                let m = poly.len();
                for j in 0..m {
                    let (ia, ib, ic) = fan_tri(m, j);
                    let (a, b, c) = (pts_c[ia], pts_c[ib], pts_c[ic]);
                    let fnv = cross(sub(b, a), sub(c, a));
                    let nl = norm3(fnv);
                    let fnv = if nl > 1e-9 { [fnv[0] / nl, fnv[1] / nl, fnv[2] / nl] } else { [0.0, 1.0, 0.0] };
                    let mask = &fmasks[j];
                    let any = tile_pts().any(|i| mask[i]);
                    let (lo_, hi_, bmin, bmax) = if any { slab(tile_pts().filter(|&i| mask[i]).map(|i| pp[i]), fnv) } else { slab(tile_pts().map(|i| pp[i]), fnv) };
                    prims[tstart[r] + j] = prim(lo_, hi_);
                    tri_boxes[tstart[r] + j] = (bmin, bmax);
                }
            } else {
                for (j, a_b_c, in_mask) in [(0usize, (cs[0], cs[2], cs[3]), true), (1, (cs[0], cs[3], cs[1]), false)] {
                    let (a, b, c) = a_b_c;
                    let mut fnv = cross(sub(b, a), sub(c, a));
                    let nl = norm3(fnv);
                    // a sliver's zero-area half (a given band quad: (X, X, Y)) has no face normal: its slab is taken upright
                    fnv = if nl == 0.0 { [0.0, 1.0, 0.0] } else { [fnv[0] / nl, fnv[1] / nl, fnv[2] / nl] };
                    let sel = tile_pts().filter(|&i| if in_mask { tile.lower[i] } else { up_mask(i) }).map(|i| pp[i]);
                    let (lo_, hi_, bmin, bmax) = slab(sel, fnv);
                    prims[tstart[r] + j] = prim(lo_, hi_);
                    tri_boxes[tstart[r] + j] = (bmin, bmax);
                }
            }
            let (need, c, lo, hi) = sphere_code(tile_pts().map(|i| pp[i]), lod);
            if lo[1] < ylo {
                ylo = lo[1];
            }
            if hi[1] > yhi {
                yhi = hi[1];
            }
            let (floor_, top) = sphere_codes(q.tile).unwrap();
            if need > CODE_MAX {
                return guard(Guard::SphereCodeMax, format!("{name}: a {tl}-texel quad needs sphere code {need} (> {CODE_MAX}, the 4-bit maximum)"));
            }
            if need > top {
                too_big += 1;
                if opts.sphere_strict && !sloped && strict.is_none() {
                    let e = SurfaceError::Guard(Guard::SphereCodeVanilla, format!("{name}: a {tl}-texel quad needs sphere code {need} (> {top}, vanilla's largest for that tile)"));
                    if !opts.relax {
                        return Err(e);
                    }
                    strict = Some(e.to_string());
                }
            }
            let word = sphere_word(c, need.max(floor_))?;
            quads_out[k] = QuadOut {
                sphere: word,
                qbox: [lo[0].floor() as i64, lo[1].floor() as i64, lo[2].floor() as i64, hi[0].ceil() as i64, hi[1].ceil() as i64, hi[2].ceil() as i64],
            };
        }
    }
    Ok(LoopOut { quads: quads_out, prims, tri_boxes, disp, normal, tmap, stats: MeshStats { clamped, too_big, dev, spacing, miss, ylo, yhi, fans: 0 }, strict })
}

/// The buffers and records built from a plan and the loop's results: the vertex records, indices, ids, `Vertices2`, the cull buckets and the `QuadInfos`.
pub fn assemble_mesh(cm: &ControlMesh, plan: Plan, lo: LoopOut) -> Result<MeshOut, SurfaceError> {
    let lod = cm.lod as u32;
    let name = format!("patch {}_{}_{}", cm.lod, cm.px, cm.pz);
    let nq = cm.quads.len();
    let Plan { aw, ah, order, rank, metrics, groups, ntri_q, tstart, ntri, place, local, gstart, ti, polys: _, fan_info, ext, mut vrefs } = plan;
    let LoopOut { quads: quads_out, prims, tri_boxes, disp, normal, tmap, mut stats, strict: _ } = lo;
    let qbox = |k: usize| {
        let b = quads_out[k].qbox;
        ([b[0] as f64, b[1] as f64, b[2] as f64], [b[3] as f64, b[4] as f64, b[5] as f64])
    };

    // vertex records, indices, ids, in rank order
    let mut gti = vec![0u8; ntri];
    let mut tri_ids = Vec::with_capacity(ntri);
    let (mut vbuf, mut ibuf) = (Vec::<VertexRef>::new(), Vec::<u16>::new());
    let mut nrec = 0usize;
    for (r, &k) in order.iter().enumerate() {
        vbuf.extend_from_slice(&vrefs[k]);
        let t0 = tstart[r];
        if let Some(f) = &fan_info[k] {
            let m = f.poly.len();
            for j in 0..m {
                let (_, ib, ic) = fan_tri(m, j);
                ibuf.extend([(nrec + f.ctr as usize) as u16, (nrec + f.recs[ib] as usize) as u16, (nrec + f.recs[ic] as usize) as u16]);
                gti[t0 + j] = (local[k].1 + j) as u8;
            }
        } else {
            ibuf.extend([nrec, nrec + 2, nrec + 3, nrec, nrec + 3, nrec + 1].map(|v| v as u16));
            gti[t0] = local[k].1 as u8;
            gti[t0 + 1] = (local[k].1 + 1) as u8;
        }
        tri_ids.extend((0..ntri_q[k]).map(|j| (r << 8 | j) as u32));
        nrec += vrefs[k].len();
    }
    let pbuf: Vec<VertexRaw> =
        cm.verts.iter().chain(ext.iter()).map(|v| VertexRaw { x: v.xr as u16, y: v.yr as u16, z: v.zr as u16, w: 0, dir: [v.dir[0], v.dir[1], v.dir[2], 0] }).collect();

    // Cull buckets: one quad each (vanilla land p50) while that fits LIMIT_BUCKETS, else the coarser keys of the quads
    let max_cells = cm.quads.iter().map(|q| q.cells.len()).max().unwrap_or(0).max(1);
    let mut level = 0usize;
    let keyed = loop {
        let mut keyed: HashMap<(i32, i32, i32), Vec<u32>> = HashMap::new();
        for (r, &k) in order.iter().enumerate() {
            let cells = &cm.quads[k].cells;
            let key = if cells.is_empty() { (i32::MIN, r as i32, 0) } else { cells[level.min(cells.len() - 1)] };
            keyed.entry(key).or_default().push(r as u32);
        }
        if keyed.len() <= LIMIT_BUCKETS || level >= max_cells {
            break keyed;
        }
        level += 1;
    };
    let mut lists: Vec<Vec<u32>> = keyed.into_values().collect();
    lists.sort_by_key(|v| v[0]);
    let buckets: Vec<Bucket> = lists
        .into_iter()
        .map(|ranks| {
            let mut lo = [f64::INFINITY; 3];
            let mut hi = [f64::NEG_INFINITY; 3];
            for &r in &ranks {
                let (blo, bhi) = qbox(order[r as usize]);
                for c in 0..3 {
                    lo[c] = lo[c].min(blo[c]);
                    hi[c] = hi[c].max(bhi[c]);
                }
            }
            Bucket { ranks, lo, hi }
        })
        .collect();
    if lod == 9 && buckets.len() > LIMIT_BUCKETS {
        return guard(Guard::Buckets, format!("{name}: {} buckets exceed the vanilla limit {LIMIT_BUCKETS}", buckets.len()));
    }
    if vbuf.len() > 65535 || cm.verts.len() + ext.len() > 65535 {
        return guard(Guard::VertexLimit, format!("{name}: {} vertex records, {} vertices", vbuf.len(), cm.verts.len() + ext.len()));
    }

    // QuadInfos and the per-quad records for RS-5, rank order
    let mut qinfo = vec![QuadInfoRaw::default(); nq];
    let mut records = vec![QuadRecord::default(); nq];
    for (r, &k) in order.iter().enumerate() {
        let (s0, t0) = place[k];
        let sg = cm.quads[k].tile as usize - 1;
        qinfo[r] = QuadInfoRaw {
            start_count: tstart[r] as u32 | (ntri_q[k] as u32) << 24,
            group_start: gstart[local[k].0] as u32,
            s0: s0 as u16,
            t0: t0 as u16,
            s1: (s0 + sg) as u16,
            t1: (t0 + sg) as u16,
            sphere: quads_out[k].sphere,
            metric: metrics[k] as f32,
        };
        records[r] = QuadRecord {
            k: k as u32,
            rank: r as u32,
            metric: metrics[k],
            tile: cm.quads[k].tile,
            s: s0 as u16,
            t: t0 as u16,
            ntri: ntri_q[k] as u32,
            vrefs: std::mem::take(&mut vrefs[k]),
            prims: prims[tstart[r]..tstart[r] + ntri_q[k]].to_vec(),
            tri_boxes: tri_boxes[tstart[r]..tstart[r] + ntri_q[k]].to_vec(),
            qbox: qbox(k),
            sphere: quads_out[k].sphere,
        };
    }
    stats.fans = fan_info.iter().filter(|f| f.is_some()).count();
    Ok(MeshOut {
        aw,
        ah,
        order: order.iter().map(|&k| k as u32).collect(),
        rank: rank.iter().map(|&r| r as u32).collect(),
        metrics,
        ntri_q: ntri_q.iter().map(|&n| n as u32).collect(),
        tstart: tstart.iter().map(|&n| n as u32).collect(),
        ntri,
        groups: groups.iter().map(|g| g.iter().map(|&k| k as u32).collect()).collect(),
        place: place.iter().map(|&(s, t)| (s as u16, t as u16)).collect(),
        local: local.iter().map(|&(g, b)| (g as u32, b as u32)).collect(),
        gstart: gstart.iter().map(|&g| g as u32).collect(),
        fans: fan_info,
        ext,
        records,
        qinfo,
        vbuf,
        pbuf,
        ibuf,
        ti,
        gti,
        tri_ids,
        prims,
        tri_boxes,
        buckets,
        disp,
        normal,
        tmap,
        stats,
    })
}

/// `write_mesh(tp, cm, H, ...)` minus the classes and the ADF, with this crate's own plan.
pub fn write_mesh<S: TileSink>(h: &HeightSampler<'_>, cm: &ControlMesh, opts: &MeshOpts, sink: &mut S) -> Result<MeshOut, SurfaceError> {
    write_mesh_limited(h, cm, opts, GROUP_TRIS, sink)
}

/// `write_mesh` with the group budget as a parameter (tests lower it: with tiles of at most 17 texels a group never reaches 256 triangles).
pub fn write_mesh_limited<S: TileSink>(h: &HeightSampler<'_>, cm: &ControlMesh, opts: &MeshOpts, group_limit: usize, sink: &mut S) -> Result<MeshOut, SurfaceError> {
    let plan = plan_mesh(cm, opts, group_limit)?;
    write_mesh_planned(h, cm, opts, plan, sink)
}

/// The loop and the assembly over a plan made elsewhere (RS-5's layout: [`Plan::from_layout`]).
pub fn write_mesh_planned<S: TileSink>(h: &HeightSampler<'_>, cm: &ControlMesh, opts: &MeshOpts, plan: Plan, sink: &mut S) -> Result<MeshOut, SurfaceError> {
    let lo = mesh_loop(h, cm, opts, &plan, sink)?;
    assemble_mesh(cm, plan, lo)
}
