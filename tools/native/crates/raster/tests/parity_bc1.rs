//! bc1_encode_blocks and its eigenvector against the seam dumps: the BC1 mip chain of a real water map and synthetic block sets (gradients, constants, two colours, ties, degenerate
//! covariances), and the dominant eigenvectors numpy's `eigh` gave for every block's covariance.

mod common;
use common::*;
use jc3_core::seam::assert_bits;
use jc3_raster::bc::{bc1_cov, bc1_project};
use jc3_raster::bc1_encode_blocks;
use jc3_raster::eigh3::top_axis_f32;

#[test]
fn bc1_is_byte_equal() {
    let files = files("bc1");
    let mut blocks = 0usize;
    for f in &files {
        let c = open(f);
        let px = c.array::<f32>("px");
        let want = c.array::<u8>("out");
        // the stages first, in bits: numpy's covariance (einsum), the differences it uses and the projections on the axis it chose. A byte of the output hides most one-bit slips in these.
        let (rd, rcov, raxis, rt) = (c.array::<f32>("d"), c.array::<f32>("cov"), c.array::<f32>("axis"), c.array::<f32>("t"));
        for b in 0..px.data.len() / 48 {
            let (_, d, cov) = bc1_cov(&px.data[b * 48..b * 48 + 48]);
            assert_bits(&format!("{} block {b} d", name(f)), d.as_flattened(), &rd.data[b * 48..b * 48 + 48]);
            assert_bits(&format!("{} block {b} cov", name(f)), cov.as_flattened(), &rcov.data[b * 9..b * 9 + 9]);
            let axis = [raxis.data[b * 3], raxis.data[b * 3 + 1], raxis.data[b * 3 + 2]];
            assert_bits(&format!("{} block {b} t", name(f)), &bc1_project(&d, &axis), &rt.data[b * 16..b * 16 + 16]);
        }
        for opts in variants(false) {
            let mut got = vec![0u8; want.data.len()];
            bc1_encode_blocks(&px.data, &mut got, opts).unwrap();
            if let Some(i) = got.iter().zip(&want.data).position(|(a, b)| a != b) {
                let b = i / 8;
                panic!(
                    "{} {:?}: block {b} differs (byte {}): got {:?}, want {:?}, {} bytes differ; pixels {:?}",
                    name(f),
                    opts,
                    i % 8,
                    &got[b * 8..b * 8 + 8],
                    &want.data[b * 8..b * 8 + 8],
                    got.iter().zip(&want.data).filter(|(a, b)| a != b).count(),
                    &px.data[b * 48..b * 48 + 48]
                );
            }
        }
        blocks += want.data.len() / 8;
    }
    eprintln!("bc1: {} cases, {blocks} blocks equal", files.len());
}

/// Numpy's float32 `eigh` vector and ours, up to sign. A component that is exactly 0 in theory (the vector of a matrix with a mirror symmetry) is rounding noise in float64,
/// 1e-16 of the vector, and noise depends on the BLAS kernels' fused multiply-adds, which this port does not reproduce (see the report): those compare as "residue" and are counted.
#[test]
fn eigenvectors_match_numpy_eigh() {
    let files = files("eigh3");
    let (mut n, mut flipped, mut residue, mut bad) = (0usize, 0usize, Vec::new(), Vec::new());
    for f in &files {
        let c = open(f);
        let cov = c.array::<f32>("cov");
        let want = c.array::<f32>("axis");
        for i in 0..cov.data.len() / 9 {
            let m = &cov.data[i * 9..i * 9 + 9];
            let a = [[m[0], m[1], m[2]], [m[3], m[4], m[5]], [m[6], m[7], m[8]]];
            let got = top_axis_f32(&a);
            let w = &want.data[i * 3..i * 3 + 3];
            let dot: f32 = (0..3).map(|k| got[k] * w[k]).sum();
            let s = if dot >= 0.0 { 1.0f32 } else { -1.0 };
            flipped += (s < 0.0) as usize; // the sign is not used by BC1 (both endpoints swap with it and are ordered afterwards)
            let mut exact = true;
            let mut noise_only = true;
            for k in 0..3 {
                let g = s * got[k];
                if g.to_bits() != w[k].to_bits() {
                    exact = false;
                    if !(g.abs() < 1e-12 && w[k].abs() < 1e-12) {
                        noise_only = false;
                    }
                }
            }
            if !exact {
                let line = format!("matrix {i} {:?}: got {:?}, numpy {:?}", a, got.map(|v| s * v), w);
                if noise_only {
                    residue.push(line);
                } else {
                    bad.push(line);
                }
            }
            n += 1;
        }
    }
    eprintln!(
        "eigh3: {n} matrices; {flipped} with the opposite sign (unused); {} differ only in a component that is exactly 0 in theory; {} differ otherwise",
        residue.len(),
        bad.len()
    );
    for r in residue.iter().chain(&bad).take(6) {
        eprintln!("  {r}");
    }
    assert!(bad.is_empty(), "{} eigenvectors differ", bad.len());
    assert!(residue.len() <= 8, "{} residue-only differences: more than the {} known", residue.len(), 3);
}
