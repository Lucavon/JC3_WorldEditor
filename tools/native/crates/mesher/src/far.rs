//! The LOD 10, 11 and 12 control mesh of a patch a 3D sculpt reaches (S3D far LODs, kern mesh kind 3): the one LOD 9 mesher (`patch_mesh`) on the world shrunk to
//! 1 : f, re-quantised at the patch's LOD, the outer ring of the LOD's grid cells replaced by the grid's own quads where no sculpt is near. One implementation for the
//! bake (`jc3kern` mode 3) and the game's live preview (`jc3_sculpt3d::preview`, LOD 10).
//!
//! **Detail** (`shrinks`). LOD 10 is one LOD 9 patch of the world at 1 : 2, cells of 8 m: it holds whatever the four LOD 9 patches under it hold (a patch has 8,192 quads
//! at every LOD). LOD 11 and 12 are four of them, at 1 : 2 and 1 : 4, or rods and thin arches 12 m thick would break up (cells of 8 and 16 m); a sculpt too large
//! for that takes the patch as one, at 1 : 4 and 1 : 8.
//!
//! **Borders.** A patch no sculpt reaches is the plain grid, so the ring keeps the grid's lattice and both sides sample the same points. Where a sculpt is near a
//! border the grid would draw a curtain through it: there the ring cells keep the sculpted mesh, whose rim both patches build alike from world data (the LOD 9
//! rule: `rim_cuts`, the sculpt's border vertices). Which cells: `kept`, from the world alone, so the patches that share a cell's border always agree. (Two patches of
//! LOD 11 or 12 at different scales meet with gaps of a few metres across the sculpt; at LOD 10 there is one scale.)
//!
//! A cliff fold is the ground's column top here, as in the grid patches around.

use crate::sculpt::{self, MAX_PATCH_QUADS, SCULPT_BUDGET};
use crate::{patch_mesh, uniform_mesh, MeshParams, Patch};
use jc3_core::solid::{Shrunk, Solid};
use jc3_core::{ControlMesh, ControlVertex, HeightSampler, KernelError};
use jc3_surface::{dequant_xz, dequant_y, quant_xz, quant_y};
use std::collections::HashMap;

/// The largest quad of a LOD 9 patch (m) and its patch in them: a cell of the ring must be a whole number of them for the two meshes to meet there.
const ROOT: usize = 32;
const ROOTS: usize = 16;
/// A quarter's height field keeps at least this many quads.
const MIN_BUDGET: i64 = 256;

/// The patch at 1 : `f` in `n` x `n` LOD 9 patches.
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct Shrink {
    pub f: f64,
    pub n: i32,
}

/// The ways to mesh a sculpted patch of LOD 10 .. 12, the first that fits its quads is taken.
pub fn shrinks(lod: u8) -> &'static [Shrink] {
    match lod {
        10 => &[Shrink { f: 2.0, n: 1 }],
        11 => &[Shrink { f: 2.0, n: 2 }, Shrink { f: 4.0, n: 1 }],
        12 => &[Shrink { f: 4.0, n: 2 }, Shrink { f: 8.0, n: 1 }],
        _ => &[],
    }
}

/// Mesh mode 3's control mesh of a LOD 10 .. 12 `patch`, over `mp.budget` quads of height field (`MeshParams` of a LOD 9 patch). None: no sculpt shows in this patch or on
/// its borders, the plain `grid` x `grid` patch is right. Refused (the ladder then builds the grid): what the LOD 9 mesher refuses at every scale, or a grid whose
/// cells its quads do not fit.
pub fn far_mesh(hs: &HeightSampler<'_>, patch: &Patch, mp: &MeshParams, grid: usize) -> Result<Option<ControlMesh>, KernelError> {
    let id = patch.id;
    let ways = shrinks(id.lod);
    if ways.is_empty() {
        return Err(KernelError::BadInput(format!("mesh mode 3 is for LOD 10 to 12, not {}", id.lod)));
    }
    let Some(solid) = hs.solid else { return Ok(None) };
    if ![8, 16, 32].contains(&grid) {
        return Err(KernelError::Refused(format!("patch {}_{}_{}: a 3D sculpt needs a grid of 8, 16 or 32 cells, not {grid}", id.lod, id.px, id.pz)));
    }
    // the ring's cells: the grid's, two by two of a 32-cell grid (its cell is half a quad of a patch meshed as one)
    let g = grid.min(ROOTS);
    let Some(keep) = kept(solid, patch, g) else { return Ok(None) };
    let mut said = Vec::new();
    for w in ways {
        match far_at(hs, solid, patch, mp, grid, &keep, w) {
            Err(KernelError::Refused(m)) => said.push(m),
            r => return r,
        }
    }
    Err(KernelError::Refused(said.join("; ")))
}

