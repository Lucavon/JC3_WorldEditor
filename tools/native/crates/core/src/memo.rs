//! What a live edit keeps between two meshings of the same patch: the answers of the searches on a sculpted solid ([`crate::solid::nearest`] and its
//! kin, the texel solves, the column tops). One step of a stroke moves a few metres of rock in a 512 m patch, and the mesher asked every question of the
//! patch again: 0.1 .. 0.6 s a step (2026-12-28).
//!
//! Every kept answer is a pure function of its question and of the field within its reach, so it stays right until something there changes. The solid says
//! what changed ([`Memo::touch`], one brick at a time); the next meshing first drops the answers whose reach meets it ([`Memo::ready`]). A mesh made with the
//! memo is the mesh made without it, bit for bit (`patchmesh/tests/live_steps.rs`). The builder has none: it meshes each patch once.

use crate::hash::{FxMap, FxSet};
use crate::solid::V3;
use std::any::Any;
use std::hash::{Hash, Hasher};
use std::sync::atomic::{AtomicBool, AtomicU32, AtomicUsize, Ordering};
use std::sync::{Arc, Mutex, MutexGuard};

/// The world edge (m) of the cells the answers are filed under.
const CELL: f64 = 8.0;
const SHARDS: usize = 256;
/// More answers than this and the ones the last two meshings did not ask for go (a patch asks for 0.1 .. 0.5 million; some 100 bytes each).
const KEEP: usize = 1_500_000;
/// What a search reads beyond its reach (m): the normal's step (0.25) and the field's own voxel are added by [`Memo::ready`].
const NORMAL: f64 = 0.26;

/// (x0, y0, z0, x1, y1, z1).
pub type Box6 = [f64; 6];

/// A question at a point: what is asked, the point's bits and the reach's.
#[derive(Clone, Copy, PartialEq, Eq)]
pub struct Ask {
    what: u8,
    p: [u64; 3],
    reach: u64,
}

impl Hash for Ask {
    #[inline]
    fn hash<H: Hasher>(&self, h: &mut H) {
        for v in self.p {
            // (a float's low bits are often 0, and the map takes its buckets from the hash's low ones)
            h.write_u64(v ^ (v >> 29));
        }
        h.write_u64(self.reach ^ (self.reach >> 40) ^ self.what as u64);
        let f = h.finish();
        h.write_u64(f >> 32);
    }
}

/// What can be asked at a point. `Nearest`: 0 ..= 3 by its locked planes.
pub const REACHES: u8 = 4;
pub const ALONG: u8 = 8;
pub const TOP: u8 = 9;

struct Kept<V> {
    v: V,
    /// The meshing that last asked for it.
    used: u32,
}

/// The answers filed under one cell, and the box all of them read.
struct Cell<K, V> {
    e: FxMap<K, Kept<V>>,
    reach: Box6,
}

type Cells<K, V> = FxMap<[i32; 3], Cell<K, V>>;

struct Map<K, V> {
    shards: Vec<Mutex<Cells<K, V>>>,
    n: AtomicUsize,
    /// The box of the field an answer read.
    reach: fn(&K, &V) -> Box6,
}

fn lock<T>(m: &Mutex<T>) -> MutexGuard<'_, T> {
    m.lock().unwrap_or_else(|e| e.into_inner())
}

impl<K: Hash + Eq, V: Clone> Map<K, V> {
    fn new(reach: fn(&K, &V) -> Box6) -> Self {
        Map { shards: (0..SHARDS).map(|_| Mutex::default()).collect(), n: AtomicUsize::new(0), reach }
    }

    fn shard(&self, c: [i32; 3]) -> &Mutex<Cells<K, V>> {
        let h = (c[0] as u32).wrapping_mul(0x9e37_79b1) ^ (c[1] as u32).wrapping_mul(0x85eb_ca77) ^ (c[2] as u32).wrapping_mul(0xc2b2_ae3d);
        &self.shards[(h >> 24) as usize % SHARDS]
    }

    /// The kept answer to `k` (filed under `cell`), or `make`'s. (Two threads may both make it: it is the same.)
    fn get(&self, cell: [i32; 3], k: K, gen: u32, make: impl FnOnce() -> V) -> V {
        let s = self.shard(cell);
        if let Some(e) = lock(s).get_mut(&cell).and_then(|c| c.e.get_mut(&k)) {
            e.used = gen;
            return e.v.clone();
        }
        let v = make();
        let mut g = lock(s);
        let c = g.entry(cell).or_insert_with(|| Cell { e: FxMap::default(), reach: NOWHERE });
        c.reach = both(&c.reach, &(self.reach)(&k, &v));
        if c.e.insert(k, Kept { v: v.clone(), used: gen }).is_none() {
            self.n.fetch_add(1, Ordering::Relaxed);
        }
        v
    }

