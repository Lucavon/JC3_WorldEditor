//! Shared by the surface parity tests: the seam cases of tools/native/parity/dump_surface.py, the heightfield they were recorded on, the digests, the guards.

#![allow(dead_code)]

use jc3_core::npy::{self, NpyMap};
use jc3_core::seam::{case_files, Case};
use jc3_core::{Base, ControlMesh, ControlQuad, ControlVertex, Grid, HeightSampler};
use jc3_surface::Guard;
use std::collections::HashMap;
use std::path::{Path, PathBuf};
use std::sync::{Mutex, OnceLock};

pub const KERNEL: &str = "surface";

/// The workspace folder (the seam folder is `build/opt/oracle/seams/surface` under it).
pub fn workspace() -> PathBuf {
    Path::new(env!("CARGO_MANIFEST_DIR")).join("../../../..")
}

// ---------------------------------------------------------------- the digests (crc32 << 32 | adler32 over a byte stream, as zlib computes them)

pub struct Dig {
    crc: u32,
    a: u32,
    b: u32,
}

fn crc_table() -> &'static [u32; 256] {
    static T: OnceLock<[u32; 256]> = OnceLock::new();
    T.get_or_init(|| {
        let mut t = [0u32; 256];
        for (n, e) in t.iter_mut().enumerate() {
            let mut c = n as u32;
            for _ in 0..8 {
                c = if c & 1 != 0 { 0xEDB8_8320 ^ (c >> 1) } else { c >> 1 };
            }
            *e = c;
        }
        t
    })
}

impl Dig {
    pub fn new() -> Dig {
        Dig { crc: 0xFFFF_FFFF, a: 1, b: 0 }
    }

    pub fn bytes(&mut self, data: &[u8]) {
        let t = crc_table();
        let (mut crc, mut a, mut b) = (self.crc, self.a, self.b);
        // adler32 in blocks of 5552 bytes, as zlib does, to defer the modulo
        for chunk in data.chunks(5552) {
            for &x in chunk {
                crc = t[((crc ^ x as u32) & 0xFF) as usize] ^ (crc >> 8);
                a += x as u32;
                b += a;
            }
            a %= 65521;
            b %= 65521;
        }
        (self.crc, self.a, self.b) = (crc, a, b);
    }

    pub fn f64s(&mut self, v: &[f64]) {
        for x in v {
            self.bytes(&x.to_le_bytes());
        }
    }

    pub fn finish(&self) -> u64 {
        (((!self.crc) as u64) << 32) | ((self.b << 16 | self.a) as u64)
    }
}

// ---------------------------------------------------------------- H

pub struct HData {
    pub hf: Vec<f32>,
    pub base: Option<(Vec<f64>, usize, usize)>,
    pub mapped: Option<&'static NpyMap>,
    pub small: Option<(Vec<f64>, usize, usize)>,
    pub f: Vec<f64>,
    pub sea: f64,
}

/// The sampler of a set, built once (leaked: the tests run in one process and the Europe heightmap is a 4 GB map).
pub fn height_sampler(set: &str) -> &'static HeightSampler<'static> {
    static CACHE: OnceLock<Mutex<HashMap<String, &'static HeightSampler<'static>>>> = OnceLock::new();
    let cache = CACHE.get_or_init(|| Mutex::new(HashMap::new()));
    let mut g = cache.lock().unwrap();
    if let Some(h) = g.get(set) {
        return h;
    }
    let path = jc3_core::seam::seam_dir(KERNEL).join(format!("h_{set}.seam"));
    let c = Case::open(&path).unwrap_or_else(|e| panic!("{e}"));
    let hd: &'static HData = Box::leak(Box::new({
        let f = c.array::<f64>("f").data;
        let sea = c.num("sea");
        let rel = c.meta["path"].as_str().unwrap();
        let file = workspace().join(rel);
        let (mapped, small) = if c.num("mapped") != 0.0 {
            (Some(&*Box::leak(Box::new(NpyMap::open(&file).unwrap()))), None)
        } else {
            let a = npy::read::<f32>(&file).unwrap();
            let (rows, cols) = a.dims2();
            let mut v = Vec::with_capacity(rows * cols);
            for j in 0..rows {
                let src = rows - 1 - j;
                v.extend(a.data[src * cols..(src + 1) * cols].iter().map(|&x| x as f64 + sea));
            }
            (None, Some((v, rows, cols)))
        };
        let base = if c.has("base") {
            let b = c.array::<f64>("base");
            let (rows, cols) = b.dims2();
            Some((b.data, rows, cols))
        } else {
            None
        };
        HData { hf: c.array::<f32>("hf").data, base, mapped, small, f, sea }
    }));
    let grid = match (&hd.mapped, &hd.small) {
        (Some(m), _) => {
            let (rows, cols) = (m.header.shape[0], m.header.shape[1]);
            Grid::F32Flipped { data: m.data::<f32>().unwrap(), rows, cols, sea: hd.sea }
        }
        (_, Some((v, rows, cols))) => Grid::F64 { data: v, rows: *rows, cols: *cols },
        _ => unreachable!(),
    };
    let base = match &hd.base {
        Some((v, rows, cols)) => Base::Vanilla { grid: v, rows: *rows, cols: *cols },
        None => Base::Seabed,
    };
    let s: &'static HeightSampler<'static> = Box::leak(Box::new(HeightSampler {
        folds: None,
        solid: None,
        view: None,
        grid,
        x0: hd.f[0],
        z0: hd.f[1],
        w: hd.f[2],
        d: hd.f[3],
        fade: hd.f[4],
        lowers: hd.f[5] != 0.0,
        base,
        hf: &hd.hf,
        maps_x: hd.f[6],
        maps_z: hd.f[7],
    }));
    g.insert(set.to_string(), s);
    s
}

