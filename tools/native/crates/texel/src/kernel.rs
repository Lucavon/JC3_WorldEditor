//! `texel_classes` and its callees for the blocks (calls) of one patch. See the crate docs for the shape of the interface.

use crate::climate::{self, Raster, ZoneTables, BANK_EDGES};
use crate::coast::{self, DistWindow, KindWindow};
use crate::npx::{argmax, np_max};
use crate::paint::{Look, PaintTables};
use crate::rock::{self, RockRule};
use crate::sites::{self, Part, SitePrep, Sites};
use crate::waters::Waters;
use crate::{Palette, Result, BANK_CLASSES, BEACH, FLAT, FOREST, GRAVEL, MAX_LAYERS, MAX_VARIANTS, MAX_ZONES, MID, N_CLASSES, PAD, ROAD, ROCK, SEA, YARD, ZONE_CLASSES};
use jc3_core::crt;
use jc3_core::npmath::{clip_np, max_np, min_np, np_sum};
use jc3_core::sampler::{smoothstep, HeightSampler};
use jc3_core::{KernelError, Noise};
use std::sync::Arc;

/// The height field `H` as the forest cover reads it: five evaluations per texel (`k` = 0 the texel, 1 and 2 at x + 4 and x - 4, 3 and 4 at z + 4 and z - 4).
/// `i` is the texel's place in the flat arrays of the call list; the core sampler ignores both, the seam test's recorded heights use them.
pub trait Ground {
    fn height(&self, k: usize, i: usize, x: f64, z: f64) -> f64;
}

impl Ground for HeightSampler<'_> {
    #[inline]
    fn height(&self, _k: usize, _i: usize, x: f64, z: f64) -> f64 {
        HeightSampler::height(self, x, z)
    }
}

/// The climate of `H.climate` as this kernel needs it. The per-zone arrays are `Climate.tl_lo` and the others, in zone order.
pub struct ClimateTables<'a> {
    pub zones: Vec<ZoneTables>,
    pub tl_lo: Vec<f64>,
    pub tl_hi: Vec<f64>,
    pub fo_lo: Vec<f64>,
    pub fo_hi: Vec<f64>,
    pub canopy: Vec<f64>,
    pub has_bank: bool,
    pub has_bed: bool,
    /// `Climate._q` and `np.linspace(0, 1, len(_q))`: the dither's percentile table.
    pub q: &'a [f64],
    pub fp: &'a [f64],
    /// `Noise(DITHER_SEED)`.
    pub dither: Noise<'a>,
    pub raster: Raster<'a>,
}

/// What the kernel needs to know of the materials for sculpted rock (`terrain_gen.rock_tables`).
#[derive(Clone, Debug, Default)]
pub struct RockTables {
    /// Per material id (1,024): it grows plants or trees or shows grass (`terrain_gen.living`); it is a rock of a palette, whose place the rule takes.
    pub grows: Vec<bool>,
    pub rock: Vec<bool>,
    /// The rule of the layer's own rock class and of each climate zone's (None: that palette holds no rock).
    pub base: Option<RockRule>,
    pub zones: Vec<Option<RockRule>>,
}

impl RockTables {
    fn is(set: &[bool], m: i64) -> bool {
        usize::try_from(m).is_ok_and(|m| set.get(m) == Some(&true))
    }
}

/// Everything a worker holds for the whole run (`H`, `apply_style`, sites, waters, climate, paint). Call `prepare` once after filling it.
pub struct Tables<'a> {
    pub ground: &'a dyn Ground,
    /// `a["forest"]`, `a["soft"]`.
    pub forest: bool,
    pub soft: bool,
    /// `terrain_gen.SEA`.
    pub sea: f64,
    /// `terrain_gen.TREELINE`.
    pub treeline: [f64; 2],
    /// `VARIANT_SCALES`, `VARIANT_STRENGTH`.
    pub variant_scales: [f64; 2],
    pub variant_strength: f64,
    /// `_noise(seed + 101)`, `_noise(seed + 202)`.
    pub n101: Noise<'a>,
    pub n202: Noise<'a>,
    /// `MAT[c]` per class, and `VARIANTS.get(c)` (None: no variants).
    pub class_mat: [i64; N_CLASSES],
    pub class_pal: Vec<Option<Palette>>,
    pub sites: Option<Arc<Sites>>,
    pub waters: Option<Waters>,
    /// `H.coast.reach` when the layer has the coast rule.
    pub beach_reach: Option<f64>,
    /// `H.coast_boxes` is set.
    pub boxes: bool,
    pub climate: Option<ClimateTables<'a>>,
    pub paint: Option<PaintTables<'a>>,
    /// The materials of the rock on sculpted faces (`rock.rs`); a run without a sculpt never reads them.
    pub rock: Option<Arc<RockTables>>,
    /// What `prepare` computes once from `sites` (or what `set_sites` was given), and the table it was made for.
    site_prep: Option<Arc<SitePrep>>,
    prep_for: usize,
    prepared: bool,
}

impl<'a> Tables<'a> {
    #[allow(clippy::too_many_arguments)]
    pub fn new(
        ground: &'a dyn Ground,
        forest: bool,
        soft: bool,
        sea: f64,
        treeline: [f64; 2],
        variant_scales: [f64; 2],
        variant_strength: f64,
        n101: Noise<'a>,
        n202: Noise<'a>,
        class_mat: [i64; N_CLASSES],
        class_pal: Vec<Option<Palette>>,
    ) -> Self {
        Tables {
            ground,
            forest,
            soft,
            sea,
            treeline,
            variant_scales,
            variant_strength,
            n101,
            n202,
            class_mat,
            class_pal,
            sites: None,
            waters: None,
            beach_reach: None,
            boxes: false,
            climate: None,
            paint: None,
            rock: None,
            site_prep: None,
            prep_for: 0,
            prepared: false,
        }
    }

