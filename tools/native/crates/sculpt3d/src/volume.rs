//! The sparse volume: 8³ bricks of quantised distances over the ground, a column index (which brick layers a brick column
//! has), strokes with per-stroke undo / redo as brick deltas, the dirty chunk columns the mesh cache must rebuild.

use crate::brush::{Brush, Dab};
use crate::ground::{Columns, Ground};
use crate::hash::{FxMap, FxSet};
use crate::whole::Change;
use crate::{fdiv, B, B3, V3};
use jc3_core::memo::Memo;
use rayon::prelude::*;
use std::collections::BTreeSet;
use std::sync::Arc;

#[derive(Clone, PartialEq, Eq, Debug)]
pub enum Brick {
    /// All 512 samples the same value (a carved-out interior, a filled block).
    Uniform(i16),
    /// Sample (x, y, z) of the brick at `x + 8 y + 64 z`.
    Dense(Box<[i16; B3]>),
}

impl Brick {
    #[inline]
    pub fn get(&self, idx: usize) -> i16 {
        match self {
            Brick::Uniform(v) => *v,
            Brick::Dense(a) => a[idx],
        }
    }

    pub fn from_values(v: &[i16]) -> Brick {
        let first = v[0];
        if v.iter().all(|&x| x == first) {
            Brick::Uniform(first)
        } else {
            let mut a = Box::new([0i16; B3]);
            a.copy_from_slice(v);
            Brick::Dense(a)
        }
    }

    pub fn bytes(&self) -> usize {
        match self {
            Brick::Uniform(_) => 2,
            Brick::Dense(_) => 2 * B3,
        }
    }
}

/// An optimize stroke: decimate the mesh within `r` of `c` to `tol` metres.
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct OptRegion {
    pub c: V3,
    pub r: f64,
    pub tol: f64,
}

/// One stroke's change: every brick it touched, before and after (None = not stored = the ground), and the optimize regions it
/// added.
#[derive(Clone, Default)]
pub struct Delta {
    pub bricks: Vec<([i32; 3], Option<Brick>, Option<Brick>)>,
    pub opt: Vec<OptRegion>,
}

/// The stroke being drawn.
pub struct Stroke {
    pub brush: Brush,
    pub dabs: Vec<Dab>,
    pub before: FxMap<[i32; 3], Option<Brick>>,
    pub opt: Vec<OptRegion>,
    /// The brick box (inclusive) of what the last `Volume::dabs` changed.
    pub(crate) changed: Option<[i32; 6]>,
    /// Of `before`, the bricks a road's bed lay on: as they looked then (`beds.rs`).
    pub(crate) seen: FxMap<[i32; 3], Option<Brick>>,
    /// The bricks a whole stroke's points make otherwise than they are stored, without specks (`loose.rs`).
    pub(crate) raw: FxMap<[i32; 3], Option<Brick>>,
    /// A whole stroke's working state (`whole.rs`).
    pub(crate) whole: Option<Box<crate::whole::Whole>>,
}

impl Stroke {
    /// Bricks `lo..=hi` changed.
    pub(crate) fn touched(&mut self, lo: [i32; 3], hi: [i32; 3]) {
        let b = self.changed.get_or_insert([lo[0], lo[1], lo[2], hi[0], hi[1], hi[2]]);
        for c in 0..3 {
            b[c] = b[c].min(lo[c]);
            b[c + 3] = b[c + 3].max(hi[c]);
        }
    }
}

/// A dense block of samples gathered from the volume (stored bricks, the ground elsewhere): lattice points
/// (i0 + x·st, j0 + y·st, k0 + z·st), index `(z·ny + y)·nx + x`.
pub struct Dense {
    pub i0: i32,
    pub j0: i32,
    pub k0: i32,
    pub st: i32,
    pub nx: usize,
    pub ny: usize,
    pub nz: usize,
    pub v: Vec<i16>,
}

impl Dense {
    #[inline(always)]
    pub fn idx(&self, x: usize, y: usize, z: usize) -> usize {
        (z * self.ny + y) * self.nx + x
    }
    #[inline(always)]
    pub fn at(&self, x: usize, y: usize, z: usize) -> i16 {
        self.v[(z * self.ny + y) * self.nx + x]
    }
    /// The sample at lattice (i, j, k) (must be on the stride and inside).
    #[inline(always)]
    pub fn lat(&self, i: i32, j: i32, k: i32) -> i16 {
        let x = ((i - self.i0) / self.st) as usize;
        let y = ((j - self.j0) / self.st) as usize;
        let z = ((k - self.k0) / self.st) as usize;
        self.at(x, y, z)
    }
    /// Trilinear value (stored units, as f64) at a point in lattice units (stride 1 blocks; clamped to the block).
    pub fn trilinear(&self, p: V3) -> f64 {
        let fx = (p[0] - self.i0 as f64).clamp(0.0, (self.nx - 1) as f64);
        let fy = (p[1] - self.j0 as f64).clamp(0.0, (self.ny - 1) as f64);
        let fz = (p[2] - self.k0 as f64).clamp(0.0, (self.nz - 1) as f64);
        let x0 = (fx.floor() as usize).min(self.nx.saturating_sub(2));
        let y0 = (fy.floor() as usize).min(self.ny.saturating_sub(2));
        let z0 = (fz.floor() as usize).min(self.nz.saturating_sub(2));
        let (tx, ty, tz) = (fx - x0 as f64, fy - y0 as f64, fz - z0 as f64);
        let (x1, y1, z1) = ((x0 + 1).min(self.nx - 1), (y0 + 1).min(self.ny - 1), (z0 + 1).min(self.nz - 1));
        let c = |x: usize, y: usize, z: usize| self.at(x, y, z) as f64;
        let a0 = c(x0, y0, z0) * (1.0 - tx) + c(x1, y0, z0) * tx;
        let a1 = c(x0, y1, z0) * (1.0 - tx) + c(x1, y1, z0) * tx;
        let a2 = c(x0, y0, z1) * (1.0 - tx) + c(x1, y0, z1) * tx;
        let a3 = c(x0, y1, z1) * (1.0 - tx) + c(x1, y1, z1) * tx;
        let b0 = a0 * (1.0 - ty) + a1 * ty;
        let b1 = a2 * (1.0 - ty) + a3 * ty;
        b0 * (1.0 - tz) + b1 * tz
    }
}

