//! The roads' beds over the strokes. The build planes the strip of every road that lies on sculpted ground into the rock after the layer's last stroke
//! (`tools/re/r6_track.py` `bed_strokes`, `docs/roads.md` §6h). In a live edit the next stroke comes after that, and in the next build it lies under the beds again. So a
//! volume keeps them apart: `Volume::bricks` shows the strokes' bricks with the beds laid over them, `Volume::under` holds the strokes' own where a bed changed one.
//!
//! A bed is a tunnel stroke with `TUNNEL_BED`. Its dabs change a sample by its own value alone, so a brick with the beds on it follows from the strokes' brick
//! and nothing else, and laying them again after a change costs the changed bricks that a bed reaches.

use crate::brush::{tunnel_dabs, Work};
use crate::hash::{FxMap, FxSet};
use crate::io::{log_lines, parse_stroke};
use crate::volume::{Brick, Dense, Volume};
use crate::whole::unpacked;
use crate::B;
use jc3_core::KernelError;

pub(crate) struct Beds {
    dabs: Vec<Work>,
    /// Per brick the dabs that reach it, in order.
    at: FxMap<[i32; 3], Vec<u32>>,
}

impl Beds {
    /// The beds of an op log; None: it has no stroke.
    fn read(vs: f64, text: &str) -> Result<Option<Beds>, KernelError> {
        let refused = |i: usize, m: String| KernelError::Refused(format!("beds, line {}: {m}", i + 1));
        let mut b = Beds { dabs: Vec::new(), at: FxMap::default() };
        for (i, line) in log_lines(text) {
            let (at, brush, dabs) = parse_stroke(line)?;
            if at != 0.0 && at != vs {
                return Err(refused(i, format!("drawn at voxel size {at}, this volume has {vs}")));
            }
            for w in tunnel_dabs(vs, &brush, &dabs).map_err(|m| refused(i, m))? {
                for k in w.keys().map_err(|m| refused(i, m))?.0 {
                    b.at.entry(k).or_default().push(b.dabs.len() as u32);
                }
                b.dabs.push(w);
            }
        }
        Ok((!b.dabs.is_empty()).then_some(b))
    }

    /// The bricks a bed reaches.
    pub fn keys(&self) -> impl Iterator<Item = [i32; 3]> + '_ {
        self.at.keys().copied()
    }

    /// Brick `k` with the beds over `own`, the strokes' (None = the ground); None: they change nothing in it.
    pub fn over(&self, vol: &Volume, k: [i32; 3], own: Option<&Brick>) -> Option<Brick> {
        let dabs = self.at.get(&k)?;
        let n = B as usize;
        let mut d = Dense { i0: k[0] * B, j0: k[1] * B, k0: k[2] * B, st: 1, nx: n, ny: n, nz: n, v: unpacked(vol, k, own).to_vec() };
        let mut changed = false;
        for &w in dabs {
            if let Some(v) = self.dabs[w as usize].brick(k, &d) {
                d.v = v;
                changed = true;
            }
        }
        changed.then(|| Brick::from_values(&d.v))
    }
}

impl Volume {
    /// The beds of the op log `text` ("": none) lie over the strokes from now on, in place of the last ones. On an error the last ones stay.
    pub fn set_beds(&mut self, text: &str) -> Result<(), KernelError> {
        let new = Beds::read(self.vs, text)?;
        self.end_stroke();
        let keys: FxSet<[i32; 3]> = self.beds.iter().map(|b| &**b).chain(&new).flat_map(Beds::keys).collect();
        self.beds = new.map(Box::new);
        self.lay(keys.into_iter().collect());
        Ok(())
    }

    /// Lay the beds on the bricks `keys` again (another ground, other beds); a brick they leave as it shows is not touched.
    pub(crate) fn lay(&mut self, keys: Vec<[i32; 3]>) {
        use rayon::prelude::*;
        let changed = |k: &[i32; 3]| {
            let own = self.own(k);
            let laid = self.beds.as_ref().and_then(|b| b.over(self, *k, own));
            (laid.as_ref().or(own) != self.bricks.get(k) || laid.is_some() != self.under.contains_key(k)).then(|| (*k, own.cloned()))
        };
        let changed = self.run(|| keys.par_iter().with_min_len(4).filter_map(changed).collect());
        self.put_raw(changed);
    }
}