    /// The sites of a run with what `prepare` would compute from them, made once by the caller (a worker keeps both for all its patches).
    pub fn set_sites(&mut self, sites: Arc<Sites>, prep: Arc<SitePrep>) {
        self.prep_for = Arc::as_ptr(&sites) as usize;
        self.sites = Some(sites);
        self.site_prep = Some(prep);
    }

    /// Checks what the kernel cannot take (refused: the patch fails with that text) and computes what is the same for every call.
    pub fn prepare(&mut self) -> Result<()> {
        if self.class_pal.len() != N_CLASSES {
            return Err(KernelError::BadInput("class_pal: 12 entries".into()));
        }
        for p in self.class_pal.iter().flatten() {
            if p.items.len() > MAX_VARIANTS {
                return Err(KernelError::Refused(format!("a palette of {} variants (the kernel holds {MAX_VARIANTS})", p.items.len())));
            }
        }
        if let Some(s) = &self.sites {
            s.check()?;
            if self.site_prep.is_none() || self.prep_for != Arc::as_ptr(s) as usize {
                self.site_prep = Some(Arc::new(SitePrep::new(s)));
                self.prep_for = Arc::as_ptr(s) as usize;
            }
        }
        if let Some(c) = &self.climate {
            let nz = c.zones.len();
            if nz == 0 || nz > MAX_ZONES || c.raster.zones != nz {
                return Err(KernelError::Refused(format!("climate: {nz} zones over a raster of {} (the kernel holds 1..{MAX_ZONES}, as many as the raster)", c.raster.zones)));
            }
            for v in [&c.tl_lo, &c.tl_hi, &c.fo_lo, &c.fo_hi, &c.canopy] {
                if v.len() != nz {
                    return Err(KernelError::BadInput("climate: per-zone arrays of the zone count".into()));
                }
            }
            for z in &c.zones {
                for p in z.variants.iter().chain(z.bank.iter()).chain(z.bed.iter()) {
                    if p.items.len() > MAX_VARIANTS {
                        return Err(KernelError::Refused(format!("a palette of {} variants (the kernel holds {MAX_VARIANTS})", p.items.len())));
                    }
                }
            }
        }
        if let Some(p) = &self.paint {
            if p.layers.len() > MAX_LAYERS {
                return Err(KernelError::Refused(format!("{} paint layers (the kernel holds {MAX_LAYERS})", p.layers.len())));
            }
        }
        self.prepared = true;
        Ok(())
    }
}

/// What changes with the patch: `MATS`, the active climate zones and the coast windows built for it.
pub struct PatchData<'a> {
    /// `tg.MATS` inside this patch's `climate_scope`: its length is the width of every per-texel array.
    pub mats: &'a [i64],
    /// `Climate.active` (one flag per zone); ignored without a climate.
    pub active: &'a [bool],
    /// Windows of `H.coast`, of `H.coast_boxes`, and the river-or-sea windows of `H.coast`.
    pub coast: &'a [DistWindow<'a>],
    pub boxes: &'a [DistWindow<'a>],
    pub kinds: &'a [KindWindow<'a>],
    /// The patch takes the rock rule's materials (its `MATS` hold them). Off: a far LOD that stores a colour only, and every patch no sculpt reaches.
    pub rock: bool,
}

/// One call of `texel_classes`: the texels' world X, Z, surface Y and the Y of the world normal, and which window of each list serves the call.
pub struct BlockIn<'a> {
    pub x: &'a [f64],
    pub z: &'a [f64],
    pub y: &'a [f64],
    pub ny: &'a [f64],
    /// The call's first texel in the flat arrays of the call list (for `Ground`).
    pub off: usize,
    /// Per texel: under a roof of rock (a 3D sculpt's bore floor or the ground under an overhang, not the column top): the ground it would have in the open, but
    /// rock in the place of every material that grows something. Empty = no texel is (every call without a sculpt).
    pub roofed: &'a [bool],
    /// Per texel: what the rock rule says of it (`rock::texel`). Empty = no sculpt reaches the call.
    pub rock: &'a [rock::Texel],
    pub coast: u32,
    pub boxes: u32,
    pub kinds: u32,
}

/// `material id -> column of this patch's MATS` (the last one wins, as `{m: i for i, m in enumerate(MATS)}` does).
struct Cols {
    col: Vec<i32>,
}

impl Cols {
    fn new(mats: &[i64]) -> Self {
        let top = mats.iter().copied().max().unwrap_or(0).max(0) as usize;
        let mut col = vec![-1i32; top + 1];
        for (i, &m) in mats.iter().enumerate() {
            if m >= 0 {
                col[m as usize] = i as i32;
            }
        }
        Cols { col }
    }

    #[inline(always)]
    fn of(&self, m: i64) -> Result<usize> {
        match self.col.get(m as usize) {
            Some(&c) if m >= 0 && c >= 0 => Ok(c as usize),
            _ => Err(KernelError::Refused(format!("material {m} is not in this patch's MATS (Python raises a KeyError)"))),
        }
    }
}

#[derive(Default)]
struct Scratch {
    outside: Vec<f64>,
    cd: Vec<f64>,
    near: Vec<u32>,
    near_ptr: Vec<u32>,
    keys: Vec<u64>,
    /// The sites and the corridors this call can meet (`SitePrep`), ascending: row `a` of `outside` / `cd` is for the a-th of them.
    live_s: Vec<u32>,
    live_k: Vec<u32>,
    reach: Vec<u32>,
    shares: Vec<f32>,
    zone: Vec<u32>,
    dcoast: Vec<f64>,
    cover: Vec<f64>,
    m: Vec<f64>,
    bank: Vec<f64>,
    bed: Vec<f64>,
    w: Vec<f64>,
    wz: Vec<f64>,
    wb: Vec<f64>,
    fcache: Vec<f64>,
}

