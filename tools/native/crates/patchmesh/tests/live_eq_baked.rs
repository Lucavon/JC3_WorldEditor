//! S3D-ENG, live == baked for texels (orchestrator batch §3): S3D-G's role-play strokes over the s3d_test ground, the touched patches meshed by the
//! one mesher (what the live preview gets), converted by `convert` with the sculpt quads' texels solved through the callback and the ground quads'
//! texels displaced through `GroundTexels`, then every texel compared with the writer's own formula on the same control quad (sculpt quads:
//! `base_dirs` + `jc3_core::solid::solve`, then the patch's shared-edge rule `jc3_surface::conform_sculpt_edges`, as the writer; ground quads: `base_dirs` + `heightsurface::displace` + `heightsurface::normal` at half the
//! `texel_spacing`; the same draw quantisation). Prints the cost. The preview defaults to the adaptive build's (`JC3_PREVIEW` overrides).
//! LOD 10 (live LOD 10, S3D far LODs): the same over the kind-3 mesh `jc3_sculpt3d::preview::patch_preview` gives a LOD 10 patch
//! (`jc3_mesher::far_mesh`), on the e48 test sculpt (build_r3's log 48 m east), and the preview's arrays are that mesh exactly.
//! Inputs: the zoo-lod10 oracle set (`build/opt/oracle/zoo-lod10/in/live`: the build's preview.json + ground grid + LOD 10 colour grid;
//! `in/sculpt3d.jsonl`: the e48 sculpt); a PC without the corpus skips.
//! `cargo test --release -p jc3-patchmesh --test live_eq_baked -- --nocapture`.

use jc3_core::{ControlMesh, HeightSampler};
use jc3_patchmesh::{convert, GroundTexels, MeshIn, RockRow, SolveOut, V3, LEAF_MARGIN};
use jc3_sculpt3d::ground::Ground;
use jc3_sculpt3d::io;
use jc3_sculpt3d::volume::Volume;
use jc3_surface::{base_dirs, disp_range, texel_spacing, vert_dir, vert_pos, Tile};
use std::collections::HashMap;
use std::time::Instant;

/// The Rust path's `GroundTexels`: the writer's functions over the same sampler.
struct G<'a>(&'a HeightSampler<'a>, Option<&'a jc3_sculpt3d::preview::Colour10>, &'a Volume);

impl GroundTexels for G<'_> {
    fn displace(&self, off: &[usize], ox: f64, oz: f64, b: &[V3], dv: &[V3]) -> Result<Vec<f64>, jc3_core::KernelError> {
        let mut out = Vec::with_capacity(b.len());
        let mut d = Vec::new();
        for w in off.windows(2) {
            jc3_surface::displace(self.0, ox, oz, &b[w[0]..w[1]], &dv[w[0]..w[1]], &mut d);
            out.extend_from_slice(&d);
        }
        Ok(out)
    }
    fn normals(&self, ox: f64, oz: f64, p: &[V3], eps: &[f64]) -> Result<Vec<V3>, jc3_core::KernelError> {
        Ok(p.iter().zip(eps).map(|(&p, &e)| jc3_surface::normal(self.0, ox, oz, p, e)).collect())
    }
    fn colours(&self, ox: f64, oz: f64, p: &[V3], f: &[V3]) -> Result<Option<Vec<u32>>, jc3_core::KernelError> {
        Ok(self.1.map(|c| p.iter().zip(f).map(|(p, f)| c.colour(p[0] + ox, p[2] + oz, f[0] != 0.0, f[1])).collect()))
    }
    fn rock(&self, _off: &[usize], ox: f64, oz: f64, p: &[V3], n: &[V3]) -> Result<Option<Vec<RockRow>>, jc3_core::KernelError> {
        Ok(Some(p.iter().zip(n).map(|(p, n)| jc3_texel::rock::row(self.2, self.0, [p[0] + ox, p[1], p[2] + oz], *n)).collect()))
    }
}

/// The workspace (`JC3_WS` for a copy of tools/native elsewhere).
fn ws() -> std::path::PathBuf {
    std::env::var("JC3_WS").map(std::path::PathBuf::from).unwrap_or_else(|_| std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("../../../.."))
}

