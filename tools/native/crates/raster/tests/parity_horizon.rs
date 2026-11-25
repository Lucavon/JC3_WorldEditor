//! horizon_lines, horizon_values and the BC4 tail of horizon_slice against the seam dumps (real slices of the Europe ground: 8,192 m and 16,384 m worlds, grazing to high suns),
//! bit by bit, at several thread counts and chunk sizes (lines, output rows and block rows per piece).

mod common;
use common::*;
use jc3_core::seam::assert_bits;
use jc3_raster::{bc4_encode_blocks, horizon_encode, horizon_lines, horizon_values};

#[test]
fn horizon_is_bit_equal() {
    let files = files("horizon");
    let mut samples = 0usize;
    for f in &files {
        let c = open(f);
        let g = c.array::<f32>("g");
        let gn = c.num("gn") as usize;
        let n = c.num("n") as usize;
        let par = c.array::<f64>("par").data; // side, ux, uz, tan_e, s_lo, q_lo, bias
        let (side, ux, uz, tan_e, bias) = (par[0], par[1], par[2], par[3], par[6]);
        let want_lines = c.array::<f32>("lines");
        let want_values = c.array::<f32>("values");
        let want_blocks = c.array::<u8>("blocks");
        let (nq, ns) = want_lines.dims2();
        assert_eq!((nq as f64, ns as f64), (c.num("nq"), c.num("ns")), "{}: dims in the dump", name(f));
        for opts in variants(false) {
            let hl = horizon_lines(&g.data, gn, side, ux, uz, tan_e, opts).unwrap();
            assert_eq!((hl.s_lo.to_bits(), hl.q_lo.to_bits(), hl.ns, hl.nq), (par[4].to_bits(), par[5].to_bits(), ns, nq), "{} {:?}: the line field's frame", name(f), opts);
            assert_bits(&format!("{} lines {:?}", name(f), opts), &hl.h, &want_lines.data);
            // the values from the line field that was computed here, then the BC4 blocks from the values
            let vals = horizon_values(&hl.h, hl.nq, hl.ns, hl.s_lo, hl.q_lo, side, n, ux, uz, tan_e, &g.data, gn, opts).unwrap();
            assert_bits(&format!("{} values {:?}", name(f), opts), &vals, &want_values.data);
            let blocks = horizon_encode(&vals, n, bias, opts).unwrap();
            assert_eq!(blocks.len(), want_blocks.data.len(), "{}: block bytes", name(f));
            if let Some(i) = blocks.iter().zip(&want_blocks.data).position(|(a, b)| a != b) {
                panic!(
                    "{} {:?}: BC4 bytes differ at {i}: got {}, want {} ({} differ)",
                    name(f),
                    opts,
                    blocks[i],
                    want_blocks.data[i],
                    blocks.iter().zip(&want_blocks.data).filter(|(a, b)| a != b).count()
                );
            }
        }
        samples += nq * ns;
    }
    eprintln!("horizon: {} slices, {samples} line samples, values and BC4 bytes equal at 5 thread / chunk settings", files.len());
}

#[test]
fn horizon_values_refuses_other_pitches() {
    // 16 m texels are part of the contract (the reference asserts it); the kernel refuses what it cannot answer exactly
    let g = vec![0.0f32; 33 * 33];
    let lines = vec![0.0f32; 4 * 4];
    assert!(horizon_values(&lines, 4, 4, 0.0, 0.0, 256.0, 8, 0.6, 0.8, 0.5, &g, 33, Default::default()).is_err());
}

#[test]
fn bc4_horizon_calls_are_bit_equal() {
    let files = files("bc4");
    let mut blocks = 0usize;
    for f in &files {
        let c = open(f);
        let v = c.array::<f32>("v");
        let want = c.array::<u8>("out");
        for opts in variants(false) {
            let mut got = vec![0u8; want.data.len()];
            bc4_encode_blocks(&v.data, &mut got, opts).unwrap();
            if let Some(i) = got.iter().zip(&want.data).position(|(a, b)| a != b) {
                panic!("{} {:?}: byte {i} (block {}) differs: got {}, want {}", name(f), opts, i / 8, got[i], want.data[i]);
            }
        }
        blocks += want.data.len() / 8;
    }
    eprintln!("bc4: {} cases, {blocks} blocks equal", files.len());
}
