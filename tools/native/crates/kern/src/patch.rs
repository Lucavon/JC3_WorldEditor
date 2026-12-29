//! The geometry of a patch for the one-call path (`whole.rs`): the mesher (RS-4), the layout and buffers (RS-5), the surface loop (RS-3).
//!
//! A [`Worker`] is made once per process from the height sampler (`jc3_h_open`), the shared texel tables of the run (a seam-format image, `Case::from_bytes`), the climate raster
//! (the mapped `zones.npy`, Python's memory) and the constants the Python modules hold (world box, slope tangents, fan switch, the collision template). A [`PatchRes`] is one patch
//! in flight: the geometry keeps the texels of every `texel_classes` call in a `TileStore`, and [`finish`] assembles the six buffers (zlib level 9) and the collision packfile.

use crate::{guard, HHandle};
use jc3_buffers::{assemble, collision, plan_adaptive, plan_grid, Buffers, GridMesh, Layout, Params, PatchOut, QuadOut};
use jc3_core::seam::Case;
use jc3_core::{ControlMesh, KernelError, TerrainPrimitive};
use jc3_mesher::{far_mesh, patch_mesh, uniform_mesh, Diagonal, Directions, MeshParams, Patch};
use jc3_surface::{fan_polygon_lists, grid_loop, lattice, mesh_loop, GridIn, GridPlan, MeshOpts, Plan, Split, TileStore};
use jc3_texel::seamio::CtxTables;
use std::path::Path;

// ---------------------------------------------------------------------------------------------------------------- ABI structs

/// What a worker is made of (`jc3_worker_open`). Pointers stay Python's and must live as long as the worker.
#[repr(C)]
pub struct WorkerCfg {
    /// `worldlayout.world_box()`: x0, z0, x1, z1.
    pub world_box: [f64; 4],
    /// `math.tan(math.radians(SLOPE_FROM))` and `(SLOPE_TO)`.
    pub tan_from: f64,
    pub tan_to: f64,
    /// `terrain_mesh_adaptive.FANS`.
    pub fans: i32,
    pub forest: i32,
    pub soft: i32,
    pub _pad: i32,
    /// `terrain_physics.PACK_TEMPLATE`.
    pub template: *const u8,
    pub template_len: i64,
    /// The shared texel tables, a seam-format image (`native_patch.py`), or null: no classes.
    pub ctx: *const u8,
    pub ctx_len: i64,
    /// The whole climate raster (`rows * cols * zones` bytes, row-major), or null.
    pub raster: *const u8,
    pub raster_rows: i64,
    pub raster_cols: i64,
}

/// One LOD 9 patch from the mesher (`mode` 0: `heightfield_mesh`; 1: `uniform_mesh` with `grid`).
pub struct AdaptiveIn {
    pub lod: i32,
    pub px: i32,
    pub pz: i32,
    pub mode: i32,
    /// `worldlayout.patch_origin(px, pz, size)`.
    pub ox: f64,
    pub oz: f64,
    pub budget: i64,
    pub tol: f64,
    pub grid: i64,
    /// 0 vertical, 1 slope, 2 rim.
    pub directions: i32,
    /// `terrain_mesh_adaptive.RELAX`.
    pub relax: i32,
}

/// `terrain_gen.build_patch`'s arguments.
pub struct GridCfg {
    pub lod: i32,
    pub px: i32,
    pub pz: i32,
    /// 0: no split. Else the fine tile, and `mask` / `nb` are `grid * grid` bytes, `nb` in the order w, e, s, n (null: that neighbour has none).
    pub split_tile: i32,
    pub ox: f64,
    pub oz: f64,
    pub grid: i64,
    pub mask: *const u8,
    pub nb: [*const u8; 4],
}

// ---------------------------------------------------------------------------------------------------------------- handles