pub struct Volume {
    /// Voxel size (m).
    pub vs: f64,
    /// Chunk column edge in lattice samples (32 m / vs).
    pub chunk: i32,
    /// The field as it shows and is meshed: the strokes' bricks, with the roads' beds laid over them.
    pub bricks: FxMap<[i32; 3], Brick>,
    /// The roads' beds (`beds.rs`; None: none), and under them the strokes' own bricks (None = the ground): what the strokes, undo and redo work on (`own`).
    pub(crate) beds: Option<Box<crate::beds::Beds>>,
    pub(crate) under: FxMap<[i32; 3], Option<Brick>>,
    /// Brick column (bx, bz) → its stored layers by.
    pub columns: FxMap<[i32; 2], BTreeSet<i32>>,
    pub ground: Ground,
    /// The caller's fingerprint of the ground (goes into `bricks.bin`; a snapshot of another ground is refused).
    pub ground_key: u64,
    /// Bumped whenever the ground is replaced (a mesher drops the meshes it made over the old one).
    pub ground_gen: u64,
    pub opt: Vec<OptRegion>,
    pub undo: Vec<Delta>,
    pub redo: Vec<Delta>,
    pub undo_limit: usize,
    /// Deltas pushed on the undo stack so far (a stroke that changed nothing pushes none): how far back a line of a replayed log lies.
    pub pushed: u64,
    /// The LOD 10 pass's grid (`terrain.grid_lod10`): the ring of a live LOD 10 preview is that grid's cells (`preview::patch_preview`). From
    /// preview.json `mesh.grid_lod10`; 16 = the builder's default.
    pub lod10_grid: usize,
    /// The build's LOD 10 colour as a world grid (preview.json `colour10`), for the live LOD 10's colour texels (`s3d_ground_texels` op 2).
    pub colour10: Option<crate::preview::Colour10>,
    pub stroke: Option<Stroke>,
    /// The stroke ended last: whether it left a delta, and whether the hand was on a road's bed (`outcome`).
    ended: (bool, bool),
    pub(crate) dirty: FxSet<[i32; 2]>,
    pub pool: Option<Arc<rayon::ThreadPool>>,
    /// The brick box of every stored brick (bx0, by0, bz0, bx1, by1, bz1, inclusive), None = nothing stored; unset = stale (a brick changed).
    /// Computed from the bricks alone when asked (`solid.rs`), so it never depends on the history; read without a lock by the mesher's threads.
    pub(crate) bbox: std::sync::OnceLock<Option<[i32; 6]>>,
    /// The mesher's searches, kept from one meshing of the volume to the next (`keep_searches`; None: every meshing asks the field anew).
    pub(crate) memo: Option<Box<Memo>>,
}

/// The most memory the undo history of a volume holds (brick copies before and after each stroke).
pub const UNDO_BYTES: usize = 512 << 20;
/// `set_threads` caps the worker count here (`s3d_set_threads` refuses more).
pub const MAX_THREADS: usize = 256;
/// A raycast is refused past this distance (m; the 65 km world fits): its march steps at least half a voxel.
pub const MAX_RAY: f64 = 2e5;

/// The chunk edge in metres (vanilla's top-level 32 m control quads).
pub const CHUNK_M: f64 = 32.0;
/// Lattice samples beyond a chunk's walls its mesh reads (gradient normals at the largest stride).
pub const CHUNK_MARGIN: i32 = 8;

impl Volume {
    pub fn new(vs: f64, ground: Ground) -> Result<Volume, String> {
        if !(vs > 0.0 && vs.is_finite()) {
            return Err(format!("voxel size {vs}: must be > 0"));
        }
        let c = CHUNK_M / vs;
        if (c - c.round()).abs() > 1e-9 || c.round() < 8.0 || (c.round() as i32) % 4 != 0 {
            return Err(format!("voxel size {vs}: 32 m must be a whole multiple of 4 voxels (0.25, 0.5, 1, 2 m ...)"));
        }
        Ok(Volume {
            vs,
            chunk: c.round() as i32,
            bricks: FxMap::default(),
            beds: None,
            under: FxMap::default(),
            columns: FxMap::default(),
            ground,
            ground_key: 0,
            ground_gen: 0,
            opt: Vec::new(),
            undo: Vec::new(),
            redo: Vec::new(),
            undo_limit: 256,
            pushed: 0,
            lod10_grid: 16,
            colour10: None,
            stroke: None,
            ended: (false, false),
            dirty: FxSet::default(),
            pool: None,
            bbox: std::sync::OnceLock::from(None),
            memo: None,
        })
    }

    /// Keep the mesher's searches between two meshings (the live edit's: a step meshes only what it changed). The meshes stay the same, bit for bit.
    pub fn keep_searches(&mut self, on: bool) {
        self.memo = on.then(|| Box::new(Memo::new(self.vs * B as f64, self.vs)));
    }

    /// The kept searches, without the ones a change since the last meshing can alter. The preview calls it before it meshes.
    pub(crate) fn ready_searches(&self) {
        if let Some(m) = self.memo.as_ref().filter(|m| !m.holds()) {
            m.ready();
        }
    }

