//! Shared by the mesher parity tests: the seam cases of tools/native/parity/dump_mesher.py, the heightfield they were recorded on, the mesh comparison.

#![allow(dead_code)]

use jc3_core::npy::{self, NpyMap};
use jc3_core::seam::{case_files, Case};
use jc3_core::{Base, ControlMesh, ControlQuad, ControlVertex, Grid, HeightSampler};
use jc3_mesher::{Diagonal, Directions, Guard, MeshParams, Patch};
use std::collections::HashMap;
use std::path::{Path, PathBuf};
use std::sync::{Mutex, OnceLock};

pub const KERNEL: &str = "mesher";

/// The workspace folder (the seam folder is `build/opt/oracle/seams/mesher` under it).
pub fn workspace() -> PathBuf {
    Path::new(env!("CARGO_MANIFEST_DIR")).join("../../../..")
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
    let mut g = cache.lock().unwrap_or_else(|e| e.into_inner());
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

/// The case files of a set (`<set>_<lod>_<px>_<pz>_<n>.seam`, or `synth_<tag>_<n>.seam`), sorted; the `h_<set>.seam` heightfield files are not cases.
pub fn set_cases(set: &str) -> Vec<PathBuf> {
    let prefix = format!("{set}_");
    case_files(KERNEL).into_iter().filter(|p| p.file_name().unwrap().to_string_lossy().starts_with(&prefix)).collect()
}

pub fn file_name(p: &Path) -> String {
    p.file_name().unwrap().to_string_lossy().into_owned()
}

/// What a case was called with.
pub struct Call {
    pub kind: String,
    pub patch: Patch,
    pub params: MeshParams,
    pub grid: usize,
    pub rung: String,
    pub probe: bool,
    /// `uniform_mesh`: directions slope.
    pub slope: bool,
    pub group: String,
    /// `Directions::parse` of the recorded word failed (a Python ValueError): the kernel must refuse the call the same way.
    pub directions_error: Option<jc3_mesher::MesherError>,
    /// The Python's error text, if the call raised.
    pub error: Option<String>,
    pub error_kind: String,
}

/// The patch origin of a set's world: `worldlayout.patch_origin(px, pz, size)` = OX + px * size, OZ + pz * size, with the world of `h_<set>.seam` ("size,ox,oz,...", empty = vanilla).
pub fn patch_origin(set: &str, px: i32, pz: i32, size: f64) -> (f64, f64) {
    static CACHE: OnceLock<Mutex<HashMap<String, (f64, f64)>>> = OnceLock::new();
    let cache = CACHE.get_or_init(|| Mutex::new(HashMap::new()));
    let mut g = cache.lock().unwrap_or_else(|e| e.into_inner());
    let (ox, oz) = *g.entry(set.to_string()).or_insert_with(|| {
        // a set without a heightfield file (zoo-cliff: the fold's H is not a plain heightmap) has the vanilla world
        let w = Case::open(&jc3_core::seam::seam_dir(KERNEL).join(format!("h_{set}.seam"))).ok().and_then(|c| c.meta["world"].as_str().map(|w| w.to_string())).unwrap_or_default();
        let w = w.as_str();
        if w.is_empty() {
            (-16384.0, -16384.0)
        } else {
            let p: Vec<f64> = w.split(',').map(|v| v.parse().unwrap()).collect();
            (p[1], p[2])
        }
    });
    (ox + px as f64 * size, oz + pz as f64 * size)
}

pub fn call_of(c: &Case) -> Call {
    let m = &c.meta;
    let kind = m["kind"].as_str().unwrap().to_string();
    let s = |k: &str| m[k].as_str().unwrap_or("").to_string();
    let lod = c.num("lod") as u8;
    let (px, pz) = (c.num("px") as i32, c.num("pz") as i32);
    let size = (512u32 << (lod - 9)) as f64;
    let (ox, oz) = patch_origin(&s("set"), px, pz, size);
    let tan: Vec<f64> = m["tan"].as_array().map(|a| a.iter().map(|v| v.as_f64().unwrap()).collect()).unwrap_or_else(|| vec![0.0, 0.0]);
    let parsed = if kind == "uniform" { Ok(Directions::Vertical) } else { Directions::parse(&s("directions")) };
    let directions_error = parsed.clone().err();
    let directions = parsed.unwrap_or(Directions::Vertical);
    let params = MeshParams::new(
        m["budget"].as_i64().unwrap_or(2048),
        m["tol"].as_f64().unwrap_or(0.5),
        Diagonal::parse(m["diagonal"].as_str().unwrap_or("best")),
        directions,
        tan[0],
        tan[1],
    );
    Call {
        kind,
        patch: Patch::new(lod, px, pz, ox, oz),
        params,
        grid: m["grid"].as_u64().unwrap_or(0) as usize,
        rung: s("rung"),
        probe: m["probe"].as_i64().unwrap_or(0) != 0,
        slope: s("directions") == "slope",
        group: s("group"),
        directions_error,
        error: m["error"].as_str().map(|e| e.to_string()),
        error_kind: s("error_kind"),
    }
}

pub fn mesh_of(c: &Case) -> ControlMesh {
    let verts = c.array::<i32>("verts");
    let qv = c.array::<u32>("qv");
    let qtile = c.array::<u8>("qtile");
    let qleaf = c.array::<i32>("qleaf");
    let off = c.array::<u32>("cell_off");
    let keys = c.array::<i32>("cell_keys");
    let qparam = c.array::<f64>("qparam");
    let groups = c.array::<u32>("groups");
    let origin = c.array::<f64>("origin").data;
    let quads = (0..qtile.data.len())
        .map(|k| ControlQuad {
            v: [qv.data[4 * k], qv.data[4 * k + 1], qv.data[4 * k + 2], qv.data[4 * k + 3]],
            tile: qtile.data[k],
            cells: (off.data[k] as usize..off.data[k + 1] as usize).map(|i| (keys.data[3 * i], keys.data[3 * i + 1], keys.data[3 * i + 2])).collect(),
            leaf: (qleaf.data[3 * k], qleaf.data[3 * k + 1], qleaf.data[3 * k + 2]),
            param: std::array::from_fn(|c| [qparam.data[8 * k + 2 * c], qparam.data[8 * k + 2 * c + 1]]),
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

/// Compare two meshes field by field: vertices (raw coordinates and direction), quads (corners, tile, cells, leaf, param by bits), groups, in order. The first differences go to `errs`.
pub fn compare_mesh(got: &ControlMesh, want: &ControlMesh, errs: &mut Vec<String>) {
    let mut e = |s: String| {
        if errs.len() < 50 {
            errs.push(s)
        }
    };
    if (got.lod, got.px, got.pz) != (want.lod, want.px, want.pz) {
        e(format!("id {:?} want {:?}", (got.lod, got.px, got.pz), (want.lod, want.px, want.pz)));
    }
    for (what, g, w) in [("size", got.size, want.size), ("ox", got.ox, want.ox), ("oz", got.oz, want.oz)] {
        if g.to_bits() != w.to_bits() {
            e(format!("{what}: {g:?} want {w:?}"));
        }
    }
    if got.verts.len() != want.verts.len() {
        e(format!("{} vertices, want {}", got.verts.len(), want.verts.len()));
    } else if let Some(i) = (0..got.verts.len()).find(|&i| got.verts[i] != want.verts[i]) {
        let n = (0..got.verts.len()).filter(|&i| got.verts[i] != want.verts[i]).count();
        e(format!("vertices: {n} of {} differ, first [{i}]: got {:?}, want {:?}", got.verts.len(), got.verts[i], want.verts[i]));
    }
    if got.quads.len() != want.quads.len() {
        e(format!("{} quads, want {}", got.quads.len(), want.quads.len()));
    } else {
        let mut n = 0;
        let mut first = None;
        for k in 0..got.quads.len() {
            let (g, w) = (&got.quads[k], &want.quads[k]);
            let pbits = |q: &ControlQuad| q.param.map(|p| [p[0].to_bits(), p[1].to_bits()]);
            let same = g.v == w.v && g.tile == w.tile && g.cells == w.cells && g.leaf == w.leaf && pbits(g) == pbits(w);
            if !same {
                n += 1;
                first.get_or_insert(k);
            }
        }
        if let Some(k) = first {
            e(format!("quads: {n} of {} differ, first [{k}]: got {:?}, want {:?}", got.quads.len(), got.quads[k], want.quads[k]));
        }
    }
    if got.groups != want.groups {
        let i = (0..got.groups.len().min(want.groups.len())).find(|&i| got.groups[i] != want.groups[i]);
        e(format!("groups: {} want {}, first difference {:?}", got.groups.len(), want.groups.len(), i.map(|i| (i, got.groups[i], want.groups[i]))));
    }
}

/// The guard a Python message stands for.
pub fn expected_guard(text: &str, kind: &str) -> Guard {
    if text.contains("quads >") {
        Guard::TooManyQuads
    } else if kind == "ValueError" && text.contains("LOD 9 only") {
        Guard::NotLod9
    } else if kind == "ValueError" && text.contains("directions") {
        Guard::BadDirections
    } else {
        panic!("a Python guard this test does not know: {kind}: {text}")
    }
}
