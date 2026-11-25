//! Seam dumps: a kernel's inputs and outputs recorded from the Python reference at its seam, fed to `cargo test` and compared bit by bit.
//!
//! A case file (`build/opt/oracle/seams/<kernel>/<case>.seam`, written by tools/native/parity/seam.py) is: magic `JC3SEAM1`, u32 entry count, then for
//! each entry u32 name length, name, u64 size, bytes. Arrays are `.npy` images; the entry `__meta__` is JSON.

use crate::npy::{self, NpyArray, NpyElem};
use crate::KernelError;
use std::collections::BTreeMap;
use std::path::{Path, PathBuf};

/// `build/opt/oracle/seams/<kernel>`, from this crate's place in the tree.
pub fn seam_dir(kernel: &str) -> PathBuf {
    Path::new(env!("CARGO_MANIFEST_DIR")).join("../../../../build/opt/oracle/seams").join(kernel)
}

/// The case files of a kernel, sorted. Empty when nothing was dumped (a PC without the corpus): the parity test then says so and passes.
pub fn case_files(kernel: &str) -> Vec<PathBuf> {
    let mut v: Vec<PathBuf> =
        std::fs::read_dir(seam_dir(kernel)).map(|d| d.filter_map(|e| Some(e.ok()?.path())).filter(|p| p.extension().is_some_and(|x| x == "seam")).collect()).unwrap_or_default();
    v.sort();
    v
}

pub struct Case {
    pub path: PathBuf,
    pub meta: serde_json::Value,
    entries: BTreeMap<String, Vec<u8>>,
}

fn bad(p: &Path, m: &str) -> KernelError {
    KernelError::BadInput(format!("{}: {m}", p.display()))
}

impl Case {
    pub fn open(path: &Path) -> Result<Case, KernelError> {
        let b = std::fs::read(path).map_err(|e| KernelError::Io(format!("{}: {e}", path.display())))?;
        Case::from_bytes(path, &b)
    }

    /// A case from its bytes in memory (RS-6: `jc3kern` gets the shared tables of a worker as such an image from `native_patch.py`). `path` only names it in messages.
    pub fn from_bytes(path: &Path, b: &[u8]) -> Result<Case, KernelError> {
        if b.get(..8) != Some(b"JC3SEAM1") {
            return Err(bad(path, "not a seam case"));
        }
        let mut at = 8;
        let mut take = |n: usize| -> Result<&[u8], KernelError> {
            let s = b.get(at..at + n).ok_or_else(|| bad(path, "truncated"))?;
            at += n;
            Ok(s)
        };
        let count = u32::from_le_bytes(take(4)?.try_into().unwrap());
        let mut entries = BTreeMap::new();
        for _ in 0..count {
            let n = u32::from_le_bytes(take(4)?.try_into().unwrap()) as usize;
            let name = String::from_utf8_lossy(take(n)?).into_owned();
            let size = u64::from_le_bytes(take(8)?.try_into().unwrap()) as usize;
            entries.insert(name, take(size)?.to_vec());
        }
        let meta = match entries.remove("__meta__") {
            Some(j) => serde_json::from_slice(&j).map_err(|e| bad(path, &format!("meta: {e}")))?,
            None => serde_json::Value::Null,
        };
        Ok(Case { path: path.to_path_buf(), meta, entries })
    }

    /// The array `name`. Panics with the case's path if it is absent or of another type: this is for tests.
    pub fn array<T: NpyElem>(&self, name: &str) -> NpyArray<T> {
        let b = self.entries.get(name).unwrap_or_else(|| panic!("{}: no array {name}", self.path.display()));
        npy::from_bytes(b).unwrap_or_else(|e| panic!("{}: {name}: {e}", self.path.display()))
    }

    pub fn has(&self, name: &str) -> bool {
        self.entries.contains_key(name)
    }

    /// A number of the case's meta.
    pub fn num(&self, key: &str) -> f64 {
        self.meta[key].as_f64().unwrap_or_else(|| panic!("{}: no number {key} in the meta", self.path.display()))
    }
}

/// A float whose bits a parity test compares.
pub trait Bits: Copy + std::fmt::Debug {
    fn bits64(self) -> u64;
    /// ULP distance on the sign-magnitude line (NaN: `u64::MAX`).
    fn ulps(self, other: Self) -> u64;
}

impl Bits for f64 {
    fn bits64(self) -> u64 {
        self.to_bits()
    }
    fn ulps(self, other: f64) -> u64 {
        if self.is_nan() || other.is_nan() {
            return u64::MAX;
        }
        let line = |v: f64| if v.is_sign_negative() { -(v.to_bits() as i128 & 0x7fff_ffff_ffff_ffff) } else { v.to_bits() as i128 };
        (line(self) - line(other)).unsigned_abs() as u64
    }
}

impl Bits for f32 {
    fn bits64(self) -> u64 {
        self.to_bits() as u64
    }
    fn ulps(self, other: f32) -> u64 {
        if self.is_nan() || other.is_nan() {
            return u64::MAX;
        }
        let line = |v: f32| if v.is_sign_negative() { -(v.to_bits() as i64 & 0x7fff_ffff) } else { v.to_bits() as i64 };
        (line(self) - line(other)).unsigned_abs()
    }
}

/// Compare two float arrays bit by bit. Panics naming `what`, how many differ, the first one and the largest ULP distance.
pub fn assert_bits<T: Bits>(what: &str, got: &[T], want: &[T]) {
    assert_eq!(got.len(), want.len(), "{what}: lengths");
    let mut n = 0usize;
    let (mut first, mut worst) = (usize::MAX, 0u64);
    for (i, (g, w)) in got.iter().zip(want).enumerate() {
        if g.bits64() != w.bits64() {
            n += 1;
            first = first.min(i);
            worst = worst.max(g.ulps(*w));
        }
    }
    if n > 0 {
        panic!("{what}: {n} of {} differ, first [{first}]: got {:?}, want {:?}, largest distance {worst} ulp", got.len(), got[first], want[first]);
    }
}