/// A volume with `preview.json`'s ground and mesher values and `log` replayed.
fn volume(prev: &std::path::Path, log: &str) -> (Volume, jc3_sculpt3d::preview::PreviewOpts) {
    let mut v = Volume::new(0.5, Ground::Flat(0.0)).unwrap();
    let o = jc3_sculpt3d::preview::load_preview(&mut v, prev).unwrap();
    io::replay(&mut v, log).unwrap();
    (v, o)
}

/// Converts the control mesh `cm` of patch (lod, px, pz) as the game does and compares every texel with the writer's formula; asserts at most one
/// raw unit off and the C path identical to the Rust path.
fn check_patch(v: &Volume, h: &HeightSampler<'_>, cm: &ControlMesh) {
    let (lod, px, pz, ox, oz, size) = (cm.lod as u32, cm.px, cm.pz, cm.ox, cm.oz, cm.size);
    let drange = disp_range(lod);
    let solve = |_: &[u64], bb: &[V3], dd: &[V3]| -> Result<SolveOut, jc3_core::KernelError> { Ok(jc3_core::solid::solve(v, h, bb, dd)) };
    let gr = G(h, v.colour10.as_ref(), v);
    // the preview's arrays: world positions (f32), the vertex directions as normals, quads in polygon order (engine 00, 10, 01, 11 ->
    // 00, 01, 11, 10, what `MeshIn::quads` takes), the bake's tiles and sculpt flags
    let pos: Vec<f32> = cm.verts.iter().flat_map(|vx| {
        let p = vert_pos(vx, lod);
        [(p[0] + ox) as f32, p[1] as f32, (p[2] + oz) as f32]
    }).collect();
    let nrm: Vec<f32> = cm.verts.iter().flat_map(|vx| vert_dir(vx).map(|c| c as f32)).collect();
    let quads: Vec<u32> = cm.quads.iter().flat_map(|q| [q.v[0], q.v[2], q.v[3], q.v[1]]).collect();
    let tiles: Vec<u8> = cm.quads.iter().map(|q| q.tile).collect();
    let solid: Vec<u8> = (0..cm.quads.len()).map(|k| cm.solid.get(k).copied().unwrap_or(false) as u8).collect();
    macro_rules! mk {
        ($s:expr, $g:expr) => {
            MeshIn {
                lod: lod as u8, px, pz, ox, oz, bbox_xz: [ox, oz, ox + size, oz + size], pos: &pos, nrm: &nrm, mat: &[], default_mat: 5, quads: &quads, tris: &[],
                template: None, margin: LEAF_MARGIN, skirt_sides: 0, skirt_depth: 3.0, skirt_lip: 0.03, quad_tiles: &tiles, quad_solid: &solid, solve: $s, ground: $g, old_xz: &[], old_yn: &[], old_word: &[], bare: &[], projections: None,
            }
        };
    }
    let t = Instant::now();
    let plain = convert(&mk!(None, None)).unwrap();
    let ms_plain = t.elapsed().as_secs_f64() * 1e3;
    let t = Instant::now();
    let a = convert(&mk!(Some(&solve), Some(&gr as &dyn GroundTexels))).unwrap();
    let ms_all = t.elapsed().as_secs_f64() * 1e3;
    // rank of each quad by its corner position indices (records 4r..4r+3 = corners 00, 10, 01, 11)
    let rec = |r: usize, j: usize| {
        let at = 8 * (a.rec_start[r] as usize + j);
        u32::from_le_bytes(a.vertices[at..at + 4].try_into().unwrap())
    };
    let by_corners: HashMap<[u32; 4], usize> = (0..a.nquads as usize).map(|r| ([rec(r, 0), rec(r, 1), rec(r, 2), rec(r, 3)], r)).collect();
    // [sculpt, ground]: texels, same displacement, off by 1, more, normals same; worst displacement error (raw); worst ground offset of
    // the plain (undisplaced) control mesh (m)
    let mut n = [0usize; 2];
    let mut same = [0usize; 2];
    let mut off1 = [0usize; 2];
    let mut worse = [0usize; 2];
    let mut nsame = [0usize; 2];
    let mut worst = [0i64; 2];
    let mut plain_off = 0f64;
    let (mut ncol, mut badcol) = (0usize, 0usize);
    let (mut bb, mut dd, mut d) = (Vec::new(), Vec::new(), Vec::new());
    // the writer's sculpt texels: every sculpt quad solved, then the shared-edge rule over the patch's set (as `mesh_loop_given`)
    let mut sol: Vec<(usize, [V3; 4], usize, Vec<V3>, Vec<V3>, (Vec<f64>, Vec<V3>, Vec<f64>))> = Vec::new();
    for (k, q) in cm.quads.iter().enumerate() {
        if !cm.solid.get(k).copied().unwrap_or(false) {
            continue;
        }
        let tile = Tile::new(q.tile as usize);
        let cs: [V3; 4] = std::array::from_fn(|c| vert_pos(&cm.verts[q.v[c] as usize], lod));
        let ds: [V3; 4] = std::array::from_fn(|c| vert_dir(&cm.verts[q.v[c] as usize]));
        base_dirs(&tile, &cs, &ds, &mut bb, &mut dd);
        let wb: Vec<V3> = bb.iter().map(|p| [p[0] + ox, p[1], p[2] + oz]).collect();
        let r = jc3_core::solid::solve(v, h, &wb, &dd);
        sol.push((k, cs, q.tile as usize, bb.clone(), dd.clone(), r));
    }
    {
        let mut sqs: Vec<jc3_surface::SolvedQuad<'_>> =
            sol.iter_mut().map(|(_, cs, tl, b, dv, (d, n, r))| jc3_surface::SolvedQuad { cs: *cs, tile: *tl, b, dv, d, n, r }).collect();
        jc3_surface::conform_sculpt_edges(cm.size, &mut sqs);
    }
    let sref: HashMap<usize, (Vec<f64>, Vec<V3>)> = sol.into_iter().map(|(k, _, _, _, _, (d, n, _))| (k, (d, n))).collect();
    // the writer's fans (LOD 10+ in the converter): a ground quad with T vertices takes its texels on the fan triangles
    let polys = if lod >= 10 { jc3_surface::fan_polygon_lists(cm) } else { vec![Vec::new(); cm.quads.len()] };
    let nfans = polys.iter().filter(|p| !p.is_empty()).count();
    for (k, q) in cm.quads.iter().enumerate() {
        let sc = cm.solid.get(k).copied().unwrap_or(false);
        let c = sc as usize ^ 1; // 0 = sculpt, 1 = ground
        let r = by_corners[&q.v];
        let qi = &a.quad_infos[24 * r..24 * r + 24];
        let (s0, t0) = (u16::from_le_bytes([qi[8], qi[9]]) as usize, u16::from_le_bytes([qi[10], qi[11]]) as usize);
        let tile = Tile::new(q.tile as usize);
        let cs: [V3; 4] = std::array::from_fn(|c| vert_pos(&cm.verts[q.v[c] as usize], lod));
        let ds: [V3; 4] = std::array::from_fn(|c| vert_dir(&cm.verts[q.v[c] as usize]));
        base_dirs(&tile, &cs, &ds, &mut bb, &mut dd);
        let (dv, nv): (Vec<f64>, Vec<V3>) = if sc {
            sref[&k].clone()
        } else {
            if !polys[k].is_empty() {
                let fmap = jc3_surface::fan_map(&polys[k], tile.tl, tile.pl).0;
                jc3_surface::fan_base(cm, &q.v, &polys[k], &jc3_surface::fan_centre(cm, &q.v), tile.tl, tile.pl, &fmap, &mut bb, &mut dd);
            }
            jc3_surface::displace(h, ox, oz, &bb, &dd, &mut d);
            let eps = 0.5 * texel_spacing(&cs, tile.tl - 1, false);
            let nn = (0..d.len())
                .map(|i| {
                    let raw = ((d[i] / drange + 1.0) * 65535.0 / 2.0).round_ties_even().clamp(0.0, 65535.0);
                    let df = (raw * 2.0 / 65535.0 - 1.0) * drange;
                    jc3_surface::normal(h, ox, oz, [bb[i][0] + dd[i][0] * df, bb[i][1] + dd[i][1] * df, bb[i][2] + dd[i][2] * df], eps)
                })
                .collect();
            for i in 0..d.len() {
                plain_off = plain_off.max(d[i].abs());
            }
            (d.clone(), nn)
        };
        // LOD 10+ colour: every colour texel of the tile = the lookup at its tile texel's drawn point (the converter's sampling)
        if let (true, Some(c10)) = (lod >= 10, v.colour10.as_ref()) {
            let sg = q.tile as usize - 1;
            for mt in t0 / 2..=(t0 + sg) / 2 {
                for ms in s0 / 2..=(s0 + sg) / 2 {
                    let idx = (2 * mt).saturating_sub(t0).min(tile.pl - 1) * tile.pl + (2 * ms).saturating_sub(s0).min(tile.pl - 1);
                    let raw = ((dv[idx] / drange + 1.0) * 65535.0 / 2.0).round_ties_even().clamp(0.0, 65535.0);
                    let df = (raw * 2.0 / 65535.0 - 1.0) * drange;
                    let pt = [bb[idx][0] + dd[idx][0] * df, bb[idx][1] + dd[idx][1] * df, bb[idx][2] + dd[idx][2] * df];
                    // the oracle, written out (not Colour10::colour): the cell under the point, rock for a steep sculpt texel
                    let (gc, gr) = (((pt[0] + ox - c10.x0) / c10.step).floor() as i64, ((pt[2] + oz - c10.z0) / c10.step).floor() as i64);
                    let (gc, gr) = (gc.clamp(0, c10.cols as i64 - 1) as usize, gr.clamp(0, c10.rows as i64 - 1) as usize);
                    let want = if sc && nv[idx][1] < 0.7 {
                        // the rock, darker in the sculpt's hollows as the build has it
                        let [r, g, b, al] = c10.rock.to_le_bytes();
                        assert_eq!(al, 0, "a colour, no tint");
                        let shade = G(h, None, v).rock(&[0, 1], ox, oz, &[pt], &nv[idx..=idx]).unwrap().unwrap()[0].1.shade;
                        let c = jc3_patch::textures::shaded([r, g, b].map(f32::from), shade.map(|v| v as f32));
                        u32::from_le_bytes([c[0], c[1], c[2], al])
                    } else {
                        c10.data[gr * c10.cols + gc]
                    };
                    ncol += 1;
                    if a.color[mt * a.mw as usize + ms] != want {
                        badcol += 1;
                    }
                }
            }
        }
        for idx in 0..tile.pl * tile.pl {
            let baked = ((dv[idx] / drange + 1.0) * 65535.0 / 2.0).round_ties_even().clamp(0.0, 65535.0) as i64;
            let at = (t0 + idx / tile.pl) * a.aw as usize + s0 + idx % tile.pl;
            let e = (a.disp[at] as i64 - baked).abs();
            n[c] += 1;
            worst[c] = worst[c].max(e);
            match e {
                0 => same[c] += 1,
                1 => off1[c] += 1,
                _ => worse[c] += 1,
            }
            let enc = |x: f64| ((x + 1.0) * 127.5).round_ties_even().clamp(0.0, 255.0) as u8;
            let nb = a.normal[at].to_le_bytes();
            if nb[0] == enc(nv[idx][0]) && nb[1] == enc(nv[idx][1]) && nb[2] == enc(nv[idx][2]) {
                nsame[c] += 1;
            }
        }
    }
    let s = &a.stats;
    eprintln!(
        "{lod}_{px}_{pz}: {} quads ({} sculpt, {} ground); sculpt texels {}: {} same, {} off 1, {} more, normals {} same; ground texels {}: {} same, {} off 1, {} more (worst {} raw), normals {} same; the undisplaced control mesh is up to {plain_off:.2} m off the ground; convert {ms_plain:.1} ms plain, {ms_all:.1} ms with both (solve {:.1} ms, ground {:.1} ms, 1 thread)",
        a.nquads, s.solved_quads, s.ground_quads, n[0], same[0], off1[0], worse[0], nsame[0], n[1], same[1], off1[1], worse[1], worst[1], nsame[1], s.solve_ms, s.ground_ms
    );
    eprintln!("  fans: {} (the writer's: {nfans})", s.fans);
    if lod >= 10 && v.colour10.is_some() {
        eprintln!("  colour texels: {} from the grid, {ncol} checked, {badcol} differ from the lookup", s.colour_texels);
        assert!(s.colour_texels > 0 && badcol == 0, "LOD 10 colour texels = the build's colour grid (rock on steep sculpt)");
    }
    assert_eq!(s.fans as usize, nfans, "the converter's fans are the writer's");
    // LOD 10+ with sculpt quads: one tessellation metric for the whole patch (the bake's kind 3)
    if lod >= 10 && solid.iter().any(|&x| x != 0) {
        let m0 = &a.quad_infos[20..24]; // STerrainPatchQuadInfo: the metric is the last f32
        assert!((0..a.nquads as usize).all(|r| &a.quad_infos[24 * r + 20..24 * r + 24] == m0), "one metric for a sculpted LOD {lod} patch");
    }
    // the same through the C ABIs, as the game DLL calls them: pm_convert with the kernel's s3d_solve_texels and s3d_ground_texels
    unsafe {
        use jc3_patchmesh::capi::{pm_convert, pm_free, PmIn, PmOut, PM_ABI};
        let pin = PmIn {
            abi: PM_ABI, lod: lod as i32, px, pz, ox, oz, bbox_xz: [ox, oz, ox + size, oz + size], pos: pos.as_ptr(), nrm: nrm.as_ptr(), mat: std::ptr::null(),
            nverts: (pos.len() / 3) as u32, quads: quads.as_ptr(), nquads: (quads.len() / 4) as u32, tris: std::ptr::null(), ntris: 0, default_mat: 5,
            template_: std::ptr::null(), template_len: 0, margin: 0.0, skirt_sides: 0, skirt_pad: 0, skirt_depth: 3.0, skirt_lip: 0.03,
            quad_tiles: tiles.as_ptr(), quad_solid: solid.as_ptr(),
            solve_fn: Some(std::mem::transmute::<_, jc3_patchmesh::capi::PmSolveFn>(jc3_sculpt3d::capi::s3d_solve_texels as unsafe extern "C" fn(_, _, _, _, _, _, _, _, _) -> _)),
            solve_user: v as *const Volume as *mut std::ffi::c_void,
            ground_fn: Some(std::mem::transmute::<_, jc3_patchmesh::capi::PmGroundFn>(jc3_sculpt3d::capi::s3d_ground_texels as unsafe extern "C" fn(_, _, _, _, _, _, _, _, _, _) -> _)),
            old_xz: std::ptr::null(),
            old_word: std::ptr::null(),
            n_old: 0,
            bare: std::ptr::null(),
            old_yn: std::ptr::null(),
        };
        let mut o: *mut PmOut = std::ptr::null_mut();
        let t = Instant::now();
        assert_eq!(pm_convert(&pin, &mut o), 0);
        let ms_c = t.elapsed().as_secs_f64() * 1e3;
        let oo = &*o;
        let disp = std::slice::from_raw_parts(oo.disp, (oo.aw * oo.ah) as usize);
        let normal = std::slice::from_raw_parts(oo.normal, (oo.aw * oo.ah) as usize);
        assert!(disp == &a.disp[..], "the C path's displacement differs from the Rust path's");
        assert!(normal == &a.normal[..], "the C path's normals differ from the Rust path's");
        let colour = std::slice::from_raw_parts(oo.color, (oo.mw * oo.mh) as usize);
        assert!(colour == &a.color[..], "the C path's colours differ from the Rust path's");
        eprintln!("  C ABI (pm_convert + the kernel's solve and ground on the volume's pool): identical, {ms_c:.1} ms (solve {:.1} ms, ground {:.1} ms)", oo.solve_ms, oo.ground_ms);
        pm_free(o);
    }
    assert_eq!(n[0], s.solved_texels as usize);
    assert_eq!(n[1], s.ground_texels as usize);
    assert_eq!(plain.nquads, a.nquads);
    assert!(worse[0] == 0 && worse[1] == 0, "texels differ from the writer by more than one raw unit");
}

