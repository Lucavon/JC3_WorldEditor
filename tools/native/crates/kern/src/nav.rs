//! The navmesh pipeline as C ABI calls (RS-8, crates/nav): `navmesh_gen.build`'s phase 1 (which tiles have walkable terrain) and phase 2 (the files), over rayon, behind
//! tools/re/native_nav.py. Per tile status codes, so Python can do any tile the kernel declines:
//!
//! * `exists`: 0 no walkable terrain, 1 has it, 2 refused (Python's `_tile_exists` decides), 3 bad input, 4 io error
//! * `write`: 0 written (and `stats` filled), 2 refused, 3 bad input, 4 io error (Python's `_tile_write` does that tile)
//!
//! The call itself returns 0 when every tile was answered, whatever the codes; the text of the first tile that was not is `jc3kern_last_error`.
//! The H sampler is a `jc3_h_open` handle: Python's own arrays stay Python's and outlive the call.

use crate::patch::slice;
use crate::whole::Done;
use crate::{guard, set_error, HHandle};
use jc3_core::KernelError;
use jc3_nav::polys::{cut_failures, rect_corners, subtract_rects, terrain_polys, Cut, CutGrid, PolyInput, KP};
use jc3_nav::world::{exists_all, write_tiles_to, Cliffs, NavConfig};
use std::collections::HashMap;
use std::ffi::{c_char, CStr};
use std::path::{Path, PathBuf};

/// `navmesh_gen.build`'s parameters of one run.
#[repr(C)]
pub struct NavCfg {
    pub step: f64,
    pub max_slope: f64,
    pub floor: f64,
    pub origin_x: f64,
    pub origin_z: f64,
    pub cluster: i32,
    /// Non-zero: the project has cliff folds (T6c) and no buried field is handed over, so every tile is refused.
    pub cliffs: i32,
    pub n_cuts: i64,
    /// `n_cuts` x 5 float64: centre x, z, yaw, length, width (`CUT_MARGIN` already added).
    pub cuts: *const f64,
    /// The vanilla tile folder, or null.
    pub vanilla_dir: *const c_char,
    /// `merge_cuts`' shapes of the same `n_cuts` footprints, or null kinds: all rectangles.
    pub shapes: ShapesIn,
    /// The tiles a fold reaches: `n_gone` pairs of int32, and for each two `(TILE / step)^2` byte arrays (`buried` per triangle (a, b, c), then (a, c, d); row j = z).
    pub n_gone: i64,
    pub gone_tiles: *const i32,
    pub gone: *const u8,
}

/// `navmesh_gen.merge_cuts`' list beside the footprint rectangles: per footprint `kind` 0 a rectangle (its `cuts` row), 1 a merged outline, 2 absorbed. Outline `k` (in the order of
/// the kinds equal to 1) has corners `xz[2 * ptr[k] .. 2 * ptr[k + 1]]` and its centre at `centre[2 * k ..]`.
#[repr(C)]
pub struct ShapesIn {
    pub kind: *const u8,
    pub ptr: *const i64,
    pub xz: *const f64,
    pub centre: *const f64,
}

unsafe fn shapes_of(n: usize, cuts: &[[f64; 5]], s: &ShapesIn) -> Vec<Cut> {
    if s.kind.is_null() {
        return Vec::new();
    }
    let kinds = std::slice::from_raw_parts(s.kind, n);
    let noutline = kinds.iter().filter(|&&k| k == 1).count();
    let ptr = slice(s.ptr, noutline as i64 + 1);
    let xz = slice(s.xz, ptr.last().copied().unwrap_or(0) * 2);
    let cen = slice(s.centre, noutline as i64 * 2);
    let mut out = Vec::with_capacity(n);
    let mut o = 0usize;
    for (k, &kind) in kinds.iter().enumerate() {
        out.push(match kind {
            0 => Cut::Rect(rect_corners(cuts[k])),
            1 => {
                let (a, b) = (ptr[o] as usize, ptr[o + 1] as usize);
                let corners = xz[2 * a..2 * b].chunks(2).map(|c| [c[0], c[1]]).collect();
                let centre = [cen[2 * o], cen[2 * o + 1]];
                o += 1;
                Cut::Outline { corners, centre }
            }
            _ => Cut::Absorbed,
        });
    }
    out
}