pub const ID_DISP: i32 = 0;
pub const ID_NORMAL: i32 = 1;
pub const ID_TMAP: i32 = 2;
/// 3..=8: Indices, Vertices, Vertices2, QuadInfos, TriangleIndices, GroupTriIndices, zlib level 9.
pub const ID_BUF0: i32 = 3;
/// f64 x 4 per triangle: MinW, MaxW, DetailMinW, DetailMaxW.
pub const ID_PRIMS: i32 = 9;
/// i64 x 8 per bucket: start, count, lo x 3, hi x 3.
pub const ID_BUCKETS: i32 = 10;
pub const ID_QUADBUF: i32 = 11;
/// f64 x 6.
pub const ID_BBOX: i32 = 12;
pub const ID_STATS: i32 = 13;
pub const ID_TRI_IDS: i32 = 14;
/// i64: IndexTypeSize, Index, Vertex, Vertex2, QuadInfos, TriangleIndices, GroupTriIndices (the Uncompressed*Size values).
pub const ID_SIZES: i32 = 15;
pub const ID_PACK: i32 = 16;
/// f64 x 4 per call: the box of the texels' X and Z (`min X, min Z, max X, max Z`).
pub const ID_TILE_BOXES: i32 = 17;
pub(crate) const N_BLOBS: usize = 18;

/// The stats array (`ID_STATS`, float64): see `patch_stats`.
pub const STATS_LEN: usize = 19;

pub struct Worker {
    pub(crate) hh: *const HHandle,
    pub(crate) params: Params,
    pub(crate) tan_from: f64,
    pub(crate) tan_to: f64,
    pub(crate) fans: bool,
    pub(crate) forest: bool,
    pub(crate) soft: bool,
    pub(crate) template: Vec<u8>,
    pub(crate) ctx: Option<Case>,
    /// The texel tables decoded from `ctx`, once for all the worker's patches.
    pub(crate) tables: Option<CtxTables>,
    pub(crate) raster: *const u8,
    pub(crate) raster_rows: usize,
    pub(crate) raster_cols: usize,
    /// RS-9: what the whole-patch path adds (`whole.rs`).
    pub(crate) whole: crate::whole::WholeCfg,
}

// The worker is read-only once open. The pointers are Python's memory (the sampler's handle, the mapped climate raster), kept alive by the caller for the worker's life.
// The whole-patch path (`whole.rs`) shares a `&Worker` between threads and keeps its scratch in thread locals.
unsafe impl Send for Worker {}
unsafe impl Sync for Worker {}

pub struct PatchRes {
    pub(crate) adaptive: bool,
    pub(crate) lod: i32,
    pub(crate) layout: Layout,
    pub(crate) quads: Vec<QuadOut>,
    pub(crate) ylo: f64,
    pub(crate) yhi: f64,
    pub(crate) tri_boxes: Vec<(jc3_surface::V3, jc3_surface::V3)>,
    pub(crate) store: TileStore,
    pub(crate) aw: usize,
    pub(crate) ah: usize,
    pub(crate) blobs: Vec<Vec<u8>>,
    pub(crate) bufs: Option<Buffers>,
    /// `LoopOut::strict`.
    pub(crate) strict: Option<String>,
}

pub(crate) unsafe fn slice<'a, T>(p: *const T, n: i64) -> &'a [T] {
    if p.is_null() || n <= 0 {
        &[]
    } else {
        std::slice::from_raw_parts(p, n as usize)
    }
}

pub(crate) fn bad(m: &str) -> KernelError {
    KernelError::BadInput(m.into())
}

pub(crate) fn refuse(m: &str) -> KernelError {
    KernelError::Refused(m.into())
}

pub(crate) fn bytes_of<T: bytemuck::NoUninit>(v: &[T]) -> Vec<u8> {
    bytemuck::cast_slice(v).to_vec()
}

pub(crate) fn f64s(v: &[f64]) -> Vec<u8> {
    bytes_of(v)
}

pub(crate) fn i64s(v: &[i64]) -> Vec<u8> {
    bytes_of(v)
}

