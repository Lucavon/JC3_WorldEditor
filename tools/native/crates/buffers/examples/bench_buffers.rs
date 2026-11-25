//! CPU seconds of the buffer stages of jc3-buffers on the seam dumps of the patches tools/native/parity/bench_buffers.py timed in Python.
//!
//!     cargo run --release -p jc3-buffers --example bench_buffers -- <dir with python.jsonl>        (prints one JSON line per patch, and writes <dir>/rust.jsonl)
//!
//! One thread. CPU time is GetProcessTimes over a batch of repeats (at least half a second of CPU per stage), so the 15 ms clock tick does not matter. Everything here is DIRTY when
//! other sessions run beside it: the report says so, and none of it is a baseline.

use jc3_buffers::collision::{build_collision, Box3};
use jc3_buffers::{assemble, plan_adaptive, plan_grid, FanKind, FanVertex, GridMesh, Params, PatchOut, QuadOut};
use jc3_core::seam::Case;
use jc3_core::{ControlMesh, ControlQuad, ControlVertex};
use std::hint::black_box;
use std::io::Write;
use std::path::{Path, PathBuf};

extern "system" {
    fn GetCurrentProcess() -> isize;
    fn GetProcessTimes(h: isize, creation: *mut u64, exit: *mut u64, kernel: *mut u64, user: *mut u64) -> i32;
}

/// User + kernel CPU seconds of this process.
fn cpu() -> f64 {
    let (mut c, mut e, mut k, mut u) = (0u64, 0u64, 0u64, 0u64);
    unsafe { GetProcessTimes(GetCurrentProcess(), &mut c, &mut e, &mut k, &mut u) };
    (k + u) as f64 * 1e-7
}

/// CPU seconds of one call of `f`, averaged over repeats that add up to at least half a second.
fn time<R>(mut f: impl FnMut() -> R) -> f64 {
    black_box(f());
    let (t0, mut reps) = (cpu(), 0u64);
    loop {
        for _ in 0..4 {
            black_box(f());
            reps += 4;
        }
        let dt = cpu() - t0;
        if dt >= 0.5 && reps >= 8 {
            return dt / reps as f64;
        }
    }
}

fn workspace() -> PathBuf {
    Path::new(env!("CARGO_MANIFEST_DIR")).join("../../../..")
}

fn control_mesh(c: &Case) -> ControlMesh {
    let verts = c.array::<i32>("verts").data;
    let vdir = c.array::<i8>("vdir").data;
    let qv = c.array::<i32>("qv").data;
    let qtile = c.array::<u8>("qtile").data;
    let off = c.array::<i32>("cells_off").data;
    let cells = c.array::<i32>("cells").data;
    let groups = c.array::<i32>("groups").data;
    ControlMesh {
        fold: Vec::new(),
        solid: Vec::new(),
        lod: c.num("lod") as u8,
        px: c.num("px") as i32,
        pz: c.num("pz") as i32,
        size: c.num("size"),
        ox: c.num("ox"),
        oz: c.num("oz"),
        verts: (0..verts.len() / 3)
            .map(|i| ControlVertex { xr: verts[3 * i], yr: verts[3 * i + 1], zr: verts[3 * i + 2], dir: [vdir[3 * i], vdir[3 * i + 1], vdir[3 * i + 2]] })
            .collect(),
        quads: (0..qtile.len())
            .map(|k| ControlQuad {
                v: [qv[4 * k] as u32, qv[4 * k + 1] as u32, qv[4 * k + 2] as u32, qv[4 * k + 3] as u32],
                tile: qtile[k],
                cells: (off[k] as usize..off[k + 1] as usize).map(|i| (cells[3 * i], cells[3 * i + 1], cells[3 * i + 2])).collect(),
                leaf: (0, 0, 0),
                param: [[0.0; 2]; 4],
            })
            .collect(),
        groups: groups.chunks(2).map(|g| (g[0] as u32, if g[1] >= 0 { Some(g[1] as u32) } else { None })).collect(),
    }
}