    /// Replace the ground by a height grid (f32 world heights, `cols` x `rows`, (x0, z0) = the minimum-x, minimum-z sample, `step` m,
    /// `north_up` = row 0 holds the largest z). Stored north up (a south-up grid is flipped: same heights), so the live preview can read
    /// it in place. `key` = the caller's fingerprint (snapshots).
    #[allow(clippy::too_many_arguments)]
    pub fn set_ground_grid(&mut self, mut data: Vec<f32>, cols: usize, rows: usize, x0: f64, z0: f64, step: f64, north_up: bool, key: u64) -> Result<(), String> {
        if cols < 2 || rows < 2 || cols.checked_mul(rows) != Some(data.len()) || !(step > 0.0 && step.is_finite()) || !x0.is_finite() || !z0.is_finite() {
            return Err("ground grid: needs at least 2 x 2 samples, cols x rows values and a step > 0".into());
        }
        if !north_up {
            for r in 0..rows / 2 {
                let (a, b) = data.split_at_mut((rows - 1 - r) * cols);
                a[r * cols..(r + 1) * cols].swap_with_slice(&mut b[..cols]);
            }
        }
        self.ground = Ground::Grid(crate::ground::Grid { data, cols, rows, x0, z0, step, north_up: true });
        self.ground_key = key;
        self.new_ground(None);
        Ok(())
    }

    /// Overwrite part of the grid ground in place (live terrain edits on top of the build's ground: road grading, the ground brush).
    /// `data` = `cols` x `rows` f32 world heights, row 0 at the minimum z: sample (c, r) at (x0 + c·step, z0 + r·step), on the ground's
    /// own lattice (`step` must be the ground's; (x0, z0) one of its samples). Samples outside the grid are skipped. `key` = the new ground's fingerprint
    /// (0 keeps the old one). Returns the world box (x0, z0, x1, z1) of the samples whose height changed (None: none did) and whether a
    /// stored brick of the strokes reads one of them (its distances were made over the old ground: the caller replays the log, as the bake does over
    /// its ground). Their chunk columns are marked dirty.
    #[allow(clippy::too_many_arguments)]
    pub fn set_ground_region(&mut self, data: &[f32], cols: usize, rows: usize, x0: f64, z0: f64, step: f64, key: u64) -> Result<(Option<[f64; 4]>, bool), String> {
        let g = match &mut self.ground {
            Ground::Grid(g) => g,
            _ => return Err("ground region: the ground is not a grid (s3d_ground_grid / s3d_preview_load first)".into()),
        };
        if cols == 0 || rows == 0 || cols.checked_mul(rows) != Some(data.len()) || !x0.is_finite() || !z0.is_finite() || data.iter().any(|h| !h.is_finite()) {
            return Err("ground region: needs cols x rows finite values".into());
        }
        if (step - g.step).abs() > 1e-9 {
            return Err(format!("ground region: step {step} m, the ground's is {} m", g.step));
        }
        let (fc, fr) = ((x0 - g.x0) / g.step, (z0 - g.z0) / g.step);
        if (fc - fc.round()).abs() > 1e-6 || (fr - fr.round()).abs() > 1e-6 {
            return Err(format!("ground region: ({x0}, {z0}) is not a sample of the ground's {} m lattice from ({}, {})", g.step, g.x0, g.z0));
        }
        let (c0, r0) = (fc.round() as i64, fr.round() as i64);
        let mut lo = [i64::MAX; 2];
        let mut hi = [i64::MIN; 2];
        for r in 0..rows as i64 {
            let gr = r0 + r;
            if gr < 0 || gr >= g.rows as i64 {
                continue;
            }
            let row = if g.north_up { g.rows as i64 - 1 - gr } else { gr } as usize;
            for c in 0..cols as i64 {
                let gc = c0 + c;
                if gc < 0 || gc >= g.cols as i64 {
                    continue;
                }
                let v = data[r as usize * cols + c as usize];
                let s = &mut g.data[row * g.cols + gc as usize];
                if *s != v {
                    *s = v;
                    lo = [lo[0].min(gc), lo[1].min(gr)];
                    hi = [hi[0].max(gc), hi[1].max(gr)];
                }
            }
        }
        if key != 0 {
            self.ground_key = key;
        }
        if lo[0] > hi[0] {
            return Ok((None, false));
        }
        let (step, gx0, gz0) = (g.step, g.x0, g.z0);
        let b = [gx0 + lo[0] as f64 * step, gz0 + lo[1] as f64 * step, gx0 + hi[0] as f64 * step, gz0 + hi[1] as f64 * step];
        // a column's ground reads the bilinear grid (one step) and the slope one voxel either side
        let m = step + self.vs;
        let (vs, bm) = (self.vs, B as f64 * self.vs);
        let reads = |k: [i32; 2]| {
            let (x, z) = (k[0] as f64 * bm, k[1] as f64 * bm);
            x - m <= b[2] && x + bm - vs + m >= b[0] && z - m <= b[3] && z + bm - vs + m >= b[1]
        };
        let stale = self.columns.iter().any(|(k, l)| reads(*k) && l.iter().any(|&y| self.own(&[k[0], y, k[1]]).is_some()));
        self.new_ground(Some(&reads));
        self.dirty_box([b[0] - m, 0.0, b[1] - m], [b[2] + m, 0.0, b[3] + m]);
        Ok((Some(b), stale))
    }

    /// The ground is another one, in the brick columns that `reads` says (None: everywhere).
    pub(crate) fn new_ground(&mut self, reads: Option<&dyn Fn([i32; 2]) -> bool>) {
        self.ground_gen += 1;
        if let Some(m) = &self.memo {
            m.forget();
        }
        // (the strokes' bricks over it are the caller's to replay; the beds lie on whatever is there)
        let keys: Vec<_> = self.beds.iter().flat_map(|b| b.keys()).filter(|k| reads.is_none_or(|f| f([k[0], k[2]]))).collect();
        self.lay(keys);
    }

