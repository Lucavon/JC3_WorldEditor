//! Shared by the parity tests: the dumped cases of a kernel (build/opt/oracle/seams/raster/<kernel>), one after the other (some are 30 MB), and the thread / chunk settings
//! every kernel is run at: the bytes must not depend on either.
#![allow(dead_code)]

use jc3_core::seam::{case_files, Case};
use jc3_raster::Opts;
use std::path::PathBuf;

/// The case files of `raster/<kernel>`, or an empty list with a line saying nothing is compared (a PC without the corpus passes).
pub fn files(kernel: &str) -> Vec<PathBuf> {
    let f = case_files(&format!("raster/{kernel}"));
    if f.is_empty() {
        eprintln!("raster/{kernel}: no seam dumps (run tools/native/parity/dump_raster.py); nothing compared");
    }
    f
}

pub fn open(f: &PathBuf) -> Case {
    Case::open(f).unwrap_or_else(|e| panic!("{}: {e}", f.display()))
}

pub fn name(f: &PathBuf) -> String {
    f.file_stem().unwrap().to_string_lossy().into_owned()
}

/// The dtype string numpy wrote for an array (`<f4`, `<f8`), from the case's meta.
pub fn dtype(c: &Case, array: &str) -> String {
    c.meta["dtypes"][array].as_str().unwrap_or_else(|| panic!("{}: no dtype of {array}", c.path.display())).to_string()
}

/// Thread counts and chunk sizes to run at (`big` = elements per chunk are in the thousands, else the unit is a row or a block).
pub fn variants(unit_is_element: bool) -> Vec<Opts> {
    if unit_is_element {
        vec![Opts::default(), Opts::jobs(1).with_chunk(1000), Opts::jobs(3).with_chunk(777), Opts::jobs(4), Opts::jobs(8).with_chunk(5001)]
    } else {
        vec![Opts::default(), Opts::jobs(1).with_chunk(1), Opts::jobs(3).with_chunk(2), Opts::jobs(4), Opts::jobs(8).with_chunk(7)]
    }
}
