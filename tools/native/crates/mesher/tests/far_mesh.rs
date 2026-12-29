//! Mesh mode 3 (`jc3_mesher::far_mesh`, S3D far LODs): a LOD 10, 11 or 12 patch a 3D sculpt reaches is the LOD 9 mesher's mesh of the world shrunk, with the LOD
//! grid's own quads in the outer ring where no sculpt is near. On a synthetic hill (LOD 10 patch 0, 0 at x / z 0..1024): a bore keeps its down-facing crown, no
//! vertex is there twice, the ring is exactly `uniform_mesh`'s, every ground T-junction gets a fan (LOD 10 re-quantised vertices: `FAN_RAW_TOL`), the height field
//! stays within the budget. On a plain: an arch on the corner of four patches is open underneath at LOD 10, 11 and 12, neighbours have the same border vertices
//! (with a sculpt on, beside or away from the border, and next to a patch that stays the grid), a sculpt too large for the finer mesh takes the coarser one.

use jc3_core::solid::{Ground, Solid, V3};
use jc3_core::{Base, ControlMesh, ControlVertex, Grid, HeightSampler, KernelError};
use jc3_mesher::{far_mesh, uniform_mesh, Diagonal, Directions, MeshParams, Patch};
use jc3_surface::{fan_polygons, vert_pos};
use std::collections::{BTreeSet, HashSet};

const X0: f64 = -256.0;
const ROWS: usize = 385; // 4 m over 1536 m from (-256, -256)
const GRID: usize = 16; // the LOD 10 pass's grid: 64 m cells
const BUDGET: i64 = 1024;

