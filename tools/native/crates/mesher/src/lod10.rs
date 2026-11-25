//! The LOD 10 control mesh of a patch a 3D sculpt reaches (S3D far LODs, kern mesh kind 3): its four LOD 9 children as `patch_mesh` makes them,
//! merged and re-quantised at LOD 10, the outer ring of the LOD 10 grid's cells replaced by the grid's own quads. One implementation for the bake
//! (`jc3kern` mode 3) and the game's live preview (`jc3_sculpt3d::preview`).

use crate::{patch_mesh, uniform_mesh, MeshParams, Patch};
use jc3_core::{ControlMesh, HeightSampler, KernelError};

/// Mesh mode 3's control mesh: a LOD 10 `patch`'s four LOD 9 children as `patch_mesh` makes them with `mp` (height field + sculpt), merged and
/// re-quantised at LOD 10 (`merge_children`), its outer ring of the `grid` x `grid` cells replaced by the grid's own quads (`stitch_ring`).
/// Refused (the ladder then builds the grid): no sculpt or fold quad in the children; a sculpt or fold quad in the ring.
pub fn lod10_children_mesh(hs: &HeightSampler<'_>, patch: &Patch, mp: &MeshParams, grid: usize) -> Result<ControlMesh, KernelError> {
    let id = patch.id;
    if id.lod != 10 {
        return Err(KernelError::BadInput(format!("mesh mode 3 is for LOD 10, not {}", id.lod)));
    }
    let mut kids = Vec::with_capacity(4);
    for (dx, dz) in [(0i32, 0i32), (1, 0), (0, 1), (1, 1)] {
        let child = Patch::new(9, id.px * 2 + dx, id.pz * 2 + dz, patch.ox + 512.0 * dx as f64, patch.oz + 512.0 * dz as f64);
        kids.push(patch_mesh(hs, &child, mp)?);
    }
    let cm = merge_children(patch, &kids)?;
    if !(0..cm.quads.len()).any(|k| cm.is_fold(k) || cm.solid.get(k).copied().unwrap_or(false)) {
        // the sculpt's reach box touches this patch but no child holds a sculpt quad: today's grid (byte-identical)
        return Err(KernelError::Refused(format!("patch {}_{}_{}: no sculpt quad in the LOD 9 children", id.lod, id.px, id.pz)));
    }
    // the rim ring = the LOD 10 grid's own cells, so both sides of a LOD 10 border sample one lattice
    let ring = uniform_mesh(hs, patch, grid, false, mp.tan_from, mp.tan_to)?;
    stitch_ring(patch, cm, &ring, grid)
}

/// Mesh mode 3: the control meshes of a patch's four LOD 9 children as one mesh of `p` (LOD 10). A vertex keeps its world position (X / Z re-quantised at
/// LOD 10 with `quant_xz`, Y and the direction as they are); the children's shared rim vertices become one in `stitch_ring`'s re-index. Quads, groups and the per-quad flags are the
/// children's in order; the cull-bucket keys are made unique per child (`cells`, `leaf`: i + child * 2^20).
fn merge_children(p: &Patch, kids: &[ControlMesh]) -> Result<ControlMesh, KernelError> {
    use jc3_core::ControlVertex;
    use jc3_surface::{dequant_xz, quant_xz};
    let lod = p.id.lod as u32;
    let mut out = ControlMesh { lod: p.id.lod, px: p.id.px, pz: p.id.pz, size: p.id.size(), ox: p.ox, oz: p.oz, ..Default::default() };
    let any_fold = kids.iter().any(|k| !k.fold.is_empty());
    let any_solid = kids.iter().any(|k| !k.solid.is_empty());
    for (c, k) in kids.iter().enumerate() {
        let (kx, kz) = (k.ox - p.ox, k.oz - p.oz);
        let map: Vec<u32> = k
            .verts
            .iter()
            .map(|v| {
                let x = dequant_xz(k.lod as u32, v.xr as u16) + kx;
                let z = dequant_xz(k.lod as u32, v.zr as u16) + kz;
                let (xr, zr) = match (quant_xz(lod, x), quant_xz(lod, z)) {
                    (Some(a), Some(b)) => (a as i32, b as i32),
                    _ => return Err(KernelError::Refused(format!("patch {}_{}_{}: a child vertex outside the LOD {lod} box", p.id.lod, p.id.px, p.id.pz))),
                };
                out.verts.push(ControlVertex { xr, yr: v.yr, zr, dir: v.dir });
                Ok((out.verts.len() - 1) as u32)
            })
            .collect::<Result<_, _>>()?;
        let base = out.quads.len() as u32;
        let tag = (c as i32) << 20;
        for q in &k.quads {
            let mut nq = q.clone();
            nq.v = [map[q.v[0] as usize], map[q.v[1] as usize], map[q.v[2] as usize], map[q.v[3] as usize]];
            nq.cells = q.cells.iter().map(|&(i, j, n)| (i + tag, j, n)).collect();
            nq.leaf = (q.leaf.0 + tag, q.leaf.1, q.leaf.2);
            if (0..4).any(|i| (i + 1..4).any(|j| nq.v[i] == nq.v[j])) {
                // two LOD 9 vertices closer than the LOD 10 step (2.3 cm) became one (k2-review-eng-lod10.md 3): the grid patch instead
                return Err(KernelError::Refused(format!("patch {}_{}_{}: a merged quad with a repeated corner", p.id.lod, p.id.px, p.id.pz)));
            }
            out.quads.push(nq);
        }
        out.groups.extend(k.groups.iter().map(|&(a, b)| (a + base, b.map(|b| b + base))));
        if any_fold {
            out.fold.extend((0..k.quads.len()).map(|i| k.is_fold(i)));
        }
        if any_solid {
            out.solid.extend((0..k.quads.len()).map(|i| k.solid.get(i).copied().unwrap_or(false)));
        }
    }
    Ok(out)
}

