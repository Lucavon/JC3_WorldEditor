//! S3D kernel tests: determinism (replay, threads), undo, every tool changes the field, the live preview (the build's mesher over
//! the volume): rims identical across patch borders, every tool on steep walls, ceilings and thin rock, timing of a live tick, no typed
//! value aborts, the op log's floats are exact.

use jc3_sculpt3d::brush::{Brush, Dab, Falloff, Shape, Tool};
use jc3_sculpt3d::ground::{Grid, Ground};
use jc3_sculpt3d::io;
use jc3_sculpt3d::volume::Volume;
use std::time::Instant;

/// A Gaussian hill: 30 m high, sigma 40 m, centred on (64, 64), on a 1 m grid over [-128, 256)², row 0 = Z max.
fn hill() -> Ground {
    let (n, x0) = (384usize, -128.0);
    let mut data = vec![0f32; n * n];
    for r in 0..n {
        for c in 0..n {
            let x = x0 + c as f64;
            let z = x0 + (n - 1 - r) as f64; // north_up
            let d2 = (x - 64.0).powi(2) + (z - 64.0).powi(2);
            data[r * n + c] = (30.0 * (-d2 / (2.0 * 40.0 * 40.0)).exp()) as f32;
        }
    }
    Ground::Grid(Grid { data, cols: n, rows: n, x0, z0: x0, step: 1.0, north_up: true })
}

fn vol() -> Volume {
    Volume::new(0.5, hill()).unwrap()
}

fn tunnel(v: &mut Volume) {
    let b = Brush { tool: Tool::Tunnel, shape: Shape::Capsule, radius: 4.0, strength: 1.0, hardness: 0.6, param: 0.6, ..Default::default() };
    v.begin_stroke(b);
    for i in 0..=8 {
        let x = 10.0 + i as f64 * 13.5;
        v.dab(Dab { p: [x, 12.0, 64.0], n: [0.0, 1.0, 0.0], d: [0.0; 3] }).unwrap();
    }
    v.end_stroke();
}

fn bricks_bytes(v: &Volume) -> Vec<u8> {
    io::snapshot(v, (0, 0))
}

/// The tunnel stroke bores through the hill: inside its axis there is air.
#[test]
fn tunnel_bores_through_the_hill() {
    let mut v = vol();
    assert!(v.field([64.0, 12.0, 64.0]) < -2.0);
    tunnel(&mut v);
    let f = v.field([64.0, 12.0, 64.0]);
    assert!(f > 2.0, "inside the bore: {f}");
}

/// A tunnel with TUNNEL_BED lays a flat road bed at its floor over the hill's flank: what stands over it goes, what lies under it is filled to
/// the bed's edges, and a climbing bed has no steps at its dabs.
#[test]
fn bed_cuts_and_fills_to_one_floor() {
    use jc3_sculpt3d::brush::TUNNEL_BED;
    let (r, param) = (7.0, 0.4);
    let floor = |x: f64| 17.0 + 0.1 * (x - 20.0); // 10 % up; the hill's flank at z = 40 crosses it on the way
    let mut v = vol();
    let ground = |v: &Volume, x: f64| (0..80).map(|k| k as f64 * 0.5).find(|&y| v.field([x, y, 40.0]) > 0.0).unwrap();
    let before: Vec<f64> = (0..18).map(|k| ground(&v, 20.0 + 4.0 * k as f64) - floor(20.0 + 4.0 * k as f64)).collect();
    assert!(before.iter().any(|&d| d > 2.0) && before.iter().any(|&d| d < -1.0), "a cut and a fill: {before:?}");
    v.begin_stroke(Brush { tool: Tool::Tunnel, shape: Shape::Capsule, radius: r, strength: 1.0, hardness: 0.6, param, flags: TUNNEL_BED, ..Default::default() });
    for k in 0..=17 {
        let x = 20.0 + 4.0 * k as f64;
        v.dab(Dab { p: [x, floor(x) + param * r, 40.0], n: [1.0, 0.0, 0.0], d: [0.0; 3] }).unwrap();
    }
    v.end_stroke();
    for k in 0..=120 {
        let x = 24.0 + 0.5 * k as f64;
        for z in [34.5, 37.0, 40.0, 43.0, 45.5] {
            let (over, under) = (v.field([x, floor(x) + 0.5, z]), v.field([x, floor(x) - 0.5, z]));
            assert!(over > 0.0 && under < 0.0, "bed at {x}, {z}: {over} over, {under} under");
        }
    }
    let far = vol();
    assert_eq!(v.field([60.0, 10.0, 60.0]), far.field([60.0, 10.0, 60.0]), "the hill beside it is untouched");
}

#[test]
fn replay_is_bit_identical_and_threads_do_not_matter() {
    let mut a = vol();
    a.set_threads(1);
    tunnel(&mut a);
    let b1 = Brush { tool: Tool::Add, radius: 6.0, strength: 0.4, ..Default::default() };
    a.begin_stroke(b1);
    for i in 0..10 {
        a.dab(Dab { p: [40.0 + i as f64, 20.0, 40.0], n: [0.3, 0.9, 0.1], d: [0.0; 3] }).unwrap();
    }
    let (br, dabs) = a.end_stroke().unwrap();
    let mut log = String::new();
    // reconstruct the log: the tunnel stroke's line from a second run, then this one
    let mut t = vol();
    t.begin_stroke(Brush { tool: Tool::Tunnel, shape: Shape::Capsule, radius: 4.0, strength: 1.0, hardness: 0.6, param: 0.6, ..Default::default() });
    let mut tdabs = Vec::new();
    for i in 0..=8 {
        let d = Dab { p: [10.0 + i as f64 * 13.5, 12.0, 64.0], n: [0.0, 1.0, 0.0], d: [0.0; 3] };
        t.dab(d).unwrap();
        tdabs.push(d);
    }
    let (tb, _) = t.end_stroke().unwrap();
    log.push_str(&io::stroke_json(0.5, &tb, &tdabs));
    log.push('\n');
    log.push_str(&io::stroke_json(0.5, &br, &dabs));
    log.push('\n');
    let mut b = vol();
    b.set_threads(8);
    assert_eq!(io::replay(&mut b, &log).unwrap(), 2);
    assert_eq!(bricks_bytes(&a), bricks_bytes(&b));
    // previews equal too, across thread counts
    let o = jc3_sculpt3d::preview::PreviewOpts::default();
    let ma = jc3_sculpt3d::preview::patch_preview(&a, 9, 0, 0, -128.0, -128.0, &o).unwrap();
    let mb = jc3_sculpt3d::preview::patch_preview(&b, 9, 0, 0, -128.0, -128.0, &o).unwrap();
    assert!(ma.quads == mb.quads && ma.pos.iter().zip(&mb.pos).all(|(x, y)| x.map(f64::to_bits) == y.map(f64::to_bits)));
    // snapshot round trip
    let snap = io::snapshot(&b, io::log_hash(&log));
    let mut c = vol();
    io::load_snapshot(&mut c, &snap, Some(io::log_hash(&log))).unwrap();
    assert_eq!(bricks_bytes(&c), bricks_bytes(&b));
    assert!(io::load_snapshot(&mut c, &snap, Some((1, 1))).is_err());
}

/// Live terrain on a sculpted patch (s3d-live-terrain): a ground region written in place changes the field where no brick is stored,
/// says `stale` only where a stored brick was made over the changed samples, and a replay over the new ground gives the bricks of a
/// volume made on that ground from the start (what the bake does with the next build's ground).
#[test]
fn ground_region_updates_the_ground_and_names_stale_bricks() {
    let mut v = vol();
    let b = Brush { tool: Tool::Tunnel, shape: Shape::Capsule, radius: 4.0, strength: 1.0, hardness: 0.6, param: 0.6, ..Default::default() };
    v.begin_stroke(b);
    let dabs: Vec<Dab> = (0..=8).map(|i| Dab { p: [10.0 + i as f64 * 13.5, 12.0, 64.0], n: [0.0, 1.0, 0.0], d: [0.0; 3] }).collect();
    for d in &dabs {
        v.dab(*d).unwrap();
    }
    let (tb, _) = v.end_stroke().unwrap();
    let log = io::stroke_json(0.5, &tb, &dabs) + "\n";
    let h_at = |v: &Volume, x: f64, z: f64| match &v.ground {
        Ground::Grid(g) => g.height(x, z),
        _ => unreachable!(),
    };
    // far from the bore (x -100 .. -90, z -100 .. -90): 5 m higher, nothing stale
    let (x0, z0, n) = (-100.0, -100.0, 11usize);
    let raised: Vec<f32> = (0..n * n).map(|i| (h_at(&v, x0 + (i % n) as f64, z0 + (i / n) as f64) + 5.0) as f32).collect();
    let field_before = v.field([-95.0, 1.0, -95.0]);
    let (bx, stale) = v.set_ground_region(&raised, n, n, x0, z0, 1.0, 7).unwrap();
    assert_eq!(bx, Some([x0, z0, x0 + 10.0, z0 + 10.0]));
    assert!(!stale, "no brick near ({x0}, {z0})");
    assert_eq!(v.ground_key, 7);
    assert!(v.field([-95.0, 1.0, -95.0]) < field_before - 4.0, "the field follows the raised ground");
    // the same heights again: nothing changed
    assert_eq!(v.set_ground_region(&raised, n, n, x0, z0, 1.0, 0).unwrap(), (None, false));
    // over the bore (x 60 .. 70, z 60 .. 70): 2 m lower, the bore's bricks are stale
    let (x1, z1) = (60.0, 60.0);
    let lowered: Vec<f32> = (0..n * n).map(|i| (h_at(&v, x1 + (i % n) as f64, z1 + (i / n) as f64) - 2.0) as f32).collect();
    let (_, stale) = v.set_ground_region(&lowered, n, n, x1, z1, 1.0, 0).unwrap();
    assert!(stale, "the bore's bricks were made over the old ground");
    // replay over the new ground == a fresh volume on that ground
    let ground = match &v.ground {
        Ground::Grid(g) => Ground::Grid(Grid { data: g.data.clone(), cols: g.cols, rows: g.rows, x0: g.x0, z0: g.z0, step: g.step, north_up: g.north_up }),
        _ => unreachable!(),
    };
    v.clear();
    assert_eq!(io::replay(&mut v, &log).unwrap(), 1);
    let mut fresh = Volume::new(0.5, ground).unwrap();
    fresh.ground_key = v.ground_key; // (the snapshot carries the key)
    io::replay(&mut fresh, &log).unwrap();
    assert_eq!(bricks_bytes(&v), bricks_bytes(&fresh));
    // a region off the lattice, or over a flat ground, is refused
    assert!(v.set_ground_region(&raised, n, n, x0 + 0.5, z0, 1.0, 0).is_err());
    assert!(v.set_ground_region(&raised, n, n, x0, z0, 2.0, 0).is_err());
    let mut flat = Volume::new(0.5, Ground::Flat(0.0)).unwrap();
    assert!(flat.set_ground_region(&raised, n, n, x0, z0, 1.0, 0).is_err());
}

#[test]
fn undo_redo_restore_bricks() {
    let mut v = vol();
    let empty = bricks_bytes(&v);
    tunnel(&mut v);
    let after = bricks_bytes(&v);
    assert_ne!(empty, after);
    assert!(v.undo());
    assert_eq!(bricks_bytes(&v), empty);
    assert!(v.redo());
    assert_eq!(bricks_bytes(&v), after);
}

#[test]
fn every_tool_changes_the_field() {
    use Tool::*;
    for tool in [Add, Dig, Inflate, Deflate, Smooth, Flatten, Pinch, Crease, Grab, Noise, Fill, Carve, Tunnel] {
        let mut v = vol();
        // a rough start so smooth has something to do
        v.begin_stroke(Brush { tool: Noise, radius: 8.0, strength: 1.0, param: 2.0, ..Default::default() });
        v.dab(Dab { p: [64.0, 30.0, 64.0], n: [0.0, 1.0, 0.0], ..Default::default() }).unwrap();
        v.end_stroke();
        let before = bricks_bytes(&v);
        let b = Brush { tool, radius: 6.0, strength: 0.5, falloff: Falloff::Smooth, plane: [0.0, 1.0, 0.0, 25.0], ..Default::default() };
        v.begin_stroke(b);
        v.dab(Dab { p: [64.0, 30.0, 64.0], n: [0.0, 1.0, 0.0], d: [0.0; 3] }).unwrap();
        v.dab(Dab { p: [66.0, 30.0, 64.0], n: [0.0, 1.0, 0.0], d: [2.0, 1.0, 0.0] }).unwrap();
        v.end_stroke();
        assert_ne!(before, bricks_bytes(&v), "{tool:?} changed nothing");
        let m = jc3_sculpt3d::preview::patch_preview(&v, 9, 0, 0, -128.0, -128.0, &Default::default()).unwrap();
        assert!(m.solid.iter().any(|&s| s == 1), "{tool:?}: no sculpted quad");
    }
}

/// The first point where the field turns rock along a ray, and the outward normal there.
fn surface(v: &Volume, o: [f64; 3], d: [f64; 3]) -> ([f64; 3], [f64; 3]) {
    let mut t = 0.0;
    while t < 60.0 {
        let p = [o[0] + d[0] * t, o[1] + d[1] * t, o[2] + d[2] * t];
        if v.field(p) < 0.0 {
            let g = v.gradient(p);
            let l = (g[0] * g[0] + g[1] * g[1] + g[2] * g[2]).sqrt();
            return (p, [g[0] / l, g[1] / l, g[2] / l]);
        }
        t += 0.05;
    }
    panic!("no surface from {o:?} along {d:?}");
}

/// Hard ground for the tools: a trench with steep walls, a bore (its ceiling) and a second bore 1.5 m beside it (thin rock).
fn hard_scene() -> Volume {
    let mut v = vol();
    v.begin_stroke(Brush { tool: Tool::Carve, shape: Shape::Capsule, radius: 10.0, strength: 1.0, hardness: 0.9, ..Default::default() });
    v.dab(Dab { p: [36.0, 22.0, 26.0], ..Default::default() }).unwrap();
    v.dab(Dab { p: [92.0, 22.0, 26.0], ..Default::default() }).unwrap();
    v.end_stroke();
    tunnel(&mut v);
    let b = Brush { tool: Tool::Tunnel, shape: Shape::Capsule, radius: 4.0, strength: 1.0, hardness: 0.6, ..Default::default() };
    v.begin_stroke(b);
    for i in 0..=4 {
        v.dab(Dab { p: [40.0 + i as f64 * 12.0, 12.0, 73.5], n: [0.0, 1.0, 0.0], d: [0.0; 3] }).unwrap();
    }
    v.end_stroke();
    v
}