/// `jc3_worker_open`: `*out` is the worker; free it with `jc3_worker_close`. `h` is a sampler from `jc3_h_open` that stays open as long as the worker.
#[no_mangle]
pub unsafe extern "C" fn jc3_worker_open(h: *const HHandle, cfg: *const WorkerCfg, out: *mut *mut Worker) -> i32 {
    guard(|| {
        if h.is_null() || cfg.is_null() {
            return Err(bad("a worker needs a sampler and a config"));
        }
        let c = &*cfg;
        (*h).sampler()?; // the sampler must open now, not in the first patch
        let ctx = if c.ctx.is_null() { None } else { Some(Case::from_bytes(Path::new("texel tables"), slice(c.ctx, c.ctx_len))?) };
        let w = Worker {
            hh: h,
            params: Params::reference(c.world_box),
            tan_from: c.tan_from,
            tan_to: c.tan_to,
            fans: c.fans != 0,
            forest: c.forest != 0,
            soft: c.soft != 0,
            template: slice(c.template, c.template_len).to_vec(),
            tables: ctx.as_ref().map(CtxTables::new),
            ctx,
            raster: c.raster,
            raster_rows: c.raster_rows.max(0) as usize,
            raster_cols: c.raster_cols.max(0) as usize,
            whole: Default::default(),
        };
        *out = Box::into_raw(Box::new(w));
        Ok(())
    })
}

#[no_mangle]
pub unsafe extern "C" fn jc3_worker_close(w: *mut Worker) {
    if !w.is_null() {
        drop(Box::from_raw(w));
    }
}

// ---------------------------------------------------------------------------------------------------------------- the geometry

pub(crate) fn tile_boxes(store: &TileStore) -> Vec<f64> {
    let mut out = Vec::with_capacity(store.tiles.len() * 4);
    for t in &store.tiles {
        let (a, b) = (t.at as usize, t.at as usize + t.pl as usize * t.pl as usize);
        let (mut x0, mut z0, mut x1, mut z1) = (f64::INFINITY, f64::INFINITY, f64::NEG_INFINITY, f64::NEG_INFINITY);
        for i in a..b {
            // numpy's min / max: a NaN would win; none occurs (the Newton clamps), and Python's float(x.min()) would then be NaN as well
            x0 = jc3_core::min_np(x0, store.xw[i]);
            x1 = jc3_core::max_np(x1, store.xw[i]);
            z0 = jc3_core::min_np(z0, store.zw[i]);
            z1 = jc3_core::max_np(z1, store.zw[i]);
        }
        out.extend_from_slice(&[x0, z0, x1, z1]);
    }
    out
}

pub(crate) fn prims_blob(l: &[TerrainPrimitive]) -> Vec<u8> {
    let v: Vec<f64> = l.iter().flat_map(|p| [p.min_w, p.max_w, p.detail_min_w, p.detail_max_w]).collect();
    f64s(&v)
}

/// `stats`: quads, aw, ah, ylo, yhi, clamped, too_big, triangles, fans, groups, dev, spacing, miss, the quads per tile edge (3, 5, 9, 17), the number of calls.
#[allow(clippy::too_many_arguments)]
pub(crate) fn stats_blob(
    nq: usize,
    aw: usize,
    ah: usize,
    ylo: f64,
    yhi: f64,
    clamped: i64,
    too_big: i64,
    ntri: usize,
    fans: usize,
    groups: usize,
    dev: f64,
    spacing: f64,
    miss: f64,
    tiles: [usize; 4],
    ncalls: usize,
) -> Vec<u8> {
    let v: [f64; STATS_LEN] = [
        nq as f64,
        aw as f64,
        ah as f64,
        ylo,
        yhi,
        clamped as f64,
        too_big as f64,
        ntri as f64,
        fans as f64,
        groups as f64,
        dev,
        spacing,
        miss,
        tiles[0] as f64,
        tiles[1] as f64,
        tiles[2] as f64,
        tiles[3] as f64,
        ncalls as f64,
        0.0,
    ];
    f64s(&v)
}

