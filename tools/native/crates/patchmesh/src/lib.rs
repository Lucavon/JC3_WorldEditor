//! S3D-ENG: one terrain patch's control mesh of any topology -> the engine's patch arrays (`docs/research/S3_sculpt3d_engine.md` §1, §3).
//!
//! Input: world-space vertices (position, outward normal = displacement direction, material), quads (4 vertices, outward by the right-hand rule:
//! `cross(b - a, c - a)` points out of the rock) and leftover triangles (outward, same rule). Leftover triangles that share an edge with opposite
//! orientation are paired into quads (the shared edge becomes the tile diagonal); a triangle without a partner becomes a quad whose fourth corner repeats
//! its first vertex (its second triangle has zero area in 3-D but not in atlas space, as vanilla's slivers; it gets no collision leaf).
//!
//! Output: what `TerrainPatchDataInside` fills (LT §1.2) plus the textures `TerrainPatchSetup` uploads, and the LOD 9 collision packfile:
//! every quad is its own group and its own atlas tile (3 / 5 / 9 / 17 texels, vanilla's ~2.1 m texel step), displacement 0 (the control mesh is the
//! surface, as vanilla's bores), normals interpolated from the vertex directions, one material per vertex, quads sorted by metric, spheres / W slabs /
//! cull buckets / bounding box as the builder writes them (`jc3_buffers`, `jc3_surface` helpers, so baked and live patches agree).
//!
//! Engine conventions reused: corners in the order 00, 10, 01, 11 with triangles (00, 01, 11), (00, 11, 10) (`jc3_buffers::assemble`); triangle id =
//! `rank << 8 | local`; buckets and collision boxes in patch-local X / Z and world Y; `BoundingBox` in world coordinates.

pub mod capi;
mod projections;
pub use projections::{Projections, RockLook};

use jc3_buffers::collision::build_collision;
use jc3_buffers::quad_metric;
use jc3_core::KernelError;
use jc3_patch::textures::{shaded, LOD9_COLOUR};
use jc3_texel::rock;
// One definition of the quantisers and vector forms: the build's (S3D-R D-2).
pub use jc3_surface::{dequant_xz, dequant_y, quant_xz, quant_y};
use rayon::prelude::*;
use jc3_surface::{atlas_uv, base_dirs, fan_base, fan_map, fan_polygon_lists, fan_tri, FanKind, cross, disp_range, dot3 as dot, norm3 as len, pack, slab, sphere_code, sphere_word, sphere_codes, sub, texel_spacing, Tile};

pub type V3 = [f64; 3];

/// What the texel solve returns per texel: d along the direction, unit normal, residual (m) (`jc3_core::solid::solve`).
pub type SolveOut = (Vec<f64>, Vec<V3>, Vec<f64>);
/// The bake's texel solve over the sculpt volume: the quads' offsets into the texels (nquads + 1), world texel bases + directions -> [`SolveOut`].
/// The volume lives in the kernel DLL, so the caller passes the solve in (the C ABI: `PmIn::solve_fn`, the kernel's `s3d_solve_texels`).
pub type SolveFn<'a> = dyn Fn(&[u64], &[V3], &[V3]) -> Result<SolveOut, KernelError> + 'a;

/// The bake's height-field texels of the ground quads (`mesh_loop`'s `heightsurface::displace` + `heightsurface::normal`) over the kernel's
/// ground sampler (the same sampler the solve uses, its solid included). Points and bases are patch-local, `ox` / `oz` make them world (the
/// writer's own split, so the values are bit-identical). The C ABI: `PmIn::ground_fn`, the kernel's `s3d_ground_texels`.
pub trait GroundTexels {
    /// d per texel; `tile_off` (ntiles + 1) splits `b` / `dv` into tiles: the Newton runs per tile, as the writer's.
    fn displace(&self, tile_off: &[usize], ox: f64, oz: f64, b: &[V3], dv: &[V3]) -> Result<Vec<f64>, KernelError>;
    /// The unit world normal at each point, central differences of eps[i] metres.
    fn normals(&self, ox: f64, oz: f64, p: &[V3], eps: &[f64]) -> Result<Vec<V3>, KernelError>;
    /// LOD 10+: the build's colour (RGBA as the file stores it) at each patch-local point, flags[i] = [1 for a sculpt texel else 0, its normal y, 0]
    /// (the kernel: its preview's LOD 10 colour grid, rock for a steep sculpt texel). None: no colours (the converter keeps its neutral colour).
    fn colours(&self, _ox: f64, _oz: f64, _p: &[V3], _flags: &[V3]) -> Result<Option<Vec<u32>>, KernelError> {
        Ok(None)
    }
    /// What the build knows of the rock at each drawn patch-local point with its unit normal; `tile_off` (ntiles + 1) splits them into the quads' own, whose answers may be kept
    /// from one step of a stroke to the next. None: nothing (the file's rock is carried on).
    fn rock(&self, _tile_off: &[usize], _ox: f64, _oz: f64, _p: &[V3], _n: &[V3]) -> Result<Option<Vec<RockRow>>, KernelError> {
        Ok(None)
    }
}

/// A texel under a roof of the sculpt, and what the rock rule says of it.
pub type RockRow = rock::Row;

/// Vanilla's texel step target (m) and the minimum that renders (terrain.md "Finer quads under roads").
pub const TEXEL_STEP: f64 = 2.2;
pub const MIN_TEXEL_SPACING: f64 = 1.33;
pub const MAX_QUADS_LOD9: usize = 8192;
pub const LIMIT_ATLAS_H: usize = 496;
pub const LIMIT_TEXELS: usize = 442_368;
pub const LIMIT_BUCKETS: usize = 955;
pub const ATLAS_W: usize = 512;
/// The builder's collision leaf margin (`kern::patch`, `build_collision(.., 1.0, ..)`).
pub const LEAF_MARGIN: f64 = 1.0;
/// Normal texture alpha of a new texel (vanilla open sky ~119; T7).
pub const NORMAL_ALPHA: u8 = 120;

/// `MeshIn::bare`.
pub const ROOFED: u8 = 1;
pub const STEEP: u8 = 2;

/// One quad's triangles: their render slabs, their boxes with the collision ids, and its height span.
struct Faces {
    prims: Vec<[f32; 4]>,
    boxes: Vec<(([f64; 3], [f64; 3]), u32)>,
    y: (f64, f64),
}

/// An atlas texture that the quads' threads fill at once: each writes the texels of its own tile, and `pack`'s tiles share none.
struct Texels<'a, T>(*mut T, usize, std::marker::PhantomData<&'a mut [T]>);

unsafe impl<T: Send> Sync for Texels<'_, T> {}

impl<'a, T: Copy> Texels<'a, T> {
    fn of(v: &'a mut [T]) -> Texels<'a, T> {
        Texels(v.as_mut_ptr(), v.len(), std::marker::PhantomData)
    }
    fn set(&self, at: usize, v: T) {
        assert!(at < self.1);
        // in bounds, and no other thread touches this texel (the tiles are apart)
        unsafe { *self.0.add(at) = v }
    }
}

pub struct MeshIn<'a> {
    pub lod: u8,
    pub px: i32,
    pub pz: i32,
    /// Patch world origin (min X, min Z).
    pub ox: f64,
    pub oz: f64,
    /// The patch's engine bounding box in X / Z (world: x0, z0, x1, z1), kept as it is.
    pub bbox_xz: [f64; 4],
    /// nverts * 3, world.
    pub pos: &'a [f32],
    /// nverts * 3 or empty (then area-weighted face normals).
    pub nrm: &'a [f32],
    /// nverts or empty (then `default_mat`).
    pub mat: &'a [u32],
    pub default_mat: u32,
    /// nquads * 4.
    pub quads: &'a [u32],
    /// ntris * 3.
    pub tris: &'a [u32],
    /// LOD 9: the collision packfile template (`terrain_physics.PACK_TEMPLATE`). None: no collision.
    pub template: Option<&'a [u8]>,
    pub margin: f64,
    /// Seam skirts (live swap next to a patch that shows its FILE): bit 1 = the X min side, 2 = X max, 4 = Z min, 8 = Z max. Each
    /// boundary edge on such a side whose face looks up (normal y > 0.3) gets a two-sided vertical strip from `skirt_lip` above the rim
    /// to `skirt_depth` below it: render only (no collision), so a hairline gap to the neighbour's own edge shows ground, not sky. 0 = none.
    pub skirt_sides: u32,
    pub skirt_depth: f64,
    pub skirt_lip: f64,
    /// Per input quad (`quads` / 4), or empty: the tile edge in texels (3 / 5 / 9 / 17) the bake gives it (the mesher's `ControlQuad::tile`).
    /// Given tiles keep the bake's texel grid, so a solved texel lands where the built patch's does; other quads take the texel step ladder.
    pub quad_tiles: &'a [u8],
    /// Per input quad, or empty: 1 = a sculpt quad (on the solid's zero set): its texels go through `solve`, as the writer's do.
    pub quad_solid: &'a [u8],
    /// The texel solve (see [`SolveFn`]). None: every texel has displacement 0 (the control mesh is the surface).
    pub solve: Option<&'a SolveFn<'a>>,
    /// The ground quads' texels (see [`GroundTexels`]): with `quad_tiles` and `quad_solid` given, every quad that is not a sculpt quad gets the
    /// writer's height-field displacement and normals (an adaptive control mesh lies up to metres off the ground between its vertices; the
    /// bake's texels bring the surface back onto it). None: displacement 0 there.
    pub ground: Option<&'a dyn GroundTexels>,
    /// The file's material texels (per `MaterialDuplex` texel world x, z and world y, normal y, 2 x n each, and its word, n), or empty: each material
    /// texel of a quad takes the whole word (A / B and weights) of the file texel most like it (`jc3_core::matwords`: near it, at its height, as steep;
    /// a cliff only a cliff's), so a re-meshed patch keeps the ground's look. Empty: the nearest corner's material (`mat`), one per 2 x 2 block of a
    /// tile: squares the size of half a quad.
    pub old_xz: &'a [f64],
    pub old_yn: &'a [f64],
    pub old_word: &'a [u32],
    /// Per vertex, or empty: its `mat` is the rock the caller wants there, `ROOFED` = under a ceiling (texels mostly under it take `mat`), `STEEP` = on a
    /// steep face (a steep texel takes `mat` where the file has no steep ground around).
    pub bare: &'a [u8],
    /// The build's material projections: the texels' words are trimmed to at most 4 materials per texel cell, as the build trims its patches (the engine
    /// draws no more and shows the rest as hard-edged squares). None: the words stay as they are.
    pub projections: Option<&'a Projections>,
}