/// Mode 3's rim (k2-review-eng-lod10.md): every merged quad whose centre lies in the outer ring of the LOD 10 grid's cells is replaced by the grid's own
/// quad there (`uniform_mesh` at LOD 10 = `build_patch`'s raw vertices and 17-texel tiles), so the patch draws its border on the lattice its grid
/// neighbours draw theirs on. A sculpt or fold quad in the ring refuses (the ladder falls back to the grid patch). Quads, groups and flags are re-indexed.
fn stitch_ring(p: &Patch, cm: ControlMesh, ring: &ControlMesh, g: usize) -> Result<ControlMesh, KernelError> {
    use jc3_core::ControlVertex;
    use std::collections::HashMap;
    let q = p.id.size() / g as f64;
    let (ox, oz) = (p.ox, p.oz);
    let in_ring = |param: &[[f64; 2]; 4]| {
        let cx = (param.iter().map(|c| c[0]).sum::<f64>() / 4.0 - ox) / q;
        let cz = (param.iter().map(|c| c[1]).sum::<f64>() / 4.0 - oz) / q;
        let (i, j) = (cx.floor() as i64, cz.floor() as i64);
        i <= 0 || j <= 0 || i >= g as i64 - 1 || j >= g as i64 - 1
    };
    let mut out = ControlMesh { lod: cm.lod, px: cm.px, pz: cm.pz, size: cm.size, ox: cm.ox, oz: cm.oz, ..Default::default() };
    let (has_fold, has_solid) = (!cm.fold.is_empty(), !cm.solid.is_empty());
    let mut seen: HashMap<ControlVertex, u32> = HashMap::new();
    let mut newk = vec![u32::MAX; cm.quads.len()];
    let push = |out: &mut ControlMesh, seen: &mut HashMap<ControlVertex, u32>, src: &ControlMesh, k: usize, fold: bool, solid: bool| -> u32 {
        let mut nq = src.quads[k].clone();
        for c in 0..4 {
            let v = src.verts[nq.v[c] as usize];
            nq.v[c] = *seen.entry(v).or_insert_with(|| {
                out.verts.push(v);
                (out.verts.len() - 1) as u32
            });
        }
        out.quads.push(nq);
        if has_fold {
            out.fold.push(fold);
        }
        if has_solid {
            out.solid.push(solid);
        }
        (out.quads.len() - 1) as u32
    };
    for k in 0..cm.quads.len() {
        let (fold, solid) = (cm.is_fold(k), cm.solid.get(k).copied().unwrap_or(false));
        if in_ring(&cm.quads[k].param) {
            if fold || solid {
                return Err(KernelError::Refused(format!("patch {}_{}_{}: a sculpt quad in the LOD 10 rim ring ({q} m cells)", p.id.lod, p.id.px, p.id.pz)));
            }
            continue;
        }
        newk[k] = push(&mut out, &mut seen, &cm, k, fold, solid);
    }
    for &(a, b) in &cm.groups {
        let na = newk[a as usize];
        let nb = b.map(|b| newk[b as usize]).filter(|&v| v != u32::MAX);
        match (na != u32::MAX, nb) {
            (true, nb) => out.groups.push((na, nb)),
            (false, Some(nb)) => out.groups.push((nb, None)),
            _ => {}
        }
    }
    let tag = 4i32 << 20;
    for k in 0..ring.quads.len() {
        if in_ring(&ring.quads[k].param) {
            let nk = push(&mut out, &mut seen, ring, k, false, false);
            let qd = &mut out.quads[nk as usize];
            qd.cells = qd.cells.iter().map(|&(i, j, n)| (i + tag, j, n)).collect();
            qd.leaf = (qd.leaf.0 + tag, qd.leaf.1, qd.leaf.2);
            out.groups.push((nk, None));
        }
    }
    Ok(out)
}
