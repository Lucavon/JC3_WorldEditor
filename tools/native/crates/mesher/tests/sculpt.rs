//! S3D bake on a synthetic hill: a tunnel through it (a handle: no fold can make it) and a mushroom overhang beside it. The mesher, the sculpt mesh and the writer run as a
//! patch build runs them; the result must be closed, wound outward, its texels on the solid, and a patch without a sculpt must not change.

use jc3_core::solid::{Ground, Solid, V3};
use jc3_core::{Base, Grid, HeightSampler};
use jc3_mesher::fold::open_edges;
use jc3_mesher::sculpt::sculpt_mesh;
use jc3_mesher::{heightfield_mesh, Diagonal, Directions, MeshParams, Patch};
use jc3_surface::{vert_pos, write_mesh, MeshOpts, TileStore};

const ROWS: usize = 257; // 4 m over 1024 m from (-256, -256)

fn hill() -> Vec<f64> {
    let mut v = Vec::with_capacity(ROWS * ROWS);
    for r in 0..ROWS {
        for c in 0..ROWS {
            let (x, z) = (-256.0 + 4.0 * c as f64, -256.0 + 4.0 * r as f64);
            let d2 = (x - 256.0).powi(2) + (z - 256.0).powi(2);
            v.push(1024.0 + 60.0 * (-d2 / (2.0 * 120.0 * 120.0)).exp());
        }
    }
    v
}