#[derive(Clone, Debug, Default)]
pub struct Stats {
    pub quads_in: u32,
    /// LOD 10+: colour texels coloured from the kernel's LOD 10 colour grid (0: the neutral colour).
    pub colour_texels: u32,
    /// LOD 10+: ground quads drawn as the writer's fans (T vertices on their edges).
    pub fans: u32,
    pub tris_in: u32,
    pub paired: u32,
    pub singles: u32,
    /// Quads whose texel step is below 1.33 m (risk of black near-range tiles).
    pub fine: u32,
    pub code_max: u32,
    pub collision_tris: u32,
    pub min_edge: f64,
    /// The texel step target the atlas fitted with (`STEP_LADDER`).
    pub texel_step: f64,
    /// Seam skirt quads added (both faces), and rim edges that would have had one when they did not fit the quad limit.
    pub skirt_quads: u32,
    pub skirt_dropped: u32,
    /// Sculpt quads solved, their texels (tile + gutter), texels whose residual is over 5 cm / over `jc3_core::solid::APPROX` (the writer's miss),
    /// and the solve's time (ms).
    pub solved_quads: u32,
    pub solved_texels: u32,
    pub solve_far: u32,
    pub solve_miss: u32,
    pub solve_ms: f64,
    /// Ground quads given the writer's height-field texels, their texels, and the time (ms) of the two ground calls.
    pub ground_quads: u32,
    pub ground_texels: u32,
    pub ground_ms: f64,
}

/// Everything the DLL needs for one `STerrainStreamPatchDataInternal`, plus the packfile. Array element layouts are the engine's (little endian).
#[derive(Clone, Debug, Default)]
pub struct PatchArrays {
    pub lod: u8,
    pub index_size: u8,
    /// u16 or u32 (index_size) per index, raw bytes.
    pub indices: Vec<u8>,
    pub nindices: u32,
    /// 8 B per record: u32 position index, u16 u, u16 v.
    pub vertices: Vec<u8>,
    /// 12 B per position: u16 x, y, z, 0, s8 dx, dy, dz, 0.
    pub positions: Vec<u8>,
    /// 24 B per quad (`STerrainPatchQuadInfo`), rank order.
    pub quad_infos: Vec<u8>,
    pub triangle_indices: Vec<u32>,
    pub group_tri_indices: Vec<u8>,
    /// 16 B per triangle: MinW, MaxW, DetailMinW, DetailMaxW (f32).
    pub prims: Vec<[f32; 4]>,
    /// 18 B per bucket (`SCullBucket`, occludee 0xFFFF).
    pub buckets: Vec<u8>,
    pub quad_buffer: Vec<u16>,
    /// World: min X, min Y, min Z, max X, max Y, max Z.
    pub bbox: [f32; 6],
    pub aw: u32,
    pub ah: u32,
    pub tmap: Vec<u8>,
    pub disp: Vec<u16>,
    /// RGBA8 per texel.
    pub normal: Vec<u32>,
    pub mw: u32,
    pub mh: u32,
    pub material: Vec<u32>,
    pub color: Vec<u32>,
    pub baked: Vec<u16>,
    pub iw: u32,
    pub ih: u32,
    pub indirection: Vec<f32>,
    /// 16 x 32: slice 0 all 0, slice 1 all 255.
    pub ssdf: Vec<u8>,
    /// LOD 9: the uncompressed Havok packfile; empty without a template.
    pub collision: Vec<u8>,
    pub stats: Stats,
    pub nquads: u32,
    pub ntris: u32,
    pub npositions: u32,
    pub nrecords: u32,
    /// Per quad in rank order: its first vertex record (4 corners, then a fan's T vertices and centre).
    pub rec_start: Vec<u32>,
    /// LOD 10+ coloured from the build's LOD 10 colour grid: colour-shaded, no material (as the bake's LOD 10: MaterialDuplex 0 x 0).
    pub colour_only: bool,
}

fn refuse(m: impl Into<String>) -> KernelError {
    KernelError::Refused(format!("patchmesh: {}", m.into()))
}
fn bad(m: impl Into<String>) -> KernelError {
    KernelError::BadInput(format!("patchmesh: {}", m.into()))
}

fn unit(a: V3) -> Option<V3> {
    let l = len(a);
    if l > 1e-12 && l.is_finite() {
        Some([a[0] / l, a[1] / l, a[2] / l])
    } else {
        None
    }
}

fn quant_dir(d: f64) -> i8 {
    (d * 127.0).round().clamp(-127.0, 127.0) as i8
}

/// The tile edge for a quad whose longest edge is `l` (m): the smallest of 3 / 5 / 9 / 17 with a texel step <= `TEXEL_STEP`.
pub fn tile_for(l: f64) -> u8 {
    tile_for_step(l, TEXEL_STEP)
}

/// Texel step targets tried in turn until the atlas fits the vanilla limits (vanilla 17-texel tiles reach 2.84 m at p90; coarser texels
/// only blur the near detail of a surface whose displacement is 0 anyway).
pub const STEP_LADDER: [f64; 6] = [TEXEL_STEP, 2.9, 4.0, 6.0, 10.0, 1e9];

/// A long thin quad (a wall strip) would get texels finer than 1.33 m across its short edge, which renders black at 64-128 m: the largest
/// tile at most `t` whose spacing along the shortest edge stays >= `MIN_TEXEL_SPACING` (3 when even that is too fine).
pub fn cap_for_short_edge(t: u8, emin: f64) -> u8 {
    let mut t = t;
    while t > 3 && emin / (t as f64 - 1.0) < MIN_TEXEL_SPACING {
        t = (t - 1) / 2 + 1;
    }
    t
}

pub fn tile_for_step(l: f64, step: f64) -> u8 {
    for t in [3u8, 5, 9, 17] {
        if l / (t as f64 - 1.0) <= step {
            return t;
        }
    }
    17
}

/// Engine corner order [00, 10, 01, 11] of an outward quad (a, b, c, d): 00 = a, 01 = b, 11 = c, 10 = d, so (00, 01, 11) = (a, b, c), (00, 11, 10) = (a, c, d).
pub fn engine_corners(q: [u32; 4]) -> [u32; 4] {
    [q[0], q[3], q[1], q[2]]
}

/// Seam skirts: per boundary edge on a flagged side (both ends on that side's quantised line) whose face looks up, two quads (both
/// faces) from rim + lip down to rim - depth. Returns (quads in engine order, the rim edges found, new vertices (raw, dequantised,
/// source rim vertex)). The new vertices are numbered from `raw.len()`.
#[allow(clippy::type_complexity)]
pub fn seam_skirts(lod: u8, quads: &[[u32; 4]], single: &[bool], raw: &[[u16; 3]], p: &[V3], sides: u32, depth: f64, lip: f64)
    -> Result<(Vec<[u32; 4]>, u32, Vec<([u16; 3], V3, usize)>), KernelError> {
    use std::collections::{BTreeMap, HashMap};
    let size = 512.0 * f64::from(1u32 << (lod - 9));
    let (Some(lo), Some(hi)) = (quant_xz(lod as u32, 0.0), quant_xz(lod as u32, size)) else { return Ok((Vec::new(), 0, Vec::new())) };
    let bits = |i: usize| -> u32 {
        let r = raw[i];
        (r[0] == lo) as u32 | ((r[0] == hi) as u32) << 1 | ((r[2] == lo) as u32) << 2 | ((r[2] == hi) as u32) << 3
    };
    // undirected edge -> (uses, the using face's normal y)
    let mut edges: BTreeMap<(u32, u32), (u32, f64)> = BTreeMap::new();
    for (k, q) in quads.iter().enumerate() {
        let lp: Vec<u32> = if single[k] { vec![q[0], q[2], q[3]] } else { vec![q[0], q[2], q[3], q[1]] };
        let nrm = unit(cross(sub(p[q[2] as usize], p[q[0] as usize]), sub(p[q[3] as usize], p[q[0] as usize])))
            .or_else(|| unit(cross(sub(p[q[3] as usize], p[q[0] as usize]), sub(p[q[1] as usize], p[q[0] as usize]))))
            .unwrap_or([0.0, 0.0, 0.0]);
        for e in 0..lp.len() {
            let (a, b) = (lp[e], lp[(e + 1) % lp.len()]);
            if a == b {
                continue;
            }
            let ent = edges.entry((a.min(b), a.max(b))).or_insert((0, nrm[1]));
            ent.0 += 1;
        }
    }
    let base = raw.len();
    let mut newv: Vec<([u16; 3], V3, usize)> = Vec::new();
    let mut made: HashMap<(usize, bool), u32> = HashMap::new();
    let mut vert = |i: usize, top: bool, newv: &mut Vec<([u16; 3], V3, usize)>| -> Result<u32, KernelError> {
        if let Some(&v) = made.get(&(i, top)) {
            return Ok(v);
        }
        let y = p[i][1] + if top { lip } else { -depth };
        let ry = quant_y(y).ok_or_else(|| refuse(format!("seam skirt below the quantisation box at vertex {i}")))?;
        let v = (base + newv.len()) as u32;
        newv.push(([raw[i][0], ry, raw[i][2]], [p[i][0], dequant_y(ry), p[i][2]], i));
        made.insert((i, top), v);
        Ok(v)
    };
    let mut out = Vec::new();
    let mut found = 0u32;
    for (&(a, b), &(uses, ny)) in &edges {
        let common = bits(a as usize) & bits(b as usize) & sides;
        if uses != 1 || common == 0 || ny <= 0.3 {
            continue;
        }
        found += 1;
        let side: V3 = match common.trailing_zeros() {
            0 => [-1.0, 0.0, 0.0],
            1 => [1.0, 0.0, 0.0],
            2 => [0.0, 0.0, -1.0],
            _ => [0.0, 0.0, 1.0],
        };
        let (at, bt, bb, ab) = (vert(a as usize, true, &mut newv)?, vert(b as usize, true, &mut newv)?, vert(b as usize, false, &mut newv)?, vert(a as usize, false, &mut newv)?);
        let pos = |v: u32| if (v as usize) < base { p[v as usize] } else { newv[v as usize - base].1 };
        let mut poly = [at, bt, bb, ab];
        if dot(cross(sub(pos(bt), pos(at)), sub(pos(bb), pos(at))), side) < 0.0 {
            poly = [at, ab, bb, bt];
        }
        out.push(engine_corners(poly));
        out.push(engine_corners([poly[0], poly[3], poly[2], poly[1]]));
    }
    Ok((out, found, newv))
}

