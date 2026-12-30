//! S3D on vanilla land (`build/s3d/board/b-vanilla-sculpt-plan.md`): a 3D sculpt baked into a vanilla LOD 9 patch, whose own mesh, texels and materials
//! stay everywhere else. `jc3_vanilla_fill` takes the patch's decoded arrays (as the vanilla-edit path left them), cuts a hole of whole vanilla quad groups
//! around the sculpt, fills it with `jc3_mesher::stitch` (the one mesher's quads in a box round the sculpt, a band of sliver quads to vanilla's loop),
//! writes the fill with the builder's writer (`plan_adaptive`, `mesh_loop_given`, `assemble`) and splices the two: vanilla's records stay where they
//! are (only triangle and quad numbers close up over the hole), the fill's are appended, its atlas rows go under vanilla's. The rim is never touched.

use crate::patch::{bad, slice, Worker};
use crate::{guard, whole::Done};
use jc3_buffers::{assemble, collision, plan_adaptive, uv, PatchOut};
use jc3_core::{ControlVertex, KernelError, QuadInfoRaw, VertexRaw, VertexRef};
use jc3_mesher::stitch::{self, Edge, Outer};
use jc3_mesher::{Diagonal, Directions, MeshParams, Patch};
use jc3_patch::textures::{rock_word, shaded, Consts, ProjLists};
use jc3_surface::{disp_range, fan_polygon_lists, mesh_loop, mesh_loop_given, Given, MeshOpts, NoSink, Plan, TileStore, V3};
use jc3_texel::rock;
use std::collections::{HashMap, HashSet};

/// The patch's arrays as the caller decoded them (`terrain_gen_vanilla.py`), and what the fill needs. Pointers stay the caller's for the call.
#[repr(C)]
pub struct VFillIn {
    pub px: i32,
    pub pz: i32,
    pub ox: f64,
    pub oz: f64,
    pub budget: i64,
    pub tol: f64,
    /// 0 vertical, 1 slope, 2 rim.
    pub directions: i32,
    pub _pad: i32,
    /// How far vanilla's hole reaches past the sculpt's box (m): the band's width at least.
    pub gap: f64,
    /// `Indices` widened to u32 (triangles * 3).
    pub index: *const u32,
    pub n_index: i64,
    /// `Vertices`: (Vertices2 index, u | v << 16) per record.
    pub verts: *const u32,
    pub n_verts: i64,
    /// `Vertices2`: 3 words per position.
    pub pos: *const u32,
    pub n_pos: i64,
    /// `QuadInfos`: 6 words per quad.
    pub qinfo: *const u32,
    pub n_quads: i64,
    pub tri_idx: *const u32,
    pub n_tri_idx: i64,
    /// `GroupTriIndices`, one per triangle.
    pub group_tri: *const u8,
    /// `TerrainPrimitive` as bits, 4 per triangle.
    pub prims: *const u32,
    /// Cull buckets: start, count, lo x y z, hi x y z, handle.
    pub buckets: *const i32,
    pub n_buckets: i64,
    pub qbuf: *const u16,
    pub n_qbuf: i64,
    /// `BoundingBox` (6).
    pub bbox: *const f64,
    /// Per triangle: its displaced surface's box (lo x y z, hi x y z; patch-local X / Z, world Y), for the collision.
    pub tri_boxes: *const f64,
    /// The atlas (aw x ah) and its half-resolution maps (aw / 2 x ah / 2).
    pub aw: i64,
    pub ah: i64,
    pub disp: *const u16,
    pub normal: *const u8,
    pub tmap: *const u8,
    pub duplex: *const u32,
    pub color: *const u32,
    pub baked: *const u16,
    pub indir: *const f32,
    pub indir_w: i64,
    pub indir_h: i64,
    /// The indirection value of the new rows (a slice that reads 0).
    pub indir_new: f32,
    pub _pad2: i32,
    /// The old surface's materials: world x, z per duplex texel, and its word.
    pub mat_xz: *const f64,
    pub mat_word: *const u32,
    pub n_mat: i64,
    /// The duplex word of a texel the old surface gives none, and the colour of a new texel.
    pub bare: u32,
    pub grey: u32,
    /// The rock on the sculpt's own faces and under a roof (`terrain_gen.rock_rule`: the open and the bare materials of the six forms, `jc3_texel::rock`), and what a
    /// duplex word needs: the projection type of each of the 1,024 materials, `WEIGHT_MAX`, `GRADE_K`.
    pub rule: *const i64,
    pub ptype: *const i64,
    pub weight_max: f64,
    pub grade_k: f64,
    /// The patch's displaced surface as the caller decoded it (terrain_gen_vanilla `Mesh.texels` + `surface`): per entry its atlas texel (s, t), its point
    /// (patch-local X / Z, world Y) and its triangle. The band is solved onto it (3-D ground: a cliff stays a cliff). Empty: the 2-D heightmap.
    pub surf_st: *const i32,
    pub surf_p: *const f64,
    pub surf_t: *const u32,
    pub n_surf: i64,
}

/// How far along its direction a band texel looks for vanilla's own surface (in direction units, |dir| <= 1).
const GROUND3_REACH: f64 = 40.0;
/// A texel step longer than this (m) inside one sculpt quad counts as stretched (`build/s3d/b2/vmeasure.py` measures the same).
const STRETCH_PAIR: f64 = 6.0;
/// The texel steps between T vertices on vanilla's loop edges: the strip's pieces there are 2-step (3-texel) tiles.
const TSTEP: usize = 2;