    /// Drop the answers `gone` says; a cell is asked first (the box all its answers read), and one it says no to is left alone.
    fn drop(&self, cell: impl Fn(&Box6) -> bool, gone: impl Fn(&Box6, u32) -> bool) {
        let mut n = 0;
        for s in &self.shards {
            lock(s).retain(|_, c| {
                if cell(&c.reach) {
                    let mut all = NOWHERE;
                    c.e.retain(|k, e| {
                        let b = (self.reach)(k, &e.v);
                        let keep = !gone(&b, e.used);
                        if keep {
                            all = both(&all, &b);
                        }
                        keep
                    });
                    c.reach = all;
                }
                n += c.e.len();
                !c.e.is_empty()
            });
        }
        self.n.store(n, Ordering::Relaxed);
    }
}

const NOWHERE: Box6 = [f64::MAX, f64::MAX, f64::MAX, f64::MIN, f64::MIN, f64::MIN];

fn both(a: &Box6, b: &Box6) -> Box6 {
    std::array::from_fn(|c| if c < 3 { a[c].min(b[c]) } else { a[c].max(b[c]) })
}

/// What changed since the last meshing.
#[derive(Default)]
struct Dirty {
    bricks: FxSet<[i32; 3]>,
    /// Brick columns that appeared or went: there the field over the whole height changed its source.
    columns: FxSet<[i32; 2]>,
    all: bool,
}

/// The kept answers. All methods take `&self`: the mesher's threads share it.
pub struct Memo {
    points: Map<Ask, Option<(f64, V3)>>,
    /// Longer answers, whatever the asker makes of them, each with the box it read ([`Memo::keep`]).
    things: Map<(u64, u64), (Box6, Arc<dyn Any + Send + Sync>)>,
    dirty: Mutex<Dirty>,
    /// Nothing changed since the last `ready`: the answers hold.
    clean: AtomicBool,
    gen: AtomicU32,
    /// The brick's edge and the voxel (m).
    brick: f64,
    voxel: f64,
}

impl Memo {
    pub fn new(brick: f64, voxel: f64) -> Memo {
        let of_ask = |k: &Ask, _: &_| {
            let p = k.p.map(f64::from_bits);
            if k.what == TOP { column(p[0], p[2]) } else { around(&[p], f64::from_bits(k.reach)) }
        };
        Memo { points: Map::new(of_ask), things: Map::new(|_, v| v.0), dirty: Mutex::default(), clean: AtomicBool::new(true), gen: AtomicU32::new(1), brick, voxel }
    }

    /// Brick `key` changed; `column`: its column was empty or is now.
    pub fn touch(&self, key: [i32; 3], column: bool) {
        let mut d = lock(&self.dirty);
        d.bricks.insert(key);
        if column {
            d.columns.insert([key[0], key[2]]);
        }
        self.clean.store(false, Ordering::Release);
    }

    /// Everything changed (another ground).
    pub fn forget(&self) {
        lock(&self.dirty).all = true;
        self.clean.store(false, Ordering::Release);
    }

    /// Whether the answers hold (else a search asks the field).
    #[inline]
    pub fn holds(&self) -> bool {
        self.clean.load(Ordering::Acquire)
    }

    /// Drop the answers a change since the last call can alter. To call before a meshing (of several patches at once: whoever comes first does it, the
    /// others wait here for it).
    pub fn ready(&self) {
        let mut d = lock(&self.dirty);
        if self.holds() {
            return;
        }
        let gen = self.gen.fetch_add(1, Ordering::Relaxed);
        if d.all {
            self.points.drop(|_| true, |_, _| true);
            self.things.drop(|_| true, |_, _| true);
        } else if !d.bricks.is_empty() {
            let hit = Hit::new(&d, self.brick, self.voxel);
            self.points.drop(|b| hit.meets(b), |b, _| hit.meets(b));
            self.things.drop(|b| hit.meets(b), |b, _| hit.meets(b));
        }
        *d = Dirty::default();
        if self.len() > KEEP {
            self.points.drop(|_| true, |_, used| gen.wrapping_sub(used) >= 2);
            self.things.drop(|_| true, |_, used| gen.wrapping_sub(used) >= 2);
        }
        self.clean.store(true, Ordering::Release);
    }

