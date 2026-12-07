//! The old surface's material words looked up by world X / Z: the nearest `MaterialDuplex` texel's whole word (materials A / B and their
//! weights). One lookup for the bake's vanilla fill (`kern::vanilla`, the fill's materials) and the live swap's converter
//! (`jc3_patchmesh`: texels of a re-meshed patch keep the file's look instead of one material per control vertex, which drew squares).

use std::collections::HashMap;

/// Grid cell (m) of the lookup.
const G: f64 = 4.0;
/// Rings searched before giving up (24 x 4 m = 96 m).
const RINGS: i64 = 24;

pub struct NearestWords<'a> {
    xz: &'a [f64],
    word: &'a [u32],
    grid: HashMap<(i64, i64), Vec<u32>>,
}

impl<'a> NearestWords<'a> {
    /// `xz`: world x, z per texel (2 x n), `word`: its duplex word (n).
    pub fn new(xz: &'a [f64], word: &'a [u32]) -> Self {
        let n = word.len().min(xz.len() / 2);
        let mut grid: HashMap<(i64, i64), Vec<u32>> = HashMap::new();
        for i in 0..n {
            grid.entry(((xz[2 * i] / G).floor() as i64, (xz[2 * i + 1] / G).floor() as i64)).or_default().push(i as u32);
        }
        NearestWords { xz, word: &word[..n], grid }
    }

    pub fn is_empty(&self) -> bool {
        self.word.is_empty()
    }

    /// The word of the texel nearest to (x, z) in X / Z; None when none lies within the search rings.
    pub fn nearest(&self, x: f64, z: f64) -> Option<u32> {
        let (cx, cz) = ((x / G).floor() as i64, (z / G).floor() as i64);
        let mut best: Option<(f64, u32)> = None;
        for r in 0..RINGS {
            for dx in -r..=r {
                for dz in -r..=r {
                    if dx.abs() != r && dz.abs() != r {
                        continue;
                    }
                    for &i in self.grid.get(&(cx + dx, cz + dz)).map_or(&[][..], |v| &v[..]) {
                        let d = (self.xz[2 * i as usize] - x).powi(2) + (self.xz[2 * i as usize + 1] - z).powi(2);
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
        let nw = NearestWords::new(&xz, &w);
        assert_eq!(nw.nearest(1.0, 1.0), Some(1));
        assert_eq!(nw.nearest(9.0, -1.0), Some(2));
        assert_eq!(nw.nearest(-3.0, 30.0), Some(3));
        assert_eq!(nw.nearest(500.0, 500.0), None);
        assert!(NearestWords::new(&[], &[]).is_empty());
    }
}
