//! S3D fast mesh: what one live tick of the game costs in `patch_preview` (the one mesher over a whole LOD 9 patch), stage by stage
//! (`JC3_S3D_DEBUG` prints `heightfield_mesh` and `sculpt_mesh`'s laps). Two scenes: the hill + tunnel of `kernel.rs`, and a project's own
//! strokes over its preview ground (`S3D_FAST_PREVIEW` = a preview.json, `S3D_FAST_STROKES` = its strokes.jsonl; read only).
//! `cargo test --release -p jc3-sculpt3d --test fast_mesh -- --ignored --nocapture --test-threads 1`.

use jc3_sculpt3d::brush::{Brush, Dab, Tool};
use jc3_sculpt3d::ground::{Grid, Ground};
use jc3_sculpt3d::io;
use jc3_sculpt3d::preview::{patch_preview, PreviewMesh, PreviewOpts};
use jc3_sculpt3d::volume::Volume;
use std::time::Instant;

fn hill() -> Ground {
    let (n, x0) = (384usize, -128.0);
    let mut data = vec![0f32; n * n];
    for r in 0..n {
        for c in 0..n {
            let x = x0 + c as f64;
            let z = x0 + (n - 1 - r) as f64;
            let d2 = (x - 64.0).powi(2) + (z - 64.0).powi(2);
            data[r * n + c] = (30.0 * (-d2 / (2.0 * 40.0 * 40.0)).exp()) as f32;
        }
    }
    Ground::Grid(Grid { data, cols: n, rows: n, x0, z0: x0, step: 1.0, north_up: true })
}

fn bits(m: &PreviewMesh) -> Vec<u64> {
    let mut b: Vec<u64> = m.pos.iter().flat_map(|p| p.map(f64::to_bits)).collect();
    b.extend(m.quads.iter().flat_map(|q| q.map(u64::from)));
    b.extend(m.solid.iter().map(|&s| s as u64));
    b.extend(m.dirs.iter().flat_map(|d| d.map(|c| c as u8 as u64)));
    b.extend(m.tiles.iter().map(|&t| t as u64));
    b
}

fn med(x: &mut [f64]) -> (f64, f64) {
    x.sort_by(|a, b| a.total_cmp(b));
    (x[x.len() / 2], x[x.len() - 1])
}

/// A stroke of `n` add dabs along x through (x0, z), each followed by the patch's preview, as the game's worker ticks.
fn ticks(v: &mut Volume, lod: u8, px: i32, pz: i32, ox: f64, oz: f64, o: &PreviewOpts, p0: [f64; 3], n: usize, what: &str) {
    v.begin_stroke(Brush { tool: Tool::Add, radius: 6.0, strength: 0.3, ..Default::default() });
    let (mut dab, mut mesh, mut quads) = (Vec::new(), Vec::new(), 0);
    for i in 0..n {
        let p = [p0[0] + i as f64 * 2.0, p0[1], p0[2]];
        let t0 = Instant::now();
        v.dab(Dab { p, n: [0.0, 1.0, 0.0], d: [0.0; 3] }).unwrap();
        let t1 = Instant::now();
        let m = patch_preview(v, lod, px, pz, ox, oz, o).unwrap();
        let t2 = Instant::now();
        quads = quads.max(m.quads.len());
        dab.push((t1 - t0).as_secs_f64() * 1e3);
        mesh.push((t2 - t1).as_secs_f64() * 1e3);
    }
    v.end_stroke();
    let (d, m) = (med(&mut dab), med(&mut mesh));
    eprintln!("{what}: per tick median / worst: dab {:.1} / {:.1} ms, preview {:.1} / {:.1} ms ({quads} quads)", d.0, d.1, m.0, m.1);
}