fn far_at(hs: &HeightSampler<'_>, solid: &dyn Solid, patch: &Patch, mp: &MeshParams, grid: usize, keep: &[bool], w: &Shrink) -> Result<Option<ControlMesh>, KernelError> {
    let (id, f) = (patch.id, w.f);
    let refused = |m: String| KernelError::Refused(format!("patch {}_{}_{} at 1 : {f}: {m}", id.lod, id.px, id.pz));
    let small = Shrunk { solid, f };
    let h = hs.shrunk(f, Some(&small));
    let mp = MeshParams { budget: (mp.budget / (w.n * w.n) as i64).max(MIN_BUDGET), ..mp.clone() };
    let mesh = |dx: i32, dz: i32, mp: &MeshParams| {
        let size = (ROOT * ROOTS) as f64;
        let kid = Patch::new(9, id.px * w.n + dx, id.pz * w.n + dz, patch.ox / f + size * dx as f64, patch.oz / f + size * dz as f64);
        patch_mesh(&h, &kid, mp).map_err(|e| if let KernelError::Refused(m) = e { refused(m) } else { e })
    };
    let at: Vec<(i32, i32)> = (0..w.n).flat_map(|dz| (0..w.n).map(move |dx| (dx, dz))).collect();
    let mut kids = at.iter().map(|&(dx, dz)| mesh(dx, dz, &mp)).collect::<Result<Vec<_>, _>>()?;
    let all = kids.iter().map(|k| k.quads.len()).sum::<usize>();
    if all > SCULPT_BUDGET && w.n > 1 {
        // together over the patch's budget: each quarter coarsens to its share (its border vertices stay)
        for (k, &(dx, dz)) in kids.iter_mut().zip(&at) {
            if k.solid.iter().any(|&s| s) {
                *k = mesh(dx, dz, &MeshParams { sculpt_budget: k.quads.len() * SCULPT_BUDGET / all, ..mp.clone() })?;
            }
        }
    }
    if std::env::var_os("JC3_S3D_DEBUG").is_some() {
        let of = |k: &ControlMesh| (k.quads.len(), k.solid.iter().filter(|&&s| s).count());
        eprintln!("patch {}_{}_{} at 1 : {f}: (quads, on the sculpt) {:?}, {all} before a budget", id.lod, id.px, id.pz, kids.iter().map(of).collect::<Vec<_>>());
    }
    let cm = merge(hs, patch, &kids, f)?;
    if !keep.iter().any(|&k| k) && !cm.solid.iter().any(|&s| s) {
        return Ok(None);
    }
    // the rim ring = the LOD's own grid cells, so both sides of a border without a sculpt sample one lattice
    let ring = uniform_mesh(hs, patch, grid, false, mp.tan_from, mp.tan_to)?;
    let cm = stitch_ring(patch, cm, &ring, keep)?;
    if cm.quads.len() > MAX_PATCH_QUADS {
        return Err(refused(format!("{} quads exceed the {MAX_PATCH_QUADS} a patch holds", cm.quads.len())));
    }
    Ok(Some(cm))
}

