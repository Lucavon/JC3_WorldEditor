//! The generator proper: `navmesh_gen._tile_exists` (phase 1), `_tile_write` (phase 2) and the driver of `navmesh_gen.build`, over rayon.
//!
//! Three calls for a caller that can fall back per tile (the wiring stage): `exists_all` answers phase 1 for a list of tiles, `write_tiles` builds the
//! files of the tiles that exist, and either may refuse a tile (`KernelError::Refused`: cliffs without a buried field, a footprint cut Python asserts
//! on, a format limit), which the caller then does in Python. `build_world` composes the two for the complete case. Results always come back in the
//! order of the input, so bytes do not depend on the thread count.

use crate::floors::Sculpt;
use crate::maketile::make_tile;
use crate::polys::{rect_corners, terrain_polys, Cut, PolyInput, TileGeometry};
use crate::tile::{parse, tile_bounds, Tile, TILE};
use jc3_core::{HeightSampler, KernelError};
use rayon::prelude::*;
use std::collections::{HashMap, HashSet};
use std::path::PathBuf;

/// `H(x, z)` of the heightfield, many points at once.
pub trait Heights: Sync {
    fn heights(&self, x: &[f64], z: &[f64], out: &mut [f64]);
    /// The layer's 3D sculpt (S3D, `crate::floors`); the heights are then the ground under it.
    fn sculpt(&self) -> Option<Sculpt<'_>> {
        None
    }
}

impl Heights for HeightSampler<'_> {
    fn heights(&self, x: &[f64], z: &[f64], out: &mut [f64]) {
        match self.solid {
            None => HeightSampler::heights(self, x, z, out),
            // the ground, not the column top: the floors meet the sculpt themselves
            Some(_) => {
                for ((o, &x), &z) in out.iter_mut().zip(x).zip(z) {
                    *o = self.sheet_height(x, z);
                }
            }
        }
    }
    fn sculpt(&self) -> Option<Sculpt<'_>> {
        self.solid.map(|s| Sculpt { s, g: self })
    }
}

/// `terrain_carve.FoldField.buried(cx, cz)` (T6c): 1 where a fold buries the point under rock.
pub trait Buried: Sync {
    fn buried(&self, cx: &[f64], cz: &[f64]) -> Vec<u8>;
}