/// Optimize in the one mesher (`Solid::coarse` -> `sculpt_mesh`'s `coarsen`): over the tunnel it removes sculpt quads, and more with a larger tolerance; the rim
/// with the next patch stays identical where the border runs through the region; a replay of the log (the bake's path) gives the same bits; outside the regions
/// nothing changes.
#[test]
fn optimize_coarsens_the_one_mesher() {
    use jc3_sculpt3d::preview::{patch_preview, PreviewMesh, PreviewOpts};
    let o = PreviewOpts::default();
    let (west, east) = (-448.0, 64.0);
    let rim = |m: &PreviewMesh| {
        let mut s: Vec<[u64; 2]> = m.pos.iter().filter(|p| p[0] == 64.0).map(|p| [p[1].to_bits(), p[2].to_bits()]).collect();
        s.sort();
        s.dedup();
        s
    };
    let bits = |m: &PreviewMesh| (m.pos.iter().map(|p| p.map(f64::to_bits)).collect::<Vec<_>>(), m.quads.clone(), m.solid.clone());
    let sculpted = |m: &PreviewMesh| m.solid.iter().filter(|&&s| s == 1).count();
    let mut plain = vol();
    tunnel(&mut plain);
    let p0 = (patch_preview(&plain, 9, 0, 0, west, -128.0, &o).unwrap(), patch_preview(&plain, 9, 1, 0, east, -128.0, &o).unwrap());
    let mut last = sculpted(&p0.0) + sculpted(&p0.1);
    for tol in [0.5, 1.0, 2.0] {
        let mut v = vol();
        let mut log = String::new();
        let tb = Brush { tool: Tool::Tunnel, shape: Shape::Capsule, radius: 4.0, strength: 1.0, hardness: 0.6, param: 0.6, ..Default::default() };
        v.begin_stroke(tb);
        let mut td = Vec::new();
        for i in 0..=8 {
            let d = Dab { p: [10.0 + i as f64 * 13.5, 12.0, 64.0], n: [0.0, 1.0, 0.0], d: [0.0; 3] };
            v.dab(d).unwrap();
            td.push(d);
        }
        let (tb, _) = v.end_stroke().unwrap();
        log.push_str(&io::stroke_json(0.5, &tb, &td));
        log.push('\n');
        // optimize the bore around the border x = 64 (and not its far end, x > 100)
        let ob = Brush { tool: Tool::Optimize, radius: 30.0, strength: tol, ..Default::default() };
        v.begin_stroke(ob);
        let od = Dab { p: [64.0, 12.0, 64.0], ..Default::default() };
        v.dab(od).unwrap();
        let (ob, _) = v.end_stroke().unwrap();
        log.push_str(&io::stroke_json(0.5, &ob, &[od]));
        log.push('\n');
        let t0 = Instant::now();
        let (w, e) = (patch_preview(&v, 9, 0, 0, west, -128.0, &o).unwrap(), patch_preview(&v, 9, 1, 0, east, -128.0, &o).unwrap());
        let ms = t0.elapsed().as_secs_f64() * 1e3 / 2.0;
        let n = sculpted(&w) + sculpted(&e);
        eprintln!("optimize tol {tol} m: {} -> {n} sculpted quads (west {} east {}), {ms:.1} ms per patch", sculpted(&p0.0) + sculpted(&p0.1), sculpted(&w), sculpted(&e));
        assert!(n <= last, "tol {tol}: more quads ({n}) than a smaller tolerance ({last})");
        last = n;
        assert!(rim(&w) == rim(&e), "tol {tol}: the rim at x = 64 differs");
        assert!(rim(&w) == rim(&p0.0), "tol {tol}: optimize moved the rim");
        assert!(w.pos.iter().all(|p| p.iter().all(|c| c.is_finite())) && w.quads.len() <= 8192 && e.quads.len() <= 8192);
        let mut r = vol();
        r.set_threads(1);
        assert_eq!(io::replay(&mut r, &log).unwrap(), 2);
        assert!(bits(&patch_preview(&r, 9, 1, 0, east, -128.0, &o).unwrap()) == bits(&e), "tol {tol}: the replay meshes differently");
        // an optimize region away from the sculpt changes nothing
        let mut far = vol();
        tunnel(&mut far);
        far.begin_stroke(ob);
        far.dab(Dab { p: [64.0, 20.0, -100.0], ..Default::default() }).unwrap();
        far.end_stroke();
        assert!(bits(&patch_preview(&far, 9, 1, 0, east, -128.0, &o).unwrap()) == bits(&p0.1), "tol {tol}: a far region changed the mesh");
    }
    assert!(last * 10 < (sculpted(&p0.0) + sculpted(&p0.1)) * 9, "optimize at 2 m removes less than 10 % of the sculpted quads");
}

/// A live tick of the game through the one mesher: a 20 m add dab moving 4 m per tick, then the preview of the 512 m patch it is in.
#[test]
fn timing_preview_tick() {
    use jc3_sculpt3d::preview::{patch_preview, PreviewOpts};
    let o = PreviewOpts::default();
    for threads in [1, 4, 0] {
        let mut v = vol();
        v.set_threads(threads);
        tunnel(&mut v);
        v.begin_stroke(Brush { tool: Tool::Add, radius: 20.0, strength: 0.3, ..Default::default() });
        let (mut dab, mut mesh, mut quads) = (Vec::new(), Vec::new(), 0);
        for i in 0..20 {
            let x = 10.0 + i as f64 * 4.0;
            let y = 30.0 * (-((x - 64.0).powi(2) + 14.0f64.powi(2)) / 3200.0).exp();
            let t0 = Instant::now();
            v.dab(Dab { p: [x, y, 50.0], n: [0.0, 1.0, 0.0], d: [0.0; 3] }).unwrap();
            let t1 = Instant::now();
            let m = patch_preview(&v, 9, 0, 0, -128.0, -128.0, &o).unwrap();
            let t2 = Instant::now();
            quads = quads.max(m.quads.len());
            dab.push((t1 - t0).as_secs_f64() * 1e3);
            mesh.push((t2 - t1).as_secs_f64() * 1e3);
        }
        v.end_stroke();
        let med = |x: &mut Vec<f64>| {
            x.sort_by(|a, b| a.partial_cmp(b).unwrap());
            (x[x.len() / 2], x[x.len() - 1])
        };
        let (d, m) = (med(&mut dab), med(&mut mesh));
        let n = if threads == 0 { rayon::current_num_threads() } else { threads };
        eprintln!("{n} threads: per tick median / worst: dab {:.1} / {:.1} ms, preview {:.1} / {:.1} ms (max {quads} quads)", d.0, d.1, m.0, m.1);
    }
}

/// The preview away from the origin's quadrant and at other voxel sizes: an arch at negative coordinates, its patch rims identical with the
/// next patch on x and on z, and the same bits from a replay of the log with 8 threads.
#[test]
fn preview_negative_coordinates_voxel_sizes_and_replay() {
    use jc3_sculpt3d::preview::{patch_preview, PreviewMesh, PreviewOpts};
    let o = PreviewOpts::default();
    for vs in [1.0, 0.25, 0.5] {
        let mut v = Volume::new(vs, Ground::Flat(-37.3)).unwrap();
        let mut log = String::new();
        let strokes = [
            (Brush { tool: Tool::Fill, radius: 9.0, strength: 1.0, hardness: 0.5, ..Default::default() }, vec![[-512.0, -37.3, -512.0]]),
            (Brush { tool: Tool::Carve, radius: 3.0, strength: 1.0, ..Default::default() }, vec![[-512.0, -33.0, -518.0], [-512.0, -33.0, -506.0]]),
        ];
        for (b, ps) in &strokes {
            v.begin_stroke(*b);
            for p in ps {
                v.dab(Dab { p: *p, ..Default::default() }).unwrap();
            }
            let (b, dabs) = v.end_stroke().unwrap();
            log.push_str(&io::stroke_json(vs, &b, &dabs));
            log.push('\n');
        }
        // patches meet at x = -512 and z = -512, through the arch
        let p = |ox: f64, oz: f64, v: &Volume| patch_preview(v, 9, 0, 0, ox, oz, &o).unwrap();
        let rim = |m: &PreviewMesh, axis: usize| {
            let mut s: Vec<[u64; 3]> = m.pos.iter().filter(|q| q[axis] == -512.0).map(|q| q.map(f64::to_bits)).collect();
            s.sort();
            s.dedup();
            s
        };
        let (sw, se, nw) = (p(-1024.0, -1024.0, &v), p(-512.0, -1024.0, &v), p(-1024.0, -512.0, &v));
        assert!(sw.solid.iter().any(|&s| s == 1) && se.solid.iter().any(|&s| s == 1), "vs {vs}: the arch is in both patches");
        assert!(rim(&sw, 0) == rim(&se, 0), "vs {vs}: x rim");
        assert!(rim(&sw, 2) == rim(&nw, 2), "vs {vs}: z rim");
        let mut r = Volume::new(vs, Ground::Flat(-37.3)).unwrap();
        r.set_threads(8);
        assert_eq!(io::replay(&mut r, &log).unwrap(), 2);
        let again = p(-512.0, -1024.0, &r);
        assert!(again.quads == se.quads && again.pos.iter().zip(&se.pos).all(|(a, b)| a.map(f64::to_bits) == b.map(f64::to_bits)), "vs {vs}: replay");
        eprintln!("vs {vs}: {} / {} / {} quads, rims {} / {} vertices", sw.quads.len(), se.quads.len(), nw.quads.len(), rim(&sw, 0).len(), rim(&sw, 2).len());
    }
}

/// Every tool on the steep wall, the ceiling and the thin rock, meshed by the one mesher (the preview = the build's `patch_mesh`, which
/// refuses an open mesh itself): finite positions, at most 8192 quads, sculpted quads present, the rim with the next patch identical
/// where the border (x = 64) runs through the stroke, and one thread gives the same bits.
/// Manifold over thin and roughened bores: bores thinner than a sculpt cell (4 m x 2 m) and bores roughened with cell-sized noise, at several radii, heights
/// and directions through the hill: every edge of the patch is used by at most two quads. (These pass with the tube rule off as well: the case that
/// needs it is `run3_saddle_tubes_stay_manifold`.)
#[test]
fn thin_tubes_stay_manifold() {
    use jc3_mesher::{heightfield_mesh, sculpt::sculpt_mesh, Diagonal, Directions, MeshParams, Patch};
    let p = MeshParams::new(2048, 4.0, Diagonal::Best, Directions::Vertical, 20f64.to_radians().tan(), 35f64.to_radians().tan());
    let mut worst = 0usize;
    // (r, y, direction, noise seed: 0 = none). Noise of a cell's size over a bore (as S3D-G's run 3: tunnel, then roughen) makes the saddle tubes
    let cases: Vec<(f64, f64, [f64; 3], u32)> = vec![(0.6, 14.0, [1.0, 0.0, 0.0], 0), (1.2, 12.6, [0.7, 0.0, 1.0], 0), (4.0, 14.0, [1.0, 0.0, 0.0], 1),
        (4.0, 14.0, [1.0, 0.0, 0.0], 2), (4.0, 14.0, [1.0, 0.0, 0.0], 3), (3.0, 18.0, [1.0, 0.0, 0.4], 4), (3.0, 18.0, [1.0, 0.0, 0.4], 5), (5.0, 11.0, [0.3, 0.0, 1.0], 6)];
    for (r, y, dir, seed) in cases {
        let mut v = vol();
        v.begin_stroke(Brush { tool: Tool::Tunnel, shape: Shape::Capsule, radius: r, strength: 1.0, hardness: 0.8, ..Default::default() });
        let l = dir[0] * dir[0] + dir[1] * dir[1] + dir[2] * dir[2];
        let d = [dir[0] / l.sqrt(), dir[1] / l.sqrt(), dir[2] / l.sqrt()];
        for i in 0..=60 {
            let t = -45.0 + i as f64 * 1.5;
            v.dab(Dab { p: [64.0 + d[0] * t, y + d[1] * t, 64.0 + d[2] * t], n: [0.0, 1.0, 0.0], d: [0.0; 3] }).unwrap();
        }
        v.end_stroke();
        if seed > 0 {
            v.begin_stroke(Brush { tool: Tool::Noise, radius: 12.0, strength: 1.5, param: 2.5, seed, ..Default::default() });
            for i in 0..=6 {
                let t = -15.0 + i as f64 * 5.0;
                v.dab(Dab { p: [64.0 + d[0] * t, y + d[1] * t + r, 64.0 + d[2] * t], n: [0.0, 1.0, 0.0], d: [0.0; 3] }).unwrap();
            }
            v.end_stroke();
        }
        let mut flat = [0f32; 4];
        let h = jc3_sculpt3d::preview::ground_sampler(&v, &mut flat).unwrap();
        let mut cm = heightfield_mesh(&h, &Patch::new(9, 0, 0, -128.0, -128.0), &p).unwrap().mesh;
        sculpt_mesh(&mut cm, &h, &v).unwrap();
        let mut uses: std::collections::HashMap<(u32, u32), u32> = std::collections::HashMap::new();
        for qd in &cm.quads {
            let cyc = [qd.v[0], qd.v[1], qd.v[3], qd.v[2]];
            for k in 0..4 {
                let (a, b) = (cyc[k], cyc[(k + 1) % 4]);
                *uses.entry((a.min(b), a.max(b))).or_insert(0) += 1;
            }
        }
        let over = uses.values().filter(|&&n| n > 2).count();
        eprintln!("thin tube r {r} at y {y} noise {seed}: {} quads, {over} edges of more than two quads", cm.quads.len());
        worst = worst.max(over);
    }
    assert_eq!(worst, 0, "a thin tube made a non-manifold edge");
}

/// The tube rule's real case (S3D-R P7-2): S3D-G's test 8 run 3 (tunnel, overhang, smooth, add, roughen, optimize from real input) on the s3d_test ground
/// (cropped to patch 9_12_45 + 64 m, tests/data). Without the rule this patch has 2 edges of four quads (the build's check refused it 7 times).
#[test]
fn run3_saddle_tubes_stay_manifold() {
    let dir = std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("tests").join("data");
    let meta: serde_json::Value = serde_json::from_str(&std::fs::read_to_string(dir.join("t8run3_ground.json")).unwrap()).unwrap();
    let raw = std::fs::read(dir.join("t8run3_ground.f32")).unwrap();
    let data: Vec<f32> = raw.chunks_exact(4).map(|b| f32::from_le_bytes([b[0], b[1], b[2], b[3]])).collect();
    let n = |k: &str| meta[k].as_f64().unwrap();
    let mut v = Volume::new(0.5, Ground::Flat(0.0)).unwrap();
    v.set_ground_grid(data, n("cols") as usize, n("rows") as usize, n("x0"), n("z0"), n("step"), false, 1).unwrap();
    io::replay(&mut v, &std::fs::read_to_string(dir.join("t8run3_strokes.jsonl")).unwrap()).unwrap();
    let m = jc3_sculpt3d::preview::patch_preview(&v, 9, 12, 45, -10240.0, 6656.0, &jc3_sculpt3d::preview::PreviewOpts::default()).unwrap();
    let key = |p: &[f64; 3]| p.map(|c| (c * 1000.0).round() as i64);
    let mut uses: std::collections::HashMap<([i64; 3], [i64; 3]), u32> = std::collections::HashMap::new();
    for q in &m.quads {
        let cyc = [q[0], q[1], q[3], q[2]];
        for k in 0..4 {
            let (a, b) = (key(&m.pos[cyc[k] as usize]), key(&m.pos[cyc[(k + 1) % 4] as usize]));
            *uses.entry((a.min(b), a.max(b))).or_insert(0) += 1;
        }
    }
    let over = uses.values().filter(|&&c| c > 2).count();
    eprintln!("run 3, 9_12_45: {} quads ({} sculpted), {over} edges of more than two quads", m.quads.len(), m.solid.iter().filter(|&&s| s == 1).count());
    assert_eq!(over, 0, "run 3's saddle tubes: non-manifold edges");
}

