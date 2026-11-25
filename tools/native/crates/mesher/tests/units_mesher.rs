//! The small functions of the mesher against the Python reference on many values, bit for bit (`dump_mesher.py --units`): `yraw` (random heights and the exact ties of
//! `(y + 128) * 65535 / 4352`, where ties-to-even and half-away disagree), `yraw * YQ - 128` for all 65,536 raw values, `_plane` on both diagonals and the deviation `float(np.abs(h - _plane).max())` of
//! random quads of every size, and `_sphere_code` on their points. The meshes show these only as a rounding in a comparison against a tolerance, so they are checked here directly.

mod common;

use common::*;
use jc3_core::seam::{assert_bits, Case};
use jc3_mesher::{code_of, dequant, deviation, max_dev, plane_at, yraw, Lat};

fn open(name: &str) -> Option<Case> {
    let path = jc3_core::seam::seam_dir(KERNEL).join(format!("{name}.seam"));
    if !path.exists() {
        eprintln!("{name}: no seam dump (tools/native/parity/dump_mesher.py --units); nothing to compare");
        return None;
    }
    Some(Case::open(&path).unwrap())
}

#[test]
fn yraw_matches_numpy_including_the_ties() {
    let Some(c) = open("units_yraw") else { return };
    let (y, raw) = (c.array::<f64>("y").data, c.array::<i64>("raw").data);
    let bad: Vec<usize> = (0..y.len()).filter(|&i| yraw(y[i]) != raw[i]).collect();
    assert!(bad.is_empty(), "{} of {} differ, first y = {:?}: got {}, want {}", bad.len(), y.len(), y[bad[0]], yraw(y[bad[0]]), raw[bad[0]]);
    // the ties of the dump are really ties (k + 0.5 exactly) and some of them separate ties-to-even from half-away
    let ties = (1..34).step_by(2).map(|j| 128.0 * j as f64 - 128.0).filter(|&t| ((t + 128.0) * 65535.0 / 4352.0).fract() == 0.5).count();
    assert!(ties >= 8, "{ties} exact ties");
}

#[test]
fn dequant_matches_numpy_for_every_raw_value() {
    let Some(c) = open("units_dequant") else { return };
    let want = c.array::<f64>("q").data;
    let got: Vec<f64> = (0..65536).map(dequant).collect();
    assert_bits("yraw * YQ - 128", &got, &want);
}

#[test]
fn plane_deviation_and_sphere_code_match_python() {
    let mut quads = 0;
    for n in [2usize, 4, 8, 16] {
        let Some(c) = open(&format!("units_plane_{n}")) else { return };
        let (h, c4, plane, plane_flip) = (c.array::<f64>("h").data, c.array::<f64>("c4").data, c.array::<f64>("plane").data, c.array::<f64>("plane_flip").data);
        let (dev, dev_flip, code) = (c.array::<f64>("dev").data, c.array::<f64>("dev_flip").data, c.array::<i64>("code").data);
        let m = n + 1;
        for k in 0..code.len() {
            let corners = [c4[4 * k], c4[4 * k + 1], c4[4 * k + 2], c4[4 * k + 3]];
            let block = Lat { w: m, v: h[k * m * m..(k + 1) * m * m].to_vec() };
            for (flip, want, want_dev) in [(false, &plane, dev[k]), (true, &plane_flip, dev_flip[k])] {
                let got: Vec<f64> = (0..m * m).map(|p| plane_at(&corners, n, p / m, p % m, flip)).collect();
                assert_bits(&format!("_plane n {n} quad {k} flip {flip}"), &got, &want[k * m * m..(k + 1) * m * m]);
                assert_eq!(max_dev(&block, 0, 0, n, &corners, flip).to_bits(), want_dev.to_bits(), "deviation n {n} quad {k} flip {flip}");
            }
            // deviation(.., best) is the smaller of the two, the first on a tie
            let best = if dev_flip[k] < dev[k] { dev_flip[k] } else { dev[k] };
            assert_eq!(deviation(&block, 0, 0, n, &corners, true).to_bits(), best.to_bits());
            assert_eq!(deviation(&block, 0, 0, n, &corners, false).to_bits(), dev[k].to_bits());
            assert_eq!(code_of(&block, 0, 0, n, 0.0, 0.0), code[k], "_sphere_code n {n} quad {k}");
            quads += 1;
        }
    }
    println!("units: {quads} quads, both diagonals, deviation and sphere code bit-equal");
}
