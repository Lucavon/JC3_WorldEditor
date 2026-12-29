//! The LOD 9 control mesh of one patch with everything the layer carries: the adaptive height-field mesh, then the cliff folds (`fold`), then a 3D
//! sculpt (`sculpt`). The one entry the build (`kern/src/patch.rs`) and the game's live sculpt preview (`jc3_sculpt3d.dll`) both call, so the two
//! mesh a patch alike (`build/s3d/board/b-k-eng-one-mesher.md`).

use crate::{fold, heightfield_mesh, sculpt, MeshParams, Patch};
use jc3_core::{ControlMesh, HeightSampler, KernelError};

/// The step aims a bake tries for a sculpt's long quads, finest first, when the patch's texel atlas refuses the finer (`MeshParams::step_aim` x 1, 1.5,
/// 2, then none = the sphere rule only); just `[aim]` when the aim is off. ONE ladder for the island bake (`kern/src/patch.rs`) and the vanilla fill
/// (`kern/src/vanilla.rs`), with `atlas_refused` deciding when to step down.
pub fn step_aims(aim: Option<f64>) -> Vec<Option<f64>> {
    match aim {
        Some(a) => vec![Some(a), Some(1.5 * a), Some(2.0 * a), None],
        None => vec![None],
    }
}

/// Is `e` a texel atlas that did not fit (the builder's layout: "atlas WxH exceeds the vanilla limits"; the vanilla fill: "does not fit vanilla's atlas")?
pub fn atlas_refused(e: &KernelError) -> bool {
    matches!(e, KernelError::Refused(m) if m.contains("exceeds the vanilla limits") || m.contains("does not fit vanilla's atlas"))
}

/// `heightfield_mesh` over `h`, folded by `h.folds` and sculpted by `h.solid`, refused when either leaves an open edge.
pub fn patch_mesh(h: &HeightSampler<'_>, patch: &Patch, p: &MeshParams) -> Result<ControlMesh, KernelError> {
    let t0 = std::time::Instant::now();
    // (the sculpt's first stage does not need the height-field mesh, and that one runs on one thread: the two at once)
    let (hf, grid) = rayon::join(|| heightfield_mesh(h, patch, p), || h.solid.filter(|_| patch.id.lod == 9).and_then(|s| sculpt::sculpt_grid(h, s, patch.ox, patch.oz)));
    let mut cm = hf?.mesh;
    if std::env::var_os("JC3_S3D_DEBUG").is_some() {
        eprintln!("patch {}_{}_{}: heightfield_mesh {:.1} ms, {} quads", patch.id.lod, patch.id.px, patch.id.pz, t0.elapsed().as_secs_f64() * 1e3, cm.quads.len());
    }
    let id = &patch.id;
    if let Some(f) = h.folds {
        if fold::fold_mesh(&mut cm, h, f)? > 0 {
            let extra = fold::rim_keys(h, f, cm.ox, cm.oz, cm.size);
            let holes = fold::open_edges(&cm, 1e-3, &extra);
            if holes > 0 {
                return Err(KernelError::Refused(format!("patch {}_{}_{}: the folded mesh has {holes} open edges", id.lod, id.px, id.pz)));
            }
        }
    }
    if let Some(s) = h.solid {
        let ss = sculpt::sculpt_mesh_on(&mut cm, h, s, grid, p.step_aim, p.sculpt_budget)?;
        // a stat, not a refusal (S3D-R pass 7b: one vertex past it must not stop the live view or the settle): said with JC3_S3D_DEBUG
        if ss.off_vertices > 0 && std::env::var_os("JC3_S3D_DEBUG").is_some() {
            for (p, d) in &ss.off_where {
                eprintln!("patch {}_{}_{}: a 3D sculpt vertex at ({:.2}, {:.2}, {:.2}) is {} from the sculpted surface (limit {} m, {} m on a patch border)",
                    id.lod, id.px, id.pz, p[0], p[1], p[2], d.map_or("over 8 m".to_string(), |d| format!("{d:.2} m")), sculpt::OFF_FREE, sculpt::OFF_BORDER);
            }
        }
        if ss.quads > 0 {
            let t1 = std::time::Instant::now();
            // (border-cell vertices off their plane are rim points too: S3D-K's border ownership)
            let holes = fold::open_edges(&cm, 1e-3, &ss.rim_extra);
            if std::env::var_os("JC3_S3D_DEBUG").is_some() {
                eprintln!("patch {}_{}_{}: open_edges {:.1} ms; patch_mesh {:.1} ms", id.lod, id.px, id.pz, t1.elapsed().as_secs_f64() * 1e3, t0.elapsed().as_secs_f64() * 1e3);
            }
            if holes > 0 {
                return Err(KernelError::Refused(format!("patch {}_{}_{}: the sculpted mesh has {holes} open edges", id.lod, id.px, id.pz)));
            }
        }
    }
    Ok(cm)
}
