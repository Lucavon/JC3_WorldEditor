//! The whole patch in Rust (RS-9): geometry, coast windows, texel classes, buffers, collision, atlas textures and the ADF file, from a task Python prepared (`tools/re/native_patch.py`
//! `Whole`), as a function (`jc3_whole_run`, one call on the calling thread: the pool workers' patches with trees) or as a queue worked by a rayon pool (`jc3_run_*`: the one
//! process for the patches without trees).
//!
//! What stays Python's, and arrives in the task: the cache key and the climate scope (`MATS`, the active zones) of the patch, the steep-ground split, the rungs of the ladder in
//! the order Python would try them, the header values, and every instance that is not plain buffers (the tree blocks, forest, plants, audio) already encoded by `avadf`.
//!
//! **The ladder.** A patch is tried with the layer's mesh, and when a mesh guard refuses it (`MESH_GUARDS`: ground too steep or too busy for that mesh), with a list of simpler
//! builds: the rungs of the task, in order, on the same patch. A refusal whose text holds a `MESH_GUARDS` string goes on to the next rung. Any other refusal, or the last
//! rung's, refuses the patch (code 2): it fails with what every rung said.

use crate::patch::{
    finish, geometry_adaptive, geometry_grid, slice, AdaptiveIn, GridCfg, PatchRes, Worker, ID_BBOX, ID_BUCKETS, ID_BUF0, ID_DISP, ID_NORMAL, ID_PACK, ID_PRIMS, ID_QUADBUF,
    ID_SIZES, ID_STATS, ID_TILE_BOXES, ID_TMAP, STATS_LEN,
};
use crate::{coastwin, guard_msg};
use jc3_core::seam::Case;
use jc3_core::{zlib, KernelError};
use jc3_patch::textures::{raw_duplex, write_textures, Consts, Hard, OutTex, ProjLists, TexIn, TexOut};
use jc3_patch::{assemble, encode_physics, encode_terrain_patch, Bucket, MeshFields, Part, Skeleton, TerrainFields, Tex};
use jc3_texel::coast::{DistWindow, KindWindow};
use jc3_texel::seamio::RasterWin;
use jc3_texel::waters::Waters;
use jc3_texel::{rock, BlockIn, Ground, Kernel, PatchData};
use rayon::prelude::*;
use std::cell::RefCell;
use std::collections::VecDeque;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::{Arc, Condvar, Mutex, RwLock};
use std::time::{Duration, Instant};

// ---------------------------------------------------------------------------------------------------------------- the run's constants

/// What the whole-patch path holds beside the RS-6 worker: the coast, the texture tables, the skeletons of the output files.
#[derive(Default)]
pub struct WholeCfg {
    pub(crate) coast: coastwin::Cfg,
    pub(crate) ptype: Vec<i64>,
    pub(crate) lists: Option<ProjLists>,
    pub(crate) weight_max: f32,
    pub(crate) grade_k: f32,
    pub(crate) lod10_materials: bool,
    pub(crate) mix_all: bool,
    /// `terrain_mesh_adaptive.TEXEL_MISS`: metres a texel may be off its surface on the adaptive mesh.
    pub(crate) texel_miss: f64,
    /// Added while patches of the same worker are built (`jc3_whole_skeleton`): a patch holds its own from the lock on.
    pub(crate) skeletons: RwLock<Vec<Arc<Skeleton>>>,
}

/// `jc3_whole_config`: the texture tables and constants. Pointers stay Python's only for the call.
#[repr(C)]
pub struct WholeCfgIn {
    /// `PTYPE`: 1,024 entries.
    pub ptype: *const i64,
    pub nptype: i64,
    /// `proj_slots.LISTS` flattened (x, y, z) and the length of each list.
    pub proj: *const f64,
    pub nproj: i64,
    pub proj_lens: *const i64,
    pub nlists: i64,
    pub weight_max: f64,
    pub grade_k: f64,
    pub lod10_materials: i32,
    pub mix_all: i32,
    pub texel_miss: f64,
}

/// The coast of the run from the texel tables' image (`native_patch._ctx_arrays`): `consts[6]` is the beach reach, `coast_cfg` the levels of the two `Coast` objects.
fn coast_cfg(ctx: &Case) -> coastwin::Cfg {
    let consts = ctx.array::<f64>("consts").data;
    let mut cfg = coastwin::Cfg::default();
    if consts.len() < 7 || consts[6].is_nan() {
        return cfg;
    }
    let lv = if ctx.has("coast_cfg") { ctx.array::<f64>("coast_cfg").data } else { vec![0.25, f64::NAN] };
    cfg.coast = Some(coastwin::CoastCfg { reach: consts[6], level: lv[0] });
    let flag = |k: &str| ctx.meta[k].as_i64().unwrap_or(0) != 0;
    if flag("has_boxes") && lv.len() > 1 && !lv[1].is_nan() {
        cfg.boxes = Some(coastwin::CoastCfg { reach: consts[6], level: lv[1] });
    }
    if flag("has_climate") {
        cfg.kinds = flag("has_bank") || flag("has_bed");
        cfg.bank = flag("has_bank");
    }
    if flag("has_waters") {
        cfg.waters = Some(Waters { boxes: ctx.array::<f64>("waters").data.chunks(5).map(|b| [b[0], b[1], b[2], b[3], b[4]]).collect() });
    }
    cfg
}

