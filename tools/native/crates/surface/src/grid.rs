//! `build_patch` (terrain_gen.py) without the classes: the uniform G x G grid patch of LOD 10-12 and of LOD 9 on the default mesh, with the 2 x 2 fine quads of
//! `split` (road cells, steep cells) and `edge_profile` on the edges they share with a coarse quad. Vertical directions only; one quad per group and bucket cell.
//!
//! The same seam as `write_mesh` (mesh.rs), in four parts:
//! 1. [`lattice`]: the control vertices and quads from the height sampler (`raws`, `yraw` after the T-junction fix-ups, the `(I, J, s)` cells): what RS-5's
//!    `GridMesh` takes.
//! 2. [`plan_grid`] / [`GridPlan::from_layout`]: metric, rank, atlas places, vertex records, `Vertices2`. `jc3_buffers::plan_grid` does the same work.
//! 3. [`grid_loop`]: the per-quad loop; it leaves `jc3_buffers::QuadOut` per quad, the slabs and boxes by triangle, the atlas arrays.
//! 4. [`assemble_grid`]: the buffers.
//!
//! [`build_patch`] is the four in a row with this crate's own plan.

use crate::consts::*;
use crate::error::{guard, Guard, SurfaceError};
use crate::geom::*;
use crate::mesh::{atlas_uv, slab, sphere_code, sphere_word};
use crate::out::*;
use jc3_buffers::{Layout, QuadOut};
use jc3_core::{clip_np, trunc_i64, HeightSampler, QuadInfoRaw, QuadRecord, TerrainPrimitive, VertexRaw, VertexRef};
use std::collections::{BTreeSet, HashMap};

/// The `split` argument of `build_patch`: `mask[j * G + i]` = the cell is split into 2 x 2 fine quads; `nb` = the neighbours' masks (west, east, south, north),
/// `None` where the neighbour has none; `tile` = the fine quads' tile edge (9, or 17).
#[derive(Clone, Debug)]
pub struct Split {
    pub mask: Vec<bool>,
    pub nb: [Option<Vec<bool>>; 4],
    pub tile: usize,
}

#[derive(Clone, Copy)]
pub struct GridIn<'a> {
    pub lod: u32,
    pub px: i32,
    pub pz: i32,
    /// `worldlayout.patch_origin(px, pz, size)`.
    pub ox: f64,
    pub oz: f64,
    pub grid: usize,
    pub split: Option<&'a Split>,
}

impl GridIn<'_> {
    fn size(&self) -> f64 {
        (512u32 << (self.lod - 9)) as f64
    }

    /// 2 when any cell is split (the patch then uses a 2G lattice), else 1.
    fn fine(&self) -> usize {
        if self.split.is_some_and(|s| s.mask.iter().any(|&b| b)) {
            2
        } else {
            1
        }
    }

    /// `cell_split(ci, cj)` of `build_patch`: the cell's own mask, or the neighbour's mask across the patch border (False where it has none).
    fn cell_split(&self, ci: i64, cj: i64) -> bool {
        let gg = self.grid as i64;
        if 0 <= ci && ci < gg && 0 <= cj && cj < gg {
            return self.split.is_some_and(|s| s.mask[(cj * gg + ci) as usize]);
        }
        let side = if ci < 0 {
            0
        } else if ci >= gg {
            1
        } else if cj < 0 {
            2
        } else {
            3
        };
        match self.split.and_then(|s| s.nb[side].as_ref()) {
            Some(m) => m[(cj.rem_euclid(gg) * gg + ci.rem_euclid(gg)) as usize],
            None => false,
        }
    }
}

/// The lattice of `build_patch`: `raws` the N + 1 raw positions along one side, `yraw` the (N + 1)^2 raw heights (row j along Z, column i along X) after the
/// T-junction fix-ups, `quads` the `(I, J, s)` cells in the order `build_patch` lists them, `ftile` the tile edge of the fine quads. This is `jc3_buffers::GridMesh`.
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct Lattice {
    pub f: usize,
    pub raws: Vec<i32>,
    pub yraw: Vec<i32>,
    pub quads: Vec<(i32, i32, i32)>,
    pub ftile: u8,
}

