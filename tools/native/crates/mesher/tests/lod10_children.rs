//! Mesh mode 3 (`jc3_mesher::lod10_children_mesh`, S3D far LODs): a LOD 10 patch a 3D sculpt reaches is its four LOD 9 children's sculpted meshes,
//! merged at LOD 10, with its outer ring of grid cells = the LOD 10 grid's own quads. On a synthetic hill (LOD 10 patch 0, 0 at x / z 0..1024):
//! a bore inside the patch keeps its down-facing crown at LOD 10, the children's shared rims are welded (no vertex twice), the ring is exactly
//! `uniform_mesh`'s, every ground T-junction gets a fan (LOD 10 re-quantised vertices: `FAN_RAW_TOL`), each child's height field stays within the
//! budget; a sculpt in the ring and a patch without a sculpt quad are refused (the ladder then builds the grid).

use jc3_core::solid::{Ground, Solid, V3};
use jc3_core::{Base, ControlMesh, ControlVertex, Grid, HeightSampler, KernelError};
use jc3_mesher::{lod10_children_mesh, uniform_mesh, Diagonal, Directions, MeshParams, Patch};
use jc3_surface::{fan_polygons, vert_pos};
use std::collections::HashSet;

const X0: f64 = -256.0;
const ROWS: usize = 385; // 4 m over 1536 m from (-256, -256)
const GRID: usize = 16; // the LOD 10 pass's grid: 64 m cells
const BUDGET: i64 = 512; // the LOD 9 budget / 4, as native_patch gives kind 3

fn hill() -> Vec<f64> {
    let mut v = Vec::with_capacity(ROWS * ROWS);
    for r in 0..ROWS {
        for c in 0..ROWS {
            let (x, z) = (X0 + 4.0 * c as f64, X0 + 4.0 * r as f64);
            let d2 = (x - 512.0).powi(2) + (z - 512.0).powi(2);
            // ripples of 8 m: more relief than the 4 m tolerance, so each child fills its height-field budget (the budget check then means something)
            v.push(1024.0 + 60.0 * (-d2 / (2.0 * 140.0 * 140.0)).exp() + 8.0 * (x / 23.0).sin() * (z / 29.0).sin());
        }
    }
    v
}

fn sampler<'a>(grid: &'a [f64], hf: &'a [f32], solid: Option<&'a dyn Solid>) -> HeightSampler<'a> {
    HeightSampler {
        grid: Grid::F64 { data: grid, rows: ROWS, cols: ROWS },
        x0: X0,
        z0: X0,
        w: 1536.0,
        d: 1536.0,
        fade: 0.0,
        lowers: true,
        base: Base::Seabed,
        hf,
        maps_x: 0.0,
        maps_z: 0.0,
        folds: None,
        solid,
    }
}

/// Air = above the ground or in a capsule bore along X (radius 6 at y, z = `z`, x = `xa`..`xb`).
struct Bore {
    xa: f64,
    xb: f64,
    y: f64,
    z: f64,
}
impl Bore {
    fn d(&self, p: V3) -> f64 {
        let cx = p[0].clamp(self.xa, self.xb);
        6.0 - ((p[0] - cx).powi(2) + (p[1] - self.y).powi(2) + (p[2] - self.z).powi(2)).sqrt()
    }
}
impl Solid for Bore {
    fn dist(&self, p: V3, g: &dyn Ground) -> f64 {
        (p[1] - g.ground(p[0], p[2])).max(self.d(p))
    }
    fn changed(&self, x0: f64, z0: f64, x1: f64, z1: f64) -> bool {
        x1 >= self.xa - 8.0 && x0 <= self.xb + 8.0 && z1 >= self.z - 8.0 && z0 <= self.z + 8.0
    }
    fn bounds(&self) -> Option<[f64; 6]> {
        Some([self.xa - 8.0, self.y - 8.0, self.z - 8.0, self.xb + 8.0, self.y + 8.0, self.z + 8.0])
    }
}