unsafe fn config(c: &NavCfg) -> Result<NavConfig, KernelError> {
    let cuts = if c.n_cuts > 0 { std::slice::from_raw_parts(c.cuts, 5 * c.n_cuts as usize).chunks(5).map(|r| [r[0], r[1], r[2], r[3], r[4]]).collect() } else { Vec::new() };
    let vanilla_dir = if c.vanilla_dir.is_null() {
        None
    } else {
        Some(PathBuf::from(CStr::from_ptr(c.vanilla_dir).to_str().map_err(|_| KernelError::BadInput("vanilla_dir is not UTF-8".into()))?))
    };
    let shapes = shapes_of(c.n_cuts.max(0) as usize, &cuts, &c.shapes);
    Ok(NavConfig { step: c.step, max_slope: c.max_slope, floor: c.floor, cluster: c.cluster, origin: (c.origin_x, c.origin_z), cuts, shapes, vanilla_dir })
}

fn gone_table(c: &NavCfg) -> HashMap<(i32, i32), [Vec<u8>; 2]> {
    let n = (jc3_nav::tile::TILE / c.step).round_ties_even() as usize;
    let nn = n * n;
    let mut out = HashMap::new();
    let tiles = unsafe { slice(c.gone_tiles, c.n_gone * 2) };
    let data = unsafe { slice(c.gone, c.n_gone * 2 * nn as i64) };
    for (k, t) in tiles.chunks(2).enumerate() {
        out.insert((t[0], t[1]), [data[2 * k * nn..(2 * k + 1) * nn].to_vec(), data[(2 * k + 1) * nn..(2 * k + 2) * nn].to_vec()]);
    }
    out
}

fn cliffs_of<'a>(c: &NavCfg, table: &'a HashMap<(i32, i32), [Vec<u8>; 2]>) -> Cliffs<'a> {
    if c.cliffs != 0 {
        Cliffs::Refuse
    } else if !table.is_empty() {
        Cliffs::Table(table)
    } else {
        Cliffs::None
    }
}

/// Phase 1 over `n` tiles (`tiles`: n x 2 int32, x then z) with `jobs` threads. `status`: n int32.
#[no_mangle]
pub unsafe extern "C" fn jc3_nav_exists(cfg: *const NavCfg, h: *const HHandle, tiles: *const i32, n: i64, jobs: i32, status: *mut i32) -> i32 {
    guard(|| {
        let c = &*cfg;
        let nc = config(c)?;
        let s = (*h).sampler()?;
        let tl: Vec<(i32, i32)> = std::slice::from_raw_parts(tiles, 2 * n as usize).chunks(2).map(|t| (t[0], t[1])).collect();
        let out = std::slice::from_raw_parts_mut(status, n as usize);
        let mut first: Option<String> = None;
        let table = gone_table(c);
        for (k, r) in exists_all(&nc, &s, cliffs_of(c, &table), &tl, jobs.max(1) as usize).into_iter().enumerate() {
            out[k] = match r {
                Ok(b) => b as i32,
                Err(e) => {
                    first.get_or_insert_with(|| format!("{}_{}: {e}", tl[k].0, tl[k].1));
                    e.code()
                }
            };
        }
        if let Some(m) = first {
            set_error(m);
        }
        Ok(())
    })
}