/// S3D-R pass 7b: S3D-G's test 8 run 1 (with its real roughen stroke, the one that left a vertex past `OFF_FREE`) on the same ground: the patch meshes
/// (an off vertex is a stat, never a refusal: the live view and the settle must not stop) and stays manifold.
#[test]
fn run1_roughen_meshes_without_refusal() {
    let dir = std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("tests").join("data");
    let meta: serde_json::Value = serde_json::from_str(&std::fs::read_to_string(dir.join("t8run3_ground.json")).unwrap()).unwrap();
    let raw = std::fs::read(dir.join("t8run3_ground.f32")).unwrap();
    let data: Vec<f32> = raw.chunks_exact(4).map(|b| f32::from_le_bytes([b[0], b[1], b[2], b[3]])).collect();
    let n = |k: &str| meta[k].as_f64().unwrap();
    let mut v = Volume::new(0.5, Ground::Flat(0.0)).unwrap();
    v.set_ground_grid(data, n("cols") as usize, n("rows") as usize, n("x0"), n("z0"), n("step"), false, 1).unwrap();
    io::replay(&mut v, &std::fs::read_to_string(dir.join("t8run1_strokes.jsonl")).unwrap()).unwrap();
    let m = jc3_sculpt3d::preview::patch_preview(&v, 9, 12, 45, -10240.0, 6656.0, &jc3_sculpt3d::preview::PreviewOpts::default())
        .expect("run 1 must mesh: an off-surface vertex is a stat, not a refusal");
    let key = |p: &[f64; 3]| p.map(|c| (c * 1000.0).round() as i64);
    let mut uses: std::collections::HashMap<([i64; 3], [i64; 3]), u32> = std::collections::HashMap::new();
    for q in &m.quads {
        let cyc = [q[0], q[1], q[3], q[2]];
        for k in 0..4 {
            let (a, b) = (key(&m.pos[cyc[k] as usize]), key(&m.pos[cyc[(k + 1) % 4] as usize]));
            *uses.entry((a.min(b), a.max(b))).or_insert(0) += 1;
        }
    }
    let over = uses.values().filter(|&&c| c > 2).count();
    eprintln!("run 1, 9_12_45: {} quads ({} sculpted), {over} edges of more than two quads", m.quads.len(), m.solid.iter().filter(|&&s| s == 1).count());
    assert_eq!(over, 0, "run 1: non-manifold edges");
}

/// The quad budget (orchestrator, S3D-G's 7.6K of 8.2K HUD): ever more rough sculpt in one patch. Each mesh is within 8192 quads (coarsened to 0.5 / 1 /
/// 2 m past SCULPT_BUDGET), or the patch is refused with the reason. Never a silent failure, never a panic.
#[test]
fn quad_budget_coarsens_then_refuses_with_a_reason() {
    use jc3_mesher::{heightfield_mesh, sculpt::{sculpt_mesh, MAX_PATCH_QUADS, SCULPT_BUDGET}, Diagonal, Directions, MeshParams, Patch};
    let p = MeshParams::new(2048, 4.0, Diagonal::Best, Directions::Vertical, 20f64.to_radians().tan(), 35f64.to_radians().tan());
    let mut v = vol();
    let (mut coarsened, mut refused) = (false, false);
    for ring in 0..10 {
        // rough noise (2 m features, 3 m deep) over a growing square of the patch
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
        match sculpt_mesh(&mut cm, &h, &v) {
            Ok(st) => {
                eprintln!("ring {ring}: {} quads, budget tolerance {} m", cm.quads.len(), st.budget_tol);
                assert!(cm.quads.len() <= MAX_PATCH_QUADS, "{} quads passed", cm.quads.len());
                coarsened |= st.budget_tol > 0.0;
                if st.budget_tol == 0.0 {
                    assert!(cm.quads.len() <= SCULPT_BUDGET);
                }
            }
            Err(e) => {
                let m = e.to_string();
                eprintln!("ring {ring}: refused: {m}");
                assert!(m.contains("too detailed for one patch"), "{m}");
                refused = true;
                break;
            }
        }
    }
    eprintln!("coarsened by the budget: {coarsened}, refused: {refused}");
}

/// Border ownership (orchestrator, S3D-R P7-6): a bore crossing the patch border x = 64 at a slant. Both patches mesh (each checks its own closedness with the
/// off-plane border vertices as rim); every border vertex in the plane is within 1 m of the solid; every edge at an off-plane border vertex both patches
/// share is used by exactly two quads of the two patches together (the seam closes there).
#[test]
fn slanted_bore_across_a_border() {
    use jc3_sculpt3d::preview::{ground_sampler, patch_preview, PreviewOpts};
    let mut v = vol();
    v.begin_stroke(Brush { tool: Tool::Tunnel, shape: Shape::Capsule, radius: 4.0, strength: 1.0, hardness: 0.6, param: 0.4, ..Default::default() });
    let d = [0.86, 0.0, 0.51];
    for i in 0..=80 {
        let t = -60.0 + i as f64 * 1.5;
        v.dab(Dab { p: [64.0 + d[0] * t, 13.0, 60.0 + d[2] * t], n: [0.0, 1.0, 0.0], d: [0.0; 3] }).unwrap();
    }
    v.end_stroke();
    let o = PreviewOpts::default();
    let (w, e) = (patch_preview(&v, 9, 0, 0, -448.0, -128.0, &o).unwrap(), patch_preview(&v, 9, 1, 0, 64.0, -128.0, &o).unwrap());
    let mut flat = [0f32; 4];
    let h = ground_sampler(&v, &mut flat).unwrap();
    let key = |p: &[f64; 3]| p.map(|c| (c * 1000.0).round() as i64);
    // in-plane border vertices of sculpt quads: within 1 m of the solid
    let mut worst_in_plane = 0usize;
    for m in [&w, &e] {
        for (q, &s) in m.quads.iter().zip(&m.solid) {
            if s == 1 {
                for &i in q {
                    let p = m.pos[i as usize];
                    // (a border vertex the sculpt made; one on the 4 m lattice is the height field's ring vertex, adaptive-interpolated by design)
                    let lattice = ((p[2] + 128.0) / 4.0 - ((p[2] + 128.0) / 4.0).round()).abs() < 1e-6;
                    if (p[0] - 64.0).abs() < 1e-6 && !lattice && jc3_core::solid::nearest(&v, &h, p, 1.0, (false, false)).is_none() && v.field(p) != 0.0 {
                        worst_in_plane += 1;
                    }
                }
            }
        }
    }
    // the seam at the off-plane border vertices: vertices within 2 m of the border (not on it) that both patches use
    let near = |m: &jc3_sculpt3d::preview::PreviewMesh| m.pos.iter().filter(|p| (p[0] - 64.0).abs() > 1e-6 && (p[0] - 64.0).abs() <= 2.0).map(|p| key(p)).collect::<std::collections::HashSet<_>>();
    let shared: std::collections::HashSet<_> = near(&w).intersection(&near(&e)).copied().collect();
    let mut uses: std::collections::HashMap<([i64; 3], [i64; 3]), u32> = std::collections::HashMap::new();
    let mut seen = std::collections::HashSet::new();
    for m in [&w, &e] {
        for q in &m.quads {
            let c = [key(&m.pos[q[0] as usize]), key(&m.pos[q[1] as usize]), key(&m.pos[q[3] as usize]), key(&m.pos[q[2] as usize])];
            let mut s = c;
            s.sort();
            if !seen.insert(s) {
                continue; // a quad both patches make (in the border plane)
            }
            for k in 0..4 {
                let (a, b) = (c[k], c[(k + 1) % 4]);
                *uses.entry((a.min(b), a.max(b))).or_insert(0) += 1;
            }
        }
    }
    let bad = uses.iter().filter(|((a, b), &n)| (shared.contains(a) || shared.contains(b)) && n != 2).count();
    eprintln!("slanted bore: {} + {} quads, {} shared off-plane rim vertices, in-plane border vertices over 1 m: {worst_in_plane}, seam edges at them not used twice: {bad}",
        w.quads.len(), e.quads.len(), shared.len());
    assert_eq!(worst_in_plane, 0, "border vertices in the plane more than 1 m off the solid");
    assert_eq!(bad, 0, "the seam does not close at the off-plane border vertices");
}

/// A deep bore beside a patch border under a ridge 63 degrees steep along it (zoo-sculpt3d's z = 6144, S3D-G's curtains and folds): the bore runs 4 m off the
/// border x = 64, its wall 3 m beyond the plane, 50 m under the steep flanks. Layers leaning with that ground climb 8 m over a 4 m cell and span the bore from
/// floor to ceiling, so the border vertices (held in their plane) made quads standing in the plane from floor to ceiling, their texels hanging in the bore's
/// air. With the deep frame (`sculpt::DEEP_TOP`) no quad in the plane is that tall, its texels land on the rock (the writer's solve, as `diag_border_stretch`),
/// and both patches hold the same border vertices.
#[test]
fn deep_bore_beside_a_border_under_a_steep_ridge() {
    use jc3_sculpt3d::preview::{ground_sampler, patch_preview, PreviewOpts};
    use jc3_surface::{base_dirs, Tile};
    let (n, x0) = (384usize, -128.0);
    let mut data = vec![0f32; n * n];
    for r in 0..n {
        for c in 0..n {
            let z = x0 + (n - 1 - r) as f64; // north_up
            data[r * n + c] = (20.0 + 70.0 * (-((z - 64.0) / 30.0).powi(2)).exp()) as f32;
        }
    }
    let mut v = Volume::new(0.5, Ground::Grid(jc3_sculpt3d::ground::Grid { data, cols: n, rows: n, x0, z0: x0, step: 1.0, north_up: true })).unwrap();
    v.begin_stroke(Brush { tool: Tool::Tunnel, shape: Shape::Capsule, radius: 7.0, strength: 1.0, hardness: 0.9, param: 0.5, ..Default::default() });
    for i in 0..=44 {
        let z = 20.0 + i as f64 * 2.0;
        v.dab(Dab { p: [60.0, 12.0 + 0.1 * (z - 20.0), z], n: [0.0, 1.0, 0.0], d: [0.0; 3] }).unwrap();
    }
    v.end_stroke();
    let o = PreviewOpts::default();
    let (w, e) = (patch_preview(&v, 9, 0, 0, -448.0, -128.0, &o).unwrap(), patch_preview(&v, 9, 1, 0, 64.0, -128.0, &o).unwrap());
    let mut flat = [0f32; 4];
    let h = ground_sampler(&v, &mut flat).unwrap();
    let key = |p: &[f64; 3]| p.map(|c| (c * 1000.0).round() as i64);
    let (mut tall, mut in_plane, mut texels, mut air) = (0usize, 0usize, 0usize, 0usize);
    let (mut bb, mut dd) = (Vec::new(), Vec::new());
    let mut rims: Vec<std::collections::BTreeSet<[i64; 3]>> = Vec::new();
    for m in [&w, &e] {
        let mut rim = std::collections::BTreeSet::new();
        for (k, q) in m.quads.iter().enumerate() {
            if m.solid[k] != 1 {
                continue;
            }
            let cs: [[f64; 3]; 4] = std::array::from_fn(|c| m.pos[q[c] as usize]);
            for p in &cs {
                if (p[0] - 64.0).abs() < 1e-6 {
                    rim.insert(key(p));
                }
            }
            if !cs.iter().all(|p| (p[0] - 64.0).abs() < 1e-6) || m.pos.as_ptr() != w.pos.as_ptr() {
                continue; // (a quad in the plane: both patches make it, counted once)
            }
            in_plane += 1;
            let ys = cs.map(|p| p[1]);
            if ys.iter().cloned().fold(f64::MIN, f64::max) - ys.iter().cloned().fold(f64::MAX, f64::min) > 8.0 {
                tall += 1;
                eprintln!("  tall in-plane quad {k}: {:?}", cs.map(|p| p.map(|c| (c * 100.0).round() / 100.0)));
            }
            let dirs: [[f64; 3]; 4] = std::array::from_fn(|c| m.dirs[q[c] as usize].map(|d| d as f64 / 127.0));
            base_dirs(&Tile::new(m.tiles[k] as usize), &cs, &dirs, &mut bb, &mut dd);
            let (_, _, rs) = jc3_core::solid::solve(&v, &h, &bb, &dd);
            texels += rs.len();
            air += rs.iter().filter(|&&r| r > 1.0).count();
        }
        rims.push(rim);
    }
    eprintln!("deep bore beside a border: {} + {} quads, {in_plane} in the border plane ({tall} over 8 m tall), their texels over 1 m off the rock {air} of {texels}, border vertices {} / {}",
        w.quads.len(), e.quads.len(), rims[0].len(), rims[1].len());
    assert!(in_plane > 0, "the case lost its border quads");
    assert_eq!(tall, 0, "quads standing in the border plane from floor to ceiling");
    assert_eq!(air, 0, "texels of the border plane's quads left in the bore's air");
    assert_eq!(rims[0], rims[1], "the patches' border vertices differ");
}

/// The quad budget's coarsening branch (orchestrator: the gap in `quad_budget_coarsens_then_refuses_with_a_reason`): from rough sculpt just under the budget,
/// small rough strokes one at a time until a patch passes SCULPT_BUDGET: it is coarsened (budget_tol > 0) and stays within 8192, not refused.
#[test]
fn quad_budget_coarsening_branch() {
    use jc3_mesher::{heightfield_mesh, sculpt::{sculpt_mesh, MAX_PATCH_QUADS, SCULPT_BUDGET}, Diagonal, Directions, MeshParams, Patch};
    let p = MeshParams::new(2048, 4.0, Diagonal::Best, Directions::Vertical, 20f64.to_radians().tan(), 35f64.to_radians().tan());
    let mut v = vol();
    let rough = |v: &mut Volume, c: [f64; 2], r: f64, seed: u32| {
        v.begin_stroke(Brush { tool: Tool::Noise, radius: r, strength: 3.0, param: 2.0, seed, ..Default::default() });
        let y = 30.0 * (-((c[0] - 64.0).powi(2) + (c[1] - 64.0).powi(2)) / 3200.0).exp();
        v.dab(Dab { p: [c[0], y, c[1]], n: [0.0, 1.0, 0.0], d: [0.0; 3] }).unwrap();
        v.end_stroke();
    };
    for ring in 0..4 {
        for i in 0..8 {
            let a = i as f64 * std::f64::consts::TAU / 8.0;
            rough(&mut v, [64.0 + ring as f64 * 22.0 * a.cos(), 64.0 + ring as f64 * 22.0 * a.sin()], 30.0, ring * 8 + i + 1);
        }
    }
    let over_used = |cm: &jc3_core::ControlMesh| {
        let mut uses: std::collections::HashMap<(u32, u32), u32> = std::collections::HashMap::new();
        for qd in &cm.quads {
            let cyc = [qd.v[0], qd.v[1], qd.v[3], qd.v[2]];
            for e in 0..4 {
                let (a, b) = (cyc[e], cyc[(e + 1) % 4]);
                *uses.entry((a.min(b), a.max(b))).or_insert(0) += 1;
            }
        }
        uses.values().filter(|&&n| n > 2).count()
    };
    let mut hit = None;
    for k in 0..80 {
        let a = k as f64 * 2.399;
        let rr = 100.0 + (k % 5) as f64 * 25.0;
        rough(&mut v, [64.0 + rr * a.cos(), 64.0 + rr * a.sin()], 14.0, 100 + k);
        let mut flat = [0f32; 4];
        let h = jc3_sculpt3d::preview::ground_sampler(&v, &mut flat).unwrap();
        let mut cm = heightfield_mesh(&h, &Patch::new(9, 0, 0, -128.0, -128.0), &p).unwrap().mesh;
        match sculpt_mesh(&mut cm, &h, &v) {
            Ok(st) if st.budget_tol > 0.0 => {
                // S3D-R P8-2: the coarsened mesh stays manifold (this rough noise had 6 edges of four quads inside the patch before S3D-K2's greedy
                // tube rule, coarsened or not) and opens no hole
                assert_eq!(over_used(&cm), 0, "coarsening made an edge of more than two quads");
                assert_eq!(jc3_mesher::fold::open_edges(&cm, 1e-3, &st.rim_extra), 0, "coarsening opened the mesh");
                hit = Some((k, cm.quads.len(), st.budget_tol, st.coarsened));
                break;
            }
            Ok(_) => {
                assert!(cm.quads.len() <= SCULPT_BUDGET);
                assert_eq!(over_used(&cm), 0, "step {k}: the rough noise made an edge of more than two quads");
            }
            Err(e) => panic!("refused before the coarsening branch was reached (step {k}): {e}"),
        }
    }
    let (k, n, t, c) = hit.expect("the budget was never passed");
    eprintln!("coarsening branch at step {k}: {n} quads after coarsening {c} quads at {t} m");
    assert!(n <= MAX_PATCH_QUADS);
}

