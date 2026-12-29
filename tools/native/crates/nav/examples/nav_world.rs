//! The whole Europe navmesh from the frozen heightmap, in memory: phase 1 over all 128 x 128 tiles, then phase 2 in chunks (so the 8 GB of tiles are never held),
//! each chunk counted and checksummed, nothing written. It is the three-call API the wiring will use (`exists_all`, `write_tiles`) at full scale, and a robustness
//! sweep: no panic, no refusal. There is no reference to compare the whole world with here (the Python bake of Europe is RS-7's), so parity stays with the seam sets.
//!
//!     cargo run --release -p jc3-nav --example nav_world -- [jobs]
//!
//! Reads `build/opt/oracle/europe/in/heightmap.npy` (the frozen copy, never the live build's) through the sampler recorded in the `set_europe` seam.

use jc3_core::npy::NpyMap;
use jc3_core::seam::{case_files, Case};
use jc3_core::{Base, Grid, HeightSampler};
use jc3_nav::world::*;
use std::collections::HashSet;
use std::path::Path;

extern "system" {
    fn GetCurrentProcess() -> isize;
    fn GetProcessTimes(h: isize, creation: *mut u64, exit: *mut u64, kernel: *mut u64, user: *mut u64) -> i32;
}

fn cpu_seconds() -> f64 {
    let (mut c, mut e, mut k, mut u) = (0u64, 0u64, 0u64, 0u64);
    unsafe { GetProcessTimes(GetCurrentProcess(), &mut c, &mut e, &mut k, &mut u) };
    (k + u) as f64 * 1e-7
}

fn main() {
    let jobs: usize = std::env::args().nth(1).and_then(|a| a.parse().ok()).unwrap_or(8);
    let ws = Path::new(env!("CARGO_MANIFEST_DIR")).join("../../../..");
    let set = case_files("nav").into_iter().find(|f| f.file_stem().unwrap() == "set_europe").expect("run tools/native/parity/dump_nav.py europe first");
    let c = Case::open(&set).unwrap();
    let map = NpyMap::open(&ws.join(c.meta["heightmap"].as_str().unwrap())).unwrap();
    let (rows, cols) = (map.header.shape[0], map.header.shape[1]);
    let hf = c.array::<f32>("hf").data;
    let s = HeightSampler {
        folds: None,
        solid: None,
        view: None,
        grid: Grid::F32Flipped { data: map.data::<f32>().unwrap(), rows, cols, sea: c.num("sea") },
        x0: c.num("x0"),
        z0: c.num("z0"),
        w: c.num("w"),
        d: c.num("d"),
        fade: c.num("fade"),
        lowers: c.num("lowers") != 0.0,
        base: Base::Seabed,
        hf: &hf,
        maps_x: c.num("maps_x"),
        maps_z: c.num("maps_z"),
    };
    let o = &c.meta["origin"];
    let cfg = NavConfig {
        step: c.num("step"),
        max_slope: c.num("max_slope"),
        floor: c.num("floor"),
        cluster: c.num("cluster") as i32,
        origin: (o[0].as_f64().unwrap(), o[1].as_f64().unwrap()),
        cuts: Vec::new(),
        shapes: Vec::new(),
        vanilla_dir: None,
    };
    let tiles: Vec<(i32, i32)> = (0..128).flat_map(|j| (0..128).map(move |i| (i, j))).collect();
    let (t0, w0) = (cpu_seconds(), std::time::Instant::now());
    let ex = exists_all(&cfg, &s, Cliffs::None, &tiles, jobs);
    let (t1, w1) = (cpu_seconds(), w0.elapsed().as_secs_f64());
    let mut exists: HashSet<(i32, i32)> = HashSet::new();
    let mut refused = Vec::new();
    for (&t, r) in tiles.iter().zip(&ex) {
        match r {
            Ok(true) => {
                exists.insert(t);
            }
            Ok(false) => {}
            Err(e) => refused.push(format!("{}_{}: {e}", t.0, t.1)),
        }
    }
    println!("phase 1: {} tiles, {} with walkable terrain, {} refused; {:.1} s CPU, {w1:.1} s wall ({jobs} threads)", tiles.len(), exists.len(), refused.len(), t1 - t0);
    let mut order: Vec<(i32, i32)> = exists.iter().cloned().collect();
    order.sort_by_key(|&(x, z)| (z, x));
    let (mut bytes, mut files, mut sum) = (0usize, 0usize, 0xcbf29ce484222325u64);
    let (t2, w2) = (cpu_seconds(), std::time::Instant::now());
    for chunk in order.chunks(256) {
        let jw: Vec<_> = chunk
            .iter()
            .map(|&(x, z)| {
                let nb: Vec<(i32, i32)> = (-1..=1)
                    .flat_map(|dz| (-1..=1).map(move |dx| (dx, dz)))
                    .filter(|&(dx, dz)| (dx != 0 || dz != 0) && exists.contains(&(x + dx, z + dz)))
                    .map(|(dx, dz)| (x + dx, z + dz))
                    .collect();
                ((x, z), nb)
            })
            .collect();
        for r in write_tiles(&cfg, &s, Cliffs::None, &jw, jobs) {
            match r {
                Ok(t) => {
                    bytes += t.data.len();
                    files += 1;
                    for b in t.data.iter().step_by(97) {
                        sum = (sum ^ *b as u64).wrapping_mul(0x100000001b3);
                    }
                }
                Err(e) => refused.push(e.to_string()),
            }
        }
    }
    println!(
        "phase 2: {files} tiles, {:.2} GB, {:.1} s CPU, {:.1} s wall; checksum {sum:016x}; refused in all: {}",
        bytes as f64 / 1e9,
        cpu_seconds() - t2,
        w2.elapsed().as_secs_f64(),
        refused.len()
    );
    for r in refused.iter().take(10) {
        println!("  refused: {r}");
    }
}