pub(crate) fn new_blobs() -> Vec<Vec<u8>> {
    vec![Vec::new(); N_BLOBS]
}

/// The geometry of one adaptive (or uniform-with-slope) LOD 9 patch, or of a LOD 10 .. 12 patch a 3D sculpt reaches: the mesher, the fan polygons, RS-5's layout, RS-3's
/// loop. None (mode 3 only): the patch shows no sculpt, its grid is the one to build.
pub(crate) fn geometry_adaptive(w: &Worker, a: &AdaptiveIn) -> Result<Option<PatchRes>, KernelError> {
    let hs = unsafe { (*w.hh).sampler()? };
    let dirs = match a.directions {
        0 => Directions::Vertical,
        1 => Directions::Slope,
        2 => Directions::Rim,
        d => return Err(bad(&format!("directions {d}"))),
    };
    let patch = Patch::new(a.lod as u8, a.px, a.pz, a.ox, a.oz);
    // mode 0: the one LOD 9 mesher (height field, folds, 3D sculpt), the same call the live sculpt preview makes
    let (cm, layout): (ControlMesh, _) = match a.mode {
        // a sculpt's long quads take larger tiles (`MeshParams::step_aim`); an atlas that refuses them steps the aim down (`jc3_mesher::step_aims`, the ladder
        // the vanilla fill uses too); with the aim off this is one try, as before
        0 => {
            let mp = MeshParams::new(a.budget, a.tol, Diagonal::Best, dirs, w.tan_from, w.tan_to);
            let mut last = None;
            let mut got = None;
            for aim in jc3_mesher::step_aims(mp.step_aim) {
                let mut q = mp.clone();
                q.step_aim = aim;
                let cm = patch_mesh(&hs, &patch, &q)?;
                let polys = if w.fans { fan_polygon_lists(&cm) } else { vec![Vec::new(); cm.quads.len()] };
                match plan_adaptive(&cm, &polys, &w.params) {
                    Ok(layout) => {
                        got = Some((cm, layout));
                        break;
                    }
                    Err(e) if aim.is_some() && jc3_mesher::atlas_refused(&e) => last = Some(e),
                    Err(e) => return Err(e.into()),
                }
            }
            match got {
                Some(v) => v,
                None => return Err(last.expect("an atlas refusal").into()),
            }
        }
        // mode 3 (S3D far LODs): the one LOD 9 mesher (height field + sculpt, the same call as mode 0) on the shrunk world, merged and re-quantised at the patch's LOD, so
        // the bores and overhangs the near view shows stay in the far view (vanilla keeps bores at LOD 10: docs/research/T6_terrain_mesh.md item 6)
        3 => {
            let mp = MeshParams::new(a.budget, a.tol, Diagonal::Best, dirs, w.tan_from, w.tan_to);
            let Some(cm) = far_mesh(&hs, &patch, &mp, a.grid.max(0) as usize)? else { return Ok(None) };
            let polys = if w.fans { fan_polygon_lists(&cm) } else { vec![Vec::new(); cm.quads.len()] };
            // one metric for the patch: drawn displaced or flat as a whole (big and small quads mixed would crack along their edges)
            let layout = jc3_buffers::plan_adaptive_with(&cm, &polys, &w.params, true)?;
            (cm, layout)
        }
        1 => {
            if dirs == Directions::Rim {
                return Err(refuse("uniform_mesh has no rim directions"));
            }
            let size = patch.id.size();
            if hs.folds.is_some_and(|f| f.near(a.ox, a.oz, a.ox + size, a.oz + size, 4.0)) {
                return Err(KernelError::Refused(format!("patch {}_{}_{}: a cliff needs the adaptive mesh (terrain.mesh adaptive)", a.lod, a.px, a.pz)));
            }
            if hs.solid.is_some_and(|s| jc3_mesher::sculpt::near(s, a.ox, a.oz, a.ox + size, a.oz + size)) {
                return Err(KernelError::Refused(format!("patch {}_{}_{}: a 3D sculpt needs the adaptive mesh (terrain.mesh adaptive)", a.lod, a.px, a.pz)));
            }
            let cm = uniform_mesh(&hs, &patch, a.grid.max(0) as usize, dirs == Directions::Slope, w.tan_from, w.tan_to)?;
            let polys = if w.fans { fan_polygon_lists(&cm) } else { vec![Vec::new(); cm.quads.len()] };
            let layout = plan_adaptive(&cm, &polys, &w.params)?;
            (cm, layout)
        }
        m => return Err(bad(&format!("mesh mode {m}"))),
    };
    let nq = cm.quads.len();
    let opts = MeshOpts { fans: w.fans, sphere_strict: a.mode == 0, relax: a.relax != 0, solid_share: true };
    let mut store = TileStore::default();
    let lo = mesh_loop(&hs, &cm, &opts, &Plan::from_layout(&layout), &mut store)?;
    let (aw, ah) = (layout.aw as usize, layout.ah as usize);
    let mut tiles = [0usize; 4];
    for &t in &layout.tile {
        if let Some(i) = [3u8, 5, 9, 17].iter().position(|&e| e == t) {
            tiles[i] += 1;
        }
    }
    let fans = layout.polys.iter().filter(|p| !p.is_empty()).count();
    let mut blobs = new_blobs();
    blobs[ID_DISP as usize] = bytes_of(&lo.disp);
    blobs[ID_NORMAL as usize] = lo.normal.clone();
    blobs[ID_TMAP as usize] = lo.tmap.clone();
    blobs[ID_PRIMS as usize] = prims_blob(&lo.prims);
    blobs[ID_TILE_BOXES as usize] = f64s(&tile_boxes(&store));
    blobs[ID_STATS as usize] = stats_blob(
        nq,
        aw,
        ah,
        lo.stats.ylo,
        lo.stats.yhi,
        lo.stats.clamped,
        lo.stats.too_big,
        layout.ntri(),
        fans,
        layout.groups.len(),
        lo.stats.dev,
        lo.stats.spacing,
        lo.stats.miss,
        tiles,
        store.tiles.len(),
    );
    Ok(Some(PatchRes { adaptive: true, lod: a.lod, layout, quads: lo.quads, ylo: lo.stats.ylo, yhi: lo.stats.yhi, tri_boxes: lo.tri_boxes, store, aw, ah, blobs, bufs: None, strict: lo.strict }))
}