/// Phase 2 over `n` tiles: tile `k` has `nb_count[k]` existing neighbours, taken in order from `nb` (pairs of int32). The files go to `out_dir/<x>_<z>.navmeshc`. `stats`: n x 5
/// int64 (terrain faces, vanilla faces, vertices, clusters, bytes), the numbers of the log line.
#[no_mangle]
#[allow(clippy::too_many_arguments)]
pub unsafe extern "C" fn jc3_nav_write(
    cfg: *const NavCfg,
    h: *const HHandle,
    tiles: *const i32,
    nb_count: *const i32,
    nb: *const i32,
    n: i64,
    jobs: i32,
    out_dir: *const c_char,
    status: *mut i32,
    stats: *mut i64,
) -> i32 {
    guard(|| {
        let c = &*cfg;
        let nc = config(c)?;
        let s = (*h).sampler()?;
        let dir = CStr::from_ptr(out_dir).to_str().map_err(|_| KernelError::BadInput("out_dir is not UTF-8".into()))?;
        let n = n as usize;
        let (tl, counts) = (std::slice::from_raw_parts(tiles, 2 * n), std::slice::from_raw_parts(nb_count, n));
        let total: usize = counts.iter().map(|&k| k as usize).sum();
        let nbs = std::slice::from_raw_parts(nb, 2 * total);
        let mut at = 0;
        let mut jw = Vec::with_capacity(n);
        for k in 0..n {
            let list: Vec<(i32, i32)> = nbs[2 * at..2 * (at + counts[k] as usize)].chunks(2).map(|t| (t[0], t[1])).collect();
            at += counts[k] as usize;
            jw.push(((tl[2 * k], tl[2 * k + 1]), list));
        }
        let (out, st) = (std::slice::from_raw_parts_mut(status, n), std::slice::from_raw_parts_mut(stats, 5 * n));
        let mut first: Option<String> = None;
        let table = gone_table(c);
        for (k, r) in write_tiles_to(&nc, &s, cliffs_of(c, &table), &jw, jobs.max(1) as usize, Path::new(dir)).into_iter().enumerate() {
            match r {
                Ok(t) => {
                    out[k] = 0;
                    st[5 * k..5 * k + 5].copy_from_slice(&t.stats);
                }
                Err(e) => {
                    first.get_or_insert_with(|| format!("{}_{}: {e}", jw[k].0 .0, jw[k].0 .1));
                    out[k] = e.code();
                }
            }
        }
        if let Some(m) = first {
            set_error(m);
        }
        Ok(())
    })
}

/// The footprint cuts of one call: `n` footprints (`cuts`: n x 5, null for no rectangles at all) with their shapes.
unsafe fn cuts_of(n: i64, cuts: *const f64, shapes: &ShapesIn) -> Vec<Cut> {
    let n = n.max(0) as usize;
    let rows: Vec<[f64; 5]> = slice(cuts, n as i64 * 5).chunks(5).map(|r| [r[0], r[1], r[2], r[3], r[4]]).collect();
    if shapes.kind.is_null() {
        return rows.iter().map(|&r| Cut::Rect(rect_corners(r))).collect();
    }
    shapes_of(n, &rows, shapes)
}

/// `navmesh_gen.settle_cuts`' test: for each footprint its window of the lattice (`ranges`: n x 4 int64, i0, j0, ni, nj; ni < 0 for an absorbed one) and the heights of all windows one
/// after another; `bad` (n bytes) is set for every cut the cutter refuses somewhere.
#[no_mangle]
#[allow(clippy::too_many_arguments)]
pub unsafe extern "C" fn jc3_nav_cut_check(
    n: i64,
    cuts: *const f64,
    shapes: *const ShapesIn,
    ox: f64,
    oz: f64,
    step: f64,
    max_slope: f64,
    floor: f64,
    ranges: *const i64,
    heights: *const f64,
    bad: *mut u8,
) -> i32 {
    guard(|| {
        let list = cuts_of(n, cuts, &*shapes);
        let r = slice(ranges, n * 4);
        let (mut grids, mut at) = (Vec::with_capacity(n as usize), 0usize);
        let mut total = 0usize;
        for g in r.chunks(4) {
            if g[2] >= 0 {
                total += (g[2] as usize + 1) * (g[3] as usize + 1);
            }
        }
        let y = slice(heights, total as i64);
        for g in r.chunks(4) {
            grids.push(if g[2] < 0 {
                None
            } else {
                let (ni, nj) = (g[2] as usize, g[3] as usize);
                let m = (ni + 1) * (nj + 1);
                let w = &y[at..at + m];
                at += m;
                Some(CutGrid { i0: g[0], j0: g[1], ni, nj, y: w })
            });
        }
        let out = cut_failures(&list, &grids, (ox, oz), step, max_slope, floor);
        for (k, b) in out.into_iter().enumerate() {
            *bad.add(k) = b as u8;
        }
        Ok(())
    })
}