struct Out {
    parts: Vec<(&'static str, Vec<u8>)>,
}

impl Out {
    fn put<T: bytemuck::NoUninit>(&mut self, name: &'static str, v: &[T]) {
        self.parts.push((name, bytemuck::cast_slice(v).to_vec()));
    }
    /// name (16 bytes, NUL padded), length (u64), bytes; one after another.
    fn bytes(&self) -> Vec<u8> {
        let mut b = Vec::new();
        for (n, d) in &self.parts {
            let mut name = [0u8; 16];
            name[..n.len()].copy_from_slice(n.as_bytes());
            b.extend_from_slice(&name);
            b.extend_from_slice(&(d.len() as u64).to_le_bytes());
            b.extend_from_slice(d);
        }
        b
    }
}

fn refuse(m: String) -> KernelError {
    KernelError::Refused(m)
}

/// A position's identity: its raw X, Y, Z.
#[inline]
fn pkey(p: &[u32]) -> u64 {
    (p[0] as u64) | ((p[1] as u64 & 0xffff) << 32)
}

fn cvert(p: &[u32]) -> ControlVertex {
    let d = p[2].to_le_bytes();
    ControlVertex { xr: (p[0] & 0xffff) as i32, yr: (p[0] >> 16) as i32, zr: (p[1] & 0xffff) as i32, dir: [d[0] as i8, d[1] as i8, d[2] as i8] }
}

/// The fill and the splice; `Done` bytes are the `Out` parts.
pub(crate) fn run(w: &Worker, a: &VFillIn, gap: f64, step_aim: Option<f64>) -> Result<Vec<u8>, KernelError> {
    let lod = 9u32;
    let name = format!("patch 9_{}_{}", a.px, a.pz);
    let hs = unsafe { (*w.hh).sampler()? };
    let s = hs.solid.ok_or_else(|| bad("a vanilla sculpt fill without a sculpt"))?;
    let dirs = match a.directions {
        0 => Directions::Vertical,
        1 => Directions::Slope,
        2 => Directions::Rim,
        d => return Err(bad(&format!("directions {d}"))),
    };
    let patch = Patch::new(9, a.px, a.pz, a.ox, a.oz);
    let mut mp = MeshParams::new(a.budget, a.tol, Diagonal::Best, dirs, w.tan_from, w.tan_to);
    mp.step_aim = step_aim;
    let Some((cm, inner)) = stitch::sculpt_mesh_box(&hs, &patch, &mp)? else {
        let mut o = Out { parts: Vec::new() };
        o.put::<f64>("none", &[0.0]);
        return Ok(o.bytes());
    };
    // ---- vanilla's arrays
    let index = unsafe { slice(a.index, a.n_index) };
    let verts = unsafe { slice(a.verts, a.n_verts * 2) };
    let pos = unsafe { slice(a.pos, a.n_pos * 3) };
    let qinfo = unsafe { slice(a.qinfo, a.n_quads * 6) };
    let nq = a.n_quads as usize;
    let ntri = index.len() / 3;
    let tri_idx = unsafe { slice(a.tri_idx, a.n_tri_idx) };
    let _group_tri = unsafe { slice(a.group_tri, ntri as i64) }; // (the local ids are renumbered from the groups, `local_of`)
    let prims = unsafe { slice(a.prims, ntri as i64 * 4) };
    let buckets = unsafe { slice(a.buckets, a.n_buckets * 9) };
    let qbuf = unsafe { slice(a.qbuf, a.n_qbuf) };
    let bbox = unsafe { slice(a.bbox, 6) };
    let tboxes = unsafe { slice(a.tri_boxes, ntri as i64 * 6) };
    let (aw, ah) = (a.aw as usize, a.ah as usize);
    let disp = unsafe { slice(a.disp, (aw * ah) as i64) };
    let normal = unsafe { slice(a.normal, (aw * ah * 4) as i64) };
    let tmap = unsafe { slice(a.tmap, (aw * ah) as i64) };
    let (hw, hh) = (aw / 2, ah / 2);
    let duplex = unsafe { slice(a.duplex, (hw * hh) as i64) };
    let color = unsafe { slice(a.color, (hw * hh) as i64) };
    let baked = unsafe { slice(a.baked, (hw * hh) as i64) };
    let indir = unsafe { slice(a.indir, a.indir_w * a.indir_h) };
    let mat_xz = unsafe { slice(a.mat_xz, a.n_mat * 2) };
    let mat_word = unsafe { slice(a.mat_word, a.n_mat) };
    let surf_st = unsafe { slice(a.surf_st, a.n_surf * 2) };
    let surf_p = unsafe { slice(a.surf_p, a.n_surf * 3) };
    let surf_t = unsafe { slice(a.surf_t, a.n_surf) };
    if index.iter().any(|&i| i as i64 >= a.n_verts) || verts.chunks(2).any(|r| r[0] as i64 >= a.n_pos) || ntri * 3 != index.len() {
        return Err(bad("vanilla sculpt: the patch's index or vertex arrays refer past their ends"));
    }
    let (xo, xr, xd) = jc3_surface::xz_pack(lod);
    let local = |raw: u32| raw as f64 * xr / xd + xo;
    let rec_pos = |r: u32| &pos[3 * verts[2 * r as usize] as usize..3 * verts[2 * r as usize] as usize + 3];
    let tc = |r: u32| {
        let uvw = verts[2 * r as usize + 1];
        (((uvw & 0xffff) as usize * aw) >> 16, ((uvw >> 16) as usize * ah) >> 16)
    };
    // quads, groups, triangle -> quad
    let qstart: Vec<usize> = (0..nq).map(|q| (qinfo[6 * q] & 0x7f_ffff) as usize).collect();
    let qcnt: Vec<usize> = (0..nq).map(|q| (qinfo[6 * q] >> 24) as usize).collect();
    let qgs: Vec<u32> = (0..nq).map(|q| qinfo[6 * q + 1]).collect();
    let mut tri_q = vec![usize::MAX; ntri];
    for q in 0..nq {
        if qstart[q] + qcnt[q] > ntri {
            return Err(bad("vanilla sculpt: a quad's triangles run past the index buffer"));
        }
        for t in qstart[q]..qstart[q] + qcnt[q] {
            tri_q[t] = q;
        }
    }
    let mut group_of: HashMap<u32, Vec<usize>> = HashMap::new();
    for q in 0..nq {
        group_of.entry(qgs[q]).or_default().push(q);
    }
    let world = |p: &[u32]| [local(p[0] & 0xffff) + a.ox, local(p[1] & 0xffff) + a.oz];
    let qbox: Vec<[f64; 4]> = (0..nq)
        .map(|q| {
            let mut b = [f64::INFINITY, f64::INFINITY, f64::NEG_INFINITY, f64::NEG_INFINITY];
            for t in qstart[q]..qstart[q] + qcnt[q] {
                for c in 0..3 {
                    let p = world(rec_pos(index[3 * t + c]));
                    b = [b[0].min(p[0]), b[1].min(p[1]), b[2].max(p[0]), b[3].max(p[1])];
                }
            }
            b
        })
        .collect();
    let zero_area = |t: usize| {
        let p: Vec<V3> = (0..3)
            .map(|c| {
                let r = rec_pos(index[3 * t + c]);
                [r[0] as f64, r[1] as f64, r[2] as f64]
            })
            .collect();
        let (u, v) = ([p[1][0] - p[0][0], p[1][1] - p[0][1], p[1][2] - p[0][2]], [p[2][0] - p[0][0], p[2][1] - p[0][1], p[2][2] - p[0][2]]);
        let c = [u[1] * v[2] - u[2] * v[1], u[2] * v[0] - u[0] * v[2], u[0] * v[1] - u[1] * v[0]];
        c == [0.0, 0.0, 0.0]
    };
    // ---- the hole: whole groups meeting B + gap, closed to one loop without islands. (PROTOTYPE `JC3_S3D_HOLE_QUADS`, cliff-quads phase 1,
    // build/s3d/board/b2-cliff-quads-design.md: whole QUADS instead of groups; a group that keeps some quads drops the others' triangles)
    let by_quad = std::env::var_os("JC3_S3D_HOLE_QUADS").is_some();
    let join = |hole: &mut Vec<bool>, q: usize| {
        if by_quad {
            hole[q] = true;
        } else {
            for &m in &group_of[&qgs[q]] {
                hole[m] = true;
            }
        }
    };
    let g = gap;
    let reach = [inner[0] - g, inner[1] - g, inner[2] + g, inner[3] + g];
    let mut hole = vec![false; nq];
    for q in 0..nq {
        let b = qbox[q];
        if b[0] <= reach[2] && b[2] >= reach[0] && b[1] <= reach[3] && b[3] >= reach[1] {
            join(&mut hole, q);
        }
    }
    let rim = |p: &[u32]| {
        let (x, z) = (local(p[0] & 0xffff), local(p[1] & 0xffff));
        // vanilla's rim vertices sit up to ~0.2 m off the 512 m lines (09_52_15: x -0.2)
        x.abs() < 1.0 || z.abs() < 1.0 || (x - 512.0).abs() < 1.0 || (z - 512.0).abs() < 1.0
    };
    let outer_loop: Vec<u32>; // Vertices records along the loop (the hole triangles' own), in the hole's winding
    let mut rounds = 0;
    loop {
        rounds += 1;
        if rounds > 16 {
            return Err(refuse(format!("{name}: vanilla's own mesh there folds over itself (cliffs, overhangs), so the sculpt's hole does not close to one loop")));
        }
        // directed boundary edges of the hole's triangles, by position
        let mut dir: HashMap<(u64, u64), u32> = HashMap::new();
        for q in (0..nq).filter(|&q| hole[q]) {
            for t in qstart[q]..qstart[q] + qcnt[q] {
                if zero_area(t) {
                    continue;
                }
                for e in 0..3 {
                    let (ra, rb) = (index[3 * t + e], index[3 * t + (e + 1) % 3]);
                    dir.insert((pkey(rec_pos(ra)), pkey(rec_pos(rb))), ra);
                }
            }
        }
        let mut next: HashMap<u64, (u64, u32)> = HashMap::new();
        let mut pinched: HashSet<u64> = HashSet::new();
        for (&(ka, kb), &ra) in &dir {
            if !dir.contains_key(&(kb, ka)) && next.insert(ka, (kb, ra)).is_some() {
                pinched.insert(ka);
            }
        }
        if std::env::var_os("JC3_S3D_DEBUG").is_some() {
            eprintln!("{name}: hole round {rounds}: {} quads, {} boundary edges, {} pinched", hole.iter().filter(|&&h| h).count(), next.len(), pinched.len());
        }
        if !pinched.is_empty() {
            // one vertex on two loops (two hole groups meet at a corner only): the kept groups at that vertex join the hole, then again
            for q in 0..nq {
                if !hole[q] && (qstart[q]..qstart[q] + qcnt[q]).any(|t| (0..3).any(|c| pinched.contains(&pkey(rec_pos(index[3 * t + c]))))) {
                    join(&mut hole, q);
                }
            }
            continue;
        }
        let mut loops: Vec<Vec<u32>> = Vec::new();
        let mut seen: HashSet<u64> = HashSet::new();
        let mut keys: Vec<u64> = next.keys().copied().collect();
        keys.sort_unstable();
        for k0 in keys {
            if seen.contains(&k0) {
                continue;
            }
            let mut l = Vec::new();
            let mut k = k0;
            while seen.insert(k) {
                let (kn, r) = next[&k];
                l.push(r);
                k = kn;
            }
            if k != k0 {
                return Err(refuse(format!("{name}: the sculpt's hole boundary is not closed")));
            }
            loops.push(l);
        }
        let area = |l: &[u32]| {
            let p: Vec<[f64; 2]> = l.iter().map(|&r| world(rec_pos(r))).collect();
            (0..p.len()).map(|i| p[i][0] * p[(i + 1) % p.len()][1] - p[(i + 1) % p.len()][0] * p[i][1]).sum::<f64>() / 2.0
        };
        loops.sort_by(|x, y| area(y).abs().partial_cmp(&area(x).abs()).unwrap());
        if loops.is_empty() {
            return Err(refuse(format!("{name}: the sculpt's hole has no boundary")));
        }
        if loops[0].iter().any(|&r| rim(rec_pos(r))) || (0..nq).any(|q| hole[q] && (qstart[q]..qstart[q] + qcnt[q]).any(|t| (0..3).any(|c| rim(rec_pos(index[3 * t + c])))))
        {
            return Err(refuse(format!("{name}: the 3D sculpt is too close to the patch border (its hole in vanilla's mesh would reach the rim)")));
        }
        if std::env::var_os("JC3_S3D_DEBUG").is_some() {
            eprintln!("{name}: hole round {rounds}: {} loops (sizes {:?})", loops.len(), loops.iter().map(|l| l.len()).collect::<Vec<_>>());
        }
        if loops.len() == 1 {
            outer_loop = loops.swap_remove(0);
            break;
        }
        // kept islands inside the loop join the hole
        let poly: Vec<[f64; 2]> = loops[0].iter().map(|&r| world(rec_pos(r))).collect();
        let inside = |q: [f64; 2]| {
            let mut c = false;
            for i in 0..poly.len() {
                let (p0, p1) = (poly[i], poly[(i + 1) % poly.len()]);
                if (p0[1] > q[1]) != (p1[1] > q[1]) && q[0] < (p1[0] - p0[0]) * (q[1] - p0[1]) / (p1[1] - p0[1]) + p0[0] {
                    c = !c;
                }
            }
            c
        };
        for q in 0..nq {
            if !hole[q] && inside([(qbox[q][0] + qbox[q][2]) / 2.0, (qbox[q][1] + qbox[q][3]) / 2.0]) {
                join(&mut hole, q);
            }
        }
    }
    // ---- the loop's edges: steps and texels from the kept quad across
    let kept_tri: HashMap<(u64, u64), (u32, u32)> = {
        let mut m = HashMap::new();
        for q in (0..nq).filter(|&q| !hole[q]) {
            for t in qstart[q]..qstart[q] + qcnt[q] {
                for e in 0..3 {
                    let (ra, rb) = (index[3 * t + e], index[3 * t + (e + 1) % 3]);
                    m.insert((pkey(rec_pos(ra)), pkey(rec_pos(rb))), (ra, rb));
                }
            }
        }
        m
    };
    let no = outer_loop.len();
    let mut steps = Vec::with_capacity(no);
    let mut runs: Vec<Vec<(usize, usize)>> = Vec::with_capacity(no); // atlas texels from loop vertex i to i + 1
    for i in 0..no {
        let (ka, kb) = (pkey(rec_pos(outer_loop[i])), pkey(rec_pos(outer_loop[(i + 1) % no])));
        let &(rb, ra) = kept_tri.get(&(kb, ka)).ok_or_else(|| refuse(format!("{name}: a hole loop edge has no kept quad across")))?;
        let (sa, ta) = tc(ra);
        let (sb, tb) = (tc(rb).0, tc(rb).1);
        if sa != sb && ta != tb {
            return Err(refuse(format!("{name}: a hole loop edge is not on a tile edge (atlas ({sa}, {ta}) -> ({sb}, {tb}))")));
        }
        let n = sa.abs_diff(sb) + ta.abs_diff(tb);
        let run: Vec<(usize, usize)> = (0..=n)
            .map(|j| {
                let f = |x0: usize, x1: usize| if x1 >= x0 { x0 + j * (x1 - x0) / n.max(1) } else { x0 - j * (x0 - x1) / n.max(1) };
                (f(sa, sb), f(ta, tb))
            })
            .collect();
        steps.push(n as u32);
        runs.push(run);
    }
    // T vertices every `TSTEP` texel steps on each loop edge: at the edge's BASE point (A + (B - A) j / n, direction lerp(A, B)), its texel left as
    // vanilla has it, so the kept triangle split at them interpolates as before (b-vanilla-sculpt-plan.md step 7); the strip then meets 2-step runs
    let mut tverts: Vec<ControlVertex> = Vec::new(); // new Vertices2 entries (after vanilla's)
    let mut tsplit: Vec<(usize, Vec<u32>, Vec<(usize, usize)>)> = Vec::new(); // per loop edge: (i, its T entries in order A -> B, their texels)
    let mut ov: Vec<ControlVertex> = Vec::new();
    let mut ov_ent: Vec<i64> = Vec::new(); // the loop vertex's Vertices2 entry (vanilla's), or -1 - k for T vertex k
    let mut osteps: Vec<u32> = Vec::new();
    let mut oruns: Vec<Vec<(usize, usize)>> = Vec::new();
    for i in 0..no {
        let (ra, rb) = (outer_loop[i], outer_loop[(i + 1) % no]);
        ov.push(cvert(rec_pos(ra)));
        ov_ent.push(verts[2 * ra as usize] as i64);
        let n = steps[i] as usize;
        if n <= TSTEP || n % TSTEP != 0 {
            osteps.push(steps[i]);
            oruns.push(runs[i].clone());
            continue;
        }
        let (pa, pb) = (rec_pos(ra), rec_pos(rb));
        let (va, vb) = (cvert(pa), cvert(pb));
        let mut ents = Vec::new();
        let mut txs = Vec::new();
        for j in (0..n).step_by(TSTEP) {
            if j > 0 {
                let u = j as f64 / n as f64;
                let li = |a: i32, b: i32| (a as f64 + (b - a) as f64 * u).round_ties_even() as i32;
                let ld = |a: i8, b: i8| (a as f64 + (b as f64 - a as f64) * u).round_ties_even().clamp(-127.0, 127.0) as i8;
                let tv = ControlVertex { xr: li(va.xr, vb.xr), yr: li(va.yr, vb.yr), zr: li(va.zr, vb.zr), dir: [ld(va.dir[0], vb.dir[0]), ld(va.dir[1], vb.dir[1]), ld(va.dir[2], vb.dir[2])] };
                tverts.push(tv);
                ents.push(tverts.len() as u32 - 1);
                txs.push(runs[i][j]);
                ov.push(tv);
                ov_ent.push(-(tverts.len() as i64));
            }
            osteps.push(TSTEP as u32);
            oruns.push(runs[i][j..=j + TSTEP].to_vec());
        }
        tsplit.push((i, ents, txs));
    }
    let runs = oruns;
    let outer = Outer { verts: ov, steps: osteps };
    // vanilla's own surface over the hole (its texels, two triangles per 2 x 2 block of one quad): the band's 3-D ground
    let ground3 = {
        let mut at: HashMap<(i32, i32), (usize, usize)> = HashMap::new(); // texel -> (entry, quad)
        for k in 0..a.n_surf as usize {
            let t = surf_t[k] as usize;
            if let Some(&q) = tri_q.get(t) {
                if q != usize::MAX && hole[q] {
                    at.entry((surf_st[2 * k], surf_st[2 * k + 1])).or_insert((k, q));
                }
            }
        }
        let p = |k: usize| [surf_p[3 * k], surf_p[3 * k + 1], surf_p[3 * k + 2]];
        let mut tris = Vec::new();
        for (&(i, j), &(k00, q)) in &at {
            let (Some(&(k10, q10)), Some(&(k01, q01)), Some(&(k11, q11))) = (at.get(&(i + 1, j)), at.get(&(i, j + 1)), at.get(&(i + 1, j + 1))) else { continue };
            if q10 == q && q01 == q && q11 == q {
                tris.push([p(k00), p(k10), p(k11)]);
                tris.push([p(k00), p(k11), p(k01)]);
            }
        }
        if tris.is_empty() {
            None
        } else {
            Some(jc3_core::trisurf::TriSurface::new(tris))
        }
    };
    let mut ground3_hits = 0usize;
    let fill = stitch::fill(&cm, &hs, ground3.as_ref(), &outer)?;
    let _ = inner;
    // ---- the fill through the builder's writer: pass 1 solves everything onto the ground, pass 2 takes the band's texels as given
    let fcm = &fill.cm;
    let fnq = fcm.quads.len();
    // the lattice part's T-junctions (its quads may be 4 m and more) as the build writes them: fan quads; the band has none
    let mut polys = if w.fans { fan_polygon_lists(fcm) } else { vec![Vec::new(); fnq] };
    for b in &fill.band {
        polys[b.k].clear();
    }
    if std::env::var_os("JC3_S3D_NOFANSOLID").is_some() {
        for k in 0..fnq {
            if fcm.is_solid(k) {
                polys[k].clear();
            }
        }
    }
    if std::env::var_os("JC3_S3D_DEBUG").is_some() {
        let nf = (0..fnq).filter(|&k| !polys[k].is_empty()).count();
        let nfs = (0..fnq).filter(|&k| !polys[k].is_empty() && fcm.is_solid(k)).count();
        eprintln!("{name}: fan quads {nf} ({nfs} on the sculpt)");
    }
    let layout = plan_adaptive(fcm, &polys, &w.params)?;
    let plan = Plan::from_layout(&layout);
    let opts = MeshOpts { fans: w.fans, sphere_strict: true, relax: false, solid_share: false };
    // pass 1: the lattice quads as the build solves them (the band's texels are placeholders here: its edges have vanilla's spacing, not the guard's)
    let mut dummy: Given = vec![None; fnq];
    for k in fill.band.iter().map(|b| b.k).chain(fill.lattice.iter().map(|l| l.0)) {
        let pl = fcm.quads[k].tile as usize + 1;
        dummy[k] = Some((vec![0.0; pl * pl], vec![[0.0, 1.0, 0.0]; pl * pl], vec![0.0; pl * pl]));
    }
    let lo1 = mesh_loop_given(&hs, fcm, &opts, &plan, &mut NoSink, dummy).map_err(KernelError::from)?;
    let _ = mesh_loop::<NoSink>;
    let (faw, fah) = (layout.aw as usize, layout.ah as usize);
    let drange = disp_range(lod);
    let dm = |u: u16| (u as f64 * 2.0 / 65535.0 - 1.0) * drange;
    let nrm = |c: &[u8]| [c[0] as f64 / 127.5 - 1.0, c[1] as f64 / 127.5 - 1.0, c[2] as f64 / 127.5 - 1.0];
    let mut given: Given = vec![None; fnq];
    let mut nband_texels = 0usize;
    // a tile's ground: its texels along their directions onto vanilla's own surface (the heightmap where none is in reach), and the normals there
    let ground_of = |k: usize, hits: &mut usize| -> (Vec<V3>, Vec<V3>, Vec<f64>, Vec<V3>) {
        let q = &fcm.quads[k];
        let n = q.tile as usize;
        let pl = n + 1;
        let tile = jc3_surface::Tile::new(n);
        let vp = |v: u32| jc3_surface::vert_pos(&fcm.verts[v as usize], lod);
        let cs = [vp(q.v[0]), vp(q.v[1]), vp(q.v[2]), vp(q.v[3])];
        let (mut bb, mut dd, mut d0) = (Vec::new(), Vec::new(), Vec::new());
        // the writer's own bases (a coarse ground block with T vertices on its edges is a fan quad)
        let _ = jc3_surface::quad_bases(fcm, &plan, k, &tile, &cs, &mut bb, &mut dd);
        jc3_surface::displace(&hs, a.ox, a.oz, &bb, &dd, &mut d0);
        let mut nn = vec![[0.0, 1.0, 0.0]; pl * pl];
        for i in 0..pl * pl {
            let hit = ground3.as_ref().and_then(|g3| g3.ray(bb[i], dd[i], GROUND3_REACH));
            if let Some((t, n3)) = hit {
                d0[i] = t;
                nn[i] = n3;
                *hits += 1;
            } else {
                let p = [bb[i][0] + dd[i][0] * d0[i], bb[i][1] + dd[i][1] * d0[i], bb[i][2] + dd[i][2] * d0[i]];
                nn[i] = jc3_surface::normal(&hs, a.ox, a.oz, p, 1.0);
            }
        }
        (bb, dd, d0, nn)
    };
    // the texels of quad k's rim edge between corners ca and cb (00, 10, 01, 11) as (s, t) in its tile
    let rim = |n: usize, ca: usize, cb: usize| -> Vec<(usize, usize)> {
        let m = n - 1;
        let (sa, ta, sb, tb) = ((ca & 1) * m, (ca >> 1) * m, (cb & 1) * m, (cb >> 1) * m);
        (0..n).map(|j| {
            let f = |x0: usize, x1: usize| if x1 >= x0 { x0 + j * (x1 - x0) / m } else { x0 - j * (x0 - x1) / m };
            (f(sa, sb), f(ta, tb))
        }).collect()
    };
    // one displacement per fill vertex, whatever quad samples it (two values = a crack: a spike in the game): a sculpt quad's corner keeps its
    // pass-1 texel, every other lattice vertex its own ground hit (the same ray from every quad)
    let mut vtarget: HashMap<u32, f64> = HashMap::new();
    for ks in 0..fill.n_sculpt {
        let sq = &fcm.quads[ks];
        let sn = sq.tile as usize;
        let (s0, t0) = (layout.place[ks][0] as usize, layout.place[ks][1] as usize);
        for c in 0..4 {
            let (ss, tt) = ((c & 1) * (sn - 1), (c >> 1) * (sn - 1));
            vtarget.entry(sq.v[c]).or_insert_with(|| dm(lo1.disp[(t0 + tt) * faw + s0 + ss]));
        }
    }
    // the ground lattice: texels on vanilla's surface; an edge shared with a sculpt quad takes that quad's pass-1 texels, the inside blends
    // the difference away (side-vertex weights per triangle); a free edge and the diagonal blend their corners' differences linearly, so a
    // lattice quad that meets the sculpt at a corner only still lands on the sculpt's vertex there
    // vanilla's loop vertices: its texel there (a strip quad's leg starts from it)
    for (i, &fv) in fill.outer_vid.iter().enumerate() {
        let (s, t) = runs[i][0];
        vtarget.insert(fv, dm(disp[t * aw + s]));
    }
    for (k, e4) in &fill.lattice {
        let k = *k;
        let q = &fcm.quads[k];
        let n = q.tile as usize;
        let pl = n + 1;
        let m = (n - 1) as f64;
        let (_bb, _dd, d0, mut nn) = ground_of(k, &mut ground3_hits);
        // the rim edges: row t = 0 (00 -> 10), column s = max (10 -> 11), row t = max (01 -> 11), column s = 0 (00 -> 01)
        let corners = [(0usize, 1usize), (1, 3), (2, 3), (0, 2)];
        let mut req: [Option<Vec<f64>>; 4] = [None, None, None, None];
        for (ei, e) in e4.iter().enumerate() {
            let (ca, cb) = corners[ei];
            let (va, vb) = (q.v[ca], q.v[cb]);
            // the edge's required values from corner a to b, and its neighbour's normals there (None: the ground's)
            let got: Option<(Vec<f64>, Option<Vec<V3>>)> = match *e {
                Edge::Free => None,
                // a strip quad's leg: displacement straight between its corners' values, as the strip slivers' legs
                Edge::Straight => {
                    let (xa, xb) = (vtarget.get(&va).copied(), vtarget.get(&vb).copied());
                    let (xa, xb) = (xa.ok_or_else(|| bad("a strip leg without its corner value"))?, xb.ok_or_else(|| bad("a strip leg without its corner value"))?);
                    Some(((0..n).map(|j| xa + (xb - xa) * j as f64 / m).collect(), None))
                }
                // vanilla's loop edge: the kept quad's texels
                Edge::Outer(i) => {
                    let mut r: Vec<(usize, usize)> = runs[i].clone();
                    if fill.outer_vid[i] != va {
                        r.reverse();
                    }
                    if r.len() != n {
                        return Err(refuse(format!("{name}: a strip edge of {} texels on a {n}-texel tile", r.len())));
                    }
                    Some((r.iter().map(|&(s, t)| dm(disp[t * aw + s])).collect(), Some(r.iter().map(|&(s, t)| nrm(&normal[4 * (t * aw + s)..])).collect())))
                }
                // a sculpt quad's edge (its pass-1 texels) or a ground lattice quad's (its given texels, solved before)
                Edge::Lattice(ks) => {
                    let sq = &fcm.quads[ks];
                    let sn = sq.tile as usize;
                    if sn != n && (ks >= fill.n_sculpt || (sn - 1) % (n - 1) != 0) {
                        return Err(refuse(format!("{name}: a {n}-texel quad of the fill meets a {sn}-texel quad")));
                    }
                    let sa = sq.v.iter().position(|&v| v == va).ok_or_else(|| bad("a shared edge without its corner"))?;
                    let sb = sq.v.iter().position(|&v| v == vb).ok_or_else(|| bad("a shared edge without its corner"))?;
                    if ks < fill.n_sculpt {
                        // a sculpt quad's edge at this quad's texel points: its tile has 2, 4, 8 or 16 steps, nested, so every point of ours is one of its
                        // texels (a taller sculpt quad takes a larger tile; a 4 m ground quad keeps 3 texels, the 1.33 m floor)
                        let every = (sn - 1) / (n - 1);
                        let pts: Vec<(usize, usize)> = rim(sn, sa, sb).into_iter().step_by(every).collect();
                        let (s0, t0) = (layout.place[ks][0] as usize, layout.place[ks][1] as usize);
                        Some((
                            pts.iter().map(|&(ss, tt)| dm(lo1.disp[(t0 + tt) * faw + s0 + ss])).collect(),
                            Some(pts.iter().map(|&(us, ut)| nrm(&lo1.normal[4 * ((t0 + ut) * faw + s0 + us)..])).collect()),
                        ))
                    } else {
                        let pts = rim(n, sa, sb);
                        let (gd, gn, _) = given[ks].as_ref().ok_or_else(|| bad("a fill quad edge on a quad not solved yet"))?;
                        Some((pts.iter().map(|&(ss, tt)| gd[tt * pl + ss]).collect(), Some(pts.iter().map(|&(ss, tt)| gn[tt * pl + ss]).collect())))
                    }
                }
            };
            if let Some((vals, nrms)) = got {
                if let Some(nr) = nrms {
                    for (j, &(ss, tt)) in rim(n, ca, cb).iter().enumerate() {
                        nn[tt * pl + ss] = nr[j];
                    }
                }
                req[ei] = Some(vals);
            }
        }
        let dh = |sx: usize, t: usize| d0[t * pl + sx];
        // the corners' differences to their vertex's one value
        let cmis: [f64; 4] = [0, 1, 2, 3].map(|c| {
            let (ss, tt) = ((c & 1) * (n - 1), (c >> 1) * (n - 1));
            vtarget.get(&q.v[c]).map_or(0.0, |&v| v - dh(ss, tt))
        });
        let diag = |u: f64| cmis[0] * (1.0 - u) + cmis[3] * u;
        // mismatch along rim edge ei at fraction u from its first corner (a free edge: its corners', linearly)
        let mis = |ei: usize, u: f64| -> f64 {
            let (ca, cb) = corners[ei];
            let Some(r) = &req[ei] else { return cmis[ca] * (1.0 - u) + cmis[cb] * u };
            let pts = rim(n, ca, cb);
            let x = u * m;
            let i0 = (x.floor() as usize).min(n - 1);
            let i1 = (i0 + 1).min(n - 1);
            let fr = x - i0 as f64;
            let at = |i: usize| r[i] - dh(pts[i].0, pts[i].1);
            at(i0) * (1.0 - fr) + at(i1) * fr
        };
        let mut d = vec![0.0f64; pl * pl];
        for t in 0..pl {
            for sx in 0..pl {
                let (si, ti) = (sx.min(n - 1), t.min(n - 1));
                let (fs, ft) = (si as f64 / m, ti as f64 / m);
                let corr = if si > ti {
                    // upper (00, 11, 10): X = 00, Z = 10, Y = 11; row t = 0 (X -> Z), column s = max (Z -> Y)
                    let (bx, bz, by) = (1.0 - fs, fs - ft, ft);
                    let sum = bx * bz + bz * by + bx * by;
                    if sum <= 0.0 {
                        if ti == 0 { mis(0, fs) } else { mis(1, ft) }
                    } else {
                        bx * bz / sum * mis(0, bz / (bx + bz)) + bz * by / sum * mis(1, by / (bz + by)) + bx * by / sum * diag(by / (bx + by))
                    }
                } else {
                    // lower (00, 01, 11): X = 00, W = 01, Y = 11; column s = 0 (X -> W), row t = max (W -> Y)
                    let (bx, bw, by) = (1.0 - ft, ft - fs, fs);
                    let sum = bx * bw + bw * by + bx * by;
                    if sum <= 0.0 {
                        if si == 0 { mis(3, ft) } else { mis(2, fs) }
                    } else {
                        bx * bw / sum * mis(3, bw / (bx + bw)) + bw * by / sum * mis(2, by / (bw + by)) + bx * by / sum * diag(by / (bx + by))
                    }
                };
                d[t * pl + sx] = dh(sx, t) + corr;
            }
        }
        // the shared edges exactly as the sculpt quad has them
        for (ei, r) in req.iter().enumerate() {
            if let Some(r) = r {
                let (ca, cb) = corners[ei];
                for (j, &(ss, tt)) in rim(n, ca, cb).iter().enumerate() {
                    d[tt * pl + ss] = r[j];
                }
            }
        }
        // the T vertices on a coarse block's edges take its texels there (the 4 m quads beside it land on them)
        for &(v, _, ts, tt) in fill.tpoints.iter().filter(|t| t.1 == k) {
            vtarget.insert(v, d[tt * pl + ts]);
        }
        for c in 0..4 {
            vtarget.entry(q.v[c]).or_insert(d[(c >> 1) * (n - 1) * pl + (c & 1) * (n - 1)]);
        }
        given[k] = Some((d, nn, vec![0.0; pl * pl]));
    }
    // the strip's corners: a lattice vertex as its quads now have it, a loop vertex as vanilla's texel there
    for (k, _) in &fill.lattice {
        let q = &fcm.quads[*k];
        let n = q.tile as usize;
        let (gd, _, _) = given[*k].as_ref().expect("solved above");
        for c in 0..4 {
            vtarget.entry(q.v[c]).or_insert(gd[(c >> 1) * (n - 1) * (n + 1) + (c & 1) * (n - 1)]);
        }
    }
    for b in &fill.band {
        let k = b.k;
        let q = &fcm.quads[k];
        let n = q.tile as usize;
        let pl = n + 1;
        let (_bb, _dd, d0, n3v) = ground_of(k, &mut ground3_hits);
        let dh = |s: usize, t: usize| d0[t * pl + s];
        let hnorm = |s: usize, t: usize| n3v[t * pl + s];
        // the required values along an edge: n texels from its first corner (X for the row, Z for the column) and their normals
        let edge = |e: Edge, from: u32, to: u32| -> Result<Option<(Vec<f64>, Vec<V3>)>, KernelError> {
            match e {
                Edge::Straight | Edge::Free => Ok(None),
                Edge::Outer(i) => {
                    let fwd = fill.outer_vid[i] == from;
                    let mut r: Vec<(usize, usize)> = runs[i].clone();
                    if !fwd {
                        r.reverse();
                    }
                    if r.len() != n {
                        return Err(refuse(format!("{name}: a band edge of {} texels on a {n}-texel tile", r.len())));
                    }
                    Ok(Some((r.iter().map(|&(s, t)| dm(disp[t * aw + s])).collect(), r.iter().map(|&(s, t)| nrm(&normal[4 * (t * aw + s)..])).collect())))
                }
                Edge::Lattice(kl) => {
                    let lq = &fcm.quads[kl];
                    if lq.tile as usize != n {
                        return Err(refuse(format!("{name}: a band edge on a {n}-texel tile meets a {}-texel lattice quad", lq.tile)));
                    }
                    let ca = lq.v.iter().position(|&v| v == from).ok_or_else(|| bad("a lattice edge without its corner"))?;
                    let cb = lq.v.iter().position(|&v| v == to).ok_or_else(|| bad("a lattice edge without its corner"))?;
                    // the lattice quad's own given texels (solved above), along its rim from ca to cb
                    let (gd, gn, _) = given[kl].as_ref().ok_or_else(|| bad("a strip edge on a lattice quad without texels"))?;
                    let lpl = lq.tile as usize + 1;
                    let pts = rim(n, ca, cb);
                    Ok(Some((pts.iter().map(|&(s, t)| gd[t * lpl + s]).collect(), pts.iter().map(|&(s, t)| gn[t * lpl + s]).collect())))
                }
            }
        };
        // X = v[0], Z = v[1], Y = v[3]: the row runs X -> Z, the column Z -> Y
        let row = edge(b.row, q.v[0], q.v[1])?;
        let col = edge(b.col, q.v[1], q.v[3])?;
        let m = (n - 1) as f64;
        // vertex values: the vertex's one value (a loop edge's own end agrees with it), so every piece at a vertex puts it at one point
        let vv = |v: u32| vtarget.get(&v).copied().ok_or_else(|| bad("a strip corner without a value"));
        let (vx, vz, vy) = (vv(q.v[0])?, vv(q.v[1])?, vv(q.v[3])?);
        let lin = |a: f64, b: f64, u: f64| a + (b - a) * u;
        let req_row = |i: usize| row.as_ref().map_or_else(|| lin(vx, vz, i as f64 / m), |r| r.0[i]);
        let req_col = |i: usize| col.as_ref().map_or_else(|| lin(vz, vy, i as f64 / m), |c| c.0[i]);
        let req_diag = |i: usize| lin(vx, vy, i as f64 / m);
        let mis = |f: &dyn Fn(usize) -> f64, at_: &dyn Fn(usize) -> f64, u: f64| {
            // linear between texels of the edge's mismatch
            let x = u * m;
            let i0 = (x.floor() as usize).min(n - 1);
            let i1 = (i0 + 1).min(n - 1);
            let fr = x - i0 as f64;
            (f(i0) - at_(i0)) * (1.0 - fr) + (f(i1) - at_(i1)) * fr
        };
        let dh_row = |i: usize| dh(i, 0);
        let dh_col = |i: usize| dh(n - 1, i);
        let dh_diag = |i: usize| dh(i, i);
        let mut d = vec![0.0f64; pl * pl];
        let mut nn = vec![[0.0, 1.0, 0.0]; pl * pl];
        for t in 0..pl {
            for sx in 0..pl {
                let idx = t * pl + sx;
                nn[idx] = if sx <= t && t < n { hnorm(sx, sx) } else { hnorm(sx, t) };
                d[idx] = if sx >= n || t >= n {
                    // the gutter: the column's continuation past it, the row past Y on the zero side (as the diagonal)
                    if sx >= n && t < n {
                        dh(sx, t) + mis(&req_col, &dh_col, t as f64 / m)
                    } else {
                        req_diag(sx.min(n - 1))
                    }
                } else if sx <= t {
                    // the zero-area half (X, X, Y): a texel's base point depends on its column only (X + (Y - X) s / max), so each column takes
                    // the diagonal's value there and the half stays a line in 3-D too (0 here made it a fin wherever X sits off its base)
                    req_diag(sx)
                } else if t == 0 {
                    req_row(sx)
                } else if sx == n - 1 {
                    req_col(t)
                } else {
                    let (bx, bz, by) = (1.0 - sx as f64 / m, (sx - t) as f64 / m, t as f64 / m);
                    let sum = bx * bz + bz * by + bx * by;
                    let w_row = bx * bz / sum;
                    let w_col = bz * by / sum;
                    let w_diag = bx * by / sum;
                    dh(sx, t)
                        + w_row * mis(&req_row, &dh_row, bz / (bx + bz))
                        + w_col * mis(&req_col, &dh_col, by / (bz + by))
                        + w_diag * mis(&req_diag, &dh_diag, by / (bx + by))
                };
            }
        }
        // the loop edges keep their neighbour's normals
        if let Some(r) = &row {
            for i in 0..n {
                nn[i] = r.1[i];
            }
        }
        if let Some(c) = &col {
            for i in 0..n {
                nn[i * pl + n - 1] = c.1[i];
            }
        }
        nband_texels += n * n;
        given[k] = Some((d, nn, vec![0.0; pl * pl]));
    }
    let mut store = TileStore::default();
    let lo = mesh_loop_given(&hs, fcm, &opts, &plan, &mut store, given).map_err(KernelError::from)?;
    // stretch on the sculpt's own quads: neighbouring texels of one quad over STRETCH_PAIR apart (vanilla's own patches have none). A bore through rock
    // thinner than the mesher's cells shows it as streaks; the caller warns at the densest 32 m cell of them (stats: pairs, all pairs, x, z)
    let (mut st_pairs, mut st_all) = (0usize, 0usize);
    let mut st_cells: HashMap<(i64, i64), (usize, f64, f64)> = HashMap::new();
    for i in 0..store.tiles.len() {
        let v = store.view(i);
        if !fcm.is_solid(v.k) {
            continue;
        }
        let tn = v.pl - 1;
        let at = |sx: usize, t: usize| t * v.pl + sx;
        for t in 0..tn {
            for sx in 0..tn {
                for (bs, bt) in [(sx + 1, t), (sx, t + 1)] {
                    if bs >= tn || bt >= tn {
                        continue;
                    }
                    let (a, b) = (at(sx, t), at(bs, bt));
                    st_all += 1;
                    let d = ((v.xw[a] - v.xw[b]).powi(2) + (v.y[a] - v.y[b]).powi(2) + (v.zw[a] - v.zw[b]).powi(2)).sqrt();
                    if d > STRETCH_PAIR {
                        st_pairs += 1;
                        let (mx, mz) = ((v.xw[a] + v.xw[b]) / 2.0, (v.zw[a] + v.zw[b]) / 2.0);
                        let c = st_cells.entry(((mx / 32.0).floor() as i64, (mz / 32.0).floor() as i64)).or_insert((0, 0.0, 0.0));
                        *c = (c.0 + 1, c.1 + mx, c.2 + mz);
                    }
                }
            }
        }
    }
    let st_at = st_cells.values().max_by(|a, b| a.0.cmp(&b.0).then(a.1.total_cmp(&b.1))).map_or((f64::NAN, f64::NAN), |c| (c.1 / c.0 as f64, c.2 / c.0 as f64));
    // the cull buckets: the fill gets what vanilla's kept buckets leave of the limit (the writer then merges its quads by their coarser cells)
    let kept_buckets = buckets.chunks(9).filter(|b| qbuf.get(b[0] as usize..(b[0] + b[1]) as usize).is_some_and(|q| q.iter().any(|&q| !hole[q as usize]))).count();
    let mut fparams = w.params.clone();
    fparams.limit_buckets = w.params.limit_buckets.saturating_sub(kept_buckets).max(1);
    let fb = assemble(&layout, &PatchOut { quads: &lo.quads, ylo: lo.stats.ylo, yhi: lo.stats.yhi }, &fparams)
        .map_err(|e| refuse(format!("{name}: the sculpt's fill needs more cull buckets than vanilla's {kept_buckets} leave ({e})")))?;
    // ---- splice
    if std::env::var_os("JC3_S3D_DEBUG").is_some() {
        let mut tiles = [0usize; 4];
        for q in &fcm.quads {
            tiles[[3u8, 5, 9, 17].iter().position(|&t| t == q.tile).unwrap_or(0)] += 1;
        }
        eprintln!(
            "{name}: box {inner:?}, hole {} of {nq} vanilla quads, fill {fnq} quads ({} lattice, {} sculpt, {} band; tiles 3/5/9/17 {tiles:?}), atlas +{fah} rows",
            hole.iter().filter(|&&h| h).count(),
            fill.lattice.len(),
            fcm.solid.iter().filter(|&&x| x).count(),
            fill.band.len()
        );
    }
    let kept: Vec<usize> = (0..nq).filter(|&q| !hole[q]).collect();
    // the fill's tile groups go where vanilla's atlas is free: the hole's tiles, unused texels, rows under vanilla's (even starts, as every tile)
    let hmax = w.params.limit_atlas_h as usize;
    if aw != faw {
        return Err(bad("vanilla sculpt: the fill's atlas width differs"));
    }
    let qrect = |q: usize| {
        let w6 = &qinfo[6 * q..6 * q + 6];
        ((w6[2] & 0xffff) as usize, (w6[2] >> 16) as usize, (w6[3] & 0xffff) as usize, (w6[3] >> 16) as usize)
    };
    let mut busy = vec![false; aw * hmax];
    for &q in &kept {
        let (s0, t0, s1, t1) = qrect(q);
        for t in t0..=(t1 + 1).min(hmax - 1) {
            for sx in s0..=(s1 + 1).min(aw - 1) {
                busy[t * aw + sx] = true;
            }
        }
    }
    let kept_busy = busy.clone();
    let ng = layout.groups.len();
    let grect: Vec<[usize; 4]> = layout
        .groups
        .iter()
        .map(|gq| {
            let k0 = gq[0] as usize;
            let tl = fcm.quads[k0].tile as usize;
            [layout.place[k0][0] as usize, layout.place[k0][1] as usize, tl + 1, if gq.len() == 1 { tl + 1 } else { 2 * tl }]
        })
        .collect();
    let mut gorder: Vec<usize> = (0..ng).collect();
    gorder.sort_by_key(|&g| (std::cmp::Reverse(grect[g][3]), std::cmp::Reverse(grect[g][2]), g));
    let mut goff: Vec<(i64, i64)> = vec![(0, 0); ng];
    let mut cursor: HashMap<(usize, usize), usize> = HashMap::new();
    let mut used_h = ah;
    for &g in &gorder {
        let [gs, gt, gw, gh] = grect[g];
        let start = *cursor.get(&(gw, gh)).unwrap_or(&0);
        let mut found = None;
        'rows: for t in (start..hmax.saturating_sub(gh - 1)).step_by(2) {
            let mut sx = 0;
            while sx + gw <= aw {
                // the right-most busy texel of the rect, over its rows: jump past it
                let mut hit = None;
                for dt in 0..gh {
                    if let Some(ds) = (0..gw).rev().find(|&ds| busy[(t + dt) * aw + sx + ds]) {
                        hit = Some(hit.map_or(ds, |h: usize| h.max(ds)));
                    }
                }
                match hit {
                    None => {
                        found = Some((sx, t));
                        break 'rows;
                    }
                    Some(ds) => sx = (sx + ds + 1).next_multiple_of(2),
                }
            }
        }
        let (ns, nt) = found.ok_or_else(|| {
            let need: usize = grect.iter().map(|r| r[2] * r[3]).sum();
            let free = kept_busy.iter().filter(|&&b| !b).count();
            let by = |k: &dyn Fn(usize) -> bool| -> usize { (0..ng).filter(|&g| k(layout.groups[g][0] as usize)).map(|g| grect[g][2] * grect[g][3]).sum() };
            let (ns_, nl_) = (fill.n_sculpt, fill.lattice.len());
            refuse(format!(
                "{name}: the sculpt's fill does not fit vanilla's atlas (512 x {hmax}; the fill needs {need} texels: sculpt {}, ground lattice {}, strip {}; the hole frees {free}): sculpt less in this patch",
                by(&|k| k < ns_), by(&|k| k >= ns_ && k < ns_ + nl_), by(&|k| k >= ns_ + nl_)
            ))
        })?;
        cursor.insert((gw, gh), nt);
        for t in nt..nt + gh {
            for sx in ns..ns + gw {
                busy[t * aw + sx] = true;
            }
        }
        used_h = used_h.max(nt + gh);
        goff[g] = (ns as i64 - gs as i64, nt as i64 - gt as i64);
    }
    let new_ah = used_h.next_multiple_of(8).min(hmax).max(ah);
    // which group owns each texel of the fill's own atlas (for its vertex records)
    let mut owner = vec![u32::MAX; faw * fah];
    for g in 0..ng {
        let [gs, gt, gw, gh] = grect[g];
        for t in gt..(gt + gh).min(fah) {
            for sx in gs..(gs + gw).min(faw) {
                owner[t * faw + sx] = g as u32;
            }
        }
    }
    let gof_k = |k: usize| goff[layout.local[k].0 as usize];
    // ---- the kept triangles on the loop, split at its T vertices (b-vanilla-sculpt-plan.md step 7): (x, T.., y, c) for the kept triangle (x, y, c)
    let nv = a.n_verts as u32;
    let npos = a.n_pos as u32;
    let nt = tverts.len() as u32;
    let mut t_rec: Vec<[u32; 2]> = Vec::with_capacity(tverts.len()); // the T vertices' own Vertices records: (Vertices2 entry, uv)
    let mut split: HashMap<usize, Vec<[u32; 3]>> = HashMap::new(); // kept triangle -> its pieces (Vertices records)
    {
        let mut kept_t_of: HashMap<(u64, u64), usize> = HashMap::new();
        for q in (0..nq).filter(|&q| !hole[q]) {
            for t in qstart[q]..qstart[q] + qcnt[q] {
                for e in 0..3 {
                    kept_t_of.insert((pkey(rec_pos(index[3 * t + e])), pkey(rec_pos(index[3 * t + (e + 1) % 3]))), t);
                }
            }
        }
        for (i, ents, txs) in &tsplit {
            let (ka, kb) = (pkey(rec_pos(outer_loop[*i])), pkey(rec_pos(outer_loop[(*i + 1) % no]))); // the hole's A -> B
            let &t = kept_t_of.get(&(kb, ka)).ok_or_else(|| bad("a split loop edge without its kept triangle"))?;
            let r = [index[3 * t], index[3 * t + 1], index[3 * t + 2]];
            let e = (0..3).find(|&e| pkey(rec_pos(r[e])) == kb && pkey(rec_pos(r[(e + 1) % 3])) == ka).ok_or_else(|| bad("a kept loop edge not in its triangle"))?;
            let (x, y) = (r[e], r[(e + 1) % 3]);
            // the T records from x (= B) to y (= A)
            let mut pts = vec![x];
            for k in (0..ents.len()).rev() {
                let (ss, tt) = txs[k];
                let (u, v) = uv(ss as i64, tt as i64, aw as u32, new_ah as u32);
                t_rec.push([npos + ents[k], u as u32 | (v as u32) << 16]);
                pts.push(nv + t_rec.len() as u32 - 1);
            }
            pts.push(y);
            // the piece that holds the edge x -> y (the triangle itself, or a piece of it when another of its edges was split first: a corner of the
            // hole) becomes a fan from its opposite vertex
            let pieces = split.entry(t).or_insert_with(|| vec![r]);
            let pi = pieces.iter().position(|pc| (0..3).any(|e| pc[e] == x && pc[(e + 1) % 3] == y)).ok_or_else(|| bad("a split edge in no piece"))?;
            let pc = pieces.remove(pi);
            let e2 = (0..3).find(|&e| pc[e] == x && pc[(e + 1) % 3] == y).unwrap();
            let c = pc[(e2 + 2) % 3];
            for (k, w) in pts.windows(2).enumerate() {
                pieces.insert(pi + k, [w[0], w[1], c]);
            }
        }
    }
    let ntr = t_rec.len() as u32;
    // the atlas texel of a record (vanilla's, or a T record's)
    let rec_tc = |r: u32| -> (i64, i64) {
        let uvw = if r < nv { verts[2 * r as usize + 1] } else { t_rec[(r - nv) as usize][1] };
        let h_of = if r < nv { ah } else { new_ah };
        ((((uvw & 0xffff) as usize * aw) >> 16) as i64, (((uvw >> 16) as usize * h_of) >> 16) as i64)
    };
    // new triangle ids: kept quads in order, a split triangle as its pieces
    let mut qnew = vec![u32::MAX; nq];
    let mut tnew: Vec<Vec<u32>> = vec![Vec::new(); ntri];
    let mut ntk = 0u32;
    for (i, &q) in kept.iter().enumerate() {
        qnew[q] = i as u32;
        for t in qstart[q]..qstart[q] + qcnt[q] {
            let k = split.get(&t).map_or(1, |p| p.len());
            tnew[t] = (ntk..ntk + k as u32).collect();
            ntk += k as u32;
        }
        if tnew[qstart[q] + qcnt[q] - 1].last().unwrap() - tnew[qstart[q]][0] >= 255 {
            return Err(refuse(format!("{name}: a split vanilla quad would hold more than 255 triangles")));
        }
    }
    let nqk = kept.len() as u32;
    // TriangleIndices: kept groups in their order, ids renumbered; a split triangle's pieces in its place (their local ids follow)
    let mut gstarts: Vec<u32> = group_of.keys().copied().collect();
    gstarts.sort_unstable();
    let mut ti: Vec<u32> = Vec::new();
    let mut gnew: HashMap<u32, u32> = HashMap::new();
    let mut local_of: HashMap<u32, u8> = HashMap::new(); // new triangle id -> its group-local id
    let mut remap_groups: Vec<(u32, Vec<Option<Vec<u8>>>)> = Vec::new(); // groups with a split triangle: old local -> new local(s)
    for &gs in &gstarts {
        let qs = &group_of[&gs];
        if qs.iter().all(|&q| hole[q]) {
            continue;
        }
        let n: usize = qs.iter().map(|&q| qcnt[q]).sum();
        gnew.insert(gs, ti.len() as u32);
        let base = ti.len();
        let mut map: Vec<Option<Vec<u8>>> = Vec::with_capacity(n);
        let mut any = false;
        for j in 0..n {
            let old = *tri_idx.get(gs as usize + j).ok_or_else(|| bad("vanilla sculpt: a group runs past TriangleIndices"))? as usize;
            if tri_q.get(old).is_none_or(|&q| hole[q]) {
                if !by_quad {
                    return Err(bad("vanilla sculpt: a kept group lists a triangle of the hole"));
                }
                // a hole quad of a partly kept group: its triangle goes, the later local ids close up
                map.push(None);
                any = true;
                continue;
            }
            let mut ls = Vec::new();
            for &nt_ in &tnew[old] {
                let l = ti.len() - base;
                if l > 255 {
                    return Err(refuse(format!("{name}: a split vanilla group would hold more than 256 triangles")));
                }
                local_of.insert(nt_, l as u8);
                ls.push(l as u8);
                ti.push(nt_);
            }
            any |= ls.len() > 1;
            map.push(Some(ls));
        }
        if any {
            remap_groups.push((gs, map));
        }
    }
    let tik = ti.len() as u32;
    let mut out_idx: Vec<u32> = Vec::with_capacity(index.len());
    let mut out_gti: Vec<u8> = Vec::new();
    let mut out_prims: Vec<u32> = Vec::new();
    let mut qi: Vec<QuadInfoRaw> = Vec::with_capacity(kept.len() + fnq);
    let mut boxes: Vec<(V3, V3)> = Vec::new();
    let mut ids: Vec<u32> = Vec::new();
    let mut kept_t: Vec<u32> = Vec::with_capacity(ntk as usize);
    for &q in &kept {
        let w6 = &qinfo[6 * q..6 * q + 6];
        let st = tnew[qstart[q]][0];
        let cnt: usize = (qstart[q]..qstart[q] + qcnt[q]).map(|t| tnew[t].len()).sum();
        qi.push(QuadInfoRaw {
            start_count: st | (cnt as u32) << 24,
            group_start: gnew[&qgs[q]],
            s0: (w6[2] & 0xffff) as u16,
            t0: (w6[2] >> 16) as u16,
            s1: (w6[3] & 0xffff) as u16,
            t1: (w6[3] >> 16) as u16,
            sphere: w6[4],
            metric: f32::from_bits(w6[5]),
        });
        for t in qstart[q]..qstart[q] + qcnt[q] {
            let pieces: Vec<[u32; 3]> = split.get(&t).cloned().unwrap_or_else(|| vec![[index[3 * t], index[3 * t + 1], index[3 * t + 2]]]);
            for (pi, pc) in pieces.iter().enumerate() {
                let new_id = tnew[t][pi];
                kept_t.push(t as u32);
                out_idx.extend_from_slice(pc);
                out_gti.push(local_of[&new_id]);
                out_prims.extend_from_slice(&prims[4 * t..4 * t + 4]);
                if !zero_area(t) {
                    // a piece lies inside its triangle: the triangle's box covers it
                    let b = &tboxes[6 * t..6 * t + 6];
                    boxes.push(([b[0], b[1], b[2]], [b[3], b[4], b[5]]));
                    ids.push(qnew[q] << 8 | (new_id - st));
                }
            }
        }
    }
    // the fill, appended: its quads in rank order
    let band_set: HashSet<usize> = fill.band.iter().map(|b| b.k).collect();
    if let Some(path) = std::env::var_os("JC3_S3D_KINDS") {
        // debug: the spliced patch's quad index and kind of every fill quad (0 sculpt, 1 ground 4 m, 2 ground block, 3 strip quad, 4 strip sliver)
        let lat: HashMap<usize, &[Edge; 4]> = fill.lattice.iter().map(|(k, e)| (*k, e)).collect();
        let mut txt = String::new();
        for (r, &k) in layout.order.iter().enumerate() {
            let k = k as usize;
            let kind = if fcm.is_solid(k) {
                0
            } else if band_set.contains(&k) {
                4
            } else if lat.get(&k).is_some_and(|e| e.iter().any(|x| matches!(x, Edge::Outer(_) | Edge::Straight))) {
                3
            } else if lat.get(&k).is_some_and(|e| e.iter().all(|x| *x == Edge::Free)) && fcm.quads[k].tile > 3 {
                2
            } else {
                1
            };
            txt.push_str(&format!("{} {kind}
", nqk as usize + r));
        }
        let _ = std::fs::write(path, txt);
    }
    for (r, f) in fb.quad_infos.iter().enumerate() {
        let k = layout.order[r] as usize;
        let mut f = *f;
        let st = f.start_count & 0x7f_ffff;
        f.start_count = (st + ntk) | (f.start_count & !0x7f_ffff);
        f.group_start += tik;
        let (dx, dy) = gof_k(k);
        f.s0 = (f.s0 as i64 + dx) as u16;
        f.s1 = (f.s1 as i64 + dx) as u16;
        f.t0 = (f.t0 as i64 + dy) as u16;
        f.t1 = (f.t1 as i64 + dy) as u16;
        qi.push(f);
        let tcount = (f.start_count >> 24) as usize;
        for j in 0..tcount {
            let t = st as usize + j;
            if !(band_set.contains(&k) && j == 0) {
                boxes.push(lo.tri_boxes[t]);
                ids.push((nqk + r as u32) << 8 | j as u32);
            }
        }
    }
    out_idx.extend(fb.indices.iter().map(|&i| i as u32 + nv + ntr));
    ti.extend(fb.triangle_indices.iter().map(|&t| t + ntk));
    out_gti.extend_from_slice(&fb.group_tri_indices);
    for p in &lo.prims {
        out_prims.extend_from_slice(&[(p.min_w as f32).to_bits(), (p.max_w as f32).to_bits(), (p.detail_min_w as f32).to_bits(), (p.detail_max_w as f32).to_bits()]);
    }
    if out_idx.iter().any(|&i| i > 0xffff) {
        return Err(refuse(format!("{name}: the spliced patch has more than 65,536 vertex records")));
    }
    let mut out_verts: Vec<u32> = Vec::with_capacity(verts.len() + 2 * fb.vertices.len());
    for r in verts.chunks(2) {
        // vanilla's record: the same texel in the taller atlas (u is untouched); unchanged when the height is
        let v = if new_ah == ah {
            r[1] >> 16
        } else {
            let t = ((r[1] >> 16) as usize * ah) >> 16;
            uv(0, t as i64, aw as u32, new_ah as u32).1 as u32
        };
        out_verts.extend_from_slice(&[r[0], (r[1] & 0xffff) | v << 16]);
    }
    for r in &t_rec {
        out_verts.extend_from_slice(r);
    }
    // the strip's corners on the loop use vanilla's own Vertices2 entries, or the T vertices' (as vanilla's T vertices share their neighbour's)
    let shared: HashMap<u32, u32> =
        fill.outer_vid.iter().zip(&ov_ent).map(|(&fv, &e)| (fv, if e >= 0 { e as u32 } else { npos + (-e - 1) as u32 })).collect();
    for VertexRef { vid, u, v } in &fb.vertices {
        let vid = &shared.get(vid).map_or(vid + npos + nt, |&p| p);
        let (sx, t) = ((*u as usize * faw) >> 16, (*v as usize * fah) >> 16);
        let g = owner[t * faw + sx];
        if g == u32::MAX {
            return Err(bad("vanilla sculpt: a fill vertex record outside every tile"));
        }
        let (dx, dy) = goff[g as usize];
        let (nu, nv_) = uv(sx as i64 + dx, t as i64 + dy, aw as u32, new_ah as u32);
        out_verts.extend_from_slice(&[*vid, nu as u32 | (nv_ as u32) << 16]);
    }
    let mut out_pos: Vec<u32> = pos.to_vec();
    for tv in &tverts {
        out_pos.extend_from_slice(&[tv.xr as u32 | (tv.yr as u32) << 16, tv.zr as u32, u32::from_le_bytes([tv.dir[0] as u8, tv.dir[1] as u8, tv.dir[2] as u8, 0])]);
    }
    for VertexRaw { x, y, z, w: _, dir } in &fb.vertices2 {
        out_pos.extend_from_slice(&[*x as u32 | (*y as u32) << 16, *z as u32, u32::from_le_bytes([dir[0] as u8, dir[1] as u8, dir[2] as u8, dir[3] as u8])]);
    }
    // cull buckets: vanilla's without the hole's quads, then the fill's
    let mut out_b: Vec<i32> = Vec::new();
    let mut out_qb: Vec<u16> = Vec::new();
    for b in buckets.chunks(9) {
        let (st, cnt) = (b[0] as usize, b[1] as usize);
        let qs: Vec<u16> = qbuf.get(st..st + cnt).ok_or_else(|| bad("a bucket runs past QuadBuffer"))?.iter().filter(|&&q| !hole[q as usize]).map(|&q| qnew[q as usize] as u16).collect();
        if qs.is_empty() {
            continue;
        }
        out_b.extend_from_slice(&[out_qb.len() as i32, qs.len() as i32, b[2], b[3], b[4], b[5], b[6], b[7], b[8]]);
        out_qb.extend_from_slice(&qs);
    }
    for b in &fb.buckets {
        out_b.extend_from_slice(&[(out_qb.len()) as i32, b.count as i32, b.lo[0] as i32, b.lo[1] as i32, b.lo[2] as i32, b.hi[0] as i32, b.hi[1] as i32, b.hi[2] as i32, 0xffff]);
        let s0 = b.start as usize;
        out_qb.extend(fb.quad_buffer[s0..s0 + b.count as usize].iter().map(|&r| (r + nqk) as u16));
    }
    let nb = out_b.len() / 9;
    if nb > w.params.limit_buckets as usize {
        return Err(refuse(format!("{name}: {nb} cull buckets (vanilla's limit {})", w.params.limit_buckets)));
    }
    let out_bbox = [bbox[0], bbox[1].min(fb.bounding_box[1]), bbox[2], bbox[3], bbox[4].max(fb.bounding_box[4]), bbox[5]];
    let pack = collision::build_collision(&boxes, 1.0, Some(&ids), &w.template)?;
    // ---- textures: vanilla's, the fill's groups copied to their places
    let mut o_disp: Vec<u16> = disp.to_vec();
    o_disp.resize(aw * new_ah, 32768);
    let mut o_norm: Vec<u8> = normal.to_vec();
    o_norm.resize(aw * new_ah * 4, 0);
    let mut o_tmap: Vec<u8> = tmap.to_vec();
    o_tmap.resize(aw * new_ah, 0);
    for g in 0..ng {
        let [gs, gt, gw, gh] = grect[g];
        let (dx, dy) = goff[g];
        for t in gt..gt + gh {
            for sx in gs..gs + gw {
                let (from, to) = (t * faw + sx, ((t as i64 + dy) as usize) * aw + (sx as i64 + dx) as usize);
                o_disp[to] = lo.disp[from];
                o_tmap[to] = lo.tmap[from];
                o_norm[4 * to..4 * to + 4].copy_from_slice(&lo.normal[4 * from..4 * from + 4]);
            }
        }
    }
    for (gs, map) in &remap_groups {
        // the old local ids' triangles and their pieces' atlas corners
        let olds: Vec<usize> = (0..map.len()).map(|j| tri_idx[*gs as usize + j] as usize).collect();
        for &q in group_of[gs].iter().filter(|&&q| !hole[q]) {
            let w6 = &qinfo[6 * q..6 * q + 6];
            let (s0, t0, s1, t1) = ((w6[2] & 0xffff) as usize, (w6[2] >> 16) as usize, (w6[3] & 0xffff) as usize, (w6[3] >> 16) as usize);
            for tt in t0..=(t1 + 1).min(new_ah - 1) {
                for ss in s0..=(s1 + 1).min(aw - 1) {
                    let at = tt * aw + ss;
                    let l_old = o_tmap[at] as usize;
                    let Some(entry) = map.get(l_old) else { continue };
                    let Some(ls) = entry else {
                        // a border texel that named a removed triangle of the group: the kept quad's triangle (piece) that holds it, the highest
                        let mut got: Option<u8> = None;
                        for t in qstart[q]..qstart[q] + qcnt[q] {
                            let pcs: Vec<[u32; 3]> = split.get(&t).cloned().unwrap_or_else(|| vec![[index[3 * t], index[3 * t + 1], index[3 * t + 2]]]);
                            for (pi, pc) in pcs.iter().enumerate() {
                                let [a0, b0, c0] = pc.map(rec_tc);
                                let d = (b0.1 - c0.1) * (a0.0 - c0.0) + (c0.0 - b0.0) * (a0.1 - c0.1);
                                if d == 0 {
                                    continue;
                                }
                                let (px, py) = (ss as i64, tt as i64);
                                let wa = ((b0.1 - c0.1) * (px - c0.0) + (c0.0 - b0.0) * (py - c0.1)) as f64 / d as f64;
                                let wb = ((c0.1 - a0.1) * (px - c0.0) + (a0.0 - c0.0) * (py - c0.1)) as f64 / d as f64;
                                if wa >= -1e-9 && wb >= -1e-9 && wa + wb <= 1.0 + 1e-9 {
                                    let l = local_of[&tnew[t][pi]];
                                    got = Some(got.map_or(l, |g: u8| g.max(l)));
                                }
                            }
                        }
                        if let Some(l) = got {
                            o_tmap[at] = l;
                        }
                        continue;
                    };
                    if ls.len() == 1 {
                        o_tmap[at] = ls[0];
                        continue;
                    }
                    // a split triangle: the highest-numbered piece that holds the texel (atlas space, as the shaders read it)
                    let t = olds[l_old];
                    let pcs = &split[&t];
                    let mut got = ls[0];
                    for (pi, pc) in pcs.iter().enumerate() {
                        let [a0, b0, c0] = pc.map(rec_tc);
                        let d = (b0.1 - c0.1) * (a0.0 - c0.0) + (c0.0 - b0.0) * (a0.1 - c0.1);
                        if d == 0 {
                            continue;
                        }
                        let (px, py) = (ss as i64, tt as i64);
                        let wa = ((b0.1 - c0.1) * (px - c0.0) + (c0.0 - b0.0) * (py - c0.1)) as f64 / d as f64;
                        let wb = ((c0.1 - a0.1) * (px - c0.0) + (a0.0 - c0.0) * (py - c0.1)) as f64 / d as f64;
                        if wa >= -1e-9 && wb >= -1e-9 && wa + wb <= 1.0 + 1e-9 {
                            got = got.max(ls[pi]);
                        }
                    }
                    o_tmap[at] = got;
                }
            }
        }
    }
    let nhh = new_ah / 2;
    // materials of the fill: the old surface's nearest word; the rock rule's on the sculpt's new faces and under rock
    if a.rule.is_null() || a.ptype.is_null() {
        return Err(KernelError::BadInput("vanilla fill: no rock rule".into()));
    }
    let (rule, ptype) = unsafe { (&*(a.rule as *const [[i64; rock::FORMS]; 2]), std::slice::from_raw_parts(a.ptype, 1024)) };
    if rule.iter().flatten().any(|m| !(0..1023).contains(m)) {
        return Err(KernelError::BadInput("vanilla fill: a rock material outside the table".into()));
    }
    let lists = ProjLists::new(&[0.0, 1.0, 0.0], &[1])?; // (the 4-key limit's: not asked here)
    let consts = Consts { ptype, lists: &lists, weight_max: a.weight_max as f32, grade_k: a.grade_k as f32 };
    let words = jc3_core::matwords::NearestWords::new(mat_xz, &[], mat_word);
    let nearest = |x: f64, z: f64| words.nearest(x, z);
    let mut o_dup: Vec<u32> = duplex.to_vec();
    o_dup.resize(hw * nhh, a.bare);
    let mut o_col: Vec<u32> = color.to_vec();
    o_col.resize(hw * nhh, a.grey);
    let mut o_baked: Vec<u16> = baked.to_vec();
    o_baked.resize(hw * nhh, 32768);
    let mut bare_n = 0usize;
    let mut fmask = vec![0u8; hw * nhh];
    let dbg_mat = std::env::var_os("JC3_S3D_DEBUG").is_some();
    let mut mstat = [[[0usize; 5]; 2]; 3]; // [sculpt, lattice, band][roofed][y - ground: < -3, < -1, +-1, <= 3, > 3]
    for i in 0..store.tiles.len() {
        let v = store.view(i);
        let (dx, dy) = gof_k(v.k);
        let tile_n = v.pl - 1;
        for t in 0..v.pl {
            for sx in 0..v.pl {
                let (s_at, t_at) = ((v.s + sx) as i64 + dx, (v.t + t) as i64 + dy);
                if s_at % 2 != 0 || t_at % 2 != 0 {
                    continue;
                }
                let at = (t_at as usize / 2) * hw + s_at as usize / 2;
                o_baked[at] = o_disp[t_at as usize * aw + s_at as usize];
                fmask[at] = 1;
                o_col[at] = a.grey;
                let idx = t * v.pl + sx;
                let (tc_, sc_) = (t.min(tile_n - 1), sx.min(tile_n - 1));
                let idx_m = if t >= tile_n || sx >= tile_n { tc_ * v.pl + sc_ } else { idx };
                let (x, y, z) = (v.xw[idx_m], v.y[idx_m], v.zw[idx_m]);
                // bare: under rock (roofed), and the sculpt's own new faces; a sculpt quad's texel on the old ground with open sky over it (the
                // mesher's sculpt quads tile the whole changed box, hillside included) keeps vanilla's word there, as the ground lattice does
                let roof = jc3_core::solid::roofed(s, &hs, x, y, z);
                let dg = y - jc3_core::solid::Ground::ground(&hs, x, z);
                let bare = roof || (fcm.is_solid(v.k) && dg.abs() > jc3_core::solid::ROOF_GAP);
                if dbg_mat {
                    let kind = if fcm.is_solid(v.k) { 0 } else if v.k < fill.n_sculpt + fill.lattice.len() { 1 } else { 2 };
                    let rf = roof as usize;
                    let bin = if dg < -3.0 { 0 } else if dg < -1.0 { 1 } else if dg <= 1.0 { 2 } else if dg <= 3.0 { 3 } else { 4 };
                    mstat[kind][rf][bin] += 1;
                }
                if bare {
                    let of = rock::texel(s, &hs, [x, y, z], v.n[idx_m], roof);
                    o_dup[at] = rock_word(&of.w, &rule[roof as usize], &consts);
                    let g = a.grey.to_le_bytes();
                    let c = shaded([g[0], g[1], g[2]].map(f32::from), of.shade.map(|v| v as f32));
                    o_col[at] = u32::from_le_bytes([c[0], c[1], c[2], g[3]]);
                } else {
                    o_dup[at] = nearest(x, z).unwrap_or(a.bare);
                }
                bare_n += bare as usize;
            }
        }
    }
    if dbg_mat {
        eprintln!("{name}: material texels [sculpt, lattice, band][open, roofed][y - ground < -3, < -1, +-1, <= 3, > 3]: {mstat:?}");
    }
    let iw = a.indir_w as usize;
    let ih_new = new_ah.div_ceil(15);
    let mut o_ind: Vec<f32> = indir.to_vec();
    o_ind.resize(iw * ih_new.max(a.indir_h as usize), a.indir_new);
    // an indirection cell over fill texels and none of a kept quad's reads like a new texel
    for cj in 0..ih_new {
        for ci in 0..iw {
            let (t0, s0) = (cj * 15, ci * 15);
            let (mut kept_here, mut fill_here) = (false, false);
            for t in t0..(t0 + 15).min(new_ah).min(hmax) {
                for sx in s0..(s0 + 15).min(aw) {
                    kept_here |= kept_busy[t * aw + sx];
                    fill_here |= busy[t * aw + sx] && !kept_busy[t * aw + sx];
                }
            }
            if fill_here && !kept_here {
                o_ind[cj * iw + ci] = a.indir_new;
            }
        }
    }
    // ---- check: no open edge but the rim, over the whole spliced mesh
    // by Vertices2 entry: two sculpt vertices may quantise to one position, they are still two vertices
    let rec_key = |r: u32| out_verts[2 * r as usize] as u64;
    let mut ecount: HashMap<(u64, u64), (i32, i32)> = HashMap::new();
    let ntot = out_idx.len() / 3;
    let mut fill_tri0 = Vec::new(); // the zero-area halves of the band
    {
        let mut t = ntk as usize;
        for (r, f) in fb.quad_infos.iter().enumerate() {
            let k = layout.order[r] as usize;
            if band_set.contains(&k) {
                fill_tri0.push(t);
            }
            t += (f.start_count >> 24) as usize;
        }
    }
    let skip: HashSet<usize> = fill_tri0.into_iter().collect();
    for t in 0..ntot {
        if skip.contains(&t) || (t < ntk as usize && {
            // kept vanilla triangle t: its zero-area test on the old numbering is the same triangle
            let p: Vec<u64> = (0..3).map(|c| pkey(&out_pos[3 * out_verts[2 * out_idx[3 * t + c] as usize] as usize..])).collect();
            p[0] == p[1] || p[1] == p[2] || p[0] == p[2]
        }) {
            continue;
        }
        for e in 0..3 {
            let (ka, kb) = (rec_key(out_idx[3 * t + e]), rec_key(out_idx[3 * t + (e + 1) % 3]));
            let c = ecount.entry((ka.min(kb), ka.max(kb))).or_default();
            c.0 += 1;
            c.1 += if ka < kb { 1 } else { -1 };
        }
    }
    let rim_key = |k: u64| {
        let x = local((k & 0xffff) as u32);
        let z = local(((k >> 32) & 0xffff) as u32);
        (x, z)
    };
    // vanilla's own open edges (its rim, by position): the spliced patch must have exactly these
    let mut vcount: HashMap<(u64, u64), i32> = HashMap::new();
    for t in 0..ntri {
        if zero_area(t) {
            continue;
        }
        for e in 0..3 {
            let (ka, kb) = (verts[2 * index[3 * t + e] as usize] as u64, verts[2 * index[3 * t + (e + 1) % 3] as usize] as u64);
            *vcount.entry((ka.min(kb), ka.max(kb))).or_default() += if ka < kb { 1 } else { -1 };
        }
    }
    let mut open = 0usize;
    let mut flipped = 0usize;
    let mut worst = String::new();
    for (&(ka, kb), &c) in &ecount {
        let was = vcount.get(&(ka, kb)).copied().unwrap_or(0);
        // as the builder's open_edges: a closed edge carries an even number of triangles (a sculpt edge may carry 4), vanilla's rim one;
        // walked the same way twice = a quad wound against its neighbour (the sculpt mesher's own, counted)
        if c.1.abs() >= 2 && c.0 % 2 == 0 {
            flipped += 1;
        }
        if c.0 % 2 == 0 || (c.0 == 1 && was.abs() == 1) {
            continue;
        }
        open += 1;
        if worst.is_empty() {
            let ((xa, za), (xb, zb)) = (rim_key(pkey(&out_pos[3 * ka as usize..])), rim_key(pkey(&out_pos[3 * kb as usize..])));
            worst = format!("({:.1}, {:.1})-({:.1}, {:.1}) used {}x (vanilla {was})", xa + a.ox, za + a.oz, xb + a.ox, zb + a.oz, c.0);
        }
    }
    open += vcount.iter().filter(|(k, &c)| c != 0 && !ecount.contains_key(k)).count();
    if open > 0 {
        return Err(refuse(format!("{name}: the spliced mesh has {open} open edges (first {worst})")));
    }
    // ---- out
    let mut o = Out { parts: Vec::new() };
    let hole_quads = hole.iter().filter(|&&h| h).count();
    let loop_xz: Vec<f64> = outer_loop.iter().flat_map(|&r| world(rec_pos(r))).collect();
    o.put::<f64>(
        "stats",
        &[
            hole_quads as f64,
            fill.lattice.len() as f64,
            fill.band.len() as f64,
            (new_ah - ah) as f64,
            new_ah as f64,
            nb as f64,
            bare_n as f64,
            nband_texels as f64,
            lo.stats.clamped as f64,
            lo.stats.miss,
            inner[0],
            inner[1],
            inner[2],
            inner[3],
            fcm.solid.iter().filter(|&&s| s).count() as f64,
            flipped as f64,
            ground3_hits as f64,
            st_pairs as f64,
            st_all as f64,
            st_at.0,
            st_at.1,
            step_aim.unwrap_or(0.0),
        ],
    );
    o.put("loop", &loop_xz);
    o.put("kept_tris", &kept_t);
    o.put("index", &out_idx);
    o.put("verts", &out_verts);
    o.put("pos", &out_pos);
    o.put("qinfo", &qi);
    o.put("tri_idx", &ti);
    o.put("group_tri", &out_gti);
    o.put("prims", &out_prims);
    o.put("buckets", &out_b);
    o.put("qbuf", &out_qb);
    o.put("bbox", &out_bbox);
    o.put("disp", &o_disp);
    o.put("normal", &o_norm);
    o.put("tmap", &o_tmap);
    o.put("duplex", &o_dup);
    o.put("color", &o_col);
    o.put("baked", &o_baked);
    o.put("indir", &o_ind);
    o.put::<i64>("sizes", &[aw as i64, new_ah as i64, iw as i64, (o_ind.len() / iw) as i64]);
    o.put("collision", &pack);
    o.put("fillmask", &fmask);
    Ok(o.bytes())
}

/// `jc3_vanilla_fill`: the sculpt baked into one vanilla LOD 9 patch (`VFillIn`). `*out` is a `Done` whose bytes (`jc3_done_get` id 0) are named parts
/// (16-byte name, u64 length, bytes); a patch without a sculpt quad gives the one part "none". Code 2 (refused): the message says why the sculpt there
/// cannot be baked (the build keeps vanilla's patch and warns).
#[no_mangle]
pub unsafe extern "C" fn jc3_vanilla_fill(w: *const Worker, a: *const VFillIn, out: *mut *mut Done) -> i32 {
    guard(|| {
        if w.is_null() || a.is_null() || out.is_null() {
            return Err(bad("jc3_vanilla_fill needs a worker, its input and an out pointer"));
        }
        // a hole too small for the fill (atlas, cull buckets, a strip that will not zip): a wider one, up to three tries; and before a wider hole, a fill
        // whose atlas does not fit vanilla's (often full) atlas gives its steep sculpt quads fewer texels: the long-edge step aim 3 -> 4.5 -> 6 m -> none
        let mut first: Option<KernelError> = None;
        let mut b = None;
        let g0 = (*a).gap;
        'gaps: for gap in [g0, g0 + 16.0, g0 + 40.0] {
            // (the one ladder, `jc3_mesher::step_aims`: just the sphere rule while `STEP_AIM_DEFAULT` is off)
            for aim in jc3_mesher::step_aims(jc3_mesher::sculpt::STEP_AIM_DEFAULT) {
                match run(&*w, &*a, gap, aim) {
                    Ok(v) => {
                        b = Some(v);
                        break 'gaps;
                    }
                    Err(e) if aim.is_some() && jc3_mesher::atlas_refused(&e) => {
                        if std::env::var_os("JC3_S3D_DEBUG").is_some() {
                            eprintln!("vanilla fill, gap {gap} m, step aim {aim:?}: {e:?}");
                        }
                        first.get_or_insert(e);
                        continue;
                    }
                    // a wider hole frees more atlas and buckets, and gives the strip and the lattice more room; the patch rim only gets closer
                    Err(KernelError::Refused(m)) if !m.contains("patch border") && !m.contains("folds over itself") => {
                        if std::env::var_os("JC3_S3D_DEBUG").is_some() {
                            eprintln!("vanilla fill, gap {gap} m: {m}");
                        }
                        first.get_or_insert(KernelError::Refused(m));
                    }
                    Err(e) => {
                        return Err(first.unwrap_or(e));
                    }
                }
                break;
            }
        }
        let b = match b {
            Some(b) => b,
            None => return Err(first.expect("a refusal")),
        };
        *out = Box::into_raw(Box::new(Done::of_bytes(b, 0)));
        Ok(())
    })
}
