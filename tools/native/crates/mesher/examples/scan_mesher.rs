//! Scans the LOD 9 patches of a set's height field with the kernel (it builds a mesh in milliseconds) and reports which patches reach the rare branches of the mesher: the
//! 8,192-quad guard, `settle` using many of its 16 iterations, the 5th round of the directions loop, a rim-locked quad popped from the heap. The patches it prints are then recorded
//! from the Python reference (`dump_mesher.py --extra`), so the parity tests cover those branches with real ground.
//!
//!     cargo run --release -p jc3-mesher --example scan_mesher -- europe [--budget 2048] [--tol 4.0] [--directions slope] [--threads 4] [--step 1]
//!
//! One line per interesting patch: `px pz what`; a summary on stderr. Needs the seam dumps (for the height field and the world origin).

#[path = "../tests/common/mod.rs"]
mod common;

use common::*;
use jc3_core::seam::Case;
use jc3_mesher::*;
use std::sync::Mutex;

fn main() {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let opt = |k: &str, d: &str| args.iter().position(|a| a == k).map_or(d.to_string(), |i| args[i + 1].clone());
    let set = args[0].clone();
    let (budget, tol): (i64, f64) = (opt("--budget", "2048").parse().unwrap(), opt("--tol", "4.0").parse().unwrap());
    let directions = Directions::parse(&opt("--directions", "slope")).unwrap();
    let threads: usize = opt("--threads", "4").parse().unwrap();
    let step: i32 = opt("--step", "1").parse().unwrap();
    let diagonal = Diagonal::parse(&opt("--diagonal", "best"));
    let tight = args.iter().any(|a| a == "--tight");
    // the tangents of the slope window: any recorded case has them
    let tan = {
        let f = set_cases(&set).into_iter().next().expect("a seam case for the tangents");
        let c = Case::open(&f).unwrap();
        let t: Vec<f64> = c.meta["tan"].as_array().unwrap().iter().map(|v| v.as_f64().unwrap()).collect();
        (t[0], t[1])
    };
    let h = height_sampler(&set);
    let world: i32 = opt("--world", "128").parse().unwrap(); // patches a side (Europe: 65,536 m / 512)
    let (px0, pz0): (i32, i32) = (opt("--px0", "0").parse().unwrap(), opt("--pz0", "0").parse().unwrap());
    let todo: Vec<(i32, i32)> = (0..world).step_by(step as usize).flat_map(|pz| (0..world).step_by(step as usize).map(move |px| (px0 + px, pz0 + pz))).collect();
    let next = Mutex::new(0usize);
    let found: Mutex<Vec<(i32, i32, String)>> = Mutex::new(Vec::new());
    let totals = Mutex::new(MeshStats::default());
    let counts = Mutex::new([0usize; 6]); // built, refused (quads), max settle iterations, max rounds, over_left, exhausted
    std::thread::scope(|s| {
        for _ in 0..threads {
            s.spawn(|| loop {
                let k = {
                    let mut n = next.lock().unwrap();
                    let k = *n;
                    *n += 1;
                    k
                };
                let Some(&(px, pz)) = todo.get(k) else { break };
                let (ox, oz) = patch_origin(&set, px, pz, 512.0);
                let p = MeshParams::new(budget, tol, diagonal, directions, tan.0, tan.1);
                match heightfield_mesh(h, &Patch::new(9, px, pz, ox, oz), &p) {
                    Err(e) => {
                        counts.lock().unwrap()[1] += 1;
                        found.lock().unwrap().push((px, pz, format!("refused {}", e.guard.name())));
                    }
                    Ok(o) => {
                        let st = &o.stats;
                        let mut c = counts.lock().unwrap();
                        c[0] += 1;
                        c[2] = c[2].max(st.settle_iterations);
                        c[3] = c[3].max(st.direction_rounds);
                        c[4] += (st.over_left > 0) as usize;
                        c[5] += st.settle_exhausted as usize;
                        let mut tags = Vec::new();
                        if st.settle_exhausted {
                            tags.push("settle_exhausted".to_string());
                        }
                        if st.settle_iterations >= 8 {
                            tags.push(format!("settle_iterations={}", st.settle_iterations));
                        }
                        if st.over_left > 0 {
                            tags.push(format!("over_left={}", st.over_left));
                        }
                        if st.direction_rounds >= 4 {
                            tags.push(format!("direction_rounds={}", st.direction_rounds));
                        }
                        if st.heap_rim_locked > 0 {
                            tags.push("heap_rim_locked".to_string());
                        }
                        if st.heap_empty {
                            tags.push("heap_empty".to_string());
                        }
                        if st.settle_room_bound > 0 {
                            tags.push(format!("room_bound budget={budget}"));
                        }
                        // --tight: the greedy phase ended on the tolerance and settle split: shrink the budget to leave room for only a few of the owners (room = (cap - len) // 3)
                        if tight && st.heap_tol && st.settle_splits > 3 {
                            for extra in [4, 7, 10, 13] {
                                let p2 = MeshParams::new(st.leaves_greedy as i64 + extra, tol, diagonal, directions, tan.0, tan.1);
                                if let Ok(o2) = heightfield_mesh(h, &Patch::new(9, px, pz, ox, oz), &p2) {
                                    if o2.stats.settle_room_bound > 0 {
                                        found.lock().unwrap().push((
                                            px,
                                            pz,
                                            format!("tight_room_bound budget={} (greedy ended at {} leaves)", st.leaves_greedy as i64 + extra, st.leaves_greedy),
                                        ));
                                        break;
                                    }
                                }
                            }
                        }
                        if !tags.is_empty() {
                            found.lock().unwrap().push((px, pz, tags.join(" ")));
                        }
                        let mut t = totals.lock().unwrap();
                        t.over_splits += st.over_splits;
                        t.settle_splits += st.settle_splits;
                    }
                }
            });
        }
    });
    let mut f = found.into_inner().unwrap();
    f.sort();
    for (px, pz, what) in &f {
        println!("{px} {pz} {what}");
    }
    let c = counts.into_inner().unwrap();
    let t = totals.into_inner().unwrap();
    eprintln!(
        "{set}: {} patches scanned ({} built, {} refused by the quad guard); most constrain calls in one settle {}, most direction rounds {}, {} with quads left over their sphere code, {} with settle exhausted; {} over-splits, {} settle splits in all",
        todo.len(),
        c[0],
        c[1],
        c[2],
        c[3],
        c[4],
        c[5],
        t.over_splits,
        t.settle_splits
    );
}
