//! The old surface's material words looked up by world X / Z: the nearest `MaterialDuplex` texel's whole word (materials A / B and their
//! weights). One lookup for the bake's vanilla fill (`kern::vanilla`, the fill's materials) and the live swap's converter
//! (`jc3_patchmesh`: texels of a re-meshed patch keep the file's look instead of one material per control vertex, which drew squares).
//!
//! The converter's texels also say how high and how steep they are ([`NearestWords::alike`]): by X / Z alone the ground under an arch took the grass of the
//! arch's top, and a new cliff the sand it was pulled out of (hard-edged patches until the bake came, 2026-12-29).

use std::collections::HashMap;

/// Grid cell (m) of the lookup.
const G: f64 = 4.0;
/// Rings searched before giving up (24 x 4 m = 96 m).
const RINGS: i64 = 24;

/// Rings searched for a steep texel's word (32 m): further off it is another cliff's.
const STEEP_RINGS: i64 = 8;
/// How a difference in height counts against one across, and what a whole unit of normal y is worth (m).
const UP: f64 = 0.5;
const TILT: f64 = 12.0;

/// The builder's rock class (`terrain_gen.classify`): steeper than ny 0.7, from 4 m above the sea on (the beach and the sea bed keep theirs).
pub fn steep(y: f64, ny: f64) -> bool {
    ny < 0.7 && y >= 1024.0 + 4.0
}

pub struct NearestWords<'a> {
    xz: &'a [f64],
    /// World y and normal y per texel, or empty: every texel is of one kind.
    yn: &'a [f64],
    word: &'a [u32],
    /// The texels by grid cell: `[not steep, steep]`.
    grid: [HashMap<(i64, i64), Vec<u32>>; 2],
}

impl<'a> NearestWords<'a> {
    /// `xz`: world x, z per texel (2 x n), `yn`: its world y and normal y (2 x n, or empty), `word`: its duplex word (n).
    pub fn new(xz: &'a [f64], yn: &'a [f64], word: &'a [u32]) -> Self {
        let n = word.len().min(xz.len() / 2);
        let mut grid = [HashMap::new(), HashMap::new()];
        for i in 0..n {
            let kind = yn.get(2 * i + 1).is_some_and(|&ny| steep(yn[2 * i], ny)) as usize;
            grid[kind].entry(((xz[2 * i] / G).floor() as i64, (xz[2 * i + 1] / G).floor() as i64)).or_insert_with(Vec::new).push(i as u32);
        }
        NearestWords { xz, yn, word: &word[..n], grid }
    }

    pub fn is_empty(&self) -> bool {
        self.word.is_empty()
    }

    /// The word of the texel nearest to (x, z) in X / Z; None when none lies within the search rings.
    pub fn nearest(&self, x: f64, z: f64) -> Option<u32> {
        self.search(0, RINGS, x, z, |_| 0.0)
    }

    /// The word of the texel most like one at (x, y, z) with normal y `ny`: near it, at its height, as steep as it. A steep one (`cliff`) takes a steep
    /// texel's word only, any other never one: None when there is none around.
    pub fn alike(&self, x: f64, y: f64, z: f64, ny: f64, cliff: bool) -> Option<u32> {
        self.search(cliff as usize, if cliff { STEEP_RINGS } else { RINGS }, x, z, |i| {
            (UP * (self.yn[2 * i] - y)).powi(2) + (TILT * (self.yn[2 * i + 1] - ny)).powi(2)
        })
    }

    /// The word of the texel of one kind with the least squared distance in X / Z plus `more`.
    fn search(&self, kind: usize, rings: i64, x: f64, z: f64, more: impl Fn(usize) -> f64) -> Option<u32> {
        let grid = &self.grid[kind];
        if grid.is_empty() {
            return None;
        }
        let (cx, cz) = ((x / G).floor() as i64, (z / G).floor() as i64);
        let mut best: Option<(f64, u32)> = None;
        for r in 0..rings {
            for dx in -r..=r {
                for dz in -r..=r {
                    if dx.abs() != r && dz.abs() != r {
                        continue;
                    }
                    for &i in grid.get(&(cx + dx, cz + dz)).map_or(&[][..], |v| &v[..]) {
                        let d = (self.xz[2 * i as usize] - x).powi(2) + (self.xz[2 * i as usize + 1] - z).powi(2) + more(i as usize);
                        if best.is_none_or(|b| d < b.0) {
                            best = Some((d, i));
                        }
                    }
                }
            }
            if let Some(b) = best {
                if b.0.sqrt() <= r as f64 * G {
                    return Some(self.word[b.1 as usize]);
                }
            }
        }
        best.map(|b| self.word[b.1 as usize])
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn nearest_word() {
        let xz = [0.0, 0.0, 10.0, 0.0, 0.0, 10.0];
        let w = [1u32, 2, 3];
        let nw = NearestWords::new(&xz, &[], &w);
        assert_eq!(nw.nearest(1.0, 1.0), Some(1));
        assert_eq!(nw.nearest(9.0, -1.0), Some(2));
        assert_eq!(nw.nearest(-3.0, 30.0), Some(3));
        assert_eq!(nw.nearest(500.0, 500.0), None);
        assert!(NearestWords::new(&[], &[], &[]).is_empty());
    }
}
