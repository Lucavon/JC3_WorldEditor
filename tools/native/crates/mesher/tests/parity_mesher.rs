//! The mesher against the Python reference at its seam: every recorded call of `heightfield_mesh` and `uniform_mesh` (tools/native/parity/dump_mesher.py) is run on the
//! recorded arguments and the `ControlMesh` compared with the one Python returned: vertices by bits, quads (corners, tile, cells, leaf, param), groups, in order. A call that
//! raised must be refused with the guard of the same message. `cargo test -p jc3-mesher -- --nocapture` prints the counts per set and per rung.
//!
//! A PC without the corpus has no dumps: the tests say so and pass.

mod common;

use common::*;
use jc3_core::seam::Case;
use jc3_mesher::{heightfield_mesh, uniform_mesh, Directions, MeshStats};
use std::collections::BTreeMap;

#[derive(Default, Clone, Debug)]
pub struct Tally {
    pub calls: usize,
    pub equal: usize,
    /// refused with the guard of the Python message
    pub refused: BTreeMap<&'static str, usize>,
    /// a fold's `fine=`: the caller refuses, there is nothing to run
    pub fold: usize,
    pub quads: usize,
    pub stats: MeshStats,
    pub reached: BTreeMap<&'static str, usize>,
    /// the most settle iterations (constrain calls) and direction rounds one call used
    pub max_settle_iterations: usize,
    pub max_direction_rounds: usize,
}

fn add_stats(t: &mut Tally, s: &MeshStats, directions: Directions) {
    let mut hit = |k: &'static str, b: bool| {
        if b {
            *t.reached.entry(k).or_default() += 1
        }
    };
    hit("forced splits", s.leaves_forced > 0);
    hit("greedy splits", s.greedy_splits > 0);
    hit("heap ended on the budget", s.heap_budget);
    hit("heap ended on the tolerance", s.heap_tol);
    hit("heap ran empty", s.heap_empty);
    hit("rim-locked quad popped", s.heap_rim_locked > 0);
    hit("settle split", s.settle_splits > 0);
    hit("settle: owners cut by the budget room", s.settle_room_bound > 0);
    hit("vertex inside two edges (moved conflict)", s.moved_conflicts > 0);
    hit("settle used all 16 iterations", s.settle_exhausted);
    hit("T-junction vertices", s.t_vertices > 0);
    hit("over-split (sloped texels)", s.over_splits > 0);
    hit("over-split left at the 5th round", s.over_left > 0);
    hit("flipped diagonal quad", s.flipped > 0);
    hit("1 x 2 group", s.pairs > 0);
    hit("directions slope", directions == Directions::Slope);
    hit("directions rim", directions == Directions::Rim);
    t.max_settle_iterations = t.max_settle_iterations.max(s.settle_iterations);
    t.max_direction_rounds = t.max_direction_rounds.max(s.direction_rounds);
    t.stats.settle_splits += s.settle_splits;
    t.stats.over_splits += s.over_splits;
    t.stats.t_vertices += s.t_vertices;
    t.stats.flipped += s.flipped;
    t.stats.pairs += s.pairs;
    t.stats.greedy_splits += s.greedy_splits;
}

/// Run every case of a set. `shuffle`: iterate `leaves` in a shuffled order (the mesh must not change). Returns the tally per rung and the failures.
pub fn check_set(set: &str, shuffle: Option<u64>) -> (BTreeMap<String, Tally>, Vec<String>) {
    let mut by_rung: BTreeMap<String, Tally> = BTreeMap::new();
    let mut failures = Vec::new();
    for path in set_cases(set) {
        let c = Case::open(&path).unwrap_or_else(|e| panic!("{e}"));
        let call = call_of(&c);
        let t = by_rung.entry(if call.probe { "probe".to_string() } else { call.rung.clone() }).or_default();
        t.calls += 1;
        if call.kind == "fold" {
            t.fold += 1;
            continue;
        }
        let h = height_sampler(set);
        let name = file_name(&path);
        let mut params = call.params.clone();
        params.leaf_shuffle = shuffle;
        let result = if let Some(e) = &call.directions_error {
            Err(e.clone())
        } else if call.kind == "adaptive" {
            heightfield_mesh(h, &call.patch, &params).map(|o| (o.mesh, Some(o.stats)))
        } else {
            uniform_mesh(h, &call.patch, call.grid, call.slope, params.tan_from, params.tan_to).map(|m| (m, None))
        };
        match (&call.error, result) {
            (Some(text), Err(e)) => {
                let want = expected_guard(text, &call.error_kind);
                if e.guard == want && e.text == *text {
                    *t.refused.entry(e.guard.name()).or_default() += 1;
                } else {
                    failures.push(format!("{name}: refused with {} ({}) but Python raised {want:?} ({text})", e.guard.name(), e.text));
                }
            }
            (Some(text), Ok(_)) => failures.push(format!("{name}: Python raised ({text}) but the kernel built a mesh")),
            (None, Err(e)) => failures.push(format!("{name}: refused ({e}) but Python built a mesh")),
            (None, Ok((mesh, stats))) => {
                let want = mesh_of(&c);
                let mut errs = Vec::new();
                compare_mesh(&mesh, &want, &mut errs);
                // a vertex lying strictly inside two different edges would make `moved.setdefault` (first edge wins) matter; it never happens
                if let Some(s) = &stats {
                    if s.moved_conflicts > 0 {
                        errs.push(format!("{} vertices inside two edges", s.moved_conflicts));
                    }
                }
                if errs.is_empty() {
                    t.equal += 1;
                    t.quads += mesh.quads.len();
                    if let Some(s) = stats {
                        add_stats(t, &s, call.params.directions);
                    }
                } else {
                    failures.push(format!("{name}: {}", errs.join("; ")));
                }
            }
        }
    }
    (by_rung, failures)
}

