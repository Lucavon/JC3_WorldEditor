//! lower_envelope against the seam dumps of tools/native/parity/dump_lower_envelope.py, bit by bit.

use jc3_core::envelope::lower_envelope;
use jc3_core::seam::{assert_bits, case_files, Case};

#[test]
fn every_dumped_case_is_bit_equal() {
    let files = case_files("lower_envelope");
    if files.is_empty() {
        eprintln!("no seam dumps: run tools/native/parity/dump_lower_envelope.py (nothing compared)");
        return;
    }
    let mut nodes = 0usize;
    for f in &files {
        let c = Case::open(f).unwrap();
        let input = c.array::<f32>("H");
        let want = c.array::<f32>("out");
        let (r, n) = input.dims2();
        let mut h = input.data.clone();
        lower_envelope(&mut h, r, n, c.num("a1") as f32, c.num("a2") as f32, c.num("a5") as f32, c.num("rounds") as u32, c.num("col0"));
        assert_bits(&f.display().to_string(), &h, &want.data);
        nodes += h.len();
    }
    eprintln!("{} cases, {nodes} nodes bit-equal", files.len());
}
