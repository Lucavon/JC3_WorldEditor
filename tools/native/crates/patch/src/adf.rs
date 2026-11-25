//! The ADF v4 container of a patch file, from a skeleton (RS-9). Not a general ADF codec: the skeleton is a real ADF file whose instances are empty, made by Python from the
//! template with `avadf` (`native_patch.skeleton`), so the type table, the name table and the instance table's name and type words are exactly what `AdfFile.to_bytes` writes.
//! What changes per patch is the instance data and the offsets and sizes in the instance table.
//!
//! Layout written by `AdfFile.to_bytes` (tools/adf/avadf/container.py): a 0x40 byte header, the comment and its NUL, every instance's data at a 16-byte aligned offset, the
//! instance table (aligned to 16, 0x18 bytes per entry), the type table, the string hash table (always empty here: no template of a patch has one), the name table.

use jc3_core::KernelError;

const HEADER: usize = 0x40;
const ENTRY: usize = 0x18;
const MAGIC: &[u8; 4] = b" FDA";

fn bad(m: &str) -> KernelError {
    KernelError::BadInput(format!("adf: {m}"))
}

fn u32at(b: &[u8], at: usize) -> Result<u32, KernelError> {
    b.get(at..at + 4).map(|s| u32::from_le_bytes(s.try_into().unwrap())).ok_or_else(|| bad("truncated"))
}

/// What a file of one shape has in common: the comment, the name and type words of the instance table, and everything after it (types, names).
#[derive(Clone, Debug)]
pub struct Skeleton {
    comment: Vec<u8>,
    /// `(name hash, type hash, name index)` of each instance.
    entries: Vec<(u32, u32, u64)>,
    n_types: u32,
    n_names: u32,
    /// The type table and the name table, from the type table's start.
    tail: Vec<u8>,
    /// Where the name table starts, from the type table's start.
    names_at: u32,
}

impl Skeleton {
    /// Reads a skeleton file (an ADF file with the instances of the output, their data empty or not: only the tables count).
    pub fn parse(file: &[u8]) -> Result<Skeleton, KernelError> {
        if file.len() < HEADER || &file[..4] != MAGIC {
            return Err(bad("not an ADF file"));
        }
        if u32at(file, 4)? != 4 {
            return Err(bad("not ADF version 4"));
        }
        let (ic, io, tc, to, sc, so, nc, no, total) = (
            u32at(file, 8)? as usize,
            u32at(file, 12)? as usize,
            u32at(file, 16)?,
            u32at(file, 20)? as usize,
            u32at(file, 24)?,
            u32at(file, 28)?,
            u32at(file, 32)?,
            u32at(file, 36)? as usize,
            u32at(file, 40)? as usize,
        );
        if sc != 0 || so != 0 {
            return Err(bad("a string hash table (the patch writer has none)"));
        }
        if total != file.len() || to > no || no > total || tc == 0 {
            return Err(bad("inconsistent header"));
        }
        let end = file[HEADER..].iter().position(|&b| b == 0).ok_or_else(|| bad("no comment"))? + HEADER;
        let comment = file[HEADER..=end].to_vec();
        let mut entries = Vec::with_capacity(ic);
        for i in 0..ic {
            let at = io + i * ENTRY;
            let q = file.get(at + 16..at + 24).ok_or_else(|| bad("truncated instance table"))?;
            entries.push((u32at(file, at)?, u32at(file, at + 4)?, u64::from_le_bytes(q.try_into().unwrap())));
        }
        Ok(Skeleton { comment, entries, n_types: tc, n_names: nc, tail: file[to..].to_vec(), names_at: (no - to) as u32 })
    }

    pub fn instances(&self) -> usize {
        self.entries.len()
    }
}