#[test]
#[ignore]
fn fast_mesh_hill_tunnel() {
    let mut v = Volume::new(0.5, hill()).unwrap();
    let b = Brush { tool: Tool::Tunnel, shape: jc3_sculpt3d::brush::Shape::Capsule, radius: 4.0, strength: 1.0, hardness: 0.6, param: 0.6, ..Default::default() };
    v.begin_stroke(b);
    for i in 0..=8 {
        v.dab(Dab { p: [10.0 + i as f64 * 13.5, 12.0, 64.0], n: [0.0, 1.0, 0.0], d: [0.0; 3] }).unwrap();
    }
    v.end_stroke();
    let o = PreviewOpts::default();
    let t = Instant::now();
    let m = patch_preview(&v, 9, 0, 0, -128.0, -128.0, &o).unwrap();
    eprintln!("hill + tunnel: first preview {:.1} ms, {} quads", t.elapsed().as_secs_f64() * 1e3, m.quads.len());
    ticks(&mut v, 9, 0, 0, -128.0, -128.0, &o, [20.0, 20.0, 40.0], 12, "hill + tunnel, add stroke");
}

#[test]
#[ignore]
fn fast_mesh_project() {
    let (Some(pj), Some(sl)) = (std::env::var_os("S3D_FAST_PREVIEW"), std::env::var_os("S3D_FAST_STROKES")) else {
        eprintln!("S3D_FAST_PREVIEW / S3D_FAST_STROKES not set: skipped");
        return;
    };
    let org: f64 = std::env::var("S3D_FAST_ORIGIN").ok().and_then(|s| s.parse().ok()).unwrap_or(-16384.0);
    let mut v = Volume::new(0.5, Ground::Flat(0.0)).unwrap();
    let o = jc3_sculpt3d::preview::load_preview(&mut v, std::path::Path::new(&pj)).unwrap();
    let log = std::fs::read_to_string(&sl).unwrap();
    let t = Instant::now();
    io::replay(&mut v, &log).unwrap();
    eprintln!("replay {:.0} ms", t.elapsed().as_secs_f64() * 1e3);
    // the patches the strokes touched, and the busiest one's preview
    let mut keys: Vec<(i32, i32)> = v.sculpted_chunks().iter().map(|c| (((c[0] as f64 * 32.0 - org) / 512.0).floor() as i32, ((c[1] as f64 * 32.0 - org) / 512.0).floor() as i32)).collect();
    keys.sort();
    keys.dedup();
    let mut worst = (0.0, (0, 0));
    for &(px, pz) in &keys {
        let (ox, oz) = (org + 512.0 * px as f64, org + 512.0 * pz as f64);
        let t = Instant::now();
        let m = patch_preview(&v, 9, px, pz, ox, oz, &o).unwrap();
        let ms = t.elapsed().as_secs_f64() * 1e3;
        let ns = m.solid.iter().filter(|&&s| s != 0).count();
        eprintln!("9_{px}_{pz}: {ms:.1} ms, {} quads ({ns} sculpt)", m.quads.len());
        if ms > worst.0 {
            worst = (ms, (px, pz));
        }
        // byte-stable across calls
        assert!(bits(&patch_preview(&v, 9, px, pz, ox, oz, &o).unwrap()) == bits(&m));
    }
    let (px, pz) = worst.1;
    let (ox, oz) = (org + 512.0 * px as f64, org + 512.0 * pz as f64);
    // a stroke over the busiest patch's sculpt (its bounds' middle in that patch)
    let b = jc3_core::solid::Solid::bounds(&v).unwrap();
    let (cx, cz) = (((b[0] + b[3]) / 2.0).clamp(ox + 40.0, ox + 470.0), ((b[2] + b[5]) / 2.0).clamp(oz + 40.0, oz + 470.0));
    let mut flat = [0f32; 4];
    let y = jc3_sculpt3d::preview::ground_sampler(&v, &mut flat).unwrap().base_height(cx, cz);
    ticks(&mut v, 9, px, pz, ox, oz, &o, [cx - 10.0, y, cz], 10, &format!("9_{px}_{pz}, add stroke"));
}

fn fnv(s: &str) -> u64 {
    s.bytes().fold(0xcbf29ce484222325u64, |h, b| (h ^ b as u64).wrapping_mul(0x100000001b3))
}

