//! The game's live preview of a sculpted LOD 9 patch: the build's own mesher (`jc3_mesher::patch_mesh`: the adaptive height-field mesh,
//! then `sculpt_mesh` over this volume as the `Solid`), over the volume's own ground grid. One mesher for live and baked
//! (`build/s3d/board/b-k-eng-one-mesher.md`); the exact patch from the editor's worker (the builder's writer) replaces the preview after a
//! stroke.

use crate::ground::Ground;
use crate::volume::Volume;
use jc3_core::sampler::{Base, Grid, HeightSampler};
use jc3_core::KernelError;
use jc3_mesher::{far_mesh, patch_mesh, Diagonal, Directions, MeshParams, Patch};
use jc3_surface::vert_pos;

/// The mesher's knobs; the defaults are the build's (`terrain_gen.MESH`: budget 2048, tolerance 4 m, vertical directions;
/// `terrain_mesh_adaptive.SLOPE_FROM / SLOPE_TO` 20 and 35 degrees as Python's `math.tan(math.radians(..))`, bit for bit). A build's own
/// values: `preview.json` (`load_preview`).
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct PreviewOpts {
    pub budget: i64,
    pub tol: f64,
    /// 0 vertical, 1 slope, 2 rim.
    pub directions: i32,
    /// tan of the slope where the slope directions start / end.
    pub tan_from: f64,
    pub tan_to: f64,
}

impl Default for PreviewOpts {
    fn default() -> Self {
        PreviewOpts { budget: 2048, tol: 4.0, directions: 0, tan_from: 0.36397023426620234, tan_to: 0.7002075382097097 }
    }
}

/// A patch's control mesh in world metres: quads with corners 00, 10, 01, 11 (triangles (00, 01, 11), (00, 11, 10)), outward.
#[derive(Clone, Debug, Default)]
pub struct PreviewMesh {
    pub pos: Vec<[f64; 3]>,
    pub quads: Vec<[u32; 4]>,
    /// Per quad: 1 = on the sculpted surface (`sculpt_mesh`), 0 = height field.
    pub solid: Vec<u8>,
    /// Per vertex: the mesher's direction (s8, over 127 = `jc3_surface::vert_dir`); per quad: its atlas tile (3 / 5 / 9 / 17). With them the live
    /// converter lays out and solves the texels as the writer does (S3D-ENG, live == baked).
    pub dirs: Vec<[i8; 3]>,
    pub tiles: Vec<u8>,
}

static NO_HF: [f32; 512 * 512] = [0.0; 512 * 512];

/// The build's `HeightSampler` over the volume's ground grid, with the volume as its solid. `flat` holds a flat ground's 2 x 2 grid.
pub fn ground_sampler<'a>(vol: &'a Volume, flat: &'a mut [f32; 4]) -> Result<HeightSampler<'a>, KernelError> {
    let (grid, x0, z0, w, d) = match &vol.ground {
        // (a south-up grid is stored flipped when it is set: `Volume::set_ground_grid`)
        Ground::Grid(g) if g.north_up && g.cols >= 2 && g.rows >= 2 => {
            let (w, d) = ((g.cols - 1) as f64 * g.step, (g.rows - 1) as f64 * g.step);
            (Grid::F32Flipped { data: &g.data, rows: g.rows, cols: g.cols, sea: 0.0 }, g.x0, g.z0, w, d)
        }
        Ground::Flat(h) => {
            *flat = [*h as f32; 4];
            let flat: &'a [f32; 4] = flat;
            (Grid::F32Flipped { data: &flat[..], rows: 2, cols: 2, sea: 0.0 }, -1e6, -1e6, 2e6, 2e6)
        }
        _ => return Err(KernelError::Refused("preview: the ground must be a north-up grid (s3d_ground_grid) or flat".into())),
    };
    Ok(HeightSampler {
        grid,
        x0,
        z0,
        w,
        d,
        fade: 0.0,
        // lowers + no fade: the height is the grid's, never raised to a seabed
        lowers: true,
        base: Base::Seabed,
        hf: &NO_HF,
        maps_x: 0.0,
        maps_z: 0.0,
        folds: None,
        solid: Some(vol),
        view: None,
    })
}

/// Would `patch_preview` make the mesh of the LOD 9 patch with origin (ox, oz) again that it made last, with the same options? Only a volume that keeps its searches
/// knows (`Volume::keep_searches`); false = no, or it cannot tell.
pub fn patch_same(vol: &Volume, ox: f64, oz: f64) -> Result<bool, KernelError> {
    let mut flat = [0f32; 4];
    let h = ground_sampler(vol, &mut flat)?;
    vol.ready_searches();
    Ok(vol.run(|| jc3_mesher::sculpt::same_as_made(&h, vol, ox, oz)))
}

