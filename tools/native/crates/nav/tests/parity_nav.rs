//! The navmesh pipeline against the seam dumps of tools/native/parity/dump_nav.py (recorded from the frozen reference), bit by bit, per tile:
//!
//! * `heights`   the H sampler over a tile's grid equals the heights the reference asked for (hm_island, Europe)
//! * `polys`     `terrain_polys` from those heights: vertices, polygons, grid quads, and the phase-1 existence bit
//! * `tile`      `make_tile` + `build`: the tile file, and the face tree on its own
//! * `world`     `build_world` over the set: which tiles exist, their neighbour lists, every file, with 1 and 8 threads
//! * `synth`     dense footprints, cliff folds, a vanilla merge, a coarse step and a raised floor
//! * `cuts`      `subtract_rects` on random triangles and rectangles, keys included
//!
//! A set with no dumps says so and passes (other PCs have no corpus). Refused tiles are counted and named at the end of each test.

use jc3_core::npy::NpyMap;
use jc3_core::seam::{case_files, Case};
use jc3_core::{Base, Grid, HeightSampler, KernelError};
use jc3_nav::facetree::build_face_tree;
use jc3_nav::maketile::make_tile;
use jc3_nav::polys::{rect_corners, subtract_rects, terrain_polys, Cut, Key, PolyInput, Rect, KP};
use jc3_nav::tile::{build, parse, Tile};
use jc3_nav::world::*;
use serde_json::Value;
use std::path::{Path, PathBuf};
use std::sync::Mutex;

fn workspace() -> PathBuf {
    Path::new(env!("CARGO_MANIFEST_DIR")).join("../../../..")
}

fn vanilla_dir() -> Option<PathBuf> {
    let d = workspace().join("extracted/navmesh_all");
    d.is_dir().then_some(d)
}

// ---------------------------------------------------------------- helpers

fn stem(c: &Case) -> String {
    c.path.file_stem().unwrap().to_string_lossy().into_owned()
}

fn cases(prefix: &str) -> Vec<Case> {
    case_files("nav").iter().filter(|f| f.file_stem().unwrap().to_string_lossy().starts_with(prefix)).map(|f| Case::open(f).unwrap()).collect()
}

fn tile_cases(set: &str) -> Vec<Case> {
    let p = format!("{set}_");
    cases(&p).into_iter().filter(|c| c.meta["x"].is_i64() && c.meta["set"] == set).collect()
}

fn xz(c: &Case) -> (i32, i32) {
    (c.meta["x"].as_i64().unwrap() as i32, c.meta["z"].as_i64().unwrap() as i32)
}

fn f64s(v: &Value) -> Vec<f64> {
    v.as_array().unwrap().iter().map(|x| x.as_f64().unwrap()).collect()
}

fn pairs(v: &Value) -> Vec<(i32, i32)> {
    v.as_array().unwrap().iter().map(|p| (p[0].as_i64().unwrap() as i32, p[1].as_i64().unwrap() as i32)).collect()
}

/// First difference between two float arrays by bits, or None.
fn diff_f64(what: &str, got: &[f64], want: &[f64]) -> Option<String> {
    if got.len() != want.len() {
        return Some(format!("{what}: {} values, want {}", got.len(), want.len()));
    }
    let bad: Vec<usize> = (0..got.len()).filter(|&i| got[i].to_bits() != want[i].to_bits()).collect();
    bad.first().map(|&i| format!("{what}: {} of {} differ, first [{i}]: got {:?}, want {:?}", bad.len(), got.len(), got[i], want[i]))
}

fn diff_eq<T: PartialEq + std::fmt::Debug>(what: &str, got: &[T], want: &[T]) -> Option<String> {
    if got.len() != want.len() {
        return Some(format!("{what}: {} entries, want {}", got.len(), want.len()));
    }
    got.iter().zip(want).position(|(a, b)| a != b).map(|i| format!("{what}: first [{i}]: got {:?}, want {:?}", got[i], want[i]))
}

