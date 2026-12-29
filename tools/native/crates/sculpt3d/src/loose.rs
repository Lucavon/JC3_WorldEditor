//! Specks: where a whole stroke leaves rock or air thinner than a voxel (the fin between two passes, the tip of a strand pulled out long), the lattice catches a
//! sample here and there and the mesh shows crumbs. Up to `MOST` samples that hang together and touch nothing of their kind take the side of what is round them.
//!
//! That is the last part of the stroke's one function: which samples are specks depends on the bricks as the points make them (`Stroke::raw` keeps those that differ
//! from what is stored), so it does not matter in how many steps they came. Only what the stroke itself cut loose goes: a speck that was there before stays.
//!
//! Larger pieces stay. A grab that drags a hill far into other ground can leave one: the tip of the crack between the two, closed off in the rock (26 samples, once in
//! 2600 random grabs).

use crate::hash::{FxMap, FxSet};
use crate::volume::{Brick, Volume};
use crate::whole::{own_frame, Change, Cols, Past};
use crate::{B, B3};
use rayon::prelude::*;
use std::borrow::Cow;

/// The largest speck (samples). (Of up to seven that hang together at least one has no more than two of its kind beside it: that is where the search starts.)
const MOST: usize = 7;
/// A brush below this radius (voxels) makes shapes that small on purpose.
pub(crate) const LEAST_RADIUS: f64 = 2.0;

/// The specks of a stroke by the brick in which the search met them.
#[derive(Default)]
pub(crate) struct Specks(FxMap<[i32; 3], Vec<[i32; 3]>>);

const SIDES: [[i32; 3]; 6] = [[-1, 0, 0], [1, 0, 0], [0, -1, 0], [0, 1, 0], [0, 0, -1], [0, 0, 1]];

fn beside(a: [i32; 3], b: [i32; 3]) -> [i32; 3] {
    [a[0] + b[0], a[1] + b[1], a[2] + b[2]]
}

fn place(l: [i32; 3]) -> ([i32; 3], usize) {
    let i = l.map(|c| c.rem_euclid(B));
    (l.map(|c| c.div_euclid(B)), (i[0] + B * (i[1] + B * i[2])) as usize)
}

/// Both rock and air in it?
fn mixed(q: &[i16; B3]) -> bool {
    let rock = q.iter().map(|&q| (q <= 0) as usize).sum::<usize>();
    rock != 0 && rock != B3
}

impl Specks {
    /// `made` = the bricks a step has changed, as the points make them. Gives what is to be stored (these without specks, and bricks beside them whose specks came or
    /// went), and for all of those the brick as the points make it where the two differ.
    pub fn take_out(&mut self, vol: &Volume, cols: &mut Cols, made: Vec<Change>) -> (Vec<Change>, Vec<Change>) {
        let new: FxMap<[i32; 3], usize> = made.iter().enumerate().map(|(i, m)| (m.0, i)).collect();
        // a speck and what is round it reach no farther than the next brick
        let mut keys: Vec<[i32; 3]> = made
            .par_iter()
            .with_min_len(16)
            .flat_map_iter(|(k, _)| (0..27).map(move |i| beside(*k, [i % 3 - 1, i / 3 % 3 - 1, i / 9 - 1])))
            .filter(|k| !new.contains_key(k))
            .collect();
        keys.par_sort_unstable();
        keys.dedup();
        cols.ready(vol, &keys);
        keys.extend(new.keys());
        let cols = &*cols;
        let raw = |k: [i32; 3]| -> Option<&Brick> { new.get(&k).map_or_else(|| vol.brick_raw(&k), |&i| made[i].1.as_ref()) };
        let found: Vec<([i32; 3], Vec<[i32; 3]>)> = keys
            .par_iter()
            .with_min_len(8)
            .filter(|&&k| !matches!(raw(k), Some(Brick::Uniform(_))))
            .map(|&k| (k, own_frame(&|k| search(vol, cols, k, &raw), k)))
            .filter(|f| !f.1.is_empty())
            .collect();
        // bricks that a speck left or came to
        let mut other: FxSet<[i32; 3]> = FxSet::default();
        if !self.0.is_empty() {
            for k in &keys {
                other.extend(self.0.remove(k).into_iter().flatten().map(|l| place(l).0));
            }
        }
        other.extend(found.iter().flat_map(|f| f.1.iter().map(|&l| place(l).0)));
        self.0.extend(found);
        let mut turn: FxMap<[i32; 3], Vec<usize>> = FxMap::default();
        for &l in self.0.values().flatten() {
            let (k, i) = place(l);
            turn.entry(k).or_default().push(i);
        }
        let mut old = Vec::new();
        let mut clean = |k: [i32; 3], b: Option<Brick>| {
            let Some(turn) = turn.get(&k) else { return (k, b) };
            let mut q = unpack(vol, cols, k, b.as_ref()).into_owned();
            let was = q;
            // (a sample may be named twice: from two bricks)
            turn.iter().for_each(|&i| q[i] = if was[i] == 0 { 1 } else { -was[i] });
            old.push((k, b));
            (k, Some(Brick::from_values(&q)))
        };
        let mut out: Vec<Change> = other.iter().filter(|k| !new.contains_key(*k)).map(|&k| clean(k, raw(k).cloned())).collect();
        drop(new);
        out.extend(made.into_iter().map(|(k, b)| clean(k, b)));
        (out, old)
    }
}