/// Mesh LOD `lod` patch (px, pz) with origin (ox, oz) (world metres) over the volume. The ground must be a grid stored north up (the
/// builder's heightmaps; what `s3d_ground_grid` gets from the game) or flat; a callback ground has no grid to mesh from.
pub fn patch_preview(vol: &Volume, lod: u8, px: i32, pz: i32, ox: f64, oz: f64, o: &PreviewOpts) -> Result<PreviewMesh, KernelError> {
    let dirs = match o.directions {
        0 => Directions::Vertical,
        1 => Directions::Slope,
        2 => Directions::Rim,
        d => return Err(KernelError::BadInput(format!("preview: directions {d}"))),
    };
    if !(o.budget > 0 && o.tol.is_finite() && o.tol > 0.0 && ox.is_finite() && oz.is_finite() && ox.abs() < 1e6 && oz.abs() < 1e6) {
        return Err(KernelError::BadInput("preview: budget, tolerance or origin out of range".into()));
    }
    if !(9..=13).contains(&lod) {
        return Err(KernelError::BadInput(format!("preview: LOD {lod} (9..13)")));
    }
    let mut flat = [0f32; 4];
    let h = ground_sampler(vol, &mut flat)?;
    if !(o.tan_from.is_finite() && o.tan_to.is_finite()) {
        return Err(KernelError::BadInput("preview: slope tangents not finite".into()));
    }
    let params = MeshParams::new(o.budget, o.tol, Diagonal::Best, dirs, o.tan_from, o.tan_to);
    vol.ready_searches();
    // on the volume's own pool (`set_threads`: the game caps the kernel's threads), not rayon's global one
    let cm = if lod == 10 {
        // LOD 10 = the bake's kind 3 (tools/re/native_patch.py `_rungs` / `_pack`): rim directions as vertical, the ring = the LOD 10 pass's grid. No sculpt in
        // it = the bake's grid: no live LOD 10.
        let d10 = if dirs == Directions::Rim { Directions::Vertical } else { dirs };
        let p10 = MeshParams::new(o.budget, o.tol, Diagonal::Best, d10, o.tan_from, o.tan_to);
        vol.run(|| far_mesh(&h, &Patch::new(lod, px, pz, ox, oz), &p10, vol.lod10_grid))?.ok_or_else(|| KernelError::Refused(format!("patch 10_{px}_{pz}: no sculpt quad")))?
    } else {
        vol.run(|| patch_mesh(&h, &Patch::new(lod, px, pz, ox, oz), &params))?
    };
    let pos = cm
        .verts
        .iter()
        .map(|v| {
            let p = vert_pos(v, lod as u32);
            [p[0] + cm.ox, p[1], p[2] + cm.oz]
        })
        .collect();
    let quads = cm.quads.iter().map(|q| q.v).collect();
    let solid = (0..cm.quads.len()).map(|k| cm.solid.get(k).copied().unwrap_or(false) as u8).collect();
    let dirs = cm.verts.iter().map(|v| v.dir).collect();
    let tiles = cm.quads.iter().map(|q| q.tile).collect();
    Ok(PreviewMesh { pos, quads, solid, dirs, tiles })
}

/// The build's own LOD 10 colour as a world grid (`tools/re/terrain_sculpt3d.py` `colour10`: every texel of the build's LOD 10 files at its
/// world X / Z, 4 m cells, row 0 = Z min, RGBA as the file stores it, A = 0) and the rock class's colour. A live LOD 10 texel takes the cell under
/// it, a steep sculpt texel (normal y < 0.7: the bake's rock class) the rock colour, so the live patch shades as the bake's (S3D-ENG).
#[derive(Clone, Debug)]
pub struct Colour10 {
    pub x0: f64,
    pub z0: f64,
    pub step: f64,
    pub cols: usize,
    pub rows: usize,
    pub data: Vec<u32>,
    pub rock: u32,
}

impl Colour10 {
    pub fn colour(&self, x: f64, z: f64, sculpt: bool, ny: f64) -> u32 {
        if sculpt && ny < 0.7 {
            return self.rock;
        }
        let c = (((x - self.x0) / self.step).floor().max(0.0) as usize).min(self.cols - 1);
        let r = (((z - self.z0) / self.step).floor().max(0.0) as usize).min(self.rows - 1);
        self.data[r * self.cols + c]
    }
}