/// The control vertices and quads of a grid patch, quantised exactly like the engine decodes them; the fine quads' vertices between two coarse vertices of a line
/// shared with a coarse quad are moved onto the coarse edge (raw Y interpolated).
pub fn lattice(h: &HeightSampler<'_>, gi: &GridIn<'_>) -> Lattice {
    let (ox, oz) = (gi.ox, gi.oz);
    let (off, rng, div) = xz_pack(gi.lod);
    let g = gi.grid;
    let q = gi.size() / g as f64; // coarse quad edge (m)
    let f = gi.fine();
    let n = g * f;
    let raws: Vec<i64> = (0..=n).map(|i| ((i as f64 * q / f as f64 - off) * div / rng).round_ties_even() as i64).collect();
    let lx: Vec<f64> = raws.iter().map(|&r| r as f64 * rng / div + off).collect();
    let stride = n + 1;
    let mut yraw = vec![0i64; stride * stride];
    for j in 0..stride {
        for i in 0..stride {
            let v = ((h.height(lx[i] + ox, lx[j] + oz) + 128.0) * 65535.0 / 4352.0).round_ties_even();
            yraw[j * stride + i] = trunc_i64(clip_np(v, 0.0, 65535.0));
        }
    }
    let mut quads: Vec<(usize, usize, usize)> = Vec::new();
    if f == 1 {
        for j in 0..g {
            for i in 0..g {
                quads.push((i, j, 1));
            }
        }
    } else {
        let m = &gi.split.unwrap().mask;
        for j in 0..g {
            for i in 0..g {
                if m[j * g + i] {
                    for b in 0..2 {
                        for a in 0..2 {
                            quads.push((2 * i + a, 2 * j + b, 1));
                        }
                    }
                } else {
                    quads.push((2 * i, 2 * j, 2));
                }
            }
        }
        // fine-quad vertices between two coarse vertices, on a line shared with a coarse quad: onto the coarse edge
        for &(qi, qj, s) in &quads {
            if s != 1 {
                continue;
            }
            for (a, b) in [(0usize, 0usize), (1, 0), (0, 1), (1, 1)] {
                let (vi, vj) = (qi + a, qj + b);
                let avg = |p: i64, r: i64| ((p + r) as f64 / 2.0).round_ties_even() as i64;
                if vi % 2 == 0 && vj % 2 == 1 {
                    if !(gi.cell_split(vi as i64 / 2 - 1, vj as i64 / 2) && gi.cell_split(vi as i64 / 2, vj as i64 / 2)) {
                        yraw[vj * stride + vi] = avg(yraw[(vj - 1) * stride + vi], yraw[(vj + 1) * stride + vi]);
                    }
                } else if vi % 2 == 1 && vj % 2 == 0 && !(gi.cell_split(vi as i64 / 2, vj as i64 / 2 - 1) && gi.cell_split(vi as i64 / 2, vj as i64 / 2)) {
                    yraw[vj * stride + vi] = avg(yraw[vj * stride + vi - 1], yraw[vj * stride + vi + 1]);
                }
            }
        }
    }
    Lattice {
        f,
        raws: raws.iter().map(|&r| r as i32).collect(),
        yraw: yraw.iter().map(|&y| y as i32).collect(),
        quads: quads.iter().map(|&(i, j, s)| (i as i32, j as i32, s as i32)).collect(),
        ftile: if f == 2 { gi.split.map_or(TILE as u8, |s| s.tile as u8) } else { TILE as u8 },
    }
}

/// X (patch-local, dequantised) along one side and Y (`gy = yraw * 4352 / 65535 - 128`) of a lattice.
fn lx_gy(lod: u32, lat: &Lattice) -> (Vec<f64>, Vec<f64>) {
    let (off, rng, div) = xz_pack(lod);
    (lat.raws.iter().map(|&r| r as f64 * rng / div + off).collect(), lat.yraw.iter().map(|&y| y as f64 * 4352.0 / 65535.0 - 128.0).collect())
}

