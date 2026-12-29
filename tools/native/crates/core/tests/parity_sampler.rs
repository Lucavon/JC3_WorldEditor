//! The H sampler and the noise against the seam dumps of tools/native/parity/dump_h_noise.py, bit by bit. NaN compares equal to NaN here: a payload is not part of the contract.

use jc3_core::seam::{assert_bits, case_files, Case};
use jc3_core::{Base, Grid, HeightSampler, Noise};

/// NaN as one value, so `assert_bits` compares everything else.
fn canon(v: &[f64]) -> Vec<f64> {
    v.iter().map(|&x| if x.is_nan() { f64::NAN } else { x }).collect()
}

#[test]
fn h_sampler_is_bit_equal() {
    let files = case_files("h_sampler");
    if files.is_empty() {
        eprintln!("no seam dumps: run tools/native/parity/dump_h_noise.py (nothing compared)");
        return;
    }
    let mut points = 0;
    for f in &files {
        let c = Case::open(f).unwrap();
        let (hf, x, z) = (c.array::<f32>("hf"), c.array::<f64>("x"), c.array::<f64>("z"));
        let (want, bed) = (c.array::<f64>("out"), c.array::<f64>("bed"));
        let (g32, g64, base);
        let grid = if c.num("mapped") != 0.0 {
            g32 = c.array::<f32>("grid");
            let (rows, cols) = g32.dims2();
            Grid::F32Flipped { data: &g32.data, rows, cols, sea: c.num("sea") }
        } else {
            g64 = c.array::<f64>("grid");
            let (rows, cols) = g64.dims2();
            Grid::F64 { data: &g64.data, rows, cols }
        };
        let base = if c.has("base") {
            base = c.array::<f64>("base");
            let (rows, cols) = base.dims2();
            Base::Vanilla { grid: &base.data, rows, cols }
        } else {
            Base::Seabed
        };
        let s = HeightSampler {
        folds: None,
        solid: None,
        view: None,
            grid,
            x0: c.num("x0"),
            z0: c.num("z0"),
            w: c.num("w"),
            d: c.num("d"),
            fade: c.num("fade"),
            lowers: c.num("lowers") != 0.0,
            base,
            hf: &hf.data,
            maps_x: c.num("maps_x"),
            maps_z: c.num("maps_z"),
        };
        let mut got = vec![0.0; x.data.len()];
        s.heights(&x.data, &z.data, &mut got);
        assert_bits(&format!("{}: H", f.display()), &got, &want.data);
        let got: Vec<f64> = x.data.iter().zip(&z.data).map(|(&x, &z)| s.seabed(x, z)).collect();
        assert_bits(&format!("{}: seabed", f.display()), &got, &bed.data);
        points += got.len();
    }
    eprintln!("{} cases, {points} points bit-equal", files.len());
}

#[test]
fn noise_is_bit_equal() {
    let files = case_files("noise");
    if files.is_empty() {
        eprintln!("no seam dumps: run tools/native/parity/dump_h_noise.py (nothing compared)");
        return;
    }
    for f in &files {
        let c = Case::open(f).unwrap();
        let (table, x, z) = (c.array::<f64>("table"), c.array::<f64>("x"), c.array::<f64>("z"));
        let n = Noise::new(&table.data).expect("a 256 x 256 table");
        let got: Vec<f64> = x.data.iter().zip(&z.data).map(|(&x, &z)| n.value(x, z)).collect();
        assert_bits(&format!("{}: value", f.display()), &canon(&got), &canon(&c.array::<f64>("value").data));
        for o in c.meta["octaves"].as_array().unwrap() {
            let o = o.as_u64().unwrap() as u32;
            let got: Vec<f64> = x.data.iter().zip(&z.data).map(|(&x, &z)| n.fbm(x, z, o, 2.0, 0.5)).collect();
            assert_bits(&format!("{}: fbm {o}", f.display()), &canon(&got), &canon(&c.array::<f64>(&format!("fbm{o}")).data));
        }
    }
}