/// Read a build's `preview.json` (`tools/re/terrain_sculpt3d.py preview BUILD OUT`, S3D-B): set the volume's ground to its grid
/// (`ground`: the raw little-endian f32 file, cols, rows, x0, z0, step, north_up, key; a relative path is next to the json) and return
/// its mesher values (`mesh`: budget, tol, directions, diagonal "best", tan_from, tan_to): the exact ones the build's LOD 9 pass used.
pub fn load_preview(vol: &mut Volume, json_path: &std::path::Path) -> Result<PreviewOpts, KernelError> {
    let io = |e: std::io::Error| KernelError::Io(format!("{}: {e}", json_path.display()));
    let text = std::fs::read_to_string(json_path).map_err(io)?;
    let j: serde_json::Value = serde_json::from_str(&text).map_err(|e| KernelError::BadInput(format!("preview.json: {e}")))?;
    let bad = |m: &str| KernelError::BadInput(format!("preview.json: {m}"));
    if j["v"].as_i64() != Some(1) {
        return Err(bad("version is not 1"));
    }
    let g = &j["ground"];
    let num = |v: &serde_json::Value, k: &str| v[k].as_f64().ok_or_else(|| bad(&format!("{k} missing")));
    let (cols, rows) = (num(g, "cols")? as usize, num(g, "rows")? as usize);
    let (x0, z0, step) = (num(g, "x0")?, num(g, "z0")?, num(g, "step")?);
    let north_up = g["north_up"].as_i64().map(|v| v != 0).or(g["north_up"].as_bool()).ok_or_else(|| bad("north_up missing"))?;
    let key = g["key"].as_u64().ok_or_else(|| bad("key missing"))?;
    let rel = g["path"].as_str().ok_or_else(|| bad("path missing"))?;
    let path = json_path.parent().unwrap_or(std::path::Path::new(".")).join(rel);
    let raw = std::fs::read(&path).map_err(|e| KernelError::Io(format!("{}: {e}", path.display())))?;
    if cols < 2 || rows < 2 || cols.checked_mul(rows).and_then(|n| n.checked_mul(4)) != Some(raw.len()) {
        return Err(bad(&format!("{} holds {} bytes, not {cols} x {rows} f32", path.display(), raw.len())));
    }
    let data: Vec<f32> = raw.chunks_exact(4).map(|b| f32::from_le_bytes([b[0], b[1], b[2], b[3]])).collect();
    vol.set_ground_grid(data, cols, rows, x0, z0, step, north_up, key).map_err(|e| bad(&e))?;
    let m = &j["mesh"];
    let directions = match m["directions"].as_str() {
        Some("vertical") => 0,
        Some("slope") => 1,
        Some("rim") => 2,
        o => return Err(bad(&format!("mesh directions {o:?}"))),
    };
    if m["diagonal"].as_str().unwrap_or("best") != "best" {
        return Err(bad("mesh diagonal: only \"best\" (the build's LOD 9 pass)"));
    }
    vol.colour10 = None;
    let c = &j["colour10"];
    if c.is_object() {
        let (cols, rows) = (num(c, "cols")? as usize, num(c, "rows")? as usize);
        let rel = c["path"].as_str().ok_or_else(|| bad("colour10 path missing"))?;
        let path = json_path.parent().unwrap_or(std::path::Path::new(".")).join(rel);
        let raw = std::fs::read(&path).map_err(|e| KernelError::Io(format!("{}: {e}", path.display())))?;
        if cols < 1 || rows < 1 || cols.checked_mul(rows).and_then(|n| n.checked_mul(4)) != Some(raw.len()) {
            return Err(bad(&format!("{} holds {} bytes, not {cols} x {rows} u32", path.display(), raw.len())));
        }
        let step = num(c, "step")?;
        if !(step > 0.0) {
            return Err(bad("colour10 step"));
        }
        let data = raw.chunks_exact(4).map(|b| u32::from_le_bytes([b[0], b[1], b[2], b[3]])).collect();
        let rock = c["rock_rgba"].as_u64().ok_or_else(|| bad("colour10 rock_rgba missing"))? as u32;
        vol.colour10 = Some(Colour10 { x0: num(c, "x0")?, z0: num(c, "z0")?, step, cols, rows, data, rock });
    }
    if let Some(g10) = m["grid_lod10"].as_u64() {
        if !(1..=64).contains(&g10) {
            return Err(bad(&format!("mesh grid_lod10 {g10} (1..64)")));
        }
        vol.lod10_grid = g10 as usize;
    }
    Ok(PreviewOpts { budget: num(m, "budget")? as i64, tol: num(m, "tol")?, directions, tan_from: num(m, "tan_from")?, tan_to: num(m, "tan_to")? })
}