/// The state a worker keeps between calls: scratch buffers only. Nothing here changes a result.
#[derive(Default)]
pub struct Kernel {
    sc: Scratch,
}

struct Blk<'x, 'a> {
    t: &'x Tables<'a>,
    p: &'x PatchData<'x>,
    b: &'x BlockIn<'x>,
    n: usize,
    nz: usize,
}

impl Kernel {
    pub fn new() -> Self {
        Kernel::default()
    }

    /// All the calls of a patch. `cls[i]` gets the class index (`CLASSES` order) of texel `i` of the flat arrays; with `soft`, `mem[i * mats..][..mats]` its painted
    /// material weights (float64, the width of this patch's `MATS`; `mem` is written, not added to). Errors leave the outputs unspecified.
    pub fn texel_classes(&mut self, t: &Tables, p: &PatchData, blocks: &[BlockIn], cls: &mut [u8], mem: &mut [f64]) -> Result<()> {
        if !t.prepared {
            return Err(KernelError::BadInput("Tables::prepare was not called".into()));
        }
        let total: usize = blocks.iter().map(|b| b.x.len()).sum();
        let nm = p.mats.len();
        if cls.len() != total || (t.soft && mem.len() != total * nm) {
            return Err(KernelError::BadInput("output arrays of the wrong size".into()));
        }
        let cols = Cols::new(p.mats);
        let mut at = 0;
        for b in blocks {
            let n = b.x.len();
            if n == 0 {
                continue;
            }
            if b.z.len() != n || b.y.len() != n || b.ny.len() != n || !(b.roofed.is_empty() || b.roofed.len() == n) || !(b.rock.is_empty() || b.rock.len() == n) {
                return Err(KernelError::BadInput("a call's arrays differ in length".into()));
            }
            let (c, m) = (&mut cls[at..at + n], if t.soft { &mut mem[at * nm..(at + n) * nm] } else { &mut mem[..0] });
            self.block(t, p, &cols, b, c, m)?;
            at += n;
        }
        Ok(())
    }

