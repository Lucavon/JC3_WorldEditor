//! Seam cases (tools/native/parity/texel_ctx.py) as kernel inputs: the model of how RS-6 builds `Tables`, `PatchData` and `BlockIn`s from a Python run, and what the parity
//! test and the bench example (`examples/bench_seam.rs`) run the kernel on. The DLL uses `CtxTables` (a worker's tables, decoded once); the rest is for tests and tools.

use crate::climate::{Raster, ZoneTables};
use crate::coast::{DistWindow, KindWindow};
use crate::kernel::{BlockIn, ClimateTables, Ground, PatchData, RockTables, Tables};
use crate::paint::{Look, PaintLayer, PaintStack, PaintTables};
use crate::rock::RockRule;
use crate::sites::{Corridor, Shape, Site, SitePrep, Sites};
use crate::waters::Waters;
use crate::{Palette, N_CLASSES, ZONE_CLASSES};
use jc3_core::seam::Case;
use jc3_core::{KernelError, Noise};
use std::collections::BTreeMap;
use std::path::Path;
use std::sync::Arc;

/// The shared tables of a group (`<set>_<group>.ctx.seam`), read once and kept.
#[derive(Default)]
pub struct CtxCache {
    cases: BTreeMap<String, Case>,
}

impl CtxCache {
    pub fn new() -> Self {
        CtxCache::default()
    }
}

struct Ctx<'a>(&'a Case);

impl Ctx<'_> {
    fn f(&self, n: &str) -> Vec<f64> {
        self.0.array::<f64>(n).data
    }
    fn i(&self, n: &str) -> Vec<i64> {
        self.0.array::<i64>(n).data
    }
    fn flag(&self, n: &str) -> bool {
        self.0.meta[n].as_i64().unwrap_or(0) != 0
    }
    fn num(&self, n: &str) -> usize {
        self.0.meta[n].as_i64().unwrap_or(0) as usize
    }
}

fn palettes(ptr: &[i64], mat: &[i64], logp: &[f64], from: usize, count: usize) -> Vec<Option<Palette>> {
    (from..from + count)
        .map(|k| {
            let (a, b) = (ptr[k] as usize, ptr[k + 1] as usize);
            (b > a).then(|| Palette { items: (a..b).map(|j| (mat[j], logp[j])).collect() })
        })
        .collect()
}

/// `Recorded`: the five height-field reads of the forest cover, as the reference made them (a seam case holds no height field).
pub struct Recorded {
    pub h5: Vec<f64>,
    pub total: usize,
}

impl Ground for Recorded {
    fn height(&self, k: usize, i: usize, _x: f64, _z: f64) -> f64 {
        self.h5[k * self.total + i]
    }
}

struct NoGround;
impl Ground for NoGround {
    fn height(&self, _k: usize, _i: usize, _x: f64, _z: f64) -> f64 {
        panic!("the forest cover was not asked for, yet the kernel read the height field")
    }
}

/// A loaded case, as the kernel takes it.
pub struct CaseRun<'a> {
    pub case: &'a Case,
    pub tables: &'a Tables<'a>,
    pub patch: &'a PatchData<'a>,
    pub blocks: &'a [BlockIn<'a>],
    pub total: usize,
    pub nm: usize,
    pub soft: bool,
    pub forest: bool,
}

fn dist_win<'a>(g: &[i64; 4], a: &'a [Vec<f32>], b: &[f64; 4]) -> DistWindow<'a> {
    DistWindow { bbox: *b, i0: g[0], j0: g[1], ni: g[2] as usize, nj: g[3] as usize, d: &a[0] }
}

/// The climate raster the tables read: `w_rows` x `w_cols` x zones bytes of the full raster, from row `r0` and column `c0` (the whole mapped file with both 0 in the DLL).
#[derive(Clone, Copy)]
pub struct RasterWin<'a> {
    pub data: &'a [u8],
    pub w_rows: usize,
    pub w_cols: usize,
    pub r0: usize,
    pub c0: usize,
}