#[no_mangle]
pub unsafe extern "C" fn jc3_whole_config(w: *mut Worker, c: *const WholeCfgIn) -> i32 {
    crate::guard_quiet(|| {
        let w = &mut *w;
        let c = &*c;
        let ctx = w.ctx.as_ref().ok_or_else(|| KernelError::Refused("no texel tables".into()))?;
        w.whole.coast = coast_cfg(ctx);
        w.whole.ptype = slice(c.ptype, c.nptype).to_vec();
        w.whole.lists = Some(ProjLists::new(slice(c.proj, c.nproj), slice(c.proj_lens, c.nlists))?);
        w.whole.weight_max = c.weight_max as f32;
        w.whole.grade_k = c.grade_k as f32;
        w.whole.lod10_materials = c.lod10_materials != 0;
        w.whole.mix_all = c.mix_all != 0;
        w.whole.texel_miss = c.texel_miss;
        Ok(())
    })
}

/// `jc3_whole_skeleton`: the skeleton file `id` (an ADF file made by `avadf` from the template, instances empty). Patches may be under way.
#[no_mangle]
pub unsafe extern "C" fn jc3_whole_skeleton(w: *mut Worker, id: i32, data: *const u8, len: i64) -> i32 {
    crate::guard_quiet(|| {
        let w = &*w;
        let sk = Arc::new(Skeleton::parse(slice(data, len))?);
        let id = id as usize;
        let mut all = w.whole.skeletons.write().unwrap_or_else(|e| e.into_inner());
        if all.len() <= id {
            all.resize(id + 1, sk.clone());
        }
        all[id] = sk;
        Ok(())
    })
}

// ---------------------------------------------------------------------------------------------------------------- the task

/// One build of the patch: the mesh as `build_patch_adaptive` or `build_patch` is asked for it.
#[repr(C)]
pub struct RungDesc {
    /// 0: the adaptive mesher; 1: `uniform_mesh` (with `grid`); 2: `build_patch`'s grid; 3: LOD 10-12 over a 3D sculpt (`jc3_mesher::far`), rim ring = the grid's cells.
    pub kind: i32,
    /// 0 vertical, 1 slope, 2 rim.
    pub directions: i32,
    pub relax: i32,
    pub split_tile: i32,
    pub budget: i64,
    pub tol: f64,
    pub grid: i64,
    pub mask: *const u8,
    pub nb: [*const u8; 4],
}

/// One instance of the output file. Kinds: 0 `StreamPatchFileHeader`, 1 `StreamPatchBlockHeader` (`a` Version, `b` MemoryType or DynamicMemoryRequirements, `c` `d` `e` the
/// position and LOD), 2 the `TerrainPatch`, 3 the `PhysicsStreamPatchType`, 4 an instance already encoded (`data`, `len`).
#[repr(C)]
pub struct PartDesc {
    pub kind: i32,
    pub a: u32,
    pub b: u32,
    pub c: i32,
    pub d: i32,
    pub e: i32,
    pub data: *const u8,
    pub len: i64,
}

#[repr(C)]
pub struct TaskDesc {
    pub token: u64,
    pub lod: i32,
    pub px: i32,
    pub pz: i32,
    pub variant: i32,
    pub ox: f64,
    pub oz: f64,
    /// `Coast.begin_patch`'s box: the patch plus 8 m on every side.
    pub patch_box: [f64; 4],
    /// `MATS` of this patch, their far-LOD albedo (`lod10_tint` or `MAT_ALBEDO`, float32 x 3 each), and whether the colour is tinted (LOD 10 with LOD10_MATERIALS).
    pub mats: *const i64,
    pub nm: i64,
    pub albedo: *const f32,
    pub tinted: i32,
    pub active: *const u8,
    pub nz: i64,
    pub rungs: *const RungDesc,
    pub nrungs: i64,
    pub parts: *const PartDesc,
    pub nparts: i64,
    /// `FLAG_*`.
    pub flags: i64,
    /// With `FLAG_LIVE_BOX`: the world box (x0, z0, x1, z1) of `terrain_gen.LIVE_BOX`.
    pub live_box: [f64; 4],
    /// The hard-material path (a worker opened with `soft = 0`): colour (u8 x 4) and duplex word per class of `CLASSES`.
    pub hard_colour: *const u8,
    pub hard_code: *const u32,
    pub nclasses: i64,
}

/// The task wants the LOD 9 duplex before the 4-key limit and the normal (`terrain_gen.patch_material`), not the file: `parts` is empty, and no collision or texture is made.
pub const FLAG_MATERIAL: i64 = 1;
/// Only the calls whose texels reach `live_box` get their classes; the others stay 0 (`LIVE_BOX`).
pub const FLAG_LIVE_BOX: i64 = 2;
/// `TaskDesc::flags`: `mats` holds the materials of the rock rule (`PatchData::rock`).
pub const FLAG_ROCK: i64 = 4;

#[derive(PartialEq)]
struct RungOwned {
    kind: i32,
    directions: i32,
    relax: i32,
    split_tile: i32,
    budget: i64,
    tol: f64,
    grid: i64,
    mask: Option<Vec<u8>>,
    nb: [Option<Vec<u8>>; 4],
}

enum PartOwned {
    FileHeader { version: u32, dynamic: u32, px: i32, pz: i32, lod: i32 },
    BlockHeader { version: u32, memory_type: u32, px: i32, pz: i32, lod: i32 },
    TerrainPatch,
    Physics,
    Data(Vec<u8>),
}

/// A task with everything copied out of Python's memory (the queue outlives the call that submitted it).
pub struct TaskOwned {
    token: u64,
    lod: i32,
    px: i32,
    pz: i32,
    variant: usize,
    ox: f64,
    oz: f64,
    patch_box: [f64; 4],
    mats: Vec<i64>,
    albedo: Vec<[f32; 3]>,
    tinted: bool,
    active: Vec<u8>,
    rungs: Vec<RungOwned>,
    parts: Vec<PartOwned>,
    material: bool,
    rock: bool,
    live_box: Option<[f64; 4]>,
    hard_colour: Vec<[u8; 4]>,
    hard_code: Vec<u32>,
}

