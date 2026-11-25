//! `uniform_mesh(H, px, pz, grid, directions, lod)` (terrain_mesh_adaptive.py): the uniform G x G grid of `terrain_gen.build_patch` (same raw vertices, same 00-11 diagonal,
//! 17-texel tiles, one quad per group and bucket) as a `ControlMesh`, for `terrain.directions "slope"` on a uniform layer.

use crate::adaptive::Patch;
use crate::consts::TILE_UNIFORM;
use crate::error::{Guard, MesherError};
use crate::lattice::yraw;
use jc3_core::{ControlMesh, ControlQuad, ControlVertex, HeightSampler};
use jc3_surface::{slope_dirs, xz_pack};
use std::collections::HashMap;

/// `slope`: `directions == "slope"` (any other word is vertical, as in Python). `tan_from` / `tan_to` as in `MeshParams`. LOD 9 only: the patch is not an adaptive one, but
/// the writers (`write_mesh`, RS-3) take LOD 9 meshes only, and nothing else is proved here.
pub fn uniform_mesh(h: &HeightSampler<'_>, patch: &Patch, grid: usize, slope: bool, tan_from: f64, tan_to: f64) -> Result<ControlMesh, MesherError> {
    if patch.id.lod != 9 && patch.id.lod != 10 {
        return Err(MesherError::new(Guard::NotLod9, "uniform_mesh: LOD 9 or 10 only (10: the rim ring of a sculpted LOD 10 patch)"));
    }
    if grid < 1 {
        return Err(MesherError::new(Guard::BadGrid, format!("uniform_mesh: grid {grid}")));
    }
    let size = patch.id.size();
    let (off, rng, div) = xz_pack(patch.id.lod as u32);
    let q = size / grid as f64;
    let raws: Vec<i64> = (0..=grid).map(|i| ((i as f64 * q - off) * div / rng).round_ties_even() as i64).collect();
    let lx: Vec<f64> = raws.iter().map(|&r| r as f64 * rng / div + off).collect();
    let m = grid + 1;
    let mut gx = Vec::with_capacity(m * m);
    let mut gz = Vec::with_capacity(m * m);
    for j in 0..m {
        for i in 0..m {
            gx.push(lx[i] + patch.ox);
            gz.push(lx[j] + patch.oz);
        }
    }
    let yr: Vec<i64> = gx.iter().zip(&gz).map(|(&x, &z)| yraw(h.height(x, z))).collect();
    let mut dirs = vec![[0i8, 127, 0]; m * m];
    if slope {
        slope_dirs(h, &gx, &gz, tan_from, tan_to, &mut dirs);
    }
    let mut mesh = ControlMesh { lod: patch.id.lod, px: patch.id.px, pz: patch.id.pz, size, ox: patch.ox, oz: patch.oz, ..Default::default() };
    let mut vid: HashMap<(i32, i32, i32, [i8; 3]), u32> = HashMap::new();
    for j in 0..grid {
        for i in 0..grid {
            let corner = [(0, 0), (1, 0), (0, 1), (1, 1)];
            let mut v = [0u32; 4];
            let mut param = [[0.0; 2]; 4];
            for (k, &(a, b)) in corner.iter().enumerate() {
                let p = (j + b) * m + i + a;
                let key = (raws[i + a] as i32, yr[p] as i32, raws[j + b] as i32, dirs[p]);
                v[k] = *vid.entry(key).or_insert_with(|| {
                    mesh.verts.push(ControlVertex { xr: key.0, yr: key.1, zr: key.2, dir: key.3 });
                    (mesh.verts.len() - 1) as u32
                });
                param[k] = [gx[p], gz[p]];
            }
            mesh.quads.push(ControlQuad { v, tile: TILE_UNIFORM, cells: vec![(i as i32, j as i32, 0)], leaf: (i as i32, j as i32, 0), param });
            mesh.groups.push(((mesh.quads.len() - 1) as u32, None));
        }
    }
    Ok(mesh)
}