/// Which of the `g` x `g` cells keep the sculpted mesh although they lie in the outer ring: those with a change near them or near the cells they mirror to across the
/// patch's borders (`sculpt::near` at the LOD's largest shrink, whose margin holds every quad of a sculpt at the finer one too). Asked of the world itself, so the patches
/// of a border ask the same boxes and agree. None: no change near the patch at all. (terrain_gen.py `SCULPT_MARGIN`: how far outside the patch this looks.)
fn kept(world: &dyn Solid, p: &Patch, g: usize) -> Option<Vec<bool>> {
    let size = p.id.size();
    let q = size / g as f64;
    let m = sculpt::FINE * size / (ROOT * ROOTS) as f64;
    let near = |(x0, x1): (f64, f64), (z0, z1): (f64, f64)| world.changed(p.ox + x0 * q - m, p.oz + z0 * q - m, p.ox + x1 * q + m, p.oz + z1 * q + m);
    let n = g as f64;
    if !near((-1.0, n + 1.0), (-1.0, n + 1.0)) {
        return None;
    }
    // the cell's span along one axis, joined with its mirror image where it touches a border
    let span = |i: usize| (if i == 0 { -1.0 } else { i as f64 }, if i + 1 == g { n + 1.0 } else { (i + 1) as f64 });
    Some((0..g * g).map(|k| (k % g, k / g)).map(|(i, j)| ring_cell(i, j, g) && near(span(i), span(j))).collect())
}

fn ring_cell(i: usize, j: usize, g: usize) -> bool {
    i == 0 || j == 0 || i + 1 == g || j + 1 == g
}

/// Two corners of a quad that the LOD's coarser X / Z step (2 to 9 cm) made one get a step of height (6.6 cm) between them again, or the quad would lose an edge. Of a
/// pair the vertex inside the quarter `k` moves; of two on its rim the one that is higher (then further along X, Z) in the quarter's own steps: the same in the
/// quarter or patch beyond. `verts[base..]`: the quarter's vertices in the patch's steps. False: a quad's corners stay one.
fn part_corners(k: &ControlMesh, verts: &mut [ControlVertex], base: u32) -> bool {
    let on_rim = |v: u32| {
        let v = &k.verts[v as usize];
        [v.xr, v.zr].iter().map(|&r| dequant_xz(k.lod as u32, r as u16)).any(|x| x == 0.0 || x == k.size)
    };
    // (a moved vertex may meet another corner of its next quad: again, a few times)
    for _ in 0..4 {
        let mut met = false;
        for q in &k.quads {
            for (i, j) in [(0, 1), (0, 2), (0, 3), (1, 2), (1, 3), (2, 3)] {
                let (a, b) = (q.v[i], q.v[j]);
                let at = |v: u32| verts[(base + v) as usize];
                if a == b {
                    return false;
                }
                if (at(a).xr, at(a).yr, at(a).zr) != (at(b).xr, at(b).yr, at(b).zr) {
                    continue;
                }
                let own = |v: u32| (k.verts[v as usize].yr, k.verts[v as usize].xr, k.verts[v as usize].zr);
                let m = match (on_rim(a), on_rim(b)) {
                    (true, false) => b,
                    (false, true) => a,
                    _ if own(a) > own(b) => a,
                    _ => b,
                };
                verts[(base + m) as usize].yr += 1;
                met = true;
            }
        }
        if !met {
            return true;
        }
    }
    false
}