pub fn report(set: &str, label: &str, by_rung: &BTreeMap<String, Tally>) {
    println!("{set} {label}:");
    for (rung, t) in by_rung {
        let refused: Vec<String> = t.refused.iter().map(|(k, v)| format!("{k} x{v}")).collect();
        println!("  {rung:<18} {:>4} calls, {:>4} equal ({} quads), refused as Python did: [{}], fold (caller refuses): {}", t.calls, t.equal, t.quads, refused.join(", "), t.fold);
    }
}

fn run(set: &str, shuffle: Option<u64>) {
    if set_cases(set).is_empty() {
        eprintln!("{set}: no seam dumps (tools/native/parity/dump_mesher.py); nothing to compare");
        return;
    }
    let (by_rung, failures) = check_set(set, shuffle);
    report(set, &format!("({})", shuffle.map_or("recorded order".to_string(), |s| format!("leaves shuffled, seed {s}"))), &by_rung);
    let mut reached: BTreeMap<&str, usize> = BTreeMap::new();
    for t in by_rung.values() {
        for (k, v) in &t.reached {
            *reached.entry(k).or_default() += v;
        }
    }
    if shuffle.is_none() && !reached.is_empty() {
        println!(
            "  most constrain calls in one settle phase: {}, most direction rounds: {}",
            by_rung.values().map(|t| t.max_settle_iterations).max().unwrap_or(0),
            by_rung.values().map(|t| t.max_direction_rounds).max().unwrap_or(0)
        );
        println!("  branches reached (cases): {}", reached.iter().map(|(k, v)| format!("{k}: {v}")).collect::<Vec<_>>().join("; "));
    }
    if !failures.is_empty() {
        for f in failures.iter().take(10) {
            eprintln!("{f}");
        }
        panic!("{set}: {} of {} cases differ from the Python reference", failures.len(), by_rung.values().map(|t| t.calls).sum::<usize>());
    }
}

#[test]
fn europe() {
    run("europe", None);
}

#[test]
fn hm_island() {
    run("hm_island", None);
}

#[test]
fn isla_nicla() {
    run("isla_nicla", None);
}

#[test]
fn zoo_audio() {
    run("zoo-audio", None);
}

#[test]
fn zoo_plants() {
    run("zoo-plants", None);
}

#[test]
fn zoo_sculpt() {
    run("zoo-sculpt", None);
}

/// zoo-cliff: both LOD 9 patches have folds near them, `fine=` is not None: Python only, counted as refused by the caller.
#[test]
fn zoo_cliff() {
    run("zoo-cliff", None);
}

#[test]
fn synth() {
    run("synth", None);
}

/// The set order of `leaves` must not change the mesh: every case again with the leaves iterated in a shuffled order, three different shuffles per pass.
#[test]
fn leaves_order_europe() {
    for seed in [1, 2, 3] {
        run("europe", Some(seed));
    }
}

#[test]
fn leaves_order_synth() {
    for seed in [1, 2, 3] {
        run("synth", Some(seed));
    }
}

#[test]
fn leaves_order_islands() {
    for seed in [4, 5] {
        run("hm_island", Some(seed));
        run("isla_nicla", Some(seed));
    }
}