    /// Worker threads for meshing (0 = rayon's global pool), at most `MAX_THREADS`; a pool the OS refuses falls back to the global one.
    pub fn set_threads(&mut self, n: usize) {
        let n = n.min(MAX_THREADS);
        self.pool = if n == 0 { None } else { rayon::ThreadPoolBuilder::new().num_threads(n).build().ok().map(Arc::new) };
    }

    pub(crate) fn run<R: Send>(&self, f: impl FnOnce() -> R + Send) -> R {
        match &self.pool {
            Some(p) => p.install(f),
            None => f(),
        }
    }

    /// Bytes held by bricks.
    pub fn bytes(&self) -> usize {
        self.bricks.values().map(|b| b.bytes() + 16).sum()
    }

    /// Chunk columns whose mesh depends on brick `key` (positions on its samples, normals one stride further).
    fn chunks_of_brick(&self, key: [i32; 3]) -> impl Iterator<Item = [i32; 2]> {
        let c = self.chunk;
        let rng = |b: i32| {
            let lo = b * B - CHUNK_MARGIN;
            let hi = b * B + B - 1 + CHUNK_MARGIN;
            fdiv(lo - c, c)..=fdiv(hi, c)
        };
        let (rx, rz) = (rng(key[0]), rng(key[2]));
        let cx: Vec<i32> = rx.filter(|&x| x * c - CHUNK_MARGIN <= key[0] * B + B - 1 && x * c + c + CHUNK_MARGIN >= key[0] * B).collect();
        let cz: Vec<i32> = rz.filter(|&z| z * c - CHUNK_MARGIN <= key[2] * B + B - 1 && z * c + c + CHUNK_MARGIN >= key[2] * B).collect();
        cx.into_iter().flat_map(move |x| cz.clone().into_iter().map(move |z| [x, z]))
    }

    /// Brick `key` as the strokes made it, without the roads' beds (None = not stored, the ground).
    #[inline]
    pub(crate) fn own(&self, key: &[i32; 3]) -> Option<&Brick> {
        match self.under.get(key) {
            Some(b) => b.as_ref(),
            None => self.bricks.get(key),
        }
    }

    /// The running stroke's bricks: store (Some) or drop (None) them. Records its before-state, keeps the column index and the dirty set.
    pub(crate) fn put(&mut self, made: Vec<Change>) {
        if let Some(s) = &mut self.stroke {
            for (key, _) in &made {
                if !s.before.contains_key(key) {
                    let shown = self.bricks.get(key).cloned();
                    if let Some(own) = self.under.get(key) {
                        s.before.insert(*key, own.clone());
                        s.seen.insert(*key, shown);
                    } else {
                        s.before.insert(*key, shown);
                    }
                }
                s.touched(*key, *key);
            }
        }
        self.put_raw(made);
    }

    /// `put` without a stroke's record: the strokes' own bricks, and over them the beds that reach them.
    pub(crate) fn put_raw(&mut self, made: Vec<Change>) {
        let Some(beds) = &self.beds else {
            for (key, own) in made {
                self.under.remove(&key); // (left by beds that went)
                self.show(key, own);
            }
            return;
        };
        let laid: Vec<Option<Brick>> = self.run(|| made.par_iter().with_min_len(4).map(|(k, own)| beds.over(self, *k, own.as_ref())).collect());
        for ((key, own), laid) in made.into_iter().zip(laid) {
            let shown = match laid {
                Some(l) => {
                    self.under.insert(key, own);
                    Some(l)
                }
                None => {
                    self.under.remove(&key);
                    own
                }
            };
            self.show(key, shown);
        }
    }

    /// The field shows `brick` from now on.
    fn show(&mut self, key: [i32; 3], brick: Option<Brick>) {
        self.bbox = std::sync::OnceLock::new();
        let col = [key[0], key[2]];
        if self.memo.is_some() && self.bricks.get(&key) != brick.as_ref() {
            let layers = self.columns.get(&col).map_or(0, |c| c.len());
            let column = if brick.is_some() { layers == 0 } else { layers == 1 };
            self.memo.as_ref().expect("a memo").touch(key, column);
        }
        match brick {
            Some(b) => {
                self.bricks.insert(key, b);
                self.columns.entry(col).or_default().insert(key[1]);
            }
            None => {
                if self.bricks.remove(&key).is_some() {
                    if let Some(s) = self.columns.get_mut(&col) {
                        s.remove(&key[1]);
                        if s.is_empty() {
                            self.columns.remove(&col);
                        }
                    }
                }
            }
        }
        let ch: Vec<[i32; 2]> = self.chunks_of_brick(key).collect();
        self.dirty.extend(ch);
    }

    /// Mark the chunk columns within a world-space box dirty (optimize regions).
    pub fn dirty_box(&mut self, lo: V3, hi: V3) {
        let cm = CHUNK_M;
        for cx in (lo[0] / cm).floor() as i32..=(hi[0] / cm).floor() as i32 {
            for cz in (lo[2] / cm).floor() as i32..=(hi[2] / cm).floor() as i32 {
                self.dirty.insert([cx, cz]);
            }
        }
    }

    /// The dirty chunk columns, sorted, and clears the set.
    pub fn take_dirty(&mut self) -> Vec<[i32; 2]> {
        let mut v: Vec<[i32; 2]> = self.dirty.drain().collect();
        v.sort();
        v
    }

    pub fn peek_dirty(&self) -> Vec<[i32; 2]> {
        let mut v: Vec<[i32; 2]> = self.dirty.iter().copied().collect();
        v.sort();
        v
    }