/// One instance of the output file.
pub enum Part {
    /// `StreamPatchFileHeader`: Version, Size (the sum of the block headers' MemorySize, computed), DynamicMemoryRequirements, the patch position and LOD.
    FileHeader { version: u32, dynamic: u32, px: i32, pz: i32, lod: i32 },
    /// `StreamPatchBlockHeader`: Version, MemoryType, MemorySize (the length of the next instance, computed), position and LOD.
    BlockHeader { version: u32, memory_type: u32, px: i32, pz: i32, lod: i32 },
    /// An instance already encoded (by `avadf` in Python, or by the other encoders of this crate).
    Data(Vec<u8>),
}

fn header_bytes(words: [u32; 6]) -> Vec<u8> {
    words.iter().flat_map(|w| w.to_le_bytes()).collect()
}

/// The file: `parts` are the instances in order, one per entry of the skeleton.
pub fn assemble(skel: &Skeleton, parts: &[Part]) -> Result<Vec<u8>, KernelError> {
    if parts.len() != skel.entries.len() {
        return Err(bad(&format!("{} parts for a skeleton of {} instances", parts.len(), skel.entries.len())));
    }
    // the data of every instance; a block header needs the length of the instance after it
    let mut data: Vec<Option<Vec<u8>>> = parts.iter().map(|p| if let Part::Data(d) = p { Some(d.clone()) } else { None }).collect();
    let mut sizes = vec![0i32; parts.len()];
    for (i, p) in parts.iter().enumerate() {
        if let Part::BlockHeader { .. } = p {
            let next = data.get(i + 1).and_then(|d| d.as_ref()).ok_or_else(|| bad("a block header without data after it"))?;
            sizes[i] = next.len() as i32;
        }
    }
    let total: i32 = sizes.iter().sum();
    for (i, p) in parts.iter().enumerate() {
        match *p {
            Part::FileHeader { version, dynamic, px, pz, lod } => data[i] = Some(header_bytes([version, total as u32, dynamic, px as u32, pz as u32, lod as u32])),
            Part::BlockHeader { version, memory_type, px, pz, lod } => data[i] = Some(header_bytes([version, memory_type, sizes[i] as u32, px as u32, pz as u32, lod as u32])),
            Part::Data(_) => {}
        }
    }
    let mut out = vec![0u8; HEADER];
    out.extend_from_slice(&skel.comment);
    let mut offsets = Vec::with_capacity(parts.len());
    for d in data.iter().map(|d| d.as_ref().unwrap()) {
        out.resize(out.len().next_multiple_of(16), 0);
        offsets.push(out.len());
        out.extend_from_slice(d);
    }
    out.resize(out.len().next_multiple_of(16), 0);
    let io = out.len();
    for ((&(nh, th, ni), &off), d) in skel.entries.iter().zip(&offsets).zip(&data) {
        out.extend_from_slice(&nh.to_le_bytes());
        out.extend_from_slice(&th.to_le_bytes());
        out.extend_from_slice(&(off as u32).to_le_bytes());
        out.extend_from_slice(&(d.as_ref().unwrap().len() as u32).to_le_bytes());
        out.extend_from_slice(&ni.to_le_bytes());
    }
    let to = out.len();
    out.extend_from_slice(&skel.tail);
    let no = to + skel.names_at as usize;
    let words: [u32; 15] = [4, parts.len() as u32, io as u32, skel.n_types, to as u32, 0, 0, skel.n_names, no as u32, out.len() as u32, 0, 0, 0, 0, 0];
    for (k, w) in words.iter().enumerate() {
        out[4 + 4 * k..8 + 4 * k].copy_from_slice(&w.to_le_bytes());
    }
    out[..4].copy_from_slice(MAGIC);
    Ok(out)
}

/// The instance data of a file, by index (tests and the parity script).
pub fn instance_data(file: &[u8], index: usize) -> Result<&[u8], KernelError> {
    let io = u32at(file, 12)? as usize;
    let ic = u32at(file, 8)? as usize;
    if index >= ic {
        return Err(bad("no such instance"));
    }
    let at = io + index * ENTRY;
    let (off, size) = (u32at(file, at + 8)? as usize, u32at(file, at + 12)? as usize);
    file.get(off..off + size).ok_or_else(|| bad("instance outside the file"))
}