unsafe fn own(t: &TaskDesc) -> Result<TaskOwned, KernelError> {
    let n2 = t.nm.max(0) as usize;
    let alb = slice(t.albedo, t.nm * 3);
    if alb.len() != n2 * 3 {
        return Err(KernelError::BadInput("whole: albedo".into()));
    }
    let colour = slice(t.hard_colour, t.nclasses * 4);
    let code = slice(t.hard_code, t.nclasses);
    if colour.len() != code.len() * 4 {
        return Err(KernelError::BadInput("whole: the hard-material tables".into()));
    }
    let opt = |p: *const u8, n: i64| if p.is_null() { None } else { Some(slice(p, n).to_vec()) };
    let rungs = slice(t.rungs, t.nrungs)
        .iter()
        .map(|r| {
            let cells = r.grid * r.grid;
            RungOwned {
                kind: r.kind,
                directions: r.directions,
                relax: r.relax,
                split_tile: r.split_tile,
                budget: r.budget,
                tol: r.tol,
                grid: r.grid,
                mask: opt(r.mask, cells),
                nb: [opt(r.nb[0], cells), opt(r.nb[1], cells), opt(r.nb[2], cells), opt(r.nb[3], cells)],
            }
        })
        .collect();
    let parts = slice(t.parts, t.nparts)
        .iter()
        .map(|p| match p.kind {
            0 => Ok(PartOwned::FileHeader { version: p.a, dynamic: p.b, px: p.c, pz: p.d, lod: p.e }),
            1 => Ok(PartOwned::BlockHeader { version: p.a, memory_type: p.b, px: p.c, pz: p.d, lod: p.e }),
            2 => Ok(PartOwned::TerrainPatch),
            3 => Ok(PartOwned::Physics),
            4 => Ok(PartOwned::Data(slice(p.data, p.len).to_vec())),
            k => Err(KernelError::BadInput(format!("whole: part kind {k}"))),
        })
        .collect::<Result<Vec<_>, _>>()?;
    Ok(TaskOwned {
        token: t.token,
        lod: t.lod,
        px: t.px,
        pz: t.pz,
        variant: t.variant.max(0) as usize,
        ox: t.ox,
        oz: t.oz,
        patch_box: t.patch_box,
        mats: slice(t.mats, t.nm).to_vec(),
        albedo: alb.chunks(3).map(|c| [c[0], c[1], c[2]]).collect(),
        tinted: t.tinted != 0,
        active: slice(t.active, t.nz).to_vec(),
        rungs,
        parts,
        material: t.flags & FLAG_MATERIAL != 0,
        rock: t.flags & FLAG_ROCK != 0,
        live_box: (t.flags & FLAG_LIVE_BOX != 0).then_some(t.live_box),
        hard_colour: colour.chunks(4).map(|c| [c[0], c[1], c[2], c[3]]).collect(),
        hard_code: code.to_vec(),
    })
}

// ---------------------------------------------------------------------------------------------------------------- the result

/// Seconds per stage of one patch: geometry (mesh and surface loop), buffers (with their zlib), collision, coast windows, texel classes, textures (with their zlib), the writer
/// (the `TerrainPatch` instance and the file), the zlib of the collision packfile, and the total.
pub const N_TIMES: usize = 9;

#[derive(Default)]
pub struct Done {
    token: u64,
    /// 0: built. 2: refused (the patch fails with `refused`). 1: a panic. 3: bad input. 4: io.
    code: i32,
    message: String,
    /// The file, or the raw duplex as little-endian u32 (`FLAG_MATERIAL`).
    bytes: Vec<u8>,
    /// `FLAG_MATERIAL`: the atlas normal, `ah * aw * 4` bytes.
    normal: Vec<u8>,
    stats: Vec<f64>,
    b_dropped: i64,
    /// The rung that built it (0: as asked).
    rung: i32,
    /// What each refused rung said, in order.
    refused: Vec<String>,
    times: [f64; N_TIMES],
}

impl Done {
    /// A finished job that is only bytes (`tex.rs`).
    pub(crate) fn of_bytes(bytes: Vec<u8>, b_dropped: i64) -> Done {
        Done { bytes, b_dropped, ..Default::default() }
    }
}

#[repr(C)]
pub struct DoneInfo {
    pub token: u64,
    pub code: i32,
    pub rung: i32,
    pub b_dropped: i64,
    pub nrefused: i64,
}

const MESH_GUARDS: [&str; 6] = ["off their surface", "needs sphere code", "exceeds the vanilla limits", "texel spacing", "buckets exceed", "quads >"];

fn is_guard(m: &str) -> bool {
    MESH_GUARDS.iter().any(|g| m.contains(g))
}

// ---------------------------------------------------------------------------------------------------------------- one patch

thread_local! {
    static KERNEL: RefCell<Kernel> = RefCell::new(Kernel::new());
}

fn refuse(m: impl Into<String>) -> KernelError {
    KernelError::Refused(m.into())
}

fn lap(t: &mut Instant, slot: &mut f64) {
    let now = Instant::now();
    *slot += (now - *t).as_secs_f64();
    *t = now;
}

/// What `write_textures` reads of the texel classes: `mem` (`mem_full[::2, ::2]`, `hh * hw * nm` float32) on the soft path, `cls` (`cls_full[::2, ::2]`, class indices, 255 where no
/// call wrote) on the hard one.
struct Half {
    mem: Vec<f32>,
    cls: Vec<u8>,
    /// The rock rule's factor on the colour (`TexIn::shade`); empty: no sculpt in the patch.
    shade: Vec<[f32; 3]>,
}