    /// Chunk columns whose surface positions differ from the ground's (a stored brick touches their samples), sorted.
    pub fn sculpted_chunks(&self) -> Vec<[i32; 2]> {
        let c = self.chunk;
        let mut out: FxSet<[i32; 2]> = FxSet::default();
        for col in self.columns.keys() {
            let (lo_x, hi_x) = (col[0] * B, col[0] * B + B - 1);
            let (lo_z, hi_z) = (col[1] * B, col[1] * B + B - 1);
            for cx in fdiv(lo_x - c, c)..=fdiv(hi_x, c) {
                if cx * c > hi_x || cx * c + c < lo_x {
                    continue;
                }
                for cz in fdiv(lo_z - c, c)..=fdiv(hi_z, c) {
                    if cz * c > hi_z || cz * c + c < lo_z {
                        continue;
                    }
                    out.insert([cx, cz]);
                }
            }
        }
        let mut v: Vec<[i32; 2]> = out.into_iter().collect();
        v.sort();
        v
    }

    /// The stored brick layers (min by, max by) over brick columns [bx0, bx1] x [bz0, bz1], if any.
    pub fn layers_in(&self, bx0: i32, bx1: i32, bz0: i32, bz1: i32) -> Option<(i32, i32)> {
        let mut r: Option<(i32, i32)> = None;
        for bx in bx0..=bx1 {
            for bz in bz0..=bz1 {
                if let Some(s) = self.columns.get(&[bx, bz]) {
                    let (a, b) = (*s.iter().next().unwrap(), *s.iter().next_back().unwrap());
                    r = Some(match r {
                        None => (a, b),
                        Some((x, y)) => (x.min(a), y.max(b)),
                    });
                }
            }
        }
        r
    }

    /// Gather samples over lattice [i0, i0+(nx-1)·st] x [j0 ..] x [k0 ..] (i0, j0, k0 and st as given).
    pub fn gather(&self, i0: i32, j0: i32, k0: i32, nx: usize, ny: usize, nz: usize, st: i32) -> Dense {
        let cols = Columns::strided(&self.ground, self.vs, i0, k0, nx, nz, st);
        self.gather_cols(&cols, i0, j0, k0, nx, ny, nz, st)
    }

    /// `gather` with the ground's columns already computed (`Columns::strided` for the same i0, k0, nx, nz, st).
    #[allow(clippy::too_many_arguments)]
    pub fn gather_cols(&self, cols: &Columns, i0: i32, j0: i32, k0: i32, nx: usize, ny: usize, nz: usize, st: i32) -> Dense {
        self.gather_of(cols, [i0, j0, k0], [nx, ny, nz], st, |k| self.bricks.get(k))
    }

    /// `gather` of the strokes' own field, without the roads' beds.
    pub(crate) fn gather_own(&self, i0: i32, j0: i32, k0: i32, nx: usize, ny: usize, nz: usize) -> Dense {
        let cols = Columns::strided(&self.ground, self.vs, i0, k0, nx, nz, 1);
        self.gather_of(&cols, [i0, j0, k0], [nx, ny, nz], 1, |k| self.own(k))
    }