fn t8_volume(strokes: &str) -> Volume {
    let dir = std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("tests").join("data");
    let meta: serde_json::Value = serde_json::from_str(&std::fs::read_to_string(dir.join("t8run3_ground.json")).unwrap()).unwrap();
    let raw = std::fs::read(dir.join("t8run3_ground.f32")).unwrap();
    let data: Vec<f32> = raw.chunks_exact(4).map(|b| f32::from_le_bytes([b[0], b[1], b[2], b[3]])).collect();
    let n = |k: &str| meta[k].as_f64().unwrap();
    let mut v = Volume::new(0.5, Ground::Flat(0.0)).unwrap();
    v.set_ground_grid(data, n("cols") as usize, n("rows") as usize, n("x0"), n("z0"), n("step"), false, 1).unwrap();
    io::replay(&mut v, &std::fs::read_to_string(dir.join(strokes)).unwrap()).unwrap();
    v
}

/// The meshes' bits over scenes with Optimize regions, the quad budget's forced coarsening, tunnels and a project's strokes: one hash line per
/// patch into `S3D_FAST_REF` (written when missing, else compared). A speed-up of the one mesher must keep every line.
#[test]
#[ignore]
fn fast_mesh_reference() {
    use jc3_mesher::{heightfield_mesh, sculpt::sculpt_mesh, Diagonal, Directions, MeshParams, Patch};
    let Some(refp) = std::env::var_os("S3D_FAST_REF") else {
        eprintln!("S3D_FAST_REF not set: skipped");
        return;
    };
    let o = PreviewOpts::default();
    let mut lines: Vec<String> = Vec::new();
    let add = |lines: &mut Vec<String>, what: String, r: Result<PreviewMesh, jc3_core::KernelError>| {
        let line = match r {
            Ok(m) => format!("{what} {} {:016x}", m.quads.len(), fnv(&format!("{:?}", bits(&m)))),
            Err(e) => format!("{what} refused {:016x}", fnv(&e.to_string())),
        };
        eprintln!("{line}");
        lines.push(line);
    };
    let t0 = Instant::now();
    // S3D-G's test 8 runs (optimize, noise, tunnel) around 9_12_45
    for s in ["t8run1_strokes.jsonl", "t8run3_strokes.jsonl"] {
        let v = t8_volume(s);
        for (px, pz) in [(12, 45), (11, 45), (13, 45), (12, 44), (12, 46)] {
            add(&mut lines, format!("{s} 9_{px}_{pz}"), patch_preview(&v, 9, px, pz, -16384.0 + 512.0 * px as f64, -16384.0 + 512.0 * pz as f64, &o));
        }
    }
    // a bore and rough noise with Optimize regions (one over the border x = 64), three tolerances
    for tol in [0.5, 1.0, 2.0] {
        let mut v = Volume::new(0.5, hill()).unwrap();
        let tb = Brush { tool: Tool::Tunnel, shape: jc3_sculpt3d::brush::Shape::Capsule, radius: 4.0, strength: 1.0, hardness: 0.6, param: 0.6, ..Default::default() };
        v.begin_stroke(tb);
        for i in 0..=8 {
            v.dab(Dab { p: [10.0 + i as f64 * 13.5, 12.0, 64.0], n: [0.0, 1.0, 0.0], d: [0.0; 3] }).unwrap();
        }
        v.end_stroke();
        v.begin_stroke(Brush { tool: Tool::Noise, radius: 20.0, strength: 1.5, param: 2.0, seed: 7, ..Default::default() });
        v.dab(Dab { p: [40.0, 25.0, 40.0], n: [0.0, 1.0, 0.0], d: [0.0; 3] }).unwrap();
        v.end_stroke();
        v.begin_stroke(Brush { tool: Tool::Optimize, radius: 30.0, strength: tol, ..Default::default() });
        v.dab(Dab { p: [64.0, 12.0, 64.0], ..Default::default() }).unwrap();
        v.dab(Dab { p: [40.0, 25.0, 40.0], ..Default::default() }).unwrap();
        v.end_stroke();
        add(&mut lines, format!("optimize {tol} west"), patch_preview(&v, 9, 0, 0, -448.0, -128.0, &o));
        add(&mut lines, format!("optimize {tol} east"), patch_preview(&v, 9, 1, 0, 64.0, -128.0, &o));
    }
    // the quad budget: rough noise rings, the mesh after each (coarsened at 0.5 / 1 / 2 m past SCULPT_BUDGET, or refused)
    {
        let p = MeshParams::new(2048, 4.0, Diagonal::Best, Directions::Vertical, 20f64.to_radians().tan(), 35f64.to_radians().tan());
        let mut v = Volume::new(0.5, hill()).unwrap();
        for ring in 0..7 {
            v.begin_stroke(Brush { tool: Tool::Noise, radius: 30.0, strength: 3.0, param: 2.0, seed: ring as u32 + 1, ..Default::default() });
            for i in 0..8 {
                let a = i as f64 * std::f64::consts::TAU / 8.0;
                let (x, z) = (64.0 + (ring as f64 * 22.0) * a.cos(), 64.0 + (ring as f64 * 22.0) * a.sin());
                let y = 30.0 * (-((x - 64.0).powi(2) + (z - 64.0).powi(2)) / 3200.0).exp();
                v.dab(Dab { p: [x, y, z], n: [0.0, 1.0, 0.0], d: [0.0; 3] }).unwrap();
            }
            v.end_stroke();
            let mut flat = [0f32; 4];
            let h = jc3_sculpt3d::preview::ground_sampler(&v, &mut flat).unwrap();
            let mut cm = heightfield_mesh(&h, &Patch::new(9, 0, 0, -128.0, -128.0), &p).unwrap().mesh;
            let line = match sculpt_mesh(&mut cm, &h, &v) {
                Ok(st) => format!("budget ring {ring} {} {:016x} {:016x}", cm.quads.len(), fnv(&format!("{cm:?}")), fnv(&format!("{st:?}"))),
                Err(e) => format!("budget ring {ring} refused {:016x}", fnv(&e.to_string())),
            };
            eprintln!("{line}");
            lines.push(line);
        }
    }
    // a project's strokes (S3D_FAST_PREVIEW / S3D_FAST_STROKES): every patch its sculpt touches, at LOD 9 and LOD 10
    if let (Some(pj), Some(sl)) = (std::env::var_os("S3D_FAST_PREVIEW"), std::env::var_os("S3D_FAST_STROKES")) {
        let org = -16384.0;
        let mut v = Volume::new(0.5, Ground::Flat(0.0)).unwrap();
        let po = jc3_sculpt3d::preview::load_preview(&mut v, std::path::Path::new(&pj)).unwrap();
        io::replay(&mut v, &std::fs::read_to_string(&sl).unwrap()).unwrap();
        let mut keys: Vec<(i32, i32)> = v.sculpted_chunks().iter().map(|c| (((c[0] as f64 * 32.0 - org) / 512.0).floor() as i32, ((c[1] as f64 * 32.0 - org) / 512.0).floor() as i32)).collect();
        keys.sort();
        keys.dedup();
        for &(px, pz) in &keys {
            add(&mut lines, format!("project 9_{px}_{pz}"), patch_preview(&v, 9, px, pz, org + 512.0 * px as f64, org + 512.0 * pz as f64, &po));
        }
        let mut k10: Vec<(i32, i32)> = keys.iter().map(|&(x, z)| (x >> 1, z >> 1)).collect();
        k10.sort();
        k10.dedup();
        for &(px, pz) in &k10 {
            add(&mut lines, format!("project 10_{px}_{pz}"), patch_preview(&v, 10, px, pz, org + 1024.0 * px as f64, org + 1024.0 * pz as f64, &po));
        }
    }
    eprintln!("{} lines in {:.1} s", lines.len(), t0.elapsed().as_secs_f64());
    let text = lines.join("\n") + "\n";
    let path = std::path::Path::new(&refp);
    if path.exists() {
        let want = std::fs::read_to_string(path).unwrap();
        let diff: Vec<String> = want.lines().zip(text.lines()).filter(|(a, b)| a != b).map(|(a, b)| format!("  want {a}\n  got  {b}")).collect();
        assert!(diff.is_empty() && want.lines().count() == text.lines().count(), "the meshes changed:\n{}", diff.join("\n"));
        eprintln!("all {} lines as {}", lines.len(), path.display());
    } else {
        std::fs::write(path, text).unwrap();
        eprintln!("wrote {}", path.display());
    }
}
