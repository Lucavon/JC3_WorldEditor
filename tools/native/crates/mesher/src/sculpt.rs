//! S3D bake: the LOD 9 control mesh of a sculpted solid (`jc3_core::solid`), the general case of the cliff fold (`fold.rs`). A fold moves the ground sheet and keeps its
//! topology; a solid may change it (a tunnel through a hill is a handle), so where it was sculpted the sheet is replaced by a dual quad mesh of the field:
//!
//! * **Cells** are 4 m in X / Z, centred on the patch's 4 m lattice points (the corners of the mesher's 4 m quads), and 2 m layers in Y stacked over the ground:
//!   layer `k` spans `H + 2k + 1 .. H + 2k + 3` (a grid sheared by the ground; deeper than `DEEP_TOP` it turns to the ground's 48 m mean, `deep_corr`; around rock
//!   high over the ground the layers above it turn level, `high_frame.rs`).
//!   Where nothing was sculpted the field has the sign of `y - H`, so exactly layer -1 holds the surface and the
//!   dual mesh of those cells IS the 4 m height-field mesh: the sculpt region stitches to the mesher's own quads through their shared lattice vertices, without a seam.
//! * **Region** R = the cells a change reaches (+2 m). Their vertices are free: the mean of the cell's edge crossings (bisected: only the field's sign is trusted),
//!   pulled onto the zero set within the cell. A quad whose longest edge is under 2.8 m pulls its free corners towards their cell centres, so every 3-texel tile keeps
//!   the 1.33 m texel spacing. Cells outside R take the mesher's vertex of their lattice point.
//! * **Quads**: one per grid edge with a sign change that has an R cell around it, corners = the four cells around the edge, wound so the face points from rock to air
//!   (outward, as vanilla's bores; collision is per triangle on that side). The height-field quads with a corner in R are removed (they are the same cells' layer -1).
//! * **Patch borders**: vertices of the cells on a border line stay on it, and a quad belongs to the patch that holds its edge's midpoint (west / south border inclusive),
//!   so both patches of a border build the same rim from world data only.
//!
//! Texels are solved by the writer along the vertex directions onto the zero set (`jc3_core::solid::solve`), as a fold quad's are onto its sheet.

use crate::high_frame::HighFrame;
use crate::lattice::yraw;
use jc3_core::hash::{FxMap as HashMap, FxSet as HashSet};
use jc3_core::memo::{self, Memo};
use jc3_core::solid::{nearest, normal as solid_normal, reaches, Solid};
use jc3_core::{clip_np, ControlMesh, ControlQuad, ControlVertex, HeightSampler, KernelError};
use jc3_surface::{sphere_codes, vert_pos, xz_pack, V3};
use rayon::prelude::*;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::Arc;

/// The gate on free vertices (S3D-R pass 7): at most this far from the zero set (m) after the repairs ...
pub const OFF_FREE: f64 = 2.5;
/// ... and a vertex held in its patch-border plane (both patches' rim) at most this far: where a wall crosses the plane at a slant it floats in the air.
pub const OFF_BORDER: f64 = 3.5;
/// Cell edge (m): the mesher's smallest quad.
pub const CELL: f64 = 4.0;
/// What a change reaches beyond its bricks (m): R covers it, so the cells outside R see the plain ground.
pub const MARGIN: f64 = 2.0;
/// How far a free vertex may sit from its cell centre in X and Z (m): anywhere in the cell, short of its walls.
pub const HALF: f64 = CELL / 2.0 - 0.05;
/// How far a free vertex may leave its layer up or down (m): the layers lean with the ground (3.5 m over a cell on a 40 degree slope), so a level floor
/// crosses a cell where the layer's middle is well above or below it. Two stacked vertices may then come close; the spacing rule needs only the 4 m across.
pub const LEAN: f64 = 1.5;
/// The same for a vertex on a patch border, along the border: two of them side by side stay 4 - 2 x 0.6 = 2.8 m apart (`MIN_EDGE`) without the repair.
pub const BOX: f64 = 0.6;
/// The shortest longest-edge a sculpt quad may have (m): its 3-texel tile then keeps 1.4 m texels (>= 1.33 m, `MIN_TEXEL_SPACING`; finer renders black at 64-128 m).
/// A quad under it pulls its free corners towards their cell centres (4 m apart side by side) until it fits.
pub const MIN_EDGE: f64 = 2.8;
/// The texel step a sculpt quad's longest edge (at corner 00) aims at (m): a quad taller than a cell (a steep face: the dual quads between two columns
/// whose ground steps 11 m on a 70 degree flank) takes the smallest of the 3 / 5 / 9 / 17-texel tiles that keeps its step under this, never under the
/// 1.33 m floor. More texels where the surface is long, no new vertex (S3D-B2, build/s3d/board/b2-refine-design.md).
pub const STEP_AIM: f64 = 3.0;
/// The aim `sculpt_mesh` and `MeshParams::new` use: OFF until a shared-edge rule conforms the texels where quads of different tiles meet (S3D-K2's
/// review: mixed-tile edges open slits up to 2.29 m; orchestrator, orch-publish-hold-refine.md). `Some(STEP_AIM)` turns the rule on.
pub const STEP_AIM_DEFAULT: Option<f64> = None;
/// The longest a sculpt quad's longest edge may be against its shortest: a sliver beyond it (two vertices on one surface point) fans its texels'
/// directions apart, a stretched fin in the game (S3D-G, test 10). The sliver repair moves the short edge's ends apart.
pub const MAX_ASPECT: f64 = 6.0;
/// A LOD 9 patch's quads in the engine (`patchmesh::MAX_QUADS_LOD9`).
pub const MAX_PATCH_QUADS: usize = 8192;
/// Over this many quads `sculpt_mesh` coarsens the sculpt (0.5 / 1 / 2 m) before it would refuse: room for the live converter's seam skirts under 8192.
pub const SCULPT_BUDGET: usize = 7680;
/// Layer height (m). Half the cell edge: the layers lean with the ground (3.5 m over a cell on a 40 degree slope), and a low layer keeps a cell from holding two
/// sheets (a bore's floor and its ceiling) whose one vertex would then float between them. The spacing rule only needs the 4 m across (see BOX).
pub const LAYER: f64 = 2.0;
/// The farthest a border cell's piece may reach from its off-plane vertex (border ownership, `cell_free`): one cell. A wider piece keeps its vertex
/// in the border plane.
pub const OWN_SPREAD: f64 = CELL;
/// How far around a change the mesher must cut 4 m quads (m): R, its ring and one more cell.
pub const FINE: f64 = MARGIN + 3.0 * CELL;

fn refuse(m: String) -> KernelError {
    KernelError::Refused(m)
}

/// The layers' frame deep under the ground (S3D-K2, the streaks and folds at zoo-sculpt3d's z = 6144): the layers stop leaning with the ground and follow its
/// mean over a 48 m square (`deep_ground`) instead. Under a steep ground far above (the zoo bore: 60 degrees ALONG the bore, 70 m above it) a 2 m layer climbs
/// 7 m over one 4 m cell and spans the bore from floor to ceiling; a border vertex (held in its plane, 0.6 m along it) then made quads standing in the plane
/// from floor to ceiling, their texels streaked down the wall. World data only, so both patches of a border build the same nodes.
/// How deep under the ground the layers still lean with it fully (m): the surface, the height-field ring and every change shallower keep their cells.
pub const DEEP_TOP: f64 = 8.0;
/// The least depth (m) over which the frame turns from the ground to its mean; it is at least twice their difference, so each layer stays 1 .. 3 m.
pub const DEEP_SPAN: f64 = 8.0;
/// The mean's square: half its side and its sample step (m). (A 32-64 m bilinear lattice instead fixed the zoo or a broad 63-degree ridge, never both.)
pub const DEEP_HALF: f64 = 24.0;
pub const DEEP_STEP: f64 = 6.0;

/// The ground's mean over the `DEEP_HALF` square around (x, z), sampled every `DEEP_STEP` m.
fn deep_ground(h: &HeightSampler<'_>, x: f64, z: f64) -> f64 {
    let n = (DEEP_HALF / DEEP_STEP).round() as i64;
    let mut acc = 0.0;
    for j in -n..=n {
        for i in -n..=n {
            acc += h.base_height(x + i as f64 * DEEP_STEP, z + j as f64 * DEEP_STEP);
        }
    }
    acc / ((2 * n + 1) * (2 * n + 1)) as f64
}

/// The frame's correction of node level k (`H + LAYER k + LAYER / 2`, H = the ground `g`) towards `gd` = `deep_ground` there: exactly 0 down to `DEEP_TOP`.
#[inline(always)]
fn deep_corr(g: f64, gd: f64, k: i64) -> f64 {
    let lo = LAYER * k as f64 + LAYER / 2.0;
    if -lo <= DEEP_TOP {
        return 0.0;
    }
    let span = DEEP_SPAN.max(2.0 * (gd - g).abs());
    let w = ((DEEP_TOP + span + lo) / span).clamp(0.0, 1.0);
    (gd - g) * (1.0 - w)
}

/// Does the world box (x0, z0)-(x1, z1) come close enough to a change that the mesher must cut it into 4 m quads?
pub fn near(s: &dyn Solid, x0: f64, z0: f64, x1: f64, z1: f64) -> bool {
    s.changed(x0 - FINE, z0 - FINE, x1 + FINE, z1 + FINE)
}

#[inline(always)]
fn sub(a: V3, b: V3) -> V3 {
    [a[0] - b[0], a[1] - b[1], a[2] - b[2]]
}
#[inline(always)]
fn cross(a: V3, b: V3) -> V3 {
    [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]]
}
#[inline(always)]
fn dot(a: V3, b: V3) -> f64 {
    a[0] * b[0] + a[1] * b[1] + a[2] * b[2]
}
#[inline(always)]
fn len(a: V3) -> f64 {
    dot(a, a).sqrt()
}

/// What `sculpt_mesh` did, for the stats and the tests.
#[derive(Clone, Debug, Default, PartialEq)]
pub struct SculptStats {
    pub region_cells: usize,
    pub removed: usize,
    pub quads: usize,
    pub free_vertices: usize,
    /// Free vertices more than 0.5 m off the zero set (their cell or the spacing repair kept them there; the texels still land on it).
    pub off_surface: usize,
    /// Quads the spacing repair pulled together (counted per round).
    pub pulled: usize,
    /// Free vertices further than `OFF_FREE` (border-plane ones: `OFF_BORDER`) from the zero set after the repairs (a stat; `patch_mesh` says them with
    /// JC3_S3D_DEBUG), and where: position and distance (None: over 8 m).
    pub off_vertices: usize,
    pub off_where: Vec<(V3, Option<f64>)>,
    /// Quads removed by Optimize regions (`Solid::coarse`, `coarsen`).
    pub coarsened: usize,
    /// The tolerance the quad budget had to coarsen the sculpt to (0: none needed).
    pub budget_tol: f64,
    /// Patch-local positions of the border-cell vertices off their border plane: rim points for `fold::open_edges` (border ownership).
    pub rim_extra: Vec<[f64; 3]>,
    /// Sculpt quads still over `MAX_ASPECT` after the repair (a sliver whose short edge has only border ends, or one the 8 rounds did not end; S3D-R S-3).
    pub slivers_left: usize,
    /// The worst sculpt quad aspect (longest / shortest edge) after the repair and Optimize.
    pub worst_aspect: f64,
}

/// The dual grid of one patch's sculpt (`sculpt_grid`).
pub struct Grid<'a> {
    h: &'a HeightSampler<'a>,
    ox: f64,
    oz: f64,
    /// R per cell column (a, b), a, b in 0..=N.
    r: Vec<bool>,
    /// Per node column (i, j), i, j in 0..=N + 1: near R, its ground, its field per layer from `k0`.
    near: Vec<bool>,
    hn: Vec<f64>,
    /// Per node column: `deep_ground` there.
    gd: Vec<f64>,
    /// The levels around rock high over the ground (None: no such rock, every layer leans with the ground).
    high: Option<HighFrame>,
    f: Vec<f64>,
    k0: i64,
    nk: usize,
}

/// Cells per side, 0..=N (the border columns are shared with the neighbours).
const N: usize = 128;
const NN: usize = N + 2;

impl Grid<'_> {
    #[inline(always)]
    fn rc(&self, a: i64, b: i64) -> bool {
        (0..=N as i64).contains(&a) && (0..=N as i64).contains(&b) && self.r[b as usize * (N + 1) + a as usize]
    }
    /// The warped node (i, j, k).
    #[inline(always)]
    fn node(&self, i: usize, j: usize, k: i64) -> V3 {
        let (x, z) = (self.ox + CELL * i as f64 - CELL / 2.0, self.oz + CELL * j as f64 - CELL / 2.0);
        if !self.near[j * NN + i] {
            return [x, self.h.base_height(x, z) + LAYER * k as f64 + LAYER / 2.0 + self.corr(x, z, k), z];
        }
        [x, level(self.high.as_ref(), self.hn[j * NN + i], self.gd[j * NN + i], j * NN + i, k), z]
    }
    /// `deep_ground` at (x, z): bilinear between the node columns around it (each computed once), directly where one is not sampled.
    fn deep_at(&self, x: f64, z: f64) -> f64 {
        let (fi, fj) = ((x - self.ox + CELL / 2.0) / CELL, (z - self.oz + CELL / 2.0) / CELL);
        let (i, j) = (fi.floor(), fj.floor());
        if i >= 0.0 && j >= 0.0 && (i as usize) < NN - 1 && (j as usize) < NN - 1 {
            let (i, j, u, v) = (i as usize, j as usize, fi - i, fj - j);
            let at = |i: usize, j: usize| j * NN + i;
            if [at(i, j), at(i + 1, j), at(i, j + 1), at(i + 1, j + 1)].iter().all(|&a| self.near[a]) {
                let g = |i: usize, j: usize| self.gd[at(i, j)];
                return (g(i, j) * (1.0 - u) + g(i + 1, j) * u) * (1.0 - v) + (g(i, j + 1) * (1.0 - u) + g(i + 1, j + 1) * u) * v;
            }
        }
        deep_ground(self.h, x, z)
    }
    /// What the frame adds to `H + LAYER k + LAYER / 2` at any (x, z): a vertex's own layer frame (`deep_corr`, `HighFrame`).
    fn corr(&self, x: f64, z: f64, k: i64) -> f64 {
        if let (true, Some(hf)) = (k >= 1, &self.high) {
            let (fi, fj) = ((x - self.ox + CELL / 2.0) / CELL, (z - self.oz + CELL / 2.0) / CELL);
            let (i, j) = (fi.floor(), fj.floor());
            if i >= 0.0 && j >= 0.0 && (i as usize) < NN - 1 && (j as usize) < NN - 1 {
                if let Some(y) = hf.between(i as usize, j as usize, fi - i, fj - j, k) {
                    return y - self.h.base_height(x, z) - (LAYER * k as f64 + LAYER / 2.0);
                }
            }
            return 0.0;
        }
        if -(LAYER * k as f64 + LAYER / 2.0) <= DEEP_TOP {
            return 0.0;
        }
        deep_corr(self.h.base_height(x, z), self.deep_at(x, z), k)
    }
    /// The field at node (i, j, k): sampled near R inside the changes' height, else the plain ground (the sign of the layer).
    #[inline(always)]
    fn f(&self, i: usize, j: usize, k: i64) -> f64 {
        let at = j * NN + i;
        if self.near[at] {
            let kk = k - self.k0;
            if kk >= 0 && (kk as usize) < self.nk {
                return self.f[at * self.nk + kk as usize];
            }
        }
        LAYER * k as f64 + LAYER / 2.0
    }
    #[inline(always)]
    fn air(&self, i: usize, j: usize, k: i64) -> bool {
        self.f(i, j, k) > 0.0
    }
}