    /// `gather_cols` over any bricks: `brick` = the one stored under a key of the column index, None = the ground.
    pub(crate) fn gather_of<'a>(&self, cols: &Columns, [i0, j0, k0]: [i32; 3], [nx, ny, nz]: [usize; 3], st: i32, brick: impl Fn(&[i32; 3]) -> Option<&'a Brick>) -> Dense {
        let vs = self.vs;
        let mut v = vec![0i16; nx * ny * nz];
        // the ground, column by column
        for z in 0..nz {
            for x in 0..nx {
                let (h, inv) = (cols.h[z * nx + x], cols.inv[z * nx + x]);
                for y in 0..ny {
                    let j = j0 + y as i32 * st;
                    v[(z * ny + y) * nx + x] = crate::ground::quant((j as f64 * vs - h) * inv, vs);
                }
            }
        }
        // stored bricks over it
        let (i1, j1, k1) = (i0 + (nx as i32 - 1) * st, j0 + (ny as i32 - 1) * st, k0 + (nz as i32 - 1) * st);
        let (bx0, bx1, by0, by1, bz0, bz1) = (fdiv(i0, B), fdiv(i1, B), fdiv(j0, B), fdiv(j1, B), fdiv(k0, B), fdiv(k1, B));
        for bx in bx0..=bx1 {
            for bz in bz0..=bz1 {
                let Some(layers) = self.columns.get(&[bx, bz]) else { continue };
                for &by in layers.range(by0..=by1) {
                    let Some(brick) = brick(&[bx, by, bz]) else { continue };
                    // lattice samples of this brick on the stride and inside the block
                    let first = |b: i32, o: i32| {
                        let lo = (b * B).max(o);
                        lo + (o - lo).rem_euclid(st)
                    };
                    let (fi, fj, fk) = (first(bx, i0), first(by, j0), first(bz, k0));
                    let (li, lj, lk) = ((bx * B + B - 1).min(i1), (by * B + B - 1).min(j1), (bz * B + B - 1).min(k1));
                    let mut k = fk;
                    while k <= lk {
                        let z = ((k - k0) / st) as usize;
                        let mut j = fj;
                        while j <= lj {
                            let y = ((j - j0) / st) as usize;
                            let mut i = fi;
                            while i <= li {
                                let x = ((i - i0) / st) as usize;
                                let bi = ((i - bx * B) + B * (j - by * B) + B * B * (k - bz * B)) as usize;
                                v[(z * ny + y) * nx + x] = brick.get(bi);
                                i += st;
                            }
                            j += st;
                        }
                        k += st;
                    }
                }
            }
        }
        Dense { i0, j0, k0, st, nx, ny, nz, v }
    }

    /// One sample of the strokes' own field (slow path: a brick lookup or five ground heights).
    pub(crate) fn sample_own(&self, i: i32, j: i32, k: i32) -> i16 {
        if let Some(b) = self.own(&[fdiv(i, B), fdiv(j, B), fdiv(k, B)]) {
            let bi = (i.rem_euclid(B) + B * j.rem_euclid(B) + B * B * k.rem_euclid(B)) as usize;
            return b.get(bi);
        }
        let cols = Columns::strided(&self.ground, self.vs, i, k, 1, 1, 1);
        cols.q(i, j, k, self.vs)
    }

    /// The field (m) at a world point, trilinear over the lattice.
    pub fn field(&self, p: V3) -> f64 {
        self.field_of(p, |k| self.bricks.get(k))
    }

    /// The strokes' own field as it was before the one being drawn.
    pub fn field_before(&self, p: V3) -> f64 {
        self.field_of(p, |k| self.brick_before(k))
    }

    /// `field` as it was before the stroke being drawn, the roads' beds included.
    pub fn field_seen_before(&self, p: V3) -> f64 {
        self.field_of(p, |k| {
            let s = self.stroke.as_ref();
            match s.and_then(|s| s.seen.get(k).or_else(|| s.before.get(k))) {
                Some(b) => b.as_ref(),
                None => self.bricks.get(k),
            }
        })
    }

    /// `field` where bricks hold all eight samples around `p` (no ground is asked); else None.
    #[inline]
    pub(crate) fn field_held(&self, p: V3) -> Option<f64> {
        let l = p.map(|c| c / self.vs);
        let at = l.map(|c| c.floor() as i32);
        let (q, missing) = self.corners(at, |k| self.bricks.get(k));
        (missing == 0).then(|| self.mix(&q, l, at))
    }

    /// The eight samples from lattice point `at` on (corner x + 2 y + 4 z), and which of them no brick holds.
    #[inline(always)]
    fn corners<'a>(&'a self, [i, j, k]: [i32; 3], brick: impl Fn(&[i32; 3]) -> Option<&'a Brick>) -> ([i16; 8], u8) {
        let mut q = [0i16; 8];
        let e = [i, j, k].map(|c| c.rem_euclid(B));
        if e.iter().all(|&c| c + 1 < B) {
            // (two of three points: one brick holds them all)
            return match brick(&[fdiv(i, B), fdiv(j, B), fdiv(k, B)]) {
                Some(b) => {
                    let first = (e[0] + B * e[1] + B * B * e[2]) as usize;
                    let at = |c: usize| first + (c & 1) + B as usize * ((c >> 1) & 1) + (B * B) as usize * (c >> 2);
                    (std::array::from_fn(|c| b.get(at(c))), 0)
                }
                None => (q, 0xff),
            };
        }
        let mut missing = 0u8;
        let mut last: ([i32; 3], Option<&Brick>) = ([i32::MIN; 3], None);
        for c in 0..8usize {
            let (a, b, e) = (i + (c & 1) as i32, j + ((c >> 1) & 1) as i32, k + ((c >> 2) & 1) as i32);
            let key = [fdiv(a, B), fdiv(b, B), fdiv(e, B)];
            if key != last.0 {
                last = (key, brick(&key));
            }
            match last.1 {
                Some(br) => q[c] = br.get((a.rem_euclid(B) + B * b.rem_euclid(B) + B * B * e.rem_euclid(B)) as usize),
                None => missing |= 1 << c,
            }
        }
        (q, missing)
    }

    #[inline(always)]
    fn field_of<'a>(&'a self, p: V3, brick: impl Fn(&[i32; 3]) -> Option<&'a Brick>) -> f64 {
        // the same values and arithmetic as `gather(i, j, k, 2, 2, 2, 1).trilinear(l)`, bit for bit, without its allocations: the
        // patch mesher asks hundreds of thousands of points per patch
        let vs = self.vs;
        let l = [p[0] / vs, p[1] / vs, p[2] / vs];
        let (i, j, k) = (l[0].floor() as i32, l[1].floor() as i32, l[2].floor() as i32);
        let (mut q, missing) = self.corners([i, j, k], brick);
        if missing != 0 {
            // the ground of the columns that need it, as `Columns::new` computes it (height and the slope one voxel either side)
            let mut xz = [[0.0f64; 2]; 20];
            let mut cols = [usize::MAX; 4]; // column (dx + 2 dz) -> its first point
            let mut n = 0;
            for c in 0..8usize {
                let col = (c & 1) + 2 * ((c >> 2) & 1);
                if missing >> c & 1 == 1 && cols[col] == usize::MAX {
                    cols[col] = n;
                    let (a, e) = (i + (c & 1) as i32, k + ((c >> 2) & 1) as i32);
                    for (di, dk) in [(0, 0), (1, 0), (-1, 0), (0, 1), (0, -1)] {
                        xz[n] = [(a + di) as f64 * vs, (e + dk) as f64 * vs];
                        n += 1;
                    }
                }
            }
            let mut hh = [0.0f64; 20];
            self.ground.heights(&xz[..n], &mut hh[..n]);
            for c in 0..8usize {
                if missing >> c & 1 == 1 {
                    q[c] = self.over_ground(&hh[cols[(c & 1) + 2 * ((c >> 2) & 1)]..], j + ((c >> 1) & 1) as i32);
                }
            }
        }
        self.mix(&q, l, [i, j, k])
    }

    /// The samples `q` around lattice point `at`, trilinear at `l` (lattice units), in metres.
    #[inline(always)]
    fn mix(&self, q: &[i16; 8], l: [f64; 3], [i, j, k]: [i32; 3]) -> f64 {
        let vs = self.vs;
        let tx = (l[0] - i as f64).clamp(0.0, 1.0);
        let ty = (l[1] - j as f64).clamp(0.0, 1.0);
        let tz = (l[2] - k as f64).clamp(0.0, 1.0);
        let c = |n: usize| q[n] as f64;
        let a0 = c(0) * (1.0 - tx) + c(1) * tx;
        let a1 = c(2) * (1.0 - tx) + c(3) * tx;
        let a2 = c(4) * (1.0 - tx) + c(5) * tx;
        let a3 = c(6) * (1.0 - tx) + c(7) * tx;
        let b0 = a0 * (1.0 - ty) + a1 * ty;
        let b1 = a2 * (1.0 - ty) + a3 * ty;
        (b0 * (1.0 - tz) + b1 * tz) * (vs / crate::Q)
    }

    /// The sample at height index `jj` of a lattice column no brick holds: `e` = the ground there and one voxel off (+x, -x, +z, -z).
    #[inline(always)]
    fn over_ground(&self, e: &[f64], jj: i32) -> i16 {
        let inv2 = 1.0 / (2.0 * self.vs);
        let gx = (e[1] - e[2]) * inv2;
        let gz = (e[3] - e[4]) * inv2;
        let inv = 1.0 / (1.0 + gx * gx + gz * gz).sqrt();
        crate::ground::quant((jj as f64 * self.vs - e[0]) * inv, self.vs)
    }

    /// The first height index from `from` to `to` at which the lattice column (i, k) is not air (its sample <= 0); `to` + 1: none.
    pub(crate) fn first_rock(&self, i: i32, k: i32, from: i32, to: i32) -> i32 {
        let first = (i.rem_euclid(B) + B * B * k.rem_euclid(B)) as usize;
        let mut ground: Option<[f64; 5]> = None;
        let mut j = from;
        while j <= to {
            let by = fdiv(j, B);
            let end = (by * B + B - 1).min(to);
            match self.bricks.get(&[fdiv(i, B), by, fdiv(k, B)]) {
                Some(Brick::Uniform(v)) if *v <= 0 => return j,
                Some(Brick::Uniform(_)) => {}
                Some(Brick::Dense(a)) => {
                    if let Some(at) = (j..=end).find(|j| a[first + (B * j.rem_euclid(B)) as usize] <= 0) {
                        return at;
                    }
                }
                None => {
                    let e = ground.get_or_insert_with(|| {
                        let mut h = [0.0; 5];
                        self.ground.heights(&[(0, 0), (1, 0), (-1, 0), (0, 1), (0, -1)].map(|(di, dk)| [(i + di) as f64 * self.vs, (k + dk) as f64 * self.vs]), &mut h);
                        h
                    });
                    // (it grows with the height)
                    if self.over_ground(e, j) <= 0 {
                        return j;
                    }
                }
            }
            j = end + 1;
        }
        to + 1
    }

    /// The field's gradient (unnormalised, m/m) at a world point, central differences one voxel apart.
    pub fn gradient(&self, p: V3) -> V3 {
        let l = [p[0] / self.vs, p[1] / self.vs, p[2] / self.vs];
        let (i, j, k) = (l[0].floor() as i32 - 1, l[1].floor() as i32 - 1, l[2].floor() as i32 - 1);
        let d = self.gather(i, j, k, 4, 4, 4, 1);
        let s = self.vs / crate::Q;
        let g = |a: usize| {
            let mut e = [0.0; 3];
            e[a] = 0.5;
            let p1 = [l[0] + e[0], l[1] + e[1], l[2] + e[2]];
            let p0 = [l[0] - e[0], l[1] - e[1], l[2] - e[2]];
            (d.trilinear(p1) - d.trilinear(p0)) * s / self.vs
        };
        [g(0), g(1), g(2)]
    }

    // ---- strokes and undo ----

    pub fn begin_stroke(&mut self, brush: Brush) {
        if self.stroke.is_some() {
            self.end_stroke();
        }
        self.stroke = Some(Stroke { brush, dabs: Vec::new(), before: FxMap::default(), opt: Vec::new(), changed: None, seen: FxMap::default(), raw: FxMap::default(), whole: None });
    }

    /// Apply one dab of the current stroke. A refused dab (bad numbers, too large: `brush::apply`) changes nothing and is not
    /// recorded, so the op log never holds one; Err says why. No stroke: nothing.
    pub fn dab(&mut self, dab: Dab) -> Result<(), String> {
        self.dabs(&[dab])
    }

    /// Close the stroke: its delta goes on the undo stack (none if it changed nothing). Returns the stroke (brush + dabs).
    pub fn end_stroke(&mut self) -> Option<(Brush, Vec<Dab>)> {
        let s = self.stroke.take()?;
        let mut keys: Vec<[i32; 3]> = s.before.keys().copied().collect();
        keys.sort();
        let mut d = Delta { bricks: Vec::with_capacity(keys.len()), opt: s.opt.clone() };
        for k in keys {
            let before = s.before[&k].clone();
            let after = self.own(&k).cloned();
            if before != after {
                d.bricks.push((k, before, after));
            }
        }
        self.ended = (!d.bricks.is_empty() || !d.opt.is_empty(), s.dabs.iter().any(|p| self.on_bed(&s.brush, p)));
        if self.ended.0 {
            self.push(d);
        }
        Some((s.brush, s.dabs))
    }

    /// Does the hand of `d` meet a road's bed and not the strokes' own surface (at its point or a radius over or under it)?
    fn on_bed(&self, b: &Brush, d: &Dab) -> bool {
        let n = d.normal();
        self.beds.is_some() && [-1.0, 0.0, 1.0].iter().any(|s| {
            let p: V3 = std::array::from_fn(|c| d.p[c] + n[c] * s * b.radius);
            (self.field(p) - self.field_of(p, |k| self.own(k))).abs() >= self.vs
        })
    }

    /// A stroke's delta onto the undo stack.
    pub(crate) fn push(&mut self, d: Delta) {
        self.undo.push(d);
        self.pushed += 1;
        // at most `undo_limit` strokes and UNDO_BYTES of brick copies (a 64 m stroke holds ~100 MB); the newest always stays
        let bytes = |d: &Delta| d.bricks.iter().map(|(_, a, b)| 32 + a.as_ref().map_or(0, Brick::bytes) + b.as_ref().map_or(0, Brick::bytes)).sum::<usize>();
        let mut total: usize = self.undo.iter().map(bytes).sum();
        while self.undo.len() > 1 && (self.undo.len() > self.undo_limit || total > UNDO_BYTES) {
            total -= bytes(&self.undo[0]);
            self.undo.remove(0);
        }
        self.redo.clear();
    }

    /// What the stroke ended last did to the surface, by `least` m or more: 0 nothing, 1 it moved it, 2 nothing that shows since a road's bed lies there.
    pub fn outcome(&self, least: f64) -> i32 {
        match self.ended {
            (true, _) if self.hidden(least) => 2,
            (true, _) if self.moved(least) => 1,
            (_, on_bed) => 2 * on_bed as i32,
        }
    }

    /// Whether the newest stroke moved the surface anywhere by `least` m or more (a wall wiped over level ground is a stroke, and nothing one could see).
    pub fn moved(&self, least: f64) -> bool {
        let near = crate::ground::quant(self.vs, self.vs) as i32; // (samples beside the surface, as it was or as it is)
        self.newest_differs(least, near, |_, b| b.cloned())
    }

    /// Whether a road's bed over the newest stroke hides all that it moved by `least` m or more.
    pub fn hidden(&self, least: f64) -> bool {
        let Some(beds) = &self.beds else { return false };
        // (beside a bed the field changes with what lies under it, its surface does not: only a sample that turned from rock to air or back counts)
        self.moved(least) && !self.newest_differs(least, -1, |k, b| beds.over(self, k, b).or_else(|| b.cloned()))
    }

    /// Whether a sample within `beside` of the surface, or one that turned from rock to air or back, differs by `least` m or more between the newest stroke's bricks
    /// before and after it, each as `seen` has it.
    fn newest_differs(&self, least: f64, beside: i32, seen: impl Fn([i32; 3], Option<&Brick>) -> Option<Brick> + Sync) -> bool {
        let Some(d) = self.undo.last() else { return false };
        let least = crate::ground::quant(least, self.vs) as i32;
        d.bricks.par_iter().any(|(k, before, after)| {
            let at = k.map(|c| c * B);
            let n = B as usize;
            let cols = Columns::strided(&self.ground, self.vs, at[0], at[2], n, n, 1);
            let [a, b] = [before, after].map(|br| {
                let br = seen(*k, br.as_ref());
                self.gather_of(&cols, at, [n; 3], 1, |_| br.as_ref())
            });
            a.v.iter().zip(&b.v).any(|(&a, &b)| {
                let (a, b) = (a as i32, b as i32);
                (a - b).abs() >= least && (a.abs().min(b.abs()) <= beside || (a > 0) != (b > 0))
            })
        })
    }

    pub fn undo(&mut self) -> bool {
        self.end_stroke();
        let Some(d) = self.undo.pop() else { return false };
        self.put_raw(d.bricks.iter().map(|(k, before, _)| (*k, before.clone())).collect());
        let n = self.opt.len().saturating_sub(d.opt.len());
        self.opt.truncate(n);
        for r in &d.opt {
            self.dirty_box([r.c[0] - r.r, 0.0, r.c[2] - r.r], [r.c[0] + r.r, 0.0, r.c[2] + r.r]);
        }
        self.redo.push(d);
        true
    }

    pub fn redo(&mut self) -> bool {
        self.end_stroke();
        let Some(d) = self.redo.pop() else { return false };
        self.put_raw(d.bricks.iter().map(|(k, _, after)| (*k, after.clone())).collect());
        for r in &d.opt {
            self.opt.push(*r);
            self.dirty_box([r.c[0] - r.r, 0.0, r.c[2] - r.r], [r.c[0] + r.r, 0.0, r.c[2] + r.r]);
        }
        self.undo.push(d);
        true
    }

    /// Drop every brick, region, the roads' beds and the undo history (the ground stays).
    pub fn clear(&mut self) {
        self.beds = None;
        self.under.clear();
        let keys: Vec<[i32; 3]> = self.bricks.keys().copied().collect();
        self.put_raw(keys.into_iter().map(|k| (k, None)).collect());
        let regions = std::mem::take(&mut self.opt);
        for r in &regions {
            self.dirty_box([r.c[0] - r.r, 0.0, r.c[2] - r.r], [r.c[0] + r.r, 0.0, r.c[2] + r.r]);
        }
        self.undo.clear();
        self.redo.clear();
        self.stroke = None;
    }
}

