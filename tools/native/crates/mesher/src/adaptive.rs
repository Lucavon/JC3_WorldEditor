//! `heightfield_mesh(H, px, pz, budget, tol, fine=None, lod=9, diagonal, directions)` (terrain_mesh_adaptive.py): the adaptive LOD 9 control mesh over a height field.
//!
//! The phases, as in the Python: lattice heights with the 32 m round the patch, the rim cuts, the forced splits (rim, sphere code, displacement range), the greedy phase
//! (largest error first, at most `budget` quads), `settle` (T-junction heights by `constrain`, splits of the big neighbour of a corner that moved too far), the directions with
//! the over-split loop (texels displaced along sloped directions must still fit the tile's sphere codes), then vertices, quads, cull keys and groups.
//!
//! Python's `leaves` is a `set` and its iteration order is not specified. Every place that iterates it (`constrain`, `settle`, the heap's first fill) goes through
//! [`Leaves::members`], which a test can shuffle (`MeshParams::leaf_shuffle`): the mesh must not change (an edge shared by two equal leaves has no vertex inside it, so
//! its owner is never read).

use crate::consts::*;
use crate::error::{Guard, MesherError};
use crate::lattice::{code_of, corners, dequant, deviation, max_dev, yraw, Lat};
use crate::rim::{rim_cuts, Rims};
use jc3_core::hash::{FxMap as HashMap, FxSet as HashSet};
use jc3_core::fold::FoldLayer;
use jc3_core::{ControlMesh, ControlQuad, ControlVertex, HeightSampler, PatchId};
use jc3_surface::{base_dirs, displace, slope_dirs, sphere_code, xz_pack, Tile, MAX_QUADS, V3};
use rayon::prelude::*;
use std::cell::Cell;
use std::cmp::Ordering;
use std::collections::{BTreeSet, BinaryHeap};

/// A leaf of the quadtree: lattice column `i`, row `j`, size `n` in lattice steps (2 m each).
pub type Q = (usize, usize, usize);