/// What the grid loop reads of the layout, indexed by the quad's index `k` in `Lattice::quads` unless the name says rank.
#[derive(Clone, Debug, Default)]
pub struct GridPlan {
    pub aw: usize,
    pub ah: usize,
    /// Quad by rank (descending metric, stable) and the inverse; the sort key.
    pub order: Vec<usize>,
    pub rank: Vec<usize>,
    pub metrics: Vec<f64>,
    /// The quad's tile origin in the atlas and its tile edge (17, or the fine tile).
    pub place: Vec<(usize, usize, usize)>,
    /// The four vertex records of each quad.
    pub vrefs: Vec<[VertexRef; 4]>,
    /// `Vertices2`.
    pub pbuf: Vec<VertexRaw>,
}

impl GridPlan {
    /// The plan RS-5's `plan_grid` made.
    pub fn from_layout(l: &Layout) -> GridPlan {
        GridPlan {
            aw: l.aw as usize,
            ah: l.ah as usize,
            order: l.order.iter().map(|&k| k as usize).collect(),
            rank: l.rank.iter().map(|&r| r as usize).collect(),
            metrics: l.metrics.clone(),
            place: (0..l.nq).map(|k| (l.place[k][0] as usize, l.place[k][1] as usize, l.tile[k] as usize)).collect(),
            vrefs: l.vrefs.iter().map(|v| [v[0], v[1], v[2], v[3]]).collect(),
            pbuf: l.verts2.clone(),
        }
    }
}

/// This crate's layout of a grid patch: `build_patch` up to its loop.
pub fn plan_grid(gi: &GridIn<'_>, lat: &Lattice) -> GridPlan {
    let (lx, gy) = lx_gy(gi.lod, lat);
    let stride = lat.raws.len();
    let f = lat.f;
    let quads: Vec<(usize, usize, usize)> = lat.quads.iter().map(|&(i, j, s)| (i as usize, j as usize, s as usize)).collect();
    let corners = |qi: usize, qj: usize, s: usize| -> [V3; 4] {
        let c = |a: usize, b: usize| [lx[qi + a], gy[(qj + b) * stride + qi + a], lx[qj + b]];
        [c(0, 0), c(s, 0), c(0, s), c(s, s)]
    };
    // per-quad corner heights -> metric (longest 3D edge squared) -> quad order (descending, stable)
    let metrics: Vec<f64> = quads
        .iter()
        .map(|&(qi, qj, s)| {
            let c = corners(qi, qj, s);
            let es = [sub(c[1], c[0]), sub(c[2], c[0]), sub(c[3], c[1]), sub(c[3], c[2]), sub(c[3], c[0])];
            let mut m = dot3(es[0], es[0]);
            for e in &es[1..] {
                let v = dot3(*e, *e);
                if v > m {
                    m = v;
                }
            }
            m
        })
        .collect();
    let mut order: Vec<usize> = (0..quads.len()).collect();
    order.sort_by(|&a, &b| (-metrics[a]).partial_cmp(&-metrics[b]).unwrap_or(std::cmp::Ordering::Equal));
    let nq = order.len();
    let mut rank = vec![0usize; nq];
    for (r, &k) in order.iter().enumerate() {
        rank[k] = r;
    }
    let per_row = ATLAS_W / PITCH;
    let aw = ATLAS_W;
    let mut ah = (nq.div_ceil(per_row) * PITCH).div_ceil(8) * 8;
    // Atlas tiles: (S, T, tile edge) per quad
    let ftile = lat.ftile as usize;
    let mut place = vec![(0usize, 0usize, TILE); nq];
    if f == 1 || ftile == TILE {
        for (r, &k) in order.iter().enumerate() {
            place[k] = ((r % per_row) * PITCH, (r / per_row) * PITCH, TILE);
        }
    } else {
        let big: Vec<usize> = (0..nq).filter(|&r| quads[order[r]].2 != 1).collect();
        let small: Vec<usize> = (0..nq).filter(|&r| quads[order[r]].2 == 1).collect();
        for (n, &r) in big.iter().enumerate() {
            place[order[r]] = ((n % per_row) * PITCH, (n / per_row) * PITCH, TILE);
        }
        let top = big.len().div_ceil(per_row) * PITCH;
        let sp = ATLAS_W / (ftile + 1);
        for (n, &r) in small.iter().enumerate() {
            place[order[r]] = ((n % sp) * (ftile + 1), top + (n / sp) * (ftile + 1), ftile);
        }
        ah = (top + small.len().div_ceil(sp) * (ftile + 1)).div_ceil(8) * 8;
    }
    // Vertices: the 4 corners of each quad with their own atlas UV; Vertices2 over the used lattice points, sorted by (row, column)
    let mut used_set: BTreeSet<(usize, usize)> = BTreeSet::new();
    for &(qi, qj, s) in &quads {
        for a in 0..2 {
            for b in 0..2 {
                used_set.insert((qj + b * s, qi + a * s));
            }
        }
    }
    let used: Vec<(usize, usize)> = used_set.into_iter().collect();
    let vid: HashMap<(usize, usize), u32> = used.iter().enumerate().map(|(k, &p)| (p, k as u32)).collect();
    let vrefs: Vec<[VertexRef; 4]> = (0..nq)
        .map(|k| {
            let (qi, qj, s) = quads[k];
            let (s0, t0, tl) = place[k];
            let sg = tl - 1;
            let mut v4 = [VertexRef::default(); 4];
            for (m, (a, b)) in [(0usize, 0usize), (1, 0), (0, 1), (1, 1)].into_iter().enumerate() {
                let (u, v) = atlas_uv(s0 + a * sg, t0 + b * sg, aw, ah);
                v4[m] = VertexRef { vid: vid[&(qj + b * s, qi + a * s)], u, v };
            }
            v4
        })
        .collect();
    let pbuf: Vec<VertexRaw> =
        used.iter().map(|&(jj, ii)| VertexRaw { x: lat.raws[ii] as u16, y: lat.yraw[jj * stride + ii] as u16, z: lat.raws[jj] as u16, w: 0, dir: [0, 127, 0, 0] }).collect();
    GridPlan { aw, ah, order, rank, metrics, place, vrefs, pbuf }
}