    fn block(&mut self, t: &Tables, p: &PatchData, cols: &Cols, b: &BlockIn, cls: &mut [u8], mem: &mut [f64]) -> Result<()> {
        let n = b.x.len();
        let nz = t.climate.as_ref().map_or(0, |c| c.zones.len());
        let sc = &mut self.sc;
        let (xmin, xmax, zmin, zmax) = (np_min(b.x), np_max(b.x), np_min(b.z), np_max(b.z));

        // ---- sites: the distance of each site and corridor the call can meet (`SitePrep`: the others give exactly 0 everywhere in it)
        sc.live_s.clear();
        sc.live_k.clear();
        if let (Some(st), Some(prep)) = (&t.sites, &t.site_prep) {
            if n > 4096 && !prep.saturates && !st.corridors.is_empty() {
                return Err(KernelError::Refused("a corridor that Python's binned distance would change (> 4,096 texels in a call)".into()));
            }
            prep.live_sites(xmin, xmax, zmin, zmax, &mut sc.live_s);
            sc.outside.resize(sc.live_s.len() * n, 0.0);
            for (a, &j) in sc.live_s.iter().enumerate() {
                let s = &st.sites[j as usize];
                let (ca, sa) = prep.cs[j as usize];
                for i in 0..n {
                    sc.outside[a * n + i] = st.outside_cs(s, ca, sa, b.x[i], b.z[i]);
                }
            }
            prep.live_corridors(st, xmin, xmax, zmin, zmax, &mut sc.keys, &mut sc.live_k, &mut sc.near_ptr, &mut sc.near);
            sc.cd.resize(sc.live_k.len() * n, 0.0);
            for (a, &k) in sc.live_k.iter().enumerate() {
                let c = &st.corridors[k as usize];
                let near = &sc.near[sc.near_ptr[a] as usize..sc.near_ptr[a + 1] as usize];
                for i in 0..n {
                    sc.cd[a * n + i] = sites::corridor_dist_at(c, near, b.x[i], b.z[i]);
                }
            }
        }
        // ---- the waters that reach the call
        if let Some(w) = &t.waters {
            w.reach(xmin, zmin, xmax, zmax, &mut sc.reach);
        }
        // ---- climate shares (float32) and the zone each texel picks
        let mut active_zones: Vec<usize> = Vec::new();
        let mut single = false;
        if let Some(cl) = &t.climate {
            if p.active.len() != nz {
                return Err(KernelError::BadInput("PatchData::active: one flag per zone".into()));
            }
            active_zones = (0..nz).filter(|&k| p.active[k]).collect();
            single = active_zones.len() == 1;
            let all = active_zones.len() == nz;
            let lone = p.active.iter().position(|&a| a).unwrap_or(0);
            if t.forest || t.soft {
                sc.shares.resize(n * nz, 0.0);
                let win = cl.raster.window(xmin, zmin, xmax, zmax);
                for i in 0..n {
                    let row = &mut sc.shares[i * nz..(i + 1) * nz];
                    cl.raster.weights(win, b.x[i], b.z[i], row)?;
                    climate::restrict(row, p.active, all, lone);
                }
                if t.soft && !single {
                    sc.zone.resize(n, 0);
                    for i in 0..n {
                        let u = climate::uniform(&cl.dither, cl.q, cl.fp, b.x[i], b.z[i]);
                        sc.zone[i] = climate::pick_zone(&sc.shares[i * nz..(i + 1) * nz], u) as u32;
                    }
                }
            }
        }
        // ---- distance to the water for the beach rule
        let beach = t.beach_reach;
        if let Some(reach) = beach {
            sc.dcoast.resize(n, 0.0);
            let w = window(p.coast, b.coast, "coast")?;
            if !coast::holds(&w.bbox, coast::pads(reach).0, xmin, zmin, xmax, zmax) {
                return Err(KernelError::Refused("a coast window that does not hold the call's box and the coast's pad".into()));
            }
            for i in 0..n {
                sc.dcoast[i] = w.dist(b.x[i], b.z[i])?;
            }
        }
        let bk = Blk { t, p, b, n, nz };
        // ---- far-forest cover
        if t.forest {
            sc.cover.resize(n, 0.0);
            for i in 0..n {
                let c = forest_cover(&bk, sc, i);
                sc.cover[i] = c;
            }
        }
        if !t.soft {
            for i in 0..n {
                let h = b.y[i] - t.sea;
                let bf = beach.map(|r| coast::beach_factor(r, sc.dcoast[i], &t.n101, b.x[i], b.z[i], b.ny[i]));
                let mut c = FLAT;
                if b.ny[i] < 0.9 {
                    c = MID;
                }
                if b.ny[i] < 0.7 {
                    c = ROCK;
                }
                if if let Some(f) = bf { h < 4.0 && f >= 0.5 } else { h < 4.0 } {
                    c = BEACH;
                }
                if h < -3.0 {
                    c = SEA;
                }
                if t.forest && sc.cover[i] >= 0.5 && (c == FLAT || c == MID) {
                    c = FOREST;
                }
                if b.roofed.get(i) == Some(&true) {
                    c = PAD;
                }
                cls[i] = c as u8;
            }
            return Ok(());
        }
        // ---- memberships
        sc.m.resize(n * N_CLASSES, 0.0);
        for i in 0..n {
            let row = memberships(&bk, sc, i);
            sc.m[i * N_CLASSES..(i + 1) * N_CLASSES].copy_from_slice(&row);
            cls[i] = argmax(&row) as u8;
        }
        // ---- material weights (climate: the bank and bed shares first)
        let nm = p.mats.len();
        mem.fill(0.0);
        let mut has_bank = false;
        let mut has_bed = false;
        if let Some(cl) = &t.climate {
            if cl.has_bank {
                if let Some(reach) = beach {
                    has_bank = true;
                    sc.bank.resize(n, 0.0);
                    let kw = window_k(p.kinds, b.kinds)?;
                    if !coast::holds(&kw.bbox, coast::pads(reach).1, xmin, zmin, xmax, zmax) {
                        return Err(KernelError::Refused("a river-or-sea window that does not hold the call's box and the coast's kind pad".into()));
                    }
                    let bw = if t.boxes { Some(window(p.boxes, b.boxes, "coast_boxes")?) } else { None };
                    if let Some(bw) = &bw {
                        if !coast::holds(&bw.bbox, coast::pads(reach).0, xmin, zmin, xmax, zmax) {
                            return Err(KernelError::Refused("a water-box window that does not hold the call's box and the coast's pad".into()));
                        }
                    }
                    for i in 0..n {
                        let (x, z) = (b.x[i], b.z[i]);
                        let mut out = None;
                        if let Some(bw) = &bw {
                            let d = bw.dist(x, z)? - sc.dcoast[i];
                            let tt = clip_np((d - BANK_EDGES.0) / (BANK_EDGES.1 - BANK_EDGES.0), 0.0, 1.0);
                            out = Some(1.0 - tt * tt * (3.0 - 2.0 * tt));
                        }
                        let rb = kw.bank(reach, x, z)?;
                        sc.bank[i] = match out {
                            Some(o) => max_np(o, rb),
                            None => rb,
                        };
                    }
                }
            }
            if cl.has_bed {
                let coast_on = beach.is_some();
                if coast_on || t.waters.is_some() {
                    has_bed = true;
                    sc.bed.resize(n, 0.0);
                    let kw = if coast_on { Some(window_k(p.kinds, b.kinds)?) } else { None };
                    if let (Some(kw), Some(r)) = (&kw, beach) {
                        if !coast::holds(&kw.bbox, coast::pads(r).1, xmin, zmin, xmax, zmax) {
                            return Err(KernelError::Refused("a river-or-sea window that does not hold the call's box and the coast's kind pad".into()));
                        }
                    }
                    for i in 0..n {
                        let mut out = None;
                        if let Some(kw) = &kw {
                            out = Some(kw.river_bed(b.x[i], b.z[i])?);
                        }
                        if let Some(w) = &t.waters {
                            let wm = w.mask(&sc.reach, b.x[i], b.z[i], (b.y[i] - t.sea) + t.sea);
                            out = Some(match out {
                                Some(o) => max_np(o, wm),
                                None => wm,
                            });
                        }
                        sc.bed[i] = out.unwrap();
                    }
                }
            }
        }
        sc.fcache.resize(n * nm, 0.0);
        sc.fcache.fill(f64::NAN);
        weights(&bk, sc, cols, &active_zones, single, has_bank, has_bed, mem)?;
        if let Some(pt) = &t.paint {
            paint_apply(&bk, sc, cols, pt, mem)?;
        }
        if b.roofed.contains(&true) {
            clear_under_roofs(&bk, sc, cols, single, &active_zones, mem)?;
        }
        Ok(())
    }
}

#[inline]
fn np_min(a: &[f64]) -> f64 {
    let mut m = a[0];
    for &v in &a[1..] {
        m = min_np(m, v);
    }
    m
}

fn window<'a>(ws: &'a [DistWindow<'a>], i: u32, what: &str) -> Result<&'a DistWindow<'a>> {
    ws.get(i as usize).ok_or_else(|| KernelError::BadInput(format!("a call names no {what} window")))
}

fn window_k<'a>(ws: &'a [KindWindow<'a>], i: u32) -> Result<&'a KindWindow<'a>> {
    ws.get(i as usize).ok_or_else(|| KernelError::BadInput("a call names no river-or-sea window".into()))
}