fn sampler<'a>(grid: &'a [f64], hf: &'a [f32], solid: Option<&'a dyn Solid>) -> HeightSampler<'a> {
    HeightSampler {
        grid: Grid::F64 { data: grid, rows: ROWS, cols: ROWS },
        x0: -256.0,
        z0: -256.0,
        w: 1024.0,
        d: 1024.0,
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

/// Air = above the ground, or in a capsule bore along X (y 1040, z 256, radius 6, x 120..392); rock = the ground, or a disk (y 1040..1048, radius 16) on a pillar (radius 6)
/// at (440, 440).
struct Sculpt;
impl Sculpt {
    fn bore(p: V3) -> f64 {
        let cx = p[0].clamp(120.0, 392.0);
        6.0 - ((p[0] - cx).powi(2) + (p[1] - 1040.0).powi(2) + (p[2] - 256.0).powi(2)).sqrt()
    }
    fn mushroom(p: V3) -> f64 {
        let r = ((p[0] - 440.0).powi(2) + (p[2] - 440.0).powi(2)).sqrt();
        let disk = (r - 16.0).max((p[1] - 1044.0).abs() - 4.0);
        let pillar = (r - 6.0).max(p[1] - 1041.0);
        disk.min(pillar) // inside (negative) = rock
    }
}
impl Solid for Sculpt {
    fn dist(&self, p: V3, g: &dyn Ground) -> f64 {
        let air = (p[1] - g.ground(p[0], p[2])).max(Self::bore(p));
        air.min(Self::mushroom(p))
    }
    fn changed(&self, x0: f64, z0: f64, x1: f64, z1: f64) -> bool {
        let b = |a: [f64; 4]| x1 >= a[0] && x0 <= a[2] && z1 >= a[1] && z0 <= a[3];
        b([112.0, 248.0, 400.0, 264.0]) || b([422.0, 422.0, 458.0, 458.0])
    }
    fn bounds(&self) -> Option<[f64; 6]> {
        Some([112.0, 1026.0, 248.0, 458.0, 1050.0, 458.0])
    }
}

fn params() -> MeshParams {
    MeshParams::new(2048, 0.5, Diagonal::Best, Directions::Vertical, 20f64.to_radians().tan(), 35f64.to_radians().tan())
}

#[test]
fn a_tunnel_and_an_overhang_bake_into_a_closed_outward_mesh() {
    let (grid, hf) = (hill(), vec![0.0f32; 512 * 512]);
    let s = Sculpt;
    let h = sampler(&grid, &hf, Some(&s));
    let patch = Patch::new(9, 0, 0, 0.0, 0.0);
    let mut cm = heightfield_mesh(&h, &patch, &params()).expect("mesher").mesh;
    let before = cm.quads.len();
    let st = sculpt_mesh(&mut cm, &h, &s).expect("sculpt");
    println!("{before} quads -> {} ({st:?})", cm.quads.len());
    assert!(st.quads > 0 && st.removed > 0);
    assert_eq!(open_edges(&cm, 1e-3, &[]), 0, "closed");
    // down-facing quads exist (the bore's crown, the disk's underside)
    let down = cm.quads.iter().filter(|q| {
        let p: Vec<V3> = q.v.iter().map(|&v| vert_pos(&cm.verts[v as usize], 9)).collect();
        let (a, b) = (jc3_surface::sub(p[2], p[0]), jc3_surface::sub(p[3], p[0]));
        jc3_surface::cross(a, b)[1] < -0.5
    });
    let nd = down.count();
    println!("down-facing quads {nd}");
    assert!(nd > 10);
    let mut store = TileStore::default();
    let out = write_mesh(&h, &cm, &MeshOpts::default(), &mut store).expect("writer");
    println!("writer: miss {:.4} m, spacing {:.2}, dev {:.2}, too_big {}, clamped {}", out.stats.miss, out.stats.spacing, out.stats.dev, out.stats.too_big, out.stats.clamped);
    assert!(out.stats.miss < 0.05, "texels on the solid: {}", out.stats.miss);
    assert!(out.stats.spacing >= 1.33);
    assert_eq!(out.stats.clamped, 0);
}

#[test]
fn a_column_over_the_bore_tops_at_the_hill_and_the_disk() {
    let (grid, hf) = (hill(), vec![0.0f32; 512 * 512]);
    let s = Sculpt;
    let h = sampler(&grid, &hf, Some(&s));
    assert!((h.height(256.0, 256.0) - h.base_height(256.0, 256.0)).abs() < 0.01, "over the bore: the hill");
    assert!((h.height(450.0, 440.0) - 1048.0).abs() < 0.01, "the disk's top: {}", h.height(450.0, 440.0));
    assert_eq!(h.height(20.0, 20.0), h.base_height(20.0, 20.0));
}

#[test]
fn neighbours_share_their_border() {
    // patch (0, 0) at x -256..256 and (1, 0) at 256..768 (z 0..512): the bore crosses their border at x 256
    let (grid, hf) = (hill(), vec![0.0f32; 512 * 512]);
    let s = Sculpt;
    let h = sampler(&grid, &hf, Some(&s));
    let mut rims: Vec<Vec<[i64; 3]>> = Vec::new();
    let mut offs: Vec<Vec<[i64; 3]>> = Vec::new();
    for (px, ox) in [(0, -256.0), (1, 256.0)] {
        let patch = Patch::new(9, px, 0, ox, 0.0);
        let mut cm = heightfield_mesh(&h, &patch, &params()).expect("mesher").mesh;
        let st = sculpt_mesh(&mut cm, &h, &s).expect("sculpt");
        assert!(st.quads > 0);
        // (border-cell vertices off their plane are rim points: border ownership)
        assert_eq!(open_edges(&cm, 1e-3, &st.rim_extra), 0);
        let mut o: Vec<[i64; 3]> = st.rim_extra.iter().map(|p| [((p[0] + ox) * 64.0).round() as i64, (p[1] * 100.0).round() as i64, (p[2] * 64.0).round() as i64]).collect();
        o.sort();
        offs.push(o);
        // world positions of the vertices on x = 256 that the quads use
        let mut r: Vec<[i64; 3]> = cm
            .verts
            .iter()
            .map(|v| vert_pos(v, 9))
            .map(|p| [p[0] + ox, p[1], p[2]])
            .filter(|p| (p[0] - 256.0).abs() < 1e-6)
            .map(|p| [(p[0] * 64.0).round() as i64, (p[1] * 100.0).round() as i64, (p[2] * 64.0).round() as i64])
            .collect();
        r.sort();
        rims.push(r);
    }
    assert!(!rims[0].is_empty());
    assert_eq!(rims[0], rims[1], "the same rim vertices on both sides");
    // the off-plane border vertices (border ownership): every one is the same in both patches
    let off_x = |v: &Vec<[i64; 3]>| v.iter().filter(|q| ((q[0] as f64 / 64.0) - 256.0).abs() < 2.0).copied().collect::<Vec<_>>();
    assert_eq!(off_x(&offs[0]), off_x(&offs[1]), "the same off-plane rim vertices on both sides");
}

/// A bore along X whose rounded end (x 252..258) stands across the patch border x 256: its cap crosses the border plane, so the X edges whose midpoints lie on
/// the border change sign (S3D-ENG's rim bug: one patch made those border vertices, the other passed over them).
struct EndAtBorder;
impl Solid for EndAtBorder {
    fn dist(&self, p: V3, g: &dyn Ground) -> f64 {
        let cx = p[0].clamp(160.0, 252.0);
        let bore = 6.0 - ((p[0] - cx).powi(2) + (p[1] - 1040.0).powi(2) + (p[2] - 256.0).powi(2)).sqrt();
        (p[1] - g.ground(p[0], p[2])).max(bore)
    }
    fn changed(&self, x0: f64, z0: f64, x1: f64, z1: f64) -> bool {
        x1 >= 152.0 && x0 <= 260.0 && z1 >= 248.0 && z0 <= 264.0
    }
    fn bounds(&self) -> Option<[f64; 6]> {
        Some([152.0, 1032.0, 248.0, 260.0, 1048.0, 264.0])
    }
}

#[test]
fn a_bore_ending_on_the_border_gives_both_patches_its_rim() {
    let (grid, hf) = (hill(), vec![0.0f32; 512 * 512]);
    let s = EndAtBorder;
    let h = sampler(&grid, &hf, Some(&s));
    let mut rims: Vec<Vec<[i64; 3]>> = Vec::new();
    for (px, ox) in [(0, -256.0), (1, 256.0)] {
        let patch = Patch::new(9, px, 0, ox, 0.0);
        let mut cm = heightfield_mesh(&h, &patch, &params()).expect("mesher").mesh;
        sculpt_mesh(&mut cm, &h, &s).expect("sculpt");
        assert_eq!(open_edges(&cm, 1e-3, &[]), 0, "patch {px} closed");
        let used: std::collections::HashSet<u32> = cm.quads.iter().flat_map(|q| q.v).collect();
        let mut r: Vec<[i64; 3]> = cm
            .verts
            .iter()
            .enumerate()
            .filter(|(k, _)| used.contains(&(*k as u32)))
            .map(|(_, v)| vert_pos(v, 9))
            .map(|p| [p[0] + ox, p[1], p[2]])
            .filter(|p| (p[0] - 256.0).abs() < 1e-6 && p[1] < 1047.0)
            .map(|p| [(p[0] * 64.0).round() as i64, (p[1] * 100.0).round() as i64, (p[2] * 64.0).round() as i64])
            .collect();
        r.sort();
        r.dedup();
        rims.push(r);
    }
    assert!(rims[0].len() > 2, "the bore reaches the border: {:?}", rims[0]);
    assert_eq!(rims[0], rims[1], "the same rim vertices on both sides");
}

/// A floating rock disk (y 1090..1094, radius 12, at (300, 300)) over the hill, and optionally a change far away and 180 m lower (`far_low`: only the whole
/// log's box sees it). Under the disk's own changes the field is the solid's ground, here 1.5 m over the sampler's (the vanilla edit's case: the
/// volume's ground and the patch's heights differ): a column sampled down to the whole log's lowest change saw different signs there.
struct FarLog {
    far_low: Option<f64>,
}
impl FarLog {
    fn local(x: f64, z: f64) -> bool {
        (284.0..=316.0).contains(&x) && (284.0..=316.0).contains(&z)
    }
}
impl Solid for FarLog {
    fn dist(&self, p: V3, g: &dyn Ground) -> f64 {
        let gy = g.ground(p[0], p[2]);
        if !Self::local(p[0], p[2]) {
            return p[1] - gy;
        }
        if p[1] < 1086.0 {
            return p[1] - (gy + 1.5);
        }
        let r = ((p[0] - 300.0).powi(2) + (p[2] - 300.0).powi(2)).sqrt();
        let disk = (r - 12.0).max((p[1] - 1092.0).abs() - 2.0);
        (p[1] - gy).min(disk)
    }
    fn changed(&self, x0: f64, z0: f64, x1: f64, z1: f64) -> bool {
        x1 >= 284.0 && x0 <= 316.0 && z1 >= 284.0 && z0 <= 316.0
    }
    fn bounds(&self) -> Option<[f64; 6]> {
        Some([284.0, self.far_low.unwrap_or(1086.0), 284.0, 316.0, 1098.0, 316.0])
    }
    fn top(&self, x: f64, z: f64) -> Option<f64> {
        Self::local(x, z).then_some(1098.0)
    }
    fn bottom(&self, x: f64, z: f64) -> Option<f64> {
        Self::local(x, z).then_some(1086.0)
    }
}

/// A patch depends only on the changes that reach it (S3D-B2, `build/s3d/board/b-to-k-orch-log-coupling.md`: a knife ridge's bake changed when a hillside
/// 3 km away was sculpted). The mesher samples each node column between its own changes' `Solid::top` and `Solid::bottom`, never the whole log's `bounds`.
#[test]
fn a_far_change_leaves_the_patch_alone() {
    let (grid, hf) = (hill(), vec![0.0f32; 512 * 512]);
    let mut meshes = Vec::new();
    for far_low in [None, Some(900.0)] {
        let s = FarLog { far_low };
        let h = sampler(&grid, &hf, Some(&s));
        let mut cm = heightfield_mesh(&h, &Patch::new(9, 0, 0, 0.0, 0.0), &params()).expect("mesher").mesh;
        let st = sculpt_mesh(&mut cm, &h, &s).expect("sculpt");
        assert!(st.quads > 0, "the disk made no sculpt quads");
        let v: Vec<[f64; 3]> = cm.verts.iter().map(|v| vert_pos(v, 9)).collect();
        meshes.push((v, cm.quads.iter().map(|q| q.v).collect::<Vec<_>>()));
    }
    let moved = meshes[0].0.iter().zip(&meshes[1].0).filter(|(a, b)| a != b).count();
    println!("{} / {} vertices, {} moved; {} / {} quads", meshes[0].0.len(), meshes[1].0.len(), moved, meshes[0].1.len(), meshes[1].1.len());
    assert!(meshes[0] == meshes[1], "a change 180 m lower and far away changed the patch");
}

#[test]
fn no_sculpt_no_change() {
    let (grid, hf) = (hill(), vec![0.0f32; 512 * 512]);
    let h0 = sampler(&grid, &hf, None);
    let patch = Patch::new(9, 3, 3, 1536.0, 1536.0); // far from the sculpt
    let s = Sculpt;
    let h1 = sampler(&grid, &hf, Some(&s));
    let a = heightfield_mesh(&h0, &patch, &params()).unwrap().mesh;
    let mut b = heightfield_mesh(&h1, &patch, &params()).unwrap().mesh;
    assert_eq!(sculpt_mesh(&mut b, &h1, &s).unwrap().quads, 0);
    assert_eq!(a, b);
}

#[test]
#[ignore]
fn diag_misses() {
    use jc3_surface::{base_dirs, vert_dir, Tile};
    let (grid, hf) = (hill(), vec![0.0f32; 512 * 512]);
    let s = Sculpt;
    let h = sampler(&grid, &hf, Some(&s));
    let patch = Patch::new(9, 0, 0, 0.0, 0.0);
    let mut cm = heightfield_mesh(&h, &patch, &params()).expect("mesher").mesh;
    sculpt_mesh(&mut cm, &h, &s).expect("sculpt");
    let (mut bb, mut dd) = (Vec::new(), Vec::new());
    let mut bad = 0;
    for (k, q) in cm.quads.iter().enumerate() {
        if !cm.is_solid(k) {
            continue;
        }
        let tile = Tile::new(q.tile as usize);
        let c: [V3; 4] = std::array::from_fn(|i| vert_pos(&cm.verts[q.v[i] as usize], 9));
        let d: [V3; 4] = std::array::from_fn(|i| vert_dir(&cm.verts[q.v[i] as usize]));
        base_dirs(&tile, &c, &d, &mut bb, &mut dd);
        let (_, _, r) = jc3_core::solid::solve(&s, &h, &bb, &dd);
        let (tl, pl) = (q.tile as usize, q.tile as usize + 1);
        let mut m = 0.0f64;
        let mut wi = 0;
        for t in 0..tl {
            for u in 0..tl {
                if r[t * pl + u] > m {
                    m = r[t * pl + u];
                    wi = t * pl + u;
                }
            }
        }
        if m > 0.05 {
            bad += 1;
            if bad < 12 {
                println!("quad {k} tile {tl} corners {:?} dirs {:?} worst texel {wi} b {:?} dir {:?} f0 {:.3} miss {m:.3}", c, d, bb[wi], dd[wi], s.dist(bb[wi], &h));
            }
        }
    }
    println!("{bad} quads miss");
}