/// The frozen inputs (preview.json, the sculpt log) of the zoo-lod10 set, or None (no corpus on this PC: the test says so and passes).
fn set_inputs() -> Option<(std::path::PathBuf, String)> {
    let d = ws().join("build/opt/oracle/zoo-lod10/in");
    let prev = d.join("live/preview.json");
    let log = std::fs::read_to_string(d.join("sculpt3d.jsonl")).ok();
    match (prev.exists(), log) {
        (true, Some(log)) => Some((prev, log)),
        _ => {
            eprintln!("no corpus (build/opt/oracle/zoo-lod10/in/live): nothing to compare");
            None
        }
    }
}

#[test]
fn live_eq_baked() {
    let Some((prev, log)) = set_inputs() else { return };
    let (v, o) = volume(&prev, &log);
    let mut flat = [0f32; 4];
    let h = jc3_sculpt3d::preview::ground_sampler(&v, &mut flat).unwrap();
    let params = jc3_mesher::MeshParams::new(o.budget, o.tol, jc3_mesher::Diagonal::Best, jc3_mesher::Directions::Vertical, o.tan_from, o.tan_to);
    let b = jc3_core::solid::Solid::bounds(&v).unwrap();
    let cell = |w: f64| ((w + 16384.0) / 512.0).floor() as i32;
    // the sculpted patches and their neighbours (the ground quads matter most at a seam)
    for px in cell(b[0]) - 1..=cell(b[3]) + 1 {
        for pz in cell(b[2]) - 1..=cell(b[5]) + 1 {
            let (ox, oz) = (-16384.0 + px as f64 * 512.0, -16384.0 + pz as f64 * 512.0);
            let cm = jc3_mesher::patch_mesh(&h, &jc3_mesher::Patch::new(9, px, pz, ox, oz), &params).unwrap();
            check_patch(&v, &h, &cm);
        }
    }
}