/// `edge_profile(H, lxc, fixed, vertical, u, ox, oz)` for one point: H at the coarse quad's edge texels (every 1/16 of the coarse quad), linear in between.
fn edge_profile(h: &HeightSampler<'_>, lxc: &[f64], fixed: f64, vertical: bool, u: f64, ox: f64, oz: f64) -> f64 {
    let seg = (TILE - 1) as f64;
    // np.searchsorted(lxc, u, "right") - 1, clipped to 0 .. len - 2
    let c = (lxc.partition_point(|&v| v <= u) as i64 - 1).clamp(0, lxc.len() as i64 - 2) as usize;
    let w = lxc[c + 1] - lxc[c];
    let f = (u - lxc[c]) / w * seg;
    let t0 = clip_np((f + 1e-9).floor(), 0.0, (TILE - 2) as f64);
    let g = clip_np(f - t0, 0.0, 1.0);
    let u0 = lxc[c] + t0 / seg * w;
    let u1 = lxc[c] + (t0 + 1.0) / seg * w;
    let at = |v: f64| if vertical { h.height(fixed + ox + 0.0 * v, v + oz) } else { h.height(v + ox, fixed + oz + 0.0 * v) };
    let y0 = at(u0);
    if g > 0.0 {
        y0 * (1.0 - g) + at(u1) * g
    } else {
        y0
    }
}