/// The quarters' control meshes (LOD 9 patches of the world at 1 : `f`) as one mesh of `p`: X / Z re-quantised at the patch's LOD with `quant_xz`, a sculpt vertex's height
/// times `f`, a vertex on the ground at the world's own height as `uniform_mesh` samples it (a height of the shrunk world is stored in steps of `f` x 6.6 cm). The
/// quarters' shared rim vertices become one in `stitch_ring`'s re-index. Quads, groups and the per-quad flags are the quarters' in order; the cull-bucket keys are
/// made unique per quarter (`cells`, `leaf`: i + quarter * 2^20).
fn merge(hs: &HeightSampler<'_>, p: &Patch, kids: &[ControlMesh], f: f64) -> Result<ControlMesh, KernelError> {
    let lod = p.id.lod as u32;
    let refused = |m: &str| KernelError::Refused(format!("patch {}_{}_{}: {m}", p.id.lod, p.id.px, p.id.pz));
    let mut out = ControlMesh { lod: p.id.lod, px: p.id.px, pz: p.id.pz, size: p.id.size(), ox: p.ox, oz: p.oz, ..Default::default() };
    let any_solid = kids.iter().any(|k| !k.solid.is_empty());
    for (c, k) in kids.iter().enumerate() {
        let (kx, kz) = (k.ox * f - p.ox, k.oz * f - p.oz);
        let base_v = out.verts.len() as u32;
        for v in &k.verts {
            let x = dequant_xz(k.lod as u32, v.xr as u16) * f + kx;
            let z = dequant_xz(k.lod as u32, v.zr as u16) * f + kz;
            let (Some(xr), Some(zr)) = (quant_xz(lod, x), quant_xz(lod, z)) else { return Err(refused(&format!("a quarter's vertex outside the LOD {lod} box"))) };
            let y = dequant_y(v.yr as u16) * f;
            let ground = hs.height(dequant_xz(lod, xr) + p.ox, dequant_xz(lod, zr) + p.oz);
            // (half a step of the shrunk height, and what the re-quantised X / Z shift it by on a steep slope)
            let y = if (ground - y).abs() <= 0.05 * f { ground } else { y };
            let yr = quant_y(y).ok_or_else(|| refused("a sculpt vertex outside the height range"))?;
            out.verts.push(ControlVertex { xr: xr as i32, yr: yr as i32, zr: zr as i32, dir: v.dir });
        }
        if !part_corners(k, &mut out.verts, base_v) {
            return Err(refused("a merged quad with a repeated corner"));
        }
        let base = out.quads.len() as u32;
        let tag = (c as i32) << 20;
        for q in &k.quads {
            let mut nq = q.clone();
            nq.v = q.v.map(|v| v + base_v);
            nq.param = q.param.map(|c| c.map(|v| v * f));
            nq.cells = q.cells.iter().map(|&(i, j, n)| (i + tag, j, n)).collect();
            nq.leaf = (q.leaf.0 + tag, q.leaf.1, q.leaf.2);
            out.quads.push(nq);
        }
        out.groups.extend(k.groups.iter().map(|&(a, b)| (a + base, b.map(|b| b + base))));
        if any_solid {
            out.solid.extend((0..k.quads.len()).map(|i| k.is_solid(i)));
        }
    }
    Ok(out)
}

/// Mode 3's rim: every merged quad whose centre lies in a cell of the outer ring that is not `keep` is replaced by the grid's own quads there (`uniform_mesh` =
/// `build_patch`'s raw vertices and 17-texel tiles), so the patch draws its border on the lattice its grid neighbours draw theirs on. A sculpt quad there refuses (`kept`
/// leaves none). Quads, groups and flags are re-indexed.
fn stitch_ring(p: &Patch, cm: ControlMesh, ring: &ControlMesh, keep: &[bool]) -> Result<ControlMesh, KernelError> {
    let g = (keep.len() as f64).sqrt() as usize;
    let q = p.id.size() / g as f64;
    let (ox, oz) = (p.ox, p.oz);
    let in_ring = |param: &[[f64; 2]; 4]| {
        let cell = |c: usize, o: f64| ((param.iter().map(|v| v[c]).sum::<f64>() / 4.0 - o) / q).floor().clamp(0.0, (g - 1) as f64) as usize;
        let (i, j) = (cell(0, ox), cell(1, oz));
        ring_cell(i, j, g) && !keep[j * g + i]
    };
    let mut out = ControlMesh { lod: cm.lod, px: cm.px, pz: cm.pz, size: cm.size, ox: cm.ox, oz: cm.oz, ..Default::default() };
    let has_solid = !cm.solid.is_empty();
    let mut seen: HashMap<ControlVertex, u32> = HashMap::new();
    let mut newk = vec![u32::MAX; cm.quads.len()];
    let push = |out: &mut ControlMesh, seen: &mut HashMap<ControlVertex, u32>, src: &ControlMesh, k: usize, solid: bool| -> u32 {
        let mut nq = src.quads[k].clone();
        for c in 0..4 {
            let v = src.verts[nq.v[c] as usize];
            nq.v[c] = *seen.entry(v).or_insert_with(|| {
                out.verts.push(v);
                (out.verts.len() - 1) as u32
            });
        }
        out.quads.push(nq);
        if has_solid {
            out.solid.push(solid);
        }
        (out.quads.len() - 1) as u32
    };
    for k in 0..cm.quads.len() {
        if in_ring(&cm.quads[k].param) {
            if cm.is_solid(k) {
                return Err(KernelError::Refused(format!("patch {}_{}_{}: a sculpt quad in the rim ring ({q} m cells)", p.id.lod, p.id.px, p.id.pz)));
            }
            continue;
        }
        newk[k] = push(&mut out, &mut seen, &cm, k, cm.is_solid(k));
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
            let nk = push(&mut out, &mut seen, ring, k, false);
            let qd = &mut out.quads[nk as usize];
            qd.cells = qd.cells.iter().map(|&(i, j, n)| (i + tag, j, n)).collect();
            qd.leaf = (qd.leaf.0 + tag, qd.leaf.1, qd.leaf.2);
            out.groups.push((nk, None));
        }
    }
    Ok(out)
}

