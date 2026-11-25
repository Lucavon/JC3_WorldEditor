//! CPU-second timings of the raster kernels on the inputs of the seam dumps (and, for the horizon, on a full 65 km ground grid), for the comparison with numpy that
//! tools/native/parity/bench_raster.py prints. Single thread (jobs = 1) is the figure that is comparable with numpy; eight threads are shown for the wall clock.
//!
//!     cargo run --release -p jc3-raster --example bench_raster [-- world_grid.npy ux uz tan_e]
//!
//! One JSON line per kernel on stdout: {"kernel", "cpu_s" (1 thread), "wall8_s" (8 threads), "size"}. Numbers taken on a machine other sessions use are dirty.

use jc3_core::seam::{case_files, Case};
use jc3_raster::detail::{detail, DetailParams};
use jc3_raster::noise::noise_slice;
use jc3_raster::*;
use std::time::Instant;

#[repr(C)]
#[derive(Default, Clone, Copy)]
struct FileTime {
    lo: u32,
    hi: u32,
}

extern "system" {
    fn GetCurrentProcess() -> isize;
    fn GetProcessTimes(h: isize, creation: *mut FileTime, exit: *mut FileTime, kernel: *mut FileTime, user: *mut FileTime) -> i32;
}

/// User + kernel CPU seconds of this process.
fn cpu() -> f64 {
    let (mut a, mut b, mut k, mut u) = (FileTime::default(), FileTime::default(), FileTime::default(), FileTime::default());
    unsafe { GetProcessTimes(GetCurrentProcess(), &mut a, &mut b, &mut k, &mut u) };
    let t = |f: FileTime| ((f.hi as u64) << 32 | f.lo as u64) as f64 * 1e-7;
    t(k) + t(u)
}

/// The best of `reps` timings: (cpu seconds, wall seconds) of one run. A run shorter than 0.4 s is repeated inside the timing (Windows counts CPU time in 15.6 ms ticks).
fn best<F: FnMut()>(reps: usize, mut f: F) -> (f64, f64) {
    let w = Instant::now();
    f();
    let one = w.elapsed().as_secs_f64().max(1e-6);
    let inner = ((0.4 / one).ceil() as usize).max(1);
    let mut out = (f64::MAX, f64::MAX);
    for _ in 0..reps {
        let (c0, w0) = (cpu(), Instant::now());
        for _ in 0..inner {
            f();
        }
        let (c, w) = ((cpu() - c0) / inner as f64, w0.elapsed().as_secs_f64() / inner as f64);
        if c < out.0 {
            out = (c, w);
        }
    }
    out
}

fn report(kernel: &str, size: &str, one: (f64, f64), eight: (f64, f64)) {
    println!("{{\"kernel\": \"{kernel}\", \"size\": \"{size}\", \"cpu_s\": {:.4}, \"wall_s\": {:.4}, \"cpu8_s\": {:.4}, \"wall8_s\": {:.4}}}", one.0, one.1, eight.0, eight.1);
}

fn case(kernel: &str, prefix: &str) -> Option<Case> {
    case_files(&format!("raster/{kernel}")).into_iter().find(|f| f.file_name().unwrap().to_string_lossy().starts_with(prefix)).map(|f| Case::open(&f).unwrap())
}