/// The vanilla limits of a LOD 9 grid patch: atlas height, atlas texels and cull buckets share one message in Python. (On LOD 9 the texel spacing guard stops a grid
/// of more than 24 cells first, so valid inputs never reach this; it is a function of its own so that the guard is tested.)
pub fn check_limits(lod: u32, aw: usize, ah: usize, buckets: usize, name: &str) -> Result<(), SurfaceError> {
    if lod == 9 && (ah > LIMIT_ATLAS_H || aw * ah > LIMIT_TEXELS || buckets > LIMIT_BUCKETS) {
        return guard(Guard::AtlasLimit, format!("{name}: atlas {aw}x{ah}, {buckets} buckets exceed the vanilla limits"));
    }
    Ok(())
}

/// What the grid loop leaves: per quad `k` the sphere word and box (RS-5's `QuadOut`), the slabs and boxes by triangle (`2 * rank + m`), the atlas arrays.
#[derive(Clone, Debug, Default)]
pub struct GridLoopOut {
    pub quads: Vec<QuadOut>,
    pub prims: Vec<TerrainPrimitive>,
    pub tri_boxes: Vec<(V3, V3)>,
    pub disp: Vec<u16>,
    pub normal: Vec<u8>,
    pub tmap: Vec<u8>,
    pub clamped: i64,
    pub ylo: f64,
    pub yhi: f64,
}

