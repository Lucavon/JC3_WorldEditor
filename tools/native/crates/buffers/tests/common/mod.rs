//! Helpers of the parity tests: comparisons that name the first difference and collect the failures of many cases, and the paths of the corpus.
#![allow(dead_code)]

use jc3_core::seam::{case_files, Case};
use std::path::{Path, PathBuf};

/// The seam dumps of this kernel: `build/opt/oracle/seams/buffers/*.seam` whose file name satisfies `keep`.
pub fn cases(keep: impl Fn(&str) -> bool) -> Vec<PathBuf> {
    case_files("buffers").into_iter().filter(|p| keep(p.file_name().unwrap().to_str().unwrap())).collect()
}

pub fn workspace() -> PathBuf {
    Path::new(env!("CARGO_MANIFEST_DIR")).join("../../../..")
}

/// Mismatches collected instead of a panic, so one run lists many cases.
#[derive(Default)]
pub struct Report {
    pub failures: Vec<String>,
}

impl Report {
    pub fn bytes(&mut self, what: &str, got: &[u8], want: &[u8]) {
        if got == want {
            return;
        }
        let first = got.iter().zip(want).position(|(a, b)| a != b).unwrap_or(got.len().min(want.len()));
        self.failures.push(format!("{what}: bytes differ (got {} bytes, want {}), first at {first}", got.len(), want.len()));
    }

    pub fn ok(&mut self, what: &str, cond: bool, detail: impl FnOnce() -> String) {
        if !cond {
            self.failures.push(format!("{what}: {}", detail()));
        }
    }

    pub fn eq<T: PartialEq + std::fmt::Debug>(&mut self, what: &str, got: &[T], want: &[T]) {
        if got == want {
            return;
        }
        let first = got.iter().zip(want).position(|(a, b)| a != b).unwrap_or(got.len().min(want.len()));
        self.failures.push(format!("{what}: differ (got {} entries, want {}), first at {first}: got {:?}, want {:?}", got.len(), want.len(), got.get(first), want.get(first)));
    }

    pub fn bits(&mut self, what: &str, got: &[f64], want: &[f64]) {
        let first = got.iter().zip(want).position(|(a, b)| a.to_bits() != b.to_bits());
        if got.len() != want.len() || first.is_some() {
            let i = first.unwrap_or(got.len().min(want.len()));
            self.failures.push(format!("{what}: bits differ (got {} entries, want {}), first at {i}: got {:?}, want {:?}", got.len(), want.len(), got.get(i), want.get(i)));
        }
    }

    pub fn finish(self, what: &str, n_cases: usize) {
        if !self.failures.is_empty() {
            let n = self.failures.len();
            let shown: Vec<_> = self.failures.iter().take(12).cloned().collect();
            panic!("{what}: {n} mismatches in {n_cases} cases:\n  {}", shown.join("\n  "));
        }
    }
}

pub fn name(c: &Case) -> String {
    c.path.file_name().unwrap().to_string_lossy().into_owned()
}
