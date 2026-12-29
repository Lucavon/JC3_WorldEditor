//! The kernels' fast hasher (`jc3_core::hash`) and the op log's hash.

pub use jc3_core::hash::{Fx, FxMap, FxSet};

/// FNV-1a 64 (the op log's hash in `bricks.bin`).
pub fn fnv1a(bytes: &[u8]) -> u64 {
    let mut h: u64 = 0xcbf2_9ce4_8422_2325;
    for &b in bytes {
        h ^= b as u64;
        h = h.wrapping_mul(0x0000_0100_0000_01b3);
    }
    h
}