#[cfg(test)]
mod tests {
    use super::*;
    use jc3_core::ControlQuad;

    /// A LOD 9 mesh of one quad, corners in metres of its patch.
    fn one_quad(c: [[f64; 3]; 4]) -> ControlMesh {
        let v = |p: [f64; 3]| ControlVertex { xr: quant_xz(9, p[0]).unwrap() as i32, yr: quant_y(p[1]).unwrap() as i32, zr: quant_xz(9, p[2]).unwrap() as i32, dir: [0, 127, 0] };
        let q = ControlQuad { v: [0, 1, 2, 3], tile: 3, cells: Default::default(), leaf: (0, 0, 0), param: [[0.0; 2]; 4] };
        ControlMesh { lod: 9, size: 512.0, verts: c.map(v).to_vec(), quads: vec![q], ..Default::default() }
    }

    /// Its vertices as LOD 12 stores them.
    fn at_lod_12(k: &ControlMesh) -> Vec<ControlVertex> {
        let q = |r: i32| quant_xz(12, dequant_xz(9, r as u16)).unwrap() as i32;
        k.verts.iter().map(|v| ControlVertex { xr: q(v.xr), zr: q(v.zr), ..*v }).collect()
    }

    #[test]
    fn corners_that_meet_part_by_a_step_of_height() {
        // the inner one moves, the one on the border stays
        let k = one_quad([[512.0, 1050.0, 100.0], [511.985, 1050.0, 100.0], [512.0, 1050.0, 110.0], [500.0, 1050.0, 110.0]]);
        let was = at_lod_12(&k);
        let mut v = was.clone();
        assert_eq!((v[0].xr, v[0].zr), (v[1].xr, v[1].zr), "1 cm is one step at LOD 12");
        assert!(part_corners(&k, &mut v, 0));
        assert_eq!((v[0], v[1].yr), (was[0], was[1].yr + 1));
        assert_eq!(v[2..], was[2..]);
        // both on the border: the patches on both sides move the same one, whatever its place in the quad
        let (a, b, far) = ([0.0, 1050.0, 100.0], [0.0, 1050.0, 100.012], [0.0, 1050.0, 110.0]);
        let (k, m) = (one_quad([a, b, far, [10.0, 1050.0, 110.0]]), one_quad([b, a, [502.0, 1050.0, 110.0], far].map(|p| if p[0] == 0.0 { [512.0, p[1], p[2]] } else { p })));
        let (mut v, mut w) = (at_lod_12(&k), at_lod_12(&m));
        assert!(part_corners(&k, &mut v, 0) && part_corners(&m, &mut w, 0));
        assert_eq!((v[0].yr, v[1].yr), (w[1].yr, w[0].yr));
        assert_ne!(v[0].yr, v[1].yr);
        // a quad that has a corner twice cannot be parted
        let mut k = one_quad([a, b, far, [10.0, 1050.0, 110.0]]);
        k.quads[0].v[1] = 0;
        let mut v = at_lod_12(&k);
        assert!(!part_corners(&k, &mut v, 0));
    }
}
