//! terrain_coast.waterline_limit against the seam dumps, bit by bit: relief blocks after the shore step (coasts that move, blocks it leaves alone, open sea), a whole cell, and other
//! step / band / sweep settings. Rows per piece and threads change nothing.

mod common;
use common::*;
use jc3_core::seam::assert_bits;
use jc3_raster::waterline_limit;

#[test]
fn waterline_limit_is_bit_equal() {
    let files = files("waterline_limit");
    let (mut nodes, mut moved) = (0usize, 0usize);
    for f in &files {
        let c = open(f);
        let h = c.array::<f32>("h");
        let want = c.array::<f32>("out");
        let (rows, cols) = h.dims2();
        let par = c.array::<f64>("par").data;
        let sweeps = c.num("sweeps") as u32;
        for opts in variants(false) {
            let got = waterline_limit(&h.data, rows, cols, par[0], par[1], sweeps, opts).unwrap();
            assert_bits(&format!("{} {:?}", name(f), opts), &got, &want.data);
        }
        nodes += h.data.len();
        moved += h.data.iter().zip(&want.data).filter(|(a, b)| a.to_bits() != b.to_bits()).count();
    }
    eprintln!("waterline_limit: {} cases, {nodes} nodes bit-equal ({moved} of them changed by the limit)", files.len());
}