/// Pairs triangles sharing an edge with opposite orientation into quads; returns (quads in engine order, singles flag per quad).
/// Greedy by planarity (dot of the two face normals), ties by index: deterministic.
pub fn pair_triangles(tris: &[[u32; 3]], p: &[V3]) -> (Vec<[u32; 4]>, Vec<bool>) {
    use std::collections::HashMap;
    let fnorm = |t: &[u32; 3]| unit(cross(sub(p[t[1] as usize], p[t[0] as usize]), sub(p[t[2] as usize], p[t[0] as usize])));
    let normals: Vec<Option<V3>> = tris.iter().map(fnorm).collect();
    // directed edge (a, b) -> triangle, local edge index
    let mut dir: HashMap<(u32, u32), (usize, usize)> = HashMap::with_capacity(tris.len() * 3);
    for (i, t) in tris.iter().enumerate() {
        for e in 0..3 {
            dir.insert((t[e], t[(e + 1) % 3]), (i, e));
        }
    }
    let mut cands: Vec<(f64, usize, usize, usize, usize)> = Vec::new();
    for (i, t) in tris.iter().enumerate() {
        for e in 0..3 {
            let (a, b) = (t[e], t[(e + 1) % 3]);
            if let Some(&(j, f)) = dir.get(&(b, a)) {
                if j > i {
                    let score = match (normals[i], normals[j]) {
                        (Some(n1), Some(n2)) => dot(n1, n2),
                        _ => -2.0,
                    };
                    cands.push((score, i, e, j, f));
                }
            }
        }
    }
    cands.sort_by(|x, y| y.0.partial_cmp(&x.0).unwrap_or(std::cmp::Ordering::Equal).then(x.1.cmp(&y.1)).then(x.3.cmp(&y.3)));
    let mut used = vec![false; tris.len()];
    let mut quads = Vec::new();
    let mut single = Vec::new();
    for &(score, i, e, j, f) in &cands {
        if used[i] || used[j] || score < -0.5 {
            continue;
        }
        used[i] = true;
        used[j] = true;
        // T1 = (p, q, r) with the shared edge p -> q, T2 = (q, p, s): quad (p, s, q, r), engine [p, r, s, q]
        let t1 = tris[i];
        let (pp, qq, rr) = (t1[e], t1[(e + 1) % 3], t1[(e + 2) % 3]);
        let t2 = tris[j];
        let ss = t2[(f + 2) % 3];
        quads.push(engine_corners([pp, ss, qq, rr]));
        single.push(false);
    }
    for (i, t) in tris.iter().enumerate() {
        if !used[i] {
            // (p, q, r) -> quad (p, q, r, p): engine [p, p, q, r]
            quads.push([t[0], t[0], t[1], t[2]]);
            single.push(true);
        }
    }
    (quads, single)
}

/// A sculpt quad's solved texels (tile + gutter, row-major `[t][s]`): the raw displacement, the solved normal and the displaced point (patch-local).
struct Solved {
    draw: Vec<u16>,
    n: Vec<V3>,
    pp: Vec<V3>,
    tile: Tile,
}

impl Solved {
    /// The tile's own texels (the gutter row and column left out), as the writer's `tile_pts`.
    fn tile_pts(&self) -> impl Iterator<Item = usize> + Clone + '_ {
        let (tl, pl) = (self.tile.tl, self.tile.pl);
        (0..tl).flat_map(move |t| (0..tl).map(move |s| t * pl + s))
    }
}

/// A tile point (u, v in 0..1 from corner 00) on the triangle the engine draws it with: (triangle map id, weights on corners 00, 10, 01, 11).
/// u >= v: (00, 11, 10), id 1; else (00, 01, 11), id 0.
fn tile_weights(u: f64, v: f64) -> (u8, [f64; 4]) {
    if u >= v {
        (1, [1.0 - u, u - v, 0.0, v])
    } else {
        (0, [1.0 - v, 0.0, v - u, u])
    }
}

/// `np.clip(v, 0, 65535)` then the u16 (NaN -> 0).
fn clip_u16(v: f64) -> u16 {
    if v.is_nan() {
        0
    } else {
        v.clamp(0.0, 65535.0) as u16
    }
}