/// The shared tables of a run, decoded once from its case (`<set>_<group>.ctx.seam` in the parity tests, the image `native_patch.py` sends in the DLL): the arrays the
/// kernel's `Tables` borrow, the sites with their `SitePrep`, the palettes. A worker makes one when it opens and `with` lends it to every patch; decoding it per patch
/// copied every array each time (Europe's roads alone: 405,002 points, twice) and made the site grid again.
pub struct CtxTables {
    n101: Vec<f64>,
    n202: Vec<f64>,
    consts: Vec<f64>,
    class_mat: [i64; N_CLASSES],
    class_pal: Vec<Option<Palette>>,
    boxes: bool,
    sites: Option<(Arc<Sites>, Arc<SitePrep>)>,
    waters: Option<Waters>,
    climate: Option<CtxClimate>,
    paint: Option<CtxPaint>,
    rock: Option<Arc<RockTables>>,
}

struct CtxClimate {
    zones: Vec<ZoneTables>,
    /// `tl_lo`, `tl_hi`, `fo_lo`, `fo_hi`, `canopy`, `nz` values each.
    per_zone: Vec<f64>,
    has_bank: bool,
    has_bed: bool,
    q: Vec<f64>,
    fp: Vec<f64>,
    dither: Vec<f64>,
    geo: Vec<f64>,
    rows: usize,
    cols: usize,
}

struct CtxPaint {
    n909: Vec<f64>,
    index: Vec<i32>,
    tiles: Vec<u8>,
    pf: Vec<f64>,
    pi: Vec<i64>,
    gm: Vec<i64>,
    gw: Vec<f64>,
    gt: Vec<f64>,
    geo: Vec<f64>,
}