#[test]
fn sliver_bound_over_every_tool() {
    // S3D-R S-2: the sliver repair's bound under `cargo test`: every tool on the steep wall, the ceiling and the thin rock, meshed by `sculpt_mesh` itself
    // (its stats: the worst sculpt quad aspect after the repair and Optimize, and the slivers it could not mend)
    use jc3_mesher::{heightfield_mesh, sculpt::{sculpt_mesh, MAX_ASPECT}, Diagonal, Directions, MeshParams, Patch};
    use Tool::*;
    let base = hard_scene();
    let sites = [
        ("steep wall", surface(&base, [64.0, 22.0, 26.0], [0.0, 0.0, 1.0])),
        ("ceiling", surface(&base, [64.0, 12.0, 64.0], [0.0, 1.0, 0.0])),
        ("thin rock", surface(&base, [64.0, 12.0, 64.0], [0.0, 0.0, 1.0])),
    ];
    let p = MeshParams::new(2048, 4.0, Diagonal::Best, Directions::Vertical, 20f64.to_radians().tan(), 35f64.to_radians().tan());
    let (mut worst, mut left, mut cases, mut off) = (0.0f64, 0usize, 0usize, 0usize);
    for tool in [Add, Dig, Inflate, Deflate, Smooth, Flatten, Pinch, Crease, Grab, Noise, Fill, Carve, Tunnel, Optimize] {
        for (name, (pt, n)) in &sites {
            let mut v = hard_scene();
            let r = if *name == "thin rock" { 2.0 } else { 4.0 };
            v.begin_stroke(Brush { tool, radius: r, strength: 0.5, hardness: 0.3, ..Default::default() });
            for k in 0..3 {
                v.dab(Dab { p: [pt[0] + k as f64, pt[1], pt[2]], n: *n, d: if k == 0 { [0.0; 3] } else { [n[0] * 0.5 + 1.0, n[1] * 0.5, n[2] * 0.5] } }).unwrap();
            }
            v.end_stroke();
            let mut flat = [0f32; 4];
            let h = jc3_sculpt3d::preview::ground_sampler(&v, &mut flat).unwrap();
            let mut cm = heightfield_mesh(&h, &Patch::new(9, 0, 0, -128.0, -128.0), &p).unwrap().mesh;
            let st = sculpt_mesh(&mut cm, &h, &v).unwrap();
            if st.worst_aspect > worst && std::env::var_os("SLIVER_DEBUG").is_some() {
                for (q, qd) in cm.quads.iter().enumerate() {
                    if !cm.solid.get(q).copied().unwrap_or(false) {
                        continue;
                    }
                    let p: [[f64; 3]; 4] = std::array::from_fn(|c| jc3_surface::vert_pos(&cm.verts[qd.v[c] as usize], 9));
                    let e: Vec<f64> = [(0, 1), (1, 3), (3, 2), (2, 0)].iter().map(|&(a, b)| ((p[a][0] - p[b][0]).powi(2) + (p[a][1] - p[b][1]).powi(2) + (p[a][2] - p[b][2]).powi(2)).sqrt()).collect();
                    let asp = e.iter().cloned().fold(0.0, f64::max) / e.iter().cloned().fold(f64::INFINITY, f64::min).max(1e-9);
                    if asp > 20.0 {
                        eprintln!("{tool:?} {name}: quad {q} aspect {asp:.1} edges {e:.2?} corners {p:.2?}");
                        break;
                    }
                }
            }
            worst = worst.max(st.worst_aspect);
            left += st.slivers_left;
            off += st.off_vertices;
            cases += 1;
            // manifold (S3D-K, the tube rule): no quad edge of the whole patch is used by more than two quads
            let mut uses: std::collections::HashMap<(u32, u32), u32> = std::collections::HashMap::new();
            for qd in &cm.quads {
                let cyc = [qd.v[0], qd.v[1], qd.v[3], qd.v[2]];
                for k in 0..4 {
                    let (a, b) = (cyc[k], cyc[(k + 1) % 4]);
                    *uses.entry((a.min(b), a.max(b))).or_insert(0) += 1;
                }
            }
            let over = uses.values().filter(|&&n| n > 2).count();
            assert_eq!(over, 0, "{tool:?} on the {name}: {over} edges of more than two quads");
        }
    }
    eprintln!("{cases} cases: worst sculpt quad aspect {worst:.2}, slivers left {left} (MAX_ASPECT {MAX_ASPECT}), free vertices off the solid {off}");
    // the repair keeps vertices on the surface (S3D-B): a sliver whose ends cannot move apart along it stays a little over MAX_ASPECT (measured: worst
    // 6.64, 336 quads over 6 in the 42 cases; the fins were 47-200). Into the rock it reached 5.99 / 0, with vertices up to 4.75 m inside.
    assert!(worst <= MAX_ASPECT * 1.25, "worst aspect {worst:.2}, {left} slivers left");
}

#[test]
fn every_tool_on_walls_ceilings_and_thin_rock_preview() {
    use jc3_sculpt3d::preview::{patch_preview, PreviewMesh, PreviewOpts};
    use Tool::*;
    let base = hard_scene();
    let sites = [
        ("steep wall", surface(&base, [64.0, 22.0, 26.0], [0.0, 0.0, 1.0])),
        ("ceiling", surface(&base, [64.0, 12.0, 64.0], [0.0, 1.0, 0.0])),
        ("thin rock", surface(&base, [64.0, 12.0, 64.0], [0.0, 0.0, 1.0])),
    ];
    let o = PreviewOpts::default();
    // two patches split at x = 64, through every site (the hill's grid is clamped beyond its edge)
    let (west, east) = (-448.0, 64.0);
    let rim = |m: &PreviewMesh| {
        let mut s: Vec<[u64; 2]> = m.pos.iter().filter(|p| p[0] == 64.0).map(|p| [p[1].to_bits(), p[2].to_bits()]).collect();
        s.sort();
        s.dedup();
        s
    };
    let bits = |m: &PreviewMesh| (m.pos.iter().map(|p| p.map(f64::to_bits)).collect::<Vec<_>>(), m.quads.clone(), m.solid.clone());
    let set = |m: &PreviewMesh| m.pos.iter().map(|p| p.map(f64::to_bits)).collect::<std::collections::BTreeSet<_>>();
    let base_set = set(&patch_preview(&base, 9, 1, 0, east, -128.0, &o).unwrap());
    let t0 = Instant::now();
    for tool in [Add, Dig, Inflate, Deflate, Smooth, Flatten, Pinch, Crease, Grab, Noise, Fill, Carve, Tunnel, Optimize] {
        for (name, (p, n)) in &sites {
            let what = format!("{tool:?} on the {name}");
            let r = if *name == "thin rock" { 2.0 } else { 4.0 };
            let b = Brush { tool, radius: r, strength: 0.5, hardness: 0.3, param: 0.0, ..Default::default() };
            let stroke = |v: &mut Volume| {
                v.begin_stroke(b);
                for k in 0..3 {
                    let q = [p[0] + k as f64, p[1], p[2]];
                    v.dab(Dab { p: q, n: *n, d: if k == 0 { [0.0; 3] } else { [n[0] * 0.5 + 1.0, n[1] * 0.5, n[2] * 0.5] } }).unwrap();
                }
                v.end_stroke();
            };
            let mut v = hard_scene();
            stroke(&mut v);
            let w = patch_preview(&v, 9, 0, 0, west, -128.0, &o).unwrap_or_else(|e| panic!("{what}: west {e:?}"));
            let e = patch_preview(&v, 9, 1, 0, east, -128.0, &o).unwrap_or_else(|e| panic!("{what}: east {e:?}"));
            for m in [&w, &e] {
                assert!(m.pos.iter().all(|q| q.iter().all(|x| x.is_finite())), "{what}: a position is not finite");
                assert!(m.quads.len() <= 8192, "{what}: {} quads", m.quads.len());
                assert!(m.solid.iter().any(|&s| s == 1), "{what}: no sculpted quad");
            }
            assert!(rim(&w) == rim(&e), "{what}: the rim at x = 64 differs ({} / {} vertices)", rim(&w).len(), rim(&e).len());
            let mut one = hard_scene();
            one.set_threads(1);
            stroke(&mut one);
            assert!(bits(&patch_preview(&one, 9, 1, 0, east, -128.0, &o).unwrap()) == bits(&e), "{what}: threads changed the mesh");
            let moved = set(&e).difference(&base_set).count();
            eprintln!("{what}: {} + {} quads, rim {} vertices, {moved} vertices moved", w.quads.len(), e.quads.len(), rim(&w).len());
        }
    }
    eprintln!("42 tool x site previews (x 3) in {:.1} s", t0.elapsed().as_secs_f64());
}

/// No brush value aborts or hangs: huge strengths, radii, capsules, grab moves and coordinates are refused before anything is
/// allocated or changed (S3D-R: strength 1e6 asked for a 256 TB gather, which aborts the process).
#[test]
fn no_value_aborts_or_hangs() {
    use Tool::*;
    let t0 = Instant::now();
    let p = [64.0, 30.0, 64.0];
    for tool in [Add, Dig, Inflate, Deflate, Smooth, Flatten, Pinch, Crease, Grab, Noise, Fill, Carve, Tunnel, Optimize] {
        for (strength, radius, d, far) in [
            (1e6, 4.0, [0.0; 3], 0.0),
            (1e300, 4.0, [0.0; 3], 0.0),
            (-1e12, 4.0, [0.0; 3], 0.0),
            (0.5, 1e4, [0.0; 3], 0.0),
            (0.5, 1e5, [0.0; 3], 0.0),
            (1.0, 4.0, [1.7e5, 0.0, 0.0], 0.0),
            (0.5, 4.0, [0.0; 3], 1e5),
            (0.5, 4.0, [0.0; 3], 1e7),
        ] {
            let mut v = vol();
            let b = Brush { tool, radius, strength, param: if tool == Noise { 1e-300 } else { 0.0 }, ..Default::default() };
            v.begin_stroke(b);
            let mut refused = 0;
            for q in [p, [p[0] + far, p[1], p[2]]] {
                let before = bricks_bytes(&v);
                if let Err(e) = v.dab(Dab { p: q, n: [0.0, 1.0, 0.0], d }) {
                    refused += 1;
                    assert!(!e.is_empty());
                    assert!(bricks_bytes(&v) == before, "{tool:?} s {strength} r {radius}: a refused dab changed the volume ({e})");
                }
            }
            let (_, dabs) = v.end_stroke().unwrap_or((b, Vec::new()));
            assert_eq!(dabs.len() + refused, 2, "refused dabs are not recorded");
            if b.check().is_err() {
                assert_eq!(refused, 2, "{tool:?} s {strength} r {radius}: a bad brush was used");
            }
        }
    }
    let s = t0.elapsed().as_secs_f64();
    eprintln!("all refusals in {s:.2} s");
    assert!(s < 30.0, "a refusal took too long: {s:.1} s");
}

/// Decision 4 beyond the brush: the preview, the ground grid, the raycast and the thread count take any typed value without a panic
/// or a hang (an answer or a refusal), and a refusal leaves the volume as it was.
#[test]
fn no_value_aborts_the_preview_ground_or_raycast() {
    use jc3_sculpt3d::preview::{patch_preview, PreviewOpts};
    let t0 = Instant::now();
    let mut v = vol();
    tunnel(&mut v);
    let d = PreviewOpts::default();
    let nan = f64::NAN;
    for (lod, px, pz, ox, oz) in [
        (0u8, 0, 0, -128.0, -128.0),
        (8, 0, 0, -128.0, -128.0),
        (14, 0, 0, -128.0, -128.0),
        (255, 0, 0, -128.0, -128.0),
        (9, i32::MAX, i32::MIN, -128.0, -128.0),
        (9, -1, -1, 1e7, -128.0),
        (9, 0, 0, nan, -128.0),
        (9, 0, 0, f64::INFINITY, f64::NEG_INFINITY),
        (13, 0, 0, -128.0, -128.0),
    ] {
        let _ = patch_preview(&v, lod, px, pz, ox, oz, &d);
    }
    for o in [
        PreviewOpts { budget: 0, ..d },
        PreviewOpts { budget: -1, ..d },
        PreviewOpts { budget: i64::MAX, ..d },
        PreviewOpts { tol: 0.0, ..d },
        PreviewOpts { tol: nan, ..d },
        PreviewOpts { tol: 1e-300, ..d },
        PreviewOpts { tol: 1e300, ..d },
        PreviewOpts { directions: -1, ..d },
        PreviewOpts { directions: 3, ..d },
        PreviewOpts { directions: 2, tan_from: nan, ..d },
        PreviewOpts { directions: 1, tan_from: 5.0, tan_to: -5.0, ..d },
        PreviewOpts { directions: 2, tan_from: 0.0, tan_to: 0.0, ..d },
        PreviewOpts { directions: 1, tan_from: 1e300, tan_to: f64::INFINITY, ..d },
    ] {
        let _ = patch_preview(&v, 9, 0, 0, -128.0, -128.0, &o);
    }
    let (snap, key) = (bricks_bytes(&v), v.ground_key);
    for (cols, rows, n, step, x0) in [
        (0usize, 0usize, 0usize, 1.0, 0.0),
        (usize::MAX, 2, 4, 1.0, 0.0),
        (1 << 40, 1 << 40, 4, 1.0, 0.0),
        (2, 2, 4, 0.0, 0.0),
        (2, 2, 4, -1.0, 0.0),
        (2, 2, 4, nan, 0.0),
        (2, 2, 4, 1.0, f64::INFINITY),
        (3, 2, 4, 1.0, 0.0),
    ] {
        assert!(v.set_ground_grid(vec![0.0; n], cols, rows, x0, 0.0, step, false, 1).is_err(), "{cols} x {rows} step {step}");
    }
    assert!(bricks_bytes(&v) == snap && v.ground_key == key, "a refused ground changed the volume");
    for (o, dir, max) in [
        ([0.0, 50.0, 0.0], [0.0, -1.0, 0.0], 1e12),
        ([0.0, 50.0, 0.0], [0.0, -1.0, 0.0], f64::INFINITY),
        ([0.0, 50.0, 0.0], [0.0, -1.0, 0.0], nan),
        ([nan, 50.0, 0.0], [0.0, -1.0, 0.0], 100.0),
        ([0.0, 50.0, 0.0], [0.0, 0.0, 0.0], 1e5),
        ([0.0, 50.0, 0.0], [nan, nan, nan], 1e5),
        ([1e300, 50.0, 0.0], [1.0, 0.0, 0.0], 1e5),
    ] {
        let _ = jc3_sculpt3d::capi::raycast(&v, o, jc3_sculpt3d::norm(dir), max);
    }
    for n in [0usize, 1, 100_000, usize::MAX] {
        v.set_threads(n);
    }
    let _ = patch_preview(&v, 9, 0, 0, -128.0, -128.0, &d).unwrap();
    let s = t0.elapsed().as_secs_f64();
    eprintln!("preview / ground / raycast / threads values in {s:.2} s");
    assert!(s < 30.0, "a value took too long: {s:.1} s");
}