/// The geometry of one grid patch (`terrain_gen.build_patch`): LOD 10-12 and the uniform LOD 9 grid, with the fine split. The `GridCfg`'s mask pointers must be valid.
pub(crate) fn geometry_grid(w: &Worker, g: &GridCfg) -> Result<PatchRes, KernelError> {
    let hs = unsafe { (*w.hh).sampler()? };
    let n = g.grid.max(0) as usize;
    let split = if g.split_tile > 0 {
        let flags = |p: *const u8| -> Option<Vec<bool>> { (!p.is_null()).then(|| unsafe { slice(p, (n * n) as i64) }.iter().map(|&b| b != 0).collect()) };
        Some(Split {
            mask: flags(g.mask).ok_or_else(|| bad("a split without a mask"))?,
            nb: [flags(g.nb[0]), flags(g.nb[1]), flags(g.nb[2]), flags(g.nb[3])],
            tile: g.split_tile as usize,
        })
    } else {
        None
    };
    let gi = GridIn { lod: g.lod as u32, px: g.px, pz: g.pz, ox: g.ox, oz: g.oz, grid: n, split: split.as_ref() };
    let lat = lattice(&hs, &gi);
    let gm = GridMesh { lod: g.lod as u8, px: g.px, pz: g.pz, f: lat.f, raws: &lat.raws, yraw: &lat.yraw, quads: &lat.quads, ftile: lat.ftile };
    let layout = plan_grid(&gm, &w.params)?;
    let mut store = TileStore::default();
    let lo = grid_loop(&hs, &gi, &lat, &GridPlan::from_layout(&layout), &mut store)?;
    let (aw, ah) = (layout.aw as usize, layout.ah as usize);
    let mut blobs = new_blobs();
    blobs[ID_DISP as usize] = bytes_of(&lo.disp);
    blobs[ID_NORMAL as usize] = lo.normal.clone();
    blobs[ID_TMAP as usize] = lo.tmap.clone();
    blobs[ID_PRIMS as usize] = prims_blob(&lo.prims);
    blobs[ID_TILE_BOXES as usize] = f64s(&tile_boxes(&store));
    blobs[ID_STATS as usize] = stats_blob(layout.nq, aw, ah, lo.ylo, lo.yhi, lo.clamped, 0, layout.ntri(), 0, 0, 0.0, 0.0, 0.0, [0; 4], store.tiles.len());
    Ok(PatchRes { adaptive: false, lod: g.lod, layout, quads: lo.quads, ylo: lo.ylo, yhi: lo.yhi, tri_boxes: lo.tri_boxes, store, aw, ah, blobs, bufs: None, strict: None })
}