impl CtxTables {
    pub fn new(ctx: &Case) -> CtxTables {
        let ctx = Ctx(ctx);
        let (pp, pm, pl) = (ctx.i("pal_ptr"), ctx.i("pal_mat"), ctx.f("pal_logp"));
        let sites = ctx.flag("has_sites").then(|| {
            let (sf, si) = (ctx.f("site_f"), ctx.i("site_i"));
            let sites = sf
                .chunks(7)
                .zip(si.chunks(3))
                .map(|(f, i)| Site {
                    x: f[0],
                    z: f[1],
                    yaw: f[2],
                    length: f[3],
                    width: f[4],
                    clear: f[5],
                    corner: f[6],
                    shape: [Shape::Rect, Shape::Rounded, Shape::Ellipse, Shape::Hexagon][i[0] as usize],
                    asphalt: i[1] != 0,
                    gravel: i[2] != 0,
                })
                .collect();
            let (cf, ci, pts) = (ctx.f("cor_f"), ctx.i("cor_i"), ctx.f("cor_pts"));
            let flats = if ctx.0.has("cor_flat") { ctx.f("cor_flat") } else { Vec::new() }; // (a case written before there were any)
            let mut at = 0;
            let corridors = cf
                .chunks(4)
                .zip(ci.chunks(3))
                .enumerate()
                .map(|(k, (f, i))| {
                    let n = i[2] as usize;
                    let points = pts[at * 2..(at + n) * 2].chunks(2).map(|p| [p[0], p[1]]).collect();
                    at += n;
                    let opt = |v: f64| (!v.is_nan()).then_some(v);
                    let flat = flats.chunks(5).filter(|e| e[0] == k as f64).map(|e| [e[1], e[2], e[3], e[4]]).collect();
                    Corridor { points, clear: f[0], half: opt(f[1]), road_half: opt(f[2]), ramp: opt(f[3]), pad: i[0] != 0, yard: i[1] != 0, flat }
                })
                .collect();
            let st = Sites { sites, corridors };
            let prep = SitePrep::new(&st);
            (Arc::new(st), Arc::new(prep))
        });
        let climate = ctx.flag("has_climate").then(|| {
            let nz = ctx.num("nz");
            let (zp, zm, zl) = (ctx.i("zp_ptr"), ctx.i("zp_mat"), ctx.f("zp_logp"));
            let zones = (0..nz)
                .map(|k| {
                    let mut ps = palettes(&zp, &zm, &zl, k * 14, 14);
                    let (bed, bank) = (ps.pop().unwrap(), ps.pop().unwrap());
                    let mut zt = ZoneTables::new();
                    for (ci, p) in ps.into_iter().enumerate() {
                        if ZONE_CLASSES.contains(&ci) {
                            zt.variants[ci] = p.unwrap_or_default();
                        }
                    }
                    zt.bank = bank;
                    zt.bed = bed;
                    zt
                })
                .collect();
            CtxClimate {
                zones,
                per_zone: ctx.f("cl_f"),
                has_bank: ctx.flag("has_bank"),
                has_bed: ctx.flag("has_bed"),
                q: ctx.f("cl_q"),
                fp: ctx.f("cl_fp"),
                dither: ctx.f("ndither"),
                geo: ctx.f("cl_geo"),
                rows: ctx.num("rows"),
                cols: ctx.num("cols"),
            }
        });
        let paint = ctx.flag("has_paint").then(|| CtxPaint {
            n909: ctx.f("n909"),
            index: ctx.0.array::<i32>("pt_index").data,
            tiles: ctx.0.array::<u8>("pt_tiles").data,
            pf: ctx.f("pt_f"),
            pi: ctx.i("pt_i"),
            gm: ctx.i("pt_gmat"),
            gw: ctx.f("pt_gw"),
            gt: ctx.f("pt_gtot"),
            geo: ctx.f("pt_geo"),
        });
        // `rock_mat`: a row of 12 for the layer's own rock class and for each zone's: the open and the bare materials of the six forms (-1: no rule)
        let rock = ctx.0.has("rock_mat").then(|| {
            let kinds = ctx.0.array::<u8>("rock_kinds").data;
            let six = |r: &[i64]| std::array::from_fn(|k| r[k]);
            let mut rows: Vec<Option<RockRule>> = ctx.i("rock_mat").chunks(12).map(|r| (r[0] >= 0).then(|| RockRule { open: six(&r[..6]), bare: six(&r[6..]) })).collect();
            let zones = rows.split_off(1);
            Arc::new(RockTables { grows: kinds.iter().map(|k| k & 1 != 0).collect(), rock: kinds.iter().map(|k| k & 2 != 0).collect(), base: rows.pop().flatten(), zones })
        });
        CtxTables {
            n101: ctx.f("n101"),
            n202: ctx.f("n202"),
            consts: ctx.f("consts"),
            class_mat: ctx.i("class_mat").try_into().unwrap(),
            class_pal: palettes(&pp, &pm, &pl, 0, N_CLASSES),
            boxes: ctx.flag("has_boxes"),
            sites,
            waters: ctx.flag("has_waters").then(|| Waters { boxes: ctx.f("waters").chunks(5).map(|b| [b[0], b[1], b[2], b[3], b[4]]).collect() }),
            climate,
            paint,
            rock,
        }
    }