/// The per-quad loop of `build_patch`, in rank order. `sink` sees the texels of every quad in the order the classes are called (`TileView::k` is the quad's index).
pub fn grid_loop<S: TileSink>(h: &HeightSampler<'_>, gi: &GridIn<'_>, lat: &Lattice, plan: &GridPlan, sink: &mut S) -> Result<GridLoopOut, SurfaceError> {
    let lod = gi.lod;
    let (ox, oz) = (gi.ox, gi.oz);
    let name = format!("patch {}_{}_{}", lod, gi.px, gi.pz);
    let drange = disp_range(lod);
    let q = gi.size() / gi.grid as f64;
    let f = lat.f;
    let (lx, gy) = lx_gy(lod, lat);
    let stride = lat.raws.len();
    let nq = lat.quads.len();
    let (aw, ah) = (plan.aw, plan.ah);
    let corners = |qi: usize, qj: usize, s: usize| -> [V3; 4] {
        let c = |a: usize, b: usize| [lx[qi + a], gy[(qj + b) * stride + qi + a], lx[qj + b]];
        [c(0, 0), c(s, 0), c(0, s), c(s, s)]
    };
    let mut disp = vec![32768u16; ah * aw];
    let mut tmap = vec![0u8; ah * aw];
    let mut normal = vec![0u8; ah * aw * 4];
    let (mut clamped, mut ylo, mut yhi) = (0i64, 1e9f64, -1e9f64);
    let lxc: Vec<f64> = lx.iter().step_by(f).copied().collect();
    let mut quads_out = vec![QuadOut::default(); nq];
    let mut prims = vec![TerrainPrimitive::default(); 2 * nq];
    let mut tri_boxes = vec![([0.0; 3], [0.0; 3]); 2 * nq];
    let (mut xs, mut zs, mut ysurf) = (Vec::<f64>::new(), Vec::<f64>::new(), Vec::<f64>::new());
    let mut nrm: Vec<V3> = Vec::new();
    let mut yv: Vec<f64> = Vec::new();
    let mut ptile: Vec<V3> = Vec::new();

    for (rank, &qk) in plan.order.iter().enumerate() {
        let (qi, qj, s) = (lat.quads[qk].0 as usize, lat.quads[qk].1 as usize, lat.quads[qk].2 as usize);
        let (s0, t0, tl) = plan.place[qk];
        let (pl, sg) = (tl + 1, tl - 1);
        if lod == 9 && (lx[qi + s] - lx[qi]) / (sg as f64) < MIN_TEXEL_SPACING {
            return guard(Guard::TexelSpacing, format!("{name}: texel spacing {:.2} m < {MIN_TEXEL_SPACING} m", (lx[qi + s] - lx[qi]) / sg as f64));
        }
        let toff: Vec<f64> = (0..pl).map(|i| i as f64 / sg as f64).collect();
        // Texel grid of the tile: local position, plane height, true height, displacement
        let dxq = lx[qi + s] - lx[qi];
        let dzq = lx[qj + s] - lx[qj];
        let (y00, y10, y01, y11) = (gy[qj * stride + qi], gy[qj * stride + qi + s], gy[(qj + s) * stride + qi], gy[(qj + s) * stride + qi + s]);
        let xl: Vec<f64> = (0..pl).map(|i| lx[qi] + toff[i] * dxq).collect();
        let zl: Vec<f64> = (0..pl).map(|j| lx[qj] + toff[j] * dzq).collect();
        let mut plane = vec![0.0f64; pl * pl];
        let mut lower = vec![false; pl * pl];
        yv.clear();
        for j in 0..pl {
            for i in 0..pl {
                let (s_, t_) = (toff[i], toff[j]);
                let lw = s_ <= t_;
                lower[j * pl + i] = lw;
                plane[j * pl + i] = if lw { y00 + (y11 - y01) * s_ + (y01 - y00) * t_ } else { y00 + (y10 - y00) * s_ + (y11 - y10) * t_ };
                yv.push(h.height(xl[i] + ox, zl[j] + oz));
            }
        }
        if s == 1 && f == 2 {
            // fine quad: edges shared with a coarse quad get its surface
            let (ci, cj) = (qi as i64, qj as i64);
            if qi % 2 == 0 && !gi.cell_split(ci / 2 - 1, cj / 2) {
                for (j, &z) in zl.iter().enumerate().take(tl) {
                    yv[j * pl] = edge_profile(h, &lxc, lx[qi], true, z, ox, oz);
                }
            }
            if (qi + 1) % 2 == 0 && !gi.cell_split((ci + 1) / 2, cj / 2) {
                for (j, &z) in zl.iter().enumerate().take(tl) {
                    yv[j * pl + sg] = edge_profile(h, &lxc, lx[qi + 1], true, z, ox, oz);
                }
            }
            if qj % 2 == 0 && !gi.cell_split(ci / 2, cj / 2 - 1) {
                for (i, &x) in xl.iter().enumerate().take(tl) {
                    yv[i] = edge_profile(h, &lxc, lx[qj], false, x, ox, oz);
                }
            }
            if (qj + 1) % 2 == 0 && !gi.cell_split(ci / 2, (cj + 1) / 2) {
                for (i, &x) in xl.iter().enumerate().take(tl) {
                    yv[sg * pl + i] = edge_profile(h, &lxc, lx[qj + 1], false, x, ox, oz);
                }
            }
        }
        // d = Y - plane, draw, reconstruct
        ysurf.clear();
        for j in 0..pl {
            for i in 0..pl {
                let idx = j * pl + i;
                let d = yv[idx] - plane[idx];
                let draw = ((d / drange + 1.0) * 65535.0 / 2.0).round_ties_even();
                if i < tl && j < tl && (draw < 0.0 || draw > 65535.0) {
                    clamped += 1;
                }
                let draw = clip_np(draw, 0.0, 65535.0) as u16;
                let d = (draw as f64 * 2.0 / 65535.0 - 1.0) * drange;
                ysurf.push(plane[idx] + d); // surface as the engine reconstructs it
                let at = (t0 + j) * aw + s0 + i;
                disp[at] = draw;
                tmap[at] = if lower[idx] { 0 } else { 1 };
            }
        }
        // World-space normal from the heightmap (central differences), RGB = n * 0.5 + 0.5, A = 128
        let eps = q * s as f64 / f as f64 / sg as f64 * 0.5; // half a texel
        nrm.clear();
        xs.clear();
        zs.clear();
        for j in 0..pl {
            for i in 0..pl {
                let (x, z) = (xl[i] + ox, zl[j] + oz);
                let hx = h.height(x + eps, z) - h.height(x - eps, z);
                let hz = h.height(x, z + eps) - h.height(x, z - eps);
                let nv = [-hx, 2.0 * eps, -hz];
                let l = (nv[0] * nv[0] + nv[1] * nv[1] + nv[2] * nv[2]).sqrt();
                let nv = [nv[0] / l, nv[1] / l, nv[2] / l];
                nrm.push(nv);
                xs.push(x);
                zs.push(z);
                let at = ((t0 + j) * aw + s0 + i) * 4;
                for c in 0..3 {
                    normal[at + c] = clip_np(((nv[c] + 1.0) * 127.5).round_ties_even(), 0.0, 255.0) as u8;
                }
                normal[at + 3] = 128;
            }
        }
        sink.tile(&TileView { k: qk, s: s0, t: t0, pl, xw: &xs, zw: &zs, y: &ysurf, n: &nrm });

        // Geometry below uses the tile itself, not the gutter. W slabs: MinW = -min(n.P), MaxW = -max(n.P) over the triangle's texels (n = face normal)
        ptile.clear();
        for j in 0..tl {
            for i in 0..tl {
                ptile.push([xl[i], ysurf[j * pl + i], zl[j]]);
            }
        }
        let cs = corners(qi, qj, s);
        for (m, (is_lower, (a, b, c))) in [(true, (cs[0], cs[2], cs[3])), (false, (cs[0], cs[3], cs[1]))].into_iter().enumerate() {
            let mut fnv = cross(sub(b, a), sub(c, a));
            let nl = norm3(fnv);
            fnv = [fnv[0] / nl, fnv[1] / nl, fnv[2] / nl];
            let sel = (0..tl * tl).filter(|&p| {
                let (i, j) = (p % tl, p / tl);
                if is_lower {
                    lower[j * pl + i]
                } else {
                    toff[i] >= toff[j]
                }
            });
            let (lo_, hi_, bmin, bmax) = slab(sel.map(|p| ptile[p]), fnv);
            prims[2 * rank + m] = TerrainPrimitive { min_w: -lo_, max_w: -hi_, detail_min_w: -lo_, detail_max_w: -hi_ };
            tri_boxes[2 * rank + m] = (bmin, bmax);
        }
        // QuadInfo: bounding sphere
        let (need, c, lo, hi) = sphere_code(ptile.iter().copied(), lod);
        if lo[1] < ylo {
            ylo = lo[1];
        }
        if hi[1] > yhi {
            yhi = hi[1];
        }
        if need > CODE_MAX {
            return guard(Guard::SphereCodeMax, format!("{name}: a quad at ({:.0}, {:.0}) needs sphere code {need} (> {CODE_MAX}, the 4-bit maximum): {:.0} m of height in one quad", gi.ox + (lo[0] + hi[0]) / 2.0, gi.oz + (lo[2] + hi[2]) / 2.0, hi[1] - lo[1]));
        }
        let word = sphere_word(c, need)?;
        quads_out[qk] = QuadOut {
            sphere: word,
            qbox: [lo[0].floor() as i64, lo[1].floor() as i64, lo[2].floor() as i64, hi[0].ceil() as i64, hi[1].ceil() as i64, hi[2].ceil() as i64],
        };
    }
    Ok(GridLoopOut { quads: quads_out, prims, tri_boxes, disp, normal, tmap, clamped, ylo, yhi })
}