/// The op log reads back the exact doubles it printed: write -> read -> write is byte-identical and the replay's snapshot equals
/// the live one, bit for bit (optimize regions included), for long-mantissa numbers in every tool.
#[test]
fn op_log_floats_round_trip() {
    use Tool::*;
    let mut seed = 0x9e37_79b9_7f4a_7c15u64;
    let mut rnd = || {
        seed ^= seed << 13;
        seed ^= seed >> 7;
        seed ^= seed << 17;
        (seed >> 11) as f64 / (1u64 << 53) as f64
    };
    let mut live = vol();
    let mut log = String::new();
    for tool in [Add, Dig, Inflate, Deflate, Smooth, Flatten, Pinch, Crease, Grab, Noise, Fill, Carve, Tunnel, Optimize] {
        let b = Brush { tool, radius: 3.0 + rnd(), strength: 0.1 + 0.2 + rnd() * 0.3, hardness: rnd(), param: rnd() * 2.0, seed: 7, plane: [0.0; 4], ..Default::default() };
        live.begin_stroke(b);
        for _ in 0..3 {
            let p = [40.0 + rnd() * 50.0 + 1e-9 * rnd(), 10.0 + rnd() * 20.0, 40.0 + rnd() * 50.0 + 1.742217e-9];
            live.dab(Dab { p, n: [rnd() - 0.5, 1.0, rnd() - 0.5], d: [rnd(), rnd() * 0.1, rnd()] }).unwrap();
        }
        let (b, dabs) = live.end_stroke().unwrap();
        let line = io::stroke_json(live.vs, &b, &dabs);
        let (_, b2, d2) = io::parse_stroke(&line).unwrap();
        assert_eq!(io::stroke_json(live.vs, &b2, &d2), line, "{tool:?}: write -> read -> write");
        assert!(b2 == b && d2 == dabs, "{tool:?}: values changed on read");
        log.push_str(&line);
        log.push('\n');
    }
    let mut again = vol();
    assert_eq!(io::replay(&mut again, &log).unwrap(), 14);
    let h = io::log_hash(&log);
    assert!(io::snapshot(&live, h) == io::snapshot(&again, h), "replay differs from the live volume");
}

/// A log cut off mid-line (crash, power cut) replays without its torn tail; a bad line anywhere else is an error.
#[test]
fn replay_ignores_a_torn_last_line() {
    let mut v = vol();
    tunnel(&mut v);
    let (b, dabs) = {
        let mut w = vol();
        w.begin_stroke(Brush { tool: Tool::Add, radius: 5.0, strength: 0.5, ..Default::default() });
        w.dab(Dab { p: [64.0, 30.0, 64.0], n: [0.0, 1.0, 0.0], d: [0.0; 3] }).unwrap();
        w.end_stroke().unwrap()
    };
    let line = io::stroke_json(0.5, &b, &dabs);
    let full = format!("{line}\n{line}\n");
    let torn = format!("{line}\n{}", &line[..line.len() / 2]);
    let mut a = vol();
    assert_eq!(io::replay(&mut a, &full).unwrap(), 2);
    let mut c = vol();
    assert_eq!(io::replay(&mut c, &torn).unwrap(), 1, "torn tail ignored");
    let mut d = vol();
    assert!(io::replay(&mut d, &format!("{}\n{line}\n", &line[..line.len() / 2])).is_err(), "a bad line before the end is an error");
}

/// The volume as the patch kernels' Solid answers from its bricks only: after strokes and an undo it answers like a fresh replay of
/// the remaining log; `top` is the column's own top, `dist` the ground where no column stands.
#[test]
fn solid_answers_from_the_bricks_only() {
    use jc3_core::solid::{Ground as SGround, Solid};
    struct Flat;
    impl SGround for Flat {
        fn ground(&self, _x: f64, _z: f64) -> f64 {
            -7.0
        }
    }
    let mut a = vol();
    tunnel(&mut a);
    let log = {
        // the same stroke as tunnel(), as its op-log line
        let b =Brush { tool: Tool::Tunnel, shape: Shape::Capsule, radius: 4.0, strength: 1.0, hardness: 0.6, param: 0.6, ..Default::default() };
        let dabs: Vec<Dab> = (0..=8).map(|i| Dab { p: [10.0 + i as f64 * 13.5, 12.0, 64.0], n: [0.0, 1.0, 0.0], d: [0.0; 3] }).collect();
        io::stroke_json(0.5, &b, &dabs)
    };
    let before = (a.bounds(), a.top(64.0, 64.0));
    a.begin_stroke(Brush { tool: Tool::Fill, radius: 6.0, strength: 1.0, ..Default::default() });
    a.dab(Dab { p: [150.0, 40.0, 150.0], ..Default::default() }).unwrap();
    a.end_stroke();
    assert!(a.bounds() != before.0, "a new stroke grows the bounds");
    assert!(a.changed(148.0, 148.0, 152.0, 152.0));
    assert!(a.undo());
    let mut fresh = vol();
    io::replay(&mut fresh, &log).unwrap();
    assert_eq!(a.bounds(), fresh.bounds(), "bounds after the undo = a fresh replay");
    assert_eq!(a.bounds(), before.0);
    assert!(!a.changed(148.0, 148.0, 152.0, 152.0));
    let b = a.bounds().unwrap();
    for (x, z) in [(64.0, 64.0), (10.0, 64.0), (64.0, 61.0), (200.0, 200.0), (-50.0, 0.0)] {
        assert_eq!(a.changed(x, z, x, z), fresh.changed(x, z, x, z), "changed at {x}, {z}");
        assert_eq!(a.top(x, z), fresh.top(x, z), "top at {x}, {z}");
        if let Some(t) = a.top(x, z) {
            assert!(t <= b[4] && t > 12.0, "top {t} within the bounds, over the bore");
        }
        for y in [0.0, 12.0, 20.0, 40.0] {
            assert_eq!(a.dist([x, y, z], &Flat).to_bits(), fresh.dist([x, y, z], &Flat).to_bits());
        }
    }
    // no column near: the caller's ground, exactly
    assert!(a.top(200.0, 200.0).is_none() && !a.changed(200.0, 200.0, 200.0, 200.0));
    assert_eq!(a.dist([200.0, 3.0, 200.0], &Flat), 10.0);
    // inside the bore: air, from the volume
    assert!(a.dist([64.0, 12.0, 64.0], &Flat) > 2.0);
}

/// The live preview is the build's mesher over the volume: the tunnel through the test hill gives sculpted quads (the bore's crown faces
/// down), the same bits after an undo + redo as live, and its time per patch. (Closed up to the adaptive mesh's T-junctions:
/// `patch_mesh` itself refuses a sculpted mesh with open edges, welded by position.)
#[test]
fn preview_is_the_build_mesher() {
    use jc3_sculpt3d::preview::{patch_preview, PreviewOpts};
    let mut v = vol();
    let o = PreviewOpts::default();
    let t0 = Instant::now();
    let plain = patch_preview(&v, 9, 0, 0, -128.0, -128.0, &o).unwrap();
    let t_plain = t0.elapsed().as_secs_f64() * 1e3;
    assert!(plain.solid.iter().all(|&s| s == 0) && !plain.quads.is_empty());
    tunnel(&mut v);
    let t1 = Instant::now();
    let m = patch_preview(&v, 9, 0, 0, -128.0, -128.0, &o).unwrap();
    let t_sculpt = t1.elapsed().as_secs_f64() * 1e3;
    let ns = m.solid.iter().filter(|&&s| s == 1).count();
    eprintln!("preview: plain {} quads in {t_plain:.1} ms; tunnel {} quads ({ns} sculpted) in {t_sculpt:.1} ms", plain.quads.len(), m.quads.len());
    assert!(ns > 50, "sculpted quads: {ns}");
    let down = m
        .quads
        .iter()
        .zip(&m.solid)
        .filter(|(q, &s)| {
            let p = q.map(|i| m.pos[i as usize]);
            let (a, b) = ([p[2][0] - p[0][0], p[2][1] - p[0][1], p[2][2] - p[0][2]], [p[3][0] - p[0][0], p[3][1] - p[0][1], p[3][2] - p[0][2]]);
            // the y of (01 - 00) x (11 - 00)
            s == 1 && a[2] * b[0] - a[0] * b[2] < -0.5
        })
        .count();
    assert!(down > 10, "down-facing sculpted quads: {down}");
    // where the time goes
    {
        use jc3_mesher::{heightfield_mesh, sculpt::sculpt_mesh, Diagonal, Directions, MeshParams, Patch};
        let mut flat = [0f32; 4];
        let h = jc3_sculpt3d::preview::ground_sampler(&v, &mut flat).unwrap();
        let p = MeshParams::new(2048, 4.0, Diagonal::Best, Directions::Vertical, 20f64.to_radians().tan(), 35f64.to_radians().tan());
        let t = Instant::now();
        let mut cm = heightfield_mesh(&h, &Patch::new(9, 0, 0, -128.0, -128.0), &p).unwrap().mesh;
        let t_hf = t.elapsed().as_secs_f64() * 1e3;
        let t = Instant::now();
        let st = sculpt_mesh(&mut cm, &h, &v).unwrap();
        let t_sc = t.elapsed().as_secs_f64() * 1e3;
        eprintln!("  heightfield_mesh {t_hf:.1} ms, sculpt_mesh {t_sc:.1} ms ({st:?})");
    }
    // the volume's answers come from its bricks: undo + redo gives the same mesh
    assert!(v.undo() && v.redo());
    let again = patch_preview(&v, 9, 0, 0, -128.0, -128.0, &o).unwrap();
    assert!(again.quads == m.quads && again.pos.iter().zip(&m.pos).all(|(a, b)| a.map(f64::to_bits) == b.map(f64::to_bits)));
}

#[test]
#[ignore]
fn diag_preview_profile() {
    use jc3_core::solid::{Ground as SGround, Solid};
    use std::sync::atomic::{AtomicU64, Ordering::Relaxed};
    struct Count<'a>(&'a Volume, AtomicU64, AtomicU64, AtomicU64, AtomicU64);
    impl Solid for Count<'_> {
        fn dist(&self, p: [f64; 3], g: &dyn SGround) -> f64 {
            let t = Instant::now();
            let r = self.0.dist(p, g);
            self.1.fetch_add(1, Relaxed);
            self.4.fetch_add(t.elapsed().as_nanos() as u64, Relaxed);
            r
        }
        fn changed(&self, a: f64, b: f64, c: f64, d: f64) -> bool {
            self.2.fetch_add(1, Relaxed);
            self.0.changed(a, b, c, d)
        }
        fn bounds(&self) -> Option<[f64; 6]> {
            self.3.fetch_add(1, Relaxed);
            self.0.bounds()
        }
        fn top(&self, x: f64, z: f64) -> Option<f64> {
            self.0.top(x, z)
        }
    }
    use jc3_mesher::{heightfield_mesh, sculpt::sculpt_mesh, Diagonal, Directions, MeshParams, Patch};
    let mut v = vol();
    tunnel(&mut v);
    let c = Count(&v, AtomicU64::new(0), AtomicU64::new(0), AtomicU64::new(0), AtomicU64::new(0));
    let mut flat = [0f32; 4];
    let mut h = jc3_sculpt3d::preview::ground_sampler(&v, &mut flat).unwrap();
    h.solid = Some(&c);
    let p = MeshParams::new(2048, 4.0, Diagonal::Best, Directions::Vertical, 20f64.to_radians().tan(), 35f64.to_radians().tan());
    let t = Instant::now();
    let mut cm = heightfield_mesh(&h, &Patch::new(9, 0, 0, -128.0, -128.0), &p).unwrap().mesh;
    eprintln!("hf {:.1} ms: dist {} ({:.1} ms) changed {} bounds {}", t.elapsed().as_secs_f64() * 1e3, c.1.load(Relaxed), c.4.load(Relaxed) as f64 / 1e6, c.2.load(Relaxed), c.3.load(Relaxed));
    let t = Instant::now();
    sculpt_mesh(&mut cm, &h, &c).unwrap();
    eprintln!("total {:.1} ms: dist {} ({:.1} ms) changed {} bounds {}", t.elapsed().as_secs_f64() * 1e3, c.1.load(Relaxed), c.4.load(Relaxed) as f64 / 1e6, c.2.load(Relaxed), c.3.load(Relaxed));
}

/// `Volume::field` (allocation-free) equals the general path (`gather` of the 2 x 2 x 2 block + trilinear) bit for bit, on and off
/// bricks, across brick borders, on a grid ground and a flat one.
#[test]
fn field_fast_path_equals_gather() {
    let mut v = vol();
    tunnel(&mut v);
    let mut seed = 0x2545_f491_4f6c_dd1du64;
    let mut rnd = || {
        seed ^= seed << 13;
        seed ^= seed >> 7;
        seed ^= seed << 17;
        (seed >> 11) as f64 / (1u64 << 53) as f64
    };
    let slow = |v: &Volume, p: [f64; 3]| {
        let l = [p[0] / v.vs, p[1] / v.vs, p[2] / v.vs];
        v.gather(l[0].floor() as i32, l[1].floor() as i32, l[2].floor() as i32, 2, 2, 2, 1).trilinear(l) * (v.vs / jc3_sculpt3d::Q)
    };
    for n in 0..200_000 {
        let p = if n % 4 == 0 {
            // on brick borders (4 m) and lattice points
            [(rnd() * 40.0).round() * 4.0 - 20.0, (rnd() * 12.0).round() * 4.0 - 8.0, (rnd() * 40.0).round() * 4.0 - 20.0]
        } else {
            [rnd() * 200.0 - 40.0, rnd() * 50.0 - 10.0, rnd() * 200.0 - 40.0]
        };
        assert_eq!(v.field(p).to_bits(), slow(&v, p).to_bits(), "at {p:?}");
    }
    let mut f = Volume::new(0.5, Ground::Flat(3.0)).unwrap();
    f.begin_stroke(Brush { tool: Tool::Fill, radius: 5.0, strength: 1.0, ..Default::default() });
    f.dab(Dab { p: [0.0, 3.0, 0.0], ..Default::default() }).unwrap();
    f.end_stroke();
    for _ in 0..20_000 {
        let p = [rnd() * 30.0 - 15.0, rnd() * 20.0 - 5.0, rnd() * 30.0 - 15.0];
        assert_eq!(f.field(p).to_bits(), slow(&f, p).to_bits(), "flat at {p:?}");
    }
}

/// Two patches meet with the same rim where a bore crosses their border (S3D-ENG: on the test island the bore's floor and ceiling at
/// the border were in one patch's rim only = holes in the swap).
#[test]
fn preview_rims_match_across_a_bored_border() {
    use jc3_sculpt3d::preview::{patch_preview, PreviewOpts};
    let mut v = Volume::new(0.5, Ground::Flat(20.0)).unwrap();
    // a bore along z through the border z = 384 under 20 m of ground, at x 64 (inside both patches' x range)
    v.begin_stroke(Brush { tool: Tool::Tunnel, shape: Shape::Capsule, radius: 3.5, strength: 1.0, param: 0.6, ..Default::default() });
    let mut z = 470.0;
    while z > 300.0 {
        v.dab(Dab { p: [64.0, 8.0, z], n: [0.0, 0.0, -1.0], d: [0.0; 3] }).unwrap();
        z -= 3.5 / 4.0;
    }
    v.end_stroke();
    let o = PreviewOpts::default();
    let rim = |oz: f64| {
        let m = patch_preview(&v, 9, 0, 0, -128.0, oz, &o).unwrap();
        let mut s: Vec<[u64; 2]> = m.pos.iter().filter(|p| p[2] == 384.0).map(|p| [p[0].to_bits(), p[1].to_bits()]).collect();
        s.sort();
        s.dedup();
        (s, m.solid.iter().filter(|&&x| x == 1).count())
    };
    let ((a, na), (b, nb)) = (rim(-128.0), rim(384.0));
    let only = |x: &Vec<[u64; 2]>, y: &Vec<[u64; 2]>| x.iter().filter(|p| !y.contains(p)).map(|p| [f64::from_bits(p[0]), f64::from_bits(p[1])]).collect::<Vec<_>>();
    eprintln!("rim z = 384: {} / {} vertices ({na} / {nb} sculpted quads); only south {:?}; only north {:?}", a.len(), b.len(), only(&a, &b), only(&b, &a));
    assert!(na > 0 && nb > 0, "the bore is in both patches");
    assert!(a == b, "rims differ across the border");
}

