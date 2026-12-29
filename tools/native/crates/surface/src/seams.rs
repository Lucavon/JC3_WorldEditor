//! Shared edges of sculpt quads (S3D-K2, review of S3D-B2's tile by length): each sculpt quad solves its own texels onto the rock, so on an edge two quads
//! share, a finer tile puts texels on the rock where the coarser side draws a straight segment between its own: a slit (zoo-sculpt3d's bore: up to
//! 2.3 m). The height field has its T-junction rule (`grid.rs` `edge_profile`); this is the one for solved texels, called by every place that solves
//! sculpt texels (the writer's `mesh_loop_given`, the vanilla fill through it, the live converter `jc3_patchmesh::convert`), so live == baked.
//!
//! The engine draws a near quad at two resolutions: from 32 m to about 60 m from the camera every odd texel slides onto the mean of its two even neighbours
//! (`cs_volumetricterraincalculatemorphtarget`), so past that a 5-texel edge is 2 segments and a 3-texel edge its chord. Two sides that agree at full
//! resolution only still gape there (2026-12-29: hair-thin slits with the sea behind them, up to 0.8 m apart, on every edge between a 5 and a 3). So:
//!
//! * An edge two quads of one patch share with different tiles: every quad's texels on it, the coarsest one's too, go onto the polyline of the coarsest
//!   tile's EVEN texels, (tile - 1) / 2 segments. That line is the same at both resolutions of every tile.
//! * An edge on a patch border (both ends within a border cell's half width, `CELL_HALF`, of the same border plane): the quad beyond is the other patch's,
//!   whose tile this patch cannot know, so every quad's texels on it go onto the edge's chord, whatever its tile. But not between two points of the
//!   ground's lattice (`LATTICE`): there both patches have 4 m quads on 3 texels (a tall one on 5), and the edge keeps its midpoint, which both solve
//!   alike: 2 segments. On the chord it left the ground by up to 0.3 m (fuzz: 42 of 2,268 patches refused by the checker).
//!
//! A texel moves along its own direction only (that is all a texel stores), to the point of its line nearest its target; its normal becomes the target's
//! (the polyline's, interpolated), its residual grows by how far it moved (an upper bound of its distance from the rock, for the writer's miss rule).
//! Same-tile edges inside a patch are left exactly as they were.

use crate::geom::V3;
use std::collections::HashMap;

/// Half a sculpt cell (m): a border cell's vertices lie within it of their border plane, every other cell's at least 2.05 m off it.
pub const CELL_HALF: f64 = 2.0;
/// The step (m) of the height field's vertices that a sculpt's outermost quads stand on.
const LATTICE: f64 = 4.0;

/// One solved sculpt quad: its patch-local corners (00, 10, 01, 11), its tile (3 / 5 / 9 / 17), and per texel of tile + gutter (`(tl + 1)^2`, row-major
/// `[t][s]`) the base, the direction and the solve's d, unit normal and residual (`jc3_core::solid::solve`).
pub struct SolvedQuad<'a> {
    pub cs: [V3; 4],
    pub tile: usize,
    pub b: &'a [V3],
    pub dv: &'a [V3],
    pub d: &'a mut [f64],
    pub n: &'a mut [V3],
    pub r: &'a mut [f64],
}

#[inline(always)]
fn lerp(a: V3, b: V3, w: f64) -> V3 {
    [a[0] + (b[0] - a[0]) * w, a[1] + (b[1] - a[1]) * w, a[2] + (b[2] - a[2]) * w]
}

/// The texel index of step `i` of `n` along the edge from corner `a` to corner `b` (corner c at s = (c & 1), t = (c >> 1)).
#[inline(always)]
fn edge_idx(tl: usize, a: usize, b: usize, i: usize) -> usize {
    let n = tl - 1;
    let (sa, ta) = ((a & 1) * n, (a >> 1) * n);
    let (sb, tb) = ((b & 1) * n, (b >> 1) * n);
    let s = (sa as i64 + (sb as i64 - sa as i64) * i as i64 / n as i64) as usize;
    let t = (ta as i64 + (tb as i64 - ta as i64) * i as i64 / n as i64) as usize;
    t * (tl + 1) + s
}

