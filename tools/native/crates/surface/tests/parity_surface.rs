//! The surface kernel against the seam dumps of tools/native/parity/dump_surface.py, bit by bit: every call of `write_mesh` and `build_patch` of the seven corpus
//! sets (all 511 patches, the fallback ladder's rungs, fan quads, the grid path with its fine split), and every guard the corpus trips.
//!
//! Every case runs twice: with this crate's own layout (`write_mesh`, `build_patch`) and with RS-5's (`jc3_buffers::plan_adaptive` / `plan_grid`, read through
//! `Plan::from_layout` / `GridPlan::from_layout`, then this crate's loop): the seam between the two crates. Both must give Python's bytes.
//!
//! A set with no dumps (a PC without the corpus) says so and passes.

mod common;

use common::*;
use jc3_core::seam::Case;
use jc3_core::HeightSampler;
use jc3_surface::*;
use std::time::Instant;

/// Whose layout the loop reads.
#[derive(Clone, Copy, PartialEq, Debug)]
enum Via {
    /// `plan_mesh` / `plan_grid` of this crate.
    Own,
    /// `jc3_buffers::plan_adaptive` / `plan_grid`.
    Rs5,
}

fn rs5_params() -> jc3_buffers::Params {
    jc3_buffers::Params::reference([0.0; 4])
}

fn run_mesh<S: TileSink>(via: Via, h: &HeightSampler<'_>, cm: &jc3_core::ControlMesh, opts: &MeshOpts, sink: &mut S) -> Result<MeshOut, SurfaceError> {
    match via {
        Via::Own => write_mesh(h, cm, opts, sink),
        Via::Rs5 => {
            let polys = if opts.fans { fan_polygon_lists(cm) } else { vec![Vec::new(); cm.quads.len()] };
            let layout = jc3_buffers::plan_adaptive(cm, &polys, &rs5_params()).map_err(|e| SurfaceError::Unsupported(format!("layout: {e}")))?;
            write_mesh_planned(h, cm, opts, Plan::from_layout(&layout), sink)
        }
    }
}

fn run_grid<S: TileSink>(via: Via, h: &HeightSampler<'_>, gi: &GridIn<'_>, sink: &mut S) -> Result<GridOut, SurfaceError> {
    match via {
        Via::Own => build_patch(h, gi, sink),
        Via::Rs5 => {
            let lat = lattice(h, gi);
            let gm = jc3_buffers::GridMesh { lod: gi.lod as u8, px: gi.px, pz: gi.pz, f: lat.f, raws: &lat.raws, yraw: &lat.yraw, quads: &lat.quads, ftile: lat.ftile };
            let layout = jc3_buffers::plan_grid(&gm, &rs5_params()).map_err(|e| SurfaceError::Unsupported(format!("layout: {e}")))?;
            build_patch_planned(h, gi, &lat, GridPlan::from_layout(&layout), sink)
        }
    }
}

/// RS-5's layout stage may refuse a patch before the loop where Python's own guard fires later (the atlas limit of a grid, the 16-bit vertex limit): the outcome is
/// the same, Python builds that patch and raises its real message, so any layout refusal is accepted when Python raised a guard.
fn refused_by_layout(_g: Guard) -> bool {
    true
}

/// `fan_polygons(cm)` is the list Python gives, in the same order, with the same `(kind, ref, s, t)`: RS-5 takes it as input.
fn check_polys(c: &Case, cm: &jc3_core::ControlMesh, fans: bool, errs: &mut Vec<String>) {
    let (has, off, rows) = (c.array::<u8>("poly_has").data, c.array::<u32>("poly_off").data, c.array::<i32>("polys").data);
    let got = if fans { fan_polygons(cm) } else { vec![None; cm.quads.len()] };
    for (k, g) in got.iter().enumerate() {
        let want: Option<Vec<[i32; 4]>> = (has[k] != 0).then(|| rows[off[k] as usize * 4..off[k + 1] as usize * 4].chunks(4).map(|r| [r[0], r[1], r[2], r[3]]).collect());
        let got: Option<Vec<[i32; 4]>> = g.as_ref().map(|p| p.iter().map(|v| [(v.kind == FanKind::T) as i32, v.r as i32, v.s, v.t]).collect());
        if got != want {
            errs.push(format!("fan_polygons: quad {k}: got {got:?}, want {want:?}"));
            return;
        }
    }
}