const W: usize = N_LAT + 1;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Diagonal {
    /// Each quad splits along the diagonal that fits the heightmap better.
    Best,
    /// Always 00-11.
    Fixed,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Directions {
    Vertical,
    Slope,
    /// Vertical inside, the slope directions on the rim vertices (`write_patch_ladder`'s sliver fix).
    Rim,
}

impl Directions {
    pub fn parse(s: &str) -> Result<Directions, MesherError> {
        match s {
            "vertical" => Ok(Directions::Vertical),
            "slope" => Ok(Directions::Slope),
            "rim" => Ok(Directions::Rim),
            _ => Err(MesherError::new(Guard::BadDirections, format!("directions '{s}': one of ('vertical', 'slope', 'rim')"))),
        }
    }
}

impl Diagonal {
    pub fn parse(s: &str) -> Diagonal {
        if s == "best" {
            Diagonal::Best
        } else {
            Diagonal::Fixed
        }
    }
}

/// The patch: its name and the world position of its corner (`worldlayout.patch_origin(px, pz, size)`).
#[derive(Clone, Copy, Debug)]
pub struct Patch {
    pub id: PatchId,
    pub ox: f64,
    pub oz: f64,
}

impl Patch {
    pub fn new(lod: u8, px: i32, pz: i32, ox: f64, oz: f64) -> Patch {
        Patch { id: PatchId { lod, px, pz }, ox, oz }
    }
}

#[derive(Clone, Debug)]
pub struct MeshParams {
    pub budget: i64,
    pub tol: f64,
    pub diagonal: Diagonal,
    pub directions: Directions,
    /// `math.tan(math.radians(SLOPE_FROM))` and `(SLOPE_TO)`: `math.tan` is not in `jc3_core::crt`, Python passes the constants (PORTING.md).
    pub tan_from: f64,
    pub tan_to: f64,
    /// Test hook: iterate `leaves` in a shuffled order (seeded). The mesh must not change.
    pub leaf_shuffle: Option<u64>,
    /// S3D: the texel step a sculpt quad's longest edge aims at (m; `sculpt::STEP_AIM_DEFAULT`, off for now): a tall quad on a steep face takes a larger
    /// tile. None: the tile by sphere code only (also an atlas-full vanilla patch's last resort, `kern/src/vanilla.rs`).
    pub step_aim: Option<f64>,
    /// Over this many quads the patch's sculpt coarsens (`sculpt::SCULPT_BUDGET`; a quarter of a far patch gets its share, `far`).
    pub sculpt_budget: usize,
}

impl MeshParams {
    pub fn new(budget: i64, tol: f64, diagonal: Diagonal, directions: Directions, tan_from: f64, tan_to: f64) -> MeshParams {
        MeshParams { budget, tol, diagonal, directions, tan_from, tan_to, leaf_shuffle: None, step_aim: crate::sculpt::STEP_AIM_DEFAULT, sculpt_budget: crate::sculpt::SCULPT_BUDGET }
    }
}

/// What a run went through: which branches of the mesher a case reaches (the tests add them up to show what the corpus covers).
#[derive(Clone, Debug, Default, PartialEq, Eq)]
pub struct MeshStats {
    pub leaves_forced: usize,
    pub greedy_splits: usize,
    /// The heap ended on the budget (`len(leaves) + 3 > min(budget, MAX_QUADS)`), on the tolerance, or because it ran empty.
    pub heap_budget: bool,
    pub heap_tol: bool,
    pub heap_empty: bool,
    pub heap_rim_locked: usize,
    /// Leaves when the greedy phase ended.
    pub leaves_greedy: usize,
    /// `settle` found more owners than the budget has room for, with some room left (`[:max(0, (cap - len) // 3)]` cut some off but not all: the order of the owners decides which).
    pub settle_room_bound: usize,
    /// Vertices that lay strictly inside two different edges (Python's `moved.setdefault` would keep the first): 0 everywhere, a vertex that is a corner of a leaf is inside no edge of a leaf.
    pub moved_conflicts: usize,
    pub settle_calls: usize,
    pub settle_iterations: usize,
    pub settle_splits: usize,
    /// `settle` used all 16 iterations and split on the last one (its result is then stale: kept, as in Python).
    pub settle_exhausted: bool,
    pub direction_rounds: usize,
    pub over_splits: usize,
    /// The 5th round of the directions loop still found quads over their sphere code (they stay, `write_mesh` counts them).
    pub over_left: usize,
    pub t_vertices: usize,
    pub flipped: usize,
    pub pairs: usize,
}

pub struct MeshOut {
    pub mesh: ControlMesh,
    pub stats: MeshStats,
}

// ---------------------------------------------------------------- leaves

fn splitmix(s: &mut u64) -> u64 {
    *s = s.wrapping_add(0x9E37_79B9_7F4A_7C15);
    let mut z = *s;
    z = (z ^ (z >> 30)).wrapping_mul(0xBF58_476D_1CE4_E5B9);
    z = (z ^ (z >> 27)).wrapping_mul(0x94D0_49BB_1331_11EB);
    z ^ (z >> 31)
}

struct Leaves {
    set: BTreeSet<Q>,
    shuffle: Option<u64>,
    passes: Cell<u64>,
}

impl Leaves {
    fn new(shuffle: Option<u64>) -> Leaves {
        let mut set = BTreeSet::new();
        for j in (0..N_LAT).step_by(ROOT) {
            for i in (0..N_LAT).step_by(ROOT) {
                set.insert((i, j, ROOT));
            }
        }
        Leaves { set, shuffle, passes: Cell::new(0) }
    }

    fn len(&self) -> usize {
        self.set.len()
    }

    fn contains(&self, q: &Q) -> bool {
        self.set.contains(q)
    }

    /// `sorted(leaves)`: tuples (i, j, n) in lexicographic order.
    fn sorted(&self) -> Vec<Q> {
        self.set.iter().copied().collect()
    }

    /// `for q in leaves`: the members in the order of one iteration of a Python set, which the Python leaves open. Sorted, or shuffled differently on every call.
    fn members(&self) -> Vec<Q> {
        let mut v = self.sorted();
        if let Some(seed) = self.shuffle {
            let p = self.passes.get();
            self.passes.set(p + 1);
            let mut s = seed ^ p.wrapping_mul(0xD6E8_FEB8_6659_FD93);
            for k in (1..v.len()).rev() {
                let r = (splitmix(&mut s) % (k as u64 + 1)) as usize;
                v.swap(k, r);
            }
        }
        v
    }

    /// `split(q)`: the quad out, its four children in.
    fn split(&mut self, q: Q) -> [Q; 4] {
        let (i, j, n) = q;
        self.set.remove(&q);
        let h = n / 2;
        let kids = [(i, j, h), (i + h, j, h), (i, j + h, h), (i + h, j + h, h)];
        self.set.extend(kids);
        kids
    }
}

// ---------------------------------------------------------------- heap

/// `(-dev, (i, j, n))` of Python's heap: the smallest pops first, so the largest error, and the smallest (i, j, n) among equal errors. -0.0 and 0.0 are equal there.
#[derive(Clone, Copy)]
struct Item {
    neg_dev: f64,
    q: Q,
}

impl Item {
    fn key_cmp(&self, o: &Item) -> Ordering {
        self.neg_dev.partial_cmp(&o.neg_dev).unwrap_or(Ordering::Equal).then(self.q.cmp(&o.q))
    }
}

impl PartialEq for Item {
    fn eq(&self, o: &Item) -> bool {
        self.key_cmp(o) == Ordering::Equal
    }
}
impl Eq for Item {}
impl PartialOrd for Item {
    fn partial_cmp(&self, o: &Item) -> Option<Ordering> {
        Some(self.cmp(o))
    }
}
impl Ord for Item {
    /// `BinaryHeap` is a max-heap: reverse, so the smallest Python tuple is the greatest.
    fn cmp(&self, o: &Item) -> Ordering {
        o.key_cmp(self)
    }
}

// ---------------------------------------------------------------- the mesher's state

#[derive(Clone, Copy)]
struct Info {
    dev: f64,
    forced: bool,
}

/// One entry of `chain`: (the vertex (j, i), end a (j, i), end b (j, i), k / n).
type ChainStep = ((usize, usize), (usize, usize), (usize, usize), f64);

/// `(yr, moved, chain)` of `constrain`.
struct Constrained {
    yr: Vec<i64>,
    /// vertex (j, i) -> the leaf owning the edge it moved onto (None: a rim segment).
    moved: HashMap<(usize, usize), Option<Q>>,
    /// (vertex (j, i), end a (j, i), end b (j, i), k / n) in the order the edges were walked.
    chain: Vec<ChainStep>,
    /// Edges that found their vertex already moved by another edge.
    conflicts: usize,
}

struct Work<'a> {
    hg: Lat,
    yq: Lat,
    yr0: Vec<i64>,
    rims: Rims,
    best: bool,
    tol: f64,
    /// `min(budget, MAX_QUADS)`.
    cap: i64,
    leaves: Leaves,
    cache: HashMap<Q, Info>,
    stats: MeshStats,
    /// `fine`: the quads the folds' region forces down to 4 m, and the patch origin.
    folds: Option<&'a FoldLayer<'a>>,
    /// S3D: a sculpted solid forces 4 m quads around its changes (`sculpt::near`).
    solid: Option<&'a dyn jc3_core::solid::Solid>,
    ox: f64,
    oz: f64,
}