/// Conform the sculpt quads' shared edges of one patch of `size` m (see the module). Returns how many texels moved.
pub fn conform_sculpt_edges(size: f64, quads: &mut [SolvedQuad<'_>]) -> usize {
    let key = |p: &V3| [p[0].to_bits(), p[1].to_bits(), p[2].to_bits()];
    // edge (its two corner keys, sorted) -> (quad, from corner, to corner), every quad's corners walked the same way along it
    let mut edges: HashMap<([u64; 3], [u64; 3]), Vec<(usize, usize, usize)>> = HashMap::new();
    for (q, sq) in quads.iter().enumerate() {
        for (a, b) in [(0usize, 1usize), (1, 3), (3, 2), (2, 0)] {
            let (ka, kb) = (key(&sq.cs[a]), key(&sq.cs[b]));
            let e = if ka <= kb { ((ka, kb), a, b) } else { ((kb, ka), b, a) };
            edges.entry(e.0).or_default().push((q, e.1, e.2));
        }
    }
    let on_plane = |p: &V3, c: usize, at: f64| (p[c] - at).abs() <= CELL_HALF;
    let border = |a: &V3, b: &V3| [(0usize, 0.0), (0, size), (2, 0.0), (2, size)].iter().any(|&(c, at)| on_plane(a, c, at) && on_plane(b, c, at));
    // the edges in a fixed order (the map's is random): the moves do not depend on it, but keep it obvious
    let mut list: Vec<_> = edges.into_iter().collect();
    list.sort_by(|x, y| x.0.cmp(&y.0));
    let mut moved = 0usize;
    for (_, on) in list {
        let (q0, a0, b0) = on[0];
        let rim = border(&quads[q0].cs[a0], &quads[q0].cs[b0]);
        // the target polyline: (points, normals, residuals) from `from` quad's edge with `m` steps
        let target = |sq: &SolvedQuad<'_>, a: usize, b: usize, m: usize| -> (Vec<V3>, Vec<V3>, Vec<f64>) {
            let stride = (sq.tile - 1) / m;
            let mut out = (Vec::with_capacity(m + 1), Vec::with_capacity(m + 1), Vec::with_capacity(m + 1));
            for j in 0..=m {
                let i = edge_idx(sq.tile, a, b, j * stride);
                out.0.push(lerp(sq.b[i], [sq.b[i][0] + sq.dv[i][0], sq.b[i][1] + sq.dv[i][1], sq.b[i][2] + sq.dv[i][2]], sq.d[i]));
                out.1.push(sq.n[i]);
                out.2.push(sq.r[i]);
            }
            out
        };
        // the polyline every quad on the edge follows: the coarsest tile's even texels, on a border the chord or 2 segments; one tile on both sides: nothing to do
        let &(qc, ac, bc) = on.iter().min_by_key(|&&(q, _, _)| quads[q].tile).expect("an edge has a quad");
        if !rim && on.iter().all(|&(q, _, _)| quads[q].tile == quads[qc].tile) {
            continue;
        }
        let on_lattice = |p: &V3| [p[0], p[2]].iter().all(|v| (v / LATTICE - (v / LATTICE).round()).abs() < 1e-6);
        let steps = if on_lattice(&quads[q0].cs[a0]) && on_lattice(&quads[q0].cs[b0]) { 2 } else { 1 }; // (on a border)
        let shared = target(&quads[qc], ac, bc, (quads[qc].tile - 1) / 2);
        let jobs: Vec<(usize, usize, usize, (Vec<V3>, Vec<V3>, Vec<f64>))> =
            on.iter().map(|&(q, a, b)| (q, a, b, if rim { target(&quads[q], a, b, steps) } else { shared.clone() })).collect();
        for (q, a, b, (tp, tn, tr)) in jobs {
            let sq = &mut quads[q];
            let n = sq.tile - 1;
            let m = tp.len() - 1;
            for i in 1..n {
                if (i * m) % n == 0 {
                    continue; // a node of the polyline: a texel every side has
                }
                let u = (i * m) as f64 / n as f64;
                let (j, w) = (u.floor() as usize, u - u.floor());
                let t = lerp(tp[j], tp[j + 1], w);
                let k = edge_idx(sq.tile, a, b, i);
                let (bk, dk) = (sq.b[k], sq.dv[k]);
                let dd = dk[0] * dk[0] + dk[1] * dk[1] + dk[2] * dk[2];
                if dd <= 1e-12 {
                    continue;
                }
                let old = [bk[0] + dk[0] * sq.d[k], bk[1] + dk[1] * sq.d[k], bk[2] + dk[2] * sq.d[k]];
                // the point of its line nearest the polyline's segment it lies on (where the direction runs along the edge, nearer than the
                // segment's point at the same parameter `t`); a line parallel to the segment takes `t`
                let (c0, c1) = (tp[j], tp[j + 1]);
                let e = [c1[0] - c0[0], c1[1] - c0[1], c1[2] - c0[2]];
                let f = [bk[0] - c0[0], bk[1] - c0[1], bk[2] - c0[2]];
                let dot = |a: V3, b: V3| a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
                let (a_, b_, c_, d_, e_) = (dd, dot(dk, e), dot(e, e), dot(dk, f), dot(e, f));
                let den = a_ * c_ - b_ * b_;
                let d = if den > 1e-9 * a_ * c_.max(1e-12) {
                    let wv = ((a_ * e_ - b_ * d_) / den).clamp(0.0, 1.0);
                    let q = [c0[0] + e[0] * wv, c0[1] + e[1] * wv, c0[2] + e[2] * wv];
                    ((q[0] - bk[0]) * dk[0] + (q[1] - bk[1]) * dk[1] + (q[2] - bk[2]) * dk[2]) / dd
                } else {
                    ((t[0] - bk[0]) * dk[0] + (t[1] - bk[1]) * dk[1] + (t[2] - bk[2]) * dk[2]) / dd
                };
                let p = [bk[0] + dk[0] * d, bk[1] + dk[1] * d, bk[2] + dk[2] * d];
                let nn = lerp(tn[j], tn[j + 1], w);
                let l = (nn[0] * nn[0] + nn[1] * nn[1] + nn[2] * nn[2]).sqrt();
                sq.d[k] = d;
                if l > 1e-9 {
                    sq.n[k] = [nn[0] / l, nn[1] / l, nn[2] / l];
                }
                let shift = ((p[0] - old[0]).powi(2) + (p[1] - old[1]).powi(2) + (p[2] - old[2]).powi(2)).sqrt();
                sq.r[k] = (sq.r[k] + shift).max(tr[j].max(tr[j + 1]));
                moved += 1;
            }
        }
    }
    moved
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::tile::{base_dirs, Tile};

    type Q = ([V3; 4], usize, Vec<V3>, Vec<V3>, (Vec<f64>, Vec<V3>, Vec<f64>));

    /// The quad (ox + x0 .. ox + x1) x (oz .. oz + 8) on the plane y = 0, tile `tl`, solved onto a rock bulging 1 m over it along the edge x = ox
    /// (y = sin(pi (z - oz) / 8), fading off over 16 m in x): the d of a texel whose direction is up.
    fn quad(ox: f64, oz: f64, x0: f64, x1: f64, tl: usize) -> Q {
        let cs = [[ox + x0, 0.0, oz], [ox + x1, 0.0, oz], [ox + x0, 0.0, oz + 8.0], [ox + x1, 0.0, oz + 8.0]];
        let (mut b, mut d) = (Vec::new(), Vec::new());
        base_dirs(&Tile::new(tl), &cs, &[[0.0, 1.0, 0.0]; 4], &mut b, &mut d);
        let ds: Vec<f64> = b.iter().map(|p| (std::f64::consts::PI * (p[2] - oz) / 8.0).sin().max(0.0) * (1.0 - ((p[0] - ox) / 16.0).abs()).max(0.0)).collect();
        let n = vec![[0.0, 1.0, 0.0]; b.len()];
        let r = vec![0.0; b.len()];
        (cs, tl, b, d, (ds, n, r))
    }

    /// The displaced texels of a quad's edge from corner a to b.
    fn edge(q: &Q, a: usize, b: usize) -> Vec<V3> {
        (0..q.1).map(|i| edge_idx(q.1, a, b, i)).map(|k| [q.2[k][0], q.2[k][1] + q.4 .0[k], q.2[k][2]]).collect()
    }

    fn conform(qs: &mut [Q]) -> usize {
        let mut sq: Vec<SolvedQuad<'_>> = qs.iter_mut().map(|(cs, tl, b, dv, (d, n, r))| SolvedQuad { cs: *cs, tile: *tl, b, dv, d, n, r }).collect();
        conform_sculpt_edges(512.0, &mut sq)
    }

    /// How far apart two sides of the edge (z 100 .. 108) are drawn: `step` 1 = every texel, 2 = the even ones only (the near pass past ~60 m).
    fn gap(a: &[V3], b: &[V3], step: (usize, usize)) -> f64 {
        let at = |l: &[V3], step: usize, u: f64| {
            let l: Vec<&V3> = l.iter().step_by(step).collect();
            let x = u * (l.len() - 1) as f64;
            let j = (x.floor() as usize).min(l.len() - 2);
            l[j][1] + (l[j + 1][1] - l[j][1]) * (x - j as f64)
        };
        (0..=64).map(|i| f64::from(i) / 64.0).map(|u| (at(a, step.0, u) - at(b, step.1, u)).abs()).fold(0.0, f64::max)
    }

    /// Two quads inside a patch share the edge x = 100 (z 100..108), tiles of two sizes: both sides are drawn on one line at full and at half resolution
    /// (before: the 3-texel side went to its chord past ~60 m, the other kept its bulge: a slit). Nothing else moves (no other edge is shared).
    #[test]
    fn tiles_of_two_sizes_draw_their_edge_alike_at_both_resolutions() {
        for (west, east, moved) in [(9, 3, 7 + 1), (5, 3, 3 + 1), (17, 9, 15 - 3 + 7 - 3)] {
            let mut qs = vec![quad(100.0, 100.0, -8.0, 0.0, west), quad(100.0, 100.0, 0.0, 8.0, east)];
            assert!(gap(&edge(&qs[0], 1, 3), &edge(&qs[1], 0, 2), (2, 2)) > 0.01, "{west} | {east}: the case has no slit to close");
            assert_eq!(conform(&mut qs), moved, "{west} | {east}: the edge's texels between the shared nodes");
            for step in [(1, 1), (1, 2), (2, 1), (2, 2)] {
                assert!(gap(&edge(&qs[0], 1, 3), &edge(&qs[1], 0, 2), step) < 1e-9, "{west} | {east}: the sides part at {step:?}");
            }
        }
    }

    /// The same edge on a patch border (x = 0, z 100..108), one quad per patch: each goes onto the edge's chord, so both patches draw the same rim whatever
    /// tile each picked, at both resolutions. A same-tile edge inside a patch stays untouched.
    #[test]
    fn a_border_edge_is_drawn_alike_by_both_patches() {
        for (z, tw, te) in [(101.0, 9, 17), (101.0, 3, 5), (101.0, 3, 3), (100.0, 9, 17), (100.0, 3, 3)] {
            let (mut west, mut east) = (vec![quad(512.0, z, -8.0, 0.0, tw)], vec![quad(0.0, z, 0.0, 8.0, te)]);
            let before = edge(&west[0], 1, 3);
            assert!(tw == te || gap(&before, &edge(&east[0], 0, 2), (1, 1)) > 0.001, "{tw} | {te}: the case has no rim gap to close");
            let moved = (conform(&mut west), conform(&mut east));
            for step in [(1, 1), (2, 2)] {
                assert!(gap(&edge(&west[0], 1, 3), &edge(&east[0], 0, 2), step) < 1e-9, "{tw} | {te}: the two patches draw different rims at {step:?}");
            }
            // between two points of the ground's lattice the rim keeps its midpoint, elsewhere it is the chord (so a 3 beside a 5 agrees at half resolution)
            let mid = edge(&west[0], 1, 3)[(tw - 1) / 2][1];
            assert_eq!(z == 100.0, mid == before[(tw - 1) / 2][1], "{tw} | {te} at z {z}: midpoint {mid}");
            assert_eq!(moved == (0, 0), z == 100.0 && tw == 3, "{moved:?}");
        }
        let mut same = vec![quad(100.0, 100.0, -8.0, 0.0, 5), quad(100.0, 100.0, 0.0, 8.0, 5)];
        let before: Vec<f64> = same.iter().flat_map(|q| q.4 .0.clone()).collect();
        assert_eq!(conform(&mut same), 0);
        assert_eq!(same.iter().flat_map(|q| q.4 .0.clone()).collect::<Vec<_>>(), before, "a same-tile edge in a patch moved");
    }
}