/// The buffers and records built from a plan and the loop's results: indices, `QuadInfos`, the cull buckets (one per coarse cell), the limits.
pub fn assemble_grid(gi: &GridIn<'_>, lat: &Lattice, plan: GridPlan, lo: GridLoopOut) -> Result<GridOut, SurfaceError> {
    let lod = gi.lod;
    let name = format!("patch {}_{}_{}", lod, gi.px, gi.pz);
    let nq = lat.quads.len();
    let f = lat.f;
    let GridPlan { aw, ah, order, metrics, place, vrefs, pbuf, .. } = plan;
    let GridLoopOut { quads: quads_out, prims, tri_boxes, disp, normal, tmap, clamped, ylo, yhi } = lo;
    let qbox = |k: usize| {
        let b = quads_out[k].qbox;
        ([b[0] as f64, b[1] as f64, b[2] as f64], [b[3] as f64, b[4] as f64, b[5] as f64])
    };
    let mut records = vec![QuadRecord::default(); nq];
    let mut qinfo = vec![QuadInfoRaw::default(); nq];
    let (mut vbuf, mut ibuf) = (Vec::<VertexRef>::new(), Vec::<u16>::new());
    for (rank, &k) in order.iter().enumerate() {
        let (s0, t0, tl) = place[k];
        let sg = tl - 1;
        let base = vbuf.len();
        vbuf.extend_from_slice(&vrefs[k]);
        ibuf.extend([base, base + 2, base + 3, base, base + 3, base + 1].map(|v| v as u16));
        qinfo[rank] = QuadInfoRaw {
            start_count: (2 * rank) as u32 | 2 << 24,
            group_start: (2 * rank) as u32,
            s0: s0 as u16,
            t0: t0 as u16,
            s1: (s0 + sg) as u16,
            t1: (t0 + sg) as u16,
            sphere: quads_out[k].sphere,
            metric: metrics[k] as f32,
        };
        records[rank] = QuadRecord {
            k: k as u32,
            rank: rank as u32,
            metric: metrics[k],
            tile: tl as u8,
            s: s0 as u16,
            t: t0 as u16,
            ntri: 2,
            vrefs: vrefs[k].to_vec(),
            prims: prims[2 * rank..2 * rank + 2].to_vec(),
            tri_boxes: tri_boxes[2 * rank..2 * rank + 2].to_vec(),
            qbox: qbox(k),
            sphere: quads_out[k].sphere,
        };
    }
    // Cull buckets: one per coarse cell (its 1 or 4 quads, ascending), ordered by first quad (vanilla order); AABB = union
    let mut cells: HashMap<(i32, i32), Vec<u32>> = HashMap::new();
    for (rank, &k) in order.iter().enumerate() {
        let (qi, qj, _) = lat.quads[k];
        cells.entry((qi / f as i32, qj / f as i32)).or_default().push(rank as u32);
    }
    let mut lists: Vec<Vec<u32>> = cells.into_values().collect();
    lists.sort_by_key(|v| v[0]);
    let buckets: Vec<Bucket> = lists
        .into_iter()
        .map(|ranks| {
            let mut blo = [f64::INFINITY; 3];
            let mut bhi = [f64::NEG_INFINITY; 3];
            for &r in &ranks {
                let (l, u) = qbox(order[r as usize]);
                for c in 0..3 {
                    blo[c] = blo[c].min(l[c]);
                    bhi[c] = bhi[c].max(u[c]);
                }
            }
            Bucket { ranks, lo: blo, hi: bhi }
        })
        .collect();
    check_limits(lod, aw, ah, buckets.len(), &name)?;
    if vbuf.len() > 65535 {
        return guard(Guard::VertexLimit, format!("{name}: {} vertex records", vbuf.len()));
    }
    Ok(GridOut {
        aw,
        ah,
        nq,
        records,
        qinfo,
        vbuf,
        pbuf,
        ibuf,
        prims,
        tri_boxes,
        buckets,
        disp,
        normal,
        tmap,
        clamped,
        too_big: 0, // build_patch never writes a code above the tile's range: it refuses above 15
        ylo,
        yhi,
    })
}

/// `build_patch(tp, lod, px, pz, H, grid, ...)` minus the classes and the ADF, with this crate's own lattice and plan.
pub fn build_patch<S: TileSink>(h: &HeightSampler<'_>, gi: &GridIn<'_>, sink: &mut S) -> Result<GridOut, SurfaceError> {
    let lat = lattice(h, gi);
    let plan = plan_grid(gi, &lat);
    build_patch_planned(h, gi, &lat, plan, sink)
}

/// The loop and the assembly over a lattice and a plan made elsewhere (RS-5's `plan_grid`: [`GridPlan::from_layout`]).
pub fn build_patch_planned<S: TileSink>(h: &HeightSampler<'_>, gi: &GridIn<'_>, lat: &Lattice, plan: GridPlan, sink: &mut S) -> Result<GridOut, SurfaceError> {
    let lo = grid_loop(h, gi, lat, &plan, sink)?;
    assemble_grid(gi, lat, plan, lo)
}
