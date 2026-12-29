//! CPU seconds of the surface kernel per call, single-threaded, on the cases of the seam dumps. Prints `case seconds` lines: the best of --reps runs of one call on the
//! one thread (`Instant`: the process CPU clock of Windows ticks every 15.6 ms, too coarse for a 2 ms call; the best of several runs leaves out preemption, so it is
//! the CPU time of the call), then per set the total of those and the process CPU time as Windows counts it (user + kernel, over all reps: the check on the sum).
//!
//! The Python side is `dump_surface.py --time` (build/native/surface_py_times_<set>.json); `tools/native/parity/bench_surface.py` joins the two.
//!
//!     cargo run --release -p jc3-surface --example bench_surface -- europe hm_island [--reps 3]

#[path = "../tests/common/mod.rs"]
mod common;

use common::*;
use jc3_core::seam::Case;
use jc3_surface::*;
use std::time::Instant;

#[cfg(windows)]
mod cpu {
    #[link(name = "kernel32")]
    extern "system" {
        fn GetCurrentProcess() -> isize;
        fn GetProcessTimes(h: isize, creation: *mut u64, exit: *mut u64, kernel: *mut u64, user: *mut u64) -> i32;
    }

    /// User + kernel CPU seconds of this process.
    pub fn seconds() -> f64 {
        let (mut c, mut e, mut k, mut u) = (0u64, 0u64, 0u64, 0u64);
        unsafe { GetProcessTimes(GetCurrentProcess(), &mut c, &mut e, &mut k, &mut u) };
        (k + u) as f64 * 1e-7
    }
}

#[cfg(not(windows))]
mod cpu {
    pub fn seconds() -> f64 {
        0.0
    }
}

fn main() {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let reps: usize = args.iter().position(|a| a == "--reps").map_or(3, |i| args[i + 1].parse().unwrap());
    let sets: Vec<&String> = args.iter().filter(|a| !a.starts_with("--") && a.parse::<usize>().is_err()).collect();
    for set in sets {
        let files = set_cases(set);
        if files.is_empty() {
            eprintln!("{set}: no seam dumps");
            continue;
        }
        let h = height_sampler(set);
        let cpu0 = cpu::seconds();
        let mut total = 0.0;
        let mut calls = 0;
        for f in &files {
            let c = Case::open(f).unwrap();
            if c.meta.get("error").is_some() {
                continue;
            }
            let name = file_name(f).trim_end_matches(".seam").to_string();
            let mut best = f64::INFINITY;
            match c.meta["kind"].as_str().unwrap() {
                "mesh" => {
                    let cm = mesh_of(&c);
                    let opts = MeshOpts { fans: c.num("fans") != 0.0, sphere_strict: c.num("sphere_strict") != 0.0, relax: c.num("relax") != 0.0, solid_share: true };
                    for _ in 0..reps {
                        let t0 = Instant::now();
                        let out = write_mesh(h, &cm, &opts, &mut NoSink).unwrap();
                        best = best.min(t0.elapsed().as_secs_f64());
                        std::hint::black_box(&out);
                    }
                }
                _ => {
                    let split = split_of(&c);
                    let origin = c.array::<f64>("origin").data;
                    let gi = GridIn { lod: c.num("lod") as u32, px: c.num("px") as i32, pz: c.num("pz") as i32, ox: origin[0], oz: origin[1], grid: c.num("grid") as usize, split: split.as_ref() };
                    for _ in 0..reps {
                        let t0 = Instant::now();
                        let out = build_patch(h, &gi, &mut NoSink).unwrap();
                        best = best.min(t0.elapsed().as_secs_f64());
                        std::hint::black_box(&out);
                    }
                }
            }
            println!("{name} {best:.6}");
            total += best;
            calls += 1;
        }
        eprintln!("{set}: {calls} calls, {total:.3} s (sum of the best of {reps}); process CPU over all runs {:.3} s ({:.3} s per run)", cpu::seconds() - cpu0, (cpu::seconds() - cpu0) / reps as f64);
    }
}
