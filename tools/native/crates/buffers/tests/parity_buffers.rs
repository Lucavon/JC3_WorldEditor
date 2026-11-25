//! The patch buffers against the seam dumps of tools/native/parity/dump_buffers.py: every `write_mesh` (adaptive LOD 9) and `build_patch` (grid, LOD 9 to 12) call
//! of the 7 oracle sets, fan quads and ladder attempts included. The layout (rank, atlas place, groups, triangle starts, fan centres), the six buffers raw and
//! as zlib level 9 bytes, the sizes, the bounding box and the cull buckets are compared byte for byte; the attempts the reference refused are refused by an
//! error, and the attempts it failed elsewhere are not refused by this crate's layout.

mod common;

use jc3_buffers::{assemble, plan_adaptive, plan_grid, FanKind, FanVertex, GridMesh, Layout, Params, PatchOut, QuadOut};
use jc3_core::seam::Case;
use jc3_core::{ControlMesh, ControlQuad, ControlVertex, KernelError};

const NAMES: [&str; 6] = ["Indices", "Vertices", "Vertices2", "QuadInfos", "TriangleIndices", "GroupTriIndices"];

fn u32s(v: &[i32]) -> Vec<u32> {
    v.iter().map(|&x| x as u32).collect()
}

fn params(c: &Case) -> Params {
    let w: Vec<f64> = c.meta["world_box"].as_array().unwrap().iter().map(|v| v.as_f64().unwrap()).collect();
    Params::reference([w[0], w[1], w[2], w[3]])
}