/// `terrain_gen.forest_cover` for texel `i` of the block.
fn forest_cover(bk: &Blk, sc: &Scratch, i: usize) -> f64 {
    let (t, b) = (bk.t, bk.b);
    let (x, z) = (b.x[i], b.z[i]);
    let g = b.off + i;
    let h = t.ground.height(0, g, x, z) - t.sea;
    let e = 4.0;
    let grad = crt::hypot(t.ground.height(1, g, x + e, z) - t.ground.height(2, g, x - e, z), t.ground.height(3, g, x, z + e) - t.ground.height(4, g, x, z - e)) / (2.0 * e);
    let stands = t.n101.fbm(x / 380.0 + 3.0, z / 380.0 - 8.0, 4, 2.0, 0.5) + 0.25 * t.n101.fbm(x / 60.0, z / 60.0, 2, 2.0, 0.5);
    let mut c = match &t.climate {
        None => smoothstep(8.0, 30.0, h) * (1.0 - smoothstep(t.treeline[0], t.treeline[1], h)) * (1.0 - smoothstep(0.55, 0.85, grad)) * smoothstep(-0.12, 0.08, stands + 0.15),
        Some(cl) => {
            let s = &sc.shares[i * bk.nz..(i + 1) * bk.nz];
            let can = climate::blend(s, &cl.canopy);
            smoothstep(climate::blend(s, &cl.fo_lo), climate::blend(s, &cl.fo_hi), h)
                * (1.0 - smoothstep(climate::blend(s, &cl.tl_lo), climate::blend(s, &cl.tl_hi), h))
                * (1.0 - smoothstep(0.55, 0.85, grad))
                * smoothstep(-0.12, 0.08, stands + 0.15 - 0.45 * (1.0 - can))
                * smoothstep(0.0, 0.1, can)
        }
    };
    c = clip_np((c - 0.5) * 3.0 + 0.5, 0.0, 1.0);
    if let Some(pt) = &t.paint {
        c = pt.cover(c, x, z, h, crate::npx::degrees(crt::atan(grad)));
    }
    if let Some(w) = &t.waters {
        c *= 1.0 - w.mask(&sc.reach, x, z, h + t.sea);
    }
    if t.sites.is_some() {
        c *= 1.0 - sites_clear(bk, sc, i, Part::Both);
    }
    c
}

/// `Sites.clear(x, z, part)` for texel `i` (margin 0).
#[inline]
fn sites_clear(bk: &Blk, sc: &Scratch, i: usize, part: Part) -> f64 {
    let st = bk.t.sites.as_ref().unwrap();
    let n = bk.n;
    let mut c = 0.0f64;
    if part != Part::YardCorridors {
        for (a, &j) in sc.live_s.iter().enumerate() {
            let r = st.sites[j as usize].clear;
            c = max_np(c, 1.0 - smoothstep(r - 6.0, r, sc.outside[a * n + i] - 0.0));
        }
    }
    if part != Part::Sites {
        for (a, &k) in sc.live_k.iter().enumerate() {
            let kc = &st.corridors[k as usize];
            if part == Part::YardCorridors && !kc.yard {
                continue;
            }
            let r = kc.clear;
            c = max_np(c, 1.0 - smoothstep(r - 4.0, r, sc.cd[a * n + i] - 0.0));
        }
    }
    c
}

/// `Sites.floor(x, z, part)` for texel `i`: "sites" (`sites_part`) or "corridors".
#[inline]
fn sites_floor(bk: &Blk, sc: &Scratch, i: usize, sites_part: bool) -> f64 {
    let st = bk.t.sites.as_ref().unwrap();
    let n = bk.n;
    let mut c = 0.0f64;
    if sites_part {
        for a in 0..sc.live_s.len() {
            c = max_np(c, 1.0 - smoothstep(0.0, 1.0, sc.outside[a * n + i]));
        }
    } else {
        for (a, &k) in sc.live_k.iter().enumerate() {
            let kc = &st.corridors[k as usize];
            if kc.pad {
                c = max_np(c, sites::edge(kc.ramp, kc.half.unwrap() + 0.5, 0.5, sc.cd[a * n + i]));
            }
        }
    }
    c
}

/// `Sites.surface(x, z, kind)` for texel `i`.
#[inline]
fn sites_surface(bk: &Blk, sc: &Scratch, i: usize, gravel: bool) -> f64 {
    let st = bk.t.sites.as_ref().unwrap();
    let n = bk.n;
    let mut c = 0.0f64;
    for (a, &j) in sc.live_s.iter().enumerate() {
        let s = &st.sites[j as usize];
        if if gravel { s.gravel } else { s.asphalt } {
            c = max_np(c, 1.0 - smoothstep(0.0, 0.5, sc.outside[a * n + i]));
        }
    }
    c
}

/// `Sites.road(x, z)` for texel `i`.
#[inline]
fn sites_road(bk: &Blk, sc: &Scratch, i: usize) -> f64 {
    let st = bk.t.sites.as_ref().unwrap();
    let n = bk.n;
    let mut c = sites_surface(bk, sc, i, false);
    for (a, &k) in sc.live_k.iter().enumerate() {
        let kc = &st.corridors[k as usize];
        if let Some(rh) = kc.road_half {
            c = max_np(c, sites::edge(kc.ramp, rh + 0.25, 0.25, sc.cd[a * n + i]));
        }
    }
    c
}

