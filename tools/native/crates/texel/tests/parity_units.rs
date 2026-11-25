//! The numpy calls the texel kernel re-implements, and three functions of the reference's Climate, against numpy and the reference bundle on many random and edge inputs
//! (tools/native/parity/dump_texel_units.py), bit by bit. NaN compares by its bits too: numpy returns the NaN it was given, and so does `interp`.

use jc3_core::seam::{assert_bits, case_files, Case};
use jc3_core::crt as ucrt;
use jc3_texel::{climate, npx};

fn run(name: &str, f: impl Fn(&Case)) {
    let files = case_files("texel_unit");
    let Some(p) = files.iter().find(|p| p.file_stem().is_some_and(|s| s == name)) else {
        eprintln!("no unit dumps: run tools/native/parity/dump_texel_units.py (nothing compared)");
        return;
    };
    f(&Case::open(p).unwrap());
}

#[test]
fn np_interp() {
    run("interp", |c| {
        let (xp, fp, x) = (c.array::<f64>("xp").data, c.array::<f64>("fp").data, c.array::<f64>("x").data);
        let got: Vec<f64> = x.iter().map(|&v| npx::interp(v, &xp, &fp)).collect();
        assert_bits("interp", &got, &c.array::<f64>("out").data);
    });
}

#[test]
fn np_argmax() {
    run("argmax", |c| {
        let m = c.array::<f64>("m").data;
        let got: Vec<i64> = m.chunks(12).map(|r| npx::argmax(r) as i64).collect();
        assert_eq!(got, c.array::<i64>("out").data);
    });
}

#[test]
fn np_mod() {
    run("mod", |c| {
        let b = c.num("b");
        let got: Vec<f64> = c.array::<f64>("a").data.iter().map(|&a| npx::mod_pos(a, b)).collect();
        assert_bits("mod", &got, &c.array::<f64>("out").data);
    });
}

#[test]
fn ucrt_acos_atan2_and_degrees() {
    run("acos", |c| {
        let got: Vec<f64> = c.array::<f64>("x").data.iter().map(|&v| ucrt::acos(v)).collect();
        assert_bits("acos", &got, &c.array::<f64>("out").data);
    });
    run("atan2", |c| {
        let (y, x) = (c.array::<f64>("y").data, c.array::<f64>("x").data);
        let got: Vec<f64> = y.iter().zip(&x).map(|(&y, &x)| ucrt::atan2(y, x)).collect();
        assert_bits("atan2", &got, &c.array::<f64>("out").data);
    });
    run("degrees", |c| {
        let got: Vec<f64> = c.array::<f64>("x").data.iter().map(|&v| npx::degrees(v)).collect();
        assert_bits("degrees", &got, &c.array::<f64>("out").data);
    });
}

#[test]
fn climate_pick_blend_and_restrict() {
    run("pick", |c| {
        let (s, u) = (c.array::<f32>("s").data, c.array::<f64>("u").data);
        let got: Vec<i64> = s.chunks(8).zip(&u).map(|(r, &u)| climate::pick_zone(r, u) as i64).collect();
        let want = c.array::<i64>("out").data;
        assert_eq!(got.iter().zip(&want).filter(|(a, b)| a != b).count(), 0, "pick_zone differs from numpy's count");
    });
    run("blend", |c| {
        let (s, arr) = (c.array::<f32>("s").data, c.array::<f64>("arr").data);
        let got: Vec<f64> = s.chunks(8).map(|r| climate::blend(r, &arr)).collect();
        assert_bits("blend", &got, &c.array::<f64>("out").data);
    });
    run("restrict", |c| {
        let (w, act) = (c.array::<f32>("w").data, c.array::<u8>("active").data);
        let mut got = w.clone();
        for (row, a) in got.chunks_mut(8).zip(act.chunks(8)) {
            let a: Vec<bool> = a.iter().map(|&v| v != 0).collect();
            let lone = a.iter().position(|&v| v).unwrap_or(0);
            climate::restrict(row, &a, a.iter().all(|&v| v), lone);
        }
        assert_bits("restrict", &got, &c.array::<f32>("out").data);
    });
}