fn control_mesh(c: &Case) -> ControlMesh {
    let verts = c.array::<i32>("verts").data;
    let vdir = c.array::<i8>("vdir").data;
    let nv = verts.len() / 3;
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
        verts: (0..nv).map(|i| ControlVertex { xr: verts[3 * i], yr: verts[3 * i + 1], zr: verts[3 * i + 2], dir: [vdir[3 * i], vdir[3 * i + 1], vdir[3 * i + 2]] }).collect(),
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

fn polys(has: &[u8], off: &[i32], vals: &[i32]) -> Vec<Vec<FanVertex>> {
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

fn quad_outs(c: &Case) -> Vec<QuadOut> {
    let sphere = c.array::<u32>("sphere").data;
    let qbox = c.array::<i64>("qbox").data;
    (0..sphere.len()).map(|k| QuadOut { sphere: sphere[k], qbox: qbox[6 * k..6 * k + 6].try_into().unwrap() }).collect()
}

/// The part both kinds share: the six buffers raw and compressed, the sizes, the bounding box, the buckets, the triangle ids.
fn compare_buffers(r: &mut common::Report, what: &str, c: &Case, l: &Layout, p: &Params) {
    let out = match assemble(l, &PatchOut { quads: &quad_outs(c), ylo: c.num("ylo"), yhi: c.num("yhi") }, p) {
        Ok(o) => o,
        Err(e) => {
            r.failures.push(format!("{what}: assemble refused: {e}"));
            return;
        }
    };
    let raw = out.raw();
    let z = out.compressed();
    for (i, n) in NAMES.iter().enumerate() {
        r.bytes(&format!("{what} {n}"), &raw[i], &c.array::<u8>(&format!("o_{n}")).data);
        r.bytes(&format!("{what} {n} zlib"), &z[i], &c.array::<u8>(&format!("z_{n}")).data);
    }
    let s = out.sizes();
    let want = |k: &str| c.meta["sizes"][k].as_u64().unwrap() as usize;
    r.eq(
        &format!("{what} sizes"),
        &[s.index_type_size as usize, s.index, s.vertex, s.vertex2, s.quad_infos, s.triangle_indices, s.group_tri_indices],
        &[
            want("IndexTypeSize"),
            want("UncompressedIndexSize"),
            want("UncompressedVertexSize"),
            want("UncompressedVertexSize2"),
            want("UncompressedQuadInfosSize"),
            want("UncompressedTriangleIndicesSize"),
            want("UncompressedGroupTriIndicesSize"),
        ],
    );
    r.bits(&format!("{what} BoundingBox"), &out.bounding_box, &c.array::<f64>("o_bbox").data);
    r.eq(&format!("{what} bucket starts"), &out.buckets.iter().map(|b| b.start as i32).collect::<Vec<_>>(), &c.array::<i32>("o_bk_start").data);
    r.eq(&format!("{what} bucket counts"), &out.buckets.iter().map(|b| b.count as i32).collect::<Vec<_>>(), &c.array::<i32>("o_bk_count").data);
    let f = |g: &dyn Fn(&jc3_buffers::Bucket) -> [i64; 3]| out.buckets.iter().flat_map(|b| g(b).map(|v| v as f64)).collect::<Vec<f64>>();
    r.bits(&format!("{what} bucket AABBMin"), &f(&|b| b.lo), &c.array::<f64>("o_bk_lo").data);
    r.bits(&format!("{what} bucket AABBMax"), &f(&|b| b.hi), &c.array::<f64>("o_bk_hi").data);
    r.eq(&format!("{what} QuadBuffer"), &out.quad_buffer.iter().map(|&v| v as i32).collect::<Vec<_>>(), &c.array::<i32>("o_quad_buffer").data);
    if c.has("x_tri_ids") {
        r.eq(&format!("{what} tri_ids"), &out.tri_ids, &c.array::<u32>("x_tri_ids").data);
    }
}

fn refused(e: &KernelError) -> bool {
    matches!(e, KernelError::Refused(_))
}

#[derive(Default)]
struct Stats {
    adaptive: usize,
    grid: usize,
    fan_quads: usize,
    fan_patches: usize,
    pairs: usize,
    budget_cut: usize,
    budget_cut_corpus: usize,
    synthetic: usize,
    split_grids: usize,
    fine_tiles: usize,
    refusals: usize,
    layouts: usize,
    not_mine: usize,
    quads: usize,
}

/// The layout locals of `write_mesh`: compared whether or not the loop after them succeeded.
fn compare_layout(r: &mut common::Report, what: &str, c: &Case, l: &Layout, pin: &[Vec<FanVertex>], cm: &ControlMesh) {
    r.eq(&format!("{what} order"), &l.order, &u32s(&c.array::<i32>("x_order").data));
    r.eq(&format!("{what} rank"), &l.rank, &u32s(&c.array::<i32>("x_rank").data));
    r.bits(&format!("{what} metric"), &l.metrics, &c.array::<f64>("x_metric").data);
    r.eq(&format!("{what} ntri_q"), &l.ntri_q, &u32s(&c.array::<i32>("x_ntri_q").data));
    r.eq(&format!("{what} tstart"), &l.tstart, &u32s(&c.array::<i32>("x_tstart").data));
    r.eq(&format!("{what} place"), &l.place.iter().flatten().map(|&v| v as i32).collect::<Vec<_>>(), &c.array::<i32>("x_place").data);
    r.eq(&format!("{what} local"), &l.local.iter().flat_map(|&(g, b)| [g as i32, b as i32]).collect::<Vec<_>>(), &c.array::<i32>("x_local").data);
    r.eq(&format!("{what} gstart"), &l.gstart, &u32s(&c.array::<i32>("x_gstart").data));
    r.eq(&format!("{what} polys after the budget"), &l.polys, &polys(&c.array::<u8>("x_has").data, &c.array::<i32>("x_poly_off").data, &c.array::<i32>("x_polys").data));
    r.eq(&format!("{what} TriangleIndices"), &l.ti, &c.array::<u32>("x_ti").data);
    r.ok(&format!("{what} atlas height"), l.ah as f64 == c.num("ah"), || format!("got {}, want {}", l.ah, c.num("ah")));
    if c.has("x_ext") {
        let ext: Vec<i32> = l.ext.iter().flat_map(|e| [e.x as i32, e.y as i32, e.z as i32, e.dir[0] as i32, e.dir[1] as i32, e.dir[2] as i32]).collect();
        r.eq(&format!("{what} fan centres"), &ext, &c.array::<i32>("x_ext").data);
    }
    let _ = (pin, cm);
}

fn adaptive(r: &mut common::Report, c: &Case, st: &mut Stats) {
    let corpus = c.meta["set"].as_str() != Some("layout");
    let what = common::name(c);
    let cm = control_mesh(c);
    let p = params(c);
    let pin = polys(&c.array::<u8>("poly_has").data, &c.array::<i32>("poly_off").data, &c.array::<i32>("polys").data);
    let plan = plan_adaptive(&cm, &pin, &p);
    st.adaptive += 1;
    st.quads += cm.quads.len();
    let count = |st: &mut Stats, l: &Layout| {
        let fans = l.polys.iter().filter(|f| !f.is_empty()).count();
        let cut = pin.iter().zip(&l.polys).filter(|(a, b)| !a.is_empty() && b.is_empty()).count();
        if corpus {
            st.fan_quads += fans;
            st.fan_patches += (fans > 0) as usize;
            st.pairs += cm.groups.iter().filter(|g| g.1.is_some()).count();
            st.budget_cut_corpus += cut;
        } else {
            st.budget_cut += cut;
        }
    };
    if !c.meta["error"].is_null() {
        let mine = c.meta["mine"].as_bool().unwrap();
        let has_loop = c.meta["has_loop"].as_bool().unwrap();
        match (&plan, mine) {
            (Err(e), true) if refused(e) => st.refusals += 1,
            (Err(e), false) => r.failures.push(format!("{what}: refused a patch the reference refused elsewhere ({}): {e}", c.meta["error"])),
            (Ok(l), true) if has_loop => match assemble(l, &PatchOut { quads: &quad_outs(c), ylo: c.num("ylo"), yhi: c.num("yhi") }, &p) {
                Err(e) if refused(&e) => st.refusals += 1,
                _ => r.failures.push(format!("{what}: not refused, the reference said: {}", c.meta["error"])),
            },
            (Ok(l), false) => {
                st.not_mine += 1;
                if c.meta["has_layout"].as_bool() == Some(true) {
                    compare_layout(r, &what, c, l, &pin, &cm);
                    st.layouts += 1;
                    count(st, l);
                }
            }
            _ => r.failures.push(format!("{what}: not refused, the reference said: {}", c.meta["error"])),
        }
        return;
    }
    let l = match plan {
        Ok(l) => l,
        Err(e) => {
            r.failures.push(format!("{what}: plan refused: {e}"));
            return;
        }
    };
    compare_layout(r, &what, c, &l, &pin, &cm);
    compare_buffers(r, &what, c, &l, &p);
    count(st, &l);
}

fn grid(r: &mut common::Report, c: &Case, st: &mut Stats) {
    let what = common::name(c);
    let p = params(c);
    let raws = c.array::<i32>("raws").data;
    let yraw = c.array::<i32>("yraw").data;
    let q3 = c.array::<i32>("quads").data;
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
    let plan = plan_grid(&m, &p);
    st.grid += 1;
    st.quads += quads.len();
    if !c.meta["error"].is_null() {
        let mine = c.meta["mine"].as_bool().unwrap();
        let has_loop = c.meta["has_loop"].as_bool().unwrap();
        match (&plan, mine) {
            (Err(e), true) if refused(e) => st.refusals += 1,
            (Err(e), false) => r.failures.push(format!("{what}: refused a patch the reference refused elsewhere ({}): {e}", c.meta["error"])),
            (Ok(l), true) if has_loop => match assemble(l, &PatchOut { quads: &quad_outs(c), ylo: c.num("ylo"), yhi: c.num("yhi") }, &p) {
                Err(e) if refused(&e) => st.refusals += 1,
                _ => r.failures.push(format!("{what}: not refused, the reference said: {}", c.meta["error"])),
            },
            (Ok(_), false) => st.not_mine += 1,
            _ => r.failures.push(format!("{what}: not refused, the reference said: {}", c.meta["error"])),
        }
        return;
    }
    let l = match plan {
        Ok(l) => l,
        Err(e) => {
            r.failures.push(format!("{what}: plan refused: {e}"));
            return;
        }
    };
    r.eq(&format!("{what} order"), &l.order, &u32s(&c.array::<i32>("x_order").data));
    r.bits(&format!("{what} metric"), &l.metrics, &c.array::<f64>("x_metric").data);
    let place: Vec<i32> = (0..quads.len()).flat_map(|k| [l.place[k][0] as i32, l.place[k][1] as i32, l.tile[k] as i32]).collect();
    r.eq(&format!("{what} place and tile"), &place, &c.array::<i32>("x_place").data);
    r.ok(&format!("{what} atlas height"), l.ah as f64 == c.num("ah"), || format!("got {}, want {}", l.ah, c.num("ah")));
    r.ok(&format!("{what} vertices"), l.verts2.len() == c.array::<i32>("x_used").data.len() / 2, || format!("{} vertices", l.verts2.len()));
    compare_buffers(r, &what, c, &l, &p);
    st.split_grids += (m.f == 2) as usize;
    st.fine_tiles += (m.ftile != 17) as usize * (m.f == 2) as usize;
}

#[test]
fn every_dumped_patch_is_byte_equal() {
    let files = common::cases(|n| !n.starts_with("tree_") && !n.starts_with("coll_") && n != "template.seam");
    if files.is_empty() {
        eprintln!("no seam dumps: run tools/native/parity/dump_buffers.py corpus (nothing compared)");
        return;
    }
    let mut r = common::Report::default();
    let mut st = Stats::default();
    let mut per_set: std::collections::BTreeMap<String, usize> = Default::default();
    for f in &files {
        let c = Case::open(f).unwrap();
        *per_set.entry(c.meta["set"].as_str().unwrap().to_string()).or_default() += 1;
        st.synthetic += (c.meta["set"].as_str() == Some("layout")) as usize;
        match c.meta["kind"].as_str().unwrap() {
            "adaptive" => adaptive(&mut r, &c, &mut st),
            _ => grid(&mut r, &c, &mut st),
        }
    }
    eprintln!(
        "{} cases = {} corpus patch writes + {} synthetic layouts: {} adaptive writes ({} fan quads in {} patches, {} fans cut back by the 256-triangle budget in the corpus and {} in the synthetic layouts, {} two-quad groups), {} grid writes ({} with split cells, {} of them with 9-texel fine tiles); {} quads in all; {} refusals matched, {} other failures of the reference not refused here ({} of them with their layout compared); per set {:?}",
        files.len(),
        files.len() - st.synthetic,
        st.synthetic,
        st.adaptive,
        st.fan_quads,
        st.fan_patches,
        st.budget_cut_corpus,
        st.budget_cut,
        st.pairs,
        st.grid,
        st.split_grids,
        st.fine_tiles,
        st.quads,
        st.refusals,
        st.not_mine,
        st.layouts,
        per_set
    );
    r.finish("buffers", files.len());
}