/// No sculpt quad comes out shorter than the writer's texels allow (1.33 m a step: the patch would be refused), and the patches still meet: strokes of
/// `build/s3d/tools2/fuzz_strokes.py` where a quad in the border plane has a corner at the patch's corner (cases 1 and 2), and where the repair of one such quad slides a corner of
/// the quad beside it back (case 3).
#[test]
fn quads_in_the_border_plane_keep_their_texels() {
    use jc3_sculpt3d::preview::{patch_preview, PreviewOpts};
    let hilly = |x: f64, z: f64| 1114.0 + 30.0 * (x / 97.0).sin() * (z / 113.0).cos() + 9.0 * (x / 31.0 + z / 47.0).sin() + 2.5 * (z / 13.0).cos() * (x / 17.0).sin();
    let cliff = |x: f64, z: f64| {
        let e = z + 4.0 * (x / 19.0).sin() + 25.0 * (x / 140.0).sin();
        let k = (e / 256.0).round();
        1114.0 + 30.0 * (std::f64::consts::TAU * e / 256.0).sin() + 13.0 * ((e - 256.0 * k) / 2.0).tanh() - 26.0 * (e / 256.0 - k) + 1.5 * (x / 12.0).sin() * (z / 10.0).cos()
    };
    let up = [0.0, 1.0, 0.0];
    type Case<'a> = (&'a dyn Fn(f64, f64) -> f64, Brush, Vec<[f64; 3]>);
    let ball = |tool, radius, param| Brush { tool, shape: Shape::Capsule, falloff: Falloff::Smooth, hardness: 0.0, radius, strength: 1.0, param, flags: 8, ..Default::default() };
    let cases: [Case; 3] = [
        (&cliff, ball(Tool::Extrude, 6.0, 4.5), vec![[-9208.6, 1098.5, 7171.6]]),
        (&hilly, ball(Tool::Carve, 2.0, 0.0), vec![[-9213.0, 1075.0, 5630.0], [-9216.0, 1084.0, 5631.0]]),
        (&hilly, ball(Tool::Extrude, 6.0, 4.5), vec![[-10151.68, 1101.29, 6648.99], [-10150.3, 1103.86, 6647.68], [-10142.0, 1126.2, 6650.56]]),
    ];
    for (n, (f, brush, path)) in cases.into_iter().enumerate() {
        let (cols, x0, z0) = (301usize, 2.0 * (path[0][0] / 2.0).round() - 300.0, 2.0 * (path[0][2] / 2.0).round() - 300.0);
        let data = (0..cols * cols).map(|i| f(x0 + (i % cols) as f64 * 2.0, z0 + (cols - 1 - i / cols) as f64 * 2.0) as f32).collect();
        let mut v = Volume::new(0.5, Ground::Grid(Grid { data, cols, rows: cols, x0, z0, step: 2.0, north_up: true })).unwrap();
        v.begin_stroke(brush);
        for p in &path {
            v.dab(Dab { p: *p, n: up, d: [0.0; 3] }).unwrap();
        }
        v.end_stroke();
        let at = |c: f64| ((c + 16384.0) / 512.0).floor() as i32;
        let (px, pz) = (at(path[0][0]), at(path[0][2]));
        // (every patch round it that has the stroke's rock)
        let mut rims: std::collections::BTreeMap<(i32, i32), Vec<[i64; 3]>> = Default::default();
        let (mut seen, mut least) = (0, f64::MAX);
        for (px, pz) in (-1..2).flat_map(|i| (-1..2).map(move |j| (px + i, pz + j))) {
            let (ox, oz) = (px as f64 * 512.0 - 16384.0, pz as f64 * 512.0 - 16384.0);
            let m = patch_preview(&v, 9, px, pz, ox, oz, &PreviewOpts::default()).unwrap();
            let sculpted = m.solid.iter().filter(|&&x| x == 1).count();
            if sculpted == 0 {
                continue;
            }
            seen += 1;
            for ((q, &s), &t) in m.quads.iter().zip(&m.solid).zip(&m.tiles) {
                if s == 1 {
                    least = least.min(jc3_surface::texel_spacing(&q.map(|i| m.pos[i as usize]), t as usize - 1, true));
                }
            }
            let mut rim: Vec<[i64; 3]> = m.quads.iter().zip(&m.solid).filter(|(_, &s)| s == 1).flat_map(|(q, _)| q.map(|i| m.pos[i as usize].map(|c| (c * 1000.0).round() as i64))).collect();
            rim.sort();
            rim.dedup();
            rims.insert((px, pz), rim);
        }
        assert!(seen >= 2, "case {n}: the stroke crosses a border");
        // two neighbours have the same vertices on the line between them
        let mut shared = 0;
        for (&(px, pz), a) in &rims {
            for (to, c, line) in [((px + 1, pz), 0, (px + 1) * 512 - 16384), ((px, pz + 1), 2, (pz + 1) * 512 - 16384)] {
                let on = |r: &[[i64; 3]]| {
                    let mut o: Vec<[i64; 3]> = r.iter().filter(|p| p[c] == line as i64 * 1000).copied().collect();
                    o.sort_by_key(|p| [p[0], p[2], p[1]]);
                    // (stacked cells that put their vertices on one point: the later ones stand a height step of 6.6 cm up)
                    o.dedup_by(|b, a| a[0] == b[0] && a[2] == b[2] && b[1] - a[1] < 300);
                    o
                };
                if let Some(b) = rims.get(&to) {
                    assert_eq!(on(a), on(b), "case {n}: the border of {:?} and {to:?}", (px, pz));
                    shared += on(a).len();
                }
            }
        }
        eprintln!("case {n}: {seen} patches, least texel step {least:.3} m, {shared} shared border vertices");
        assert!(shared > 0 && least >= jc3_surface::MIN_TEXEL_SPACING - 1e-6, "case {n}: a texel step of {least:.3} m");
    }
}

/// S3D-ENG's live == baked texel ABI: `s3d_preview_read_dirs` gives the mesher's directions and tiles, and `s3d_solve_texels` (chunks of 1024 on the
/// volume's pool) gives the same bits as `jc3_core::solid::solve` over the preview's sampler, across chunk borders; bad input is refused.
#[test]
fn solve_texels_abi_equals_the_writers_solve() {
    use jc3_sculpt3d::capi::{s3d_patch_preview, s3d_preview_free, s3d_preview_read_dirs, s3d_solve_texels};
    use jc3_sculpt3d::preview::{ground_sampler, patch_preview, PreviewOpts};
    let mut v = vol();
    tunnel(&mut v);
    let m = patch_preview(&v, 9, 0, 0, -128.0, -128.0, &PreviewOpts::default()).unwrap();
    assert!(m.dirs.len() == m.pos.len() && m.tiles.len() == m.quads.len() && m.tiles.iter().all(|t| [3, 5, 9, 17].contains(t)));
    // texels: points around the tunnel's crown, directions from the vertices' own (2,500 > 2 chunks)
    let (mut b, mut d) = (Vec::new(), Vec::new());
    for (i, p) in m.pos.iter().enumerate().take(2500) {
        let dv = m.dirs[i].map(|c| c as f64 / 127.0);
        b.push([p[0] + 0.3, p[1] + 0.7, p[2] - 0.2]);
        d.push(dv);
    }
    let n = b.len();
    let (mut od, mut on, mut or) = (vec![0.0f64; n], vec![0.0f64; 3 * n], vec![0.0f64; n]);
    let mut pv = std::ptr::null_mut();
    unsafe {
        assert_eq!(s3d_patch_preview(&mut v, 9, 0, 0, -128.0, -128.0, std::ptr::null(), &mut pv), 0);
        let mut df = vec![0f32; 3 * m.pos.len()];
        let mut tl = vec![0u8; m.quads.len()];
        assert_eq!(s3d_preview_read_dirs(pv, df.as_mut_ptr(), tl.as_mut_ptr()), 0);
        assert!(tl == m.tiles && df.chunks(3).zip(&m.dirs).all(|(f, s)| (0..3).all(|a| f[a] == (s[a] as f64 / 127.0) as f32)));
        s3d_preview_free(pv);
        assert_eq!(s3d_solve_texels(&mut v, n as u64, 0, std::ptr::null(), b.as_ptr() as *const f64, d.as_ptr() as *const f64, od.as_mut_ptr(), on.as_mut_ptr(), or.as_mut_ptr()), 0);
        assert_eq!(s3d_solve_texels(&mut v, 1 << 40, 0, std::ptr::null(), b.as_ptr() as *const f64, d.as_ptr() as *const f64, od.as_mut_ptr(), on.as_mut_ptr(), or.as_mut_ptr()), 3);
        assert_eq!(s3d_solve_texels(&mut v, 4, 0, std::ptr::null(), std::ptr::null(), d.as_ptr() as *const f64, od.as_mut_ptr(), on.as_mut_ptr(), or.as_mut_ptr()), 3);
    }
    let mut flat = [0f32; 4];
    let h = ground_sampler(&v, &mut flat).unwrap();
    let (rd, rn, rr) = jc3_core::solid::solve(&v, &h, &b, &d);
    assert!(rd.iter().zip(&od).all(|(a, b)| a.to_bits() == b.to_bits()) && rr.iter().zip(&or).all(|(a, b)| a.to_bits() == b.to_bits()));
    assert!(rn.iter().flatten().zip(&on).all(|(a, b)| a.to_bits() == b.to_bits()));
}

/// S3D-G's role-play test 8 (baked fins at the tunnel mouth by an overhang, live clean): its six strokes over the s3d_test ground, patch 9_12_45 by the one
/// mesher, then every sculpt quad's texels solved as the writer does (`mesh_loop`: `base_dirs` + `jc3_core::solid::solve`). Lists the texels that jump far or land
/// on a surface facing away from their direction, with and without the optimize stroke (line 6). `cargo test --release -- --ignored diag_t8 --nocapture`.
#[test]
#[ignore]
fn diag_t8_texels() {
    use jc3_surface::{base_dirs, vert_dir, vert_pos, Tile};
    let ws = std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("../../../..");
    let log = std::fs::read_to_string(ws.join("build/s3d/g/rp/proj.jc3proj/layers/island/sculpt3d/strokes.jsonl")).unwrap();
    let lines: Vec<&str> = log.lines().filter(|l| !l.trim().is_empty()).collect();
    for upto in [5, 6] {
        let mut v = Volume::new(0.5, Ground::Flat(0.0)).unwrap();
        let o = jc3_sculpt3d::preview::load_preview(&mut v, &ws.join("build/s3d/g/preview/preview.json")).unwrap();
        let text: String = lines[..upto].iter().map(|l| format!("{l}\n")).collect();
        io::replay(&mut v, &text).unwrap();
        let (px, pz) = (12, 45);
        let (ox, oz) = (-16384.0 + px as f64 * 512.0, -16384.0 + pz as f64 * 512.0);
        let mut flat = [0f32; 4];
        let h = jc3_sculpt3d::preview::ground_sampler(&v, &mut flat).unwrap();
        let p = jc3_mesher::MeshParams::new(o.budget, o.tol, jc3_mesher::Diagonal::Best, jc3_mesher::Directions::Vertical, o.tan_from, o.tan_to);
        let cm = jc3_mesher::patch_mesh(&h, &jc3_mesher::Patch::new(9, px, pz, ox, oz), &p).unwrap();
        let (mut n, mut far, mut back, mut miss) = (0, Vec::new(), 0, 0);
        let (mut bb, mut dd) = (Vec::new(), Vec::new());
        for (k, q) in cm.quads.iter().enumerate() {
            if !cm.solid.get(k).copied().unwrap_or(false) {
                continue;
            }
            let tile = Tile::new(q.tile as usize);
            let cs: [[f64; 3]; 4] = std::array::from_fn(|c| vert_pos(&cm.verts[q.v[c] as usize], 9));
            let dirs: [[f64; 3]; 4] = std::array::from_fn(|c| vert_dir(&cm.verts[q.v[c] as usize]));
            base_dirs(&tile, &cs, &dirs, &mut bb, &mut dd);
            let wb: Vec<[f64; 3]> = bb.iter().map(|b| [b[0] + ox, b[1], b[2] + oz]).collect();
            let (ds, ns, rs) = if std::env::var_os("T8_ORIENTED").is_some() { solve_oriented(&v, &h, &wb, &dd) } else { jc3_core::solid::solve(&v, &h, &wb, &dd) };
            for i in 0..ds.len() {
                n += 1;
                let l = (dd[i][0] * dd[i][0] + dd[i][1] * dd[i][1] + dd[i][2] * dd[i][2]).sqrt().max(1e-9);
                let facing = (ns[i][0] * dd[i][0] + ns[i][1] * dd[i][1] + ns[i][2] * dd[i][2]) / l;
                if rs[i] > 0.05 {
                    miss += 1;
                }
                if facing < 0.0 {
                    back += 1;
                }
                if ds[i].abs() * l > 3.0 || facing < 0.0 {
                    far.push((wb[i][0], wb[i][2], ds[i] * l, facing, cm.quads[k].tile));
                }
            }
        }
        eprintln!("strokes 1..{upto}: 9_{px}_{pz} {} quads ({} sculpted); {n} sculpt texels: {} jump > 3 m or face away ({back} face away), {miss} misses",
            cm.quads.len(), cm.solid.iter().filter(|&&s| s).count(), far.len());
        far.sort_by(|a, b| a.0.partial_cmp(&b.0).unwrap());
        for f in far.iter().step_by((far.len() / 25).max(1)) {
            eprintln!("   texel at ({:.1}, {:.1}): moved {:.2} m, facing {:.2}, tile {}", f.0, f.1, f.2, f.3, f.4);
        }
    }
}

/// `diag_t8_texels` with `T8_ORIENTED=1`: `jc3_core::solid::solve` with one rule more, the proposal to S3D-B: a crossing counts only when it has rock on the near
/// side and air on the far side along the (outward) direction; a crossing the other way (an overhang's underside over a floor, the back of thin rock) is walked
/// past. Diagnostic copy only; the writer's `solve` is S3D-B's.
fn solve_oriented(s: &dyn jc3_core::solid::Solid, g: &dyn jc3_core::solid::Ground, b: &[[f64; 3]], dv: &[[f64; 3]]) -> (Vec<f64>, Vec<[f64; 3]>, Vec<f64>) {
    use jc3_core::solid::{normal, REACH};
    let n = b.len();
    let (mut ds, mut ns, mut rs) = (vec![0.0f64; n], vec![[0.0f64, 1.0, 0.0]; n], vec![0.0f64; n]);
    for i in 0..n {
        let (p, v) = (b[i], dv[i]);
        let at = |d: f64| [p[0] + v[0] * d, p[1] + v[1] * d, p[2] + v[2] * d];
        let f0 = s.dist(p, g);
        let mut found: Option<(f64, f64, f64, f64)> = None;
        let (mut up, mut fup, mut dn, mut fdn) = (0.0f64, f0, 0.0f64, f0);
        let mut k = 0.0;
        let reach = std::env::var("T8_REACH").ok().and_then(|r| r.parse::<f64>().ok()).unwrap_or(REACH);
        while k < reach && found.is_none() && f0 != 0.0 {
            k += 0.25;
            let fu = s.dist(at(k), g);
            // going out along +v: rock at the near end, air at the far end
            if fup <= 0.0 && fu > 0.0 {
                found = Some((up, k, fup, fu));
                break;
            }
            up = k;
            fup = fu;
            let fd = s.dist(at(-k), g);
            // going back along -v: air at the near end (larger d), rock at the far end
            if fdn > 0.0 && fd <= 0.0 {
                found = Some((-k, dn, fd, fdn));
                break;
            }
            dn = -k;
            fdn = fd;
        }
        if f0 == 0.0 {
            found = Some((0.0, 0.0, 0.0, 0.0));
        }
        match found {
            None => {
                rs[i] = jc3_core::solid::nearest(s, g, p, 4.0, (false, false)).map_or(REACH, |(t, _)| t);
                ns[i] = normal(s, g, p, 0.25);
            }
            Some((mut dr, mut da, mut fr, mut fa)) => {
                for it in 0..60 {
                    if (da - dr).abs() < 0.001 {
                        break;
                    }
                    let t = if it % 3 == 2 || fa == fr { 0.5 } else { (-fr / (fa - fr)).clamp(0.05, 0.95) };
                    let dm = dr + (da - dr) * t;
                    let fm = s.dist(at(dm), g);
                    if fm <= 0.0 {
                        dr = dm;
                        fr = fm;
                    } else {
                        da = dm;
                        fa = fm;
                    }
                }
                let t = if fa == fr { 0.5 } else { (-fr / (fa - fr)).clamp(0.0, 1.0) };
                let d = dr + (da - dr) * t;
                ds[i] = d;
                rs[i] = (da - dr).abs() * (v[0] * v[0] + v[1] * v[1] + v[2] * v[2]).sqrt();
                ns[i] = normal(s, g, at(d), 0.25);
            }
        }
    }
    (ds, ns, rs)
}