// ---------------------------------------------------------------- cases

/// The case files of a set (`<set>_<lod>_<px>_<pz>_<n>.seam`), sorted.
pub fn set_cases(set: &str) -> Vec<PathBuf> {
    let prefix = format!("{set}_");
    case_files(KERNEL).into_iter().filter(|p| p.file_name().unwrap().to_string_lossy().starts_with(&prefix)).collect()
}

pub fn mesh_of(c: &Case) -> ControlMesh {
    let verts = c.array::<i32>("verts");
    let qv = c.array::<u32>("qv");
    let qtile = c.array::<u8>("qtile");
    let qleaf = c.array::<i32>("qleaf");
    let off = c.array::<u32>("cell_off");
    let keys = c.array::<i32>("cell_keys");
    let groups = c.array::<u32>("groups");
    let origin = c.array::<f64>("origin").data;
    let quads = (0..qtile.data.len())
        .map(|k| ControlQuad {
            v: [qv.data[4 * k], qv.data[4 * k + 1], qv.data[4 * k + 2], qv.data[4 * k + 3]],
            tile: qtile.data[k],
            cells: (off.data[k] as usize..off.data[k + 1] as usize).map(|i| (keys.data[3 * i], keys.data[3 * i + 1], keys.data[3 * i + 2])).collect(),
            leaf: (qleaf.data[3 * k], qleaf.data[3 * k + 1], qleaf.data[3 * k + 2]),
            param: [[0.0; 2]; 4],
        })
        .collect();
    ControlMesh {
        fold: Vec::new(),
        solid: Vec::new(),
        lod: c.num("lod") as u8,
        px: c.num("px") as i32,
        pz: c.num("pz") as i32,
        size: origin[2],
        ox: origin[0],
        oz: origin[1],
        verts: verts.data.chunks(6).map(|v| ControlVertex { xr: v[0], yr: v[1], zr: v[2], dir: [v[3] as i8, v[4] as i8, v[5] as i8] }).collect(),
        quads,
        groups: groups.data.chunks(2).map(|g| (g[0], if g[1] == u32::MAX { None } else { Some(g[1]) })).collect(),
    }
}

/// The `split` of a `build_patch` case (None where the call had none).
pub fn split_of(c: &Case) -> Option<jc3_surface::Split> {
    if c.num("split") == 0.0 {
        return None;
    }
    let mask: Vec<bool> = c.array::<u8>("mask").data.iter().map(|&b| b != 0).collect();
    let nb = ["w", "e", "s", "n"].map(|s| if c.has(&format!("nb_{s}")) { Some(c.array::<u8>(&format!("nb_{s}")).data.iter().map(|&b| b != 0).collect()) } else { None });
    Some(jc3_surface::Split { mask, nb, tile: c.num("tile") as usize })
}

pub fn file_name(p: &Path) -> String {
    p.file_name().unwrap().to_string_lossy().into_owned()
}