impl Work<'_> {
    /// `info(i, j, n)`: (control deviation, forced split?) of a quad bigger than 2 lattice steps.
    fn info(&mut self, q: Q) -> Info {
        if let Some(v) = self.cache.get(&q) {
            return *v;
        }
        let (i, j, n) = q;
        let c4 = corners(&self.yq, i, j, n);
        let dev = deviation(&self.hg, i, j, n, &c4, self.best);
        let code = code_of(&self.hg, i, j, n, i as f64 * LATTICE, j as f64 * LATTICE);
        let r = &self.rims;
        let forced = n > 2
            && (code > top_code(n)
                || dev > DISP_SAFE
                || (j == 0 && (r.s[i] as usize) < n)
                || (j + n == N_LAT && (r.n[i] as usize) < n)
                || (i == 0 && (r.w[j] as usize) < n)
                || (i + n == N_LAT && (r.e[j] as usize) < n)
                || self.folds.is_some_and(|f| f.near(self.ox + i as f64 * LATTICE, self.oz + j as f64 * LATTICE, self.ox + (i + n) as f64 * LATTICE, self.oz + (j + n) as f64 * LATTICE, 4.0))
                || self.solid.is_some_and(|s| crate::sculpt::near(s, self.ox + i as f64 * LATTICE, self.oz + j as f64 * LATTICE, self.ox + (i + n) as f64 * LATTICE, self.oz + (j + n) as f64 * LATTICE)));
        let v = Info { dev, forced };
        self.cache.insert(q, v);
        v
    }

    /// `rim_locked(q)`: a quad on the rim no larger than its segment stays whole (unless a guard forces it).
    fn rim_locked(&self, q: Q) -> bool {
        let (i, j, n) = q;
        let h = n / 2;
        let r = &self.rims;
        (j == 0 && (r.s[i] as usize) > h) || (j + n == N_LAT && (r.n[i] as usize) > h) || (i == 0 && (r.w[j] as usize) > h) || (i + n == N_LAT && (r.e[j] as usize) > h)
    }

    /// `final_dev(yr, q)`: (deviation from the control surface with the constrained corner heights, does the other diagonal fit better by more than 1e-6?).
    fn final_dev(&self, yr: &[i64], q: Q) -> (f64, bool) {
        let (i, j, n) = q;
        let c4 = [dequant(yr[j * W + i]), dequant(yr[j * W + i + n]), dequant(yr[(j + n) * W + i]), dequant(yr[(j + n) * W + i + n])];
        let d0 = max_dev(&self.hg, i, j, n, &c4, false);
        if !self.best {
            return (d0, false);
        }
        let d1 = max_dev(&self.hg, i, j, n, &c4, true);
        (if d1 < d0 { d1 } else { d0 }, d1 < d0 - 1e-6)
    }

    /// `constrain()`: a vertex strictly inside a longer edge (leaf side or rim segment) takes that edge's raw height, longest edge first, so an edge's ends are final when it
    /// is processed.
    fn constrain(&self) -> Constrained {
        let mut yr = self.yr0.clone();
        let mut isv = vec![false; W * W];
        let mut edges: HashMap<(usize, usize, usize, u8), Option<Q>> = HashMap::default();
        for (i, j, n) in self.leaves.members() {
            for (jj, ii) in [(j, i), (j, i + n), (j + n, i), (j + n, i + n)] {
                isv[jj * W + ii] = true;
            }
            // (i, j, length, axis 0 = along X); two equal leaves sharing an edge overwrite each other's owner, which nothing reads (no vertex lies inside such an edge)
            for e in [(i, j, n, 0u8), (i, j + n, n, 0), (i, j, n, 1), (i + n, j, n, 1)] {
                edges.insert(e, Some((i, j, n)));
            }
        }
        for (side, seg) in self.rims.sides() {
            let mut k = 0;
            while k < N_LAT {
                let n = seg[k] as usize;
                assert!(n > 0, "rim segment of length 0 at {side} {k}"); // every lattice step of a side belongs to a segment; a 0 would walk on the spot for ever
                let fixed = if side == "s" || side == "w" { 0 } else { N_LAT };
                let key = if side == "s" || side == "n" { (k, fixed, n, 0u8) } else { (fixed, k, n, 1u8) };
                edges.insert(key, None);
                k += n;
            }
        }
        let mut ordered: Vec<_> = edges.into_iter().collect();
        // sorted(edges.items(), key=lambda e: (-e[0][2], e[0])): longest first, then the key itself
        ordered.sort_by(|a, b| b.0 .2.cmp(&a.0 .2).then(a.0.cmp(&b.0)));
        let mut moved: HashMap<(usize, usize), Option<Q>> = HashMap::default();
        let mut chain = Vec::new();
        let mut conflicts = 0;
        for ((i, j, n, ax), owner) in ordered {
            let (di, dj) = if ax == 0 { (1, 0) } else { (0, 1) };
            let a = yr[j * W + i];
            let b = yr[(j + dj * n) * W + i + di * n];
            for k in 1..n {
                let (jj, ii) = (j + dj * k, i + di * k);
                if isv[jj * W + ii] {
                    // int(round(a + (b - a) * k / n)): int64 arithmetic, then a true division
                    yr[jj * W + ii] = (a as f64 + ((b - a) * k as i64) as f64 / n as f64).round_ties_even() as i64;
                    match moved.entry((jj, ii)) {
                        std::collections::hash_map::Entry::Vacant(v) => {
                            v.insert(owner);
                        }
                        std::collections::hash_map::Entry::Occupied(_) => conflicts += 1,
                    }
                    chain.push(((jj, ii), (j, i), (j + dj * n, i + di * n), k as f64 / n as f64));
                }
            }
        }
        Constrained { yr, moved, chain, conflicts }
    }

    /// `settle()`: constrain, and split the big neighbour of a corner that moved too far, while the budget lasts (at most 16 times). Returns the last `constrain`, even where
    /// the last iteration split (then it is stale against the leaves, as in Python).
    fn settle(&mut self) -> Constrained {
        self.stats.settle_calls += 1;
        let mut last = None;
        for it in 0..SETTLE_ITERS {
            let c = self.constrain();
            let mut owners: Vec<Q> = Vec::new();
            for q in self.leaves.members() {
                if self.final_dev(&c.yr, q).0 > self.tol {
                    let (i, j, n) = q;
                    for cc in [(j, i), (j, i + n), (j + n, i), (j + n, i + n)] {
                        if let Some(Some(o)) = c.moved.get(&cc) {
                            if !owners.contains(o) {
                                owners.push(*o);
                            }
                        }
                    }
                }
            }
            owners.sort(); // sorted(...): the Python set of owners has no order, the slice that follows must not depend on it
            let room = (self.cap - self.leaves.len() as i64).div_euclid(3).max(0) as usize;
            let owners: Vec<Q> = owners.into_iter().filter(|o| self.leaves.contains(o) && o.2 > 2 && !self.rim_locked(*o)).collect();
            if room > 0 && owners.len() > room {
                self.stats.settle_room_bound += 1;
            }
            let owners: Vec<Q> = owners.into_iter().take(room).collect();
            self.stats.moved_conflicts += c.conflicts;
            last = Some(c);
            self.stats.settle_iterations += 1;
            if owners.is_empty() {
                break;
            }
            for o in owners {
                self.leaves.split(o);
                self.stats.settle_splits += 1;
            }
            if it == SETTLE_ITERS - 1 {
                self.stats.settle_exhausted = true;
            }
        }
        last.expect("settle runs at least once")
    }
}