pub fn convert(m: &MeshIn<'_>) -> Result<PatchArrays, KernelError> {
    let lod = m.lod;
    if !(9..=12).contains(&lod) {
        return Err(bad(format!("lod {lod}")));
    }
    if m.pos.len() % 3 != 0 || m.quads.len() % 4 != 0 || m.tris.len() % 3 != 0 {
        return Err(bad("array lengths"));
    }
    let nv = m.pos.len() / 3;
    if nv == 0 {
        return Err(bad("no vertices"));
    }
    if !m.nrm.is_empty() && m.nrm.len() != nv * 3 {
        return Err(bad("normals length"));
    }
    if !m.mat.is_empty() && m.mat.len() != nv {
        return Err(bad("material length"));
    }
    if (!m.bare.is_empty() && m.bare.len() != nv) || m.old_xz.len() != 2 * m.old_word.len() || m.old_yn.len() != m.old_xz.len() {
        return Err(bad("bare / old material texel length"));
    }
    if m.quads.iter().chain(m.tris.iter()).any(|&i| i as usize >= nv) {
        return Err(bad("an index is out of range"));
    }
    if m.pos.iter().chain(m.nrm.iter()).any(|v| !v.is_finite()) {
        return Err(bad("a position or normal is not finite"));
    }
    let nq_in = m.quads.len() / 4;
    if (!m.quad_tiles.is_empty() && m.quad_tiles.len() != nq_in) || (!m.quad_solid.is_empty() && m.quad_solid.len() != nq_in) {
        return Err(bad("quad_tiles / quad_solid length"));
    }
    if m.quad_tiles.iter().any(|&t| sphere_codes(t).is_none()) {
        return Err(bad("a given tile is not 3 / 5 / 9 / 17"));
    }
    let mut st = Stats { quads_in: (m.quads.len() / 4) as u32, tris_in: (m.tris.len() / 3) as u32, min_edge: f64::INFINITY, ..Default::default() };

    // --- vertices: quantise; every derived number uses the dequantised position (what the engine sees)
    let mut raw = vec![[0u16; 3]; nv];
    let mut p = vec![[0.0f64; 3]; nv];
    for i in 0..nv {
        let (x, y, z) = (m.pos[3 * i] as f64 - m.ox, m.pos[3 * i + 1] as f64, m.pos[3 * i + 2] as f64 - m.oz);
        let (Some(rx), Some(ry), Some(rz)) = (quant_xz(lod as u32, x), quant_y(y), quant_xz(lod as u32, z)) else {
            return Err(refuse(format!("vertex {i} at ({:.1}, {:.1}, {:.1}) is outside the patch's quantisation box", m.pos[3 * i], y, m.pos[3 * i + 2])));
        };
        raw[i] = [rx, ry, rz];
        p[i] = [dequant_xz(lod as u32, rx), dequant_y(ry), dequant_xz(lod as u32, rz)];
    }

    // --- quads in engine order
    let mut quads: Vec<[u32; 4]> = m.quads.chunks_exact(4).map(|q| engine_corners([q[0], q[1], q[2], q[3]])).collect();
    let mut single = vec![false; quads.len()];
    let tris: Vec<[u32; 3]> = m.tris.chunks_exact(3).map(|t| [t[0], t[1], t[2]]).collect();
    let (pq, ps) = pair_triangles(&tris, &p);
    st.paired = ps.iter().filter(|&&s| !s).count() as u32;
    st.singles = ps.iter().filter(|&&s| s).count() as u32;
    quads.extend(pq);
    single.extend(ps);
    // --- seam skirts on the sides that meet a file patch (render only)
    let mut src: Vec<usize> = (0..nv).collect();
    let mut skirt = vec![false; quads.len()];
    if m.skirt_sides != 0 && m.skirt_depth > 0.0 {
        let (sq, sk, sv) = seam_skirts(lod, &quads, &single, &raw, &p, m.skirt_sides, m.skirt_depth, m.skirt_lip.max(0.0))?;
        if lod != 9 || quads.len() + sq.len() <= MAX_QUADS_LOD9 {
            st.skirt_quads = sq.len() as u32;
            for (r, pp, s0) in sv {
                raw.push(r);
                p.push(pp);
                src.push(s0);
            }
            skirt.extend(std::iter::repeat(true).take(sq.len()));
            single.extend(std::iter::repeat(false).take(sq.len()));
            quads.extend(sq);
        } else {
            st.skirt_dropped = sk;
        }
    }
    let nv = raw.len();
    let nq = quads.len();
    if nq == 0 {
        return Err(bad("no faces"));
    }
    if lod == 9 && nq > MAX_QUADS_LOD9 {
        return Err(refuse(format!("{nq} quads exceed the {MAX_QUADS_LOD9} of a LOD 9 patch (decimate the mesh)")));
    }

    // --- directions: given normals, else area-weighted face normals
    let mut dirs = vec![[0.0f64; 3]; nv];
    if m.nrm.is_empty() {
        for (k, q) in quads.iter().enumerate() {
            let c = q.map(|i| p[i as usize]);
            let tri = if single[k] { vec![[0usize, 2, 3]] } else { vec![[0usize, 2, 3], [0, 3, 1]] };
            for t in tri {
                let n = cross(sub(c[t[1]], c[t[0]]), sub(c[t[2]], c[t[0]]));
                for &v in &t {
                    let d = &mut dirs[q[v] as usize];
                    d[0] += n[0];
                    d[1] += n[1];
                    d[2] += n[2];
                }
            }
        }
    } else {
        for i in 0..nv {
            let j = src[i];
            dirs[i] = [m.nrm[3 * j] as f64, m.nrm[3 * j + 1] as f64, m.nrm[3 * j + 2] as f64];
        }
    }
    for i in 0..nv {
        if src[i] != i {
            dirs[i] = dirs[src[i]];
        }
    }
    let mut draw = vec![[0i8; 3]; nv];
    let mut dq = vec![[0.0f64; 3]; nv];
    for i in 0..nv {
        // a direction that is already the engine's s8 over 127 (the mesher's `ControlVertex::dir`, `vert_dir`) is kept as it is, so the texel
        // directions are the writer's; any other is normalised and quantised
        let exact = dirs[i].iter().all(|&c| (c * 127.0 - (c * 127.0).round()).abs() < 1e-4 && c.abs() <= 1.0);
        if exact && dirs[i].iter().any(|&c| c != 0.0) {
            draw[i] = dirs[i].map(|c| (c * 127.0).round() as i8);
            dq[i] = [draw[i][0] as f64 / 127.0, draw[i][1] as f64 / 127.0, draw[i][2] as f64 / 127.0];
            continue;
        }
        let u = unit(dirs[i]).unwrap_or([0.0, 1.0, 0.0]);
        draw[i] = [quant_dir(u[0]), quant_dir(u[1]), quant_dir(u[2])];
        dq[i] = [draw[i][0] as f64 / 127.0, draw[i][1] as f64 / 127.0, draw[i][2] as f64 / 127.0];
    }

    // --- per quad: metric, tile, sphere, qbox
    let unit_s = 4i64 << (lod - 9);
    let _ = unit_s;
    let mut metric = vec![0.0f64; nq];
    let mut emins = vec![0.0f64; nq];
    let mut spheres = vec![(0i64, [0i64; 3]); nq];
    let mut qbox = vec![[0i64; 6]; nq];
    for k in 0..nq {
        let c = quads[k].map(|i| p[i as usize]);
        let mt = quad_metric(c[0], c[1], c[2], c[3]);
        if !mt.is_finite() {
            return Err(bad(format!("quad {k}: metric not finite")));
        }
        metric[k] = mt;
        // shortest real edge (texel spacing along it)
        let edges: &[(usize, usize)] = if single[k] { &[(0, 2), (2, 3), (3, 0)] } else { &[(0, 1), (0, 2), (1, 3), (2, 3)] };
        emins[k] = edges.iter().map(|&(a, b)| len(sub(c[a], c[b]))).fold(f64::INFINITY, f64::min);
        st.min_edge = st.min_edge.min(emins[k]);
        let (need, cc, lo, hi) = sphere_code(c.iter().copied(), lod as u32);
        spheres[k] = (need, cc);
        qbox[k] = [lo[0].floor() as i64, lo[1].floor() as i64, lo[2].floor() as i64, hi[0].ceil() as i64, hi[1].ceil() as i64, hi[2].ceil() as i64];
    }
    // tiles: vanilla's texel step if the atlas fits, else coarser steps (smaller tiles) until it does
    let mut tile = vec![3u8; nq];
    let mut packed: Option<(Vec<(usize, usize)>, usize)> = None;
    for &step in STEP_LADDER.iter() {
        for k in 0..nq {
            tile[k] = if k < m.quad_tiles.len() { m.quad_tiles[k] } else { cap_for_short_edge(tile_for_step(metric[k].sqrt(), step), emins[k]) };
        }
        let rects: Vec<(usize, usize)> = (0..nq).map(|k| (tile[k] as usize + 1, tile[k] as usize + 1)).collect();
        let (place, ah) = pack(&rects);
        let ah = ah.max(8);
        if lod != 9 || (ah <= LIMIT_ATLAS_H && ATLAS_W * ah <= LIMIT_TEXELS) {
            st.texel_step = step;
            packed = Some((place, ah));
            break;
        }
    }
    let Some((place, ah)) = packed else {
        return Err(refuse(format!("{nq} quads do not fit the vanilla atlas (512 x {LIMIT_ATLAS_H}) even on 3-texel tiles; use fewer quads")));
    };
    // --- fans (LOD 10+: no triangle map there; LOD 9 stays two triangles a quad): a ground quad with T vertices on its edges is the writer's fan
    // (`fan_polygon_lists` on the same raw mesh; the centre between corners 00 and 11, as `jc3_surface::plan_mesh`), else every T-junction cracks
    // where the engine draws the quad untessellated
    let fan_cm: Option<jc3_core::ControlMesh> = (lod >= 10 && !m.quad_tiles.is_empty()).then(|| jc3_core::ControlMesh {
        lod,
        px: m.px,
        pz: m.pz,
        size: f64::from(512u32 << (lod - 9)),
        ox: m.ox,
        oz: m.oz,
        verts: (0..nv).map(|i| jc3_core::ControlVertex { xr: raw[i][0] as i32, yr: raw[i][1] as i32, zr: raw[i][2] as i32, dir: draw[i] }).collect(),
        quads: (0..nq).map(|k| jc3_core::ControlQuad { v: quads[k], tile: tile[k], cells: Vec::new(), leaf: (0, 0, 0), param: [[0.0; 2]; 4] }).collect(),
        groups: Vec::new(),
        fold: Vec::new(),
        // off the ground for the fan finder: the sculpt quads (the writer's off_ground), paired triangles and skirts
        solid: (0..nq).map(|k| (k < m.quad_solid.len() && m.quad_solid[k] != 0) || single[k] || skirt[k]).collect(),
    });
    let polys: Vec<Vec<jc3_surface::FanVertex>> = fan_cm.as_ref().map(fan_polygon_lists).unwrap_or_else(|| vec![Vec::new(); nq]);
    let ext: Vec<Option<jc3_core::ControlVertex>> = (0..nq)
        .map(|k| {
            let cm = fan_cm.as_ref()?;
            if polys[k].is_empty() {
                return None;
            }
            Some(jc3_surface::fan_centre(cm, &quads[k]))
        })
        .collect();
    st.fans = ext.iter().filter(|e| e.is_some()).count() as u32;
    // --- sculpt quads: texels solved onto the solid as the writer does (`mesh_loop`: `base_dirs` + `jc3_core::solid::solve`, the same draw
    // quantisation); their spheres, boxes and slabs then come from the solved texels
    let drange = disp_range(lod as u32);
    let mut solved: Vec<Option<Solved>> = (0..nq).map(|_| None).collect();
    if let Some(solve) = m.solve {
        let ks: Vec<usize> = (0..nq_in.min(m.quad_solid.len())).filter(|&k| m.quad_solid[k] != 0 && !single[k]).collect();
        let (mut wb, mut wd, mut bb, mut dd) = (Vec::new(), Vec::new(), Vec::new(), Vec::new());
        let mut parts = Vec::with_capacity(ks.len());
        let mut off = vec![0u64];
        for &k in &ks {
            let tl = Tile::new(tile[k] as usize);
            let cs = quads[k].map(|i| p[i as usize]);
            let ds = quads[k].map(|i| dq[i as usize]);
            base_dirs(&tl, &cs, &ds, &mut bb, &mut dd);
            off.push(off[off.len() - 1] + bb.len() as u64);
            wb.extend(bb.iter().map(|b| [b[0] + m.ox, b[1], b[2] + m.oz]));
            wd.extend_from_slice(&dd);
            parts.push((k, tl, bb.clone(), dd.clone()));
        }
        let t = std::time::Instant::now();
        let (d, nn, rs) = if wb.is_empty() { (Vec::new(), Vec::new(), Vec::new()) } else { solve(&off, &wb, &wd)? };
        st.solve_ms = t.elapsed().as_secs_f64() * 1e3;
        if d.len() != wb.len() || nn.len() != wb.len() || rs.len() != wb.len() {
            return Err(bad(format!("solve returned {} / {} / {} values for {} texels", d.len(), nn.len(), rs.len(), wb.len())));
        }
        // their shared edges, as the writer's (`jc3_surface::conform_sculpt_edges`: no slit between tiles of different size, the same texels on a patch border)
        let (mut d, mut nn, mut rs) = (d, nn, rs);
        {
            let mut sqs = Vec::with_capacity(parts.len());
            let (mut dr, mut nr, mut rr) = (&mut d[..], &mut nn[..], &mut rs[..]);
            for (k, tl, bb, dd) in &parts {
                let c = tl.pl * tl.pl;
                let (d1, d2) = std::mem::take(&mut dr).split_at_mut(c);
                let (n1, n2) = std::mem::take(&mut nr).split_at_mut(c);
                let (r1, r2) = std::mem::take(&mut rr).split_at_mut(c);
                (dr, nr, rr) = (d2, n2, r2);
                sqs.push(jc3_surface::SolvedQuad { cs: quads[*k].map(|i| p[i as usize]), tile: tl.tl, b: bb, dv: dd, d: d1, n: n1, r: r1 });
            }
            jc3_surface::conform_sculpt_edges(512.0 * f64::from(1u32 << (lod - 9)), &mut sqs);
        }
        let mut at = 0usize;
        for (k, tl, bb, dd) in parts {
            let c = tl.pl * tl.pl;
            let mut s = Solved { draw: Vec::with_capacity(c), n: nn[at..at + c].to_vec(), pp: Vec::with_capacity(c), tile: tl };
            for idx in 0..c {
                let raw = clip_u16(((d[at + idx] / drange + 1.0) * 65535.0 / 2.0).round_ties_even());
                let df = (raw as f64 * 2.0 / 65535.0 - 1.0) * drange;
                s.draw.push(raw);
                s.pp.push([bb[idx][0] + dd[idx][0] * df, bb[idx][1] + dd[idx][1] * df, bb[idx][2] + dd[idx][2] * df]);
                let r = rs[at + idx];
                st.solve_far += (r > 0.05) as u32;
                st.solve_miss += (r > jc3_core::solid::APPROX) as u32;
            }
            st.solved_texels += c as u32;
            st.solved_quads += 1;
            // the writer's sphere / box: over the tile's texels (not the gutter)
            let (need, cc, lo, hi) = sphere_code(s.tile_pts().map(|i| s.pp[i]), lod as u32);
            spheres[k] = (need, cc);
            qbox[k] = [lo[0].floor() as i64, lo[1].floor() as i64, lo[2].floor() as i64, hi[0].ceil() as i64, hi[1].ceil() as i64, hi[2].ceil() as i64];
            solved[k] = Some(s);
            at += c;
        }
    }
    // --- ground quads of a bake's mesh: the writer's height-field texels (`heightsurface::displace` per tile, the same draw quantisation,
    // `heightsurface::normal` at the drawn point with eps = half the texel spacing); then spheres, boxes and slabs as for the sculpt quads
    if let Some(gt) = m.ground.filter(|_| !m.quad_tiles.is_empty() && !m.quad_solid.is_empty()) {
        let ks: Vec<usize> = (0..nq_in).filter(|&k| m.quad_solid[k] == 0 && !single[k] && solved[k].is_none()).collect();
        let (mut ab, mut ad, mut bb, mut dd, mut off) = (Vec::new(), Vec::new(), Vec::new(), Vec::new(), vec![0usize]);
        let mut parts = Vec::with_capacity(ks.len());
        for &k in &ks {
            let tl = Tile::new(tile[k] as usize);
            let cs = quads[k].map(|i| p[i as usize]);
            let ds = quads[k].map(|i| dq[i as usize]);
            match (&fan_cm, &ext[k]) {
                (Some(cm), Some(c)) => {
                    let fmap = fan_map(&polys[k], tl.tl, tl.pl).0;
                    fan_base(cm, &quads[k], &polys[k], c, tl.tl, tl.pl, &fmap, &mut bb, &mut dd);
                }
                _ => base_dirs(&tl, &cs, &ds, &mut bb, &mut dd),
            }
            ab.extend_from_slice(&bb);
            ad.extend_from_slice(&dd);
            off.push(ab.len());
            let eps = 0.5 * texel_spacing(&cs, tl.tl - 1, false);
            parts.push((k, tl, eps));
        }
        let t = std::time::Instant::now();
        let d = if ab.is_empty() { Vec::new() } else { gt.displace(&off, m.ox, m.oz, &ab, &ad)? };
        if d.len() != ab.len() {
            return Err(bad(format!("ground displace returned {} values for {} texels", d.len(), ab.len())));
        }
        let (mut pp, mut eps, mut draw) = (Vec::with_capacity(ab.len()), Vec::with_capacity(ab.len()), Vec::with_capacity(ab.len()));
        for (j, &(_, _, e)) in parts.iter().enumerate() {
            for idx in off[j]..off[j + 1] {
                let raw = clip_u16(((d[idx] / drange + 1.0) * 65535.0 / 2.0).round_ties_even());
                let df = (raw as f64 * 2.0 / 65535.0 - 1.0) * drange;
                draw.push(raw);
                pp.push([ab[idx][0] + ad[idx][0] * df, ab[idx][1] + ad[idx][1] * df, ab[idx][2] + ad[idx][2] * df]);
                eps.push(e);
            }
        }
        let nn = if pp.is_empty() { Vec::new() } else { gt.normals(m.ox, m.oz, &pp, &eps)? };
        if nn.len() != pp.len() {
            return Err(bad(format!("ground normals returned {} values for {} texels", nn.len(), pp.len())));
        }
        st.ground_ms = t.elapsed().as_secs_f64() * 1e3;
        for (j, (k, tl, _)) in parts.into_iter().enumerate() {
            let r = off[j]..off[j + 1];
            let s = Solved { draw: draw[r.clone()].to_vec(), n: nn[r.clone()].to_vec(), pp: pp[r.clone()].to_vec(), tile: tl };
            st.ground_texels += r.len() as u32;
            st.ground_quads += 1;
            let (need, cc, lo, hi) = sphere_code(s.tile_pts().map(|i| s.pp[i]), lod as u32);
            spheres[k] = (need, cc);
            qbox[k] = [lo[0].floor() as i64, lo[1].floor() as i64, lo[2].floor() as i64, hi[0].ceil() as i64, hi[1].ceil() as i64, hi[2].ceil() as i64];
            solved[k] = Some(s);
        }
    }
    let mut sphere = vec![0u32; nq];
    for k in 0..nq {
        let t = tile[k];
        if emins[k] / (t as f64 - 1.0) < MIN_TEXEL_SPACING {
            st.fine += 1;
        }
        let (need, cc) = spheres[k];
        let code = need.max(sphere_codes(t).map(|f| f.0).unwrap_or(0));
        if code > 15 {
            return Err(refuse(format!("quad {k} is too large for its bounding sphere (code {code} > 15; longest edge {:.1} m)", metric[k].sqrt())));
        }
        st.code_max = st.code_max.max(code as u32);
        sphere[k] = sphere_word(cc, code).map_err(|e| refuse(format!("quad {k}: {e:?}")))?;
    }

    // one metric for a LOD 10+ patch with sculpt quads (the bake's kind 3, `jc3_buffers::plan_adaptive_with(.., true)`): drawn displaced or flat as
    // a whole (a big displaced quad beside a small flat one cracks along their edge); after the tiles, which the real metric picks
    if lod >= 10 && m.quad_solid.iter().any(|&s| s != 0) {
        let top = metric.iter().cloned().fold(0.0f64, |a, b| if b > a { b } else { a });
        metric.iter_mut().for_each(|x| *x = top);
    }
    // --- rank: metric descending, stable
    let mut order: Vec<u32> = (0..nq as u32).collect();
    order.sort_by(|&a, &b| metric[b as usize].partial_cmp(&metric[a as usize]).unwrap());
    let mut rank = vec![0u32; nq];
    for (r, &k) in order.iter().enumerate() {
        rank[k as usize] = r as u32;
    }

    // --- atlas: one tile per quad with a one-texel gap; even origins (material is half resolution)
    let aw = ATLAS_W;
    if ah > 16384 {
        return Err(refuse(format!("atlas {aw}x{ah} too tall")));
    }
    let (mw, mh) = (aw / 2, ah / 2);

    // --- buffers in rank order
    let nrec = 4 * nq + (0..nq).map(|k| if polys[k].is_empty() { 0 } else { polys[k].iter().filter(|v| v.kind == FanKind::T).count() + 1 }).sum::<usize>();
    let index_size: u8 = if nrec > 65535 { 4 } else { 2 };
    let mut out = PatchArrays { lod, index_size, aw: aw as u32, ah: ah as u32, mw: mw as u32, mh: mh as u32, ..Default::default() };
    out.disp = vec![32768u16; aw * ah];
    out.tmap = vec![0u8; aw * ah];
    let blank_normal = u32::from_le_bytes([128, 255, 128, NORMAL_ALPHA]);
    out.normal = vec![blank_normal; aw * ah];
    // (the arrays alone for the threads: the caller's solve and ground calls stay on this one)
    let (mats_in, bare_in, default_mat, ox, oz) = (m.mat, m.bare, m.default_mat, m.ox, m.oz);
    let mat_of = |i: u32| if mats_in.is_empty() { default_mat } else { mats_in[src[i as usize]] };
    let bare_of = |i: u32| if bare_in.is_empty() { 0 } else { bare_in[src[i as usize]] };
    let words = jc3_core::matwords::NearestWords::new(m.old_xz, m.old_yn, m.old_word);
    let duplex = |mat: u32| 0xdu32 | (mat & 1023) << 4 | 7 << 14 | 1023 << 17;
    out.material = vec![duplex(m.default_mat); mw * mh];
    out.color = vec![u32::from_le_bytes(LOD9_COLOUR); mw * mh];
    out.baked = vec![32768u16; mw * mh];
    out.iw = aw.div_ceil(15) as u32;
    out.ih = ah.div_ceil(15) as u32;
    out.indirection = vec![1.0f32; (out.iw * out.ih) as usize];
    out.ssdf = [vec![0u8; 256], vec![255u8; 256]].concat();

    out.positions.reserve(nv * 12);
    for i in 0..nv {
        let r = raw[i];
        let d = draw[i];
        out.positions.extend_from_slice(&r[0].to_le_bytes());
        out.positions.extend_from_slice(&r[1].to_le_bytes());
        out.positions.extend_from_slice(&r[2].to_le_bytes());
        out.positions.extend_from_slice(&0u16.to_le_bytes());
        out.positions.extend_from_slice(&[d[0] as u8, d[1] as u8, d[2] as u8, 0]);
    }
    let mut ext_index = vec![u32::MAX; nq];
    let mut npos = nv as u32;
    for k in 0..nq {
        if let Some(c) = &ext[k] {
            ext_index[k] = npos;
            npos += 1;
            for v in [c.xr, c.yr, c.zr, 0] {
                out.positions.extend_from_slice(&(v as u16).to_le_bytes());
            }
            out.positions.extend_from_slice(&[c.dir[0] as u8, c.dir[1] as u8, c.dir[2] as u8, 0]);
        }
    }

    let ntri_of = |k: usize| if polys[k].is_empty() { 2usize } else { polys[k].len() };
    let (mut tri_start, mut rec_start) = (vec![0u32; nq], vec![0u32; nq]);
    let (mut ta, mut ra) = (0u32, 0u32);
    for (r, &k) in order.iter().enumerate() {
        let k = k as usize;
        tri_start[r] = ta;
        rec_start[r] = ra;
        ta += ntri_of(k) as u32;
        ra += 4 + if polys[k].is_empty() { 0 } else { polys[k].iter().filter(|v| v.kind == FanKind::T).count() as u32 + 1 };
    }
    let ntri = ta as usize;
    out.prims = vec![[0.0; 4]; ntri];
    out.triangle_indices = (0..ntri as u32).collect();
    out.group_tri_indices = vec![0u8; ntri];
    for (r, &k) in order.iter().enumerate() {
        for j in 0..ntri_of(k as usize) {
            out.group_tri_indices[tri_start[r] as usize + j] = j as u8;
        }
    }
    // per quad (rank order): its triangles' planes, their boxes (with the collision ids) and its height span; each quad on its own thread
    let faces_of = |r: usize, k: usize| -> Faces {
        let mut f = Faces { prims: Vec::with_capacity(ntri_of(k)), boxes: Vec::with_capacity(ntri_of(k)), y: (f64::INFINITY, f64::NEG_INFINITY) };
        let c = quads[k].map(|i| p[i as usize]);
        // triangles: (00, 01, 11) local 0, (00, 11, 10) local 1
        if !polys[k].is_empty() {
            let fnv = unit(cross(sub(c[2], c[0]), sub(c[3], c[0]))).unwrap_or([0.0, 1.0, 0.0]);
            let (lo_, hi_, bmin, bmax) = match &solved[k] {
                Some(s) => slab(s.tile_pts().map(|i| s.pp[i]), fnv),
                None => slab(c.iter().copied(), fnv),
            };
            for jt in 0..ntri_of(k) {
                f.prims.push([-lo_ as f32, -hi_ as f32, -lo_ as f32, -hi_ as f32]);
                if !skirt[k] {
                    f.boxes.push(((bmin, bmax), (r as u32) << 8 | jt as u32));
                }
            }
        }
        let tri_c: &[[usize; 3]] = if polys[k].is_empty() { &[[0usize, 2, 3], [0usize, 3, 1]] } else { &[] };
        let mut fns = [None, None];
        for (j, tc) in tri_c.iter().enumerate() {
            fns[j] = unit(cross(sub(c[tc[1]], c[tc[0]]), sub(c[tc[2]], c[tc[0]])));
        }
        for (j, tc) in tri_c.iter().enumerate() {
            let pts = [c[tc[0]], c[tc[1]], c[tc[2]]];
            let degenerate = fns[j].is_none() || (single[k] && j == 1);
            let fnv = fns[j].or(fns[1 - j]).unwrap_or([0.0, 1.0, 0.0]);
            // a solved quad: the writer's slab over its triangle's texels (lower: s <= t, the other: s >= t)
            let (lo_, hi_, bmin, bmax) = match &solved[k] {
                Some(s) => slab(s.tile_pts().filter(|&i| if j == 0 { s.tile.lower[i] } else { s.tile.s(i) >= s.tile.t(i) }).map(|i| s.pp[i]), fnv),
                None => slab(pts.iter().copied(), fnv),
            };
            f.prims.push([-lo_ as f32, -hi_ as f32, -lo_ as f32, -hi_ as f32]);
            if !degenerate && !skirt[k] {
                f.boxes.push(((bmin, bmax), (r as u32) << 8 | j as u32));
            }
        }
        match &solved[k] {
            Some(s) => {
                for i in s.tile_pts() {
                    f.y.0 = f.y.0.min(s.pp[i][1]);
                    f.y.1 = f.y.1.max(s.pp[i][1]);
                }
            }
            None => {
                for v in &c {
                    f.y.0 = f.y.0.min(v[1]);
                    f.y.1 = f.y.1.max(v[1]);
                }
            }
        }
        f
    };
    let faces: Vec<Faces> = order.par_iter().enumerate().with_min_len(64).map(|(r, &k)| faces_of(r, k as usize)).collect();
    let mut tri_boxes: Vec<([f64; 3], [f64; 3])> = Vec::with_capacity(ntri);
    let mut tri_ids: Vec<u32> = Vec::with_capacity(ntri);
    let (mut ylo, mut yhi) = (f64::INFINITY, f64::NEG_INFINITY);
    for (r, f) in faces.iter().enumerate() {
        out.prims[tri_start[r] as usize..][..f.prims.len()].copy_from_slice(&f.prims);
        for &(b, id) in &f.boxes {
            tri_boxes.push(b);
            tri_ids.push(id);
        }
        (ylo, yhi) = (ylo.min(f.y.0), yhi.max(f.y.1));
    }
    let mut indices_u32: Vec<u32> = Vec::with_capacity(6 * nq);
    // LOD 10+ colour (the bake's shading data): every colour texel's tile texel point and flags, coloured after the loop in one call
    // the drawn points of the half-resolution texels (colour, material), and where each quad's begin (none: `usize::MAX`)
    let want_half = m.ground.is_some();
    let mut half_from = vec![usize::MAX; nq];
    let (mut half_of, mut half_off) = (Vec::with_capacity(nq), vec![0usize]); // (the quads that have some, in their order, and where each one's begin; the end)
    for (r, &k) in order.iter().enumerate() {
        let k = k as usize;
        let q = quads[k];
        let n = tile[k] as usize;
        let sg = n - 1;
        let (s0, t0) = place[k];
        // records 00, 10, 01, 11
        let st_xy = [(s0, t0), (s0 + sg, t0), (s0, t0 + sg), (s0 + sg, t0 + sg)];
        let rec0 = rec_start[r];
        for j in 0..4 {
            let (u, v) = atlas_uv(st_xy[j].0, st_xy[j].1, aw, ah);
            out.vertices.extend_from_slice(&q[j].to_le_bytes());
            out.vertices.extend_from_slice(&u.to_le_bytes());
            out.vertices.extend_from_slice(&v.to_le_bytes());
        }
        if polys[k].is_empty() {
            indices_u32.extend_from_slice(&[rec0, rec0 + 2, rec0 + 3, rec0, rec0 + 3, rec0 + 1]);
        } else {
            // the fan: a record per T vertex (its texel on this tile's edge) and one for the centre; triangles (centre, P_i, P_i+1) as `fan_tri`
            let mut frec: Vec<u32> = Vec::with_capacity(polys[k].len() + 1);
            let mut next = rec0 + 4;
            for fv in &polys[k] {
                if fv.kind == FanKind::Corner {
                    frec.push(rec0 + fv.r);
                } else {
                    let (u, v) = atlas_uv(s0 + fv.s as usize, t0 + fv.t as usize, aw, ah);
                    out.vertices.extend_from_slice(&fv.r.to_le_bytes());
                    out.vertices.extend_from_slice(&u.to_le_bytes());
                    out.vertices.extend_from_slice(&v.to_le_bytes());
                    frec.push(next);
                    next += 1;
                }
            }
            let (u, v) = atlas_uv(s0 + sg / 2, t0 + sg / 2, aw, ah);
            out.vertices.extend_from_slice(&ext_index[k].to_le_bytes());
            out.vertices.extend_from_slice(&u.to_le_bytes());
            out.vertices.extend_from_slice(&v.to_le_bytes());
            frec.push(next);
            let mm = polys[k].len();
            for jt in 0..mm {
                let (a, b, d) = fan_tri(mm, jt);
                indices_u32.extend_from_slice(&[frec[a], frec[b], frec[d]]);
            }
        }
        // quad info
        let start_count = tri_start[r] | (ntri_of(k) as u32) << 24;
        let group_start = tri_start[r];
        let mut qi = Vec::with_capacity(24);
        qi.extend_from_slice(&start_count.to_le_bytes());
        qi.extend_from_slice(&group_start.to_le_bytes());
        qi.extend_from_slice(&(s0 as u16).to_le_bytes());
        qi.extend_from_slice(&(t0 as u16).to_le_bytes());
        qi.extend_from_slice(&((s0 + sg) as u16).to_le_bytes());
        qi.extend_from_slice(&((t0 + sg) as u16).to_le_bytes());
        qi.extend_from_slice(&sphere[k].to_le_bytes());
        qi.extend_from_slice(&(metric[k] as f32).to_le_bytes());
        out.quad_infos.extend_from_slice(&qi);
        if want_half && solved[k].is_some() {
            half_from[k] = half_off[half_of.len()];
            half_of.push(k);
            half_off.push(half_from[k] + ((t0 + sg) / 2 + 1 - t0 / 2) * ((s0 + sg) / 2 + 1 - s0 / 2));
        }
    }
    // a quad's half-resolution texels, row by row: where each lies in the half-resolution textures and its texel in the quad's tile
    let halves = |k: usize| {
        let ((s0, t0), sg, pl) = (place[k], tile[k] as usize - 1, solved[k].as_ref().map_or(1, |s| s.tile.pl));
        (t0 / 2..=(t0 + sg) / 2).flat_map(move |mt| {
            (s0 / 2..=(s0 + sg) / 2).map(move |ms| (mt * mw + ms, (2 * mt).saturating_sub(t0).min(pl - 1) * pl + (2 * ms).saturating_sub(s0).min(pl - 1)))
        })
    };
    let (mut col_p, mut col_n) = (vec![[0.0f64; 3]; half_off[half_of.len()]], vec![[0.0f64; 3]; half_off[half_of.len()]]);
    {
        let (mut p, mut n, mut to) = (&mut col_p[..], &mut col_n[..], Vec::with_capacity(half_of.len()));
        for (&k, w) in half_of.iter().zip(half_off.windows(2)) {
            let ((a, b), (c, d)) = (p.split_at_mut(w[1] - w[0]), n.split_at_mut(w[1] - w[0]));
            to.push((k, a, c));
            (p, n) = (b, d);
        }
        to.into_par_iter().with_min_len(64).for_each(|(k, p, n)| {
            let Some(s) = &solved[k] else { return };
            for ((p, n), (_, idx)) in p.iter_mut().zip(n).zip(halves(k)) {
                (*p, *n) = (s.pp[idx], s.n[idx]);
            }
        });
    }
    // (LOD 10+: where they lie, and what its colour asks)
    let (mut col_at, mut col_f): (Vec<usize>, Vec<V3>) = Default::default();
    for &k in half_of.iter().filter(|_| lod >= 10) {
        let sc = if k < m.quad_solid.len() && m.quad_solid[k] != 0 { 1.0 } else { 0.0 };
        for (at, _) in halves(k) {
            col_f.push([sc, col_n[col_at.len()][1], 0.0]);
            col_at.push(at);
        }
    }
    let rocks = match m.ground {
        Some(gt) if !col_p.is_empty() => gt.rock(&half_off, m.ox, m.oz, &col_p, &col_n)?,
        _ => None,
    };
    if rocks.as_ref().is_some_and(|r| r.len() != col_p.len()) {
        return Err(bad("ground rock: not a row per texel"));
    }
    let look = m.projections;
    // the atlas tiles' texels, each quad on its own thread (`pack` gives every quad its own texels), beside the collision tree
    let (template, margin) = (m.template, m.margin);
    let collision = || match template {
        Some(tpl) if !tri_boxes.is_empty() => build_collision(&tri_boxes, margin, Some(&tri_ids), tpl).map(Some),
        _ => Ok(None),
    };
    let (disp, tmap, normal, material) = (Texels::of(&mut out.disp), Texels::of(&mut out.tmap), Texels::of(&mut out.normal), Texels::of(&mut out.material));
    let colour = Texels::of(&mut out.color);
    let texels_of = |k: usize| {
        let q = quads[k];
        let c = q.map(|i| p[i as usize]);
        let n = tile[k] as usize;
        let sg = n - 1;
        let (s0, t0) = place[k];
        let mut ny = vec![1.0f64; n * n]; // the texels' normal y, for their materials
        // texels of a solved quad: the writer's (displacement, solved normal, triangle map by `lower`), tile + gutter
        if let Some(s) = &solved[k] {
            let pl = s.tile.pl;
            for tt in 0..pl {
                for ss in 0..pl {
                    let idx = tt * pl + ss;
                    let at = (t0 + tt) * aw + s0 + ss;
                    disp.set(at, s.draw[idx]);
                    tmap.set(at, if s.tile.lower[idx] { 0 } else { 1 });
                    let enc = |x: f64| ((x + 1.0) * 127.5).round_ties_even().clamp(0.0, 255.0) as u8;
                    let nv3 = s.n[idx];
                    if ss < n && tt < n {
                        ny[tt * n + ss] = nv3[1];
                    }
                    normal.set(at, u32::from_le_bytes([enc(nv3[0]), enc(nv3[1]), enc(nv3[2]), NORMAL_ALPHA]));
                }
            }
        }
        // texels: triangle map, normal (interpolated directions), displacement 0
        let dn = q.map(|i| dq[i as usize]);
        for tt in 0..if solved[k].is_some() { 0 } else { n } {
            for ss in 0..n {
                let (id, w) = tile_weights(ss as f64 / sg as f64, tt as f64 / sg as f64);
                let mut nn = [0.0; 3];
                for cidx in 0..4 {
                    for a in 0..3 {
                        nn[a] += w[cidx] * dn[cidx][a];
                    }
                }
                let nn = unit(nn).unwrap_or([0.0, 1.0, 0.0]);
                ny[tt * n + ss] = nn[1];
                let at = (t0 + tt) * aw + s0 + ss;
                tmap.set(at, id);
                let enc = |x: f64| ((x * 0.5 + 0.5) * 255.0).round().clamp(0.0, 255.0) as u8;
                normal.set(at, u32::from_le_bytes([enc(nn[0]), enc(nn[1]), enc(nn[2]), NORMAL_ALPHA]));
            }
        }
        // material: per half-resolution texel of the tile, the word of the file texel most like it; the caller's rock under a roof, and on a steep face with no
        // steep ground of the file around; the nearest corner's material where no file texels are given
        let mats = q.map(mat_of);
        let bares = q.map(bare_of);
        let mut row = rocks.as_ref().filter(|_| half_from[k] != usize::MAX).map(|r| r[half_from[k]..].iter());
        for mt in t0 / 2..=(t0 + sg) / 2 {
            for ms in s0 / 2..=(s0 + sg) / 2 {
                let (u, v) = (((2 * ms) as f64 - s0 as f64) / sg as f64, ((2 * mt) as f64 - t0 as f64) / sg as f64);
                let cidx = match (u >= 0.5, v >= 0.5) {
                    (false, false) => 0,
                    (true, false) => 1,
                    (false, true) => 2,
                    (true, true) => 3,
                };
                // the texel's point on the triangle the engine draws it on (a single triangle's quad repeats a corner: bilinear
                // weights would put its texels off the triangle and draw saw teeth along material borders)
                let (_, w) = tile_weights(u.clamp(0.0, 1.0), v.clamp(0.0, 1.0));
                let at = |a: usize| (0..4).map(|j| w[j] * c[j][a]).sum::<f64>();
                let share = |b: u8| (0..4).filter(|&j| bares[j] == b).map(|j| w[j]).sum::<f64>();
                let rock = || (0..4).filter(|&j| bares[j] != 0).max_by(|&a, &b| w[a].total_cmp(&w[b])).map(|j| duplex(mats[j]));
                let (x, y, z) = (at(0) + ox, at(1), at(2) + oz);
                let up = ny[(2 * mt).saturating_sub(t0).min(sg) * n + (2 * ms).saturating_sub(s0).min(sg)];
                let like = |cliff| words.alike(x, y, z, up, cliff);
                let of = row.as_mut().and_then(|r| r.next());
                let built = of.zip(look).filter(|_| lod == 9).and_then(|((roofed, t), l)| l.sculpted_word(*roofed, t, up, like));
                if let (Some((_, t)), 9) = (of, lod) {
                    let [r, g, b, a] = LOD9_COLOUR;
                    let c = shaded([r, g, b].map(f32::from), t.shade.map(|v| v as f32));
                    colour.set(mt * mw + ms, u32::from_le_bytes([c[0], c[1], c[2], a]));
                }
                let word = if built.is_some() {
                    built
                } else if words.is_empty() {
                    None
                } else if share(ROOFED) >= 0.5 {
                    rock()
                } else {
                    if jc3_core::matwords::steep(y, up) { like(true).or_else(rock).or_else(|| like(false)) } else { like(false) }
                };
                material.set(mt * mw + ms, word.unwrap_or_else(|| duplex(mats[cidx])));
            }
        }
    };
    let (coll, ()) = rayon::join(collision, || (0..nq).into_par_iter().with_min_len(64).for_each(texels_of));
    if let Some(c) = coll? {
        out.collision = c;
    }
    if let (true, Some(pr)) = (!words.is_empty(), m.projections) {
        let at: Vec<u32> = (0..mw * mh).map(|i| out.normal[2 * (i / mw) * aw + 2 * (i % mw)]).collect();
        pr.trim(&mut out.material, mw, &at);
    }
    if let (true, Some(gt)) = (lod >= 10 && !col_at.is_empty(), m.ground) {
        if let Some(cv) = gt.colours(m.ox, m.oz, &col_p, &col_f)? {
            if cv.len() != col_at.len() {
                return Err(bad(format!("ground colours returned {} values for {} texels", cv.len(), col_at.len())));
            }
            for (i, &at) in col_at.iter().enumerate() {
                // the rock of a sculpt's walls is darker in the hollows, as the build's (A = 0: a colour, no tint)
                let [r, g, b, a] = cv[i].to_le_bytes();
                out.color[at] = match rocks.as_ref().map(|r| r[i].1) {
                    Some(t) if a == 0 && col_f[i][0] != 0.0 && col_f[i][1] < 0.7 => {
                        let c = shaded([r, g, b].map(f32::from), t.shade.map(|v| v as f32));
                        u32::from_le_bytes([c[0], c[1], c[2], a])
                    }
                    _ => cv[i],
                };
            }
            st.colour_texels = cv.len() as u32;
            out.colour_only = true;
        }
    }
    if index_size == 2 {
        out.indices = indices_u32.iter().flat_map(|&i| (i as u16).to_le_bytes()).collect();
    } else {
        out.indices = indices_u32.iter().flat_map(|&i| i.to_le_bytes()).collect();
    }
    out.nindices = indices_u32.len() as u32;

    // --- cull buckets: one quad each while that fits, else 3-D cells doubling until <= the limit
    let mut groups: Vec<Vec<u32>>;
    if nq <= LIMIT_BUCKETS {
        groups = (0..nq as u32).map(|r| vec![r]).collect();
    } else {
        let mut cs = 16.0f64;
        loop {
            use std::collections::BTreeMap;
            let mut map: BTreeMap<(i64, i64, i64), Vec<u32>> = BTreeMap::new();
            for r in 0..nq {
                let b = qbox[order[r] as usize];
                let key = ((((b[0] + b[3]) as f64) * 0.5 / cs).floor() as i64, (((b[1] + b[4]) as f64) * 0.5 / cs).floor() as i64, (((b[2] + b[5]) as f64) * 0.5 / cs).floor() as i64);
                map.entry(key).or_default().push(r as u32);
            }
            if map.len() <= LIMIT_BUCKETS || cs > 4096.0 {
                groups = map.into_values().collect();
                break;
            }
            cs *= 2.0;
        }
        groups.sort_by_key(|g| g[0]);
    }
    let mut start = 0u32;
    for g in &groups {
        let (mut lo, mut hi) = ([i64::MAX; 3], [i64::MIN; 3]);
        for &r in g {
            let b = qbox[order[r as usize] as usize];
            for a in 0..3 {
                lo[a] = lo[a].min(b[a]);
                hi[a] = hi[a].max(b[3 + a]);
            }
        }
        let cl = |v: i64| v.clamp(i16::MIN as i64, i16::MAX as i64) as i16;
        out.buckets.extend_from_slice(&(start as u16).to_le_bytes());
        out.buckets.extend_from_slice(&(g.len() as u16).to_le_bytes());
        for a in 0..3 {
            out.buckets.extend_from_slice(&cl(lo[a]).to_le_bytes());
        }
        for a in 0..3 {
            out.buckets.extend_from_slice(&cl(hi[a]).to_le_bytes());
        }
        out.buckets.extend_from_slice(&0xffffu16.to_le_bytes());
        out.quad_buffer.extend(g.iter().map(|&r| r as u16));
        start += g.len() as u32;
    }

    out.bbox = [
        m.bbox_xz[0] as f32,
        ((ylo / 32.0).floor() * 32.0) as f32,
        m.bbox_xz[1] as f32,
        m.bbox_xz[2] as f32,
        ((yhi / 32.0).ceil() * 32.0) as f32,
        m.bbox_xz[3] as f32,
    ];

    st.collision_tris = tri_ids.len() as u32;
    out.nquads = nq as u32;
    out.ntris = ntri as u32;
    out.npositions = npos;
    out.nrecords = nrec as u32;
    out.rec_start = rec_start;
    let _ = rank;
    out.stats = st;
    Ok(out)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn grid(n: usize, step: f32, y: impl Fn(f32, f32) -> f32) -> (Vec<f32>, Vec<u32>) {
        let mut pos = Vec::new();
        for j in 0..=n {
            for i in 0..=n {
                let (x, z) = (i as f32 * step, j as f32 * step);
                pos.extend_from_slice(&[x, y(x, z), z]);
            }
        }
        let mut quads = Vec::new();
        let w = (n + 1) as u32;
        for j in 0..n as u32 {
            for i in 0..n as u32 {
                // outward = up: cross(b - a, c - a) = +Y for (i,j) -> (i,j+1) -> (i+1,j+1) -> (i+1,j)
                quads.extend_from_slice(&[j * w + i, (j + 1) * w + i, (j + 1) * w + i + 1, j * w + i + 1]);
            }
        }
        (pos, quads)
    }

    fn mesh<'a>(pos: &'a [f32], quads: &'a [u32], tris: &'a [u32]) -> MeshIn<'a> {
        MeshIn { lod: 9, px: 0, pz: 0, ox: 0.0, oz: 0.0, bbox_xz: [-64.0, -64.0, 576.0, 576.0], pos, nrm: &[], mat: &[], default_mat: 5, quads, tris, template: None, margin: LEAF_MARGIN, skirt_sides: 0, skirt_depth: 3.0, skirt_lip: 0.03, quad_tiles: &[], quad_solid: &[], solve: None, ground: None, old_xz: &[], old_yn: &[], projections: None, old_word: &[], bare: &[] }
    }

    #[test]
    fn material_texels_follow_the_file_not_the_corners() {
        // 2026-12-07: a live swap showed the ground in squares: every 2 x 2 material texels of a tile took the nearest corner's material.
        // The file's texels (a 2 m checker of words, X stripes of 4 m) must come through texel by texel; a bare (rock) corner keeps its own.
        let (pos, quads) = grid(8, 64.0, |_, _| 100.0);
        let (mut xz, mut word) = (Vec::new(), Vec::new());
        for j in 0..256 {
            for i in 0..256 {
                let (x, z) = (i as f64 * 2.0 + 1.0, j as f64 * 2.0 + 1.0);
                xz.extend_from_slice(&[x, z]);
                word.push(0xd | (if (i / 2) % 2 == 0 { 210 } else { 1009 }) << 4 | 5 << 14 | 16 << 17 | 2 << 27);
            }
        }
        let mut mi = mesh(&pos, &quads, &[]);
        let plain = convert(&mi).unwrap();
        let distinct = |m: &[u32]| m.iter().collect::<std::collections::HashSet<_>>().len();
        assert_eq!(distinct(&plain.material), 1); // the default material everywhere: the old behaviour
        let flat: Vec<f64> = word.iter().flat_map(|_| [100.0, 1.0]).collect();
        mi.old_xz = &xz;
        mi.old_yn = &flat;
        mi.old_word = &word;
        let o = convert(&mi).unwrap();
        // each tile's material texels alternate with the file's stripes (both words, B and weights kept), not one per corner
        let a = o.material.iter().filter(|&&w| (w >> 4) & 1023 == 210).count();
        let b = o.material.iter().filter(|&&w| (w >> 4) & 1023 == 1009).count();
        assert!(a > 100 && b > 100, "210: {a}, 1009: {b}");
        assert!(o.material.iter().filter(|&&w| (w >> 4) & 1023 == 210 || (w >> 4) & 1023 == 1009).all(|&w| (w >> 17) & 1023 == 16 && (w >> 27) & 7 == 2));
        // under a roof the caller's rock
        let nv = pos.len() / 3;
        let mats = vec![77u32; nv];
        let bare = vec![ROOFED; nv];
        mi.mat = &mats;
        mi.bare = &bare;
        let r = convert(&mi).unwrap();
        assert!(r.material.iter().all(|&w| matches!((w >> 4) & 1023, 77 | 5))); // 5: the atlas gaps' default
        assert!(r.material.iter().any(|&w| (w >> 4) & 1023 == 77));
        // lengths are checked
        mi.old_word = &word[..10];
        assert!(convert(&mi).is_err());
    }

    /// 2026-12-29: a live patch kept cells of up to 8 materials, of which the engine draws 4 (a wedge of grass on the sand): with the build's tables it keeps
    /// at most 4 in every cell, as `terrain_gen_check.py` wants it of a patch file, and only second materials go.
    #[test]
    fn at_most_four_materials_per_texel_cell() {
        let (pos, quads) = grid(8, 64.0, |_, _| 100.0);
        let (mut xz, mut word) = (Vec::new(), Vec::new());
        for j in 0..256u32 {
            for i in 0..256u32 {
                xz.extend_from_slice(&[i as f64 * 2.0 + 1.0, j as f64 * 2.0 + 1.0]);
                word.push(0xd | (i * 7 + j * 3) % 11 + 100 << 4 | 4 << 14 | ((i * 5 + j) % 13 + 200) << 17 | (i % 3 + 1) << 27);
            }
        }
        let flat: Vec<f64> = word.iter().flat_map(|_| [100.0, 1.0]).collect();
        let (types, up) = (vec![0i64; 1024], || jc3_patch::textures::ProjLists::new(&[0.0, 1.0, 0.0], &[1]).unwrap());
        let over = |o: &PatchArrays| {
            let (l, tex) = (up(), o.normal.iter().flat_map(|n| n.to_le_bytes()).collect::<Vec<u8>>());
            let c = jc3_patch::textures::Consts { ptype: &types, lists: &l, weight_max: 0.0, grade_k: 0.0 };
            jc3_patch::textures::count_cell_keys(&o.material, o.mh as usize, o.mw as usize, &tex, o.aw as usize, &c).iter().filter(|&&n| n > 4).count()
        };
        let mut mi = mesh(&pos, &quads, &[]);
        (mi.old_xz, mi.old_yn, mi.old_word) = (&xz, &flat, &word);
        let raw = convert(&mi).unwrap();
        assert!(over(&raw) > 100, "the test's ground needs the limit: {}", over(&raw));
        let p = Projections { types: types.clone(), lists: up(), rock: None };
        mi.projections = Some(&p);
        let o = convert(&mi).unwrap();
        assert_eq!(over(&o), 0);
        assert!(o.material.iter().zip(&raw.material).all(|(a, b)| a & 0x1ffff == b & 0x1ffff), "the first materials stay");
    }

    /// 2026-12-29: the ground beside a rock took the grass of the rock's top (the nearest file texel by X / Z alone), and a cliff was rock by whole quarters
    /// of a quad. The file: sand at 1100 m up to x = 200, grass at 1160 m from there, with or without a rock cliff between them (x 200 .. 220).
    #[test]
    fn a_cliff_takes_the_cliffs_material_and_each_level_its_own() {
        let (sand, grass, rock, wanted) = (210u32, 948u32, 1009u32, 77u32);
        let file = |cliff: bool| {
            let (mut xz, mut yn, mut word) = (Vec::new(), Vec::new(), Vec::new());
            for i in 0..65536 {
                let (x, z) = ((i % 256) as f64 * 2.0 + 1.0, (i / 256) as f64 * 2.0 + 1.0);
                let (y, ny, m) = match x {
                    x if x < 200.0 => (1100.0, 1.0, sand),
                    x if x > 220.0 || !cliff => (1160.0, 1.0, grass),
                    x => (1100.0 + (x - 200.0) * 3.0, 0.32, rock),
                };
                xz.extend_from_slice(&[x, z]);
                yn.extend_from_slice(&[y, ny]);
                word.push(0xd | m << 4 | 7 << 14 | 1023 << 17);
            }
            (xz, yn, word)
        };
        // the edited patch: the low ground reaches 24 m in under the old top, and a cliff 16 m wide goes up from there
        let (pos, quads) = grid(32, 16.0, |x, _| if x <= 224.0 { 1100.0 } else { 1160.0 });
        let mats = vec![wanted; pos.len() / 3];
        let bare: Vec<u8> = pos.chunks(3).map(|p| if p[0] == 224.0 || p[0] == 240.0 { STEEP } else { 0 }).collect();
        let shares = |f: &(Vec<f64>, Vec<f64>, Vec<u32>)| {
            let mut mi = mesh(&pos, &quads, &[]);
            (mi.mat, mi.bare, mi.old_xz, mi.old_yn, mi.old_word) = (&mats, &bare, &f.0, &f.1, &f.2);
            let o = convert(&mi).unwrap();
            let n = |m: u32| o.material.iter().filter(|&&w| (w >> 4) & 1023 == m).count() as f64;
            let all = n(sand) + n(grass) + n(rock) + n(wanted);
            [sand, grass, rock, wanted].map(|m| n(m) / all)
        };
        // (14 of the 32 columns lie low, 1 is the cliff, 17 are the top; normals are smoothed over the corners, so the borders shift by part of a column)
        for (cliff, [s, g, r, w]) in [(false, shares(&file(false))), (true, shares(&file(true)))] {
            assert!((0.40..0.46).contains(&s) && (0.46..0.55).contains(&g), "cliff {cliff}: sand {s} grass {g} rock {r} wanted {w}");
            let (own, other) = if cliff { (r, w) } else { (w, r) }; // the file's rock where it has a cliff near, else the caller's
            assert!((0.03..0.08).contains(&own) && other == 0.0, "cliff {cliff}: sand {s} grass {g} rock {r} wanted {w}");
        }
    }

    #[test]
    fn seam_skirts_render_only_on_flagged_sides() {
        // the whole patch on a 64 m grid (8 x 8 quads, outward up): 8 rim edges per side
        let (pos, quads) = grid(8, 64.0, |x, _| 100.0 + 0.05 * x);
        let plain = convert(&mesh(&pos, &quads, &[])).unwrap();
        let mut mi = mesh(&pos, &quads, &[]);
        mi.skirt_sides = 1 | 8; // X min and Z max
        let o = convert(&mi).unwrap();
        assert_eq!(o.stats.skirt_quads, 2 * 2 * 8);
        assert_eq!(o.nquads, plain.nquads + 32);
        assert_eq!(o.stats.collision_tris, plain.stats.collision_tris); // render only
        assert_eq!(o.npositions, plain.npositions + 2 * 2 * 9 - 2); // top + bottom per rim vertex of two sides, the shared corner once
        // the skirt's bottom is 3 m under the rim, its top 3 cm over it
        let ys: Vec<f64> = o.positions.chunks(12).map(|c| dequant_y(u16::from_le_bytes([c[2], c[3]]))).collect();
        let lowest = ys.iter().cloned().fold(f64::INFINITY, f64::min);
        assert!((lowest - (100.0 - 3.0)).abs() < 0.07, "lowest {lowest}");
    }

    #[test]
    fn engine_corner_triangles_face_up() {
        let (pos, quads) = grid(1, 8.0, |_, _| 100.0);
        let o = convert(&mesh(&pos, &quads, &[])).unwrap();
        // positions decode, the first triangle's normal (from the index winding) must point up
        let rec = |i: usize| u32::from_le_bytes(o.vertices[8 * i..8 * i + 4].try_into().unwrap()) as usize;
        let idx: Vec<usize> = o.indices.chunks(2).map(|b| u16::from_le_bytes([b[0], b[1]]) as usize).collect();
        let pq: Vec<V3> = (0..4).map(|i| [pos[3 * i] as f64, pos[3 * i + 1] as f64, pos[3 * i + 2] as f64]).collect();
        for t in 0..2 {
            let (a, b, c) = (pq[rec(idx[3 * t])], pq[rec(idx[3 * t + 1])], pq[rec(idx[3 * t + 2])]);
            let n = cross(sub(b, a), sub(c, a));
            assert!(n[1] > 0.0, "triangle {t} faces {n:?}");
        }
        assert_eq!(o.nquads, 1);
        assert_eq!(o.ntris, 2);
        assert_eq!(o.quad_infos.len(), 24);
        assert_eq!(o.prims.len(), 2);
    }

    #[test]
    fn metric_order_and_texel_map() {
        let (pos, quads) = grid(4, 4.0, |x, z| 50.0 + 0.3 * x + 0.1 * z * z / 16.0);
        let o = convert(&mesh(&pos, &quads, &[])).unwrap();
        let metrics: Vec<f32> = o.quad_infos.chunks(24).map(|q| f32::from_le_bytes(q[20..24].try_into().unwrap())).collect();
        assert!(metrics.windows(2).all(|w| w[0] >= w[1]));
        // every quad's tile: texels on/below the diagonal (s >= t) hold 1, above 0
        for q in o.quad_infos.chunks(24) {
            let s0 = u16::from_le_bytes([q[8], q[9]]) as usize;
            let t0 = u16::from_le_bytes([q[10], q[11]]) as usize;
            let s1 = u16::from_le_bytes([q[12], q[13]]) as usize;
            for t in t0..=s1 - s0 + t0 {
                for s in s0..=s1 {
                    let want = if s - s0 >= t - t0 { 1 } else { 0 };
                    assert_eq!(o.tmap[t * o.aw as usize + s], want);
                }
            }
        }
    }

    #[test]
    fn triangles_pair_into_quads_and_singles() {
        // a square split into 2 triangles (outward up), plus one lone triangle
        let pos = vec![0.0, 10.0, 0.0, 0.0, 10.0, 8.0, 8.0, 10.0, 8.0, 8.0, 10.0, 0.0, 20.0, 10.0, 0.0, 20.0, 10.0, 8.0, 28.0, 10.0, 0.0];
        // (0,1,2) and (0,2,3) share 0-2 with opposite orientation; (4,5,6) alone
        let tris = vec![0u32, 1, 2, 0, 2, 3, 4, 5, 6];
        let o = convert(&mesh(&pos, &[], &tris)).unwrap();
        assert_eq!(o.stats.paired, 1);
        assert_eq!(o.stats.singles, 1);
        assert_eq!(o.nquads, 2);
        // the lone triangle's zero-area second triangle has no collision leaf
        assert_eq!(o.stats.collision_tris, 3); // 2 of the pair + 1 of the single; the single's second triangle has none
    }

    #[test]
    fn tunnel_ring_is_accepted() {
        // a square tube (four walls) along X: genus-style inside faces, normals pointing into the bore
        let mut pos = Vec::new();
        let mut quads = Vec::new();
        let ring = [(0.0f32, 0.0f32), (0.0, 12.0), (12.0, 12.0), (12.0, 0.0)]; // (y, z) around
        for i in 0..5 {
            for &(y, z) in &ring {
                pos.extend_from_slice(&[i as f32 * 10.0 + 100.0, 200.0 + y, 100.0 + z]);
            }
        }
        for i in 0..4u32 {
            for k in 0..4u32 {
                let (a, b) = (i * 4 + k, i * 4 + (k + 1) % 4);
                quads.extend_from_slice(&[a, a + 4, b + 4, b]);
            }
        }
        let o = convert(&mesh(&pos, &quads, &[])).unwrap();
        assert_eq!(o.nquads, 16);
        assert!(o.stats.code_max <= 15);
    }

    #[test]
    fn outside_box_is_refused() {
        let pos = vec![-500.0f32, 0.0, 0.0, 0.0, 0.0, 8.0, 8.0, 0.0, 8.0];
        let tris = vec![0u32, 1, 2];
        assert!(convert(&mesh(&pos, &[], &tris)).is_err());
    }
}