/// The height of level k at node column `at` over the ground `g` (`gd` = `deep_ground` there).
#[inline(always)]
fn level(high: Option<&HighFrame>, g: f64, gd: f64, at: usize, k: i64) -> f64 {
    high.and_then(|hf| hf.level(at, k)).unwrap_or_else(|| g + LAYER * k as f64 + LAYER / 2.0 + deep_corr(g, gd, k))
}

/// Stage times of `sculpt_mesh` on stderr when `JC3_S3D_DEBUG` is set (profiling only).
/// `lap(what)` starts the section `what` (the time printed with a label is that section's, up to the next lap or `done`).
struct Timer {
    on: bool,
    t: std::time::Instant,
    cur: &'static str,
    laps: Vec<(&'static str, f64)>,
}
impl Timer {
    fn new() -> Timer {
        Timer { on: std::env::var_os("JC3_S3D_DEBUG").is_some(), t: std::time::Instant::now(), cur: "start", laps: Vec::new() }
    }
    fn lap(&mut self, what: &'static str) {
        if self.on {
            self.laps.push((self.cur, self.t.elapsed().as_secs_f64() * 1e3));
            self.cur = what;
            self.t = std::time::Instant::now();
        }
    }
    fn done(&mut self, name: &str) {
        if self.on {
            self.lap("");
            eprintln!("{name}: sculpt_mesh ms {:?}", self.laps);
        }
    }
}

/// A free vertex of the dual mesh, before the spacing repair: its position and cell.
#[derive(Clone)]
struct Free {
    p: V3,
    cx: f64,
    cz: f64,
    lo_s: f64,
    /// Its layer.
    k: i64,
    on_x: bool,
    on_z: bool,
    /// Half size of its box in X / Z: HALF, halved by each repair that moves it.
    bx: f64,
    /// A border-cell vertex off its border plane (its piece does not meet the plane): a rim point of both patches all the same.
    off_plane: bool,
    /// A border vertex's direction: the mean of the field normals at its piece's crossings (world data only, so both patches give it the same).
    rim_dir: Option<V3>,
}

/// A cell's 12 edges as pairs of its local nodes (node n = dx + 2 dz + 4 dlayer).
const EDGES: [(usize, usize); 12] = [(0, 1), (2, 3), (4, 5), (6, 7), (0, 2), (1, 3), (4, 6), (5, 7), (0, 4), (1, 5), (2, 6), (3, 7)];
/// A cell's 6 faces, corners in cyclic order.
const FACES: [[usize; 4]; 6] = [[0, 1, 3, 2], [4, 5, 7, 6], [0, 2, 6, 4], [1, 3, 7, 5], [0, 1, 5, 4], [2, 3, 7, 6]];

fn edge_of(n0: usize, n1: usize) -> usize {
    EDGES.iter().position(|&(a, b)| (a, b) == (n0, n1) || (b, a) == (n0, n1)).expect("a cell edge")
}

/// The cell (a, b, k)'s 8 nodes (a..a+1, b..b+1, layers k..k+1), local order.
fn cell_nodes(a: i64, b: i64, k: i64) -> [(usize, usize, i64); 8] {
    let (ia, jb) = (a as usize, b as usize);
    [(ia, jb, k), (ia + 1, jb, k), (ia, jb + 1, k), (ia + 1, jb + 1, k), (ia, jb, k + 1), (ia + 1, jb, k + 1), (ia, jb + 1, k + 1), (ia + 1, jb + 1, k + 1)]
}

/// The surface pieces of cell (a, b, k) (manifold dual contouring): its crossed edges joined through its faces. A face with two crossings joins them; one
/// with four (a saddle) pairs them by the asymptotic decider from the face's own four values, which does not depend on the corner order, so the two cells of
/// a face (and the two patches of a border) pair it alike. Returns per local edge its piece (255 = not crossed) and the number of pieces. One vertex per
/// piece: a cell holding two separate pieces (a bore's wall and the hillside) no longer pinches them into one vertex (4 quads on an edge: S3D-K, Z-3).
fn cell_pieces(gr: &Grid<'_>, a: i64, b: i64, k: i64, flip: [bool; 6]) -> ([u8; 12], u8) {
    let nodes = cell_nodes(a, b, k);
    let f: [f64; 8] = std::array::from_fn(|n| gr.f(nodes[n].0, nodes[n].1, nodes[n].2));
    let crossed = |e: usize| (f[EDGES[e].0] > 0.0) != (f[EDGES[e].1] > 0.0);
    let mut parent: [usize; 12] = std::array::from_fn(|e| e);
    fn find(p: &mut [usize; 12], mut x: usize) -> usize {
        while p[x] != x {
            p[x] = p[p[x]];
            x = p[x];
        }
        x
    }
    let join = |p: &mut [usize; 12], x: usize, y: usize| {
        let (rx, ry) = (find(p, x), find(p, y));
        if rx != ry {
            p[rx.max(ry)] = rx.min(ry);
        }
    };
    for (fi, face) in FACES.into_iter().enumerate() {
        let es: [usize; 4] = std::array::from_fn(|i| edge_of(face[i], face[(i + 1) % 4]));
        let cut: Vec<usize> = (0..4).filter(|&i| crossed(es[i])).collect();
        match cut.len() {
            2 => join(&mut parent, es[cut[0]], es[cut[1]]),
            4 => {
                let v: [f64; 4] = std::array::from_fn(|i| f[face[i]]);
                // the bilinear saddle's value: air there joins the two air corners, so each rock corner is cut off alone (and the other way round)
                let den = v[0] + v[2] - v[1] - v[3];
                let air_joined = (den == 0.0 || (v[0] * v[2] - v[1] * v[3]) / den > 0.0) != flip[fi];
                for i in 0..4 {
                    if (v[i] > 0.0) != air_joined {
                        // corner i is cut off: its two edges are one piece
                        join(&mut parent, es[(i + 3) % 4], es[i]);
                    }
                }
            }
            _ => {}
        }
    }
    let mut piece = [255u8; 12];
    let mut n = 0u8;
    let mut label = [255u8; 12];
    for e in 0..12 {
        if crossed(e) {
            let r = find(&mut parent, e);
            if label[r] == 255 {
                label[r] = n;
                n += 1;
            }
            piece[e] = label[r];
        }
    }
    (piece, n)
}

/// The cell across face `f` (FACES order) and that face's index there.
fn across(c: (i64, i64, i64), f: usize) -> ((i64, i64, i64), usize) {
    let (a, b, k) = c;
    match f {
        0 => ((a, b, k - 1), 1),
        1 => ((a, b, k + 1), 0),
        2 => ((a - 1, b, k), 3),
        3 => ((a + 1, b, k), 2),
        4 => ((a, b - 1, k), 5),
        _ => ((a, b + 1, k), 4),
    }
}

/// Does face `f` of a cell with pieces `pc` put all four of its crossings into one piece (a saddle face whose two curves one tube's wall holds)?
fn face_one_piece(pc: &[u8; 12], f: usize) -> bool {
    let es: [usize; 4] = std::array::from_fn(|i| edge_of(FACES[f][i], FACES[f][(i + 1) % 4]));
    es.iter().all(|&e| pc[e] != 255) && es.iter().all(|&e| pc[e] == pc[es[0]])
}

/// The tube rule (S3D-K, G's test 8 run 3): a saddle face whose two curves both cells around it hold in ONE piece each (a tube of air or rock thinner than
/// a cell passing through the face, or a wavy sheet's saddle) would put four quads on one dual edge. Such a face flips its decider, which splits the curves
/// into two pieces on each side. Faces are decided one at a time in a fixed order over all of `cells`, each from both cells' pieces with the flips decided
/// so far, and the pass repeats until nothing changes: two flips in one cell can join its curves again (S3D-K2: Noise strength 3 left six such edges when
/// every candidate face flipped at once), so a later face flips back what an earlier one did not settle. Both cells of a face read the same flip; a face of a
/// border cell never flips, so both patches of a border build the same rim. Returns the flips per cell (cells without one are absent).
fn tube_flips(gr: &Grid<'_>, cells: &[(i64, i64, i64)]) -> HashMap<(i64, i64, i64), [bool; 6]> {
    let border = |c: (i64, i64, i64)| c.0 <= 0 || c.0 >= N as i64 || c.1 <= 0 || c.1 >= N as i64;
    let mut cand: Vec<((i64, i64, i64), usize)> = Vec::new();
    for &c in cells {
        if border(c) {
            continue;
        }
        let own = cell_pieces(gr, c.0, c.1, c.2, [false; 6]);
        for f in [1usize, 3, 5] {
            let (n, nf) = across(c, f);
            if border(n) || !gr.rc(n.0, n.1) || !face_one_piece(&own.0, f) {
                continue;
            }
            if face_one_piece(&cell_pieces(gr, n.0, n.1, n.2, [false; 6]).0, nf) {
                cand.push((c, f));
            }
        }
    }
    cand.sort_unstable();
    cand.dedup();
    let mut flips: HashMap<(i64, i64, i64), [bool; 6]> = HashMap::default();
    for _ in 0..8 {
        let mut changed = false;
        for &(c, f) in &cand {
            let (n, nf) = across(c, f);
            let (fc, fnb) = (flips.get(&c).copied().unwrap_or([false; 6]), flips.get(&n).copied().unwrap_or([false; 6]));
            if face_one_piece(&cell_pieces(gr, c.0, c.1, c.2, fc).0, f) && face_one_piece(&cell_pieces(gr, n.0, n.1, n.2, fnb).0, nf) {
                flips.entry(c).or_insert([false; 6])[f] ^= true;
                flips.entry(n).or_insert([false; 6])[nf] ^= true;
                changed = true;
            }
        }
        if !changed {
            break;
        }
    }
    flips
}

/// `cell_free` from the solid's memo where it has the vertex: besides the field near the cell it depends on the cell, its piece and its layers' levels.
#[allow(clippy::too_many_arguments)]
fn cell_kept(gr: &Grid<'_>, s: &dyn Solid, h: &HeightSampler<'_>, name: &str, a: i64, b: i64, k: i64, mask: u16) -> Result<Free, KernelError> {
    let Some(m) = s.memo() else { return cell_free(gr, s, h, name, a, b, k, mask) };
    let (cx, cz) = (gr.ox + CELL * a as f64, gr.oz + CELL * b as f64);
    let (on_x, on_z) = (a == 0 || a == N as i64, b == 0 || b == N as i64);
    // (its layer's levels at the four node columns, the ones under and over it too: a border vertex may lie there)
    let (i, j) = (a as usize, b as usize);
    let mut q = [0u64; 23];
    let mut n = 0;
    let mut say = |v: u64| {
        q[n] = v;
        n += 1;
    };
    say(k as u64);
    say(mask as u64 | (on_x as u64) << 16 | (on_z as u64) << 17);
    say(cx.to_bits());
    say(cz.to_bits());
    say(cell_nodes(a, b, k).iter().enumerate().fold(0, |m, (n, c)| m | (gr.air(c.0, c.1, c.2) as u64) << n));
    let (mut lo, mut hi) = (f64::MAX, f64::MIN);
    for l in k - 1..=k + 2 {
        for c in [(i, j), (i + 1, j), (i, j + 1), (i + 1, j + 1)] {
            let y = gr.node(c.0, c.1, l)[1];
            (lo, hi) = (lo.min(y), hi.max(y));
            say(y.to_bits());
        }
    }
    // (a column that leaves the ground's layers and one that keeps them blend otherwise inside the cell)
    let on = |c: (usize, usize)| gr.high.as_ref().is_some_and(|f| f.level(c.1 * NN + c.0, 1).is_some()) as u64;
    say(on((i, j)) | on((i + 1, j)) << 1 | on((i, j + 1)) << 2 | on((i + 1, j + 1)) << 3);
    say(gr.high.is_some() as u64);
    let f = m.keep([cx, lo, cz], q.into_iter(), || {
        // (what it reads: the cell and its levels, a search's reach of 4 m around a point in it, a border vertex up and down its crossings' span)
        let (r, up) = (CELL / 2.0 + 4.0 + 1.0, hi - lo + LAYER + LEAN + 4.0 + 1.0);
        (cell_free(gr, s, h, name, a, b, k, mask).ok(), [cx - r, lo - up, cz - r, cx + r, hi + up, cz + r])
    });
    match &*f {
        Some(f) => Ok(f.clone()),
        None => cell_free(gr, s, h, name, a, b, k, mask),
    }
}

/// The free vertex of one surface piece of R cell (a, b, k) (`mask`: its edges, bit per local edge): the mean of those edges' crossings, clamped to its cell,
/// then onto the nearest crossing within 2 m. A function of the cell alone (cells are made on several threads).
fn cell_free(gr: &Grid<'_>, s: &dyn Solid, h: &HeightSampler<'_>, name: &str, a: i64, b: i64, k: i64, mask: u16) -> Result<Free, KernelError> {
    let (cx, cz) = (gr.ox + CELL * a as f64, gr.oz + CELL * b as f64);
    // the cell's 8 nodes and its piece's edges' crossings
    let nodes = cell_nodes(a, b, k);
    // the crossings by bisection on each edge: the field is a distance only near the strokes (elsewhere it jumps to the ground's value at the bricks'
    // borders), so only its sign is trusted
    let mut m = [0.0f64; 3];
    let mut cnt = 0.0;
    let mut xs: Vec<V3> = Vec::with_capacity(12);
    for (e, (e0, e1)) in EDGES.into_iter().enumerate() {
        if mask & (1 << e) == 0 {
            continue;
        }
        let (n0, n1) = (nodes[e0], nodes[e1]);
        let (f0, f1) = (gr.f(n0.0, n0.1, n0.2), gr.f(n1.0, n1.1, n1.2));
        if (f0 > 0.0) != (f1 > 0.0) {
            let (mut lo, mut hi) = (gr.node(n0.0, n0.1, n0.2), gr.node(n1.0, n1.1, n1.2));
            let lo_air = f0 > 0.0;
            for _ in 0..10 {
                let mid = [(lo[0] + hi[0]) / 2.0, (lo[1] + hi[1]) / 2.0, (lo[2] + hi[2]) / 2.0];
                if (s.dist(mid, h) > 0.0) == lo_air {
                    lo = mid;
                } else {
                    hi = mid;
                }
            }
            let q = [(lo[0] + hi[0]) / 2.0, (lo[1] + hi[1]) / 2.0, (lo[2] + hi[2]) / 2.0];
            for c in 0..3 {
                m[c] += q[c];
            }
            xs.push(q);
            cnt += 1.0;
        }
    }
    if cnt == 0.0 {
        return Err(refuse(format!("{name}: a sculpt cell without a crossing (internal)")));
    }
    let (on_x, on_z) = (a == 0 || a == N as i64, b == 0 || b == N as i64);
    let lo_s = LAYER * k as f64 + LAYER / 2.0; // layer k spans H + lo_s .. H + lo_s + LAYER
    // a border vertex stays within BOX of its centre along the border (the spacing repair below may not move it: the patch beyond decides by its own quads)
    let (hx, hz) = if on_x || on_z { (BOX, BOX) } else { (HALF, HALF) };
    let clampv = |p: V3| -> V3 {
        let x = if on_x { cx } else { clip_np(p[0], cx - hx, cx + hx) };
        let z = if on_z { cz } else { clip_np(p[2], cz - hz, cz + hz) };
        let g = h.base_height(x, z);
        let (c0, c1) = (gr.corr(x, z, k), gr.corr(x, z, k + 1));
        [x, g + clip_np(p[1] - g, lo_s - LEAN + c0, lo_s + LAYER + LEAN + c1), z]
    };
    let mut p = clampv([m[0] / cnt, m[1] / cnt, m[2] / cnt]);
    // onto the zero set where the cell lets it: the nearest crossing within 2 m (a border vertex moves along its border plane only)
    let mean = [m[0] / cnt, m[1] / cnt, m[2] / cnt];
    // (a border vertex searches in its border plane only, where a wall crossing the plane at a slant can be up to a cell away: 4 m)
    if let Some((t, d)) = nearest(s, h, p, 2.0, (on_x, on_z)).or_else(|| nearest(s, h, p, 4.0, (on_x, on_z))) {
        p = clampv([p[0] + d[0] * t, p[1] + d[1] * t, p[2] + d[2] * t]);
    } else if !on_x && !on_z {
        // no zero set within reach of the crossings' mean (they lie on a curved piece around it): the crossing nearest to the mean, which is on it
        let mut best: Option<(f64, V3)> = None;
        for &q in &xs {
            let d2 = (q[0] - mean[0]).powi(2) + (q[1] - mean[1]).powi(2) + (q[2] - mean[2]).powi(2);
            if best.is_none_or(|(b, _)| d2 < b) {
                best = Some((d2, q));
            }
        }
        if let Some((_, q)) = best {
            p = clampv(q);
        }
    }
    let mut off_plane = false;
    if on_x || on_z {
        // a border-plane vertex onto the zero set straight up or down (S3D-R P7-6: the slot with a floor ledge where a bore crosses a patch border). In the
        // border plane a bore's wall runs as lines along it, which the BOX and layer clamps above kept it off by up to 3 m. X / Z stay (BOX keeps side-by-side
        // border vertices apart; the plane is the rim's), and the search uses world data only, so both patches make the same vertex.
        // (from the crossings' mean height: it lies on the cell's own edges, where the layer clamp, measured from the ground at the vertex's X / Z on a
        // steep slope, can sit 4 m away)
        let p0 = p;
        p[1] = mean[1];
        let air = s.dist(p, h) > 0.0;
        let at = |y: f64| s.dist([p[0], y, p[2]], h) > 0.0;
        let mut t = 0.0;
        let mut found = false;
        // (as far as the piece's own crossings reach up or down, plus LEAN: the layers lean with the ground, and under a steep ground far above a 2 m layer
        // spans a bore from floor to wall, its crossings up to 6 m from their mean; with LAYER + LEAN alone such a vertex stayed in the bore's air: the slot)
        let span = xs.iter().map(|q| (q[1] - mean[1]).abs()).fold(0.0, f64::max);
        let vreach = (span + LEAN).max(LAYER + LEAN);
        'search: while t < vreach {
            for sg in [1.0, -1.0] {
                let (y0, y1) = (p[1] + sg * t, p[1] + sg * (t + 0.25));
                if at(y1) != air {
                    let (mut lo, mut hi) = (y0, y1);
                    for _ in 0..20 {
                        let mid = 0.5 * (lo + hi);
                        if at(mid) == air {
                            lo = mid;
                        } else {
                            hi = mid;
                        }
                    }
                    p[1] = 0.5 * (lo + hi);
                    found = true;
                    break 'search;
                }
            }
            t += 0.25;
        }
        if !found {
            // in the middle of a bore's height (floor and ceiling beyond that reach), the cell's piece meets the plane further along the border than BOX: the
            // in-plane nearest crossing within 4 m, kept if it stays in the cell along the border (HALF) and within a layer more of its own
            if let Some((t, d)) = nearest(s, h, p, 4.0, (on_x, on_z)) {
                let q = [p[0] + d[0] * t, p[1] + d[1] * t, p[2] + d[2] * t];
                let g = h.base_height(q[0], q[2]);
                let along_ok = if on_x { (q[2] - cz).abs() <= HALF } else { (q[0] - cx).abs() <= HALF };
                if along_ok && q[1] - g >= lo_s - LAYER - LEAN + gr.corr(q[0], q[2], k - 1) && q[1] - g <= lo_s + 2.0 * LAYER + LEAN + gr.corr(q[0], q[2], k + 2) {
                    p = q;
                    found = true;
                }
            }
            if !found {
                // the piece does not meet the plane (S3D-K, border ownership): no vertex in the plane but the crossing of the piece nearest its mean, which is
                // ON the surface and in the cell. Computed from the cell alone, so both patches put the same vertex there; it is a rim point of both (their
                // shared rim leaves the plane by up to HALF there) and the repairs never move it.
                // Only for a compact piece: every crossing of it within `OWN_SPREAD` of that vertex. The quads around the piece's edges all meet at the
                // vertex, so a piece spread wider (a 2 m layer sheared by a steep ground far above, spanning a bore from floor to wall) gets quads cutting
                // across the bore's air: on zoo-sculpt3d 9_11_43 no single crossing kept both patches' texels within `solid::APPROX` (S3D-K2, measured
                // per crossing). Such a piece keeps the in-plane vertex `p0`, whose texels reach the surface.
                let best = xs.iter().copied().min_by(|q, r| {
                    let d = |v: &V3| (v[0] - mean[0]).powi(2) + (v[1] - mean[1]).powi(2) + (v[2] - mean[2]).powi(2);
                    d(q).total_cmp(&d(r))
                });
                let compact = |q: &V3| xs.iter().all(|r| ((q[0] - r[0]).powi(2) + (q[1] - r[1]).powi(2) + (q[2] - r[2]).powi(2)).sqrt() <= OWN_SPREAD);
                match best {
                    Some(q) if compact(&q) => {
                        p = q;
                        off_plane = true;
                    }
                    _ => p = p0,
                }
            }
        }
    }
    // a border vertex's direction: the surface its whole piece stands for, not the normal at its own point. On a floor or ceiling vertex beside a wall just
    // beyond the plane that normal is vertical, so the texels of the quads in the plane slid up or down and stayed in the bore's air (S3D-G's curtains at
    // z = 6144); along the piece's mean normal they reach the wall
    let rim_dir = if on_x || on_z {
        let mut acc = [0.0f64; 3];
        for q in &xs {
            let n = solid_normal(s, h, *q, 0.25);
            for c in 0..3 {
                acc[c] += n[c];
            }
        }
        let l = len(acc);
        (l > 1e-9).then(|| [acc[0] / l, acc[1] / l, acc[2] / l])
    } else {
        None
    };
    Ok(Free { p, cx, cz, lo_s, k, on_x, on_z, bx: HALF, off_plane, rim_dir })
}

