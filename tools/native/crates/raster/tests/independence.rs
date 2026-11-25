//! Needs no dumps (so it also runs on a PC without the corpus): every kernel gives the same bits whatever the thread count and chunk size, on random inputs of awkward sizes,
//! and the refusals are refusals. (The comparison with numpy is in the parity_* tests.)

use jc3_core::seam::assert_bits;
use jc3_core::KernelError;
use jc3_raster::*;

/// A small xorshift: reproducible inputs without a dependency.
struct Rng(u64);
impl Rng {
    fn next(&mut self) -> f64 {
        self.0 ^= self.0 << 13;
        self.0 ^= self.0 >> 7;
        self.0 ^= self.0 << 17;
        (self.0 >> 11) as f64 / (1u64 << 53) as f64
    }
}

fn settings() -> Vec<Opts> {
    vec![Opts::default(), Opts::jobs(1).with_chunk(1), Opts::jobs(2).with_chunk(3), Opts::jobs(3).with_chunk(7), Opts::jobs(8).with_chunk(100), Opts::jobs(5)]
}

#[test]
fn detail_and_noise_do_not_depend_on_threads_or_chunks() {
    let mut r = Rng(0x9e3779b97f4a7c15);
    let n = 3001;
    let x: Vec<f64> = (0..n).map(|_| r.next() * 60000.0 - 30000.0).collect();
    let z: Vec<f64> = (0..n).map(|_| r.next() * 60000.0 - 30000.0).collect();
    let rough: Vec<f32> = (0..n).map(|_| if r.next() < 0.5 { 0.0 } else { r.next() as f32 }).collect();
    let p = DetailParams { wavelengths: vec![256.0, 128.0, 64.0, 32.0, 16.0, 8.0], hurst: 0.85, seed: 11 };
    let mut base = vec![0.0f32; n];
    detail(&x, &z, Some(&rough), &p, &mut base, Opts::default()).unwrap();
    let mut base_noise = vec![0.0f64; n];
    noise::noise_slice(&x, &z, 7919, &mut base_noise, Opts::default());
    for o in settings() {
        let mut got = vec![0.0f32; n];
        detail(&x, &z, Some(&rough), &p, &mut got, o).unwrap();
        assert_bits(&format!("detail {o:?}"), &got, &base);
        let mut gn = vec![0.0f64; n];
        noise::noise_slice(&x, &z, 7919, &mut gn, o);
        assert_bits(&format!("noise {o:?}"), &gn, &base_noise);
    }
}

#[test]
fn the_ridge_decision_is_on_the_whole_array() {
    let mut r = Rng(42);
    let n = 2000;
    let x: Vec<f64> = (0..n).map(|_| r.next() * 1000.0).collect();
    let z: Vec<f64> = (0..n).map(|_| r.next() * 1000.0).collect();
    // rough is zero everywhere except the last node: a chunk without it must not decide "no ridged branch"
    let mut rough = vec![0.0f32; n];
    rough[n - 1] = 0.5;
    assert!(rough_branch(&rough));
    let p = DetailParams { wavelengths: vec![256.0, 128.0, 64.0, 32.0, 16.0, 8.0], hurst: 0.85, seed: 11 };
    let mut whole = vec![0.0f32; n];
    detail(&x, &z, Some(&rough), &p, &mut whole, Opts::default()).unwrap();
    for o in settings() {
        let mut got = vec![0.0f32; n];
        detail(&x, &z, Some(&rough), &p, &mut got, o).unwrap();
        assert_bits(&format!("{o:?}"), &got, &whole);
    }
    let mut plain = vec![0.0f32; n];
    detail(&x, &z, None, &p, &mut plain, Opts::default()).unwrap();
    assert!(whole.iter().zip(&plain).any(|(a, b)| a.to_bits() != b.to_bits()), "the ridged branch changes something");
    // NaN in rough: numpy's max is NaN, NaN > 0 is false, no ridged branch
    rough[3] = f32::NAN;
    assert!(!rough_branch(&rough));
}