/// `navmesh_gen.terrain_polys` over heights the caller computed (a height field that is not the kernels' sampler, the tests): `*out` holds, in `jc3_done_get` 0, the vertex count (u64), the
/// vertices (f64 x 3), the polygon count (u64), `start` (u32 x polygons + 1), the indices (u32 x start[last]), and the grid quad per polygon (i32 x 2). Refused: code 2 with the kernel's text.
#[no_mangle]
#[allow(clippy::too_many_arguments)]
pub unsafe extern "C" fn jc3_nav_polys(
    n: i64,
    cuts: *const f64,
    shapes: *const ShapesIn,
    step: f64,
    max_slope: f64,
    floor: f64,
    ox: f64,
    oz: f64,
    x: i32,
    z: i32,
    heights: *const f64,
    gone: *const u8,
    out: *mut *mut Done,
) -> i32 {
    guard(|| {
        let list = cuts_of(n, cuts, &*shapes);
        let g = (jc3_nav::tile::TILE / step).round_ties_even() as i64;
        let y = slice(heights, (g + 1) * (g + 1));
        let gone = if gone.is_null() { None } else { Some([slice(gone, g * g), slice(gone.add((g * g) as usize), g * g)]) };
        let inp = PolyInput { step, max_slope, rects: &list, floor, origin: (ox, oz), x, z, y, gone };
        let t = terrain_polys(&inp, false)?;
        let mut b: Vec<u8> = Vec::new();
        b.extend_from_slice(&(t.verts.len() as u64).to_le_bytes());
        for v in &t.verts {
            b.extend_from_slice(bytemuck::cast_slice(v));
        }
        b.extend_from_slice(&(t.polys.len() as u64).to_le_bytes());
        b.extend_from_slice(bytemuck::cast_slice(&t.polys.start));
        b.extend_from_slice(bytemuck::cast_slice(&t.polys.idx));
        for (i, j) in &t.quad_of {
            b.extend_from_slice(&i.to_le_bytes());
            b.extend_from_slice(&j.to_le_bytes());
        }
        *out = Box::into_raw(Box::new(Done::of_bytes(b, 0)));
        Ok(())
    })
}

/// `navmesh_gen.subtract_rects` on one triangle (`tri`: 3 x 2 float64, ccw) and all of the `n` cuts: `*out` in `jc3_done_get` 0 is the triangle count (i64, -1: untouched) and the triangles
/// (f64 x 6). Refused: code 2 with the kernel's text (`cut_selftest`).
#[no_mangle]
pub unsafe extern "C" fn jc3_nav_cut_tri(n: i64, cuts: *const f64, shapes: *const ShapesIn, tri: *const f64, out: *mut *mut Done) -> i32 {
    guard(|| {
        let list = cuts_of(n, cuts, &*shapes);
        let t = slice(tri, 6);
        let t3: [KP; 3] = [
            (jc3_nav::polys::Key::G(0, 0), [t[0], t[1]]),
            (jc3_nav::polys::Key::G(1, 0), [t[2], t[3]]),
            (jc3_nav::polys::Key::G(2, 0), [t[4], t[5]]),
        ];
        let ids: Vec<usize> = (0..list.len()).collect();
        let res = subtract_rects(&t3, &list, &ids)?;
        let mut b: Vec<u8> = Vec::new();
        match res {
            None => b.extend_from_slice(&(-1i64).to_le_bytes()),
            Some(tris) => {
                b.extend_from_slice(&(tris.len() as i64).to_le_bytes());
                for t in &tris {
                    for (_, p) in t {
                        b.extend_from_slice(bytemuck::cast_slice(p));
                    }
                }
            }
        }
        *out = Box::into_raw(Box::new(Done::of_bytes(b, 0)));
        Ok(())
    })
}