/// The largest quad a coarsened quad may become: its radius around the centre plus the texels' 2 m reach fits tile 5's sphere codes (27.7 m).
const COARSE_RAD: f64 = 4.0 * 1.7320508075688772 * 4.0 - 2.0;
/// How far a coarsened quad's normal may turn from what it was (cos 60 degrees).
const COARSE_COS: f64 = 0.5;

/// A texel's residual over which its direction counts as missing the surface (m).
const AIM_OFF: f64 = 0.5;

/// The direction for a vertex at `p` (world) whose own `d` does not reach the surface: `d` turned towards the nearest rock point in steps, the first that lands on it.
/// None: `d` reaches it, or nothing within reach does.
fn aim_at_surface(s: &dyn Solid, h: &HeightSampler<'_>, p: V3, d: V3) -> Option<V3> {
    let off = |d: V3| jc3_core::solid::solve(s, h, &[p], &[d]).2[0];
    if off(d) <= AIM_OFF {
        return None;
    }
    let (_, to) = nearest(s, h, p, jc3_core::solid::REACH, (false, false))?;
    let out = if s.dist(p, h) > 0.0 { to.map(|c| -c) } else { to };
    (1..=4).find_map(|k| {
        let w = k as f64 / 4.0;
        let v: V3 = std::array::from_fn(|c| d[c] * (1.0 - w) + out[c] * w);
        let l = len(v);
        let v = v.map(|c| c / l.max(1e-9));
        (l > 1e-3 && off(v) <= AIM_OFF).then_some(v)
    })
}