fn hill() -> Vec<f64> {
    let mut v = Vec::with_capacity(ROWS * ROWS);
    for r in 0..ROWS {
        for c in 0..ROWS {
            let (x, z) = (X0 + 4.0 * c as f64, X0 + 4.0 * r as f64);
            let d2 = (x - 512.0).powi(2) + (z - 512.0).powi(2);
            // ripples of 8 m: more relief than the tolerance (1 m, 2 m at 1 : 2), so the patch fills its height-field budget (the budget check then means something)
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
        view: None,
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
    MeshParams::new(BUDGET, 1.0, Diagonal::Best, Directions::Vertical, 20f64.to_radians().tan(), 35f64.to_radians().tan())
}

fn patch() -> Patch {
    Patch::new(10, 0, 0, 0.0, 0.0)
}

fn build(s: &dyn Solid) -> Result<Option<ControlMesh>, KernelError> {
    let (grid, hf) = (hill(), vec![0.0f32; 512 * 512]);
    let h = sampler(&grid, &hf, Some(s));
    far_mesh(&h, &patch(), &params(), GRID)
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
    let cm = build(&INSIDE).expect("kind 3 builds").expect("a sculpt");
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
fn no_vertex_is_there_twice() {
    let cm = build(&INSIDE).expect("kind 3 builds").expect("a sculpt");
    let mut seen: HashSet<ControlVertex> = HashSet::new();
    let twice = cm.verts.iter().filter(|v| !seen.insert(**v)).count();
    assert_eq!(twice, 0, "the mesh and its ring share their vertices");
}

#[test]
fn the_ring_is_the_grid_and_the_budget_holds() {
    let cm = build(&INSIDE).expect("kind 3 builds").expect("a sculpt");
    let (grid, hf) = (hill(), vec![0.0f32; 512 * 512]);
    let h = sampler(&grid, &hf, Some(&INSIDE));
    let g = uniform_mesh(&h, &patch(), GRID, false, params().tan_from, params().tan_to).expect("grid");
    let key = |m: &ControlMesh, k: usize| m.quads[k].v.map(|v| m.verts[v as usize]);
    let want: HashSet<[ControlVertex; 4]> = (0..g.quads.len()).filter(|&k| in_ring(centre(&g, k))).map(|k| key(&g, k)).collect();
    let got: HashSet<[ControlVertex; 4]> = (0..cm.quads.len()).filter(|&k| in_ring(centre(&cm, k))).map(|k| key(&cm, k)).collect();
    assert_eq!(want.len(), 4 * (GRID - 1), "60 ring cells");
    assert_eq!(got, want, "every ring quad is the grid's own, and nothing else lies in the ring");
    let ground = (0..cm.quads.len()).filter(|&k| !cm.solid.get(k).copied().unwrap_or(false) && !in_ring(centre(&cm, k))).count() as i64;
    println!("{ground} height-field quads inside the ring (budget {BUDGET})");
    assert!(ground <= BUDGET && ground > BUDGET / 2, "the terrain fills the budget and keeps it: {ground}");
}

#[test]
fn every_ground_t_junction_has_a_fan() {
    let cm = build(&INSIDE).expect("kind 3 builds").expect("a sculpt");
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
fn a_patch_no_sculpt_reaches_is_the_grid() {
    assert!(build(&Elsewhere).expect("no error").is_none());
}

// ---------------------------------------------------------------- several patches: a plain with ripples, 16 m samples over 16 km around (0, 0)

const PLAIN: usize = 1025;

fn plain() -> Vec<f64> {
    (0..PLAIN * PLAIN).map(|i| (16.0 * (i % PLAIN) as f64, 16.0 * (i / PLAIN) as f64)).map(|(x, z)| 1024.0 + 12.0 * (x / 210.0).sin() * (z / 170.0).sin()).collect()
}

fn on_plain<'a>(grid: &'a [f64], hf: &'a [f32], solid: &'a dyn Solid) -> HeightSampler<'a> {
    HeightSampler { grid: Grid::F64 { data: grid, rows: PLAIN, cols: PLAIN }, x0: -8192.0, z0: -8192.0, w: 16384.0, d: 16384.0, ..sampler(grid, hf, Some(solid)) }
}

/// Rock: an arch along X over (x, z), legs `half` m to each side, `high` m above 1024, `r` m thick around its axis.
#[derive(Clone, Copy)]
struct Arch {
    x: f64,
    z: f64,
    half: f64,
    high: f64,
    r: f64,
}
impl Arch {
    fn rock(&self, p: V3) -> f64 {
        let to = |a: V3, b: V3| {
            let (ab, ap): (V3, V3) = (std::array::from_fn(|c| b[c] - a[c]), std::array::from_fn(|c| p[c] - a[c]));
            let t = ((ap[0] * ab[0] + ap[1] * ab[1] + ap[2] * ab[2]) / (ab[0] * ab[0] + ab[1] * ab[1] + ab[2] * ab[2])).clamp(0.0, 1.0);
            (0..3).map(|c| (ap[c] - ab[c] * t).powi(2)).sum::<f64>().sqrt() - self.r
        };
        let at = |dx: f64, y: f64| [self.x + dx, y, self.z];
        let (h, top) = (self.half, 1024.0 + self.high);
        to(at(-h, 980.0), at(-h, top)).min(to(at(h, 980.0), at(h, top))).min(to(at(-h, top), at(h, top)))
    }
}
impl Solid for Arch {
    fn dist(&self, p: V3, g: &dyn Ground) -> f64 {
        (p[1] - g.ground(p[0], p[2])).min(self.rock(p))
    }
    fn changed(&self, x0: f64, z0: f64, x1: f64, z1: f64) -> bool {
        x1 >= self.x - self.half - self.r && x0 <= self.x + self.half + self.r && z1 >= self.z - self.r && z0 <= self.z + self.r
    }
    fn bounds(&self) -> Option<[f64; 6]> {
        let w = self.half + self.r;
        Some([self.x - w, 980.0 - self.r, self.z - self.r, self.x + w, 1024.0 + self.high + self.r, self.z + self.r])
    }
    fn top(&self, x: f64, z: f64) -> Option<f64> {
        let d = self.r * self.r - (z - self.z).powi(2) - ((x - self.x).abs() - self.half).max(0.0).powi(2);
        (d > 0.0).then(|| 1024.0 + self.high + d.sqrt())
    }
}

/// Patch `lod` with its min corner at (x, z) patches from the origin: the far mesh, or the plain grid where it says so. (mesh, is it the far mesh)
fn far(s: &dyn Solid, ground: &[f64], lod: u8, at: (i32, i32), grid: usize) -> (ControlMesh, bool) {
    let hf = vec![0.0f32; 512 * 512];
    let h = on_plain(ground, &hf, s);
    let size = 512.0 * f64::from(1u32 << (lod - 9));
    let p = Patch::new(lod, at.0 + 8, at.1 + 8, at.0 as f64 * size, at.1 as f64 * size);
    match far_mesh(&h, &p, &params(), grid).unwrap_or_else(|e| panic!("LOD {lod} {at:?}: {e}")) {
        Some(cm) => (cm, true),
        None => (uniform_mesh(&h, &p, grid, false, params().tan_from, params().tan_to).expect("grid"), false),
    }
}

/// The vertices of the sculpt on the mesh's min (`hi` false) or max border along x (`axis` 0) or z (2), as stored (along the border, height); not the ones on the patch's
/// corner, where the LOD 9 mesher may give one patch a second vertex some centimetres off (a sliver's), and not those on the ground: the texels between two
/// patches' ground vertices bring both onto the same ground.
fn sculpt_on_border(cm: &ControlMesh, h: &HeightSampler<'_>, axis: usize, hi: bool) -> BTreeSet<(i32, i32)> {
    let end = |v: f64| jc3_surface::quant_xz(cm.lod as u32, v).unwrap() as i32;
    let (at, ends) = (end(if hi { cm.size } else { 0.0 }), [end(0.0), end(cm.size)]);
    let used: HashSet<u32> = (0..cm.quads.len()).filter(|&k| cm.solid.get(k).copied().unwrap_or(false)).flat_map(|k| cm.quads[k].v).collect();
    used.iter()
        .map(|&i| cm.verts[i as usize])
        .filter(|v| {
            let p = vert_pos(v, cm.lod as u32);
            (p[1] - h.height(p[0] + cm.ox, p[2] + cm.oz)).abs() > 0.5
        })
        .map(|v| if axis == 0 { (v.xr, v.zr, v.yr) } else { (v.zr, v.xr, v.yr) })
        .filter(|v| v.0 == at && !ends.contains(&v.1))
        .map(|v| (v.1, v.2))
        .collect()
}

/// The four patches around the origin, the sculpt's vertices on their borders the same on both sides; also how many those are.
fn around_the_corner(s: &dyn Solid, ground: &[f64], lod: u8, grid: usize) -> (Vec<(ControlMesh, bool)>, usize) {
    let hf = vec![0.0f32; 512 * 512];
    let h = on_plain(ground, &hf, s);
    let four: Vec<_> = [(-1, -1), (0, -1), (-1, 0), (0, 0)].iter().map(|&at| far(s, ground, lod, at, grid)).collect();
    let mut shared = 0;
    for (a, b, axis) in [(0, 1, 0), (2, 3, 0), (0, 2, 2), (1, 3, 2)] {
        let (va, vb) = (sculpt_on_border(&four[a].0, &h, axis, true), sculpt_on_border(&four[b].0, &h, axis, false));
        let odd: Vec<_> = va.symmetric_difference(&vb).collect();
        assert!(odd.is_empty(), "LOD {lod}, grid {grid}: patches {a} ({}) and {b} ({}) differ in {odd:?}", va.len(), vb.len());
        shared += va.len();
    }
    (four, shared)
}

#[test]
fn an_arch_on_the_corner_of_four_patches_is_open_underneath() {
    let ground = plain();
    let hf = vec![0.0f32; 512 * 512];
    for lod in [10u8, 11, 12] {
        let f = f64::from(1u32 << (lod - 9));
        let arch = Arch { x: 9.0, z: -5.0, half: 160.0, high: 130.0, r: 30.0 };
        let (four, shared) = around_the_corner(&arch, &ground, lod, GRID);
        assert!(shared > 20, "LOD {lod}: the borders cut the arch");
        let h = on_plain(&ground, &hf, &arch);
        let (mut solid, mut under, mut worst) = (0, 0, 0.0f64);
        for (cm, is_far) in &four {
            assert!(is_far, "LOD {lod}: the sculpt reaches all four");
            for k in (0..cm.quads.len()).filter(|&k| cm.solid.get(k).copied().unwrap_or(false)) {
                let p = cm.quads[k].v.map(|v| vert_pos(&cm.verts[v as usize], lod as u32)).map(|p| [p[0] + cm.ox, p[1], p[2] + cm.oz]);
                let c: V3 = std::array::from_fn(|i| p.iter().map(|q| q[i]).sum::<f64>() / 4.0);
                worst = worst.max(arch.dist(c, &h).abs());
                solid += 1;
                // engine corners 00, 10, 01, 11, outward (00, 01, 11)
                under += (c[1] > 1100.0 && jc3_surface::cross(jc3_surface::sub(p[2], p[0]), jc3_surface::sub(p[3], p[0]))[1] < 0.0) as usize;
            }
        }
        println!("LOD {lod}: {:?} quads, {solid} on the sculpt, {under} of its underside, at most {worst:.1} m off it", four.iter().map(|c| c.0.quads.len()).collect::<Vec<_>>());
        assert!(under > 20, "LOD {lod}: the span has an underside");
        assert!(worst < 2.5 * f, "LOD {lod}: a quad {worst:.1} m off the rock (a curtain under the arch?)");
    }
}

#[test]
fn neighbours_share_their_border_wherever_the_sculpt_stands() {
    let ground = plain();
    for lod in [10u8, 11, 12] {
        let f = f64::from(1u32 << (lod - 9));
        // on one border, in the ring cell beside it, a mesher's margin away from the ring, far inside
        for (x, z) in [(0.0, 300.0 * f), (40.0 * f, 300.0 * f), (70.0 * f, 300.0 * f), (300.0 * f, 300.0 * f)] {
            let arch = Arch { x, z, half: 30.0, high: 50.0, r: 12.0 };
            let (four, shared) = around_the_corner(&arch, &ground, lod, GRID);
            assert_eq!(shared > 0, x == 0.0, "LOD {lod}: {shared} vertices of the arch at x {x} on a border");
            assert!(four[3].1 && !four[0].1, "LOD {lod}: the arch's patch is a far mesh, the one across the corner the grid");
        }
    }
}

#[test]
fn every_grid_of_the_far_pass() {
    let ground = plain();
    let arch = Arch { x: 9.0, z: -5.0, half: 160.0, high: 130.0, r: 30.0 };
    for grid in [8, 16, 32] {
        around_the_corner(&arch, &ground, 10, grid);
    }
    let hf = vec![0.0f32; 512 * 512];
    let h = on_plain(&ground, &hf, &arch);
    let e = far_mesh(&h, &Patch::new(10, 0, 0, 0.0, 0.0), &params(), 12).expect_err("85 m cells: no whole number of the mesher's quads");
    assert!(e.to_string().contains("grid of 8, 16 or 32"), "{e}");
}

/// Arches of `one` in rows, `step` m apart over -`half`..`half` in x and z.
struct Many {
    one: Arch,
    step: f64,
    half: f64,
}
impl Many {
    fn nearest(&self, x: f64, z: f64) -> Arch {
        let n = |v: f64| (v.clamp(-self.half, self.half) / self.step).round() * self.step;
        Arch { x: n(x), z: n(z), ..self.one }
    }
}
impl Solid for Many {
    fn dist(&self, p: V3, g: &dyn Ground) -> f64 {
        self.nearest(p[0], p[2]).dist(p, g)
    }
    fn changed(&self, x0: f64, z0: f64, x1: f64, z1: f64) -> bool {
        let n = |v: f64| (v.clamp(-self.half, self.half) / self.step).round() as i32;
        let near = |a: f64, b: f64| n(a) - 1..=n(b) + 1;
        let last = n(self.half);
        near(x0, x1).any(|i| near(z0, z1).any(|j| i.abs() <= last && j.abs() <= last && Arch { x: i as f64 * self.step, z: j as f64 * self.step, ..self.one }.changed(x0, z0, x1, z1)))
    }
    fn bounds(&self) -> Option<[f64; 6]> {
        let w = self.half + self.step / 2.0;
        Some([-w, 900.0, -w, w, 1300.0, w])
    }
    fn top(&self, x: f64, z: f64) -> Option<f64> {
        self.nearest(x, z).top(x, z)
    }
}

#[test]
fn a_sculpt_too_large_for_the_fine_mesh_takes_the_coarse_one() {
    let ground = plain();
    let s = Many { one: Arch { x: 0.0, z: 0.0, half: 44.0, high: 90.0, r: 18.0 }, step: 260.0, half: 1300.0 };
    let edge = |cm: &ControlMesh| {
        let mut e: Vec<f64> = (0..cm.quads.len())
            .filter(|&k| cm.solid.get(k).copied().unwrap_or(false))
            .map(|k| cm.quads[k].v.map(|v| vert_pos(&cm.verts[v as usize], cm.lod as u32)))
            .map(|p| jc3_surface::norm3(jc3_surface::sub(p[0], p[3])))
            .collect();
        e.sort_by(f64::total_cmp);
        e[e.len() / 2]
    };
    let (one, _) = far(&Arch { x: 1040.0, z: 1040.0, ..s.one }, &ground, 11, (0, 0), GRID);
    let (all, is_far) = far(&s, &ground, 11, (0, 0), GRID);
    println!("one arch: {} quads, {:.1} m across; many: {} quads, {:.1} m", one.quads.len(), edge(&one), all.quads.len(), edge(&all));
    assert!(is_far && all.quads.len() <= 8192);
    assert!(edge(&all) > 1.6 * edge(&one), "a field of arches is meshed at 1 : 4, one at 1 : 2");
}