    pub fn len(&self) -> usize {
        self.points.n.load(Ordering::Relaxed) + self.things.n.load(Ordering::Relaxed)
    }

    pub fn is_empty(&self) -> bool {
        self.len() == 0
    }

    fn cell(p: V3) -> [i32; 3] {
        p.map(|c| (c / CELL).floor() as i32)
    }

    /// A search from `p` that reads the field within `reach` (m) of it.
    pub fn point(&self, what: u8, p: V3, reach: f64, make: impl FnOnce() -> Option<(f64, V3)>) -> Option<(f64, V3)> {
        let k = Ask { what, p: p.map(f64::to_bits), reach: reach.to_bits() };
        self.points.get(Self::cell(p), k, self.gen.load(Ordering::Relaxed), make)
    }

    /// The highest surface over (x, z): it reads the whole column.
    pub fn top(&self, x: f64, z: f64, y: f64, make: impl FnOnce() -> f64) -> f64 {
        let k = Ask { what: TOP, p: [x.to_bits(), y.to_bits(), z.to_bits()], reach: 0 };
        self.points.get(Self::cell([x, 0.0, z]), k, self.gen.load(Ordering::Relaxed), || Some((make(), [0.0; 3]))).expect("a top").0
    }

    /// An answer of the asker's own kind, filed at `at`: `q` = everything the question depends on but the field (what is asked first), `make` = the answer and
    /// the box of the field it read ([`around`], [`column`]).
    pub fn keep<T: Any + Send + Sync>(&self, at: V3, q: impl Iterator<Item = u64>, make: impl FnOnce() -> (T, Box6)) -> Arc<T> {
        // (two independent 64-bit hashes of the question: a quad's texels are too many to keep with each answer)
        let (mut h1, mut h2) = (0xcbf2_9ce4_8422_2325u64, 0x9e37_79b9_7f4a_7c15u64);
        for v in q {
            h1 = (h1 ^ v).wrapping_mul(0x0000_0100_0000_01b3).rotate_left(23);
            h2 = (h2.rotate_left(5) ^ v ^ (v >> 31)).wrapping_mul(0x517c_c1b7_2722_0a95);
        }
        let make = || {
            let (v, b) = make();
            (b, Arc::new(v) as Arc<dyn Any + Send + Sync>)
        };
        let k = (h1 ^ (h1 >> 32), h2 ^ (h2 >> 32));
        self.things.get(Self::cell(at), k, self.gen.load(Ordering::Relaxed), make).1.downcast().expect("a question of another kind")
    }
}

/// A number for the words `q`, the same for the same words.
pub fn key_of(q: impl Iterator<Item = u64>) -> u64 {
    q.fold(0x9e37_79b9_7f4a_7c15, |h, v| {
        let h = (h ^ v).wrapping_mul(0xff51_afd7_ed55_8ccd);
        h ^ (h >> 32)
    })
}

/// The box of the whole column at (x, z).
pub fn column(x: f64, z: f64) -> Box6 {
    [x, f64::MIN, z, x, f64::MAX, z]
}

/// The box `reach` (and the normal's step) around the points.
pub fn around(p: &[V3], reach: f64) -> Box6 {
    let r = reach + NORMAL;
    let mut b = NOWHERE;
    for p in p {
        for c in 0..3 {
            b[c] = b[c].min(p[c] - r);
            b[c + 3] = b[c + 3].max(p[c] + r);
        }
    }
    b
}

/// The changed bricks, to ask whether a box meets one.
struct Hit<'a> {
    d: &'a Dirty,
    lo: [i32; 3],
    hi: [i32; 3],
    brick: f64,
    voxel: f64,
}

