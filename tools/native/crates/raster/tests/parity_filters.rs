//! earth_vec's box_mean, local_std, square_filter and closing against the seam dumps, bit by bit: the calls of the relief sequence (shore_adaptive's 5 x 5 maximum, build_cell's local_std,
//! smoothed_relief's closing over 509 and box mean over 255) and synthetic arrays (narrow shapes, window sizes up to 255, ties, signed zeros, NaN), float32 and float64.

mod common;
use common::*;
use jc3_core::seam::assert_bits;
use jc3_raster::{box_mean, closing, local_std, square_filter};

#[test]
fn box_mean_is_bit_equal() {
    let files = files("box_mean");
    for f in &files {
        let c = open(f);
        let k = c.num("k") as usize;
        let want = c.array::<f64>("out");
        let (rows, cols) = want.dims2();
        for opts in variants(false) {
            let got =
                if dtype(&c, "a") == "<f4" { box_mean(&c.array::<f32>("a").data, rows, cols, k, opts) } else { box_mean(&c.array::<f64>("a").data, rows, cols, k, opts) }.unwrap();
            assert_bits(&format!("{} {:?}", name(f), opts), &got, &want.data);
        }
    }
    eprintln!("box_mean: {} cases bit-equal", files.len());
}

#[test]
fn local_std_is_bit_equal() {
    let files = files("local_std");
    for f in &files {
        let c = open(f);
        let a = c.array::<f32>("a");
        let want = c.array::<f32>("out");
        let (rows, cols) = a.dims2();
        for opts in variants(false) {
            let got = local_std(&a.data, rows, cols, c.num("k") as usize, opts).unwrap();
            assert_bits(&format!("{} {:?}", name(f), opts), &got, &want.data);
        }
    }
    eprintln!("local_std: {} cases bit-equal", files.len());
}

#[test]
fn square_filter_is_bit_equal() {
    let files = files("square_filter");
    for f in &files {
        let c = open(f);
        let (k, is_max) = (c.num("k") as usize, c.num("is_max") as i64 == 1);
        let (rows, cols) = if dtype(&c, "a") == "<f4" { c.array::<f32>("a").dims2() } else { c.array::<f64>("a").dims2() };
        for opts in variants(false) {
            if dtype(&c, "a") == "<f4" {
                let got = square_filter(&c.array::<f32>("a").data, rows, cols, k, is_max, opts).unwrap();
                assert_bits(&format!("{} {:?}", name(f), opts), &got, &c.array::<f32>("out").data);
            } else {
                let got = square_filter(&c.array::<f64>("a").data, rows, cols, k, is_max, opts).unwrap();
                assert_bits(&format!("{} {:?}", name(f), opts), &got, &c.array::<f64>("out").data);
            }
        }
    }
    eprintln!("square_filter: {} cases bit-equal", files.len());
}

#[test]
fn closing_is_bit_equal() {
    let files = files("closing");
    for f in &files {
        let c = open(f);
        let k = c.num("k") as usize;
        let rows_cols = if dtype(&c, "a") == "<f4" { c.array::<f32>("a").dims2() } else { c.array::<f64>("a").dims2() };
        for opts in variants(false) {
            if dtype(&c, "a") == "<f4" {
                let got = closing(&c.array::<f32>("a").data, rows_cols.0, rows_cols.1, k, opts).unwrap();
                assert_bits(&format!("{} {:?}", name(f), opts), &got, &c.array::<f32>("out").data);
            } else {
                let got = closing(&c.array::<f64>("a").data, rows_cols.0, rows_cols.1, k, opts).unwrap();
                assert_bits(&format!("{} {:?}", name(f), opts), &got, &c.array::<f64>("out").data);
            }
        }
    }
    eprintln!("closing: {} cases bit-equal", files.len());
}