/// Where two tile files differ: the first differing byte, and the first differing field of the parsed tiles.
fn describe(got: &[u8], want: &[u8]) -> String {
    let first = got.iter().zip(want).position(|(a, b)| a != b).unwrap_or(got.len().min(want.len()));
    let mut s = format!("tile bytes differ (len {} vs {}, first byte {first:#x})", got.len(), want.len());
    if let (Ok(a), Ok(b)) = (parse(got), parse(want)) {
        let mut out: Vec<String> = Vec::new();
        out.extend(diff_eq("faces", &a.mesh.faces, &b.mesh.faces));
        out.extend(diff_eq("edges", &a.mesh.edges, &b.mesh.edges));
        out.extend(diff_eq("vertices", &a.mesh.vertices, &b.mesh.vertices));
        out.extend(diff_eq("face_data", &a.mesh.face_data, &b.mesh.face_data));
        out.extend(diff_eq("streaming_sets", &a.mesh.streaming_sets, &b.mesh.streaming_sets));
        out.extend(diff_eq("aabb", &a.mesh.aabb, &b.mesh.aabb));
        if let (Some(ga), Some(gb)) = (&a.graph, &b.graph) {
            out.extend(diff_eq("graph positions", &ga.positions, &gb.positions));
            out.extend(diff_eq("graph nodes", &ga.nodes, &gb.nodes));
            out.extend(diff_eq("graph edges", &ga.edges, &gb.edges));
        }
        out.extend(diff_eq("tree nodes", &a.tree.nodes, &b.tree.nodes));
        out.extend(diff_eq("tree domain", &a.tree.domain, &b.tree.domain));
        s += &format!("; first differing field: {}", out.first().cloned().unwrap_or_else(|| "none (header or padding)".into()));
    }
    s
}

// ---------------------------------------------------------------- a set: sampler, parameters

enum Hm {
    Mapped(NpyMap),
    F64(Vec<f64>),
}

struct Loaded {
    hm: Hm,
    rows: usize,
    cols: usize,
    hf: Vec<f32>,
    base: Option<(Vec<f64>, usize, usize)>,
    meta: Value,
    cfg: NavConfig,
}

fn cfg_of(meta: &Value, cuts: Vec<[f64; 5]>) -> NavConfig {
    let o = f64s(&meta["origin"]);
    NavConfig {
        step: meta["step"].as_f64().unwrap(),
        max_slope: meta["max_slope"].as_f64().unwrap(),
        floor: meta["floor"].as_f64().unwrap(),
        cluster: meta["cluster"].as_i64().unwrap() as i32,
        origin: (o[0], o[1]),
        cuts,
        shapes: Vec::new(),
        vanilla_dir: if meta["vanilla_dir"].as_bool().unwrap_or(false) { vanilla_dir() } else { None },
    }
}

fn cuts_of(c: &Case) -> Vec<[f64; 5]> {
    let a = c.array::<f64>("cuts");
    a.data.chunks(5).map(|r| [r[0], r[1], r[2], r[3], r[4]]).collect()
}

fn load_set(set: &str) -> Option<Loaded> {
    let files = cases(&format!("set_{set}"));
    let c = files.first()?;
    let path = workspace().join(c.meta["heightmap"].as_str().unwrap());
    if !path.exists() {
        eprintln!("{set}: {} is missing (frozen input): nothing compared", path.display());
        return None;
    }
    let map = NpyMap::open(&path).unwrap();
    let (rows, cols) = (map.header.shape[0], map.header.shape[1]);
    let hm = if c.num("mapped") != 0.0 {
        Hm::Mapped(map)
    } else {
        // HeightmapIsland.hm = np.load(path).astype(float64)[::-1] + SEA
        let f = map.data::<f32>().unwrap();
        let sea = c.num("sea");
        let mut v = Vec::with_capacity(f.len());
        for j in 0..rows {
            for i in 0..cols {
                v.push(f[(rows - 1 - j) * cols + i] as f64 + sea);
            }
        }
        Hm::F64(v)
    };
    let base = c.has("base").then(|| {
        let b = c.array::<f64>("base");
        let (r, cc) = b.dims2();
        (b.data, r, cc)
    });
    Some(Loaded { hm, rows, cols, hf: c.array::<f32>("hf").data, base, meta: c.meta.clone(), cfg: cfg_of(&c.meta, cuts_of(c)) })
}

