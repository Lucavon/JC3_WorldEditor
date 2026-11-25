//! `earth_vec.lower_envelope`: the Lipschitz lower envelope, 16-neighbour chamfer metric, two sweeps with in-row cumulative minima.
//!
//! Neighbour steps run in float32, the in-row accumulation in float64 on global columns (plan section 5): `col0` is what makes overlapping
//! windows agree bit for bit. Each `mn(...)` of the Python touches an element only with itself and a neighbour row, so these passes give the same bits.

use crate::npmath::min_np;

/// `mn(row[d:], p[:-d] + a, out=row[d:])` for a shift `d` of the neighbour row: positive = p[c - d], negative = p[c + |d|].
#[inline(always)]
fn relax(row: &mut [f32], p: &[f32], d: isize, a: f32) {
    let n = row.len();
    let s = d.unsigned_abs();
    if s >= n {
        return;
    }
    let (dst, src) = if d >= 0 { (&mut row[s..], &p[..n - s]) } else { (&mut row[..n - s], &p[s..]) };
    for (r, &v) in dst.iter_mut().zip(src) {
        *r = min_np(*r, v + a);
    }
}

/// One row of a sweep: `p1`, `p2` = the rows one and two steps back in the sweep's direction, where they exist.
#[inline(always)]
fn sweep_row(row: &mut [f32], p1: Option<&[f32]>, p2: Option<&[f32]>, idx: &[f64], (a1, a2, a5): (f32, f32, f32)) {
    if let Some(p) = p1 {
        relax(row, p, 0, a1);
        relax(row, p, 1, a2);
        relax(row, p, -1, a2);
        relax(row, p, 2, a5);
        relax(row, p, -2, a5);
    }
    if let Some(p) = p2 {
        relax(row, p, 1, a5);
        relax(row, p, -1, a5);
    }
    // H[c] <= H[c'] + a1 (c - c') for c' < c
    let mut m = f64::NAN;
    for (c, (r, &i)) in row.iter_mut().zip(idx).enumerate() {
        let g = *r as f64 - i;
        m = if c == 0 { g } else { min_np(m, g) };
        *r = (m + i) as f32;
    }
    // and for c' > c, on the reversed row
    for (c, (r, &i)) in row.iter_mut().zip(idx).rev().enumerate() {
        let g = *r as f64 + i;
        m = if c == 0 { g } else { min_np(m, g) };
        *r = (m - i) as f32;
    }
}

/// The body of `earth_vec.lower_envelope` on `h` (rows x cols, C order), in place. `a1`, `a2`, `a5` are the float32 steps Python computed.
#[allow(clippy::too_many_arguments)]
pub fn lower_envelope(h: &mut [f32], rows: usize, cols: usize, a1: f32, a2: f32, a5: f32, rounds: u32, col0: f64) {
    assert_eq!(h.len(), rows * cols, "lower_envelope: shape");
    if cols == 0 {
        return;
    }
    let idx: Vec<f64> = (0..cols).map(|c| (c as f64 + col0) * a1 as f64).collect();
    let steps = (a1, a2, a5);
    for _ in 0..rounds {
        for r in 0..rows {
            let (done, rest) = h.split_at_mut(r * cols);
            let row = &mut rest[..cols];
            let p1 = (r >= 1).then(|| &done[(r - 1) * cols..r * cols]);
            let p2 = (r >= 2).then(|| &done[(r - 2) * cols..(r - 1) * cols]);
            sweep_row(row, p1, p2, &idx, steps);
        }
        for r in (0..rows).rev() {
            let (head, done) = h.split_at_mut((r + 1) * cols);
            let row = &mut head[r * cols..];
            let p1 = (r + 1 < rows).then(|| &done[..cols]);
            let p2 = (r + 2 < rows).then(|| &done[cols..2 * cols]);
            sweep_row(row, p1, p2, &idx, steps);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn distance_on_a_row() {
        let big = 1e7f32;
        let mut h = vec![big; 5];
        h[2] = 0.0;
        lower_envelope(&mut h, 1, 5, 2.0, 2.0 * 2f32.sqrt(), 2.0 * 5f32.sqrt(), 1, 0.0);
        assert_eq!(h, vec![4.0, 2.0, 0.0, 2.0, 4.0]);
    }

    #[test]
    fn empty_and_narrow_blocks_do_not_panic() {
        for (rows, cols) in [(0, 0), (0, 3), (3, 0), (1, 1), (2, 1), (3, 2), (5, 1)] {
            let mut h = vec![1.0f32; rows * cols];
            lower_envelope(&mut h, rows, cols, 1.0, 1.4, 2.2, 1, 3.0);
        }
    }
}