/// No sculpt at all inside the patch (the sculpt's reach box touches it, nothing changes in it).
struct Elsewhere;
impl Solid for Elsewhere {
    fn dist(&self, p: V3, g: &dyn Ground) -> f64 {
        p[1] - g.ground(p[0], p[2])
    }
    fn changed(&self, _: f64, _: f64, _: f64, _: f64) -> bool {
        false
    }
    fn bounds(&self) -> Option<[f64; 6]> {
        Some([5000.0, 0.0, 5000.0, 5010.0, 10.0, 5010.0])
    }
}

fn params() -> MeshParams {
    MeshParams::new(BUDGET, 4.0, Diagonal::Best, Directions::Vertical, 20f64.to_radians().tan(), 35f64.to_radians().tan())
}

fn patch() -> Patch {
    Patch::new(10, 0, 0, 0.0, 0.0)
}

fn build(s: &dyn Solid) -> Result<ControlMesh, KernelError> {
    let (grid, hf) = (hill(), vec![0.0f32; 512 * 512]);
    let h = sampler(&grid, &hf, Some(s));
    lod10_children_mesh(&h, &patch(), &params(), GRID)
}

fn centre(cm: &ControlMesh, k: usize) -> [f64; 3] {
    let p: Vec<[f64; 3]> = cm.quads[k].v.iter().map(|&v| vert_pos(&cm.verts[v as usize], cm.lod as u32)).collect();
    [(p[0][0] + p[1][0] + p[2][0] + p[3][0]) / 4.0, 0.0, (p[0][2] + p[1][2] + p[2][2] + p[3][2]) / 4.0]
}

fn in_ring(c: [f64; 3]) -> bool {
    let q = 1024.0 / GRID as f64;
    let (i, j) = ((c[0] / q).floor() as i64, (c[2] / q).floor() as i64);
    i <= 0 || j <= 0 || i >= GRID as i64 - 1 || j >= GRID as i64 - 1
}

const INSIDE: Bore = Bore { xa: 380.0, xb: 640.0, y: 1050.0, z: 520.0 };

#[test]
fn a_bore_inside_the_patch_keeps_its_crown_at_lod_10() {
    let cm = build(&INSIDE).expect("kind 3 builds");
    assert_eq!(cm.lod, 10);
    let solid = (0..cm.quads.len()).filter(|&k| cm.solid.get(k).copied().unwrap_or(false)).count();
    let down = cm
        .quads
        .iter()
        .filter(|q| {
            let p: Vec<V3> = q.v.iter().map(|&v| vert_pos(&cm.verts[v as usize], 10)).collect();
            jc3_surface::cross(jc3_surface::sub(p[2], p[0]), jc3_surface::sub(p[3], p[0]))[1] < -0.5
        })
        .count();
    println!("{} quads, {solid} on the sculpt, {down} facing down", cm.quads.len());
    assert!(solid > 0 && down > 10, "the bore's crown is in the LOD 10 mesh");
}

#[test]
fn the_children_rims_are_welded() {
    let cm = build(&INSIDE).expect("kind 3 builds");
    let mut seen: HashSet<ControlVertex> = HashSet::new();
    let twice = cm.verts.iter().filter(|v| !seen.insert(**v)).count();
    assert_eq!(twice, 0, "a vertex of two children is one vertex");
    // the seams x = 512 and z = 512 are inside the merged patch: some quads on each side use the same seam vertices
    let raw512 = jc3_surface::quant_xz(10, 512.0).unwrap() as i32;
    let on_seam: HashSet<u32> = (0..cm.verts.len() as u32).filter(|&i| cm.verts[i as usize].xr == raw512).collect();
    let (mut west, mut east) = (HashSet::new(), HashSet::new());
    for k in 0..cm.quads.len() {
        let c = centre(&cm, k);
        for &v in &cm.quads[k].v {
            if on_seam.contains(&v) {
                if c[0] < 512.0 { west.insert(v) } else { east.insert(v) };
            }
        }
    }
    assert!(west.intersection(&east).count() > 8, "both children use the shared x = 512 seam vertices");
}