    /// The kernel's `Tables` over these arrays for one patch, and `f` with them. `ground` is the height field the forest cover reads. `raster_win` is required with a
    /// climate. `Refused` comes from `Tables::prepare`.
    pub fn with<R>(&self, ground: &dyn Ground, forest: bool, soft: bool, raster_win: Option<RasterWin<'_>>, f: impl FnOnce(&Tables<'_>) -> R) -> Result<R, KernelError> {
        let bad = |m: &str| KernelError::BadInput(m.into());
        let consts = &self.consts;
        let mut t = Tables::new(
            ground,
            forest,
            soft,
            consts[0],
            [consts[1], consts[2]],
            [consts[3], consts[4]],
            consts[5],
            Noise::new(&self.n101).ok_or_else(|| bad("n101"))?,
            Noise::new(&self.n202).ok_or_else(|| bad("n202"))?,
            self.class_mat,
            self.class_pal.clone(),
        );
        if !consts[6].is_nan() {
            t.beach_reach = Some(consts[6]);
        }
        t.boxes = self.boxes;
        if let Some((st, prep)) = &self.sites {
            t.set_sites(st.clone(), prep.clone());
        }
        t.waters = self.waters.clone();
        t.rock = self.rock.clone();
        if let Some(c) = &self.climate {
            let nz = c.zones.len();
            let cf = &c.per_zone;
            let rw = raster_win.ok_or_else(|| bad("a climate without a raster window"))?;
            let ras = Raster {
                data: rw.data,
                rows: c.rows,
                cols: c.cols,
                zones: nz,
                w_rows: rw.w_rows,
                w_cols: rw.w_cols,
                r0: rw.r0,
                c0: rw.c0,
                texel: c.geo[0],
                ox: c.geo[1],
                oz: c.geo[2],
            };
            t.climate = Some(ClimateTables {
                zones: c.zones.clone(),
                tl_lo: cf[..nz].to_vec(),
                tl_hi: cf[nz..2 * nz].to_vec(),
                fo_lo: cf[2 * nz..3 * nz].to_vec(),
                fo_hi: cf[3 * nz..4 * nz].to_vec(),
                canopy: cf[4 * nz..5 * nz].to_vec(),
                has_bank: c.has_bank,
                has_bed: c.has_bed,
                q: &c.q,
                fp: &c.fp,
                dither: Noise::new(&c.dither).ok_or_else(|| bad("ndither"))?,
                raster: ras,
            });
        }
        if let Some(pt) = &self.paint {
            let (mut iat, mut tat) = (0usize, 0usize);
            let layers = pt
                .pf
                .chunks(5)
                .zip(pt.pi.chunks(10))
                .enumerate()
                .map(|(k, (f, i))| {
                    let stack = (i[2] != 0).then(|| {
                        let (rows, cols, nt) = (i[5] as usize, i[6] as usize, i[7] as usize);
                        let s = PaintStack { i0: i[3], j0: i[4], icols: cols, irows: rows, index: &pt.index[iat..iat + rows * cols], stack: &pt.tiles[tat..tat + nt * 65536] };
                        iat += rows * cols;
                        tat += nt * 65536;
                        s
                    });
                    let look = if i[0] == 0 {
                        Look::Class(i[1] as usize)
                    } else {
                        Look::Ground { items: (i[8] as usize..i[9] as usize).map(|j| (pt.gm[j], pt.gw[j])).collect(), total: pt.gt[k] }
                    };
                    PaintLayer { stack, slope: [f[0], f[1]], height: [f[2], f[3]], look, canopy: f[4] }
                })
                .collect();
            t.paint = Some(PaintTables { x0: pt.geo[0], z0: pt.geo[1], layers, clump: Noise::new(&pt.n909).ok_or_else(|| bad("n909"))? });
        }
        t.prepare()?;
        Ok(f(&t))
    }
}