/// The texel classes of the kept calls into the half-resolution arrays `write_textures` reads. Tiles are written in call order, so a later call of a group overwrites the shared
/// row as the Python's slice assignment does. A call outside `live_box` is left out: it writes nothing (`LIVE_BOX`).
fn classes_half(w: &Worker, res: &PatchRes, t: &TaskOwned, win: &coastwin::Windows) -> Result<Half, KernelError> {
    let nm = t.mats.len();
    let Worker { ctx, tables, hh, raster, raster_rows, raster_cols, forest, soft, .. } = w;
    let (ctx, tables) = ctx.as_ref().zip(tables.as_ref()).ok_or_else(|| refuse("no texel tables"))?;
    let hs = unsafe { (**hh).sampler()? };
    let tbox: Vec<f64> = bytes_to(&res.blobs[ID_TILE_BOXES as usize]);
    let skip = |i: usize| match t.live_box {
        Some([x0, z0, x1, z1]) if *soft => {
            let b = &tbox[i * 4..i * 4 + 4];
            b[2] < x0 || b[0] > x1 || b[3] < z0 || b[1] > z1
        }
        _ => false,
    };
    let active: Vec<bool> = t.active.iter().map(|&v| v != 0).collect();
    let cw: Vec<DistWindow<'_>> = win.coast.iter().map(|d| DistWindow { bbox: d.bbox, i0: d.i0, j0: d.j0, ni: d.ni, nj: d.nj, d: &d.d }).collect();
    let bw: Vec<DistWindow<'_>> = win.boxes.iter().map(|d| DistWindow { bbox: d.bbox, i0: d.i0, j0: d.j0, ni: d.ni, nj: d.nj, d: &d.d }).collect();
    let kw: Vec<KindWindow<'_>> =
        win.kinds.iter().map(|d| KindWindow { bbox: d.bbox, i0: d.i0, j0: d.j0, ni: d.ni, nj: d.nj, river: &d.river, d_river: &d.d_river, d_other: &d.d_other }).collect();
    let st = &res.store;
    let ny: Vec<f64> = st.n.iter().map(|n| n[1]).collect();
    let first = |l: usize| if l > 0 { 0u32 } else { u32::MAX };
    let (wc, wb, wk) = (first(cw.len()), first(bw.len()), first(kw.len()));
    // S3D: which texels lie under a roof of sculpted rock (bore floors and walls, the ground under an overhang: nothing grows there), and what the rock rule says of each. Only
    // the texels the half-resolution maps read
    let (roof, rock): (Vec<bool>, Vec<rock::Texel>) = match hs.solid {
        Some(s) => {
            let under: Vec<(usize, Vec<(bool, rock::Texel)>)> = st
                .tiles
                .par_iter()
                .enumerate()
                .filter(|(i, _)| {
                    let b = &tbox[i * 4..i * 4 + 4];
                    !skip(*i) && s.changed(b[0], b[1], b[2], b[3])
                })
                .map(|(_, tile)| {
                    let (a, pl) = (tile.at as usize, tile.pl as usize);
                    let of = |j: usize| {
                        if (tile.t as usize + j / pl) % 2 != 0 || (tile.s as usize + j % pl) % 2 != 0 {
                            return Default::default();
                        }
                        let j = a + j;
                        rock::row(s, &hs, [st.xw[j], st.y[j], st.zw[j]], st.n[j])
                    };
                    (a, (0..pl * pl).map(of).collect())
                })
                .collect();
            let n = if under.is_empty() { 0 } else { st.y.len() };
            let (mut r, mut k) = (vec![false; n], vec![rock::Texel::default(); n]);
            for (a, t) in under {
                for (j, (roofed, of)) in t.into_iter().enumerate() {
                    (r[a + j], k[a + j]) = (roofed, of);
                }
            }
            (r, k)
        }
        None => Default::default(),
    };
    let mut blocks: Vec<BlockIn<'_>> = Vec::with_capacity(st.tiles.len());
    let mut which: Vec<usize> = Vec::with_capacity(st.tiles.len());
    let mut total = 0usize;
    for (i, tile) in st.tiles.iter().enumerate() {
        if skip(i) {
            continue;
        }
        let (a, b) = (tile.at as usize, tile.at as usize + tile.pl as usize * tile.pl as usize);
        let (roofed, of): (&[bool], &[rock::Texel]) = if roof.is_empty() { (&[], &[]) } else { (&roof[a..b], &rock[a..b]) };
        blocks.push(BlockIn { x: &st.xw[a..b], z: &st.zw[a..b], y: &st.y[a..b], ny: &ny[a..b], off: total, roofed, rock: of, coast: wc, boxes: wb, kinds: wk });
        which.push(i);
        total += b - a;
    }
    let mut cls = vec![0u8; total];
    let mut mem = vec![0.0f64; if *soft { total * nm } else { 0 }];
    let nz = ctx.meta["nz"].as_u64().unwrap_or(0) as usize;
    let has_climate = ctx.meta["has_climate"].as_i64().unwrap_or(0) != 0;
    let rw = if has_climate {
        if raster.is_null() {
            return Err(refuse("a climate without its raster"));
        }
        Some(RasterWin { data: unsafe { std::slice::from_raw_parts(*raster, *raster_rows * *raster_cols * nz) }, w_rows: *raster_rows, w_cols: *raster_cols, r0: 0, c0: 0 })
    } else {
        None
    };
    let ground: &dyn Ground = &hs;
    KERNEL.with(|k| {
        let mut kernel = k.borrow_mut();
        tables.with(ground, *forest, *soft, rw, |tb| {
            let pd = PatchData { mats: &t.mats, active: &active, coast: &cw, boxes: &bw, kinds: &kw, rock: t.rock };
            kernel.texel_classes(tb, &pd, &blocks, &mut cls, &mut mem)
        })?
    })?;
    let (aw, ah) = (res.aw, res.ah);
    let (hw, hh_) = (aw.div_ceil(2), ah.div_ceil(2));
    let mut half = vec![0.0f32; if *soft { hh_ * hw * nm } else { 0 }];
    let mut hcls = vec![255u8; if *soft { 0 } else { hh_ * hw }];
    let mut shade = vec![[1.0f32; 3]; if *soft && !rock.is_empty() { hh_ * hw } else { 0 }];
    let mut at = 0usize;
    for &i in &which {
        let tile = &st.tiles[i];
        let (s0, t0, pl) = (tile.s as usize, tile.t as usize, tile.pl as usize);
        if s0 + pl > aw || t0 + pl > ah {
            return Err(KernelError::BadInput("a tile outside the atlas".into()));
        }
        for r in 0..pl {
            let row = t0 + r;
            if row % 2 != 0 {
                continue;
            }
            for q in 0..pl {
                let col = s0 + q;
                if col % 2 != 0 {
                    continue;
                }
                let dst = (row / 2) * hw + col / 2;
                if !*soft {
                    hcls[dst] = cls[at + r * pl + q];
                    continue;
                }
                let src = (at + r * pl + q) * nm;
                for m in 0..nm {
                    half[dst * nm + m] = mem[src + m] as f32;
                }
                if !shade.is_empty() {
                    shade[dst] = rock[tile.at as usize + r * pl + q].shade.map(|v| v as f32);
                }
            }
        }
        at += pl * pl;
    }
    Ok(Half { mem: half, cls: hcls, shade })
}