/// `terrain_gen.memberships` for texel `i` of the block: twelve memberships summing to 1.
fn memberships(bk: &Blk, sc: &Scratch, i: usize) -> [f64; N_CLASSES] {
    let (t, b) = (bk.t, bk.b);
    let (x, z, ny) = (b.x[i], b.z[i], b.ny[i]);
    let h = b.y[i] - t.sea;
    let nz = &t.n101;
    let mut sea = 1.0 - smoothstep(-5.0, -1.0, h);
    let hb = h + 0.8 * nz.fbm(x / 14.0, z / 14.0, 4, 2.0, 0.5);
    let width = 0.5 + 1.0 * smoothstep(-0.3, 0.4, nz.fbm(x / 25.0 + 57.1, z / 25.0 - 13.7, 3, 2.0, 0.5));
    let mut land = smoothstep(3.0, 5.0, hb);
    let mut s1 = smoothstep(3.0, 5.0, hb + width);
    if let Some(r) = t.beach_reach {
        let k = coast::beach_factor(r, sc.dcoast[i], nz, x, z, ny);
        land = 1.0 - (1.0 - land) * k;
        s1 = 1.0 - (1.0 - s1) * k;
    }
    // a steep face of a sculpt is rock down into the water, with the slopes of the coast's banks (`coast::beach_factor`): no sand on the wall of a sea cave or an arch's leg
    let wall = b.rock.get(i).map_or(0.0, |r| r.share * (1.0 - smoothstep(0.8, 0.92, ny)));
    if wall > 0.0 {
        sea *= 1.0 - wall;
        land = 1.0 - (1.0 - land) * (1.0 - wall);
        s1 = 1.0 - (1.0 - s1) * (1.0 - wall);
    }
    let band = (1.0 - sea) * max_np(s1 - land, 0.0);
    let beach = (1.0 - sea) * (1.0 - s1);
    let q1 = smoothstep(-0.15, 0.15, nz.fbm(x / 9.0 - 211.3, z / 9.0 + 77.7, 3, 2.0, 0.5));
    let q2 = smoothstep(0.1, 0.35, nz.fbm(x / 11.0 + 401.9, z / 11.0 - 5.3, 3, 2.0, 0.5));
    let gravel = band * q2;
    let shore = (band - gravel) * q1;
    let shore2 = band - gravel - shore;
    let nyy = ny + 0.07 * nz.fbm(x / 30.0 + 733.1, z / 30.0 - 91.4, 3, 2.0, 0.5) - 0.06 * smoothstep(300.0, 650.0, h);
    let rock = land * (1.0 - smoothstep(0.64, 0.76, nyy));
    let flat = land * smoothstep(0.86, 0.94, nyy);
    let mid = land - rock - flat;
    let f = if t.forest { smoothstep(0.35, 0.65, sc.cover[i]) } else { 0.0 };
    let forest = (flat + mid) * f;
    let mut m = [sea, beach, flat * (1.0 - f), max_np(mid, 0.0) * (1.0 - f), rock, forest, shore, shore2, gravel, 0.0, 0.0, 0.0];
    let den = max_np(np_sum(&m), 1e-9);
    for v in m.iter_mut() {
        *v /= den;
    }
    if let Some(w) = &t.waters {
        let wm = w.mask(&sc.reach, x, z, h + t.sea);
        for v in m.iter_mut() {
            *v *= 1.0 - wm;
        }
        m[SEA] += wm;
    }
    // (a building or a road at (x, z) is on the hill, not in the bore under it)
    if t.sites.is_some() && b.roofed.get(i) != Some(&true) {
        // Building pads and clearings are land only; a road's bed and asphalt follow the track over any ground above the sea, but not up a steep face of a sculpt (its strip is
        // a stripe of the map: the wall over a tunnel's mouth stands right on the end of it). The face's border is the rock class's.
        let bed = 1.0 - b.rock.get(i).map_or(0.0, |r| r.share * (1.0 - smoothstep(0.64, 0.76, nyy)));
        let ground = (1.0 - sea) * bed;
        let fc = sites_floor(bk, sc, i, false) * ground;
        let c = max_np(max_np(sites_clear(bk, sc, i, Part::Sites), sites_clear(bk, sc, i, Part::YardCorridors) * bed) * land, fc);
        let fl = max_np(sites_floor(bk, sc, i, true) * land, fc);
        for v in m.iter_mut() {
            *v *= 1.0 - c;
        }
        m[YARD] += c - min_np(fl, c);
        m[PAD] += min_np(fl, c);
        let g = sites_surface(bk, sc, i, true) * land;
        for v in m.iter_mut() {
            *v *= 1.0 - g;
        }
        m[GRAVEL] += g;
        let r = sites_road(bk, sc, i) * ground;
        for v in m.iter_mut() {
            *v *= 1.0 - r;
        }
        m[ROAD] += r;
    }
    m
}

/// `field(m)` of `material_weights` at texel `i`, made the first time it is needed.
#[inline]
fn field(bk: &Blk, fcache: &mut [f64], nm: usize, i: usize, col: usize, mat: i64) -> f64 {
    let slot = &mut fcache[i * nm + col];
    if slot.is_nan() {
        let t = bk.t;
        let o = (mat as f64 * 0.6180339887 % 1.0) * 997.0;
        let (big, small) = (t.variant_scales[0], t.variant_scales[1]);
        let (x, z) = (bk.b.x[i], bk.b.z[i]);
        *slot = 0.7 * t.n202.fbm(x / big + o, z / big - o * 0.7, 3, 2.0, 0.5) + 0.3 * t.n202.value(x / small - o * 1.3, z / small + o);
    }
    *slot
}

/// The softmax weights of a palette at texel `i` (`s` after `s /= s.sum`), the core of `_spread` and of the plain class loop.
#[inline]
fn softmax(bk: &Blk, fcache: &mut [f64], nm: usize, cols: &Cols, i: usize, pal: &Palette, s: &mut [f64; MAX_VARIANTS]) -> Result<()> {
    let k = pal.items.len();
    for (j, &(m, logp)) in pal.items.iter().enumerate() {
        let col = cols.of(m)?;
        s[j] = logp + bk.t.variant_strength * field(bk, fcache, nm, i, col, m);
    }
    let mx = np_max(&s[..k]);
    for v in s[..k].iter_mut() {
        *v = crt::exp(*v - mx);
    }
    let tot = np_sum(&s[..k]);
    for v in s[..k].iter_mut() {
        *v /= tot;
    }
    Ok(())
}

