//! S3D-K2 (S3D-R pass 12, S3): the shared-edge rule (`jc3_surface::conform_sculpt_edges`) through both of its call sites. A bore under a ridge 63 degrees
//! steep along it, meshed with the tile by length on (`MeshParams::step_aim` 3 m), so sculpt quads of different tiles share edges; then the patch's
//! texels through the writer (`plan_mesh` + `mesh_loop`, the bake) and through the live converter (`convert` with the solve callback, the game's live
//! swap). Each must draw every mixed-tile edge closed (the finer side's texels on the coarser side's segments), and the two must give the same texels.

use jc3_patchmesh::{convert, MeshIn, SolveOut, V3, LEAF_MARGIN};
use jc3_sculpt3d::brush::{Brush, Dab, Shape, Tool};
use jc3_sculpt3d::ground::{Grid, Ground};
use jc3_sculpt3d::volume::Volume;
use jc3_surface::{base_dirs, disp_range, mesh_loop, plan_mesh, vert_dir, vert_pos, MeshOpts, NoSink, Tile, GROUP_TRIS};
use std::collections::HashMap;

#[test]
fn mixed_tile_edges_close_live_and_baked() {
    // the ridge (z), the bore along it 50 m under its flanks, inside patch 9_1_0 (x 64 .. 576): no patch border near
    let (n, x0) = (384usize, -128.0);
    let mut data = vec![0f32; n * n];
    for r in 0..n {
        for c in 0..n {
            let z = x0 + (n - 1 - r) as f64; // north_up
            data[r * n + c] = (20.0 + 70.0 * (-((z - 64.0) / 30.0).powi(2)).exp()) as f32;
        }
    }
    let mut v = Volume::new(0.5, Ground::Grid(Grid { data, cols: n, rows: n, x0, z0: x0, step: 1.0, north_up: true })).unwrap();
    v.begin_stroke(Brush { tool: Tool::Tunnel, shape: Shape::Capsule, radius: 7.0, strength: 1.0, hardness: 0.9, param: 0.5, ..Default::default() });
    for i in 0..=44 {
        let z = 20.0 + i as f64 * 2.0;
        v.dab(Dab { p: [150.0, 12.0 + 0.1 * (z - 20.0), z], n: [0.0, 1.0, 0.0], d: [0.0; 3] }).unwrap();
    }
    v.end_stroke();
    let o = jc3_sculpt3d::preview::PreviewOpts::default();
    let mut flat = [0f32; 4];
    let h = jc3_sculpt3d::preview::ground_sampler(&v, &mut flat).unwrap();
    let mut params = jc3_mesher::MeshParams::new(o.budget, o.tol, jc3_mesher::Diagonal::Best, jc3_mesher::Directions::Vertical, o.tan_from, o.tan_to);
    params.step_aim = Some(3.0);
    let (px, pz, ox, oz) = (1, 0, 64.0, -128.0);
    let cm = jc3_mesher::patch_mesh(&h, &jc3_mesher::Patch::new(9, px, pz, ox, oz), &params).unwrap();
    let drange = disp_range(9);
    let draw = |d: f64| ((d / drange + 1.0) * 65535.0 / 2.0).round_ties_even().clamp(0.0, 65535.0);
    let undraw = |r: f64| (r * 2.0 / 65535.0 - 1.0) * drange;

    // the sculpt quads' bases and directions (the writer's own), and their solve before the edge rule
    let sculpt: Vec<usize> = (0..cm.quads.len()).filter(|&k| cm.solid.get(k).copied().unwrap_or(false)).collect();
    let mut bd: HashMap<usize, (Tile, Vec<V3>, Vec<V3>)> = HashMap::new();
    for &k in &sculpt {
        let q = &cm.quads[k];
        let tile = Tile::new(q.tile as usize);
        let cs: [V3; 4] = std::array::from_fn(|c| vert_pos(&cm.verts[q.v[c] as usize], 9));
        let ds: [V3; 4] = std::array::from_fn(|c| vert_dir(&cm.verts[q.v[c] as usize]));
        let (mut b, mut d) = (Vec::new(), Vec::new());
        base_dirs(&tile, &cs, &ds, &mut b, &mut d);
        bd.insert(k, (tile, b, d));
    }
    // the mixed-tile edges between two sculpt quads (by vertex index): (fine quad, its corners a -> b, coarse quad, its corners a -> b)
    let mut by_edge: HashMap<(u32, u32), Vec<(usize, usize, usize)>> = HashMap::new();
    for &k in &sculpt {
        let q = &cm.quads[k];
        for (a, b) in [(0usize, 1usize), (1, 3), (3, 2), (2, 0)] {
            let (va, vb) = (q.v[a], q.v[b]);
            let e = if va < vb { ((va, vb), a, b) } else { ((vb, va), b, a) };
            by_edge.entry(e.0).or_default().push((k, e.1, e.2));
        }
    }
    let mut mixed = Vec::new();
    for l in by_edge.values() {
        if l.len() == 2 && cm.quads[l[0].0].tile != cm.quads[l[1].0].tile {
            let (f, c) = if cm.quads[l[0].0].tile > cm.quads[l[1].0].tile { (l[0], l[1]) } else { (l[1], l[0]) };
            mixed.push((f, c));
        }
    }
    let edge_idx = |tl: usize, a: usize, b: usize, i: usize| {
        let n = tl - 1;
        let (sa, ta, sb, tb) = ((a & 1) * n, (a >> 1) * n, (b & 1) * n, (b >> 1) * n);
        let s = (sa as i64 + (sb as i64 - sa as i64) * i as i64 / n as i64) as usize;
        let t = (ta as i64 + (tb as i64 - ta as i64) * i as i64 / n as i64) as usize;
        t * (tl + 1) + s
    };
    // the worst mixed-edge gap of a set of texels (quad -> d per texel of tile + gutter)
    let worst_gap = |d_of: &dyn Fn(usize, usize) -> f64| -> f64 {
        let pt = |k: usize, idx: usize| {
            let (_, b, dv) = &bd[&k];
            let d = d_of(k, idx);
            [b[idx][0] + dv[idx][0] * d, b[idx][1] + dv[idx][1] * d, b[idx][2] + dv[idx][2] * d]
        };
        let mut worst = 0.0f64;
        for &((kf, af, bf), (kc, ac, bc)) in &mixed {
            let (tf, tc) = (cm.quads[kf].tile as usize, cm.quads[kc].tile as usize);
            let coarse: Vec<V3> = (0..tc).map(|i| pt(kc, edge_idx(tc, ac, bc, i))).collect();
            for i in 0..tf {
                let p = pt(kf, edge_idx(tf, af, bf, i));
                let mut best = f64::MAX;
                for w in coarse.windows(2) {
                    let ab = [w[1][0] - w[0][0], w[1][1] - w[0][1], w[1][2] - w[0][2]];
                    let l2 = ab[0] * ab[0] + ab[1] * ab[1] + ab[2] * ab[2];
                    let u = if l2 > 0.0 { (((p[0] - w[0][0]) * ab[0] + (p[1] - w[0][1]) * ab[1] + (p[2] - w[0][2]) * ab[2]) / l2).clamp(0.0, 1.0) } else { 0.0 };
                    let c = [w[0][0] + ab[0] * u - p[0], w[0][1] + ab[1] * u - p[1], w[0][2] + ab[2] * u - p[2]];
                    best = best.min((c[0] * c[0] + c[1] * c[1] + c[2] * c[2]).sqrt());
                }
                worst = worst.max(best);
            }
        }
        worst
    };
    // before the rule: the plain solve, drawn
    let mut raw0: HashMap<usize, Vec<f64>> = HashMap::new();
    for &k in &sculpt {
        let (_, b, dv) = &bd[&k];
        let wb: Vec<V3> = b.iter().map(|p| [p[0] + ox, p[1], p[2] + oz]).collect();
        raw0.insert(k, jc3_core::solid::solve(&v, &h, &wb, dv).0.iter().map(|&d| undraw(draw(d))).collect());
    }
    let before = worst_gap(&|k, i| raw0[&k][i]);

    // the bake: the writer's plan and loop
    let opts = MeshOpts::default();
    let plan = plan_mesh(&cm, &opts, GROUP_TRIS).unwrap();
    let lo = mesh_loop(&h, &cm, &opts, &plan, &mut NoSink).unwrap();
    let baked = |k: usize, idx: usize| {
        let (tile, _, _) = &bd[&k];
        let (s0, t0) = plan.place[k];
        lo.disp[(t0 + idx / tile.pl) * plan.aw + s0 + idx % tile.pl] as f64
    };
    let after_baked = worst_gap(&|k, i| undraw(baked(k, i)));

    // the live swap: the converter on the preview's arrays (world f32 positions, quads in polygon order 00, 01, 11, 10)
    let pos: Vec<f32> = cm.verts.iter().flat_map(|vx| {
        let p = vert_pos(vx, 9);
        [(p[0] + ox) as f32, p[1] as f32, (p[2] + oz) as f32]
    }).collect();
    let nrm: Vec<f32> = cm.verts.iter().flat_map(|vx| vert_dir(vx).map(|c| c as f32)).collect();
    let quads: Vec<u32> = cm.quads.iter().flat_map(|q| [q.v[0], q.v[2], q.v[3], q.v[1]]).collect();
    let tiles: Vec<u8> = cm.quads.iter().map(|q| q.tile).collect();
    let solid: Vec<u8> = (0..cm.quads.len()).map(|k| cm.solid.get(k).copied().unwrap_or(false) as u8).collect();
    let solve = |_off: &[u64], bb: &[V3], dd: &[V3]| -> Result<SolveOut, jc3_core::KernelError> { Ok(jc3_core::solid::solve(&v, &h, bb, dd)) };
    let a = convert(&MeshIn {
        lod: 9, px, pz, ox, oz, bbox_xz: [ox, oz, ox + 512.0, oz + 512.0], pos: &pos, nrm: &nrm, mat: &[], default_mat: 5, quads: &quads, tris: &[],
        template: None, margin: LEAF_MARGIN, skirt_sides: 0, skirt_depth: 3.0, skirt_lip: 0.03, quad_tiles: &tiles, quad_solid: &solid, solve: Some(&solve), ground: None, old_xz: &[], old_yn: &[], old_word: &[], bare: &[], projections: None,
    })
    .unwrap();
    let rec = |r: usize, j: usize| u32::from_le_bytes(a.vertices[8 * (4 * r + j)..8 * (4 * r + j) + 4].try_into().unwrap());
    let by_corners: HashMap<[u32; 4], usize> = (0..a.nquads as usize).map(|r| ([rec(r, 0), rec(r, 1), rec(r, 2), rec(r, 3)], r)).collect();
    let live = |k: usize, idx: usize| {
        let (tile, _, _) = &bd[&k];
        let r = by_corners[&cm.quads[k].v];
        let qi = &a.quad_infos[24 * r..24 * r + 24];
        let (s0, t0) = (u16::from_le_bytes([qi[8], qi[9]]) as usize, u16::from_le_bytes([qi[10], qi[11]]) as usize);
        a.disp[(t0 + idx / tile.pl) * a.aw as usize + s0 + idx % tile.pl] as f64
    };
    let after_live = worst_gap(&|k, i| undraw(live(k, i)));

    // live == baked over every sculpt texel (one raw unit: the live path takes f32 positions)
    let (mut texels, mut off) = (0usize, 0usize);
    for &k in &sculpt {
        let (tile, _, _) = &bd[&k];
        for idx in 0..tile.pl * tile.pl {
            texels += 1;
            off += ((live(k, idx) - baked(k, idx)).abs() > 1.0) as usize;
        }
    }
    let tiles_used: std::collections::BTreeMap<u8, usize> = sculpt.iter().fold(Default::default(), |mut m, &k| {
        *m.entry(cm.quads[k].tile).or_insert(0) += 1;
        m
    });
    eprintln!("{} sculpt quads by tile {:?}, {} mixed-tile edges; worst gap before the rule {before:.2} m, baked {after_baked:.3} m, live {after_live:.3} m; \
        {texels} sculpt texels, {off} live / baked over one raw unit", sculpt.len(), tiles_used, mixed.len());
    assert!(before > 0.25, "the case has no slit for the rule to close ({before:.2} m)");
    // (5 cm: what the checker allows a shared position; left is where a texel's own line passes the coarse segment a little off, 2 cm here)
    assert!(after_baked < 0.05, "the bake leaves a mixed-tile edge open ({after_baked:.3} m)");
    assert!(after_live < 0.05, "the live swap leaves a mixed-tile edge open ({after_live:.3} m)");
    assert_eq!(off, 0, "the live swap's sculpt texels differ from the bake's");
}
