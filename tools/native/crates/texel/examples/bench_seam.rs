//! Times the texel kernel on seam cases (whole patches) and prints one JSON line per case: the thread's CPU seconds of `Kernel::texel_classes` alone, the best of
//! `BATCHES` batches of runs lasting `BATCH_S` seconds each (the thread clock ticks every 15.6 ms, so a batch is divided by its run count), with the answer's checksum compared to the reference's
//! (`chk`, `cls`). Used by tools/native/parity/bench_texel.py (Gate 2):
//!
//!     cargo run --release -p jc3-texel --example bench_seam -- build/opt/oracle/seams/texel_bench

use jc3_texel::kernel::Kernel;
use jc3_texel::seamio::{with_case, CtxCache};
use std::path::PathBuf;

#[repr(C)]
#[derive(Default, Clone, Copy)]
struct FileTime {
    lo: u32,
    hi: u32,
}

extern "system" {
    fn GetCurrentThread() -> isize;
    fn GetThreadTimes(h: isize, creation: *mut FileTime, exit: *mut FileTime, kernel: *mut FileTime, user: *mut FileTime) -> i32;
}

/// The calling thread's CPU time (kernel + user) in seconds.
fn thread_cpu() -> f64 {
    let (mut c, mut e, mut k, mut u) = (FileTime::default(), FileTime::default(), FileTime::default(), FileTime::default());
    unsafe { GetThreadTimes(GetCurrentThread(), &mut c, &mut e, &mut k, &mut u) };
    let t = |f: FileTime| ((f.hi as u64) << 32 | f.lo as u64) as f64 * 1e-7;
    t(k) + t(u)
}

const BATCHES: usize = 3;
const BATCH_S: f64 = 0.4;

fn main() {
    let dir = PathBuf::from(std::env::args().nth(1).expect("the folder of the bench cases"));
    let mut files: Vec<PathBuf> = std::fs::read_dir(&dir)
        .expect("the folder")
        .filter_map(|e| Some(e.ok()?.path()))
        .filter(|p| p.extension().is_some_and(|x| x == "seam") && !p.to_string_lossy().ends_with(".ctx.seam"))
        .collect();
    files.sort();
    let mut cache = CtxCache::new();
    for f in &files {
        let name = f.file_stem().unwrap().to_string_lossy().to_string();
        let res = with_case(f, &mut cache, |r| {
            let mut k = Kernel::new();
            let mut cls = vec![0u8; r.total];
            let mut mem = vec![0.0f64; if r.soft { r.total * r.nm } else { 0 }];
            let mut best = f64::INFINITY;
            let w0 = std::time::Instant::now();
            k.texel_classes(r.tables, r.patch, r.blocks, &mut cls, &mut mem).expect("the kernel");
            let iters = ((BATCH_S / w0.elapsed().as_secs_f64().max(1e-4)) as usize).clamp(1, 200);
            for _ in 0..BATCHES {
                let t0 = thread_cpu();
                for _ in 0..iters {
                    k.texel_classes(r.tables, r.patch, r.blocks, &mut cls, &mut mem).expect("the kernel");
                }
                best = best.min((thread_cpu() - t0) / iters as f64);
            }
            let want = r.case.array::<u8>("cls").data;
            let mut ok = cls == want;
            if r.soft {
                let chk = r.case.array::<u64>("chk").data;
                let (mut x, mut s, mut nz) = (0u64, 0u64, 0u64);
                for v in &mem {
                    let b = v.to_bits();
                    x ^= b;
                    s = s.wrapping_add(b);
                    nz += (b != 0) as u64;
                }
                ok &= [x, s, nz] == [chk[0], chk[1], chk[2]];
            }
            (best, r.total, r.blocks.len(), ok)
        });
        match res {
            Ok((cpu, texels, calls, ok)) => println!("{{\"case\": \"{name}\", \"texels\": {texels}, \"calls\": {calls}, \"kernel_cpu_s\": {cpu:.6}, \"same_answer\": {ok}}}"),
            Err(e) => println!("{{\"case\": \"{name}\", \"error\": \"{e}\"}}"),
        }
    }
}