/// The sculpt tool Optimize: within `Solid::coarse` regions, collapse sculpt quads along a diagonal (two opposite corners merge into one vertex on the zero set)
/// while every quad around stays within the region's tolerance of the zero set, turns its normal by at most 60 degrees, keeps its winding against its grid edge,
/// keeps a longest edge of at least `MIN_EDGE` and fits tile 5. Only quads of four free vertices off the patch borders (and away from the ring that stitches to the
/// height field) collapse, and their other two corners keep three or more quads: the rim and the stitch stay as they were, and the mesh stays a closed quad mesh.
/// Quads in order, the lower vertex index kept: the same input gives the same mesh (live preview = bake). Returns the number of quads removed.
fn coarsen(sq: &mut Vec<([(i64, i64, i64); 4], V3, V3)>, sverts: &mut Vec<[u32; 4]>, free: &mut [Free], base: u32, s: &dyn Solid, h: &HeightSampler<'_>, patch: [f64; 3], force: Option<f64>) -> usize {
    let nf = free.len();
    // (`force`: the quad budget's tolerance everywhere, the larger of it and an Optimize region's)
    let tol: Vec<Option<f64>> = free.iter().map(|f| if f.on_x || f.on_z { None } else { match (s.coarse(f.p), force) { (Some(a), Some(b)) => Some(a.max(b)), (a, b) => a.or(b) } }).collect();
    if tol.iter().all(|t| t.is_none()) {
        return 0;
    }
    let fi = |v: u32| -> Option<usize> { (v >= base).then(|| (v - base) as usize) };
    let mut alive = vec![true; sverts.len()];
    let mut inc: Vec<Vec<usize>> = vec![Vec::new(); nf];
    for (n, c) in sverts.iter().enumerate() {
        for &v in c {
            if let Some(i) = fi(v) {
                inc[i].push(n);
            }
        }
    }
    let quad_n = |p: &[V3; 4]| -> V3 {
        // the cycle's area vector (twice the projected area): (c2 - c0) x (c3 - c1)
        cross(sub(p[2], p[0]), sub(p[3], p[1]))
    };
    let unit = |v: V3| -> Option<V3> {
        let l = len(v);
        (l > 1e-9).then(|| [v[0] / l, v[1] / l, v[2] / l])
    };
    // the crossing along the field's normal through `p` (both ways) within `t`: the signed offset along the normal (bisected). Two rays, not `nearest`'s 28: a
    // surface within `t` off the normal is missed, which only refuses a collapse
    let look = |p: V3, t: f64| -> Option<(f64, V3)> {
        let f0 = s.dist(p, h);
        if f0 == 0.0 {
            return Some((0.0, [0.0, 1.0, 0.0]));
        }
        let n = solid_normal(s, h, p, 0.25);
        let air = f0 > 0.0;
        let at = |d: f64| s.dist([p[0] + n[0] * d, p[1] + n[1] * d, p[2] + n[2] * d], h) > 0.0;
        let step = 0.25f64.min(t);
        let mut k = 0.0;
        while k + step <= t + 1e-12 {
            for sg in [1.0, -1.0] {
                if at(sg * (k + step)) != air {
                    let (mut lo, mut hi) = (k, k + step);
                    for _ in 0..12 {
                        let m = 0.5 * (lo + hi);
                        if at(sg * m) != air {
                            hi = m;
                        } else {
                            lo = m;
                        }
                    }
                    return Some((sg * 0.5 * (lo + hi), n));
                }
            }
            k += step;
        }
        None
    };
    let along = |p: V3, t: f64| -> Option<(f64, V3)> {
        match s.memo() {
            Some(m) => m.point(jc3_core::memo::ALONG, p, t, || look(p, t)),
            None => look(p, t),
        }
    };
    let close = |p: V3, t: f64| -> bool { along(p, t).is_some() };
    // One quad's collapse against the state given: (kept vertex ka, merged vertex kb, the merged position) along its first diagonal that passes, or None.
    // It reads only the quad's corners, the quads around them (alive, their corners and positions) and those corners' incidence: its star.
    let eval = |q: usize, free: &[Free], sverts: &[[u32; 4]], alive: &[bool], inc: &[Vec<usize>], (na, nb): &mut (Vec<u32>, Vec<u32>)| -> Option<(usize, usize, V3)> {
        let c = sverts[q];
        let ix = c.iter().map(|&v| fi(v)).collect::<Option<Vec<usize>>>()?;
        let t = ix.iter().map(|&i| tol[i]).collect::<Option<Vec<f64>>>().map(|t| t.into_iter().fold(f64::INFINITY, f64::min))?;
        for diag in 0..2 {
            let (ka, kb) = if ix[diag] < ix[diag + 2] { (ix[diag], ix[diag + 2]) } else { (ix[diag + 2], ix[diag]) };
            let (o1, o2) = (ix[(diag + 1) % 4], ix[(diag + 3) % 4]);
            // the other two corners keep >= 3 quads; no other quad holds both merged vertices
            let val = |i: usize| inc[i].iter().filter(|&&n| alive[n]).count();
            if val(o1) < 4 || val(o2) < 4 {
                continue;
            }
            if inc[ka].iter().any(|&n| n != q && alive[n] && inc[kb].contains(&n)) {
                continue;
            }
            // link: the vertices next to both (along quad edges) are o1 and o2 only
            let nbr = |i: usize, out: &mut Vec<u32>| {
                out.clear();
                for &n in &inc[i] {
                    if alive[n] {
                        let cc = sverts[n];
                        let at = cc.iter().position(|&v| v == base + i as u32).unwrap();
                        out.push(cc[(at + 1) % 4]);
                        out.push(cc[(at + 3) % 4]);
                    }
                }
            };
            nbr(ka, na);
            nbr(kb, nb);
            if na.iter().any(|v| nb.contains(v) && *v != base + o1 as u32 && *v != base + o2 as u32) {
                continue;
            }
            // the merged vertex: the midpoint, onto the zero set within the tolerance
            let (pa, pb) = (free[ka].p, free[kb].p);
            let mut p = [(pa[0] + pb[0]) / 2.0, (pa[1] + pb[1]) / 2.0, (pa[2] + pb[2]) / 2.0];
            if let Some((d, n)) = along(p, t) {
                p = [p[0] + n[0] * d, p[1] + n[1] * d, p[2] + n[2] * d];
            }
            let posn = |v: u32| -> V3 {
                let i = (v - base) as usize;
                if i == ka || i == kb {
                    p
                } else {
                    free[i].p
                }
            };
            let poso = |v: u32| -> V3 { free[(v - base) as usize].p };
            // every other quad of the two vertices, as it would become
            let mut ok = true;
            for &n in inc[ka].iter().chain(inc[kb].iter()) {
                if n == q || !alive[n] {
                    continue;
                }
                let cc = sverts[n];
                if cc.iter().any(|&v| v < base) {
                    ok = false;
                    break;
                }
                let (old, new): ([V3; 4], [V3; 4]) = (std::array::from_fn(|k| poso(cc[k])), std::array::from_fn(|k| posn(cc[k])));
                let (Some(n0), Some(n1)) = (unit(quad_n(&old)), unit(quad_n(&new))) else {
                    ok = false;
                    break;
                };
                let e = sub(sq[n].2, sq[n].1);
                if dot(n0, n1) < COARSE_COS || (dot(n0, e) > 0.0) != (dot(n1, e) > 0.0) {
                    ok = false;
                    break;
                }
                let longest = (0..4).map(|k| len(sub(new[(k + 1) % 4], new[k]))).fold(0.0, f64::max);
                let ctr = [(new[0][0] + new[1][0] + new[2][0] + new[3][0]) / 4.0, (new[0][1] + new[1][1] + new[2][1] + new[3][1]) / 4.0, (new[0][2] + new[1][2] + new[2][2] + new[3][2]) / 4.0];
                let rad = new.iter().map(|x| len(sub(*x, ctr))).fold(0.0, f64::max);
                let shortest = (0..4).map(|k| len(sub(new[(k + 1) % 4], new[k]))).fold(f64::INFINITY, f64::min);
                if longest < MIN_EDGE || rad > COARSE_RAD || shortest * MAX_ASPECT < longest {
                    ok = false;
                    break;
                }
                // the quad's middle and its two edges at the merged vertex stay within the tolerance of the zero set
                let at = cc.iter().position(|&v| v == base + ka as u32 || v == base + kb as u32).unwrap();
                let mids = [ctr, {
                    let o = new[(at + 1) % 4];
                    [(p[0] + o[0]) / 2.0, (p[1] + o[1]) / 2.0, (p[2] + o[2]) / 2.0]
                }, {
                    let o = new[(at + 3) % 4];
                    [(p[0] + o[0]) / 2.0, (p[1] + o[1]) / 2.0, (p[2] + o[2]) / 2.0]
                }];
                if !mids.iter().all(|&m| close(m, t)) {
                    ok = false;
                    break;
                }
            }
            // inside the patch, off its borders (the rim belongs to both patches)
            let inside = |v: f64, o: f64| v > o + 0.1 && v < o + patch[2] - 0.1;
            if !ok || !inside(p[0], patch[0]) || !inside(p[2], patch[1]) || !close(p, t) {
                continue;
            }
            return Some((ka, kb, p));
        }
        None
    };
    // Quads in order, each collapse applied before the next quad is tested (the greedy order decides the mesh). The tests are the cost (`along`), so each
    // round tests every quad at once against the round's state, then walks the quads in order and takes a quad's answer as it is unless a collapse before
    // it in this walk touched its star (a collapse changes its four corners' positions, quads and incidence, nothing else): then it is tested again, there.
    // A quad whose star no collapse touched since its last test gives the same answer, so later rounds test only those. The same mesh as one quad at a time.
    // (`stale`: the quads to test again: the collapse marks every quad with a corner in a live quad around one of its four vertices, which is the star
    // seen from the other side)
    let mut stale = vec![true; sverts.len()];
    let mut res: Vec<Option<(usize, usize, V3)>> = vec![None; sverts.len()];
    let mut buf = (Vec::new(), Vec::new());
    let mut removed = 0;
    for _round in 0..4 {
        let todo: Vec<usize> = (0..sverts.len()).filter(|&q| alive[q] && stale[q]).collect();
        let (fr, sv, al, ic) = (&*free, &*sverts, &alive, &inc);
        let got: Vec<_> = todo.par_iter().map_init(Default::default, |buf, &q| eval(q, fr, sv, al, ic, buf)).collect();
        for (q, r) in todo.into_iter().zip(got) {
            (res[q], stale[q]) = (r, false);
        }
        let mut any = false;
        for q in 0..sverts.len() {
            if !alive[q] {
                continue;
            }
            if stale[q] {
                (res[q], stale[q]) = (eval(q, free, sverts, &alive, &inc, &mut buf), false);
            }
            let Some((ka, kb, p)) = res[q] else { continue };
            for &v in &sverts[q] {
                for &n in inc[(v - base) as usize].iter().filter(|&&n| alive[n]) {
                    for i in sverts[n].iter().filter_map(|&v| fi(v)) {
                        for &m in &inc[i] {
                            stale[m] = true;
                        }
                    }
                }
            }
            // apply: kb becomes ka at p; q goes
            free[ka].p = p;
            alive[q] = false;
            let moved: Vec<usize> = inc[kb].iter().copied().filter(|&n| alive[n]).collect();
            for &n in &moved {
                for v in sverts[n].iter_mut() {
                    if *v == base + kb as u32 {
                        *v = base + ka as u32;
                    }
                }
                if !inc[ka].contains(&n) {
                    inc[ka].push(n);
                }
            }
            inc[kb].clear();
            removed += 1;
            any = true;
        }
        if !any {
            break;
        }
    }
    if removed > 0 {
        let mut k = 0;
        sq.retain(|_| {
            k += 1;
            alive[k - 1]
        });
        let mut k = 0;
        sverts.retain(|_| {
            k += 1;
            alive[k - 1]
        });
    }
    removed
}

/// A sculpt quad's tile by its sphere code: 3, or 5 where its radius around the centre (plus 2 m for the texels' reach) needs a code over tile 3's.
/// Corners 00, 10, 01, 11 (patch-local).
fn sphere_tile(pv: &[V3; 4]) -> u8 {
    let ctr = [(pv[0][0] + pv[1][0] + pv[2][0] + pv[3][0]) / 4.0, (pv[0][1] + pv[1][1] + pv[2][1] + pv[3][1]) / 4.0, (pv[0][2] + pv[1][2] + pv[2][2] + pv[3][2]) / 4.0];
    let rad = pv.iter().map(|x| len(sub(*x, ctr))).fold(0.0, f64::max) + 2.0;
    let at00 = len(sub(pv[1], pv[0])).max(len(sub(pv[2], pv[0])));
    let top3 = sphere_codes(3).expect("tile 3").1;
    if rad <= (top3 + 1) as f64 * 4.0 * 3.0f64.sqrt() || at00 < 4.0 * MIN_EDGE / 2.0 {
        3
    } else {
        5
    }
}

/// Equal tiles where two sculpt quads of different tiles share an edge their texels' directions run along (|dir . edge| > 0.5 at an end) or whose two
/// ends' directions part by over 30 degrees (a bore's portal): there the finer side's edge texels cannot reach the coarser side's segment along their
/// own lines (S3D-K2's edge rule, `jc3_surface::conform_sculpt_edges`, left 0.25-0.54 m slits). The finer quad drops to the coarser tile (never under
/// its sphere code's), round after round until nothing changes: tiles only fall, so it ends (raising the coarser quad instead made its other edges
/// mixed and flip-flopped). Edges in vertex order (the same mesh gives the same tiles: live == baked); edges in a patch border plane are left to the
/// edge rule (both patches must decide alike). A quad on the ring that stitches to the height field (or the vanilla fill's lattice) keeps its sphere
/// code's tile. Only with a step aim (the tiles differ by sphere code alone otherwise). zoo-sculpt3d 9_11_43 / 44 at
/// aim 3 m: mixed edges with a gap over 0.25 m 3 -> 0 (`diag_tile_seams`).
fn equal_tiles_along(out: &mut [(ControlQuad, bool)], nv: &[ControlVertex], cm: &ControlMesh, base: u32, lod: u32) {
    let cv = |i: u32| if i < base { cm.verts[i as usize] } else { nv[(i - base) as usize] };
    let pos = |i: u32| vert_pos(&cv(i), lod);
    let unit = |v: V3| {
        let l = len(v);
        if l > 1e-12 { [v[0] / l, v[1] / l, v[2] / l] } else { [0.0; 3] }
    };
    let mut edges: std::collections::BTreeMap<(u32, u32), Vec<usize>> = std::collections::BTreeMap::new();
    for (n, (q, _)) in out.iter().enumerate() {
        let v = q.v;
        for (a, b) in [(v[0], v[1]), (v[1], v[3]), (v[3], v[2]), (v[2], v[0])] {
            edges.entry((a.min(b), a.max(b))).or_default().push(n);
        }
    }
    let plane = |x: f64| x.abs() < 1e-3 || (x - CELL * N as f64).abs() < 1e-3;
    // the edges that need equal tiles (they depend on positions and directions only, not on the tiles)
    let mut want: Vec<(usize, usize)> = Vec::new();
    for (&(a, b), qs) in &edges {
        if qs.len() != 2 {
            continue;
        }
        let (pa, pb) = (pos(a), pos(b));
        if (plane(pa[0]) && plane(pb[0]) && (pa[0] - pb[0]).abs() < 1e-3) || (plane(pa[2]) && plane(pb[2]) && (pa[2] - pb[2]).abs() < 1e-3) {
            continue;
        }
        let e = unit(sub(pb, pa));
        let (da, db) = (unit(jc3_surface::vert_dir(&cv(a))), unit(jc3_surface::vert_dir(&cv(b))));
        if dot(da, e).abs() > 0.5 || dot(db, e).abs() > 0.5 || dot(da, db) < 0.866 {
            want.push((qs[0], qs[1]));
        }
    }
    // a quad on the ring (an edge whose both ends are the mesher's lattice vertices: its neighbour there is a height-field quad, or the vanilla fill's
    // ground lattice, solved by other rules) keeps its sphere code's tile: those neighbours are 4 m quads on 3 texels
    for n in 0..out.len() {
        let v = out[n].0.v;
        if [(v[0], v[1]), (v[1], v[3]), (v[3], v[2]), (v[2], v[0])].iter().any(|&(a, b)| a < base && b < base) {
            let p: [V3; 4] = std::array::from_fn(|k| pos(v[k]));
            out[n].0.tile = sphere_tile(&p);
        }
    }
    for _round in 0..32 {
        let mut changed = false;
        for &(q0, q1) in &want {
            let (t0, t1) = (out[q0].0.tile, out[q1].0.tile);
            if t0 == t1 {
                continue;
            }
            let (c, f) = if t0 < t1 { (q0, q1) } else { (q1, q0) };
            let pf: [V3; 4] = std::array::from_fn(|k| pos(out[f].0.v[k]));
            let t = out[c].0.tile.max(sphere_tile(&pf));
            if t != out[f].0.tile {
                out[f].0.tile = t;
                changed = true;
            }
        }
        if !changed {
            break;
        }
    }
}

/// Replaces the height-field quads where `s` changed anything by the solid's dual mesh. Returns the stats (`quads` 0: nothing in this patch).
pub fn sculpt_mesh(cm: &mut ControlMesh, h: &HeightSampler<'_>, s: &dyn Solid) -> Result<SculptStats, KernelError> {
    sculpt_mesh_aim(cm, h, s, STEP_AIM_DEFAULT)
}

/// A patch's region R and the node columns next to it (`Grid`), and the layers the ground's own frame needs there.
struct Region {
    bounds: [f64; 6],
    r: Vec<bool>,
    near: Vec<bool>,
    hn: Vec<f64>,
    gd: Vec<f64>,
    k: (i64, i64),
}

