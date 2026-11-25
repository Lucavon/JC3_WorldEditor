//! zlib level 9, what `zlib.compress(data, 9)` gives (terrain_edit.set_buffer). Through libz-sys's bundled C zlib only: never miniz or zlib-rs.
//!
//! libz-sys 1.1.31 bundles zlib 1.3.2, Python's runtime is 1.3.1. The bytes are what counts: tools/native/parity/prove_zlib.py compares every buffer of the corpus.

use flate2::{Compress, Compression, FlushCompress, Status};

/// The bundled zlib's version string.
pub fn version() -> String {
    let p = unsafe { libz_sys::zlibVersion() };
    unsafe { std::ffi::CStr::from_ptr(p) }.to_string_lossy().into_owned()
}

/// A bound on the compressed size, `compressBound`.
pub fn bound(n: usize) -> usize {
    n + (n >> 12) + (n >> 14) + (n >> 25) + 13
}

/// Compress `src` whole in one call, into `out` (cleared first). `level` 9 is what the patch writer uses. A new deflate state per buffer, as Python makes one.
pub fn compress(src: &[u8], level: u32, out: &mut Vec<u8>) {
    out.clear();
    out.reserve(bound(src.len()));
    let mut c = Compress::new(Compression::new(level), true);
    let st = c.compress_vec(src, out, FlushCompress::Finish).expect("zlib: deflate");
    assert!(matches!(st, Status::StreamEnd), "zlib: the output bound was too small");
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn stream_header_and_version() {
        let mut out = Vec::new();
        compress(&[7u8; 1000], 9, &mut out);
        assert_eq!(out[..2], [0x78, 0xda]);
        assert!(version().starts_with("1.3."));
    }
}