#[allow(clippy::type_complexity)]
/// Loads `path` (and its group's tables) and calls `f` with the kernel's inputs. `Refused` comes from `Tables::prepare`.
pub fn with_case<R>(path: &Path, cache: &mut CtxCache, f: impl FnOnce(&CaseRun<'_>) -> R) -> Result<R, KernelError> {
    let c = Case::open(path)?;
    let name = c.meta["ctx"].as_str().ok_or_else(|| KernelError::BadInput("a patch case without ctx".into()))?.to_string();
    if !cache.cases.contains_key(&name) {
        cache.cases.insert(name.clone(), Case::open(&path.with_file_name(format!("{name}.ctx.seam")))?);
    }
    let ctx = Ctx(&cache.cases[&name]);
    let (soft, forest) = (c.meta["soft"].as_i64().unwrap() != 0, c.meta["forest"].as_i64().unwrap() != 0);
    let nm = c.meta["nm"].as_u64().unwrap() as usize;
    // ---- the patch's arrays
    let mats = c.array::<i64>("mats").data;
    let blk_len = c.array::<i64>("blk_len").data;
    let (x, z, y, ny) = (c.array::<f64>("x").data, c.array::<f64>("z").data, c.array::<f64>("y").data, c.array::<f64>("ny").data);
    let total = x.len();
    let blk_win = c.array::<i64>("blk_win").data;
    let load_w = |pre: &str, kinds: bool| -> (Vec<[i64; 4]>, Vec<Vec<Vec<f32>>>, Vec<[f64; 4]>) {
        if !c.has(&format!("{pre}_geo")) {
            return (vec![], vec![], vec![]);
        }
        let boxes = c.array::<f64>(&format!("{pre}_box")).data.chunks(4).map(|b| [b[0], b[1], b[2], b[3]]).collect();
        let geo = c.array::<i64>(&format!("{pre}_geo")).data;
        let n = geo.len() / 4;
        let names: &[&str] = if kinds { &["river", "dr", "do"] } else { &["d"] };
        let arrs = (0..n).map(|k| names.iter().map(|s| c.array::<f32>(&format!("{pre}{k}_{s}")).data).collect()).collect();
        (geo.chunks(4).map(|g| [g[0], g[1], g[2], g[3]]).collect(), arrs, boxes)
    };
    let (cg, ca, cb) = load_w("cw", false);
    let (bg, ba, bb) = load_w("bw", false);
    let (kg, ka, kb) = load_w("kw", true);
    let cwin: Vec<DistWindow> = cg.iter().zip(&ca).zip(&cb).map(|((g, a), b)| dist_win(g, a, b)).collect();
    let bwin: Vec<DistWindow> = bg.iter().zip(&ba).zip(&bb).map(|((g, a), b)| dist_win(g, a, b)).collect();
    let kwin: Vec<KindWindow> = kg
        .iter()
        .zip(&ka)
        .zip(&kb)
        .map(|((g, a), b)| KindWindow { bbox: *b, i0: g[0], j0: g[1], ni: g[2] as usize, nj: g[3] as usize, river: &a[0], d_river: &a[1], d_other: &a[2] })
        .collect();
    let active: Vec<bool> = if c.has("active") { c.array::<u8>("active").data.iter().map(|&v| v != 0).collect() } else { vec![] };
    // ---- the tables
    let h5 = if forest { c.array::<f64>("h5").data } else { vec![] };
    let rec = Recorded { h5, total };
    let ng = NoGround;
    let ground: &dyn Ground = if forest { &rec } else { &ng };
    let raster;
    let rw = if ctx.0.meta["has_climate"].as_i64().unwrap_or(0) != 0 {
        raster = c.array::<u8>("cl_raster");
        Some(RasterWin { data: &raster.data, w_rows: raster.shape[0], w_cols: raster.shape[1], r0: c.meta["r0"].as_u64().unwrap() as usize, c0: c.meta["c0"].as_u64().unwrap() as usize })
    } else {
        None
    };
    CtxTables::new(ctx.0).with(ground, forest, soft, rw, |t| {
        // ---- the calls
        let mut blocks = Vec::new();
        let mut at = 0usize;
        for (b, &len) in blk_len.iter().enumerate() {
            let len = len as usize;
            let w = |k: usize| if blk_win[b * 3 + k] < 0 { u32::MAX } else { blk_win[b * 3 + k] as u32 };
            blocks.push(BlockIn { x: &x[at..at + len], z: &z[at..at + len], y: &y[at..at + len], ny: &ny[at..at + len], off: at, roofed: &[], rock: &[], coast: w(0), boxes: w(1), kinds: w(2) });
            at += len;
        }
        let pd = PatchData { mats: &mats, active: &active, coast: &cwin, boxes: &bwin, kinds: &kwin, rock: false };
        f(&CaseRun { case: &c, tables: t, patch: &pd, blocks: &blocks, total, nm, soft, forest })
    })
}

/// `case_files("texel")` minus the shared tables.
pub fn patch_cases() -> Vec<std::path::PathBuf> {
    jc3_core::seam::case_files("texel").into_iter().filter(|p| !p.to_string_lossy().ends_with(".ctx.seam")).collect()
}