impl Loaded {
    fn sampler(&self) -> HeightSampler<'_> {
        let m = &self.meta;
        let grid = match &self.hm {
            Hm::Mapped(map) => Grid::F32Flipped { data: map.data::<f32>().unwrap(), rows: self.rows, cols: self.cols, sea: m["sea"].as_f64().unwrap() },
            Hm::F64(v) => Grid::F64 { data: v, rows: self.rows, cols: self.cols },
        };
        let base = match &self.base {
            Some((g, rows, cols)) => Base::Vanilla { grid: g, rows: *rows, cols: *cols },
            None => Base::Seabed,
        };
        HeightSampler {
        folds: None,
        solid: None,
        view: None,
            grid,
            x0: m["x0"].as_f64().unwrap(),
            z0: m["z0"].as_f64().unwrap(),
            w: m["w"].as_f64().unwrap(),
            d: m["d"].as_f64().unwrap(),
            fade: m["fade"].as_f64().unwrap(),
            lowers: m["lowers"].as_i64().unwrap() != 0,
            base,
            hf: &self.hf,
            maps_x: m["maps_x"].as_f64().unwrap(),
            maps_z: m["maps_z"].as_f64().unwrap(),
        }
    }
}

/// Heights replayed from a case (synthetic tiles have no heightmap).
struct RecordedY(Vec<f64>);

impl Heights for RecordedY {
    fn heights(&self, x: &[f64], _z: &[f64], out: &mut [f64]) {
        assert_eq!(x.len(), self.0.len());
        out.copy_from_slice(&self.0);
    }
}

/// `buried` replayed: the first call of a tile answers with `gone0`, the second with `gone1`.
struct RecordedGone {
    arrays: [Vec<u8>; 2],
    calls: Mutex<usize>,
}

impl Buried for RecordedGone {
    fn buried(&self, cx: &[f64], _cz: &[f64]) -> Vec<u8> {
        let mut n = self.calls.lock().unwrap();
        let a = self.arrays[*n % 2].clone();
        *n += 1;
        assert_eq!(a.len(), cx.len());
        a
    }
}

// ---------------------------------------------------------------- one tile

#[derive(Default)]
struct Tally {
    tiles: usize,
    existing: usize,
    heights: usize,
    refused: Vec<String>,
    fails: Vec<String>,
}

impl Tally {
    fn fail(&mut self, label: &str, msg: Option<String>) {
        if let Some(m) = msg {
            self.fails.push(format!("{label}: {m}"));
        }
    }
}