#[test]
fn the_ring_is_the_grid_and_the_budget_holds() {
    let cm = build(&INSIDE).expect("kind 3 builds");
    let (grid, hf) = (hill(), vec![0.0f32; 512 * 512]);
    let h = sampler(&grid, &hf, Some(&INSIDE));
    let g = uniform_mesh(&h, &patch(), GRID, false, params().tan_from, params().tan_to).expect("grid");
    let key = |m: &ControlMesh, k: usize| m.quads[k].v.map(|v| m.verts[v as usize]);
    let want: HashSet<[ControlVertex; 4]> = (0..g.quads.len()).filter(|&k| in_ring(centre(&g, k))).map(|k| key(&g, k)).collect();
    let got: HashSet<[ControlVertex; 4]> = (0..cm.quads.len()).filter(|&k| in_ring(centre(&cm, k))).map(|k| key(&cm, k)).collect();
    assert_eq!(want.len(), 4 * (GRID - 1), "60 ring cells");
    assert_eq!(got, want, "every ring quad is the grid's own, and nothing else lies in the ring");
    let mut most = 0;
    for (cx, cz) in [(0.0, 0.0), (512.0, 0.0), (0.0, 512.0), (512.0, 512.0)] {
        let ground = (0..cm.quads.len())
            .filter(|&k| !cm.solid.get(k).copied().unwrap_or(false) && !in_ring(centre(&cm, k)))
            .filter(|&k| {
                let c = centre(&cm, k);
                c[0] >= cx && c[0] < cx + 512.0 && c[2] >= cz && c[2] < cz + 512.0
            })
            .count();
        assert!(ground as i64 <= BUDGET, "child at ({cx}, {cz}): {ground} height-field quads over the budget {BUDGET}");
        most = most.max(ground);
    }
    println!("most height-field quads in a child: {most} (budget {BUDGET})");
    assert!(most as i64 > BUDGET / 2, "the terrain fills the budget: {most}");
}

#[test]
fn every_ground_t_junction_has_a_fan() {
    let cm = build(&INSIDE).expect("kind 3 builds");
    let fans = fan_polygons(&cm);
    let lod = cm.lod as u32;
    let far_from_bore = |c: [f64; 3]| c[0] < INSIDE.xa - 40.0 || c[0] > INSIDE.xb + 40.0 || (c[2] - INSIDE.z).abs() > 40.0;
    let ground: Vec<usize> = (0..cm.quads.len()).filter(|&k| !cm.solid.get(k).copied().unwrap_or(false) && far_from_bore(centre(&cm, k))).collect();
    let used: HashSet<u32> = ground.iter().flat_map(|&k| cm.quads[k].v).collect();
    let mut open = 0;
    for &k in &ground {
        let c = cm.quads[k].v.map(|v| cm.verts[v as usize]);
        let mut t = false;
        for (a, b) in [(0, 1), (0, 2), (1, 3), (2, 3)] {
            let (pa, pb) = (c[a], c[b]);
            for &i in &used {
                let v = cm.verts[i as usize];
                let inside = if pa.xr == pb.xr && v.xr == pa.xr {
                    v.zr > pa.zr.min(pb.zr) && v.zr < pa.zr.max(pb.zr)
                } else if pa.zr == pb.zr && v.zr == pa.zr {
                    v.xr > pa.xr.min(pb.xr) && v.xr < pa.xr.max(pb.xr)
                } else {
                    false
                };
                t |= inside;
            }
        }
        if t && fans[k].is_none() {
            open += 1;
            let p = vert_pos(&c[0], lod);
            if open < 5 {
                println!("open T-junction: quad {k} at ({:.1}, {:.1})", p[0], p[2]);
            }
        }
    }
    assert_eq!(open, 0, "ground quads with a T vertex and no fan (a crack where LOD 10 draws them flat)");
}

#[test]
fn a_sculpt_in_the_ring_keeps_the_grid() {
    // an underground cavity at x 20..200 (the west ring cells are x 0..64)
    let e = build(&Bore { xa: 20.0, xb: 200.0, y: 1010.0, z: 520.0 }).expect_err("refused");
    assert!(e.to_string().contains("rim ring"), "{e}");
}

#[test]
fn a_patch_without_a_sculpt_quad_keeps_the_grid() {
    let e = build(&Elsewhere).expect_err("refused");
    assert!(e.to_string().contains("no sculpt quad"), "{e}");
}