fn polys(c: &Case) -> Vec<Vec<FanVertex>> {
    let (has, off, vals) = (c.array::<u8>("poly_has").data, c.array::<i32>("poly_off").data, c.array::<i32>("polys").data);
    (0..has.len())
        .map(|k| {
            if has[k] == 0 {
                return Vec::new();
            }
            (off[k] as usize..off[k + 1] as usize)
                .map(|i| FanVertex { kind: if vals[4 * i] == 0 { FanKind::Corner } else { FanKind::T }, r: vals[4 * i + 1] as u32, s: vals[4 * i + 2], t: vals[4 * i + 3] })
                .collect()
        })
        .collect()
}

fn field(line: &str, key: &str) -> Option<String> {
    let at = line.find(&format!("\"{key}\": \""))? + key.len() + 5;
    Some(line[at..].split('"').next()?.to_string())
}

fn main() {
    let dir = PathBuf::from(std::env::args().nth(1).expect("the folder with python.jsonl"));
    let seams = workspace().join("build/opt/oracle/seams/buffers");
    let template = Case::open(&seams.join("template.seam")).unwrap().array::<u8>("template").data;
    let list = std::fs::read_to_string(dir.join("python.jsonl")).unwrap();
    let mut out = std::fs::File::create(dir.join("rust.jsonl")).unwrap();
    for line in list.lines() {
        let (name, coll) = (field(line, "case").unwrap(), field(line, "coll").unwrap());
        let c = Case::open(&seams.join(&name)).unwrap();
        let w: Vec<f64> = c.meta["world_box"].as_array().unwrap().iter().map(|v| v.as_f64().unwrap()).collect();
        let p = Params::reference([w[0], w[1], w[2], w[3]]);
        let outs = {
            let (sphere, qbox) = (c.array::<u32>("sphere").data, c.array::<i64>("qbox").data);
            (0..sphere.len()).map(|k| QuadOut { sphere: sphere[k], qbox: qbox[6 * k..6 * k + 6].try_into().unwrap() }).collect::<Vec<_>>()
        };
        let patch = |l: &jc3_buffers::Layout| (PatchOut { quads: &outs, ylo: c.num("ylo"), yhi: c.num("yhi") }, l.nq);
        let (t_plan, layout) = if c.meta["kind"].as_str() == Some("adaptive") {
            let (cm, pin) = (control_mesh(&c), polys(&c));
            (time(|| plan_adaptive(&cm, &pin, &p).unwrap()), plan_adaptive(&cm, &pin, &p).unwrap())
        } else {
            let (raws, yraw, q3) = (c.array::<i32>("raws").data, c.array::<i32>("yraw").data, c.array::<i32>("quads").data);
            let quads: Vec<(i32, i32, i32)> = q3.chunks(3).map(|q| (q[0], q[1], q[2])).collect();
            let m = GridMesh {
                lod: c.num("lod") as u8,
                px: c.num("px") as i32,
                pz: c.num("pz") as i32,
                f: c.num("f") as usize,
                raws: &raws,
                yraw: &yraw,
                quads: &quads,
                ftile: c.num("ftile") as u8,
            };
            (time(|| plan_grid(&m, &p).unwrap()), plan_grid(&m, &p).unwrap())
        };
        let (po, nq) = patch(&layout);
        let t_assemble = time(|| assemble(&layout, &po, &p).unwrap());
        let buffers = assemble(&layout, &po, &p).unwrap();
        let t_zlib = time(|| buffers.compressed());
        let mut t_coll = 0.0;
        let (bx, ids) = (dir.join(format!("{coll}_boxes.npy")), dir.join(format!("{coll}_ids.npy")));
        if bx.exists() {
            let b = jc3_core::npy::read::<f64>(&bx).unwrap().data;
            let tri: Vec<Box3> = b.chunks(6).map(|c| ([c[0], c[1], c[2]], [c[3], c[4], c[5]])).collect();
            let ids = jc3_core::npy::read::<u32>(&ids).unwrap().data;
            t_coll = time(|| build_collision(&tri, 1.0, Some(&ids), &template).unwrap());
        }
        let row = format!("{{\"case\": \"{name}\", \"nq\": {nq}, \"plan\": {t_plan:.6}, \"assemble\": {t_assemble:.6}, \"zlib\": {t_zlib:.6}, \"collision\": {t_coll:.6}}}");
        println!("{row}");
        writeln!(out, "{row}").unwrap();
    }
}