/// `_spread(out, col, field, vs, w)` for texel `i`: add `w` to one material, or share it between the palette's by the softmax.
#[inline]
fn spread(bk: &Blk, fcache: &mut [f64], nm: usize, cols: &Cols, i: usize, pal: &Palette, w: f64, row: &mut [f64]) -> Result<()> {
    if pal.items.len() == 1 {
        row[cols.of(pal.items[0].0)?] += w;
        return Ok(());
    }
    let mut s = [0.0f64; MAX_VARIANTS];
    softmax(bk, fcache, nm, cols, i, pal, &mut s)?;
    for (j, &(m, _)) in pal.items.iter().enumerate() {
        row[cols.of(m)?] += w * s[j];
    }
    Ok(())
}

/// `spread` of the rock class at a texel of a sculpted face: the share of the palette's rocks that follows the rule goes to the rule's materials, the rest (snow on the rock, and
/// all of it where the sculpt moved nothing) stays the palette's.
#[inline]
fn spread_rock(bk: &Blk, fcache: &mut [f64], nm: usize, cols: &Cols, i: usize, pal: &Palette, rule: Option<&RockRule>, w: f64, row: &mut [f64]) -> Result<()> {
    let at = bk.b.rock.get(i).filter(|t| t.share > 0.0);
    let (Some(at), Some(rule), Some(tables), true) = (at, rule, bk.t.rock.as_deref(), bk.p.rock) else {
        return spread(bk, fcache, nm, cols, i, pal, w, row);
    };
    let mut s = [0.0f64; MAX_VARIANTS];
    softmax(bk, fcache, nm, cols, i, pal, &mut s)?;
    let mut ruled = 0.0;
    for (j, &(m, _)) in pal.items.iter().enumerate() {
        let r = if RockTables::is(&tables.rock, m) { s[j] * at.share } else { 0.0 };
        ruled += r;
        row[cols.of(m)?] += w * (s[j] - r);
    }
    add_rock(bk, cols, i, rule, w * ruled, row)
}

/// Adds `w` of rock at texel `i` to `row`, as its forms by the rule.
fn add_rock(bk: &Blk, cols: &Cols, i: usize, rule: &RockRule, w: f64, row: &mut [f64]) -> Result<()> {
    let mats = if bk.b.roofed.get(i) == Some(&true) { &rule.bare } else { &rule.open };
    for (f, &m) in mats.iter().enumerate() {
        let v = bk.b.rock[i].w[f];
        if v > 0.0 {
            row[cols.of(m)?] += w * v;
        }
    }
    Ok(())
}

/// Nothing grows under a roof of rock: every material that grows something or shows grass gives its weight to the rock there (the rule's; the pad's where the patch has no rule), whatever put it
/// there, the ground's own look or paint. The others stay: sand runs on under an arch.
fn clear_under_roofs(bk: &Blk, sc: &Scratch, cols: &Cols, single: bool, active: &[usize], mem: &mut [f64]) -> Result<()> {
    let (t, nm) = (bk.t, bk.p.mats.len());
    let tables = t.rock.as_deref().ok_or_else(|| KernelError::BadInput("a sculpt without the table of what grows (rock_tables)".into()))?;
    let grows: Vec<bool> = bk.p.mats.iter().map(|&m| RockTables::is(&tables.grows, m)).collect();
    for i in (0..bk.n).filter(|&i| bk.b.roofed[i]) {
        let row = &mut mem[i * nm..(i + 1) * nm];
        let mut w = 0.0;
        for j in 0..nm {
            if grows[j] {
                w += row[j];
                row[j] = 0.0;
            }
        }
        if w == 0.0 {
            continue;
        }
        let rule = match &t.climate {
            Some(_) => tables.zones.get(if single { active[0] } else { sc.zone[i] as usize }).and_then(|z| z.as_ref()),
            None => tables.base.as_ref(),
        };
        match rule {
            Some(rule) if bk.p.rock && !bk.b.rock.is_empty() => add_rock(bk, cols, i, rule, w, row)?,
            _ => row[cols.of(t.class_mat[PAD])?] += w,
        }
    }
    Ok(())
}

#[inline(always)]
fn nonzero(v: f64) -> bool {
    v != 0.0
}