/// None where the solid changed nothing.
fn region(h: &HeightSampler<'_>, s: &dyn Solid, ox: f64, oz: f64, _tm: &mut Timer) -> Option<Region> {
    let bounds = s.bounds()?;
    let size = CELL * N as f64;
    if !s.changed(ox - MARGIN - CELL, oz - MARGIN - CELL, ox + size + MARGIN + CELL, oz + size + MARGIN + CELL) {
        return None;
    }
    _tm.lap("R");
    // R, over the world's cells: this patch's own (0..=N) and one more on each side (the neighbour's), so that whether a node column next to a border
    // is sampled is the same in both patches (both build the border's vertices from those nodes: their rims must be equal)
    const NE: usize = N + 3;
    let mut rw = vec![false; NE * NE];
    for b in -1..=N as i64 + 1 {
        for a in -1..=N as i64 + 1 {
            let (x, z) = (ox + CELL * a as f64, oz + CELL * b as f64);
            let e = CELL / 2.0 + MARGIN;
            rw[(b + 1) as usize * NE + (a + 1) as usize] = s.changed(x - e, z - e, x + e, z + e);
        }
    }
    let r: Vec<bool> = (0..(N + 1) * (N + 1)).map(|k| rw[(k / (N + 1) + 1) * NE + k % (N + 1) + 1]).collect();
    if !r.iter().any(|&v| v) {
        return None;
    }
    _tm.lap("cols");
    // node columns next to R: their ground and the layers that reach the changes' height
    let mut near = vec![false; NN * NN];
    let mut hn = vec![0.0f64; NN * NN];
    let mut gd = vec![0.0f64; NN * NN];
    let (mut kmin, mut kmax) = (-1i64, 0i64);
    for j in 0..NN {
        for i in 0..NN {
            let around = [(i as i64 - 1, j as i64 - 1), (i as i64, j as i64 - 1), (i as i64 - 1, j as i64), (i as i64, j as i64)];
            if !around.iter().any(|&(a, b)| rw[(b + 1) as usize * NE + (a + 1) as usize]) {
                continue;
            }
            near[j * NN + i] = true;
            let (x, z) = (ox + CELL * i as f64 - CELL / 2.0, oz + CELL * j as f64 - CELL / 2.0);
            let g = h.base_height(x, z);
            hn[j * NN + i] = g;
            // (deep layers follow `deep_ground`, `deep_corr`: the layers to cover reach from either)
            let d = deep_ground(h, x, z);
            gd[j * NN + i] = d;
            kmin = kmin.min(((bounds[1] - g.max(d) - LAYER / 2.0) / LAYER).floor() as i64 - 1);
            kmax = kmax.max(((bounds[4] - g.min(d) - LAYER / 2.0) / LAYER).ceil() as i64 + 1);
        }
    }
    Some(Region { bounds, r, near, hn, gd, k: (kmin, kmax) })
}

/// What the mesh of the patch at (ox, oz) was made with last, by the answers the solid keeps (`Solid::memo`): a number (`made_with`), 0 when none was made or the field changed since
/// within the patch's own reach.
fn made(m: &Memo, ox: f64, oz: f64) -> Arc<AtomicU64> {
    let q = [u64::from_le_bytes(*b"a patch."), ox.to_bits(), oz.to_bits()];
    m.keep([ox, 0.0, oz], q.into_iter(), || {
        let [x0, z0, x1, z1] = own_reach(ox, oz);
        (AtomicU64::new(0), [x0, f64::MIN, z0, x1, f64::MAX, z1])
    })
}

/// The box a patch's mesh reads the field in, but for the rock farther away that sets its layers (`HighFrame`).
fn own_reach(ox: f64, oz: f64) -> [f64; 4] {
    let (r, size) = (crate::high_reach(0.0).max(FINE), CELL * N as f64);
    [ox - r, oz - r, ox + size + r, oz + size + r]
}

/// What the field in `own_reach` does not say of a patch's mesh: its layers and the tolerances of the tool Optimize.
fn made_with(s: &dyn Solid, ox: f64, oz: f64, high: Option<&HighFrame>) -> u64 {
    let [x0, z0, x1, z1] = own_reach(ox, oz);
    memo::key_of([high.map_or(0, HighFrame::key), s.coarse_key(x0, z0, x1, z1)].into_iter()).max(1)
}

/// Is the mesh made last of the LOD 9 patch at (ox, oz), with the answers `s` keeps, the one it would get now? A stroke at the foot of tall rock may set the layers of
/// patches hundreds of metres away, and mostly does not: this costs a tenth of the mesh. false: another mesh, or none was made, or `s` keeps nothing.
pub fn same_as_made(h: &HeightSampler<'_>, s: &dyn Solid, ox: f64, oz: f64) -> bool {
    let was = s.memo().map_or(0, |m| made(m, ox, oz).load(Ordering::Relaxed));
    was != 0 && {
        let high = region(h, s, ox, oz, &mut Timer::new()).and_then(|g| HighFrame::new(h, s, ox, oz, NN, &g.near, &g.hn));
        was == made_with(s, ox, oz, high.as_ref())
    }
}

/// The first stage of a patch's sculpt: its region R, the node columns next to it and the field at their layers; None where the solid changed nothing. It does
/// not need the patch's height-field mesh (`patch_mesh` makes the two at once).
pub fn sculpt_grid<'a>(h: &'a HeightSampler<'a>, s: &dyn Solid, ox: f64, oz: f64) -> Option<Grid<'a>> {
    let mut _tm = Timer::new();
    let g = region(h, s, ox, oz, &mut _tm);
    _tm.lap("high");
    let high = g.as_ref().and_then(|g| HighFrame::new(h, s, ox, oz, NN, &g.near, &g.hn));
    if let Some(m) = s.memo() {
        made(m, ox, oz).store(made_with(s, ox, oz, high.as_ref()), Ordering::Relaxed);
    }
    let Region { bounds, r, near, hn, gd, k: (kmin, mut kmax) } = g?;
    if let Some(hf) = &high {
        kmax = kmax.max(hf.top() + 1);
    }
    _tm.lap("field");
    let nk = (kmax - kmin + 1) as usize;
    // (each node column on its own thread: the values do not depend on the order). Only the field's sign is used, and over the column's own changes
    // (`Solid::top`: none near = the plain ground) and under them (`Solid::bottom`) it is the ground's, whose sign at a layer's middle is the layer's: no
    // query there. Both from the column alone, never the whole log's `bounds`: a patch depends only on the strokes that reach it (S3D-B2).
    let mut f = vec![0.0f64; NN * NN * nk];
    f.par_chunks_mut(nk).enumerate().for_each(|(at, col)| {
        if !near[at] {
            return;
        }
        let (i, j) = (at % NN, at / NN);
        let (x, z) = (ox + CELL * i as f64 - CELL / 2.0, oz + CELL * j as f64 - CELL / 2.0);
        let top = s.top(x, z).map_or(bounds[4], |t| t.min(bounds[4]));
        let bot = s.bottom(x, z).map_or(bounds[1], |b| b.max(bounds[1]));
        for (kk, v) in col.iter_mut().enumerate() {
            let k = kmin + kk as i64;
            let y = level(high.as_ref(), hn[at], gd[at], at, k);
            *v = if y < bot - 1.0 || y > top + 1.0 { LAYER * k as f64 + LAYER / 2.0 } else { s.dist([x, y, z], h) };
        }
    });
    _tm.lap("grid");
    _tm.done("grid");
    Some(Grid { h, ox, oz, r, near, hn, gd, high, f, k0: kmin, nk })
}

/// `sculpt_mesh` with the texel step a long quad's tile aims at (`STEP_AIM`; None: the tile by sphere code only, `MeshParams::step_aim`).
pub fn sculpt_mesh_aim(cm: &mut ControlMesh, h: &HeightSampler<'_>, s: &dyn Solid, step_aim: Option<f64>) -> Result<SculptStats, KernelError> {
    let grid = sculpt_grid(h, s, cm.ox, cm.oz);
    sculpt_mesh_on(cm, h, s, grid, step_aim, SCULPT_BUDGET)
}

