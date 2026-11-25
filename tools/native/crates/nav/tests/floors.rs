//! S3D: the navmesh of a bore through a hill (`jc3_nav::floors`): the floor gets triangles, they meet the open ground at both mouths, and the hill over the bore keeps its own.

use jc3_core::solid::{Ground, Solid, V3};
use jc3_nav::floors::Sculpt;
use jc3_nav::polys::TileGeometry;
use jc3_nav::world::{tile_geometry, Cliffs, Heights, NavConfig};
use std::collections::HashMap;

/// Flat land at 92 m, a 30 m hill over |x| < 100.
struct Hill;
impl Ground for Hill {
    fn ground(&self, x: f64, _z: f64) -> f64 {
        92.0 + 30.0 * (1.0 - x.abs() / 100.0).max(0.0)
    }
}

/// A square bore, floor 92, ceiling 98, |z| < 9, along X through the hill.
struct Bore;
impl Solid for Bore {
    fn dist(&self, p: V3, g: &dyn Ground) -> f64 {
        let inside = (9.0 - p[2].abs()).min(p[1] - 92.0).min(98.0 - p[1]).min(200.0 - p[0].abs());
        (p[1] - g.ground(p[0], p[2])).max(inside)
    }
    fn changed(&self, x0: f64, z0: f64, x1: f64, z1: f64) -> bool {
        x1 >= -200.0 && x0 <= 200.0 && z1 >= -9.0 && z0 <= 9.0
    }
    fn bounds(&self) -> Option<[f64; 6]> {
        Some([-200.0, 92.0, -9.0, 200.0, 98.0, 9.0])
    }
}

struct H;
impl Heights for H {
    fn heights(&self, x: &[f64], z: &[f64], out: &mut [f64]) {
        for ((o, &x), &z) in out.iter_mut().zip(x).zip(z) {
            *o = Hill.ground(x, z);
        }
    }
    fn sculpt(&self) -> Option<Sculpt<'_>> {
        Some(Sculpt { s: &Bore, g: &Hill })
    }
}

fn cfg() -> NavConfig {
    NavConfig { step: 8.0, max_slope: 45.0, floor: 0.0, cluster: 3, origin: (-256.0, -256.0), cuts: Vec::new(), shapes: Vec::new(), vanilla_dir: None }
}

fn components(g: &TileGeometry) -> Vec<usize> {
    // faces joined by a shared edge (either direction)
    let mut by_edge: HashMap<(u32, u32), Vec<usize>> = HashMap::new();
    for (f, p) in g.polys.iter().enumerate() {
        for k in 0..p.len() {
            let (a, b) = (p[k], p[(k + 1) % p.len()]);
            by_edge.entry((a.min(b), a.max(b))).or_default().push(f);
        }
    }
    let mut comp = vec![usize::MAX; g.polys.len()];
    for s in 0..comp.len() {
        if comp[s] != usize::MAX {
            continue;
        }
        let mut stack = vec![s];
        comp[s] = s;
        while let Some(f) = stack.pop() {
            let p = g.polys.get(f);
            for k in 0..p.len() {
                let (a, b) = (p[k], p[(k + 1) % p.len()]);
                for &o in &by_edge[&(a.min(b), a.max(b))] {
                    if comp[o] == usize::MAX {
                        comp[o] = s;
                        stack.push(o);
                    }
                }
            }
        }
    }
    comp
}

#[test]
fn the_bore_floor_is_walkable_and_meets_the_ground() {
    let g = tile_geometry(&cfg(), &[], &H, Cliffs::None, 0, 0, false).unwrap();
    let centre = |f: usize| {
        let p = g.polys.get(f);
        let n = p.len() as f64;
        let s = p.iter().fold([0.0; 3], |a, &v| [a[0] + g.verts[v as usize][0], a[1] + g.verts[v as usize][1], a[2] + g.verts[v as usize][2]]);
        [s[0] / n, s[1] / n, s[2] / n]
    };
    let floor: Vec<usize> = (0..g.polys.len()).filter(|&f| {
        let c = centre(f);
        c[0].abs() < 60.0 && c[2].abs() < 9.0 && (c[1] - 92.0).abs() < 0.1
    }).collect();
    assert!(!floor.is_empty(), "no navmesh on the bore floor");
    let over: Vec<usize> = (0..g.polys.len()).filter(|&f| {
        let c = centre(f);
        c[0].abs() < 60.0 && c[2].abs() < 9.0 && c[1] > 100.0
    }).collect();
    assert!(!over.is_empty(), "the hill over the bore lost its navmesh");
    let comp = components(&g);
    let west = (0..g.polys.len()).find(|&f| centre(f)[0] < -120.0).unwrap();
    let east = (0..g.polys.len()).find(|&f| centre(f)[0] > 120.0).unwrap();
    assert_eq!(comp[floor[0]], comp[west], "the floor does not reach the west ground");
    assert_eq!(comp[floor[0]], comp[east], "the floor does not reach the east ground");
    // every edge has at most two faces (make_tile links them as opposites)
    let mut on: HashMap<(u32, u32), u32> = HashMap::new();
    for p in g.polys.iter() {
        for k in 0..p.len() {
            let (a, b) = (p[k], p[(k + 1) % p.len()]);
            *on.entry((a.min(b), a.max(b))).or_default() += 1;
        }
    }
    assert!(on.values().all(|&c| c <= 2), "an edge with three faces");
    // nothing floats in the bore's air: every vertex is on the ground or on the floor
    for v in &g.verts {
        let on_ground = (v[1] - Hill.ground(v[0], v[2])).abs() < 1e-6;
        let on_floor = (v[1] - 92.0).abs() < 0.01;
        assert!(on_ground || on_floor, "a vertex off every surface: {v:?}");
        if on_ground && v[2].abs() < 9.0 && v[0].abs() < 200.0 {
            assert!(!(v[1] > 92.01 && v[1] < 98.0), "a ground vertex in the bore's air: {v:?}");
        }
    }
}

#[test]
fn no_sculpt_no_change() {
    struct Plain;
    impl Heights for Plain {
        fn heights(&self, x: &[f64], z: &[f64], out: &mut [f64]) {
            H.heights(x, z, out)
        }
    }
    let a = tile_geometry(&cfg(), &[], &Plain, Cliffs::None, 1, 1, false).unwrap();
    let b = tile_geometry(&cfg(), &[], &H, Cliffs::None, 1, 1, false).unwrap();
    assert_eq!(a, b, "a tile the sculpt does not reach");
}