impl Columns {
    /// Columns at lattice (i0 + x·st, k0 + z·st); the gradient always one voxel apart, so a column's values never depend on
    /// the stride or the block it was gathered for.
    pub fn strided(g: &Ground, vs: f64, i0: i32, k0: i32, nx: usize, nz: usize, st: i32) -> Columns {
        if st == 1 {
            return Columns::new(g, vs, i0, k0, nx, nz);
        }
        let n = nx * nz;
        let mut xz = Vec::with_capacity(n * 5);
        for z in 0..nz {
            for x in 0..nx {
                let (i, k) = (i0 + x as i32 * st, k0 + z as i32 * st);
                for (di, dk) in [(0, 0), (1, 0), (-1, 0), (0, 1), (0, -1)] {
                    xz.push([(i + di) as f64 * vs, (k + dk) as f64 * vs]);
                }
            }
        }
        let mut hh = vec![0.0; n * 5];
        g.heights(&xz, &mut hh);
        let inv2 = 1.0 / (2.0 * vs);
        let mut h = Vec::with_capacity(n);
        let mut inv = Vec::with_capacity(n);
        for c in 0..n {
            let e = &hh[c * 5..c * 5 + 5];
            let gx = (e[1] - e[2]) * inv2;
            let gz = (e[3] - e[4]) * inv2;
            h.push(e[0]);
            inv.push(1.0 / (1.0 + gx * gx + gz * gz).sqrt());
        }
        Columns { i0, k0, nx, nz, h, inv }
    }
}