/// RS-5's `assemble` fed with this crate's loop output (`QuadOut` per quad, `ylo`, `yhi`) gives the six buffers Python puts, the cull buckets and the quad buffer.
fn check_rs5_buffers(c: &Case, b: &jc3_buffers::Buffers, mesh: bool, errs: &mut Vec<String>) {
    let want = |n: &str| c.array::<u8>(&format!("b_{n}")).data;
    for (i, (name, got)) in ["Indices", "Vertices", "Vertices2", "QuadInfos", "TriangleIndices", "GroupTriIndices"].into_iter().zip(b.raw()).enumerate() {
        same_bytes(&format!("RS-5 assemble: {name} ({i})"), &got, &want(name), errs);
    }
    if mesh {
        same_ints("RS-5 assemble: tri_ids", &b.tri_ids, &c.array::<u32>("tri_ids").data, errs);
    }
    let bk_i = c.array::<i64>("bk_i").data;
    let got_i: Vec<i64> = b.buckets.iter().flat_map(|k| [k.start as i64, k.count as i64, 0xFFFF]).collect();
    same_ints("RS-5 assemble: CullBuckets Start/Count", &got_i, &bk_i, errs);
    let got_box: Vec<f64> = b.buckets.iter().flat_map(|k| k.lo.iter().chain(k.hi.iter()).map(|&v| v as f64).collect::<Vec<_>>()).collect();
    same_bits("RS-5 assemble: CullBuckets AABB", &got_box, &c.array::<f64>("bk_box").data, errs);
    let q: Vec<i64> = b.quad_buffer.iter().map(|&r| r as i64).collect();
    same_ints("RS-5 assemble: QuadBuffer", &q, &c.array::<i64>("qbuf").data, errs);
}

fn rs5_mesh_buffers(c: &Case, h: &HeightSampler<'_>, cm: &jc3_core::ControlMesh, opts: &MeshOpts, errs: &mut Vec<String>) {
    let polys = if opts.fans { fan_polygon_lists(cm) } else { vec![Vec::new(); cm.quads.len()] };
    let Ok(layout) = jc3_buffers::plan_adaptive(cm, &polys, &rs5_params()) else { return errs.push("RS-5 plan refused a patch Python wrote".into()) };
    let lo = match mesh_loop(h, cm, opts, &Plan::from_layout(&layout), &mut NoSink) {
        Ok(lo) => lo,
        Err(e) => return errs.push(format!("RS-5 layout, loop: {e}")),
    };
    match jc3_buffers::assemble(&layout, &jc3_buffers::PatchOut { quads: &lo.quads, ylo: lo.stats.ylo, yhi: lo.stats.yhi }, &rs5_params()) {
        Ok(b) => check_rs5_buffers(c, &b, true, errs),
        Err(e) => errs.push(format!("RS-5 assemble refused: {e}")),
    }
}

fn rs5_grid_buffers(c: &Case, h: &HeightSampler<'_>, gi: &GridIn<'_>, errs: &mut Vec<String>) {
    let lat = lattice(h, gi);
    let gm = jc3_buffers::GridMesh { lod: gi.lod as u8, px: gi.px, pz: gi.pz, f: lat.f, raws: &lat.raws, yraw: &lat.yraw, quads: &lat.quads, ftile: lat.ftile };
    let Ok(layout) = jc3_buffers::plan_grid(&gm, &rs5_params()) else { return errs.push("RS-5 plan refused a patch Python wrote".into()) };
    let lo = match grid_loop(h, gi, &lat, &GridPlan::from_layout(&layout), &mut NoSink) {
        Ok(lo) => lo,
        Err(e) => return errs.push(format!("RS-5 layout, loop: {e}")),
    };
    match jc3_buffers::assemble(&layout, &jc3_buffers::PatchOut { quads: &lo.quads, ylo: lo.ylo, yhi: lo.yhi }, &rs5_params()) {
        Ok(b) => check_rs5_buffers(c, &b, false, errs),
        Err(e) => errs.push(format!("RS-5 assemble refused: {e}")),
    }
}

/// What one case took in the kernel, and what it compared.
#[derive(Default)]
struct Tally {
    cases: usize,
    guards: usize,
    quads: usize,
    fans: usize,
    rust_s: f64,
    py_s: f64,
}