/// Which sculpt texels of zoo-sculpt3d's 9_11_43 the writer would refuse (residual over `solid::APPROX`), and whether their quad touches a border vertex
/// off its plane (border ownership). `cargo test --release -- --ignored diag_zoo_texels --nocapture`.
#[test]
#[ignore]
fn diag_zoo_texels() {
    use jc3_surface::{base_dirs, vert_dir, vert_pos, Tile};
    let ws = std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("../../../..");
    let mut v = Volume::new(0.5, Ground::Flat(0.0)).unwrap();
    let o = jc3_sculpt3d::preview::load_preview(&mut v, &ws.join("build/s3d/b/preview/preview.json")).unwrap();
    io::replay(&mut v, &std::fs::read_to_string(ws.join("build/opt/oracle/zoo-sculpt3d/in/sculpt3d.jsonl")).unwrap()).unwrap();
    let (px, pz) = (11, 43);
    let (ox, oz) = (-16384.0 + px as f64 * 512.0, -16384.0 + pz as f64 * 512.0);
    let mut flat = [0f32; 4];
    let h = jc3_sculpt3d::preview::ground_sampler(&v, &mut flat).unwrap();
    let p = jc3_mesher::MeshParams::new(o.budget, o.tol, jc3_mesher::Diagonal::Best, jc3_mesher::Directions::Vertical, o.tan_from, o.tan_to);
    let cm = jc3_mesher::patch_mesh(&h, &jc3_mesher::Patch::new(9, px, pz, ox, oz), &p).unwrap();
    let (mut bad, mut bad_off, mut quads_bad) = (0, 0, std::collections::BTreeSet::new());
    let (mut over6, mut over6_off) = (0usize, 0usize);
    let (mut bb, mut dd) = (Vec::new(), Vec::new());
    for (k, q) in cm.quads.iter().enumerate() {
        if !cm.solid.get(k).copied().unwrap_or(false) {
            continue;
        }
        let tile = Tile::new(q.tile as usize);
        let cs: [[f64; 3]; 4] = std::array::from_fn(|c| vert_pos(&cm.verts[q.v[c] as usize], 9));
        let off = cs.iter().any(|c| ((c[2] - 512.0).abs() > 1e-6 && (c[2] - 512.0).abs() <= 2.0) || ((c[0] - 512.0).abs() > 1e-6 && (c[0] - 512.0).abs() <= 2.0));
        let dirs: [[f64; 3]; 4] = std::array::from_fn(|c| vert_dir(&cm.verts[q.v[c] as usize]));
        base_dirs(&tile, &cs, &dirs, &mut bb, &mut dd);
        let wb: Vec<[f64; 3]> = bb.iter().map(|b| [b[0] + ox, b[1], b[2] + oz]).collect();
        let (_ds, _ns, rs) = jc3_core::solid::solve(&v, &h, &wb, &dd);
        let nb = rs.iter().filter(|&&r| r > jc3_core::solid::APPROX).count();
        let n6 = rs.iter().filter(|&&r| r > 6.0).count();
        over6 += n6;
        if off {
            over6_off += n6;
        }
        if nb > 0 {
            bad += nb;
            quads_bad.insert(k);
            if off {
                bad_off += nb;
            }
            if quads_bad.len() <= 4 {
                eprintln!("  quad {k} (off-plane corner: {off}): corners {:?}", cs.map(|c| [c[0] + ox, c[1], c[2] + oz].map(|x| (x * 100.0).round() / 100.0)));
            }
        }
    }
    eprintln!("(over 6 m: {over6}, of them off-plane: {over6_off})");
    eprintln!("9_{px}_{pz}: {bad} texels over APPROX {} m in {} quads, {bad_off} of them on quads with an off-plane border corner", jc3_core::solid::APPROX, quads_bad.len());
}

/// The texels of zoo-sculpt3d's 9_11_43 / 9_11_44 around their shared border z = 6144 (S3D-G's "curtains" and folds, orchestrator 2026-11-16): each sculpt texel
/// where the writer puts it (base + d x direction, `solid::solve`), and its neighbour pairs in the tile stretched over 3 m (spacing ~1.4 m). Quads with a
/// corner in a border plane against the rest. `cargo test --release --test kernel diag_border_stretch -- --ignored --nocapture`.
#[test]
#[ignore]
fn diag_border_stretch() {
    use jc3_surface::{base_dirs, vert_dir, vert_pos, Tile};
    // (JC3_WS: the workspace, for a scratch copy of tools/native elsewhere)
    let ws = std::env::var_os("JC3_WS").map(std::path::PathBuf::from).unwrap_or_else(|| std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("../../../.."));
    let mut v = Volume::new(0.5, Ground::Flat(0.0)).unwrap();
    let o = jc3_sculpt3d::preview::load_preview(&mut v, &ws.join("build/s3d/b/preview/preview.json")).unwrap();
    io::replay(&mut v, &std::fs::read_to_string(ws.join("build/opt/oracle/zoo-sculpt3d/in/sculpt3d.jsonl")).unwrap()).unwrap();
    for (px, pz) in [(11, 43), (11, 44)] {
        let (ox, oz) = (-16384.0 + px as f64 * 512.0, -16384.0 + pz as f64 * 512.0);
        let mut flat = [0f32; 4];
        let h = jc3_sculpt3d::preview::ground_sampler(&v, &mut flat).unwrap();
        let p = jc3_mesher::MeshParams::new(o.budget, o.tol, jc3_mesher::Diagonal::Best, jc3_mesher::Directions::Vertical, o.tan_from, o.tan_to);
        let cm = jc3_mesher::patch_mesh(&h, &jc3_mesher::Patch::new(9, px, pz, ox, oz), &p).unwrap();
        let (mut bb, mut dd) = (Vec::new(), Vec::new());
        // [border, other]: quads, pairs, pairs over 3 m, worst pair (m), quads with a pair over 3 m
        let mut acc = [(0usize, 0usize, 0usize, 0.0f64, 0usize); 3];
        // [class]: pairs over 2 m whose length mostly runs along a texel's projection axis (the axis its normal is nearest: the texture is constant along it,
        // a streak), and pairs whose order flips from the base quad to the rock (a fold)
        let mut smear = [(0usize, 0usize); 3];
        let mut nquads = 0usize;
        let mut tall = [0usize; 3];
        // texels that find no surface and stay on their quad over 1 m off it (in the air: the curtain's sheet), per class
        let mut air = [(0usize, 0usize); 3];
        let mut worst: Vec<(f64, usize, [[f64; 3]; 4])> = Vec::new();
        for (k, q) in cm.quads.iter().enumerate() {
            if !cm.solid.get(k).copied().unwrap_or(false) {
                continue;
            }
            let tile = Tile::new(q.tile as usize);
            let cs: [[f64; 3]; 4] = std::array::from_fn(|c| vert_pos(&cm.verts[q.v[c] as usize], 9));
            // the bore crosses the z border at x -10605 .. -10380 (local 147 .. 372): only quads there
            if !cs.iter().any(|c| c[0] > 140.0 && c[0] < 380.0 && (c[2] < 20.0 || c[2] > 492.0)) {
                continue;
            }
            // (only the bore's own quads: its axis climbs 1520.5 -> 1551.9 m over x -10605 -> -10380, radius 7; not the hillside 70 m above)
            if cs.iter().any(|c| c[1] > 1520.5 + (c[0] + ox + 10605.0) * (31.4 / 225.0) + 9.0) {
                continue;
            }
            let border = cs.iter().any(|c| c[2].abs() < 1e-6 || (c[2] - 512.0).abs() < 1e-6);
            // the band: every corner within a border cell's half width of the plane (the quads S3D-G saw as the ledge, then the curtains)
            let band = cs.iter().all(|c| c[2].abs() <= 2.05 || (c[2] - 512.0).abs() <= 2.05);
            let dirs: [[f64; 3]; 4] = std::array::from_fn(|c| vert_dir(&cm.verts[q.v[c] as usize]));
            base_dirs(&tile, &cs, &dirs, &mut bb, &mut dd);
            let wb: Vec<[f64; 3]> = bb.iter().map(|b| [b[0] + ox, b[1], b[2] + oz]).collect();
            let (ds, ns, rs) = jc3_core::solid::solve(&v, &h, &wb, &dd);
            nquads += 1;
            let cls = if band { 2 } else if border { 0 } else { 1 };
            air[cls].0 += rs.len();
            air[cls].1 += rs.iter().filter(|&&r| r > 1.0).count();
            let fin: Vec<[f64; 3]> = (0..wb.len()).map(|i| [wb[i][0] + dd[i][0] * ds[i], wb[i][1] + dd[i][1] * ds[i], wb[i][2] + dd[i][2] * ds[i]]).collect();
            let pl = tile.pl;
            let a = &mut acc[if band { 2 } else if border { 0 } else { 1 }];
            a.0 += 1;
            let longest = (0..4).flat_map(|i| (0..4).map(move |j| (i, j))).map(|(i, j)| ((cs[i][0] - cs[j][0]).powi(2) + (cs[i][1] - cs[j][1]).powi(2) + (cs[i][2] - cs[j][2]).powi(2)).sqrt()).fold(0.0, f64::max);
            tall[if band { 2 } else if border { 0 } else { 1 }] += (longest > 8.0) as usize;
            let mut qmax = 0.0f64;
            for t in 0..pl {
                for s in 0..pl {
                    for (s2, t2) in [(s + 1, t), (s, t + 1)] {
                        if s2 >= pl || t2 >= pl {
                            continue;
                        }
                        let (i, j) = (t * pl + s, t2 * pl + s2);
                        let l = ((fin[i][0] - fin[j][0]).powi(2) + (fin[i][1] - fin[j][1]).powi(2) + (fin[i][2] - fin[j][2]).powi(2)).sqrt();
                        {
                            let cls = if band { 2 } else if border { 0 } else { 1 };
                            let seg = [fin[j][0] - fin[i][0], fin[j][1] - fin[i][1], fin[j][2] - fin[i][2]];
                            let ax = |n: &[f64; 3]| (0..3).max_by(|&a, &b| n[a].abs().total_cmp(&n[b].abs())).unwrap();
                            let proj = |a: usize| (l * l - seg[a] * seg[a]).max(0.0).sqrt();
                            if l > 2.0 && (proj(ax(&ns[i])) < 0.5 * l || proj(ax(&ns[j])) < 0.5 * l) {
                                smear[cls].0 += 1;
                            }
                            let bs = [wb[j][0] - wb[i][0], wb[j][1] - wb[i][1], wb[j][2] - wb[i][2]];
                            if seg[0] * bs[0] + seg[1] * bs[1] + seg[2] * bs[2] < 0.0 {
                                smear[cls].1 += 1;
                            }
                        }
                        a.1 += 1;
                        if l > 3.0 {
                            a.2 += 1;
                        }
                        qmax = qmax.max(l);
                    }
                }
            }
            a.3 = a.3.max(qmax);
            if qmax > 3.0 {
                a.4 += 1;
                if band {
                    worst.push((qmax, k, cs.map(|c| [c[0] + ox, c[1], c[2] + oz])));
                }
            }
        }
        eprintln!("9_{px}_{pz}: {} quads in the patch, {} measured", cm.quads.len(), nquads);
        for (name, a, tl, ai, sm) in [("band", acc[2], tall[2], air[2], smear[2]), ("border", acc[0], tall[0], air[0], smear[0]), ("other", acc[1], tall[1], air[1], smear[1])] {
            eprintln!("9_{px}_{pz} {name}: texels in the air (over 1 m) {} of {} ({:.2} %); {} quads ({tl} with an edge or diagonal over 8 m), {} pairs, {} over 3 m ({:.2} %), worst {:.2} m, {} quads with one; smear {} ({:.2} %), fold {} ({:.2} %)", ai.1, ai.0, 100.0 * ai.1 as f64 / ai.0.max(1) as f64, a.0, a.1, a.2, 100.0 * a.2 as f64 / a.1.max(1) as f64, a.3, a.4, sm.0, 100.0 * sm.0 as f64 / a.1.max(1) as f64, sm.1, 100.0 * sm.1 as f64 / a.1.max(1) as f64);
        }
        worst.sort_by(|a, b| b.0.total_cmp(&a.0));
        for (l, k, cs) in worst.iter().take(5) {
            eprintln!("   quad {k}: worst pair {l:.2} m, corners {:?}", cs.map(|c| c.map(|x| (x * 100.0).round() / 100.0)));
        }
    }
}