fn bytes_to<T: bytemuck::Pod>(b: &[u8]) -> Vec<T> {
    bytemuck::pod_collect_to_vec(b)
}

fn tex_of<'a>(o: &'a OutTex, gpu: u32) -> Tex<'a> {
    Tex { width: o.width, height: o.height, uncompressed: o.uncompressed, gpu, data: &o.data }
}

/// Compresses the packfile (`set_buffer`) and writes the physics instance.
fn physics_instance(pack: &[u8]) -> Result<Vec<u8>, KernelError> {
    let mut z = Vec::new();
    zlib::compress(pack, 9, &mut z);
    encode_physics(&z, pack.len() as u32)
}

/// What a rung gives: the file (or the raw duplex), the normal of a `FLAG_MATERIAL` task, the stats and the b_dropped count.
struct RungOut {
    bytes: Vec<u8>,
    normal: Vec<u8>,
    stats: Vec<f64>,
    b_dropped: i64,
    /// `PatchRes::strict`.
    strict: Option<String>,
}

/// One rung.
fn run_rung(w: &Worker, t: &TaskOwned, r: &RungOwned, times: &mut [f64; N_TIMES]) -> Result<RungOut, KernelError> {
    let mut clock = Instant::now();
    let grid = || {
        let p = |o: &Option<Vec<u8>>| o.as_ref().map_or(std::ptr::null(), |v| v.as_ptr());
        geometry_grid(
            w,
            &GridCfg {
                lod: t.lod,
                px: t.px,
                pz: t.pz,
                split_tile: r.split_tile,
                ox: t.ox,
                oz: t.oz,
                grid: r.grid,
                mask: p(&r.mask),
                nb: [p(&r.nb[0]), p(&r.nb[1]), p(&r.nb[2]), p(&r.nb[3])],
            },
        )
    };
    let mut res = match r.kind {
        0 | 1 | 3 => match geometry_adaptive(
            w,
            &AdaptiveIn {
                lod: t.lod,
                px: t.px,
                pz: t.pz,
                mode: r.kind,
                ox: t.ox,
                oz: t.oz,
                budget: r.budget,
                tol: r.tol,
                grid: if r.kind == 1 || r.kind == 3 { r.grid } else { 0 },
                directions: r.directions,
                relax: r.relax,
            },
        )? {
            Some(res) => res,
            None => grid()?,
        },
        2 => grid()?,
        k => return Err(KernelError::BadInput(format!("whole: mesh kind {k}"))),
    };
    lap(&mut clock, &mut times[0]);
    // the buffers first: their guards come before the texel-miss check, as in the Python, and the classes (the costly part) are not spent on a rung that is refused
    finish(w, &mut res, if t.material { 1 | crate::patch::FINISH_NO_ZLIB } else { 1 })?;
    lap(&mut clock, &mut times[1]);
    let st: Vec<f64> = bytes_to(&res.blobs[ID_STATS as usize]);
    if r.kind == 0 && st[12] > w.whole.texel_miss {
        return Err(refuse(format!("texels {:.2} m off their surface", st[12])));
    }
    if t.lod == 9 && !t.material {
        finish(w, &mut res, 2)?;
    }
    lap(&mut clock, &mut times[2]);
    let boxes: Vec<f64> = bytes_to(&res.blobs[ID_TILE_BOXES as usize]);
    let win = if boxes.is_empty() {
        coastwin::Windows::default()
    } else {
        let (mut x0, mut z0, mut x1, mut z1) = (f64::INFINITY, f64::INFINITY, f64::NEG_INFINITY, f64::NEG_INFINITY);
        for b in boxes.chunks(4) {
            x0 = jc3_core::min_np(x0, b[0]);
            z0 = jc3_core::min_np(z0, b[1]);
            x1 = jc3_core::max_np(x1, b[2]);
            z1 = jc3_core::max_np(z1, b[3]);
        }
        let hs = unsafe { (*w.hh).sampler()? };
        coastwin::build(&w.whole.coast, &hs, t.patch_box, [x0, z0, x1, z1])?
    };
    lap(&mut clock, &mut times[3]);
    let half = classes_half(w, &res, t, &win)?;
    lap(&mut clock, &mut times[4]);
    drop(win);
    let lists = w.whole.lists.as_ref().ok_or_else(|| refuse("the texture tables were not configured"))?;
    let consts = Consts { ptype: &w.whole.ptype, lists, weight_max: w.whole.weight_max, grade_k: w.whole.grade_k };
    let mats: Vec<u32> = t.mats.iter().map(|&m| m as u32).collect();
    let tin = TexIn {
        lod: t.lod as u32,
        aw: res.aw,
        ah: res.ah,
        disp: &res.blobs[ID_DISP as usize],
        normal: &res.blobs[ID_NORMAL as usize],
        tmap: &res.blobs[ID_TMAP as usize],
        mem: &half.mem,
        shade: &half.shade,
        nm: t.mats.len(),
        mats: &mats,
        albedo: &t.albedo,
        tinted: t.tinted,
        lod10_materials: w.whole.lod10_materials,
        mix_all: w.whole.mix_all,
        hard: (!w.soft).then_some(Hard { cls: &half.cls, colour: &t.hard_colour, code: &t.hard_code }),
    };
    if t.material {
        let raw = raw_duplex(&consts, &tin)?;
        lap(&mut clock, &mut times[5]);
        let mut stats: Vec<f64> = bytes_to(&res.blobs[ID_STATS as usize]);
        stats.truncate(STATS_LEN);
        return Ok(RungOut { bytes: bytemuck::cast_slice(&raw).to_vec(), normal: res.blobs[ID_NORMAL as usize].clone(), stats, b_dropped: 0, strict: res.strict });
    }
    let tex = write_textures(&consts, &tin)?;
    drop(half);
    lap(&mut clock, &mut times[5]);
    let TexOut { displacement, normal, triangle_map, material_duplex, color, quality, indirection, ssdf_atlas, baked_displacement, b_dropped } = tex;
    // the TerrainPatch value from the blobs
    let bb: Vec<f64> = bytes_to(&res.blobs[ID_BBOX as usize]);
    let prims: Vec<f64> = bytes_to(&res.blobs[ID_PRIMS as usize]);
    let prims: Vec<[f32; 4]> = prims.chunks(4).map(|p| [p[0] as f32, p[1] as f32, p[2] as f32, p[3] as f32]).collect();
    let sz: Vec<i64> = bytes_to(&res.blobs[ID_SIZES as usize]);
    let bk: Vec<i64> = bytes_to(&res.blobs[ID_BUCKETS as usize]);
    let fit = |v: i64, lo: i64, hi: i64, what: &str| if (lo..=hi).contains(&v) { Ok(v) } else { Err(refuse(format!("patch writer: {what} {v} does not fit"))) };
    let mut buckets = Vec::with_capacity(bk.len() / 8);
    for b in bk.chunks(8) {
        buckets.push(Bucket {
            start: fit(b[0], 0, 65535, "bucket start")? as u16,
            count: fit(b[1], 0, 65535, "bucket count")? as u16,
            lo: [fit(b[2], -32768, 32767, "bucket min")? as i16, fit(b[3], -32768, 32767, "bucket min")? as i16, fit(b[4], -32768, 32767, "bucket min")? as i16],
            hi: [fit(b[5], -32768, 32767, "bucket max")? as i16, fit(b[6], -32768, 32767, "bucket max")? as i16, fit(b[7], -32768, 32767, "bucket max")? as i16],
            handle: 0xFFFF,
        });
    }
    let qb: Vec<u32> = bytes_to(&res.blobs[ID_QUADBUF as usize]);
    let mut quad_buffer = Vec::with_capacity(qb.len());
    for q in qb {
        quad_buffer.push(fit(q as i64, 0, 65535, "quad buffer entry")? as u16);
    }
    let buf = |k: usize| &res.blobs[ID_BUF0 as usize + k][..];
    let fields = TerrainFields {
        source_checksum: [0; 32],
        mesh: MeshFields {
            bbox: [bb[0] as f32, bb[1] as f32, bb[2] as f32, bb[3] as f32, bb[4] as f32, bb[5] as f32],
            prims: &prims,
            unc_index: sz[1] as u32,
            unc_vertex: sz[2] as u32,
            unc_vertex2: sz[3] as u32,
            index_type_size: sz[0] as u32,
            indices: buf(0),
            vertices: buf(1),
            vertices2: buf(2),
            unc_quad_infos: sz[4] as u32,
            quad_infos: buf(3),
            unc_triangle_indices: sz[5] as u32,
            triangle_indices: buf(4),
            unc_group_tri_indices: sz[6] as u32,
            group_tri_indices: buf(5),
        },
        displacement: tex_of(&displacement, 0),
        normal: tex_of(&normal, 0),
        triangle_map: tex_of(&triangle_map, 0),
        material_duplex: tex_of(&material_duplex, 0),
        color: tex_of(&color, 0),
        quality: tex_of(&quality, 0),
        indirection: tex_of(&indirection, 0),
        ssdf_atlas: tex_of(&ssdf_atlas, 0),
        baked_displacement: tex_of(&baked_displacement, 0),
        buckets: &buckets,
        quad_buffer: &quad_buffer,
    };
    let tp = encode_terrain_patch(&fields)?;
    lap(&mut clock, &mut times[6]);
    let skel = w.whole.skeletons.read().unwrap_or_else(|e| e.into_inner()).get(t.variant).cloned().ok_or_else(|| KernelError::BadInput(format!("whole: no skeleton {}", t.variant)))?;
    let mut parts: Vec<Part> = Vec::with_capacity(t.parts.len());
    let mut tp = Some(tp);
    for p in &t.parts {
        parts.push(match p {
            PartOwned::FileHeader { version, dynamic, px, pz, lod } => Part::FileHeader { version: *version, dynamic: *dynamic, px: *px, pz: *pz, lod: *lod },
            PartOwned::BlockHeader { version, memory_type, px, pz, lod } => Part::BlockHeader { version: *version, memory_type: *memory_type, px: *px, pz: *pz, lod: *lod },
            PartOwned::TerrainPatch => Part::Data(tp.take().ok_or_else(|| KernelError::BadInput("whole: two terrain patches".into()))?),
            PartOwned::Physics => {
                if t.lod != 9 {
                    return Err(KernelError::BadInput("whole: physics outside LOD 9".into()));
                }
                let phys = physics_instance(&res.blobs[ID_PACK as usize])?;
                lap(&mut clock, &mut times[7]);
                Part::Data(phys)
            }
            PartOwned::Data(d) => Part::Data(d.clone()),
        });
    }
    let bytes = assemble(&skel, &parts)?;
    lap(&mut clock, &mut times[6]);
    let mut stats: Vec<f64> = bytes_to(&res.blobs[ID_STATS as usize]);
    stats.truncate(STATS_LEN);
    Ok(RungOut { bytes, normal: Vec::new(), stats, b_dropped, strict: res.strict })
}