/// The samples of brick `k` when `b` is stored there.
fn unpack<'a>(vol: &'a Volume, cols: &'a Cols, k: [i32; 3], b: Option<&'a Brick>) -> Cow<'a, [i16; B3]> {
    match b {
        Some(Brick::Dense(a)) => Cow::Borrowed(a),
        Some(Brick::Uniform(q)) => Cow::Owned([*q; B3]),
        None => cols.samples(vol, k),
    }
}

/// The samples of the specks that have one with at most two of its kind beside it in brick `k`.
fn search<'a>(vol: &'a Volume, cols: &'a Cols, k: [i32; 3], raw: &'a (impl Fn([i32; 3]) -> Option<&'a Brick> + Sync)) -> Vec<[i32; 3]> {
    let me = unpack(vol, cols, k, raw(k));
    if !mixed(&me) {
        return Vec::new();
    }
    let at = k.map(|c| c * B);
    let mut now = Past::of(|k| unpack(vol, cols, k, raw(k)));
    // rock (1) or not in the brick and one sample round it (no matter what at the edges: nothing asks)
    let mut rock = [0u8; 1000];
    for (row, q) in me.chunks_exact(8).enumerate() {
        let o = 111 + 10 * (row % 8) + 100 * (row / 8);
        rock[o..o + 8].iter_mut().zip(q).for_each(|(r, &q)| *r = (q <= 0) as u8);
    }
    for (c, step) in [(0, [1usize, 10, 100]), (1, [10, 1, 100]), (2, [100, 1, 10])] {
        for (side, n) in [(-1, 0), (8, 9)] {
            for i in 0..64 {
                let mut l = [0; 3];
                (l[c], l[(c == 0) as usize], l[2 - (c == 2) as usize]) = (side, i % 8, i / 8);
                rock[step[0] * n + step[1] * (i as usize % 8 + 1) + step[2] * (i as usize / 8 + 1)] = (now.sample(beside(at, l)) <= 0) as u8;
            }
        }
    }
    let mut out: Vec<[i32; 3]> = Vec::new();
    let mut was = Past::of(|k| cols.samples(vol, k));
    for row in 0..64 {
        let o = 111 + 10 * (row % 8) + 100 * (row / 8);
        let mut few = [false; 8];
        for x in 0..8 {
            let i = o + x;
            let n = rock[i - 1] + rock[i + 1] + rock[i - 10] + rock[i + 10] + rock[i - 100] + rock[i + 100];
            few[x] = (if rock[i] == 1 { n } else { 6 - n }) <= 2;
        }
        if few == [false; 8] {
            continue;
        }
        for x in (0..8).filter(|&x| few[x]) {
            let l = beside(at, [x as i32, row as i32 % 8, row as i32 / 8]);
            if out.contains(&l) {
                continue;
            }
            // all that hangs together with it, given up when that is more than a speck
            let kind = now.sample(l) <= 0;
            let (mut bit, mut next) = (vec![l], 0);
            // (cut loose by the stroke: one of its samples or of those round it was on the other side before)
            let mut cut = (was.sample(l) <= 0) != kind;
            while next < bit.len() && bit.len() <= MOST {
                for s in SIDES {
                    let n = beside(bit[next], s);
                    let rock = now.sample(n) <= 0;
                    cut |= (was.sample(n) <= 0) != rock;
                    if rock == kind && !bit.contains(&n) {
                        bit.push(n);
                    }
                }
                next += 1;
            }
            if bit.len() <= MOST && cut {
                out.extend(bit);
            }
        }
    }
    out
}