// ---------------------------------------------------------------- heightfield_mesh

fn build_hx(h: &HeightSampler<'_>, ox: f64, oz: f64) -> Lat {
    let e = ROOT as i64;
    let side = N_LAT + 2 * ROOT + 1;
    // gx = np.arange(-E, n_lat + E + 1) * LATTICE
    let gx: Vec<f64> = (0..side as i64).map(|k| (k - e) as f64 * LATTICE).collect();
    // (each row on its own thread: a sample depends on its point alone; the column tops of a sculpt make it the cost of a live tick)
    let mut v = vec![0.0; side * side];
    v.par_chunks_mut(side).enumerate().for_each(|(j, row)| {
        for (i, y) in row.iter_mut().enumerate() {
            *y = h.height(ox + gx[i], oz + gx[j]);
        }
    });
    Lat { w: side, v }
}

/// The rim cuts of a patch alone (`rim_cuts` over the lattice heights with the 32 m round it): what both patches of a border compute alike.
pub fn patch_rim_cuts(h: &HeightSampler<'_>, patch: &Patch, tol: f64, diagonal: Diagonal) -> Rims {
    let hx = build_hx(h, patch.ox, patch.oz);
    rim_cuts(&hx, ROOT, tol, diagonal == Diagonal::Best)
}