/// The ladder: the rungs in order until one builds the patch.
fn run_task(w: &Worker, t: &TaskOwned) -> Done {
    let started = Instant::now();
    let mut d = Done { token: t.token, ..Default::default() };
    let mut k = 0;
    while let Some(r) = t.rungs.get(k) {
        // the next rung is this one but for `relax`, which only lets sphere codes above vanilla's through: its run answers for both (most sculpted patches need it, and were made twice)
        let both = t.rungs.get(k + 1).filter(|n| r.kind == 0 && r.relax == 0 && n.relax != 0 && RungOwned { relax: 0, mask: n.mask.clone(), nb: n.nb.clone(), ..**n } == *r);
        match run_rung(w, t, both.unwrap_or(r), &mut d.times) {
            Ok(out) => {
                let k = if let (Some(_), Some(m)) = (both, out.strict) {
                    d.refused.push(m);
                    k + 1
                } else {
                    k
                };
                d.bytes = out.bytes;
                d.normal = out.normal;
                d.stats = out.stats;
                d.b_dropped = out.b_dropped;
                d.rung = k as i32;
                d.times[8] = started.elapsed().as_secs_f64();
                return d;
            }
            Err(KernelError::Refused(m)) => {
                d.refused.push(m.clone());
                k += if both.is_some() { 2 } else { 1 };
                if k < t.rungs.len() && (is_guard(&m) || r.kind == 3) {   // kind 3 (a sculpt in the far LODs): any refusal -> the grid
                    continue; // the next rung, as write_patch_ladder
                }
                d.code = 2;
                d.message = m;
                break;
            }
            Err(e) => {
                d.code = e.code();
                d.message = e.to_string();
                break;
            }
        }
    }
    if d.code == 0 {
        d.code = 2;
        d.message = "no rung".into();
    }
    d.times[8] = started.elapsed().as_secs_f64();
    d
}