fn poly_input<'a>(cfg: &'a NavConfig, rects: &'a [Cut], x: i32, z: i32, y: &'a [f64], gone: Option<[&'a [u8]; 2]>) -> PolyInput<'a> {
    PolyInput { step: cfg.step, max_slope: cfg.max_slope, rects, floor: cfg.floor, origin: cfg.origin, x, z, y, gone }
}

fn vanilla_tile(x: i32, z: i32) -> Option<Tile> {
    let p = vanilla_dir()?.join(format!("{x}_{z}.navmeshc"));
    parse(&std::fs::read(p).ok()?).ok()
}

/// Everything one case file records, from the heights on: polygons, the existence bit, the tile and its face tree.
fn check_case(c: &Case, cfg: &NavConfig, rects: &[Cut], sampler: Option<&dyn Heights>, t: &mut Tally) {
    let (x, z) = xz(c);
    let label = format!("{}", stem(c));
    t.tiles += 1;
    let y = c.array::<f64>("y").data;
    if let Some(h) = sampler {
        t.heights += 1;
        t.fail(&label, diff_f64("heights", &grid_heights(h, cfg, x, z), &y));
    }
    let gone = c.has("gone0").then(|| [c.array::<u8>("gone0").data, c.array::<u8>("gone1").data]);
    let inp = poly_input(cfg, rects, x, z, &y, gone.as_ref().map(|g| [&g[0][..], &g[1][..]]));
    let geo = match terrain_polys(&inp, false) {
        Ok(g) => g,
        Err(e) => {
            t.refused.push(format!("{label}: {e}"));
            return;
        }
    };
    let verts = c.array::<f64>("verts").data;
    let flat: Vec<f64> = geo.verts.iter().flatten().cloned().collect();
    t.fail(&label, diff_f64("terrain_polys vertices", &flat, &verts));
    t.fail(&label, diff_eq("polygon starts", &geo.polys.start, &c.array::<u32>("poly_start").data));
    t.fail(&label, diff_eq("polygon indices", &geo.polys.idx, &c.array::<u32>("poly_idx").data));
    let q: Vec<i32> = geo.quad_of.iter().flat_map(|&(i, j)| [i, j]).collect();
    t.fail(&label, diff_eq("grid quads", &q, &c.array::<i32>("quad_of").data));
    let exists = c.meta["exists"].as_bool().unwrap();
    match terrain_polys(&inp, true) {
        Ok(g) => t.fail(&label, (!g.polys.is_empty() != exists).then(|| format!("phase 1 says {}, the reference {}", !g.polys.is_empty(), exists))),
        Err(e) => t.refused.push(format!("{label} (phase 1): {e}")),
    }
    if !exists {
        return;
    }
    t.existing += 1;
    let nb = pairs(&c.meta["nb"]);
    let van = if c.meta["vanilla"].as_bool().unwrap_or(false) {
        match vanilla_tile(x, z) {
            Some(v) => Some(v),
            None => {
                t.refused.push(format!("{label}: the vanilla tile is not on this PC (merge not compared)"));
                return;
            }
        }
    } else {
        None
    };
    let tile = match make_tile(x, z, &geo.verts, &geo.polys, &geo.quad_of, cfg.cluster, &nb, van.as_ref()) {
        Ok(t) => t,
        Err(e) => {
            t.refused.push(format!("{label}: {e}"));
            return;
        }
    };
    let want = c.array::<u8>("tile").data;
    let got = build(&tile);
    if got != want {
        t.fails.push(format!("{label}: {}", describe(&got, &want)));
    }
    // the face tree on its own, from the boxes the reference passed
    let boxes = c.array::<f64>("tree_boxes").data;
    let dom = c.array::<f64>("tree_domain").data;
    let bx: Vec<([f64; 3], [f64; 3])> = boxes.chunks(6).map(|b| ([b[0], b[1], b[2]], [b[3], b[4], b[5]])).collect();
    let nodes = build_face_tree(&bx, &([dom[0], dom[1], dom[2]], [dom[3], dom[4], dom[5]]));
    t.fail(&label, diff_eq("face tree nodes", &nodes, &c.array::<u8>("tree_nodes").data));
}

fn report(what: &str, t: &Tally) {
    eprintln!("{what}: {} tiles ({} with terrain), heights compared on {}, {} refused, {} differences", t.tiles, t.existing, t.heights, t.refused.len(), t.fails.len());
    for r in &t.refused {
        eprintln!("  refused: {r}");
    }
    for f in t.fails.iter().take(20) {
        eprintln!("  DIFFERS: {f}");
    }
    assert!(t.fails.is_empty(), "{what}: {} differences, first: {}", t.fails.len(), t.fails[0]);
}

// ---------------------------------------------------------------- the real sets

fn check_set(set: &str) {
    let tiles = tile_cases(set);
    let Some(l) = load_set(set) else {
        eprintln!("no seam dumps for {set}: run tools/native/parity/dump_nav.py {set} (nothing compared)");
        return;
    };
    if tiles.is_empty() {
        eprintln!("no seam dumps for {set}: run tools/native/parity/dump_nav.py {set} (nothing compared)");
        return;
    }
    let rects = l.cfg.rects();
    let s = l.sampler();
    let mut t = Tally::default();
    for c in &tiles {
        check_case(c, &l.cfg, &rects, Some(&s), &mut t);
    }
    report(set, &t);
}

#[test]
fn hm_island_tiles_are_bit_equal() {
    check_set("hm_island");
}

#[test]
fn europe_tiles_are_bit_equal() {
    check_set("europe");
}

fn check_world(set: &str) {
    let w = cases(&format!("world_{set}"));
    let Some(wc) = w.first() else {
        eprintln!("no world dump for {set}: nothing compared");
        return;
    };
    let Some(l) = load_set(set) else { return };
    let s = l.sampler();
    let tiles = pairs(&wc.meta["tiles"]);
    let order = pairs(&wc.meta["order"]);
    let tcs = tile_cases(set);
    let mut outs = Vec::new();
    for jobs in [1usize, 3, 8] {
        let t0 = std::time::Instant::now();
        let out = build_world(&l.cfg, &s, Cliffs::None, &tiles, jobs).unwrap_or_else(|e| panic!("{set}: {e}"));
        eprintln!("{set}: build_world over {} tiles with {jobs} thread(s): {:.2} s wall", tiles.len(), t0.elapsed().as_secs_f64());
        let got_order: Vec<(i32, i32)> = out.files.iter().map(|f| (f.x, f.z)).collect();
        assert_eq!(got_order, order, "{set}: which tiles exist / phase 2 order");
        let lines: Vec<String> = wc.meta["lines"].as_array().unwrap().iter().map(|v| v.as_str().unwrap().to_string()).collect();
        for (f, want) in out.files.iter().zip(&lines) {
            assert_eq!(&f.line, want, "{set}: log line of {}", f.name());
        }
        assert_eq!(out.vanilla_only, pairs(&wc.meta["vanilla_only"]), "{set}: vanilla-only tiles");
        for f in &out.files {
            let c = tcs.iter().find(|c| xz(c) == (f.x, f.z)).unwrap();
            let want = c.array::<u8>("tile").data;
            assert!(f.data == want, "{set} {}: {}", f.name(), describe(&f.data, &want));
        }
        if let (Ok(dir), 1) = (std::env::var("NAV_WRITE"), jobs) {
            // the files, for tools/bench/navdiff.py: NAV_WRITE=<dir> writes <dir>/<set>/<x>_<z>.navmeshc
            let d = Path::new(&dir).join(set);
            std::fs::create_dir_all(&d).unwrap();
            for f in &out.files {
                std::fs::write(d.join(f.name()), &f.data).unwrap();
            }
        }
        outs.push(out);
    }
    for o in &outs[1..] {
        for (a, b) in outs[0].files.iter().zip(&o.files) {
            assert!(a.data == b.data && a.line == b.line, "{set}: {} differs between thread counts", a.name());
        }
    }
    eprintln!("{set}: {} files equal the reference and are identical with 1, 3 and 8 threads", outs[0].files.len());
}

#[test]
fn hm_island_world_is_bit_equal_and_thread_independent() {
    check_world("hm_island");
}

#[test]
fn europe_world_is_bit_equal_and_thread_independent() {
    check_world("europe");
}

// ---------------------------------------------------------------- synthetic tiles

#[test]
fn synthetic_tiles_are_bit_equal() {
    let cs = cases("synth_");
    if cs.is_empty() {
        eprintln!("no seam dumps: run tools/native/parity/dump_nav.py synth (nothing compared)");
        return;
    }
    let mut t = Tally::default();
    for c in &cs {
        let cfg = cfg_of(&c.meta, cuts_of(c));
        let rects = cfg.rects();
        let (x, z) = xz(c);
        let y = c.array::<f64>("y").data;
        let h = RecordedY(y);
        check_case(c, &cfg, &rects, None, &mut t);
        // the entry points a caller uses: phase 1, then phase 2 with the neighbours of the case
        let gone = c.has("gone0").then(|| RecordedGone { arrays: [c.array::<u8>("gone0").data, c.array::<u8>("gone1").data], calls: Mutex::new(0) });
        let cliffs = gone.as_ref().map_or(Cliffs::None, |g| Cliffs::Field(g));
        let label = stem(c);
        match tile_exists(&cfg, &rects, &h, cliffs, x, z) {
            Ok(b) => t.fail(&label, (b != c.meta["exists"].as_bool().unwrap()).then(|| "tile_exists".to_string())),
            Err(e) => t.refused.push(format!("{label}: {e}")),
        }
        if c.meta["exists"].as_bool().unwrap() {
            let van_ok = !c.meta["vanilla"].as_bool().unwrap_or(false) || vanilla_dir().is_some();
            if van_ok {
                match tile_write(&cfg, &rects, &h, cliffs, x, z, &pairs(&c.meta["nb"])) {
                    Ok(out) => {
                        let want = c.array::<u8>("tile").data;
                        if out.data != want {
                            t.fails.push(format!("{label}: tile_write: {}", describe(&out.data, &want)));
                        }
                        t.fail(&label, (out.line != c.meta["line"].as_str().unwrap()).then(|| format!("log line {:?} vs {:?}", out.line, c.meta["line"])));
                    }
                    Err(e) => t.refused.push(format!("{label}: {e}")),
                }
            }
        }
        if gone.is_some() {
            // folds without a buried field: the tile is left to Python, with an error code
            match tile_write(&cfg, &rects, &h, Cliffs::Refuse, x, z, &[]) {
                Err(KernelError::Refused(m)) => t.refused.push(format!("{label}: {m} (expected: no buried field handed over)")),
                other => t.fails.push(format!("{label}: Cliffs::Refuse gave {:?}", other.map(|o| o.line))),
            }
        }
    }
    // the refusals above are the expected ones only
    let unexpected: Vec<_> = t.refused.iter().filter(|r| !r.contains("expected: no buried field")).cloned().collect();
    report("synthetic", &t);
    assert!(unexpected.is_empty(), "unexpected refusals: {unexpected:?}");
}

// ---------------------------------------------------------------- the footprint cutter

fn rect_at(a: &[f64], i: usize) -> Rect {
    let o = i * 8;
    [[a[o], a[o + 1]], [a[o + 2], a[o + 3]], [a[o + 4], a[o + 5]], [a[o + 6], a[o + 7]]]
}

#[test]
fn subtract_rects_is_bit_equal_with_its_keys() {
    let Some(c) = cases("cuts_rand").into_iter().next() else {
        eprintln!("no seam dumps: run tools/native/parity/dump_nav.py cuts (nothing compared)");
        return;
    };
    let (tri, nr, rects, ntris, pts) =
        (c.array::<f64>("tri").data, c.array::<i32>("nr").data, c.array::<f64>("rects").data, c.array::<i32>("ntris").data, c.array::<f64>("pts").data);
    let keys: Vec<Vec<String>> = c.meta["keys"].as_array().unwrap().iter().map(|k| k.as_array().unwrap().iter().map(|s| s.as_str().unwrap().to_string()).collect()).collect();
    let (mut next, mut fails, mut cut, mut refused) = (0usize, Vec::new(), 0usize, 0usize);
    for i in 0..ntris.len() {
        let t3: [KP; 3] = std::array::from_fn(|k| (Key::G(k as i32, 0), [tri[i * 6 + 2 * k], tri[i * 6 + 2 * k + 1]]));
        let rs: Vec<Cut> = (0..nr[i] as usize).map(|r| Cut::Rect(rect_at(&rects, i * 3 + r))).collect();
        let ids: Vec<usize> = (0..rs.len()).collect();
        let res = subtract_rects(&t3, &rs, &ids);
        match (ntris[i], res) {
            (-2, Err(KernelError::Refused(_))) => refused += 1,
            (-1, Ok(None)) => {}
            (n, Ok(Some(tris))) if n >= 0 && tris.len() == n as usize => {
                cut += 1;
                for t in &tris {
                    for (k, (key, p)) in t.iter().enumerate() {
                        let w = &pts[next * 6 + 2 * k..next * 6 + 2 * k + 2];
                        if p[0].to_bits() != w[0].to_bits() || p[1].to_bits() != w[1].to_bits() {
                            fails.push(format!("case {i}: point {k} of triangle {next}: got {p:?}, want {w:?}"));
                        }
                        if key.repr() != keys[next][k] {
                            fails.push(format!("case {i}: key {k} of triangle {next}: got {}, want {}", key.repr(), keys[next][k]));
                        }
                    }
                    next += 1;
                }
            }
            (n, other) => fails.push(format!("case {i}: reference {n}, got {:?}", other.map(|o| o.map(|t| t.len())))),
        }
    }
    eprintln!("subtract_rects: {} cases, {cut} cut ({next} triangles), {refused} refused as the reference asserts, {} differences", ntris.len(), fails.len());
    assert!(fails.is_empty(), "first: {}", fails[0]);
    assert_eq!(next * 6, pts.len(), "triangles");
}

#[test]
fn rect_corners_are_bit_equal() {
    let Some(c) = cases("cuts_rand").into_iter().next() else {
        return;
    };
    if !c.has("rc_in") {
        eprintln!("cuts_rand has no rect_corners dump: re-run dump_nav.py cuts");
        return;
    }
    let (inp, out) = (c.array::<f64>("rc_in").data, c.array::<f64>("rc_out").data);
    let mut bad = 0usize;
    for i in 0..inp.len() / 5 {
        let r = &inp[i * 5..i * 5 + 5];
        let got = rect_corners([r[0], r[1], r[2], r[3], r[4]]);
        let flat: Vec<f64> = got.iter().flatten().cloned().collect();
        if let Some(m) = diff_f64("rect_corners", &flat, &out[i * 8..i * 8 + 8]) {
            if bad == 0 {
                eprintln!("first rect_corners difference: case {i}: {m}");
            }
            bad += 1;
        }
    }
    eprintln!("rect_corners: {} rectangles, {bad} differ", inp.len() / 5);
    assert_eq!(bad, 0);
}

// ---------------------------------------------------------------- CPU seconds against the reference (NAV_BENCH=1, one test thread)

extern "system" {
    fn GetCurrentProcess() -> isize;
    fn GetProcessTimes(h: isize, creation: *mut u64, exit: *mut u64, kernel: *mut u64, user: *mut u64) -> i32;
}

/// CPU seconds of this process so far (kernel + user).
fn cpu_seconds() -> f64 {
    let (mut c, mut e, mut k, mut u) = (0u64, 0u64, 0u64, 0u64);
    unsafe { GetProcessTimes(GetCurrentProcess(), &mut c, &mut e, &mut k, &mut u) };
    (k + u) as f64 * 1e-7
}

/// Python's CPU seconds were recorded in the dump (process_time around `_tile_exists` and `_tile_write` of the reference); the machine was busy, so every number
/// here is dirty and only shows the order of magnitude. Run: `NAV_BENCH=1 cargo test -p jc3-nav --test parity_nav cpu_seconds -- --nocapture --test-threads 1`.
#[test]
fn cpu_seconds_against_the_reference() {
    if std::env::var("NAV_BENCH").is_err() {
        eprintln!("NAV_BENCH is not set: no timing");
        return;
    }
    for set in ["hm_island", "europe"] {
        let (Some(l), Some(wc)) = (load_set(set), cases(&format!("world_{set}")).into_iter().next()) else { continue };
        let s = l.sampler();
        let tiles = pairs(&wc.meta["tiles"]);
        let rects = l.cfg.rects();
        // the biggest tile by the reference's own CPU time
        let tcs = tile_cases(set);
        let big = tcs.iter().filter(|c| c.meta["exists"].as_bool().unwrap()).max_by(|a, b| {
            let t = |c: &Case| c.meta["py_cpu_exists"].as_f64().unwrap() + c.meta["py_cpu_write"].as_f64().unwrap();
            t(a).partial_cmp(&t(b)).unwrap()
        });
        if let Some(c) = big {
            let (x, z) = xz(c);
            let nb = pairs(&c.meta["nb"]);
            let py = c.meta["py_cpu_exists"].as_f64().unwrap() + c.meta["py_cpu_write"].as_f64().unwrap();
            let reps = 20;
            let t0 = cpu_seconds();
            for _ in 0..reps {
                assert!(tile_exists(&l.cfg, &rects, &s, Cliffs::None, x, z).unwrap());
                tile_write(&l.cfg, &rects, &s, Cliffs::None, x, z, &nb).unwrap();
            }
            let rs = (cpu_seconds() - t0) / reps as f64;
            eprintln!("{set} one tile {x}_{z} ({}): Python {py:.3} s CPU, Rust {rs:.4} s CPU: x{:.0}", c.meta["line"].as_str().unwrap(), py / rs);
        }
        let py_total = wc.meta["py_cpu_exists"].as_f64().unwrap() + wc.meta["py_cpu_write"].as_f64().unwrap();
        for jobs in [1usize, 4, 8] {
            let mut best: Option<(f64, f64)> = None;
            for _ in 0..3 {
                let (t0, w0) = (cpu_seconds(), std::time::Instant::now());
                build_world(&l.cfg, &s, Cliffs::None, &tiles, jobs).unwrap();
                let r = (cpu_seconds() - t0, w0.elapsed().as_secs_f64());
                best = Some(best.map_or(r, |b| if r.0 < b.0 { r } else { b }));
            }
            let (cpu, wall) = best.unwrap();
            eprintln!(
                "{set} whole set, {} tiles, {jobs} thread(s): Rust {cpu:.3} s CPU, {wall:.3} s wall; Python {py_total:.1} s CPU: x{:.0} in CPU seconds",
                tiles.len(),
                py_total / cpu
            );
        }
    }
}