/// `material_weights(mc, x, z, seed, climate, bank, bed)`: class memberships to weights per `MATS` entry.
#[allow(clippy::too_many_arguments)]
fn weights(bk: &Blk, sc: &mut Scratch, cols: &Cols, active: &[usize], single: bool, has_bank: bool, has_bed: bool, mem: &mut [f64]) -> Result<()> {
    let (t, n) = (bk.t, bk.n);
    let nm = bk.p.mats.len();
    let Scratch { m, bank, bed, w, wz, wb, fcache, shares, zone, .. } = sc;
    w.resize(n, 0.0);
    wz.resize(n, 0.0);
    wb.resize(n, 0.0);
    // S[i][zi] as float64: the shares themselves with one active zone, else the one-hot pick
    let pickw = |i: usize, zi: usize| -> f64 {
        if single {
            shares[i * bk.nz + zi] as f64
        } else if zone[i] as usize == zi {
            1.0
        } else {
            0.0
        }
    };
    for ci in 0..N_CLASSES {
        let mut any = false;
        for i in 0..n {
            let v = m[i * N_CLASSES + ci];
            w[i] = v;
            any |= nonzero(v) || v.is_nan();
        }
        if !any {
            continue;
        }
        if has_bed && ci == SEA {
            let cl = t.climate.as_ref().unwrap();
            for &zi in active {
                for i in 0..n {
                    wb[i] = (w[i] * bed[i]) * pickw(i, zi);
                }
                if let Some(pal) = &cl.zones[zi].bed {
                    if np_max(&wb[..n]) >= 1e-4 {
                        for i in 0..n {
                            if nonzero(wb[i]) {
                                spread(bk, fcache, nm, cols, i, pal, wb[i], &mut mem[i * nm..(i + 1) * nm])?;
                            }
                        }
                        for i in 0..n {
                            w[i] -= wb[i];
                        }
                    }
                }
            }
        }
        if let Some(cl) = &t.climate {
            if ZONE_CLASSES.contains(&ci) {
                for &zi in active {
                    for i in 0..n {
                        wz[i] = w[i] * pickw(i, zi);
                    }
                    if np_max(&wz[..n]) < 1e-4 {
                        continue;
                    }
                    let zone_t = &cl.zones[zi];
                    if has_bank && BANK_CLASSES.contains(&ci) {
                        if let Some(pal) = &zone_t.bank {
                            for i in 0..n {
                                wb[i] = wz[i] * bank[i];
                            }
                            for i in 0..n {
                                if nonzero(wb[i]) {
                                    spread(bk, fcache, nm, cols, i, pal, wb[i], &mut mem[i * nm..(i + 1) * nm])?;
                                }
                            }
                            for i in 0..n {
                                wz[i] -= wb[i];
                            }
                        }
                    }
                    let pal = &zone_t.variants[ci];
                    let rule = t.rock.as_deref().filter(|_| ci == ROCK).and_then(|r| r.zones.get(zi)).and_then(|z| z.as_ref());
                    for i in 0..n {
                        if nonzero(wz[i]) || wz[i].is_nan() {
                            spread_rock(bk, fcache, nm, cols, i, pal, rule, wz[i], &mut mem[i * nm..(i + 1) * nm])?;
                        }
                    }
                }
                continue;
            }
        }
        if ci == ROCK && bk.p.rock && !bk.b.rock.is_empty() {
            let one = Palette { items: vec![(t.class_mat[ci], 0.0)] };
            let pal = t.class_pal[ci].as_ref().filter(|p| !p.items.is_empty()).unwrap_or(&one);
            let rule = t.rock.as_deref().and_then(|r| r.base.as_ref());
            for i in 0..n {
                if nonzero(w[i]) || w[i].is_nan() {
                    spread_rock(bk, fcache, nm, cols, i, pal, rule, w[i], &mut mem[i * nm..(i + 1) * nm])?;
                }
            }
            continue;
        }
        match &t.class_pal[ci] {
            Some(pal) if !pal.items.is_empty() => {
                let mut s = [0.0f64; MAX_VARIANTS];
                for i in 0..n {
                    if nonzero(w[i]) || w[i].is_nan() {
                        softmax(bk, fcache, nm, cols, i, pal, &mut s)?;
                        let row = &mut mem[i * nm..(i + 1) * nm];
                        for (j, &(mt, _)) in pal.items.iter().enumerate() {
                            row[cols.of(mt)?] += w[i] * s[j];
                        }
                    }
                }
            }
            _ => {
                let col = cols.of(t.class_mat[ci])?;
                for i in 0..n {
                    if nonzero(w[i]) || w[i].is_nan() {
                        mem[i * nm + col] += w[i];
                    }
                }
            }
        }
    }
    Ok(())
}

/// `Paint.apply(w, mc, x, z, h, ny, seed)` over the material weights already in `mem`.
fn paint_apply(bk: &Blk, sc: &mut Scratch, cols: &Cols, pt: &PaintTables, mem: &mut [f64]) -> Result<()> {
    let (b, n) = (bk.b, bk.n);
    let nm = bk.p.mats.len();
    let nl = pt.layers.len();
    let mut shares = [0.0f64; MAX_LAYERS];
    let mut look = vec![0.0f64; nm];
    let mut s = [0.0f64; MAX_VARIANTS];
    for i in 0..n {
        let (x, z) = (b.x[i], b.z[i]);
        let h = b.y[i] - bk.t.sea;
        let row_m = &sc.m[i * N_CLASSES..(i + 1) * N_CLASSES];
        let (free, slope) = PaintTables::free_slope(row_m, b.ny[i]);
        let u = pt.clump_noise(x, z);
        let mut tot = 0.0f64;
        let mut any = false;
        for k in 0..nl {
            let sh = pt.clumped(k, pt.share(k, x, z), h, slope, u) * free;
            shares[k] = sh;
            if sh != 0.0 {
                any = true;
                tot = tot + sh;
            }
        }
        if !any {
            continue;
        }
        let (scale, tmin) = PaintTables::scale(tot);
        let row = &mut mem[i * nm..(i + 1) * nm];
        let k0 = 1.0 - tmin;
        for v in row.iter_mut() {
            *v *= k0;
        }
        for k in 0..nl {
            if shares[k] == 0.0 {
                continue;
            }
            let sk = shares[k] * scale;
            look.iter_mut().for_each(|v| *v = 0.0);
            match &pt.layers[k].look {
                Look::Class(c) => match &bk.t.class_pal[*c] {
                    // (painted rock on a sculpted face is that face's rock)
                    Some(pal) if *c == ROCK && !pal.items.is_empty() => {
                        let rule = bk.t.rock.as_deref().and_then(|r| r.base.as_ref());
                        spread_rock(bk, &mut sc.fcache, nm, cols, i, pal, rule, 1.0, &mut look)?;
                    }
                    Some(pal) if !pal.items.is_empty() => {
                        softmax(bk, &mut sc.fcache, nm, cols, i, pal, &mut s)?;
                        for (j, &(mt, _)) in pal.items.iter().enumerate() {
                            look[cols.of(mt)?] += 1.0 * s[j];
                        }
                    }
                    _ => look[cols.of(bk.t.class_mat[*c])?] += 1.0,
                },
                Look::Ground { items, total } => {
                    for &(mt, wt) in items {
                        let col = bk.p.mats.iter().position(|&v| v == mt).ok_or_else(|| KernelError::Refused(format!("paint ground material {mt} is not in MATS")))?;
                        look[col] = wt / total;
                    }
                }
            }
            for j in 0..nm {
                row[j] += sk * look[j];
            }
        }
    }
    Ok(())
}