// ---------------------------------------------------------------------------------------------------------------- faults for the tests

/// `JC3_NATIVE_FAULT=run-panic|run-crash|run-abort` with `JC3_NATIVE_FAULT_AT=lod_px_pz`: the fault hits that one patch only, so a test can check that the rest still gets built.
static FAULT_AT: Mutex<Option<(i32, i32, i32, i32)>> = Mutex::new(None);

#[no_mangle]
pub extern "C" fn jc3kern_set_fault_patch(kind: i32, lod: i32, px: i32, pz: i32) {
    *FAULT_AT.lock().unwrap() = if kind == 0 { None } else { Some((kind, lod, px, pz)) };
}

/// True when the fault is a decline: the patch is given back to Python without an error.
fn fault_for(t: &TaskOwned) -> bool {
    let at = *FAULT_AT.lock().unwrap();
    if let Some((kind, lod, px, pz)) = at {
        if (lod, px, pz) == (t.lod, t.px, t.pz) {
            extern "system" {
                fn SetErrorMode(mode: u32) -> u32;
            }
            match kind {
                1 => panic!("injected panic (JC3_NATIVE_FAULT run-panic)"),
                2 => unsafe { std::ptr::null_mut::<u8>().write_volatile(1) },
                3 => unsafe {
                    SetErrorMode(0x0002);
                    std::process::abort()
                },
                4 => return true,
                _ => {}
            }
        }
    }
    false
}

fn run_guarded(w: &Worker, t: &TaskOwned) -> Done {
    let mut out: Option<Done> = None;
    let (code, msg) = guard_msg(|| {
        out = Some(if fault_for(t) {
            Done { token: t.token, code: 2, message: "injected decline (JC3_NATIVE_FAULT run-decline)".into(), refused: vec!["injected decline".into()], ..Default::default() }
        } else {
            run_task(w, t)
        });
        Ok(())
    });
    match out {
        Some(d) if code == 0 => d,
        _ => Done { token: t.token, code, message: msg, ..Default::default() },
    }
}

// ---------------------------------------------------------------------------------------------------------------- the ABI: one call, and the queue

