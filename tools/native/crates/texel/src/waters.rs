//! `terrain_waters.Waters`: the water boxes `[x0, z0, x1, z1, surface Y]` and the mask 0..1 of ground below a box's surface.

use jc3_core::npmath::{clip_np, max_np};

/// `terrain_waters.EDGE`: the mask fades in over the last EDGE m below the surface.
pub const EDGE: f64 = 0.5;

#[derive(Clone, Debug, Default)]
pub struct Waters {
    pub boxes: Vec<[f64; 5]>,
}

impl Waters {
    /// `Waters.reach(box)`: the indices of the boxes whose rectangle meets the call's box, in box order.
    pub fn reach(&self, x0: f64, z0: f64, x1: f64, z1: f64, out: &mut Vec<u32>) {
        out.clear();
        for (i, b) in self.boxes.iter().enumerate() {
            if b[0] <= x1 && b[2] >= x0 && b[1] <= z1 && b[3] >= z0 {
                out.push(i as u32);
            }
        }
    }

    /// `Waters.mask` for one texel over the boxes that reach the call: 0..1, 1 more than EDGE m below a box's surface.
    #[inline]
    pub fn mask(&self, reach: &[u32], x: f64, z: f64, ground: f64) -> f64 {
        let mut out = 0.0f64;
        for &i in reach {
            let [x0, z0, x1, z1, y] = self.boxes[i as usize];
            let inside = x >= x0 && x <= x1 && z >= z0 && z <= z1;
            out = max_np(out, (if inside { 1.0 } else { 0.0 }) * clip_np((y - ground) / EDGE, 0.0, 1.0));
        }
        out
    }
}
