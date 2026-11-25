//! earth_relief.detail against the seam dumps, bit by bit: real relief blocks (mountain, steep and gentle coast, plain, a flat block that skips the ridged branch, a whole cell)
//! and point sets (no `rough`, a NaN in `rough`, one node, other wavelengths). Also the weights, which are Python floats (`**` and the compensated `sum`), and the decision
//! `rough.max() > 0` taken on the whole array whatever the pieces.

mod common;
use common::*;
use jc3_core::seam::{assert_bits, Case};
use jc3_raster::{detail, detail_with, rough_branch, Detail, DetailParams, Opts};

fn params(c: &Case) -> DetailParams {
    DetailParams { wavelengths: c.array::<f64>("lam").data, hurst: c.array::<f64>("hurst").data[0], seed: c.num("seed") as i64 }
}

/// The nodes of the active mask in row-major order: `X[act]`, `Z[act]`.
fn active_points(c: &Case) -> (Vec<f64>, Vec<f64>) {
    let (gx, gz, act) = (c.array::<f64>("gx").data, c.array::<f64>("gz").data, c.array::<u8>("act"));
    let (rows, cols) = act.dims2();
    let (mut x, mut z) = (Vec::new(), Vec::new());
    for r in 0..rows {
        for col in 0..cols {
            if act.data[r * cols + col] != 0 {
                x.push(gx[col]);
                z.push(gz[r]);
            }
        }
    }
    (x, z)
}

#[test]
fn detail_is_bit_equal() {
    let files = files("detail");
    let (mut nodes, mut ridge_cases) = (0usize, 0usize);
    for f in &files {
        let c = open(f);
        let p = params(&c);
        let d = Detail::new(&p).unwrap();
        // the Python floats first, so a mismatch names the weight and not the whole array
        assert_bits(&format!("{} weights", name(f)), &d.w, &c.array::<f64>("w").data);
        let ws = c.array::<f64>("wsum").data;
        assert_bits(&format!("{} sum(w)", name(f)), &[d.sum_w, d.sum_ridge], &ws);
        let (x, z) = if c.has("gx") { active_points(&c) } else { (c.array::<f64>("x").data, c.array::<f64>("z").data) };
        let rough = c.has("rough").then(|| c.array::<f32>("rough").data);
        let want = c.array::<f32>("out").data;
        assert_eq!(x.len(), want.len(), "{}: node count", name(f));
        let ridge = rough.as_deref().is_some_and(rough_branch);
        assert_eq!(ridge as i64, c.num("ridge") as i64, "{}: the ridged-branch decision", name(f));
        ridge_cases += ridge as usize;
        for opts in variants(true) {
            let mut got = vec![0.0f32; x.len()];
            detail(&x, &z, rough.as_deref(), &p, &mut got, opts).unwrap();
            assert_bits(&format!("{} {:?}", name(f), opts), &got, &want);
        }
        // pieces of the same call, the decision from the whole: the same bits (a piece alone could have decided differently)
        if x.len() > 10 {
            let cuts = [0, x.len() / 3, x.len() / 2 + 1, x.len()];
            let mut got = vec![0.0f32; x.len()];
            for w in cuts.windows(2) {
                let (a, b) = (w[0], w[1]);
                detail_with(&x[a..b], &z[a..b], rough.as_deref().map(|r| &r[a..b]), ridge, &p, &mut got[a..b], Opts::jobs(2).with_chunk(100)).unwrap();
            }
            assert_bits(&format!("{} pieces", name(f)), &got, &want);
        }
        nodes += x.len();
    }
    eprintln!("detail: {} cases, {nodes} nodes bit-equal ({ridge_cases} take the ridged branch)", files.len());
}