#[test]
fn waterline_filters_and_horizon_do_not_depend_on_threads_or_chunks() {
    let mut r = Rng(7);
    let (rows, cols) = (37, 53);
    let h: Vec<f32> = (0..rows * cols).map(|i| ((r.next() * 12.0 - 6.0) + (i / cols) as f64 * 0.02) as f32).collect();
    let base = waterline_limit(&h, rows, cols, 1.3, 4.0, 9, Opts::default()).unwrap();
    for o in settings() {
        assert_bits(&format!("waterline {o:?}"), &waterline_limit(&h, rows, cols, 1.3, 4.0, 9, o).unwrap(), &base);
    }
    let sq = square_filter(&h, rows, cols, 7, true, Opts::default()).unwrap();
    let cl = closing(&h, rows, cols, 9, Opts::default()).unwrap();
    let bm = box_mean(&h, rows, cols, 6, Opts::default()).unwrap();
    let ls = local_std(&h, rows, cols, 4, Opts::default()).unwrap();
    for o in settings() {
        assert_bits(&format!("square {o:?}"), &square_filter(&h, rows, cols, 7, true, o).unwrap(), &sq);
        assert_bits(&format!("closing {o:?}"), &closing(&h, rows, cols, 9, o).unwrap(), &cl);
        assert_bits(&format!("box_mean {o:?}"), &box_mean(&h, rows, cols, 6, o).unwrap(), &bm);
        assert_bits(&format!("local_std {o:?}"), &local_std(&h, rows, cols, 4, o).unwrap(), &ls);
    }
    // a 2,048 m world: 257 x 257 grid nodes, 128 x 128 texels
    let gn = 257;
    let g: Vec<f32> = (0..gn * gn).map(|i| (1024.0 + 40.0 * ((i % gn) as f64 * 0.05).sin() + r.next() * 3.0) as f32).collect();
    let (ux, uz, tan_e) = (0.6, 0.8, 0.35);
    let base = horizon_lines(&g, gn, 2048.0, ux, uz, tan_e, Opts::default()).unwrap();
    let base_v = horizon_values(&base.h, base.nq, base.ns, base.s_lo, base.q_lo, 2048.0, 128, ux, uz, tan_e, &g, gn, Opts::default()).unwrap();
    let base_b = horizon_encode(&base_v, 128, 8.0, Opts::default()).unwrap();
    for o in settings() {
        let l = horizon_lines(&g, gn, 2048.0, ux, uz, tan_e, o).unwrap();
        assert_bits(&format!("lines {o:?}"), &l.h, &base.h);
        let v = horizon_values(&l.h, l.nq, l.ns, l.s_lo, l.q_lo, 2048.0, 128, ux, uz, tan_e, &g, gn, o).unwrap();
        assert_bits(&format!("values {o:?}"), &v, &base_v);
        assert_eq!(horizon_encode(&v, 128, 8.0, o).unwrap(), base_b, "encode {o:?}");
    }
}

#[test]
fn block_encoders_do_not_depend_on_threads_or_chunks() {
    let mut r = Rng(99);
    let n = 701;
    let v: Vec<f32> = (0..n * 16).map(|_| (r.next() * 255.0) as f32).collect();
    let px: Vec<f32> = (0..n * 48).map(|_| (r.next() * 255.0) as f32).collect();
    let (mut b4, mut b1) = (vec![0u8; n * 8], vec![0u8; n * 8]);
    bc4_encode_blocks(&v, &mut b4, Opts::default()).unwrap();
    bc1_encode_blocks(&px, &mut b1, Opts::default()).unwrap();
    for o in settings() {
        let (mut g4, mut g1) = (vec![0u8; n * 8], vec![0u8; n * 8]);
        bc4_encode_blocks(&v, &mut g4, o).unwrap();
        bc1_encode_blocks(&px, &mut g1, o).unwrap();
        assert_eq!(g4, b4, "bc4 {o:?}");
        assert_eq!(g1, b1, "bc1 {o:?}");
    }
}

#[test]
fn what_the_kernels_cannot_answer_is_refused_not_guessed() {
    // BC1: a NaN pixel makes the covariance NaN, which numpy's eigh would raise on: refuse, Python decides
    let mut px = vec![10.0f32; 48];
    px[5] = f32::NAN;
    let mut out = [0u8; 8];
    assert!(matches!(bc1_encode_blocks(&px, &mut out, Opts::default()), Err(KernelError::Refused(_))));
    // shapes
    assert!(matches!(bc1_encode_blocks(&px[..47], &mut out, Opts::default()), Err(KernelError::BadInput(_))));
    assert!(waterline_limit(&[0.0; 5], 2, 3, 1.3, 4.0, 1, Opts::default()).is_err());
    assert!(square_filter(&[0.0f32; 5], 2, 3, 3, true, Opts::default()).is_err());
    assert!(horizon_encode(&[0.0; 15], 4, 8.0, Opts::default()).is_err());
    assert!(detail(&[0.0], &[0.0, 1.0], None, &DetailParams { wavelengths: vec![1.0; 6], hurst: 0.5, seed: 1 }, &mut [0.0], Opts::default()).is_err());
}