impl<'a> Hit<'a> {
    fn new(d: &'a Dirty, brick: f64, voxel: f64) -> Hit<'a> {
        let (mut lo, mut hi) = ([i32::MAX; 3], [i32::MIN; 3]);
        for k in &d.bricks {
            for c in 0..3 {
                lo[c] = lo[c].min(k[c]);
                hi[c] = hi[c].max(k[c]);
            }
        }
        Hit { d, lo, hi, brick, voxel }
    }

    fn meets(&self, b: &Box6) -> bool {
        // (the field at a point reads the samples a voxel around it, and asks for brick columns a voxel around it)
        let at = |v: f64| (v / self.brick).floor().clamp(i32::MIN as f64, i32::MAX as f64) as i32;
        let a: [i32; 3] = std::array::from_fn(|c| at(b[c] - self.voxel));
        let e: [i32; 3] = std::array::from_fn(|c| at(b[c + 3] + self.voxel));
        if (a[0] > self.hi[0] || e[0] < self.lo[0]) || (a[2] > self.hi[2] || e[2] < self.lo[2]) {
            return false;
        }
        let high = a[1] > self.hi[1] || e[1] < self.lo[1];
        let (a, e): ([i32; 3], [i32; 3]) = (std::array::from_fn(|c| a[c].max(self.lo[c])), std::array::from_fn(|c| e[c].min(self.hi[c])));
        let c = &self.d.columns;
        // (whichever is less to ask: the box's columns, or the changed ones)
        let in_column = if (e[0] - a[0] + 1) as i64 * (e[2] - a[2] + 1) as i64 > c.len() as i64 {
            c.iter().any(|c| (a[0]..=e[0]).contains(&c[0]) && (a[2]..=e[2]).contains(&c[1]))
        } else {
            (a[2]..=e[2]).any(|z| (a[0]..=e[0]).any(|x| c.contains(&[x, z])))
        };
        if in_column || high {
            return in_column;
        }
        let n: i64 = (0..3).map(|c| (e[c] - a[c] + 1) as i64).product();
        if n > self.d.bricks.len() as i64 {
            return self.d.bricks.iter().any(|k| (0..3).all(|c| (a[c]..=e[c]).contains(&k[c])));
        }
        (a[2]..=e[2]).any(|z| (a[1]..=e[1]).any(|y| (a[0]..=e[0]).any(|x| self.d.bricks.contains(&[x, y, z]))))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// An answer goes when a brick within its reach changes, and only then; a column that appears takes the answers at every height.
    #[test]
    fn a_change_drops_what_it_reaches() {
        let m = Memo::new(4.0, 0.5);
        let ask = |p: V3, v: f64| m.point(0, p, 2.0, || Some((v, [0.0; 3]))).unwrap().0;
        assert_eq!(ask([2.0, 2.0, 2.0], 1.0), 1.0);
        assert_eq!(ask([30.0, 2.0, 2.0], 2.0), 2.0);
        assert_eq!(ask([2.0, 90.0, 2.0], 3.0), 3.0);
        assert_eq!(ask([2.0, 2.0, 2.0], 9.0), 1.0, "kept");
        m.touch([2, 0, 0], false); // x 8 .. 12: 2 + 2 + 0.26 + 0.5 does not reach it
        assert!(!m.holds());
        m.ready();
        assert_eq!(ask([2.0, 2.0, 2.0], 9.0), 1.0);
        m.touch([1, 0, 0], false);
        m.ready();
        assert_eq!(ask([2.0, 2.0, 2.0], 9.0), 9.0, "x 4 .. 8 is within its reach");
        assert_eq!(ask([30.0, 2.0, 2.0], 9.0), 2.0);
        assert_eq!(ask([2.0, 90.0, 2.0], 9.0), 3.0);
        m.touch([1, 0, 0], true);
        m.ready();
        assert_eq!(ask([2.0, 90.0, 2.0], 9.0), 9.0, "a new column changes the field at every height");
        m.forget();
        m.ready();
        assert_eq!(ask([30.0, 2.0, 2.0], 9.0), 9.0);
    }

    /// Questions are told apart by any bit, and a top by its ground.
    #[test]
    fn questions_are_told_apart() {
        let m = Memo::new(4.0, 0.5);
        let q = |b: &[V3], d: &[V3], v: f64| *m.keep(b[0], b.iter().chain(d).flatten().map(|v| v.to_bits()), || (v, around(b, 4.0)));
        let (b, d) = ([[1.0, 2.0, 3.0], [4.0, 5.0, 6.0]], [[0.0, 1.0, 0.0]; 2]);
        assert_eq!(q(&b, &d, 1.0), 1.0);
        assert_eq!(q(&b, &d, 2.0), 1.0);
        let mut b2 = b;
        b2[1][2] = f64::from_bits(b2[1][2].to_bits() + 1);
        assert_eq!(q(&b2, &d, 2.0), 2.0);
        assert_eq!(q(&[b[1], b[0]], &d, 3.0), 3.0);
        assert_eq!(m.top(1.0, 1.0, 5.0, || 7.0), 7.0);
        assert_eq!(m.top(1.0, 1.0, 6.0, || 8.0), 8.0);
        assert_eq!(m.top(1.0, 1.0, 5.0, || 9.0), 7.0);
    }
}