/// S3D-K2 review of S3D-B2's tile-by-length: on zoo-sculpt3d's 9_11_43 / 9_11_44 (the bore at z = 6144), every edge two sculpt quads share (in one patch,
/// or across the border plane) whose quads have different tiles, and how far the finer side's edge texels lie off the coarser side's (a crack: each
/// patch / quad draws its own edge), after the writer's edge rule (`jc3_surface::conform_sculpt_edges`; S3D_DIAG_RAW=1: without it). S3D_DIAG_AIM=3: the
/// tile by length at that step (default: `MeshParams::new`'s). `cargo test --release --test kernel diag_tile_seams -- --ignored --nocapture`.
#[test]
#[ignore]
fn diag_tile_seams() {
    use jc3_surface::{base_dirs, vert_dir, vert_pos, Tile};
    let ws = std::env::var_os("JC3_WS").map(std::path::PathBuf::from).unwrap_or_else(|| std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("../../../.."));
    let mut v = Volume::new(0.5, Ground::Flat(0.0)).unwrap();
    let o = jc3_sculpt3d::preview::load_preview(&mut v, &ws.join("build/s3d/b/preview/preview.json")).unwrap();
    io::replay(&mut v, &std::fs::read_to_string(ws.join("build/opt/oracle/zoo-sculpt3d/in/sculpt3d.jsonl")).unwrap()).unwrap();
    let aim = std::env::var("S3D_DIAG_AIM").ok().and_then(|a| a.parse::<f64>().ok());
    // per sculpt quad: patch, world corners, tile, edge texels per corner pair
    struct Q {
        pz: i32,
        cs: [[f64; 3]; 4],
        tile: usize,
        fin: Vec<[f64; 3]>,
        pl: usize,
    }
    let mut qs: Vec<Q> = Vec::new();
    let mut flat = [0f32; 4];
    let h = jc3_sculpt3d::preview::ground_sampler(&v, &mut flat).unwrap();
    for (px, pz) in [(11, 43), (11, 44)] {
        let (ox, oz) = (-16384.0 + px as f64 * 512.0, -16384.0 + pz as f64 * 512.0);
        let mut p = jc3_mesher::MeshParams::new(o.budget, o.tol, jc3_mesher::Diagonal::Best, jc3_mesher::Directions::Vertical, o.tan_from, o.tan_to);
        if std::env::var_os("S3D_DIAG_AIM").is_some() {
            p.step_aim = aim;
        }
        let cm = jc3_mesher::patch_mesh(&h, &jc3_mesher::Patch::new(9, px, pz, ox, oz), &p).unwrap();
        let (mut bb, mut dd) = (Vec::new(), Vec::new());
        // (k, local corners, tile, bases, dirs, (d, n, r)) as the writer solves them, then its edge rule (S3D_DIAG_RAW: without it)
        let mut sol: Vec<(usize, [[f64; 3]; 4], usize, Vec<[f64; 3]>, Vec<[f64; 3]>, (Vec<f64>, Vec<[f64; 3]>, Vec<f64>))> = Vec::new();
        for (k, q) in cm.quads.iter().enumerate() {
            if !cm.solid.get(k).copied().unwrap_or(false) {
                continue;
            }
            let tile = Tile::new(q.tile as usize);
            let cs: [[f64; 3]; 4] = std::array::from_fn(|c| vert_pos(&cm.verts[q.v[c] as usize], 9));
            let dirs: [[f64; 3]; 4] = std::array::from_fn(|c| vert_dir(&cm.verts[q.v[c] as usize]));
            base_dirs(&tile, &cs, &dirs, &mut bb, &mut dd);
            let wb: Vec<[f64; 3]> = bb.iter().map(|b| [b[0] + ox, b[1], b[2] + oz]).collect();
            sol.push((k, cs, q.tile as usize, bb.clone(), dd.clone(), jc3_core::solid::solve(&v, &h, &wb, &dd)));
        }
        if std::env::var_os("S3D_DIAG_RAW").is_none() {
            let mut sqs: Vec<jc3_surface::SolvedQuad<'_>> = sol
                .iter_mut()
                .map(|(_, cs, tl, b, dv, (d, n, r))| jc3_surface::SolvedQuad { cs: *cs, tile: *tl, b, dv, d, n, r })
                .collect();
            let moved = jc3_surface::conform_sculpt_edges(cm.size, &mut sqs);
            eprintln!("9_{px}_{pz}: {moved} edge texels conformed");
        }
        for (_, cs, tl, b, dv, (ds, _, _)) in &sol {
            let fin = (0..b.len()).map(|i| [b[i][0] + ox + dv[i][0] * ds[i], b[i][1] + dv[i][1] * ds[i], b[i][2] + oz + dv[i][2] * ds[i]]).collect();
            qs.push(Q { pz, cs: cs.map(|c| [c[0] + ox, c[1], c[2] + oz]), tile: *tl, fin, pl: tl + 1 });
        }
    }
    let key = |p: &[f64; 3]| p.map(|c| (c * 100.0).round() as i64);
    // the texels along edge (a, b) of quad q, from a to b
    let edge = |q: &Q, a: usize, b: usize| -> Vec<[f64; 3]> {
        let n = q.tile - 1;
        let st = |c: usize| ((c & 1) * n, (c >> 1) * n);
        let ((sa, ta), (sb, tb)) = (st(a), st(b));
        (0..=n)
            .map(|i| {
                let s = (sa as i64 + (sb as i64 - sa as i64) * i as i64 / n as i64) as usize;
                let t = (ta as i64 + (tb as i64 - ta as i64) * i as i64 / n as i64) as usize;
                q.fin[t * q.pl + s]
            })
            .collect()
    };
    let mut edges: std::collections::HashMap<([i64; 3], [i64; 3]), Vec<(usize, usize, usize)>> = std::collections::HashMap::new();
    for (i, q) in qs.iter().enumerate() {
        for (a, b) in [(0, 1), (1, 3), (3, 2), (2, 0)] {
            let (ka, kb) = (key(&q.cs[a]), key(&q.cs[b]));
            let (e, a2, b2) = if ka <= kb { ((ka, kb), a, b) } else { ((kb, ka), b, a) };
            edges.entry(e).or_default().push((i, a2, b2));
        }
    }
    let dist_poly = |p: &[f64; 3], poly: &[[f64; 3]]| -> f64 {
        let mut best = f64::MAX;
        for w in poly.windows(2) {
            let (a, b) = (w[0], w[1]);
            let ab = [b[0] - a[0], b[1] - a[1], b[2] - a[2]];
            let l2 = ab[0] * ab[0] + ab[1] * ab[1] + ab[2] * ab[2];
            let t = if l2 > 0.0 { (((p[0] - a[0]) * ab[0] + (p[1] - a[1]) * ab[1] + (p[2] - a[2]) * ab[2]) / l2).clamp(0.0, 1.0) } else { 0.0 };
            let c = [a[0] + ab[0] * t - p[0], a[1] + ab[1] * t - p[1], a[2] + ab[2] * t - p[2]];
            best = best.min((c[0] * c[0] + c[1] * c[1] + c[2] * c[2]).sqrt());
        }
        best
    };
    // [same tile, mixed in one patch, mixed across the border]: pairs, gaps over 0.25 m, worst gap
    let mut st = [(0usize, 0usize, 0.0f64); 3];
    let mut tiles = std::collections::BTreeMap::new();
    for q in &qs {
        *tiles.entry(q.tile).or_insert(0usize) += 1;
    }
    for list in edges.values() {
        for x in 0..list.len() {
            for y in x + 1..list.len() {
                let (qa, qb) = (&qs[list[x].0], &qs[list[y].0]);
                let mut sa = qa.cs.map(|c| key(&c));
                let mut sb = qb.cs.map(|c| key(&c));
                sa.sort();
                sb.sort();
                if sa == sb {
                    continue; // the same quad in both patches (in the plane)
                }
                let (ea, eb) = (edge(qa, list[x].1, list[x].2), edge(qb, list[y].1, list[y].2));
                let (fine, coarse) = if ea.len() >= eb.len() { (&ea, &eb) } else { (&eb, &ea) };
                let gap = fine.iter().map(|p| dist_poly(p, coarse)).fold(0.0, f64::max);
                let cls = if qa.tile == qb.tile { 0 } else if qa.pz == qb.pz { 1 } else { 2 };
                if cls == 1 && gap > 0.25 {
                    let (a, b) = (qa.cs[list[x].1], qa.cs[list[x].2]);
                    eprintln!("   mixed gap {gap:.2} m: tiles {} / {}, {} quads on the edge, edge ({:.1}, {:.1}, {:.1}) -> ({:.1}, {:.1}, {:.1})", qa.tile, qb.tile, list.len(), a[0], a[1], a[2], b[0], b[1], b[2]);
                }
                st[cls].0 += 1;
                st[cls].1 += (gap > 0.25) as usize;
                st[cls].2 = st[cls].2.max(gap);
            }
        }
    }
    eprintln!("aim {:?}: sculpt quads by tile {:?}", if std::env::var_os("S3D_DIAG_AIM").is_some() { aim } else { Some(jc3_mesher::sculpt::STEP_AIM) }, tiles);
    for (name, s) in [("same tile", st[0]), ("mixed, one patch", st[1]), ("mixed, across the border", st[2])] {
        eprintln!("  {name}: {} shared edges, {} with a gap over 0.25 m, worst {:.2} m", s.0, s.1, s.2);
    }
}

/// Phases of the preview on S3D-B's test island (needs build/s3d/b/preview and build/s3d/b/sample): `cargo test -- --ignored diag_real`.
#[test]
#[ignore]
fn diag_real_island_preview() {
    use jc3_mesher::{heightfield_mesh, sculpt::sculpt_mesh, Diagonal, Directions, MeshParams, Patch};
    let ws = std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("../../../..");
    let log = std::fs::read_to_string(ws.join("build/s3d/b/sample/strokes.jsonl")).unwrap();
    let mut v = Volume::new(0.5, Ground::Flat(0.0)).unwrap();
    let o = jc3_sculpt3d::preview::load_preview(&mut v, &ws.join("build/s3d/b/preview/preview.json")).unwrap();
    io::replay(&mut v, &log).unwrap();
    for (px, pz) in [(11, 43), (11, 44)] {
        let (ox, oz) = (-16384.0 + px as f64 * 512.0, -16384.0 + pz as f64 * 512.0);
        let mut flat = [0f32; 4];
        let h = jc3_sculpt3d::preview::ground_sampler(&v, &mut flat).unwrap();
        let p = MeshParams::new(o.budget, o.tol, Diagonal::Best, Directions::Vertical, o.tan_from, o.tan_to);
        let t = Instant::now();
        let mut cm = heightfield_mesh(&h, &Patch::new(9, px, pz, ox, oz), &p).unwrap().mesh;
        let t_hf = t.elapsed().as_secs_f64() * 1e3;
        let t = Instant::now();
        let st = sculpt_mesh(&mut cm, &h, &v).unwrap();
        let t_sc = t.elapsed().as_secs_f64() * 1e3;
        let t = Instant::now();
        let holes = jc3_mesher::fold::open_edges(&cm, 1e-3, &[]);
        let t_oe = t.elapsed().as_secs_f64() * 1e3;
        let t = Instant::now();
        let _ = jc3_sculpt3d::preview::patch_preview(&v, 9, px, pz, ox, oz, &o).unwrap();
        let t_all = t.elapsed().as_secs_f64() * 1e3;
        eprintln!("9_{px}_{pz}: heightfield_mesh {t_hf:.1} ms, sculpt_mesh {t_sc:.1} ms, open_edges {t_oe:.1} ms ({holes}), patch_preview {t_all:.1} ms ({st:?})");
    }
}

/// A road bore entering steep ground (S3D-R P16-1, the portal passes of `sculpt_mesh`): ground flat at 20 m, then rising `slope` (tan) along +Z from
/// z = 40; a capsule bore (the build's road bore: r 7.6, hardness 0.6, floor 0.4 r) along Z at x = 0 from the open cut into the hill. Returns patch
/// 9_0_0's sculpt quads' worst texel residual (`solid::solve`, as the writer) and its free (non-rim) sculpt vertices with no rock within 3.5 m (the
/// field's sign checked along 26 directions every 0.25 m, as the build's checker), each with its position.
fn portal_case(slope: f64, ang: f64, axis_y: f64, x: f64) -> (f64, usize, Vec<[f64; 3]>, u64) {
    use jc3_core::solid::Solid;
    use jc3_sculpt3d::preview::{ground_sampler, patch_preview, PreviewOpts};
    use jc3_surface::{base_dirs, Tile};
    let (n, x0) = (384usize, -128.0);
    let mut data = vec![0f32; n * n];
    for r in 0..n {
        for c in 0..n {
            let (xx, z) = (x0 + c as f64, x0 + (n - 1 - r) as f64); // north_up
            let along = (xx - x) * ang.to_radians().sin() + (z - 40.0) * ang.to_radians().cos();
            data[r * n + c] = (20.0 + (slope * along).clamp(0.0, 120.0)) as f32;
        }
    }
    let mut v = Volume::new(0.5, Ground::Grid(Grid { data, cols: n, rows: n, x0, z0: x0, step: 1.0, north_up: true })).unwrap();
    v.begin_stroke(Brush { tool: Tool::Tunnel, shape: Shape::Capsule, radius: 7.6, strength: 1.0, hardness: 0.6, param: 0.4, ..Default::default() });
    for i in 0..=30 {
        v.dab(Dab { p: [x, axis_y, 10.0 + i as f64 * 4.0], n: [0.0, 1.0, 0.0], d: [0.0; 3] }).unwrap();
    }
    v.end_stroke();
    let m = patch_preview(&v, 9, 0, 0, -448.0, -128.0, &PreviewOpts::default()).unwrap();
    let mut flat = [0f32; 4];
    let h = ground_sampler(&v, &mut flat).unwrap();
    let (mut worst, mut nsculpt, mut bb, mut dd) = (0f64, 0usize, Vec::new(), Vec::new());
    let mut verts = std::collections::BTreeSet::new();
    for (k, q) in m.quads.iter().enumerate() {
        if m.solid[k] != 1 {
            continue;
        }
        nsculpt += 1;
        let cs: [[f64; 3]; 4] = std::array::from_fn(|c| m.pos[q[c] as usize]);
        let dirs: [[f64; 3]; 4] = std::array::from_fn(|c| m.dirs[q[c] as usize].map(|d| d as f64 / 127.0));
        base_dirs(&Tile::new(m.tiles[k] as usize), &cs, &dirs, &mut bb, &mut dd);
        let (_, _, rs) = jc3_core::solid::solve(&v, &h, &bb, &dd);
        worst = rs.iter().cloned().fold(worst, f64::max);
        verts.extend(q.iter().copied());
    }
    let dirs: Vec<[f64; 3]> = (0..27)
        .filter(|&i| i != 13)
        .map(|i| {
            let d = [(i / 9) as f64 - 1.0, ((i / 3) % 3) as f64 - 1.0, (i % 3) as f64 - 1.0];
            let l = (d[0] * d[0] + d[1] * d[1] + d[2] * d[2]).sqrt();
            d.map(|c| c / l)
        })
        .collect();
    let rim = |p: &[f64; 3]| [p[0] + 448.0, p[2] + 128.0].iter().any(|&c| c.abs() < 1e-6 || (c - 512.0).abs() < 1e-6);
    let mut air = Vec::new();
    for &i in &verts {
        let p = m.pos[i as usize];
        if rim(&p) {
            continue;
        }
        let s0 = v.dist(p, &h).signum();
        let near = (1..=14).any(|k| dirs.iter().any(|d| v.dist([p[0] + d[0] * 0.25 * k as f64, p[1] + d[1] * 0.25 * k as f64, p[2] + d[2] * 0.25 * k as f64], &h).signum() != s0));
        if !near {
            air.push(p.map(|c| (c * 100.0).round() / 100.0));
        }
    }
    let sum = m.pos.iter().flatten().fold(0u64, |a, &c| a.wrapping_mul(1_000_003).wrapping_add((c * 1000.0).round() as i64 as u64));
    (worst, nsculpt, air, sum)
}

/// Diagnostic sweep of `portal_case` (slope, axis height, x): the worst residual and the air vertices per scene (`--ignored --nocapture`).
#[test]
#[ignore]
fn diag_portal_sweep() {
    for slope in [1.2, 1.73, 2.5] {
        for ang in [0.0, 35.0, 60.0, 80.0] {
            for axis_y in [18.0, 24.0] {
                for x in [0.0, 1.0] {
                    let (w, nq, air, sum) = portal_case(slope, ang, axis_y, x);
                    eprintln!("slope {slope} ang {ang} axis {axis_y} x {x}: {nq} sculpt quads, worst texel {w:.2} m, air vertices {}, mesh {sum:016x}", air.len());
                }
            }
        }
    }
}

/// The portal passes (S3D-R P16-1): a gentle portal keeps every sculpt texel within `solid::APPROX` and no vertex in the air (the passes leave it as it
/// is); a bore into ground rising 68 degrees (tan 2.5) at 60 degrees across it leaves no free vertex without rock within 3.5 m (without the passes: 7).
/// Limit (measured, not asserted): there the worst texel stays 7.3 m off the rock with or without the passes, so the writer refuses such a patch and
/// the road cuts (docs/sculpt3d.md "Portal passes").
#[test]
fn a_portal_under_steep_ground_leaves_no_vertex_in_the_air() {
    let (w, nq, air, _) = portal_case(1.2, 0.0, 22.0, 0.0);
    eprintln!("gentle portal: {nq} sculpt quads, worst texel {w:.2} m, air vertices {air:?}");
    assert!(nq > 500, "the case lost its bore");
    assert!(w <= jc3_core::solid::APPROX, "a gentle portal's texel {w:.2} m off the rock");
    assert!(air.is_empty(), "free vertices in the bore's air: {air:?}");
    let (w, nq, air, _) = portal_case(2.5, 60.0, 24.0, 0.0);
    eprintln!("steep oblique portal: {nq} sculpt quads, worst texel {w:.2} m, air vertices {air:?}");
    assert!(nq > 500, "the case lost its bore");
    assert!(air.is_empty(), "free vertices in the bore's air: {air:?}");
}