/// The cliff folds of the terrain step. `Refuse`: the project has folds and no field was handed over, so every tile is left to Python.
#[derive(Clone, Copy)]
pub enum Cliffs<'a> {
    None,
    Refuse,
    Field(&'a dyn Buried),
    /// Per tile the two `buried` arrays of `gone_arrays`, computed by the caller (`terrain_carve.FoldField` is Python's); a tile that is not in it has nothing buried.
    Table(&'a HashMap<(i32, i32), [Vec<u8>; 2]>),
}

#[derive(Clone, Debug)]
pub struct NavConfig {
    pub step: f64,
    pub max_slope: f64,
    pub floor: f64,
    pub cluster: i32,
    /// The tile grid's origin (the world layout's maps origin).
    pub origin: (f64, f64),
    /// Footprint rectangles (centre x, z, yaw, length, width), `CUT_MARGIN` already added, ascending as `build` collects them.
    pub cuts: Vec<[f64; 5]>,
    /// `navmesh_gen.merge_cuts`: the cut of each footprint; empty: `cuts` as plain rectangles.
    pub shapes: Vec<Cut>,
    /// A folder of vanilla tiles to merge, or None (`--no-vanilla`, or a world that is not vanilla's).
    pub vanilla_dir: Option<PathBuf>,
}

impl NavConfig {
    pub fn rects(&self) -> Vec<Cut> {
        if self.shapes.is_empty() {
            self.cuts.iter().map(|&r| Cut::Rect(rect_corners(r))).collect()
        } else {
            self.shapes.clone()
        }
    }
}

/// The (n + 1)^2 heights of tile (x, z), row j = z index (`Y = H(meshgrid(gx, gz))`).
pub fn grid_heights(h: &dyn Heights, cfg: &NavConfig, x: i32, z: i32) -> Vec<f64> {
    let (x0, z0, _, _) = tile_bounds(x, z, cfg.origin);
    let n1 = (TILE / cfg.step).round_ties_even() as usize + 1;
    let gx: Vec<f64> = (0..n1).map(|i| x0 + i as f64 * cfg.step).collect();
    let gz: Vec<f64> = (0..n1).map(|i| z0 + i as f64 * cfg.step).collect();
    let (mut xs, mut zs) = (Vec::with_capacity(n1 * n1), Vec::with_capacity(n1 * n1));
    for &zz in &gz {
        for &xx in &gx {
            xs.push(xx);
            zs.push(zz);
        }
    }
    let mut y = vec![0.0; n1 * n1];
    h.heights(&xs, &zs, &mut y);
    y
}

/// The two `buried` arrays of a tile: per grid triangle (a, b, c) at 2/3, 1/3 of the quad and (a, c, d) at 1/3, 2/3.
fn gone_arrays(b: &dyn Buried, cfg: &NavConfig, x: i32, z: i32) -> [Vec<u8>; 2] {
    let (x0, z0, _, _) = tile_bounds(x, z, cfg.origin);
    let n = (TILE / cfg.step).round_ties_even() as usize;
    let s = cfg.step;
    let (mut a, mut b2) = ((Vec::new(), Vec::new()), (Vec::new(), Vec::new()));
    for j in 0..n {
        for i in 0..n {
            let (gx, gz) = (x0 + i as f64 * s, z0 + j as f64 * s);
            a.0.push(gx + s * 2.0 / 3.0);
            a.1.push(gz + s / 3.0);
            b2.0.push(gx + s / 3.0);
            b2.1.push(gz + s * 2.0 / 3.0);
        }
    }
    [b.buried(&a.0, &a.1), b.buried(&b2.0, &b2.1)]
}

/// `_tile_geometry`: the polygons of one tile; `stop_at_first` is phase 1's existence question.
pub fn tile_geometry(cfg: &NavConfig, rects: &[Cut], h: &dyn Heights, cliffs: Cliffs, x: i32, z: i32, stop_at_first: bool) -> Result<TileGeometry, KernelError> {
    let field;
    let gone: Option<[&[u8]; 2]> = match cliffs {
        Cliffs::None => None,
        Cliffs::Refuse => return Err(KernelError::Refused(format!("{x}_{z}: the project has cliff folds (T6c)"))),
        Cliffs::Field(f) => {
            field = gone_arrays(f, cfg, x, z);
            Some([&field[0], &field[1]])
        }
        Cliffs::Table(t) => t.get(&(x, z)).map(|g| [&g[0][..], &g[1][..]]),
    };
    let y = grid_heights(h, cfg, x, z);
    // S3D: the ground the sculpt buries or takes away goes, every other surface it makes comes (crate::floors)
    let sc = h.sculpt();
    let own = sc.as_ref().and_then(|sc| crate::floors::gone(sc, cfg.step, cfg.origin, x, z, &y));
    let merged;
    let gone = match (gone, &own) {
        (g, None) => g,
        (None, Some(o)) => Some([&o[0][..], &o[1][..]]),
        (Some(g), Some(o)) => {
            merged = [g[0].iter().zip(&o[0]).map(|(a, b)| a | b).collect::<Vec<u8>>(), g[1].iter().zip(&o[1]).map(|(a, b)| a | b).collect::<Vec<u8>>()];
            Some([&merged[0][..], &merged[1][..]])
        }
    };
    let inp = PolyInput { step: cfg.step, max_slope: cfg.max_slope, rects, floor: cfg.floor, origin: cfg.origin, x, z, y: &y, gone };
    let mut geo = terrain_polys(&inp, stop_at_first)?;
    if let Some(sc) = sc {
        if !stop_at_first || geo.polys.is_empty() {
            crate::floors::add(&sc, cfg.step, cfg.max_slope, cfg.floor, cfg.origin, x, z, &y, &mut geo);
        }
    }
    Ok(geo)
}

/// Phase 1: does tile (x, z) have walkable terrain?
pub fn tile_exists(cfg: &NavConfig, rects: &[Cut], h: &dyn Heights, cliffs: Cliffs, x: i32, z: i32) -> Result<bool, KernelError> {
    Ok(!tile_geometry(cfg, rects, h, cliffs, x, z, true)?.polys.is_empty())
}

/// The file of one tile and the line `navmesh_gen` prints for it.
#[derive(Clone, Debug)]
pub struct TileOut {
    pub x: i32,
    pub z: i32,
    pub data: Vec<u8>,
    pub line: String,
    /// What the log line prints: terrain faces, vanilla faces, vertices, clusters, bytes.
    pub stats: [i64; 5],
}

impl TileOut {
    pub fn name(&self) -> String {
        format!("{}_{}.navmeshc", self.x, self.z)
    }
}

fn vanilla_path(cfg: &NavConfig, x: i32, z: i32) -> Option<PathBuf> {
    cfg.vanilla_dir.as_ref().map(|d| d.join(format!("{x}_{z}.navmeshc")))
}

/// Does the vanilla folder hold tile (x, z)?
pub fn has_vanilla(cfg: &NavConfig, x: i32, z: i32) -> bool {
    vanilla_path(cfg, x, z).is_some_and(|p| p.exists())
}

/// Phase 2: the file of tile (x, z), the vanilla mesh of the same tile appended. `nb` = existing neighbour tiles.
pub fn tile_write(cfg: &NavConfig, rects: &[Cut], h: &dyn Heights, cliffs: Cliffs, x: i32, z: i32, nb: &[(i32, i32)]) -> Result<TileOut, KernelError> {
    let geo = tile_geometry(cfg, rects, h, cliffs, x, z, false)?;
    let van: Option<Tile> = match vanilla_path(cfg, x, z) {
        Some(p) if p.exists() => {
            let bytes = std::fs::read(&p).map_err(|e| KernelError::Io(format!("{}: {e}", p.display())))?;
            Some(parse(&bytes)?)
        }
        _ => None,
    };
    let t = make_tile(x, z, &geo.verts, &geo.polys, &geo.quad_of, cfg.cluster, nb, van.as_ref())?;
    let data = crate::tile::build(&t);
    let line = format!(
        "{x}_{z}: {} terrain faces{}, {} verts, {} clusters, {} B, neighbours {}",
        geo.polys.len(),
        van.as_ref().map_or(String::new(), |v| format!(" + {} vanilla", v.mesh.faces.len())),
        t.mesh.vertices.len(),
        t.graph.as_ref().map_or(0, |g| g.nodes.len()),
        data.len(),
        nb.len()
    );
    let stats = [
        geo.polys.len() as i64,
        van.as_ref().map_or(0, |v| v.mesh.faces.len() as i64),
        t.mesh.vertices.len() as i64,
        t.graph.as_ref().map_or(0, |g| g.nodes.len() as i64),
        data.len() as i64,
    ];
    Ok(TileOut { x, z, data, line, stats })
}

fn pool(jobs: usize) -> rayon::ThreadPool {
    rayon::ThreadPoolBuilder::new().num_threads(jobs.max(1)).build().expect("thread pool")
}

/// Phase 1 for many tiles over `jobs` threads, in the order of `tiles`.
pub fn exists_all(cfg: &NavConfig, h: &dyn Heights, cliffs: Cliffs, tiles: &[(i32, i32)], jobs: usize) -> Vec<Result<bool, KernelError>> {
    let rects = cfg.rects();
    pool(jobs).install(|| tiles.par_iter().map(|&(x, z)| tile_exists(cfg, &rects, h, cliffs, x, z)).collect())
}

/// Phase 2 for many tiles (each with its neighbour list) over `jobs` threads, in the order of `jobs_w`.
pub fn write_tiles(cfg: &NavConfig, h: &dyn Heights, cliffs: Cliffs, jobs_w: &[((i32, i32), Vec<(i32, i32)>)], jobs: usize) -> Vec<Result<TileOut, KernelError>> {
    let rects = cfg.rects();
    pool(jobs).install(|| jobs_w.par_iter().map(|((x, z), nb)| tile_write(cfg, &rects, h, cliffs, *x, *z, nb)).collect())
}

/// Phase 2 for many tiles, each file written from its own thread as soon as it is built (`dir/<x>_<z>.navmeshc`), so a whole world never sits in memory. The
/// results carry the numbers of the log line and no data.
pub fn write_tiles_to(
    cfg: &NavConfig,
    h: &dyn Heights,
    cliffs: Cliffs,
    jobs_w: &[((i32, i32), Vec<(i32, i32)>)],
    jobs: usize,
    dir: &std::path::Path,
) -> Vec<Result<TileOut, KernelError>> {
    let rects = cfg.rects();
    pool(jobs).install(|| {
        jobs_w
            .par_iter()
            .map(|((x, z), nb)| {
                let mut t = tile_write(cfg, &rects, h, cliffs, *x, *z, nb)?;
                let p = dir.join(t.name());
                std::fs::write(&p, &t.data).map_err(|e| KernelError::Io(format!("{}: {e}", p.display())))?;
                t.data = Vec::new();
                Ok(t)
            })
            .collect()
    })
}

/// What `navmesh_gen.build` does with a list of tiles, in memory.
#[derive(Debug, Default)]
pub struct WorldOut {
    /// Tiles with walkable terrain, in the order phase 2 wrote them (z, then x).
    pub files: Vec<TileOut>,
    /// Tiles without walkable terrain that vanilla has: left as they are (name, vanilla face count is the caller's to print).
    pub vanilla_only: Vec<(i32, i32)>,
    pub tiles: usize,
}

/// The two phases over `tiles`. Any refused tile refuses the whole world: its neighbours' streaming sets depend on whether it exists. A caller that wants
/// per-tile fallback uses `exists_all` and `write_tiles`.
pub fn build_world(cfg: &NavConfig, h: &dyn Heights, cliffs: Cliffs, tiles: &[(i32, i32)], jobs: usize) -> Result<WorldOut, KernelError> {
    let mut exists = HashSet::new();
    let mut vanilla_only = Vec::new();
    for (&(x, z), ok) in tiles.iter().zip(exists_all(cfg, h, cliffs, tiles, jobs)) {
        if ok? {
            exists.insert((x, z));
        } else if has_vanilla(cfg, x, z) {
            vanilla_only.push((x, z));
        }
    }
    let mut order: Vec<(i32, i32)> = exists.iter().cloned().collect();
    order.sort_by_key(|&(x, z)| (z, x));
    let jobs_w: Vec<((i32, i32), Vec<(i32, i32)>)> = order
        .iter()
        .map(|&(x, z)| {
            let mut nb = Vec::new();
            for dz in -1..=1 {
                for dx in -1..=1 {
                    if (dx != 0 || dz != 0) && (exists.contains(&(x + dx, z + dz)) || has_vanilla(cfg, x + dx, z + dz)) {
                        nb.push((x + dx, z + dz));
                    }
                }
            }
            ((x, z), nb)
        })
        .collect();
    let files = write_tiles(cfg, h, cliffs, &jobs_w, jobs).into_iter().collect::<Result<Vec<_>, _>>()?;
    Ok(WorldOut { files, vanilla_only, tiles: tiles.len() })
}
