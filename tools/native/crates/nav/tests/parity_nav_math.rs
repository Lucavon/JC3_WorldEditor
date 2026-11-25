//! CPython's `sum()` on floats, `math.dist`, `math.hypot`, float `%` and the f32 round trip against the dumps of tools/native/parity/dump_nav_math.py.

use jc3_core::seam::{assert_bits, case_files, Case};
use jc3_nav::pyfloat::{dist3, f32r, hypot2, py_fmod, py_sum};

fn cases() -> Vec<Case> {
    case_files("nav/math").iter().map(|f| Case::open(f).unwrap()).collect()
}

fn named<'a>(cs: &'a [Case], name: &str) -> &'a Case {
    cs.iter().find(|c| c.path.file_stem().is_some_and(|s| s == name)).unwrap_or_else(|| panic!("no case {name}"))
}

#[test]
fn nav_math_is_bit_equal() {
    let cs = cases();
    if cs.is_empty() {
        eprintln!("no seam dumps: run tools/native/parity/dump_nav_math.py (nothing compared)");
        return;
    }
    let c = named(&cs, "sum");
    let (lens, vals, want) = (c.array::<i32>("lens"), c.array::<f64>("vals"), c.array::<f64>("out"));
    let (mut at, mut got) = (0usize, Vec::with_capacity(lens.data.len()));
    for &k in &lens.data {
        got.push(py_sum(vals.data[at..at + k as usize].iter().copied()));
        at += k as usize;
    }
    assert_bits("sum", &got, &want.data);
    eprintln!("sum: {} lists bit-equal", got.len());

    let c = named(&cs, "dist");
    let (p, q, want) = (c.array::<f64>("p"), c.array::<f64>("q"), c.array::<f64>("out"));
    let got: Vec<f64> = (0..want.data.len()).map(|i| dist3([p.data[3 * i], p.data[3 * i + 1], p.data[3 * i + 2]], [q.data[3 * i], q.data[3 * i + 1], q.data[3 * i + 2]])).collect();
    assert_bits("dist", &got, &want.data);
    eprintln!("dist: {} bit-equal", got.len());

    let c = named(&cs, "hypot");
    let (ab, want) = (c.array::<f64>("ab"), c.array::<f64>("out"));
    let got: Vec<f64> = (0..want.data.len()).map(|i| hypot2(ab.data[2 * i], ab.data[2 * i + 1])).collect();
    assert_bits("hypot", &got, &want.data);
    let (ab, want) = (c.array::<f64>("odd_ab"), c.array::<f64>("odd_out"));
    let got: Vec<f64> = (0..want.data.len()).map(|i| hypot2(ab.data[2 * i], ab.data[2 * i + 1])).collect();
    assert_bits("hypot (subnormal and huge)", &got, &want.data);
    eprintln!("hypot: {} + {} bit-equal", c.array::<f64>("out").data.len(), got.len());

    let c = named(&cs, "mod");
    let (x, want) = (c.array::<f64>("x"), c.array::<f64>("out"));
    let got: Vec<f64> = x.data.iter().map(|&v| py_fmod(v, 4.0)).collect();
    assert_bits("mod", &got, &want.data);

    let c = named(&cs, "f32");
    let (x, want) = (c.array::<f64>("x"), c.array::<f64>("out"));
    let got: Vec<f64> = x.data.iter().map(|&v| f32r(v)).collect();
    assert_bits("f32", &got, &want.data);
}
