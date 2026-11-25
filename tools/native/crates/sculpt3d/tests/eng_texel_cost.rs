//! S3D-ENG (live == baked for texels, orchestrator batch §3): what solving a sculpted patch's texels costs on the live path. S3D-G's role-play
//! strokes (`build/s3d/g/rp`) over the s3d_test ground, every patch they touch meshed by the one mesher (as the preview), then every sculpt quad's
//! texels solved as the writer does (`base_dirs` + `jc3_core::solid::solve`), timed per patch, single thread and on the volume's pool.
//! `cargo test --release -p jc3-sculpt3d --test eng_texel_cost -- --ignored --nocapture`.

use jc3_sculpt3d::ground::Ground;
use jc3_sculpt3d::io;
use jc3_sculpt3d::volume::Volume;
use jc3_surface::{base_dirs, vert_dir, vert_pos, Tile};
use std::time::Instant;

#[test]
#[ignore]
fn eng_texel_cost() {
    let ws = std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("../../../..");
    let log = std::fs::read_to_string(ws.join("build/s3d/g/rp/proj.jc3proj/layers/island/sculpt3d/strokes.jsonl")).unwrap();
    let mut v = Volume::new(0.5, Ground::Flat(0.0)).unwrap();
    let o = jc3_sculpt3d::preview::load_preview(&mut v, &ws.join("build/s3d/g/preview/preview.json")).unwrap();
    io::replay(&mut v, &log).unwrap();
    let mut flat = [0f32; 4];
    let h = jc3_sculpt3d::preview::ground_sampler(&v, &mut flat).unwrap();
    let p = jc3_mesher::MeshParams::new(o.budget, o.tol, jc3_mesher::Diagonal::Best, jc3_mesher::Directions::Vertical, o.tan_from, o.tan_to);
    let b = jc3_core::solid::Solid::bounds(&v).expect("the strokes changed something");
    let (p0, p1) = (((b[0] + 16384.0) / 512.0).floor() as i32, ((b[3] + 16384.0) / 512.0).floor() as i32);
    let (q0, q1) = (((b[2] + 16384.0) / 512.0).floor() as i32, ((b[5] + 16384.0) / 512.0).floor() as i32);
    for px in p0..=p1 {
        for pz in q0..=q1 {
            let (ox, oz) = (-16384.0 + px as f64 * 512.0, -16384.0 + pz as f64 * 512.0);
            let t = Instant::now();
            let cm = jc3_mesher::patch_mesh(&h, &jc3_mesher::Patch::new(9, px, pz, ox, oz), &p).unwrap();
            let ms_mesh = t.elapsed().as_secs_f64() * 1e3;
            let (mut wb_all, mut dd_all) = (Vec::new(), Vec::new());
            let (mut bb, mut dd) = (Vec::new(), Vec::new());
            let mut nsq = 0;
            for (k, q) in cm.quads.iter().enumerate() {
                if !cm.solid.get(k).copied().unwrap_or(false) {
                    continue;
                }
                nsq += 1;
                let tile = Tile::new(q.tile as usize);
                let cs: [[f64; 3]; 4] = std::array::from_fn(|c| vert_pos(&cm.verts[q.v[c] as usize], 9));
                let dirs: [[f64; 3]; 4] = std::array::from_fn(|c| vert_dir(&cm.verts[q.v[c] as usize]));
                base_dirs(&tile, &cs, &dirs, &mut bb, &mut dd);
                wb_all.extend(bb.iter().map(|b| [b[0] + ox, b[1], b[2] + oz]));
                dd_all.extend_from_slice(&dd);
            }
            if nsq == 0 {
                eprintln!("9_{px}_{pz}: {} quads, none sculpted (mesh {ms_mesh:.1} ms)", cm.quads.len());
                continue;
            }
            let t = Instant::now();
            let (_, _, rs) = jc3_core::solid::solve(&v, &h, &wb_all, &dd_all);
            let ms1 = t.elapsed().as_secs_f64() * 1e3;
            // the same solve split over the threads (chunks of 1024 texels, as a converter could)
            let t = Instant::now();
            use rayon::prelude::*;
            let par: Vec<_> = wb_all.par_chunks(1024).zip(dd_all.par_chunks(1024)).map(|(b, d)| jc3_core::solid::solve(&v, &h, b, d)).collect();
            let msn = t.elapsed().as_secs_f64() * 1e3;
            let miss = rs.iter().filter(|&&r| r > 0.05).count();
            eprintln!(
                "9_{px}_{pz}: {} quads ({nsq} sculpted), {} sculpt texels ({miss} > 5 cm); mesh {ms_mesh:.1} ms, solve {ms1:.1} ms on 1 thread, {msn:.1} ms on {} threads ({:.2} us / texel)",
                cm.quads.len(),
                wb_all.len(),
                rayon::current_num_threads(),
                ms1 * 1e3 / wb_all.len() as f64
            );
            assert_eq!(par.iter().map(|x| x.0.len()).sum::<usize>(), wb_all.len());
        }
    }
}
