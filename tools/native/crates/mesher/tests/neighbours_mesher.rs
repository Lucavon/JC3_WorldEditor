//! Neighbouring patches share every rim vertex, on real neighbours: for each recorded Europe LOD 9 patch (the mesh Python built, the kernel built the same), the patch to its
//! east and the one to its north are meshed too (same settings, the real height field, no dump needed: the kernel builds any patch), and the vertices on the shared side must be the same
//! set: raw height, raw position along the side and displacement direction. The patch rim is cut from world heights alone (`rim_cuts`), the rim quads are no larger and no smaller
//! than their segment (`rim_locked`), and the directions are a function of world position, so both sides get the same vertices.

mod common;

use common::*;
use jc3_core::seam::Case;
use jc3_core::ControlMesh;
use jc3_mesher::{heightfield_mesh, Directions, Patch};
use std::collections::BTreeSet;

/// XZ_PACK[9] = (-128, 1024, 65536): the raw X or Z of local 0 m and of 512 m.
const RAW0: i32 = 8192;
const RAW512: i32 = 40960;

type Rim = BTreeSet<(i32, i32, [i8; 3])>;

/// The vertices on a side of the patch as (raw position along the side, raw Y, direction): side 0 = west (x = 0), 1 = east (x = 512), 2 = south (z = 0), 3 = north (z = 512).
fn rim(m: &ControlMesh, side: u8) -> Rim {
    let used: BTreeSet<u32> = m.quads.iter().flat_map(|q| q.v).collect();
    used.into_iter()
        .map(|k| m.verts[k as usize])
        .filter(|v| match side {
            0 => v.xr == RAW0,
            1 => v.xr == RAW512,
            2 => v.zr == RAW0,
            _ => v.zr == RAW512,
        })
        .map(|v| (if side < 2 { v.zr } else { v.xr }, v.yr, v.dir))
        .collect()
}

struct Pair {
    name: String,
    only_a: usize,
    only_b: usize,
    shared: usize,
}

/// The recorded cases whose settings `pick` accepts, each with its east and north neighbour meshed with `neighbour_directions` (the rest of the settings as recorded).
fn neighbours(pick: &dyn Fn(&Call) -> bool, neighbour_directions: Directions) -> (usize, usize, Vec<Pair>) {
    let mut pairs = Vec::new();
    let (mut built, mut refused) = (0, 0);
    let h = height_sampler("europe");
    let mut done = BTreeSet::new();
    for path in set_cases("europe") {
        let c = Case::open(&path).unwrap();
        let call = call_of(&c);
        if call.kind != "adaptive" || call.error.is_some() || !pick(&call) {
            continue;
        }
        let mut params = call.params.clone();
        params.directions = neighbour_directions;
        let (px, pz) = (call.patch.id.px, call.patch.id.pz);
        let mine = |dx: i32, dz: i32| heightfield_mesh(h, &Patch::new(9, px + dx, pz + dz, call.patch.ox + 512.0 * dx as f64, call.patch.oz + 512.0 * dz as f64), &params);
        let a = mesh_of(&c);
        for (dx, dz, side_a, side_b) in [(1, 0, 1u8, 0u8), (0, 1, 3, 2)] {
            if !done.insert((px, pz, dx, dz)) {
                continue;
            }
            match mine(dx, dz) {
                Ok(b) => {
                    built += 1;
                    let (ra, rb) = (rim(&a, side_a), rim(&b.mesh, side_b));
                    pairs.push(Pair {
                        name: format!("9_{px}_{pz} +({dx},{dz})"),
                        only_a: ra.difference(&rb).count(),
                        only_b: rb.difference(&ra).count(),
                        shared: ra.intersection(&rb).count(),
                    });
                }
                Err(_) => refused += 1,
            }
        }
    }
    (built, refused, pairs)
}

fn run(label: &str, pick: &dyn Fn(&Call) -> bool, neighbour_directions: Directions) -> Vec<Pair> {
    let (built, refused, pairs) = neighbours(pick, neighbour_directions);
    let bad: Vec<&Pair> = pairs.iter().filter(|p| p.only_a > 0 || p.only_b > 0).collect();
    println!(
        "{label}: {} real neighbour pairs ({built} neighbours built, {refused} refused by the quad guard), {} shared rim vertices in all, {} pairs with a vertex on one side only",
        pairs.len(),
        pairs.iter().map(|p| p.shared).sum::<usize>(),
        bad.len()
    );
    for p in bad.iter().take(20) {
        println!("  {}: {} only in the first, {} only in the second, {} shared", p.name, p.only_a, p.only_b, p.shared);
    }
    pairs
}

fn assert_all_shared(pairs: &[Pair]) {
    assert!(!pairs.is_empty(), "no neighbour pair");
    let bad = pairs.iter().filter(|p| p.only_a > 0 || p.only_b > 0).count();
    assert!(bad == 0, "{bad} pairs do not share every rim vertex");
}

/// The 143 patches Europe builds (slope directions), each next to its neighbours built the same way.
#[test]
fn europe_neighbours_share_the_rim() {
    if set_cases("europe").is_empty() {
        eprintln!("no seam dumps; nothing to compare");
        return;
    }
    assert_all_shared(&run("slope next to slope", &|c| !c.probe && c.rung == "asked", Directions::Slope));
}

/// A patch the ladder rebuilt with `rim` directions next to a neighbour built with slope directions: the sliver fix, the rim vertices must be the same.
#[test]
fn europe_rim_rung_next_to_slope() {
    if set_cases("europe").is_empty() {
        return;
    }
    let pairs = run("rim rung next to slope", &|c| !c.probe && (c.rung == "rim" || c.rung == "rim-spheres"), Directions::Slope);
    assert_all_shared(&pairs);
}

/// The `vertical` rung next to slope neighbours has no such promise (the vertical rung is the old fallback that the rim rung replaced): printed, not asserted.
#[test]
fn europe_vertical_rung_next_to_slope() {
    if set_cases("europe").is_empty() {
        return;
    }
    let _ = run("vertical rung next to slope (not asserted)", &|c| !c.probe && c.rung == "vertical", Directions::Slope);
}