fn main() {
    let o1 = Opts::jobs(1);
    let o8 = Opts::jobs(8);
    // noise and detail on the nodes of a whole relief cell
    if let Some(c) = case("detail", "cell_000") {
        let (gx, gz, act) = (c.array::<f64>("gx").data, c.array::<f64>("gz").data, c.array::<u8>("act"));
        let (rows, cols) = act.dims2();
        let (mut x, mut z) = (Vec::new(), Vec::new());
        for r in 0..rows {
            for k in 0..cols {
                if act.data[r * cols + k] != 0 {
                    x.push(gx[k]);
                    z.push(gz[r]);
                }
            }
        }
        let rough = c.array::<f32>("rough").data;
        let p = DetailParams { wavelengths: c.array::<f64>("lam").data, hurst: c.array::<f64>("hurst").data[0], seed: c.num("seed") as i64 };
        let n = x.len();
        let mut out = vec![0.0f32; n];
        let a = best(3, || {
            detail(&x, &z, Some(&rough), &p, &mut out, o1).unwrap();
            std::hint::black_box(&out);
        });
        let b = best(3, || {
            detail(&x, &z, Some(&rough), &p, &mut out, o8).unwrap();
            std::hint::black_box(&out);
        });
        report("detail", &format!("{n} nodes"), a, b);
        let mut o = vec![0.0f64; n];
        let a = best(3, || {
            noise_slice(&x, &z, 11, &mut o, o1);
            std::hint::black_box(&o);
        });
        let b = best(3, || {
            noise_slice(&x, &z, 11, &mut o, o8);
            std::hint::black_box(&o);
        });
        report("noise", &format!("{n} points"), a, b);
    }
    if let Some(c) = case("waterline_limit", "cell_000") {
        let h = c.array::<f32>("h");
        let (rows, cols) = h.dims2();
        let par = c.array::<f64>("par").data;
        let sweeps = c.num("sweeps") as u32;
        let a = best(2, || {
            waterline_limit(&h.data, rows, cols, par[0], par[1], sweeps, o1).unwrap();
        });
        let b = best(2, || {
            waterline_limit(&h.data, rows, cols, par[0], par[1], sweeps, o8).unwrap();
        });
        report("waterline_limit", &format!("{rows}x{cols}, {sweeps} sweeps"), a, b);
    }
    if let Some(c) = case("local_std", "mountain_000") {
        let a = c.array::<f32>("a");
        let (rows, cols) = a.dims2();
        let x = best(3, || {
            local_std(&a.data, rows, cols, 4, o1).unwrap();
        });
        let y = best(3, || {
            local_std(&a.data, rows, cols, 4, o8).unwrap();
        });
        report("local_std", &format!("{rows}x{cols}, k 4"), x, y);
    }
    if let Some(c) = case("square_filter", "mountain_000") {
        let a = c.array::<f32>("a");
        let (rows, cols) = a.dims2();
        let x = best(3, || {
            square_filter(&a.data, rows, cols, 5, true, o1).unwrap();
        });
        let y = best(3, || {
            square_filter(&a.data, rows, cols, 5, true, o8).unwrap();
        });
        report("square_filter", &format!("{rows}x{cols}, k 5"), x, y);
    }
    if let Some(c) = case("closing", "smoothed_000") {
        let a = c.array::<f32>("a");
        let (rows, cols) = a.dims2();
        let k = c.num("k") as usize;
        let x = best(3, || {
            closing(&a.data, rows, cols, k, o1).unwrap();
        });
        let y = best(3, || {
            closing(&a.data, rows, cols, k, o8).unwrap();
        });
        report("closing", &format!("{rows}x{cols}, k {k}"), x, y);
    }
    if let Some(c) = case("box_mean", "smoothed_000") {
        let a = c.array::<f32>("a");
        let (rows, cols) = a.dims2();
        let k = c.num("k") as usize;
        let x = best(3, || {
            box_mean(&a.data, rows, cols, k, o1).unwrap();
        });
        let y = best(3, || {
            box_mean(&a.data, rows, cols, k, o8).unwrap();
        });
        report("box_mean", &format!("{rows}x{cols}, k {k}"), x, y);
    }
    // the horizon on a seam slice (16 km world) ...
    if let Some(c) = case("horizon", "BIG_k15") {
        let g = c.array::<f32>("g");
        let par = c.array::<f64>("par").data;
        horizon_bench("horizon_lines+values+bc4 (16 km world)", &g.data, c.num("gn") as usize, c.num("n") as usize, par[0], par[1], par[2], par[3], par[6]);
    }
    // ... and on a full 65 km ground grid when a path is given (written by bench_raster.py)
    let args: Vec<String> = std::env::args().collect();
    if args.len() >= 5 {
        let g = jc3_core::npy::read::<f32>(std::path::Path::new(&args[1])).unwrap();
        let gn = g.shape[0];
        let side = (gn - 1) as f64 * 8.0;
        let (ux, uz, tan_e): (f64, f64, f64) = (args[2].parse().unwrap(), args[3].parse().unwrap(), args[4].parse().unwrap());
        horizon_bench("horizon_lines+values+bc4 (65 km world, slice 15)", &g.data, gn, (side / 16.0) as usize, side, ux, uz, tan_e, 8.0);
        let blocks_path = std::path::Path::new(&args[1]).with_file_name("bc1_blocks.npy");
        if blocks_path.exists() {
            let b = jc3_core::npy::read::<f32>(&blocks_path).unwrap();
            let nb = b.shape[0];
            let mut out = vec![0u8; nb * 8];
            let x = best(2, || bc1_encode_blocks(&b.data, &mut out, o1).unwrap());
            let y = best(2, || bc1_encode_blocks(&b.data, &mut out, o8).unwrap());
            report("bc1", &format!("{nb} blocks"), x, y);
        }
    }
}

#[allow(clippy::too_many_arguments)]
fn horizon_bench(label: &str, g: &[f32], gn: usize, n: usize, side: f64, ux: f64, uz: f64, tan_e: f64, bias: f64) {
    let stage = |opts: Opts| {
        let t = Instant::now();
        let c0 = cpu();
        let hl = horizon_lines(g, gn, side, ux, uz, tan_e, opts).unwrap();
        let (cl, wl) = (cpu() - c0, t.elapsed().as_secs_f64());
        let (t, c0) = (Instant::now(), cpu());
        let vals = horizon_values(&hl.h, hl.nq, hl.ns, hl.s_lo, hl.q_lo, side, n, ux, uz, tan_e, g, gn, opts).unwrap();
        let (cv, wv) = (cpu() - c0, t.elapsed().as_secs_f64());
        let (t, c0) = (Instant::now(), cpu());
        let blocks = horizon_encode(&vals, n, bias, opts).unwrap();
        let (cb, wb) = (cpu() - c0, t.elapsed().as_secs_f64());
        (hl.nq * hl.ns, blocks.len(), [cl, cv, cb], [wl, wv, wb])
    };
    let (samples, nbytes, c1, w1) = stage(Opts::jobs(1));
    let (_, _, c8, w8) = stage(Opts::jobs(8));
    println!(
        "{{\"kernel\": \"{label}\", \"size\": \"{samples} line samples, {n}x{n} texels, {nbytes} B\", \"lines_cpu_s\": {:.4}, \"values_cpu_s\": {:.4}, \"bc4_cpu_s\": {:.4}, \"cpu_s\": {:.4}, \"wall8_s\": {:.4}, \"cpu8_s\": {:.4}, \"lines_wall8_s\": {:.4}, \"values_wall8_s\": {:.4}, \"bc4_wall8_s\": {:.4}}}",
        c1[0],
        c1[1],
        c1[2],
        c1.iter().sum::<f64>(),
        w8.iter().sum::<f64>(),
        c8.iter().sum::<f64>(),
        w8[0],
        w8[1],
        w8[2]
    );
    let _ = w1;
}