/// The guard a Python message stands for (`error` of a case; `kind` is the exception class).
pub fn expected_guard(text: &str, kind: &str) -> Guard {
    if kind == "AssertionError" {
        return if text.is_empty() { Guard::VertexLimit } else { Guard::SphereCentre };
    }
    if text.contains("quads >") {
        Guard::TooManyQuads
    } else if text.contains("LOD 9 tiles are 3, 5, 9, 17") {
        Guard::BadTile
    } else if text.contains("a group mixes tile sizes") {
        Guard::MixedGroup
    } else if text.contains("vanilla limits") {
        Guard::AtlasLimit
    } else if text.contains("buckets exceed the vanilla limit") {
        Guard::Buckets
    } else if text.contains("texel spacing") {
        Guard::TexelSpacing
    } else if text.contains("the 4-bit maximum") {
        Guard::SphereCodeMax
    } else if text.contains("vanilla's largest") {
        Guard::SphereCodeVanilla
    } else {
        panic!("a Python guard this test does not know: {text}")
    }
}

// ---------------------------------------------------------------- comparisons that report instead of panicking

pub fn same_bits(what: &str, got: &[f64], want: &[f64], errs: &mut Vec<String>) {
    if got.len() != want.len() {
        errs.push(format!("{what}: length {} want {}", got.len(), want.len()));
        return;
    }
    let bad: Vec<usize> = (0..got.len()).filter(|&i| got[i].to_bits() != want[i].to_bits()).collect();
    if let Some(&i) = bad.first() {
        errs.push(format!("{what}: {} of {} differ, first [{i}]: got {:?}, want {:?}", bad.len(), got.len(), got[i], want[i]));
    }
}

pub fn same_bytes(what: &str, got: &[u8], want: &[u8], errs: &mut Vec<String>) {
    if got.len() != want.len() {
        errs.push(format!("{what}: {} bytes, want {}", got.len(), want.len()));
        return;
    }
    if let Some(i) = (0..got.len()).find(|&i| got[i] != want[i]) {
        let n = (0..got.len()).filter(|&i| got[i] != want[i]).count();
        errs.push(format!("{what}: {n} of {} bytes differ, first [{i}]: got {}, want {}", got.len(), got[i], want[i]));
    }
}

pub fn same_ints<T: PartialEq + std::fmt::Debug>(what: &str, got: &[T], want: &[T], errs: &mut Vec<String>) {
    if got.len() != want.len() {
        errs.push(format!("{what}: length {} want {}", got.len(), want.len()));
        return;
    }
    if let Some(i) = (0..got.len()).find(|&i| got[i] != want[i]) {
        errs.push(format!("{what}: first difference at [{i}]: got {:?}, want {:?}", got[i], want[i]));
    }
}

pub fn same_digests(what: &str, got: &[u64], want: &[u64], errs: &mut Vec<String>) {
    if got.len() != want.len() {
        errs.push(format!("{what}: {} digests, want {}", got.len(), want.len()));
        return;
    }
    let bad: Vec<usize> = (0..got.len()).filter(|&i| got[i] != want[i]).collect();
    if let Some(&i) = bad.first() {
        errs.push(format!("{what}: {} of {} differ, first quad/call [{i}]", bad.len(), got.len()));
    }
}

/// The digest of a quad's rectangle of the final atlas: disp (u16), normal (rgba), tmap, as `dump_surface.stub_textures` hashes them.
pub fn atlas_digest(disp: &[u16], normal: &[u8], tmap: &[u8], aw: usize, s0: usize, t0: usize, pl: usize) -> u64 {
    let mut d = Dig::new();
    for t in 0..pl {
        for s in 0..pl {
            d.bytes(&disp[(t0 + t) * aw + s0 + s].to_le_bytes());
        }
    }
    for t in 0..pl {
        d.bytes(&normal[((t0 + t) * aw + s0) * 4..((t0 + t) * aw + s0 + pl) * 4]);
    }
    for t in 0..pl {
        d.bytes(&tmap[(t0 + t) * aw + s0..(t0 + t) * aw + s0 + pl]);
    }
    d.finish()
}

pub fn digest_u16(v: &[u16]) -> u64 {
    let mut d = Dig::new();
    for x in v {
        d.bytes(&x.to_le_bytes());
    }
    d.finish()
}

pub fn digest_u8(v: &[u8]) -> u64 {
    let mut d = Dig::new();
    d.bytes(v);
    d.finish()
}

/// The digest of a texel call: Xw, Zw, Ys, n.
pub fn tile_digest(xw: &[f64], zw: &[f64], y: &[f64], n: &[[f64; 3]]) -> u64 {
    let mut d = Dig::new();
    d.f64s(xw);
    d.f64s(zw);
    d.f64s(y);
    for v in n {
        d.f64s(v);
    }
    d.finish()
}
