//! CPU seconds of the mesher per call, single-threaded, on the cases of the seam dumps. Prints `case seconds` lines: the best of --reps runs of one call on the
//! one thread (`Instant`: the process CPU clock of Windows ticks every 15.6 ms, too coarse for a 2 ms call; the best of several runs leaves out preemption, so it is
//! the CPU time of the call), then per set the total of those and the process CPU time as Windows counts it (user + kernel, over all reps: the check on the sum).
//!
//! The Python side is `dump_mesher.py --time` (build/native/mesher_py_times_<set>.json); `tools/native/parity/bench_mesher.py` joins the two.
//!
//!     cargo run --release -p jc3-mesher --example bench_mesher -- europe hm_island [--reps 3]

#[path = "../tests/common/mod.rs"]
mod common;

use common::*;
use jc3_core::seam::Case;
use jc3_mesher::*;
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
            let call = call_of(&c);
            if call.error.is_some() || call.kind == "fold" {
                continue;
            }
            let name = file_name(f).trim_end_matches(".seam").to_string();
            let mut best = f64::INFINITY;
            for _ in 0..reps {
                let t0 = Instant::now();
                let n = if call.kind == "adaptive" {
                    heightfield_mesh(h, &call.patch, &call.params).map(|o| o.mesh.quads.len())
                } else {
                    uniform_mesh(h, &call.patch, call.grid, call.slope, call.params.tan_from, call.params.tan_to).map(|m| m.quads.len())
                };
                let dt = t0.elapsed().as_secs_f64();
                assert!(n.is_ok(), "{name}: refused");
                best = best.min(dt);
            }
            println!("{name} {best:.6}");
            total += best;
            calls += 1;
        }
        eprintln!("{set}: {calls} calls, {total:.3} s (best of {reps} each), process CPU {:.3} s over all reps", cpu::seconds() - cpu0);
    }
}
