//! `_texels` (terrain_mesh_adaptive.py): the texel grid of a quad's tile and its gutter, and the two barycentric formulas split by `s <= t`.

use crate::geom::V3;

/// The tile `tl` texels a side (3, 5, 9, 17) and one gutter texel: `pl = tl + 1` texels a side. Row-major `[t][s]`: `s_` varies along a row.
pub struct Tile {
    pub tl: usize,
    pub pl: usize,
    /// `np.arange(tl + 1) / (tl - 1)`: the gutter runs past 1.
    pub toff: Vec<f64>,
    /// `s_ <= t_`: the lower triangle (00, 01, 11), the diagonal included.
    pub lower: Vec<bool>,
}

impl Tile {
    pub fn new(tl: usize) -> Tile {
        let pl = tl + 1;
        let toff: Vec<f64> = (0..pl).map(|i| i as f64 / (tl - 1) as f64).collect();
        let mut lower = Vec::with_capacity(pl * pl);
        for j in 0..pl {
            for i in 0..pl {
                lower.push(toff[i] <= toff[j]);
            }
        }
        Tile { tl, pl, toff, lower }
    }

    #[inline(always)]
    pub fn s(&self, idx: usize) -> f64 {
        self.toff[idx % self.pl]
    }

    #[inline(always)]
    pub fn t(&self, idx: usize) -> f64 {
        self.toff[idx / self.pl]
    }
}

/// The `bary` of `_texels` for one texel and the 4 corners `c` (00, 10, 01, 11):
/// lower: `c0 + (c3 - c2) * s + (c2 - c0) * t`; upper: `c0 + (c1 - c0) * s + (c3 - c1) * t`. Evaluated left to right, one operation each.
#[inline(always)]
pub fn bary(c: &[V3; 4], s: f64, t: f64, lower: bool) -> V3 {
    let mut o = [0.0; 3];
    for k in 0..3 {
        o[k] = if lower { c[0][k] + (c[3][k] - c[2][k]) * s + (c[2][k] - c[0][k]) * t } else { c[0][k] + (c[1][k] - c[0][k]) * s + (c[3][k] - c[1][k]) * t };
    }
    o
}

/// B and D of a quad's tile: base positions and interpolated directions.
pub fn base_dirs(tile: &Tile, cs: &[V3; 4], dirs: &[V3; 4], b: &mut Vec<V3>, d: &mut Vec<V3>) {
    b.clear();
    d.clear();
    for idx in 0..tile.pl * tile.pl {
        let (s, t, lower) = (tile.s(idx), tile.t(idx), tile.lower[idx]);
        b.push(bary(cs, s, t, lower));
        d.push(bary(dirs, s, t, lower));
    }
}