#[test]
fn live_eq_baked_lod10() {
    let Some((prev, log)) = set_inputs() else { return };
    let (v, o) = volume(&prev, &log);
    assert!(v.colour10.is_some(), "the frozen preview has the LOD 10 colour grid");
    let mut flat = [0f32; 4];
    let h = jc3_sculpt3d::preview::ground_sampler(&v, &mut flat).unwrap();
    // the LOD 10 patch of the e48 sculpt: 10_06_22 (x -10240..-9216, z 6144..7168)
    let (px, pz, ox, oz) = (6, 22, -10240.0, 6144.0);
    let pm = jc3_sculpt3d::preview::patch_preview(&v, 10, px, pz, ox, oz, &o).expect("the live LOD 10 preview");
    // the preview's mesh IS the bake's kind-3 mesh with the bake's kind-3 values (the volume's LOD 10 grid)
    let p10 = jc3_mesher::MeshParams::new(o.budget, o.tol, jc3_mesher::Diagonal::Best, jc3_mesher::Directions::Vertical, o.tan_from, o.tan_to);
    let cm = jc3_mesher::far_mesh(&h, &jc3_mesher::Patch::new(10, px, pz, ox, oz), &p10, v.lod10_grid).unwrap().unwrap();
    assert_eq!(pm.quads, cm.quads.iter().map(|q| q.v).collect::<Vec<_>>(), "preview quads");
    assert_eq!(pm.tiles, cm.quads.iter().map(|q| q.tile).collect::<Vec<_>>(), "preview tiles");
    assert_eq!(pm.dirs, cm.verts.iter().map(|q| q.dir).collect::<Vec<_>>(), "preview directions");
    let solid = cm.solid.iter().filter(|&&s| s).count();
    assert!(solid > 0, "the e48 sculpt's quads are in the LOD 10 mesh");
    eprintln!("10_{px}_{pz}: live preview = kind-3 mesh: {} quads, {solid} on the sculpt, grid {}", cm.quads.len(), v.lod10_grid);
    check_patch(&v, &h, &cm);
}