pub fn heightfield_mesh(h: &HeightSampler<'_>, patch: &Patch, p: &MeshParams) -> Result<MeshOut, MesherError> {
    if patch.id.lod != 9 {
        return Err(MesherError::new(Guard::NotLod9, "adaptive mesh: LOD 9 only"));
    }
    let (ox, oz) = (patch.ox, patch.oz);
    let best = p.diagonal == Diagonal::Best;
    let hx = build_hx(h, ox, oz);
    let hg = hx.window(ROOT, ROOT, W);
    let yr0: Vec<i64> = hg.v.iter().map(|&y| yraw(y)).collect();
    let yq = Lat { w: W, v: yr0.iter().map(|&r| dequant(r)).collect() };
    let rims = rim_cuts(&hx, ROOT, p.tol, best);
    let mut w = Work {
        hg,
        yq,
        yr0,
        rims,
        best,
        tol: p.tol,
        cap: p.budget.min(MAX_QUADS as i64),
        leaves: Leaves::new(p.leaf_shuffle),
        cache: HashMap::default(),
        stats: MeshStats::default(),
        folds: h.folds,
        solid: h.solid,
        ox,
        oz,
    };

    // forced splits first (rim, sphere, range): the set they leave does not depend on the order
    let mut todo = w.leaves.sorted();
    while let Some(q) = todo.pop() {
        if q.2 > 2 && w.info(q).forced {
            w.stats.leaves_forced += 1;
            todo.extend(w.leaves.split(q));
        }
    }
    // S3D: the 4 m quads a sculpt forced (`sculpt::near`) do not use the budget: a long road tunnel forces thousands along its footprint, and the rest of a
    // steep patch then got 32 m quads whose texels missed the ground by metres (RD-11's Europe tunnels, S3D-K2). The cap stays the engine's 8,192.
    if let Some(s) = w.solid {
        let near = w
            .leaves
            .members()
            .into_iter()
            .filter(|q| q.2 <= 2)
            .filter(|q| {
                let (x0, z0) = (ox + q.0 as f64 * LATTICE, oz + q.1 as f64 * LATTICE);
                crate::sculpt::near(s, x0, z0, x0 + q.2 as f64 * LATTICE, z0 + q.2 as f64 * LATTICE)
            })
            .count() as i64;
        w.cap = (p.budget + near).min(MAX_QUADS as i64);
    }
    // greedy: the largest error first
    let mut heap: BinaryHeap<Item> = BinaryHeap::new();
    for q in w.leaves.members() {
        if q.2 > 2 {
            heap.push(Item { neg_dev: -w.info(q).dev, q });
        }
    }
    loop {
        if heap.is_empty() {
            w.stats.heap_empty = true;
            break;
        }
        if w.leaves.len() as i64 + 3 > w.cap {
            w.stats.heap_budget = true;
            break;
        }
        let it = heap.pop().expect("a heap that is not empty");
        if -it.neg_dev <= p.tol {
            w.stats.heap_tol = true;
            break;
        }
        if w.rim_locked(it.q) {
            w.stats.heap_rim_locked += 1;
            continue;
        }
        w.stats.greedy_splits += 1;
        for k in w.leaves.split(it.q) {
            if k.2 > 2 {
                heap.push(Item { neg_dev: -w.info(k).dev, q: k });
            }
        }
    }
    w.stats.leaves_greedy = w.leaves.len();
    if w.leaves.len() > MAX_QUADS {
        return Err(MesherError::new(Guard::TooManyQuads, format!("patch 9_{}_{}: {} quads > {} (GPU upload slot)", patch.id.px, patch.id.pz, w.leaves.len(), MAX_QUADS)));
    }

    // directions: per lattice vertex (a function of the world position), the T-junction vertices along their edge, and the over-split loop
    let g: Vec<f64> = (0..W).map(|k| k as f64 * LATTICE).collect();
    let base: Option<Vec<[i8; 3]>> = if p.directions == Directions::Vertical {
        None
    } else {
        let mut x = Vec::with_capacity(W * W);
        let mut z = Vec::with_capacity(W * W);
        for j in 0..W {
            for i in 0..W {
                x.push(ox + g[i]);
                z.push(oz + g[j]);
            }
        }
        let mut out = vec![[0i8; 3]; W * W];
        slope_dirs(h, &x, &z, p.tan_from, p.tan_to, &mut out);
        Some(out)
    };
    let mut dirs: Option<Vec<[i32; 3]>> = None;
    let mut fin: Option<Constrained> = None;
    let mut tile_cache: HashMap<usize, Tile> = HashMap::default();
    let (mut tb, mut td, mut dd): (Vec<V3>, Vec<V3>, Vec<f64>) = (Vec::new(), Vec::new(), Vec::new());
    for rnd in 0..DIRECTION_ROUNDS {
        let c = w.settle();
        w.stats.direction_rounds += 1;
        dirs = None;
        let Some(base) = &base else {
            fin = Some(c);
            break;
        };
        let mut d: Vec<[i32; 3]> = base.iter().map(|v| [v[0] as i32, v[1] as i32, v[2] as i32]).collect();
        for &((jj, ii), a, b, f) in &c.chain {
            let (da, db) = (d[a.0 * W + a.1], d[b.0 * W + b.1]);
            let mut r = [0i32; 3];
            for k in 0..3 {
                // np.round(dirs[a] + (dirs[b] - dirs[a]) * f).astype(int)
                r[k] = (da[k] as f64 + (db[k] - da[k]) as f64 * f).round_ties_even() as i32;
            }
            d[jj * W + ii] = r;
        }
        if p.directions == Directions::Rim {
            for j in 1..W - 1 {
                for i in 1..W - 1 {
                    d[j * W + i] = [0, 127, 0];
                }
            }
        }
        let mut over: Vec<Q> = Vec::new();
        for q in w.leaves.sorted() {
            let (i, j, n) = q;
            let cj = [j, j, j + n, j + n];
            let ci = [i, i + n, i, i + n];
            let mut dc: [[i32; 3]; 4] = std::array::from_fn(|k| d[cj[k] * W + ci[k]]);
            if n <= 2 || w.rim_locked(q) || !dc.iter().any(|v| v[0] != 0 || v[2] != 0) {
                continue;
            }
            let mut pc: [V3; 4] = std::array::from_fn(|k| [g[ci[k]], dequant(c.yr[cj[k] * W + ci[k]]), g[cj[k]]]);
            if w.final_dev(&c.yr, q).1 {
                let ord = [1, 3, 0, 2];
                pc = ord.map(|k| pc[k]);
                dc = ord.map(|k| dc[k]);
            }
            let dirs_f: [V3; 4] = dc.map(|v| [v[0] as f64 / 127.0, v[1] as f64 / 127.0, v[2] as f64 / 127.0]);
            let tl = tile_of(n) as usize;
            let tile = tile_cache.entry(tl).or_insert_with(|| Tile::new(tl));
            base_dirs(tile, &pc, &dirs_f, &mut tb, &mut td);
            displace(h, ox, oz, &tb, &td, &mut dd);
            // (B + D * d[..., None])[:tl, :tl]
            let pts = (0..tl * tl).map(|k| {
                let idx = (k / tl) * tile.pl + k % tl;
                let (b, v, dist) = (tb[idx], td[idx], dd[idx]);
                [b[0] + v[0] * dist, b[1] + v[1] * dist, b[2] + v[2] * dist]
            });
            let pts: Vec<V3> = pts.collect();
            if sphere_code(pts.iter().copied(), 9).0 > top_code(n) {
                over.push(q);
            }
        }
        dirs = Some(d);
        let last = c;
        if over.is_empty() || rnd == DIRECTION_ROUNDS - 1 {
            w.stats.over_left = over.len();
            fin = Some(last);
            break;
        }
        for q in over {
            w.leaves.split(q);
            w.stats.over_splits += 1;
        }
        fin = Some(last);
    }
    let fin = fin.expect("the directions loop runs at least once");
    let yr = &fin.yr;
    w.stats.t_vertices = fin.chain.len();

    // vertices, quads (row-major by corner), cull keys (own quad, its 16 m and 32 m ancestors), 1 x 2 groups along Z
    let (off, rng, div) = xz_pack(9);
    let xr: Vec<i64> = g.iter().map(|&v| ((v - off) * div / rng).round_ties_even() as i64).collect();
    let mut mesh = ControlMesh { lod: 9, px: patch.id.px, pz: patch.id.pz, size: patch.id.size(), ox, oz, ..Default::default() };
    let mut vid: HashMap<(i32, i32, i32, [i8; 3]), u32> = HashMap::default();
    let mut vertex = |mesh: &mut ControlMesh, xr: i64, yr: i64, zr: i64, d: [i8; 3]| -> u32 {
        let key = (xr as i32, yr as i32, zr as i32, d);
        *vid.entry(key).or_insert_with(|| {
            mesh.verts.push(ControlVertex { xr: key.0, yr: key.1, zr: key.2, dir: d });
            (mesh.verts.len() - 1) as u32
        })
    };
    let dv = |j: usize, i: usize| -> [i8; 3] {
        match &dirs {
            None => [0, 127, 0],
            Some(d) => {
                let v = d[j * W + i];
                [v[0] as i8, v[1] as i8, v[2] as i8]
            }
        }
    };
    let mut leaves: Vec<Q> = w.leaves.sorted();
    leaves.sort_by_key(|q| (q.1, q.0));
    let mut index: HashMap<Q, u32> = HashMap::default();
    let mut flipped: HashSet<Q> = HashSet::default();
    for &(i, j, n) in &leaves {
        let corner = [(0, 0), (n, 0), (0, n), (n, n)];
        let mut v: [u32; 4] = std::array::from_fn(|k| {
            let (a, b) = corner[k];
            vertex(&mut mesh, xr[i + a], yr[(j + b) * W + i + a], xr[j + b], dv(j + b, i + a))
        });
        let mut prm: [[f64; 2]; 4] = std::array::from_fn(|k| {
            let (a, b) = corner[k];
            [ox + g[i + a], oz + g[j + b]]
        });
        if w.final_dev(yr, (i, j, n)).1 {
            // corners rotated: the quad splits along 10-01
            v = [v[1], v[3], v[0], v[2]];
            prm = [prm[1], prm[3], prm[0], prm[2]];
            flipped.insert((i, j, n));
            w.stats.flipped += 1;
        }
        let cells = vec![(i as i32, j as i32, n as i32), ((i / 8) as i32, (j / 8) as i32, 8), ((i / 16) as i32, (j / 16) as i32, 16)];
        mesh.quads.push(ControlQuad { v, tile: tile_of(n), cells, leaf: (i as i32, j as i32, n as i32), param: prm });
        index.insert((i, j, n), (mesh.quads.len() - 1) as u32);
    }
    let mut paired = vec![false; mesh.quads.len()];
    for &(i, j, n) in &leaves {
        let k = index[&(i, j, n)] as usize;
        if paired[k] {
            continue;
        }
        let up = index.get(&(i, j + n, n)).copied();
        match up {
            Some(u) if !paired[u as usize] && !flipped.contains(&(i, j, n)) && !flipped.contains(&(i, j + n, n)) => {
                mesh.groups.push((k as u32, Some(u)));
                paired[k] = true;
                paired[u as usize] = true;
                w.stats.pairs += 1;
            }
            _ => {
                mesh.groups.push((k as u32, None));
                paired[k] = true;
            }
        }
    }
    Ok(MeshOut { mesh, stats: w.stats })
}