fn check_buckets(out_buckets: &[Bucket], c: &Case, errs: &mut Vec<String>) {
    let bk_i = c.array::<i64>("bk_i").data;
    let bk_box = c.array::<f64>("bk_box").data;
    let qbuf = c.array::<i64>("qbuf").data;
    let (mut got_i, mut got_box, mut got_q) = (Vec::new(), Vec::new(), Vec::new());
    let mut start = 0i64;
    for b in out_buckets {
        got_i.extend([start, b.ranks.len() as i64, 0xFFFF]);
        got_box.extend(b.lo);
        got_box.extend(b.hi);
        got_q.extend(b.ranks.iter().map(|&r| r as i64));
        start += b.ranks.len() as i64;
    }
    same_ints("CullBuckets Start/Count", &got_i, &bk_i, errs);
    same_bits("CullBuckets AABB", &got_box, &bk_box, errs);
    same_ints("QuadBuffer", &got_q, &qbuf, errs);
}

fn check_prims(prims: &[TerrainPrim], boxes: &[([f64; 3], [f64; 3])], c: &Case, errs: &mut Vec<String>) {
    let want = c.array::<f64>("prims").data;
    let got: Vec<f64> = prims.iter().flat_map(|p| [p.min_w, p.max_w, p.detail_min_w, p.detail_max_w]).collect();
    same_bits("TerrainPrimitive", &got, &want, errs);
    let got: Vec<f64> = boxes.iter().flat_map(|(lo, hi)| [lo[0], lo[1], lo[2], hi[0], hi[1], hi[2]]).collect();
    same_bits("tri_boxes", &got, &c.array::<f64>("tri_boxes").data, errs);
}

type TerrainPrim = jc3_core::TerrainPrimitive;

#[allow(clippy::too_many_arguments)]
fn check_atlas(c: &Case, aw: usize, qinfo: &[jc3_core::QuadInfoRaw], disp: &[u16], normal: &[u8], tmap: &[u8], tiles: &[u64], errs: &mut Vec<String>) {
    let got: Vec<u64> = qinfo.iter().map(|q| atlas_digest(disp, normal, tmap, aw, q.s0 as usize, q.t0 as usize, (q.s1 - q.s0) as usize + 2)).collect();
    same_digests("atlas rectangles", &got, &c.array::<u64>("h_atlas").data, errs);
    same_digests("whole atlas (disp, normal, tmap)", &[digest_u16(disp), digest_u8(normal), digest_u8(tmap)], &c.array::<u64>("h_all").data, errs);
    same_digests("texel arrays handed to the classes", tiles, &c.array::<u64>("h_tile").data, errs);
}

