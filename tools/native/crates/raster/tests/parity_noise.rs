//! terrain_shape.noise against the seam dumps of tools/native/parity/dump_raster.py, bit by bit, at several thread counts and chunk sizes.

mod common;
use common::*;
use jc3_core::seam::assert_bits;
use jc3_raster::noise::noise_slice;

#[test]
fn noise_is_bit_equal() {
    let mut points = 0usize;
    let files = files("noise");
    for f in &files {
        let c = open(f);
        let (x, z, want) = (c.array::<f64>("x"), c.array::<f64>("z"), c.array::<f64>("out"));
        let seed = c.num("seed") as i64;
        for opts in variants(true) {
            let mut got = vec![0.0f64; x.data.len()];
            noise_slice(&x.data, &z.data, seed, &mut got, opts);
            assert_bits(&format!("{} {:?}", name(f), opts), &got, &want.data);
        }
        points += x.data.len();
    }
    eprintln!("noise: {} cases, {points} points bit-equal at 5 thread / chunk settings", files.len());
}