/// One patch on the calling thread. `*out` is always set (also when the patch is declined or the kernel failed): read `jc3_done_info` and free it with `jc3_done_close`.
#[no_mangle]
pub unsafe extern "C" fn jc3_whole_run(w: *mut Worker, t: *const TaskDesc, out: *mut *mut Done) -> i32 {
    let w = &*w;
    let d = match own(&*t) {
        Ok(task) => run_guarded(w, &task),
        Err(e) => Done { token: (*t).token, code: e.code(), message: e.to_string(), ..Default::default() },
    };
    let code = d.code;
    *out = Box::into_raw(Box::new(d));
    code
}

struct Queue {
    done: Mutex<VecDeque<Done>>,
    cv: Condvar,
    pending: AtomicUsize,
}

pub struct Runner {
    w: usize,
    pool: rayon::ThreadPool,
    q: Arc<Queue>,
}

/// A queue worked by `threads` threads of one rayon pool, over the worker `w` (which must outlive the runner).
#[no_mangle]
pub unsafe extern "C" fn jc3_run_open(w: *mut Worker, threads: i32, out: *mut *mut Runner) -> i32 {
    crate::guard_quiet(|| {
        let pool = rayon::ThreadPoolBuilder::new()
            .num_threads(threads.max(1) as usize)
            .stack_size(16 << 20)
            .thread_name(|i| format!("jc3-patch-{i}"))
            .build()
            .map_err(|e| KernelError::Io(format!("thread pool: {e}")))?;
        let r = Runner { w: w as usize, pool, q: Arc::new(Queue { done: Mutex::new(VecDeque::new()), cv: Condvar::new(), pending: AtomicUsize::new(0) }) };
        *out = Box::into_raw(Box::new(r));
        Ok(())
    })
}

/// Queues a patch; returns at once.
#[no_mangle]
pub unsafe extern "C" fn jc3_run_submit(r: *mut Runner, t: *const TaskDesc) -> i32 {
    let r = &*r;
    let task = match own(&*t) {
        Ok(t) => t,
        Err(e) => {
            let d = Done { token: (*t).token, code: e.code(), message: e.to_string(), ..Default::default() };
            r.q.done.lock().unwrap().push_back(d);
            r.q.cv.notify_one();
            return 0;
        }
    };
    r.q.pending.fetch_add(1, Ordering::SeqCst);
    let q = r.q.clone();
    let w = r.w;
    r.pool.spawn(move || {
        let worker = unsafe { &*(w as *const Worker) };
        let d = run_guarded(worker, &task);
        q.done.lock().unwrap().push_back(d);
        q.pending.fetch_sub(1, Ordering::SeqCst);
        q.cv.notify_one();
    });
    0
}

/// The next finished patch: 0 and `*out` set; 5 on a timeout; 6 when nothing is queued or finished.
#[no_mangle]
pub unsafe extern "C" fn jc3_run_wait(r: *mut Runner, timeout_ms: i32, out: *mut *mut Done) -> i32 {
    let r = &*r;
    let mut done = r.q.done.lock().unwrap();
    let deadline = Instant::now() + Duration::from_millis(timeout_ms.max(0) as u64);
    loop {
        if let Some(d) = done.pop_front() {
            *out = Box::into_raw(Box::new(d));
            return 0;
        }
        if r.q.pending.load(Ordering::SeqCst) == 0 {
            return 6;
        }
        let now = Instant::now();
        if now >= deadline {
            return 5;
        }
        done = r.q.cv.wait_timeout(done, deadline - now).unwrap().0;
    }
}

#[no_mangle]
pub unsafe extern "C" fn jc3_run_close(r: *mut Runner) {
    if !r.is_null() {
        drop(Box::from_raw(r)); // the pool joins its threads; queued patches are dropped with it
    }
}

#[no_mangle]
pub unsafe extern "C" fn jc3_done_info(d: *const Done, info: *mut DoneInfo) {
    let d = &*d;
    *info = DoneInfo { token: d.token, code: d.code, rung: d.rung, b_dropped: d.b_dropped, nrefused: d.refused.len() as i64 };
}

/// A part of a finished patch. `id`: 0 the file's bytes (the raw duplex of a `FLAG_MATERIAL` task), 1 the stats (float64 x 19), 2 the stage seconds (float64 x 9), 3 the message of a
/// failure (UTF-8), 4 the refusals of the rungs, one per line (UTF-8), 5 the atlas normal of a `FLAG_MATERIAL` task.
#[no_mangle]
pub unsafe extern "C" fn jc3_done_get(d: *const Done, id: i32, ptr: *mut *const u8, len: *mut i64) -> i32 {
    thread_local! { static TMP: RefCell<Vec<u8>> = const { RefCell::new(Vec::new()) }; }
    let d = &*d;
    let (p, n): (*const u8, usize) = match id {
        0 => (d.bytes.as_ptr(), d.bytes.len()),
        1 => (d.stats.as_ptr() as *const u8, d.stats.len() * 8),
        2 => (d.times.as_ptr() as *const u8, N_TIMES * 8),
        3 => (d.message.as_ptr(), d.message.len()),
        4 => TMP.with(|t| {
            let mut t = t.borrow_mut();
            *t = d.refused.join("\n").into_bytes();
            (t.as_ptr(), t.len())
        }),
        5 => (d.normal.as_ptr(), d.normal.len()),
        _ => return 3,
    };
    *ptr = p;
    *len = n as i64;
    0
}

#[no_mangle]
pub unsafe extern "C" fn jc3_done_close(d: *mut Done) {
    if !d.is_null() {
        drop(Box::from_raw(d));
    }
}