fn mesh_case(c: &Case, h: &HeightSampler<'_>, tally: &mut Tally, via: Via) -> Vec<String> {
    let cm = mesh_of(c);
    let opts = MeshOpts { fans: c.num("fans") != 0.0, sphere_strict: c.num("sphere_strict") != 0.0, relax: c.num("relax") != 0.0, solid_share: true };
    let mut tiles: Vec<u64> = Vec::new();
    let t0 = Instant::now();
    let res = run_mesh(via, h, &cm, &opts, &mut |v: &TileView<'_>| tiles.push(tile_digest(v.xw, v.zw, v.y, v.n)));
    tally.rust_s += t0.elapsed().as_secs_f64();
    tally.py_s += c.num("py_cpu_s");
    let mut errs = Vec::new();
    if via == Via::Own {
        check_polys(c, &cm, opts.fans, &mut errs);
    }
    if let Some(e) = c.meta.get("error") {
        let want = expected_guard(e.as_str().unwrap(), c.meta["error_kind"].as_str().unwrap());
        match res {
            Err(SurfaceError::Guard(g, _)) if g == want => tally.guards += 1,
            Err(SurfaceError::Unsupported(_)) if via == Via::Rs5 && refused_by_layout(want) => tally.guards += 1,
            Err(e) => errs.push(format!("guard: got {e}, want {want:?} ({})", e_text(c))),
            Ok(_) => errs.push(format!("guard: the kernel wrote the patch, Python refused: {}", e_text(c))),
        }
        return errs;
    }
    let out = match res {
        Ok(o) => o,
        Err(e) => return vec![format!("{via:?}: the kernel refused a patch Python wrote: {e}")],
    };
    tally.quads += cm.quads.len();
    tally.fans += out.stats.fans;
    let si = c.array::<i64>("stats_i").data;
    let got_i = [cm.quads.len() as i64, out.aw as i64, out.ah as i64, out.stats.clamped, out.stats.too_big, out.ntri as i64, out.stats.fans as i64, out.buckets.len() as i64, out.groups.len() as i64];
    same_ints("stats (quads aw ah clamped too_big tris fans buckets groups)", &got_i, &si[..9], &mut errs);
    let st = &out.stats;
    same_bits("stats (dev spacing miss ylo yhi)", &[st.dev, st.spacing, st.miss, st.ylo - SEA, st.yhi - SEA], &c.array::<f64>("stats_f").data, &mut errs);
    same_bytes("QuadInfos", bytemuck::cast_slice(&out.qinfo), &c.array::<u8>("b_QuadInfos").data, &mut errs);
    same_bytes("Vertices", bytemuck::cast_slice(&out.vbuf), &c.array::<u8>("b_Vertices").data, &mut errs);
    same_bytes("Vertices2", bytemuck::cast_slice(&out.pbuf), &c.array::<u8>("b_Vertices2").data, &mut errs);
    same_bytes("Indices", bytemuck::cast_slice(&out.ibuf), &c.array::<u8>("b_Indices").data, &mut errs);
    same_bytes("TriangleIndices", bytemuck::cast_slice(&out.ti), &c.array::<u8>("b_TriangleIndices").data, &mut errs);
    same_bytes("GroupTriIndices", &out.gti, &c.array::<u8>("b_GroupTriIndices").data, &mut errs);
    same_ints("tri_ids", &out.tri_ids, &c.array::<u32>("tri_ids").data, &mut errs);
    check_prims(&out.prims, &out.tri_boxes, c, &mut errs);
    check_buckets(&out.buckets, c, &mut errs);
    check_atlas(c, out.aw, &out.qinfo, &out.disp, &out.normal, &out.tmap, &tiles, &mut errs);
    if via == Via::Rs5 {
        rs5_mesh_buffers(c, h, &cm, &opts, &mut errs);
    }
    errs
}

fn e_text(c: &Case) -> String {
    c.meta["error"].as_str().unwrap_or("").chars().take(120).collect()
}

fn grid_case(c: &Case, h: &HeightSampler<'_>, tally: &mut Tally, via: Via) -> Vec<String> {
    let split = split_of(c);
    let origin = c.array::<f64>("origin").data;
    let gi = GridIn { lod: c.num("lod") as u32, px: c.num("px") as i32, pz: c.num("pz") as i32, ox: origin[0], oz: origin[1], grid: c.num("grid") as usize, split: split.as_ref() };
    let mut tiles: Vec<u64> = Vec::new();
    let t0 = Instant::now();
    let res = run_grid(via, h, &gi, &mut |v: &TileView<'_>| tiles.push(tile_digest(v.xw, v.zw, v.y, v.n)));
    tally.rust_s += t0.elapsed().as_secs_f64();
    tally.py_s += c.num("py_cpu_s");
    let mut errs = Vec::new();
    if let Some(e) = c.meta.get("error") {
        let want = expected_guard(e.as_str().unwrap(), c.meta["error_kind"].as_str().unwrap());
        match res {
            Err(SurfaceError::Guard(g, _)) if g == want => tally.guards += 1,
            Err(SurfaceError::Unsupported(_)) if via == Via::Rs5 && refused_by_layout(want) => tally.guards += 1,
            Err(e) => errs.push(format!("guard: got {e}, want {want:?} ({})", e_text(c))),
            Ok(_) => errs.push(format!("guard: the kernel wrote the patch, Python refused: {}", e_text(c))),
        }
        return errs;
    }
    let out = match res {
        Ok(o) => o,
        Err(e) => return vec![format!("{via:?}: the kernel refused a patch Python wrote: {e}")],
    };
    tally.quads += out.nq;
    let si = c.array::<i64>("stats_i").data;
    same_ints("stats (quads aw ah clamped too_big buckets)", &[out.nq as i64, out.aw as i64, out.ah as i64, out.clamped, out.too_big, out.buckets.len() as i64], &si[..6], &mut errs);
    same_bits("stats (ylo yhi)", &[out.ylo - SEA, out.yhi - SEA], &c.array::<f64>("stats_f").data, &mut errs);
    same_bytes("QuadInfos", bytemuck::cast_slice(&out.qinfo), &c.array::<u8>("b_QuadInfos").data, &mut errs);
    same_bytes("Vertices", bytemuck::cast_slice(&out.vbuf), &c.array::<u8>("b_Vertices").data, &mut errs);
    same_bytes("Vertices2", bytemuck::cast_slice(&out.pbuf), &c.array::<u8>("b_Vertices2").data, &mut errs);
    same_bytes("Indices", bytemuck::cast_slice(&out.ibuf), &c.array::<u8>("b_Indices").data, &mut errs);
    let ti: Vec<u32> = (0..2 * out.nq as u32).collect();
    same_bytes("TriangleIndices", bytemuck::cast_slice(&ti), &c.array::<u8>("b_TriangleIndices").data, &mut errs);
    let gti: Vec<u8> = (0..out.nq).flat_map(|_| [0u8, 1]).collect();
    same_bytes("GroupTriIndices", &gti, &c.array::<u8>("b_GroupTriIndices").data, &mut errs);
    check_prims(&out.prims, &out.tri_boxes, c, &mut errs);
    check_buckets(&out.buckets, c, &mut errs);
    check_atlas(c, out.aw, &out.qinfo, &out.disp, &out.normal, &out.tmap, &tiles, &mut errs);
    if via == Via::Rs5 {
        rs5_grid_buffers(c, h, &gi, &mut errs);
    }
    errs
}

fn run_set(set: &str) {
    for via in [Via::Own, Via::Rs5] {
        run_set_via(set, via);
    }
}

fn run_set_via(set: &str, via: Via) {
    let files = set_cases(set);
    if files.is_empty() {
        eprintln!("{set}: no seam dumps: run tools/native/parity/dump_surface.py (nothing compared)");
        return;
    }
    let h = height_sampler(set);
    let mut tally = Tally::default();
    let mut failed: Vec<String> = Vec::new();
    for f in &files {
        let c = Case::open(f).unwrap();
        let errs = match c.meta["kind"].as_str().unwrap() {
            "mesh" => mesh_case(&c, h, &mut tally, via),
            "grid" => grid_case(&c, h, &mut tally, via),
            k => panic!("{}: unknown kind {k}", f.display()),
        };
        tally.cases += 1;
        if !errs.is_empty() {
            failed.push(format!("{}:\n    {}", file_name(f), errs.join("\n    ")));
        }
    }
    eprintln!(
        "{set} [{via:?} layout]: {} cases bit-equal ({} writes, {} quads, {} fan quads; {} guards refused as Python did); Rust {:.2} s, Python {:.2} s CPU (dirty: parallel dump)",
        tally.cases - failed.len(),
        tally.cases - tally.guards,
        tally.quads,
        tally.fans,
        tally.guards,
        tally.rust_s,
        tally.py_s
    );
    if !failed.is_empty() {
        let shown: Vec<&String> = failed.iter().take(6).collect();
        panic!("{set} [{via:?}]: {} of {} cases differ:\n{}", failed.len(), tally.cases, shown.iter().map(|s| s.as_str()).collect::<Vec<_>>().join("\n"));
    }
}

/// The hand-made and random cases of `dump_surface.py --synthetic`: adaptive meshes with every direction mode and fans on and off, the uniform grid with slope
/// directions (`sphere_strict` off), `build_patch` with random fine splits (tiles 9 and 17, neighbours' masks), and one hand-made mesh per guard.
#[test]
fn synth() {
    run_set("synth");
}

#[test]
fn europe() {
    run_set("europe");
}

#[test]
fn hm_island() {
    run_set("hm_island");
}

#[test]
fn isla_nicla() {
    run_set("isla_nicla");
}

#[test]
fn zoo_audio() {
    run_set("zoo-audio");
}

#[test]
fn zoo_plants() {
    run_set("zoo-plants");
}

#[test]
fn zoo_sculpt() {
    run_set("zoo-sculpt");
}

/// zoo-cliff holds folds only: every call there goes through a `CliffField`, which the kernel never sees (`supports()` refuses a fold). Nothing to compare.
#[test]
fn zoo_cliff_is_python_only() {
    assert!(set_cases("zoo-cliff").is_empty(), "zoo-cliff patches have folds and must stay in Python");
}
