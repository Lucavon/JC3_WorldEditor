//! `.npy` files: read a whole array, or map one read-only (the 4.3 GB Europe heightmap).
//!
//! A map keeps the file open and on Windows it cannot be replaced while mapped, so never map the live `work/heightmap/heightmap.npy` while a
//! full build's heightmap step can run (tools/bench/README.md).

use crate::KernelError;
use bytemuck::Pod;
use std::fs::File;
use std::path::Path;

/// An element type and the `descr` strings of a little-endian `.npy` holding it.
pub trait NpyElem: Pod {
    const DESCR: &'static [&'static str];
}

macro_rules! elem {
    ($t:ty, $($d:literal),+) => {
        impl NpyElem for $t {
            const DESCR: &'static [&'static str] = &[$($d),+];
        }
    };
}

elem!(f64, "<f8");
elem!(f32, "<f4");
elem!(u8, "|u1", "<u1");
elem!(i8, "|i1", "<i1");
elem!(u16, "<u2");
elem!(i16, "<i2");
elem!(u32, "<u4");
elem!(i32, "<i4");
elem!(u64, "<u8");
elem!(i64, "<i8");

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct NpyHeader {
    pub descr: String,
    pub fortran: bool,
    pub shape: Vec<usize>,
    pub data_offset: usize,
}

fn bad(m: impl Into<String>) -> KernelError {
    KernelError::BadInput(format!("npy: {}", m.into()))
}

/// The value after `'key':` in the header's Python dict literal.
fn dict_value<'a>(dict: &'a str, key: &str) -> Result<&'a str, KernelError> {
    let at = dict.find(&format!("'{key}'")).ok_or_else(|| bad(format!("no {key} in the header")))?;
    let rest = &dict[at + key.len() + 2..];
    let colon = rest.find(':').ok_or_else(|| bad("broken header"))?;
    Ok(rest[colon + 1..].trim_start())
}

pub fn parse_header(b: &[u8]) -> Result<NpyHeader, KernelError> {
    if b.len() < 10 || &b[..6] != b"\x93NUMPY" {
        return Err(bad("not an .npy file"));
    }
    let (len, start) = match b[6] {
        1 => (u16::from_le_bytes([b[8], b[9]]) as usize, 10),
        2 | 3 => {
            if b.len() < 12 {
                return Err(bad("short header"));
            }
            (u32::from_le_bytes([b[8], b[9], b[10], b[11]]) as usize, 12)
        }
        v => return Err(bad(format!("format version {v}"))),
    };
    let end = start + len;
    if b.len() < end {
        return Err(bad("short header"));
    }
    let dict = std::str::from_utf8(&b[start..end]).map_err(|_| bad("header is not text"))?;
    let descr = dict_value(dict, "descr")?;
    let descr = descr.strip_prefix('\'').and_then(|s| s.split('\'').next()).ok_or_else(|| bad("structured dtype"))?.to_string();
    let fortran = dict_value(dict, "fortran_order")?.starts_with("True");
    let shape = dict_value(dict, "shape")?;
    let close = shape.find(')').ok_or_else(|| bad("broken shape"))?;
    let shape = shape[1..close].split(',').map(str::trim).filter(|s| !s.is_empty()).map(|s| s.parse::<usize>().map_err(|_| bad("broken shape"))).collect::<Result<Vec<_>, _>>()?;
    Ok(NpyHeader { descr, fortran, shape, data_offset: end })
}

/// A whole array copied out, for seam dumps and small inputs.
#[derive(Debug, Clone, PartialEq)]
pub struct NpyArray<T> {
    pub shape: Vec<usize>,
    pub data: Vec<T>,
}

impl<T> NpyArray<T> {
    /// (rows, columns) of a 2-D array.
    pub fn dims2(&self) -> (usize, usize) {
        assert_eq!(self.shape.len(), 2, "not a 2-D array: {:?}", self.shape);
        (self.shape[0], self.shape[1])
    }
}

/// Parse the bytes of an `.npy` into a `NpyArray`. The type must match the file's `descr`.
pub fn from_bytes<T: NpyElem>(b: &[u8]) -> Result<NpyArray<T>, KernelError> {
    let h = parse_header(b)?;
    if h.fortran {
        return Err(bad("Fortran order"));
    }
    if !T::DESCR.contains(&h.descr.as_str()) {
        return Err(bad(format!("dtype {}, expected {:?}", h.descr, T::DESCR)));
    }
    let n: usize = h.shape.iter().product();
    let bytes = n * std::mem::size_of::<T>();
    let raw = b.get(h.data_offset..h.data_offset + bytes).ok_or_else(|| bad("short data"))?;
    Ok(NpyArray { shape: h.shape, data: bytemuck::pod_collect_to_vec(raw) })
}

pub fn read<T: NpyElem>(path: &Path) -> Result<NpyArray<T>, KernelError> {
    let b = std::fs::read(path).map_err(|e| KernelError::Io(format!("{}: {e}", path.display())))?;
    from_bytes(&b)
}

/// A read-only map of an `.npy` file.
pub struct NpyMap {
    map: memmap2::Mmap,
    pub header: NpyHeader,
}

impl NpyMap {
    pub fn open(path: &Path) -> Result<Self, KernelError> {
        let f = File::open(path).map_err(|e| KernelError::Io(format!("{}: {e}", path.display())))?;
        let map = unsafe { memmap2::Mmap::map(&f) }.map_err(|e| KernelError::Io(format!("{}: {e}", path.display())))?;
        let header = parse_header(&map)?;
        Ok(NpyMap { map, header })
    }

    /// The elements in file order. Only touched pages are read.
    pub fn data<T: NpyElem>(&self) -> Result<&[T], KernelError> {
        if self.header.fortran {
            return Err(bad("Fortran order"));
        }
        if !T::DESCR.contains(&self.header.descr.as_str()) {
            return Err(bad(format!("dtype {}, expected {:?}", self.header.descr, T::DESCR)));
        }
        let n: usize = self.header.shape.iter().product();
        let start = self.header.data_offset;
        let raw = self.map.get(start..start + n * std::mem::size_of::<T>()).ok_or_else(|| bad("short data"))?;
        bytemuck::try_cast_slice(raw).map_err(|e| bad(format!("{e:?}")))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn header_of_a_version_one_file() {
        let dict = "{'descr': '<f4', 'fortran_order': False, 'shape': (3, 2), }";
        let pad = 64 - (10 + dict.len() + 1) % 64;
        let mut b = b"\x93NUMPY\x01\x00".to_vec();
        b.extend(((dict.len() + pad + 1) as u16).to_le_bytes());
        b.extend(dict.as_bytes());
        b.extend(std::iter::repeat_n(b' ', pad));
        b.push(b'\n');
        let at = b.len();
        for v in 0..6 {
            b.extend((v as f32).to_le_bytes());
        }
        let h = parse_header(&b).unwrap();
        assert_eq!((h.descr.as_str(), h.fortran, h.shape.clone(), h.data_offset), ("<f4", false, vec![3, 2], at));
        let a: NpyArray<f32> = from_bytes(&b).unwrap();
        assert_eq!(a.data[5], 5.0);
        assert!(from_bytes::<f64>(&b).is_err());
    }

    #[test]
    fn a_one_dimensional_shape() {
        let dict = "{'descr': '<f8', 'fortran_order': False, 'shape': (7,), }";
        let mut b = b"\x93NUMPY\x01\x00".to_vec();
        b.extend((dict.len() as u16).to_le_bytes());
        b.extend(dict.as_bytes());
        assert_eq!(parse_header(&b).unwrap().shape, vec![7]);
    }
}