// ---------------------------------------------------------------------------------------------------------------- the buffers

pub(crate) fn buckets_blob(b: &Buffers) -> Vec<u8> {
    let v: Vec<i64> = b.buckets.iter().flat_map(|k| [k.start as i64, k.count as i64, k.lo[0], k.lo[1], k.lo[2], k.hi[0], k.hi[1], k.hi[2]]).collect();
    i64s(&v)
}

/// `finish` with bit 0: only what the buffers' guards need: the buffers are not compressed (the live ground).
pub(crate) const FINISH_NO_ZLIB: i32 = 4;

/// `what` bit 0: the six buffers (zlib level 9), the cull buckets, the quad buffer and the bounding box. Bit 1 (after bit 0): the Havok packfile of a LOD 9 patch
/// (uncompressed, as `build_collision` returns it). Two bits so that the stages can be timed apart.
pub(crate) fn finish(w: &Worker, res: &mut PatchRes, what: i32) -> Result<(), KernelError> {
    if what & 1 != 0 {
        let bufs = assemble(&res.layout, &PatchOut { quads: &res.quads, ylo: res.ylo, yhi: res.yhi }, &w.params)?;
        if what & FINISH_NO_ZLIB == 0 {
            let comp = bufs.compressed();
            for (k, c) in comp.into_iter().enumerate() {
                res.blobs[ID_BUF0 as usize + k] = c;
            }
        }
        let s = bufs.sizes();
        res.blobs[ID_SIZES as usize] =
            i64s(&[s.index_type_size as i64, s.index as i64, s.vertex as i64, s.vertex2 as i64, s.quad_infos as i64, s.triangle_indices as i64, s.group_tri_indices as i64]);
        res.blobs[ID_BUCKETS as usize] = buckets_blob(&bufs);
        res.blobs[ID_QUADBUF as usize] = bytes_of(&bufs.quad_buffer);
        res.blobs[ID_BBOX as usize] = f64s(&bufs.bounding_box);
        res.blobs[ID_TRI_IDS as usize] = bytes_of(&bufs.tri_ids);
        // the number of buckets joins the stats
        let nb = bufs.buckets.len() as f64;
        let mut st: Vec<f64> = bytemuck::pod_collect_to_vec(&res.blobs[ID_STATS as usize]);
        st[STATS_LEN - 1] = nb;
        res.blobs[ID_STATS as usize] = f64s(&st);
        res.bufs = Some(bufs);
    }
    if what & 2 != 0 {
        let bufs = res.bufs.as_ref().ok_or_else(|| bad("the collision needs the buffers first"))?;
        let ids = if res.adaptive { Some(&bufs.tri_ids[..]) } else { None };
        res.blobs[ID_PACK as usize] = collision::build_collision(&res.tri_boxes, 1.0, ids, &w.template)?;
    }
    let _ = res.lod;
    Ok(())
}