/// `sculpt_mesh_aim` over the patch's `sculpt_grid`, coarsened over `budget` quads.
pub fn sculpt_mesh_on(cm: &mut ControlMesh, h: &HeightSampler<'_>, s: &dyn Solid, grid: Option<Grid<'_>>, step_aim: Option<f64>, budget: usize) -> Result<SculptStats, KernelError> {
    let lod = cm.lod as u32;
    let name = format!("patch 9_{}_{}", cm.px, cm.pz);
    let mut st = SculptStats::default();
    let mut _tm = Timer::new();
    if s.bounds().is_none() {
        return Ok(st);
    }
    let (ox, oz) = (cm.ox, cm.oz);
    if cm.size != CELL * N as f64 || lod != 9 {
        return Err(refuse(format!("{name}: a sculpt needs a LOD 9 patch of 512 m")));
    }
    let Some(gr) = grid else { return Ok(st) };
    let (kmin, kmax) = (gr.k0, gr.k0 + gr.nk as i64 - 1);
    st.region_cells = gr.r.iter().filter(|&&v| v).count();

    // the mesher's vertices on the 4 m lattice (the ring cells' vertices)
    let (off, rng, div) = xz_pack(lod);
    let q = |v: f64| ((v - off) * div / rng).round_ties_even() as i64;
    let mut lattice: HashMap<(i64, i64), u32> = HashMap::default();
    for (k, v) in cm.verts.iter().enumerate() {
        lattice.entry((v.xr as i64, v.zr as i64)).or_insert(k as u32);
    }

    // free vertices: one per R cell a quad uses (cell_free, each on its own thread), numbered in the order the quads first use them
    let mut cell_vert: HashMap<(i64, i64, i64), u32> = HashMap::default(); // (a, b, k) -> index into cm.verts (old) or base + free index
    let base = cm.verts.len() as u32;
    let mut vertex_of = |a: i64, b: i64, k: i64| -> Result<u32, KernelError> {
        if let Some(&v) = cell_vert.get(&(a, b, k)) {
            return Ok(v);
        }
        if k != -1 {
            return Err(refuse(format!("{name}: the sculpt reaches a cell outside its region (internal)")));
        }
        let (cx, cz) = (ox + CELL * a as f64, oz + CELL * b as f64);
        let v = *lattice.get(&(q(CELL * a as f64), q(CELL * b as f64))).ok_or_else(|| refuse(format!("{name}: the mesh has no 4 m vertex at ({cx}, {cz}) next to the sculpt")))?;
        cell_vert.insert((a, b, k), v);
        Ok(v)
    };

    _tm.lap("edges");
    // the quads: (four cells in cyclic order, rock node, air node)
    let mut sq: Vec<([(i64, i64, i64); 4], V3, V3)> = Vec::new();
    // per quad its grid edge (two nodes i, j, layer): in each of its cells the edge belongs to one surface piece (`cell_pieces`)
    let mut sedge: Vec<[(i64, i64, i64); 2]> = Vec::new();
    let any_r = |cells: &[(i64, i64, i64); 4]| cells.iter().any(|c| gr.rc(c.0, c.1));
    // the node columns (j, i) each edge family can use, in the loops' row order (the quads' order is the scan's). An X / Z edge whose midpoint lies ON a
    // border line (i or j = 0 or N) belongs to both patches: its quad lies in the border plane (all four cells are border cells) and its corners are rim
    // vertices, so both patches make it and their rims carry the same vertices (made by one patch only, the other patch's rim edge passed over them: a
    // T-junction, S3D-ENG's rim bug). The two copies are the same quad.
    let vcols: Vec<(usize, usize)> = (1..=N).flat_map(|j| (1..=N).map(move |i| (j, i))).filter(|&(j, i)| gr.near[j * NN + i]).collect();
    let xcols: Vec<(usize, usize)> = (1..=N).flat_map(|j| (0..=N).map(move |i| (j, i))).filter(|&(j, i)| gr.near[j * NN + i] || gr.near[j * NN + i + 1]).collect();
    let zcols: Vec<(usize, usize)> = (0..=N).flat_map(|j| (1..=N).map(move |i| (j, i))).filter(|&(j, i)| gr.near[j * NN + i] || gr.near[(j + 1) * NN + i]).collect();
    for k in kmin..kmax {
        // vertical edges: node columns inside the patch
        for &(j, i) in &vcols {
            {
                let (lo, hi) = (gr.air(i, j, k), gr.air(i, j, k + 1));
                if lo == hi {
                    continue;
                }
                let (a, b) = (i as i64, j as i64);
                let cells = [(a - 1, b - 1, k), (a, b - 1, k), (a, b, k), (a - 1, b, k)];
                if !any_r(&cells) {
                    continue;
                }
                let (p0, p1) = (gr.node(i, j, k), gr.node(i, j, k + 1));
                sq.push(if lo { (cells, p1, p0) } else { (cells, p0, p1) });
                sedge.push([(i as i64, j as i64, k), (i as i64, j as i64, k + 1)]);
            }
        }
        if k == kmin {
            continue;
        }
        // X edges (i, j, k)-(i + 1, j, k): their midpoint on the lattice point (i, j - 1/2) in cells
        for &(j, i) in &xcols {
            {
                let (u, v) = (gr.air(i, j, k), gr.air(i + 1, j, k));
                if u == v {
                    continue;
                }
                let (a, b) = (i as i64, j as i64);
                let cells = [(a, b - 1, k - 1), (a, b, k - 1), (a, b, k), (a, b - 1, k)];
                if !any_r(&cells) {
                    continue;
                }
                let (p0, p1) = (gr.node(i, j, k), gr.node(i + 1, j, k));
                sq.push(if u { (cells, p1, p0) } else { (cells, p0, p1) });
                sedge.push([(i as i64, j as i64, k), (i as i64 + 1, j as i64, k)]);
            }
        }
        // Z edges (i, j, k)-(i, j + 1, k)
        for &(j, i) in &zcols {
            {
                let (u, v) = (gr.air(i, j, k), gr.air(i, j + 1, k));
                if u == v {
                    continue;
                }
                let (a, b) = (i as i64, j as i64);
                let cells = [(a - 1, b, k - 1), (a, b, k - 1), (a, b, k), (a - 1, b, k)];
                if !any_r(&cells) {
                    continue;
                }
                let (p0, p1) = (gr.node(i, j, k), gr.node(i, j + 1, k));
                sq.push(if u { (cells, p1, p0) } else { (cells, p0, p1) });
                sedge.push([(i as i64, j as i64, k), (i as i64, j as i64 + 1, k)]);
            }
        }
    }
    if sq.is_empty() {
        return Ok(st);
    }

    _tm.lap("hfq");
    // the height-field quads the region replaces: every quad with a corner on an R lattice point (all of them 4 m), and no larger quad over R
    let g4 = |p: f64, o: f64| -> Option<i64> {
        let u = (p - o) / CELL;
        let r = u.round_ties_even();
        if (u - r).abs() < 1e-9 {
            Some(r as i64)
        } else {
            None
        }
    };
    let mut keep = vec![true; cm.quads.len()];
    for (k, qd) in cm.quads.iter().enumerate() {
        let corner_r = qd.param.iter().any(|c| matches!((g4(c[0], ox), g4(c[1], oz)), (Some(a), Some(b)) if gr.rc(a, b)));
        let (x0, x1) = (qd.param.iter().map(|c| c[0]).fold(f64::INFINITY, f64::min), qd.param.iter().map(|c| c[0]).fold(f64::NEG_INFINITY, f64::max));
        let (z0, z1) = (qd.param.iter().map(|c| c[1]).fold(f64::INFINITY, f64::min), qd.param.iter().map(|c| c[1]).fold(f64::NEG_INFINITY, f64::max));
        if corner_r {
            if (x1 - x0 - CELL).abs() > 1e-6 || (z1 - z0 - CELL).abs() > 1e-6 {
                return Err(refuse(format!("{name}: a {:.0} m quad at ({x0}, {z0}) touches the sculpt (the mesher must cut 4 m quads there)", x1 - x0)));
            }
            keep[k] = false;
            continue;
        }
        if x1 - x0 > CELL + 1e-6 {
            let (a0, a1) = (((x0 - ox) / CELL).ceil() as i64, ((x1 - ox) / CELL).floor() as i64);
            let (b0, b1) = (((z0 - oz) / CELL).ceil() as i64, ((z1 - oz) / CELL).floor() as i64);
            for b in b0..=b1 {
                for a in a0..=a1 {
                    if gr.rc(a, b) {
                        return Err(refuse(format!("{name}: a {:.0} m quad at ({x0}, {z0}) covers the sculpt", x1 - x0)));
                    }
                }
            }
        }
    }
    st.removed = keep.iter().filter(|&&v| !v).count();

    _tm.lap("verts");
    // the new quads' corners: the surface pieces of the R cells in first use (one vertex per piece), their vertices in parallel, numbered in that order
    let mut pieces: HashMap<(i64, i64, i64), ([u8; 12], u8)> = HashMap::default();
    let mut rcells: Vec<(i64, i64, i64)> = sq.iter().flat_map(|(cells, _, _)| cells.iter().copied()).filter(|c| gr.rc(c.0, c.1)).collect();
    rcells.sort_unstable();
    rcells.dedup();
    let flips = tube_flips(&gr, &rcells);
    let mut piece_of = |c: (i64, i64, i64), e: &[(i64, i64, i64); 2]| -> (u8, u16) {
        let (pc, _) = match pieces.get(&c) {
            Some(v) => *v,
            None => {
                let v = cell_pieces(&gr, c.0, c.1, c.2, flips.get(&c).copied().unwrap_or([false; 6]));
                pieces.insert(c, v);
                v
            }
        };
        let local = |n: (i64, i64, i64)| ((n.0 - c.0) + 2 * (n.1 - c.1) + 4 * (n.2 - c.2)) as usize;
        let p = pc[edge_of(local(e[0]), local(e[1]))];
        let mask = (0..12).filter(|&x| pc[x] == p).fold(0u16, |m, x| m | (1 << x));
        (p, mask)
    };
    let mut qpiece: Vec<[u8; 4]> = Vec::with_capacity(sq.len());
    let mut order: Vec<(i64, i64, i64, u8, u16)> = Vec::new();
    let mut seen: HashSet<(i64, i64, i64, u8)> = HashSet::default();
    for (n, (cells, _, _)) in sq.iter().enumerate() {
        let mut qp = [0u8; 4];
        for (c, cell) in cells.iter().enumerate() {
            if gr.rc(cell.0, cell.1) {
                let (p, mask) = piece_of(*cell, &sedge[n]);
                if p == 255 {
                    return Err(refuse(format!("{name}: a sculpt quad's edge is not crossed in its cell (internal)")));
                }
                qp[c] = p;
                if seen.insert((cell.0, cell.1, cell.2, p)) {
                    order.push((cell.0, cell.1, cell.2, p, mask));
                }
            }
        }
        qpiece.push(qp);
    }
    let mut free: Vec<Free> = order.par_iter().map(|&(a, b, k, _, mask)| cell_kept(&gr, s, h, &name, a, b, k, mask)).collect::<Result<Vec<_>, _>>()?;
    let mut fixed: HashMap<(i64, i64, i64, u8), u32> = HashMap::with_capacity_and_hasher(order.len(), Default::default());
    for (n, c) in order.iter().enumerate() {
        fixed.insert((c.0, c.1, c.2, c.3), base + n as u32);
    }
    let mut vertex_of = |a: i64, b: i64, k: i64, p: u8| -> Result<u32, KernelError> { fixed.get(&(a, b, k, p)).copied().map_or_else(|| vertex_of(a, b, k), Ok) };
    let mut sverts: Vec<[u32; 4]> = Vec::with_capacity(sq.len());
    for (n, (cells, _, _)) in sq.iter().enumerate() {
        let mut v = [0u32; 4];
        for c in 0..4 {
            v[c] = vertex_of(cells[c].0, cells[c].1, cells[c].2, qpiece[n][c])?;
        }
        if v[0] == v[1] || v[0] == v[2] || v[0] == v[3] || v[1] == v[2] || v[1] == v[3] || v[2] == v[3] {
            return Err(refuse(format!("{name}: a sculpt quad with a repeated corner (internal)")));
        }
        sverts.push(v);
    }
    _tm.lap("repair");
    // spacing repair: a quad whose longest edge is under 2.8 m (its 3-texel tile would fall under the 1.33 m texel spacing: black at 64-128 m in the game) pulls
    // its free corners halfway to their cells' centres, until it fits; cell centres are 4 m apart side by side, so it always ends
    // world positions: a mesher vertex (`vert_pos` is patch-local) moved by the patch origin, a free vertex as it is (S3D-K: the two frames were mixed here, so
    // every quad on the ring that stitches to the height field measured edges of hundreds of metres)
    let pos = |i: u32, free: &[Free]| -> V3 {
        if i < base {
            let p = vert_pos(&cm.verts[i as usize], lod);
            [p[0] + ox, p[1], p[2] + oz]
        } else {
            free[(i - base) as usize].p
        }
    };
    // the writer's own measure, on the positions as the file holds them, the height in steps of 6.6 cm: corner 00 is an end of the shorter diagonal, the one with
    // the longer edge; its tile 3 needs that edge >= 2 x 1.33 m
    let writer_long = |p: &[V3; 4]| {
        let p = p.map(|p| vert_pos(&ControlVertex { xr: q(p[0] - ox) as i32, yr: yraw(p[1]) as i32, zr: q(p[2] - oz) as i32, dir: [0; 3] }, lod));
        let rot = if len(sub(p[2], p[0])) <= len(sub(p[3], p[1])) { 0 } else { 1 };
        let at = |k: usize| len(sub(p[(k + 1) % 4], p[k])).max(len(sub(p[(k + 3) % 4], p[k])));
        at(rot).max(at(rot + 2))
    };
    let floor = 2.0 * jc3_surface::MIN_TEXEL_SPACING;
    // border slivers (RD-11's Europe tunnels: 14 patches refused at texel spacing 1.12-1.32 m): a quad lying in a patch border plane whose corners are two
    // pairs of stacked border vertices on one crossing each. The repairs below never move a border vertex (the patch beyond must agree), but such a quad is
    // made by BOTH patches with the same corners, so a pass over the in-plane quads alone, in world order, moves them alike in both: each corner slides
    // along the border line, away from the quad's middle, in steps of 0.1 m within HALF of its cell centre (the in-plane search's own bound), until every
    // corner's longer edge reaches MIN_EDGE (the writer's texel spacing reads the longer edge at a corner)
    {
        // (the plane of a border cell's vertex, in the plane or off it: its cell centre's coordinate across the border; all four corners border-cell
        // vertices of one plane = a quad around an edge whose four cells are border cells, which both patches make. A vertex at the patch's corner is in two
        // planes and stays where it is, four patches have it; the quad's other two corners move away from it)
        let in_plane = |c: &[u32; 4], free: &[Free], ax: usize| -> bool {
            let at = |v: u32| {
                let f = &free[(v - base) as usize];
                if ax == 0 { f.on_x.then_some(f.cx.to_bits()) } else { f.on_z.then_some(f.cz.to_bits()) }
            };
            at(c[0]).is_some() && c.iter().all(|&v| at(v) == at(c[0]))
        };
        let mut inplane: Vec<([[u64; 3]; 4], [u32; 4], usize)> = Vec::new();
        for c in &sverts {
            if c.iter().any(|&v| v < base) {
                continue;
            }
            let Some(ax) = [0, 2].into_iter().find(|&ax| in_plane(c, &free, ax)) else { continue };
            let mut key: [[u64; 3]; 4] = std::array::from_fn(|k| free[(c[k] - base) as usize].p.map(f64::to_bits));
            key.sort();
            inplane.push((key, *c, ax));
        }
        inplane.sort();
        inplane.dedup_by(|x, y| x.0 == y.0);
        let corner_long = |p: &[V3; 4]| (0..4).map(|k| len(sub(p[(k + 1) % 4], p[k])).max(len(sub(p[(k + 3) % 4], p[k])))).fold(f64::MAX, f64::min);
        for (_, c, ax) in &inplane {
            for _ in 0..12 {
                let p: [V3; 4] = std::array::from_fn(|k| free[(c[k] - base) as usize].p);
                if corner_long(&p) >= MIN_EDGE {
                    break;
                }
                let along = 2 - ax; // a z-border's line runs along x, an x-border's along z
                let mid = p.iter().map(|q| q[along]).sum::<f64>() / 4.0;
                let mut moved = false;
                for k in 0..4 {
                    let f = &mut free[(c[k] - base) as usize];
                    if f.on_x && f.on_z {
                        continue;
                    }
                    let centre = if along == 0 { f.cx } else { f.cz };
                    let dir = if f.p[along] >= mid { 1.0 } else { -1.0 };
                    let to = clip_np(f.p[along] + dir * 0.1, centre - HALF, centre + HALF);
                    if to != f.p[along] {
                        f.p[along] = to;
                        moved = true;
                    }
                }
                if !moved {
                    break;
                }
            }
        }
        // the walk's later quads slide corners of the earlier ones back: those left short go again, a step only where it leaves no other quad of the plane short
        for _ in 0..4 {
            let short: Vec<usize> = (0..inplane.len()).filter(|&i| writer_long(&std::array::from_fn(|k| pos(inplane[i].1[k], &free))) < floor).collect();
            for &i in &short {
                let (_, c, ax) = inplane[i];
                let along = 2 - ax;
                for _ in 0..12 {
                    let p: [V3; 4] = std::array::from_fn(|k| pos(c[k], &free));
                    if writer_long(&p) >= floor {
                        break;
                    }
                    let mid = p.iter().map(|q| q[along]).sum::<f64>() / 4.0;
                    for v in c {
                        let f = &free[(v - base) as usize];
                        let (old, centre) = (f.p, if along == 0 { f.cx } else { f.cz });
                        let mut to = old;
                        to[along] = clip_np(old[along] + if old[along] >= mid { 0.1 } else { -0.1 }, centre - HALF, centre + HALF);
                        let kept = |x: V3, o: &[u32; 4]| writer_long(&std::array::from_fn(|k| if o[k] == v { x } else { pos(o[k], &free) })) >= floor;
                        if !(f.on_x && f.on_z) && inplane.iter().enumerate().all(|(n, (_, o, _))| n == i || !o.contains(&v) || kept(to, o) || !kept(old, o)) {
                            free[(v - base) as usize].p = to;
                        }
                    }
                }
            }
            if short.is_empty() {
                break;
            }
        }
    }
    _tm.lap("slivers");
    // sliver repair (the same rounds): a quad whose shortest edge is under 1 / MAX_ASPECT of its longest (two cells' vertices that the surface
    // projection put on one point: side by side across a wall, or stacked in one column a height step apart) moves that edge's free ends halfway to
    // their own cells' centres, the layer's middle included, and leaves them there (back onto the surface would undo it; the texels are solved onto it)
    // A free vertex's pull from its own position `p` and box `bx` alone (its cell and layer never change): the box halves, the aim is halfway to the cell's
    // centre across (the short-quad pull) or also to its layer's middle (`sliver`: the sliver repair's candidate), then onto the surface within the box.
    // The searches are the cost: each round first pulls, on the threads, every vertex the round's quads will pull from where it stands (a vertex of
    // several short quads: as many pulls in a row), kept by vertex, exact state and kind; the walk in order takes a kept pull or makes it.
    let pull = |fv: &Free, p: V3, bx: f64, sliver: bool| -> (V3, f64) {
        let (cx, cz, bx, lo_s, fk) = (fv.cx, fv.cz, bx * 0.5, fv.lo_s, fv.k);
        let clampv = |p: V3| -> V3 {
            let (x, z) = (clip_np(p[0], cx - bx, cx + bx), clip_np(p[2], cz - bx, cz + bx));
            let g = h.base_height(x, z);
            let (c0, c1) = (gr.corr(x, z, fk), gr.corr(x, z, fk + 1));
            [x, g + clip_np(p[1] - g, lo_s - LEAN + c0, lo_s + LAYER + LEAN + c1), z]
        };
        let mut q = if sliver {
            // (up and down it aims at its layer's middle; in a layer over 2 LAYER thick, `HighFrame`'s under an arm, only LAYER into it: the middle hangs metres
            // under the arm there, and the corner stayed there as a spike)
            let g0 = h.base_height(p[0], p[2]);
            let (c0, c1) = (gr.corr(p[0], p[2], fk), gr.corr(p[0], p[2], fk + 1));
            let y = if LAYER + c1 - c0 <= 2.0 * LAYER { g0 + lo_s + LAYER / 2.0 + 0.5 * (c0 + c1) } else { p[1].clamp(g0 + lo_s + LAYER + c0, g0 + lo_s + c1) };
            clampv([(p[0] + cx) / 2.0, (p[1] + y) / 2.0, (p[2] + cz) / 2.0])
        } else {
            clampv([(p[0] + cx) / 2.0, p[1], (p[2] + cz) / 2.0])
        };
        if let Some((t, d)) = nearest(s, h, q, 2.0, (false, false)) {
            q = clampv([q[0] + d[0] * t, q[1] + d[1] * t, q[2] + d[2] * t]);
        }
        (q, bx)
    };
    type PullKey = (usize, [u64; 4], bool);
    let pkey = |i: usize, p: V3, bx: f64, sliver: bool| -> PullKey { (i, [p[0].to_bits(), p[1].to_bits(), p[2].to_bits(), bx.to_bits()], sliver) };
    let mut pulls: HashMap<PullKey, (V3, f64)> = HashMap::default();
    // which branch a quad takes now: Some(Some(short edge k)) a sliver, Some(None) too short, None neither
    let branch = |c: &[u32; 4], free: &[Free]| -> Option<Option<usize>> {
        let p: [V3; 4] = std::array::from_fn(|k| pos(c[k], free));
        let e: [f64; 4] = std::array::from_fn(|k| len(sub(p[(k + 1) % 4], p[k])));
        let longest = e.iter().copied().fold(0.0, f64::max);
        if longest >= MIN_EDGE {
            let k = (0..4).min_by(|&a, &b| e[a].total_cmp(&e[b])).unwrap();
            (e[k] * MAX_ASPECT < longest).then_some(Some(k))
        } else {
            Some(None)
        }
    };
    let movable = |v: u32, free: &[Free]| v >= base && !(free[(v - base) as usize].on_x || free[(v - base) as usize].on_z);
    for _ in 0..8 {
        {
            // (vertex, sliver, pulls in a row)
            let mut want: HashMap<(usize, bool), usize> = HashMap::default();
            for c in &sverts {
                match branch(c, &free) {
                    Some(Some(k)) => {
                        for v in [c[k], c[(k + 1) % 4]] {
                            if movable(v, &free) {
                                want.entry(((v - base) as usize, true)).or_insert(1);
                            }
                        }
                    }
                    Some(None) => {
                        for &v in c {
                            if movable(v, &free) {
                                *want.entry(((v - base) as usize, false)).or_insert(0) += 1;
                            }
                        }
                    }
                    None => {}
                }
            }
            let mut want: Vec<((usize, bool), usize)> = want.into_iter().collect();
            want.sort_unstable();
            let (fr, known) = (&free, &pulls);
            let got: Vec<Vec<(PullKey, (V3, f64))>> = want
                .par_iter()
                .map(|&((i, sliver), n)| {
                    let (mut p, mut bx, mut out) = (fr[i].p, fr[i].bx, Vec::new());
                    for _ in 0..n {
                        let k = pkey(i, p, bx, sliver);
                        let r = known.get(&k).copied().unwrap_or_else(|| pull(&fr[i], p, bx, sliver));
                        out.push((k, r));
                        (p, bx) = r;
                    }
                    out
                })
                .collect();
            pulls.extend(got.into_iter().flatten());
        }
        let mut moved = false;
        for c in &sverts {
            let Some(br) = branch(c, &free) else { continue };
            if let Some(k) = br {
                // along the surface (S3D-B, b-to-k-sculpt-split.md): each free end aims halfway to its cell's centre, is projected back onto the zero
                // set within its halved box, and moves only if the short edge grows (left at the centre it sat up to 4.75 m inside the rock)
                let (a0, a1) = (c[k], c[(k + 1) % 4]);
                for (v, other) in [(a0, a1), (a1, a0)] {
                    if movable(v, &free) {
                        let i = (v - base) as usize;
                        let po = pos(other, &free);
                        let fv = &free[i];
                        let old = len(sub(fv.p, po));
                        let (q, bx) = pulls.get(&pkey(i, fv.p, fv.bx, true)).copied().unwrap_or_else(|| pull(fv, fv.p, fv.bx, true));
                        if len(sub(q, po)) > old + 1e-3 {
                            let fv = &mut free[i];
                            fv.p = q;
                            fv.bx = bx;
                            moved = true;
                        }
                    }
                }
                st.pulled += 1;
                continue;
            }
            for &v in c {
                // a border vertex stays: the patch beyond pulls by its own quads, and both must keep the same rim
                if movable(v, &free) {
                    // halfway to the centre across (X / Z: the spacing lives there), then back onto the surface within the halved box and the layer
                    let i = (v - base) as usize;
                    let fv = &free[i];
                    let (q, bx) = pulls.get(&pkey(i, fv.p, fv.bx, false)).copied().unwrap_or_else(|| pull(fv, fv.p, fv.bx, false));
                    let fv = &mut free[i];
                    fv.p = q;
                    fv.bx = bx;
                    moved = true;
                }
            }
            st.pulled += 1;
        }
        if !moved {
            break;
        }
    }
    _tm.lap("air edges");
    {
        // an edge across a bore's air (Europe 9_48_88 / 59_85: a floor vertex and a vertex 8 m up the next cell at a portal under steep ground, the layers still
        // leaning there): its middle has no rock within AIR_EDGE, so the texels along it hang over APPROX in the air. Each free (non-border) end moves halfway
        // to the rock point nearest that middle, within its cell box, while the edge stays that far out (4 rounds). Only such edges move anything
        const AIR_EDGE: f64 = 3.5;
        let corner_long = |p: &[V3; 4]| (0..4).map(|k| len(sub(p[(k + 1) % 4], p[k])).max(len(sub(p[(k + 3) % 4], p[k])))).fold(f64::MAX, f64::min);
        let mut quads_of: HashMap<u32, Vec<usize>> = HashMap::default();
        for (qi, c) in sverts.iter().enumerate() {
            for &v in c {
                quads_of.entry(v).or_default().push(qi);
            }
        }
        // per edge (quad, side): whether rock lies within AIR_EDGE of its middle, with the two end positions it was asked for. The answer depends on them
        // alone, so each round asks every edge whose ends moved since on the threads first; the walk takes an answer whose ends are still those
        let mid_of = |pa: V3, pb: V3| -> V3 { [(pa[0] + pb[0]) / 2.0, (pa[1] + pb[1]) / 2.0, (pa[2] + pb[2]) / 2.0] };
        let key = |pa: V3, pb: V3| -> [u64; 6] { [pa[0].to_bits(), pa[1].to_bits(), pa[2].to_bits(), pb[0].to_bits(), pb[1].to_bits(), pb[2].to_bits()] };
        let mut rock_near: Vec<Option<([u64; 6], bool)>> = vec![None; 4 * sverts.len()];
        for _ in 0..4 {
            let todo: Vec<(usize, V3, V3)> = (0..4 * sverts.len())
                .filter_map(|e| {
                    let c = sverts[e / 4];
                    let (pa, pb) = (pos(c[e % 4], &free), pos(c[(e % 4 + 1) % 4], &free));
                    (rock_near[e].is_none_or(|(kk, _)| kk != key(pa, pb))).then_some((e, pa, pb))
                })
                .collect();
            let got: Vec<bool> = todo.par_iter().map(|&(_, pa, pb)| reaches(s, h, mid_of(pa, pb), AIR_EDGE, (false, false))).collect();
            for (&(e, pa, pb), r) in todo.iter().zip(got) {
                rock_near[e] = Some((key(pa, pb), r));
            }
            let mut moved = false;
            for (qi, c) in sverts.iter().enumerate() {
                for k in 0..4 {
                    let (a, b) = (c[k], c[(k + 1) % 4]);
                    let (pa, pb) = (pos(a, &free), pos(b, &free));
                    let mid = mid_of(pa, pb);
                    let near = match rock_near[4 * qi + k] {
                        Some((kk, r)) if kk == key(pa, pb) => r,
                        _ => reaches(s, h, mid, AIR_EDGE, (false, false)),
                    };
                    if near {
                        continue;
                    }
                    let Some((t, d)) = nearest(s, h, mid, 3.0 * AIR_EDGE, (false, false)) else { continue };
                    let rock = [mid[0] + d[0] * t, mid[1] + d[1] * t, mid[2] + d[2] * t];
                    for v in [a, b] {
                        if v < base || free[(v - base) as usize].on_x || free[(v - base) as usize].on_z {
                            continue;
                        }
                        let f = &free[(v - base) as usize];
                        let to = [(f.p[0] + rock[0]) / 2.0, (f.p[1] + rock[1]) / 2.0, (f.p[2] + rock[2]) / 2.0];
                        let to = [clip_np(to[0], f.cx - f.bx, f.cx + f.bx), to[1], clip_np(to[2], f.cz - f.bx, f.cz + f.bx)];
                        // (only if no quad of it falls under MIN_EDGE by the move: the texel spacing guard would refuse the patch instead)
                        let old = f.p;
                        let ok = quads_of.get(&v).is_none_or(|qs| {
                            qs.iter().all(|&qi| {
                                let c = &sverts[qi];
                                let at = |p: V3| -> [V3; 4] { std::array::from_fn(|k| if c[k] == v { p } else { pos(c[k], &free) }) };
                                corner_long(&at(to)) >= MIN_EDGE || corner_long(&at(old)) < MIN_EDGE
                            })
                        });
                        if ok {
                            free[(v - base) as usize].p = to;
                            moved = true;
                        }
                    }
                }
            }
            if !moved {
                break;
            }
        }
    }
    _tm.lap("to rock");
    // a free vertex the repairs left more than 3.5 m from any rock (the rounds pull vertices towards their cells' centres and, with no rock within 2 m,
    // leave them there: Europe 9_61_83 / 48_86 at tunnel portals under shallow rock, texels 4.2-4.3 m off it): onto the nearest rock point within its cell
    // box; the short-quad fallback below then mends any quad that shortens (S3D-K2)
    {
        // (each vertex on its own thread: it moves by its own position alone)
        free.par_iter_mut().for_each(|f| {
            if f.on_x || f.on_z || reaches(s, h, f.p, 3.5, (false, false)) {
                return;
            }
            if let Some((t, d)) = nearest(s, h, f.p, 10.5, (false, false)) {
                f.p = [clip_np(f.p[0] + d[0] * t, f.cx - HALF, f.cx + HALF), f.p[1] + d[1] * t, clip_np(f.p[2] + d[2] * t, f.cz - HALF, f.cz + HALF)];
            }
        });
    }
    _tm.lap("short quads");
    // a quad still too short once its free corners sit at their cells' centres (its other corners: border or ring vertices, which never move; Europe
    // 9_36_92: two off-plane border vertices, a ring vertex and a free vertex at its centre, 2.64 m): its free corners step away from the quad's middle
    // across (X / Z), 0.1 m at a time within HALF of their centres, until every corner's longer edge keeps a 3-texel tile over the 1.33 m floor. Free
    // (non-border) vertices only:
    // patch-local, the rims are untouched
    let mut quads_of: HashMap<u32, Vec<usize>> = HashMap::default();
    for (qi, c) in sverts.iter().enumerate() {
        for &v in c {
            quads_of.entry(v).or_default().push(qi);
        }
    }
    for qi in 0..sverts.len() {
        let c = sverts[qi];
        for _ in 0..20 {
            let p: [V3; 4] = std::array::from_fn(|k| pos(c[k], &free));
            if writer_long(&p) >= floor {
                break;
            }
            let (mx, mz) = (p.iter().map(|q| q[0]).sum::<f64>() / 4.0, p.iter().map(|q| q[2]).sum::<f64>() / 4.0);
            let mut moved = false;
            for &v in &c {
                if v < base || free[(v - base) as usize].on_x || free[(v - base) as usize].on_z {
                    continue;
                }
                let f = &free[(v - base) as usize];
                let (dx, dz) = (f.p[0] - mx, f.p[2] - mz);
                let l = (dx * dx + dz * dz).sqrt();
                if l < 1e-9 {
                    continue;
                }
                let old = f.p;
                let to = |wx: f64, wz: f64| [clip_np(old[0] + 0.1 * wx * dx / l, f.cx - HALF, f.cx + HALF), old[1], clip_np(old[2] + 0.1 * wz * dz / l, f.cz - HALF, f.cz + HALF)];
                // (no other quad of this vertex may fall under the floor by the move)
                let ok = |to: &V3| {
                    *to != old
                        && quads_of[&v].iter().all(|&o| {
                            let co = &sverts[o];
                            let at = |x: V3| -> [V3; 4] { std::array::from_fn(|k| if co[k] == v { x } else { pos(co[k], &free) }) };
                            o == qi || writer_long(&at(*to)) >= floor || writer_long(&at(old)) < floor
                        })
                };
                // straight away, else along one axis: beside another quad as short, only one of the two is free
                if let Some(to) = [to(1.0, 1.0), to(1.0, 0.0), to(0.0, 1.0)].into_iter().find(ok) {
                    free[(v - base) as usize].p = to;
                    moved = true;
                }
            }
            if !moved {
                break;
            }
        }
    }
    _tm.lap("back on");
    // back onto the surface: the repairs pull a corner towards its cell's centre, and beside a thin arm that lies up to a layer away from the rock. Each one left
    // over ON_SHAPE off it goes to the nearest rock point within its cell, or part of the way, as far as its quads keep the writer's floor and MAX_ASPECT and
    // hang no further off the surface in their middle (where any of that is broken already: no worse)
    const ON_SHAPE: f64 = 0.5;
    const HANG: f64 = 1.0;
    // (in groups of vertices that share no quad: a group's moves do not see each other, so each group runs in parallel and the result is always the same)
    let mut group = vec![u32::MAX; free.len()];
    for i in 0..free.len() {
        let taken: Vec<u32> = quads_of.get(&(base + i as u32)).into_iter().flatten().flat_map(|&o| sverts[o]).filter(|&v| v >= base).map(|v| group[(v - base) as usize]).collect();
        group[i] = (0..).find(|g| !taken.contains(g)).expect("a free group");
    }
    let groups = group.iter().max().map_or(0, |g| g + 1);
    for _ in 0..4 {
        let aims: Vec<Option<V3>> = free
            .par_iter()
            .map(|f| {
                if f.on_x || f.on_z {
                    return None;
                }
                let (t, d) = nearest(s, h, f.p, 4.0, (false, false)).filter(|n| n.0 > ON_SHAPE)?;
                Some([clip_np(f.p[0] + d[0] * t, f.cx - HALF, f.cx + HALF), f.p[1] + d[1] * t, clip_np(f.p[2] + d[2] * t, f.cz - HALF, f.cz + HALF)])
            })
            .collect();
        let mut moved = false;
        let step = |i: usize, free: &[Free]| -> Option<V3> {
            let (to, qs) = (aims[i]?, quads_of.get(&(base + i as u32))?);
            let (v, old) = (base + i as u32, free[i].p);
            let at = |x: V3, o: usize| -> [V3; 4] { std::array::from_fn(|k| if sverts[o][k] == v { x } else { pos(sverts[o][k], free) }) };
            // the writer's edge and the longest edge over the shortest
            let shape = |p: &[V3; 4]| -> (f64, f64) {
                let e: [f64; 4] = std::array::from_fn(|k| len(sub(p[(k + 1) % 4], p[k])));
                (writer_long(p), e.iter().copied().fold(0.0, f64::max) / e.iter().copied().fold(f64::MAX, f64::min).max(1e-9))
            };
            // the farthest of its middle and its edges' middles from the surface
            let hangs = |p: &[V3; 4]| -> f64 {
                let mid = |a: V3, b: V3| -> V3 { std::array::from_fn(|c| (a[c] + b[c]) / 2.0) };
                let m = [mid(p[0], p[1]), mid(p[1], p[2]), mid(p[2], p[3]), mid(p[3], p[0]), mid(mid(p[0], p[1]), mid(p[2], p[3]))];
                m.iter().map(|&m| nearest(s, h, m, 6.0, (false, false)).map_or(6.0, |n| n.0)).fold(0.0, f64::max)
            };
            let fits = |x: V3| {
                qs.iter().all(|&o| {
                    let (n, w) = (shape(&at(x, o)), shape(&at(old, o)));
                    (n.0 >= floor || n.0 >= w.0) && (n.1 <= MAX_ASPECT || n.1 <= w.1)
                }) && qs.iter().all(|&o| {
                    let n = hangs(&at(x, o));
                    n <= HANG || n <= hangs(&at(old, o))
                })
            };
            let part = |w: f64| -> V3 { std::array::from_fn(|c| old[c] + (to[c] - old[c]) * w) };
            [1.0, 0.5, 0.25].map(part).into_iter().find(|&x| fits(x))
        };
        for g in 0..groups {
            let now: Vec<(usize, V3)> = (0..free.len()).into_par_iter().filter(|&i| group[i] == g && aims[i].is_some()).filter_map(|i| Some((i, step(i, &free)?))).collect();
            moved |= !now.is_empty();
            for (i, x) in now {
                free[i].p = x;
            }
        }
        if !moved {
            break;
        }
    }
    _tm.lap("off count");
    // what the repairs leave off the zero set (the sliver repair moves free vertices to their cells' centres and leaves them there): counted for the
    // gate S3D-R asked for (free vertices <= 2 m off the solid); the board note b-to-k-sculpt-split.md has the data
    // (a border-plane vertex stays in its plane for both patches' rim: up to `OFF_BORDER` in the bore's air there is its exception, S3D-R pass 7)
    // (the searches on their own threads, counted in vertex order)
    let off: Vec<Option<(V3, Option<f64>)>> = free
        .par_iter()
        .map(|f| (!reaches(s, h, f.p, if f.on_x || f.on_z { OFF_BORDER } else { OFF_FREE }, (false, false))).then(|| (f.p, nearest(s, h, f.p, 8.0, (false, false)).map(|(t, _)| t))))
        .collect();
    for o in off.into_iter().flatten() {
        st.off_vertices += 1;
        st.off_where.push(o);
    }
    _tm.lap("coarsen");
    st.coarsened = coarsen(&mut sq, &mut sverts, &mut free, base, s, h, [ox, oz, cm.size], None);
    // the quad budget (a LOD 9 patch holds 8192 engine quads; the live converter adds seam skirts): over `budget` (SCULPT_BUDGET) the sculpt quads coarsen everywhere,
    // 0.5 m, then 1 and 2 m, before any refusal (S3D-K, orchestrator: no silent failure at the limit)
    let kept_hf = keep.iter().filter(|&&v| v).count();
    for t in [0.5, 1.0, 2.0] {
        if kept_hf + sq.len() <= budget {
            break;
        }
        st.coarsened += coarsen(&mut sq, &mut sverts, &mut free, base, s, h, [ox, oz, cm.size], Some(t));
        st.budget_tol = t;
    }
    if kept_hf + sq.len() > MAX_PATCH_QUADS {
        // (an interface: S3D-E's editor matches "quads after coarsening to 2 m exceed the N a patch holds" in steps/sculpt3d.py; keep the wording)
        return Err(refuse(format!(
            "{name}: {} quads after coarsening to 2 m exceed the {MAX_PATCH_QUADS} a patch holds: the sculpt here is too detailed for one patch (smooth or optimize it, or spread it over the patch border)",
            kept_hf + sq.len()
        )));
    }
    for c in &sverts {
        let p: [V3; 4] = std::array::from_fn(|k| pos(c[k], &free));
        let e: [f64; 4] = std::array::from_fn(|k| len(sub(p[(k + 1) % 4], p[k])));
        let (lo, hi) = (e.iter().copied().fold(f64::INFINITY, f64::min), e.iter().copied().fold(0.0, f64::max));
        let aspect = hi / lo.max(1e-9);
        st.worst_aspect = st.worst_aspect.max(aspect);
        st.slivers_left += (aspect > MAX_ASPECT) as usize;
    }
    _tm.lap("dirs");
    // the free vertices' records; a vertex the cell kept off the surface is counted, its direction aims at the nearest surface point (outward)
    let dn = |c: f64| clip_np((c * 127.0).round_ties_even(), -127.0, 127.0) as i8;
    let mut new_verts: Vec<ControlVertex> = Vec::with_capacity(free.len());
    let mut taken: HashSet<(i32, i32, i32)> = cm.verts.iter().map(|v| (v.xr, v.yr, v.zr)).collect();
    let mut on_rim: Vec<bool> = Vec::with_capacity(free.len());
    // (the searches on their own threads: each vertex's answer depends on it alone)
    let dirs: Vec<(bool, V3)> = free
        .par_iter()
        .map(|fv| {
            let p = fv.p;
            let near_t = nearest(s, h, p, 6.0, (false, false));
            let off = near_t.is_none_or(|(t, _)| t > 0.5);
            let n = match (fv.rim_dir, near_t) {
                (Some(d), _) => d,
                (None, Some((t, d))) if t > 0.25 => {
                    if s.dist(p, h) > 0.0 {
                        [-d[0], -d[1], -d[2]]
                    } else {
                        d
                    }
                }
                _ => solid_normal(s, h, p, 0.25),
            };
            (off, n)
        })
        .collect();
    for (fv, &(off, n)) in free.iter().zip(&dirs) {
        let p = fv.p;
        if off {
            st.off_surface += 1;
        }
        let (xr, zr) = (q(p[0] - ox), q(p[2] - oz));
        if !(0..=65535).contains(&xr) || !(0..=65535).contains(&zr) {
            return Err(refuse(format!("{name}: a sculpt vertex leaves the patch's position range")));
        }
        // two stacked cells may put their vertices on one point of a level floor (their layers lean): the later one moves up a height step (6.6 cm) at a time
        let mut yr = yraw(p[1]) as i32;
        while !taken.insert((xr as i32, yr, zr as i32)) {
            yr += 1;
        }
        new_verts.push(ControlVertex { xr: xr as i32, yr, zr: zr as i32, dir: [dn(n[0]), dn(n[1]), dn(n[2])] });
        on_rim.push(fv.on_x || fv.on_z);
    }
    st.free_vertices = free.len();
    st.rim_extra = free.iter().zip(&new_verts).filter(|(f, _)| f.off_plane).map(|(_, cv)| vert_pos(cv, lod)).collect();

    _tm.lap("quads");
    // the quads: wound outward, split along the shorter diagonal, corner 00 at the end of the longer edge (the writer's spacing rule reads the two edges at 00)
    let pos_of = |i: u32, nv: &[ControlVertex]| -> V3 {
        let cv = if i < base { cm.verts[i as usize] } else { nv[(i - base) as usize] };
        vert_pos(&cv, lod)
    };
    let mut out: Vec<(ControlQuad, bool)> = Vec::new();
    for (n, (cells, rock, air)) in sq.iter().enumerate() {
        let c = sverts[n];
        let p: [V3; 4] = std::array::from_fn(|k| pos_of(c[k], &new_verts));
        // cycle c0 c1 c2 c3 -> corners 00, 10, 11, 01; the shorter diagonal is 00-11
        let rot = if len(sub(p[2], p[0])) <= len(sub(p[3], p[1])) { 0 } else { 1 };
        let mut cyc = [c[rot], c[(rot + 1) % 4], c[(rot + 2) % 4], c[(rot + 3) % 4]];
        let mut pc = [p[rot], p[(rot + 1) % 4], p[(rot + 2) % 4], p[(rot + 3) % 4]];
        // outward: (01 - 00) x (11 - 00) + (11 - 00) x (10 - 00) points from rock to air. Taken from the four CELLS around the grid edge (their
        // lattice positions), not from the vertices: a quad the free vertices fold would otherwise flip against its neighbours (the winding comes from
        // the edge alone, so neighbouring quads always agree; the island's sculpted patches had 25-54 such edges)
        let cc: [V3; 4] = std::array::from_fn(|k| {
            let (ci, cj, ck) = cells[(rot + k) % 4];
            [ci as f64, ck as f64, cj as f64]
        });
        let nrm = {
            let (a, b) = (cross(sub(cc[3], cc[0]), sub(cc[2], cc[0])), cross(sub(cc[2], cc[0]), sub(cc[1], cc[0])));
            [a[0] + b[0], a[1] + b[1], a[2] + b[2]]
        };
        if dot(nrm, sub(*air, *rock)) < 0.0 {
            cyc.swap(1, 3);
            pc.swap(1, 3);
        }
        let mut v = [cyc[0], cyc[1], cyc[3], cyc[2]]; // 00, 10, 01, 11
        let mut pv = [pc[0], pc[1], pc[3], pc[2]];
        // the same quad from its opposite corner (same diagonal, same winding) when that corner has the longer edge
        let at00 = |q: &[V3; 4]| len(sub(q[1], q[0])).max(len(sub(q[2], q[0])));
        let opp = [pv[3], pv[2], pv[1], pv[0]];
        if at00(&opp) > at00(&pv) {
            v = [v[3], v[2], v[1], v[0]];
            pv = opp;
        }
        // tile: 3 texels, 5 where the quad would need a sphere code over 3's (radius around the centre, plus 2 m for the texels' reach)
        let ctr = [(pv[0][0] + pv[1][0] + pv[2][0] + pv[3][0]) / 4.0, (pv[0][1] + pv[1][1] + pv[2][1] + pv[3][1]) / 4.0, (pv[0][2] + pv[1][2] + pv[2][2] + pv[3][2]) / 4.0];
        let tile_sphere = sphere_tile(&pv);
        // and as many texels as the longest edge needs to keep its step under `step_aim` (the next tile would break the 1.33 m floor: stop)
        let tile_step = step_aim.map_or(3, |aim| {
            let l = at00(&pv);
            *[3u8, 5, 9, 17].iter().find(|&&t| l / ((t - 1) as f64) <= aim || l / ((2 * (t - 1)) as f64) < jc3_surface::MIN_TEXEL_SPACING).unwrap_or(&17)
        });
        let tile = tile_sphere.max(tile_step);
        let (li, lj) = (((ctr[0] / 2.0).floor().clamp(0.0, 255.0)) as i32, ((ctr[2] / 2.0).floor().clamp(0.0, 255.0)) as i32);
        let li = li & !1;
        let lj = lj & !1;
        let cells = vec![(li, lj, 2), (li / 8, lj / 8, 8), (li / 16, lj / 16, 16)];
        let param: [[f64; 2]; 4] = std::array::from_fn(|k| [pv[k][0] + ox, pv[k][2] + oz]);
        out.push((ControlQuad { v, tile, cells, leaf: (li, lj, 2), param }, true));
    }
    st.quads = out.len();

    // the free vertices' directions: the mean normal of their own quads (wound outward, so neighbours never point against each other: a texel between them is
    // displaced along a direction that is never near zero). The ring vertices keep the mesher's, which the height-field quads beside them share; a vertex on a patch
    // border keeps its piece's mean normal (`Free::rim_dir`, world data only: the patch beyond has the other half of its quads).
    let mut acc = vec![[0.0f64; 3]; new_verts.len()];
    for (qd, _) in &out {
        let p: [V3; 4] = std::array::from_fn(|c| pos_of(qd.v[c], &new_verts));
        // corners 00, 10, 01, 11: triangles (00, 01, 11) and (00, 11, 10)
        let (a, b) = (cross(sub(p[2], p[0]), sub(p[3], p[0])), cross(sub(p[3], p[0]), sub(p[1], p[0])));
        let n = [a[0] + b[0], a[1] + b[1], a[2] + b[2]];
        for &v in &qd.v {
            if v >= base {
                let e = &mut acc[(v - base) as usize];
                for c in 0..3 {
                    e[c] += n[c];
                }
            }
        }
    }
    for (k, v) in new_verts.iter_mut().enumerate() {
        let l = len(acc[k]);
        if l > 1e-9 && !on_rim[k] {
            let dn = |c: f64| clip_np((c / l * 127.0).round_ties_even(), -127.0, 127.0) as i8;
            v.dir = [dn(acc[k][0]), dn(acc[k][1]), dn(acc[k][2])];
        }
    }
    _tm.lap("aim");
    // a corner the repairs left off the surface whose direction passes the rock by: its texels would stay out there, a spike on the shape's side or a dent in it.
    // Its direction turns towards the nearest rock, only as far as it takes to land on it (every other vertex keeps its own; a border vertex's position and
    // direction come from world data alone, so both patches turn it alike)
    new_verts.par_iter_mut().for_each(|v| {
        let p = vert_pos(v, lod);
        let p = [p[0] + ox, p[1], p[2] + oz];
        if let Some(d) = aim_at_surface(s, h, p, v.dir.map(|c| c as f64 / 127.0)) {
            v.dir = d.map(|c| clip_np((c * 127.0).round_ties_even(), -127.0, 127.0) as i8);
        }
    });
    if step_aim.is_some() {
        equal_tiles_along(&mut out, &new_verts, cm, base, lod);
    }

    _tm.lap("out");
    // the new mesh: kept quads in their order, then the sculpt quads; vertices in first-use order; groups of kept pairs survive, the rest are single
    let had_fold = !cm.fold.is_empty();
    let mut remap = vec![u32::MAX; cm.quads.len()];
    let mut quads: Vec<ControlQuad> = Vec::new();
    let mut fold: Vec<bool> = Vec::new();
    let mut solid: Vec<bool> = Vec::new();
    for (k, qd) in cm.quads.iter().enumerate() {
        if keep[k] {
            remap[k] = quads.len() as u32;
            quads.push(qd.clone());
            fold.push(cm.is_fold(k));
            solid.push(false);
        }
    }
    let mut groups: Vec<(u32, Option<u32>)> = Vec::new();
    for &(a, b) in &cm.groups {
        let (ra, rb) = (remap[a as usize], b.map(|b| remap[b as usize]));
        match (ra != u32::MAX, rb) {
            (true, Some(rb)) if rb != u32::MAX => groups.push((ra, Some(rb))),
            (true, _) => groups.push((ra, None)),
            (false, Some(rb)) if rb != u32::MAX => groups.push((rb, None)),
            _ => {}
        }
    }
    for (qd, _) in out {
        groups.push((quads.len() as u32, None));
        quads.push(qd);
        fold.push(false);
        solid.push(true);
    }
    let all: Vec<ControlVertex> = cm.verts.iter().copied().chain(new_verts.iter().copied()).collect();
    let mut first: HashMap<u32, u32> = HashMap::default();
    let mut verts: Vec<ControlVertex> = Vec::new();
    for qd in quads.iter_mut() {
        for c in qd.v.iter_mut() {
            let n = *first.entry(*c).or_insert_with(|| {
                verts.push(all[*c as usize]);
                (verts.len() - 1) as u32
            });
            *c = n;
        }
    }
    let unique: HashSet<(i32, i32, i32, [i8; 3])> = verts.iter().map(|v| (v.xr, v.yr, v.zr, v.dir)).collect();
    if unique.len() != verts.len() {
        return Err(refuse(format!("{name}: two sculpt vertices quantise to one position")));
    }
    cm.verts = verts;
    cm.quads = quads;
    cm.groups = groups;
    cm.fold = if had_fold { fold } else { Vec::new() };
    cm.solid = solid;
    _tm.done(&name);
    Ok(st)
}
