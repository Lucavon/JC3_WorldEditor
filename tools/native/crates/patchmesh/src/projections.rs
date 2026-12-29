//! The engine's limit of 4 materials per texel cell on a live patch: the build's own function (`jc3_patch::textures`) with the build's own tables, which
//! `terrain_sculpt3d.py preview` writes into preview.json (`projections`). Without it a live patch showed wedges of the wrong ground where the settled one
//! did not (2026-12-29).

use jc3_core::KernelError;
use jc3_patch::textures::{limit_cell_keys_at, Consts, ProjLists};

/// The projection type of each material and the projection lists (preview.json `projections`: `types`, `lists` flattened, `lens`;
/// `tools/re/native_patch.py` `projections`).
pub struct Projections {
    pub types: Vec<i64>,
    pub lists: ProjLists,
}

impl Projections {
    /// The tables of a preview.json's text; None: it has none (written by an older version).
    pub fn of_preview(text: &str) -> Result<Option<Projections>, KernelError> {
        let bad = |m: String| KernelError::BadInput(format!("preview.json: {m}"));
        let j: serde_json::Value = serde_json::from_str(text).map_err(|e| bad(e.to_string()))?;
        let p = &j["projections"];
        if !p.is_object() {
            return Ok(None);
        }
        let ints = |k: &str| p[k].as_array().and_then(|a| a.iter().map(|v| v.as_i64()).collect::<Option<Vec<i64>>>()).ok_or_else(|| bad(format!("projections {k}")));
        let (types, lens) = (ints("types")?, ints("lens")?);
        let flat = p["lists"].as_array().and_then(|a| a.iter().map(|v| v.as_f64()).collect::<Option<Vec<f64>>>()).ok_or_else(|| bad("projections lists".into()))?;
        if types.len() != 1024 || types.iter().any(|&t| t < 0 || t as usize >= lens.len()) {
            return Err(bad("projections types".into()));
        }
        Ok(Some(Projections { types, lists: ProjLists::new(&flat, &lens)? }))
    }

    /// Trim `mat` (`hw` texels a row) as the build trims its patches; `normal`: the rgba of the normal texture at 2 * texel, per texel of `mat`. Returns
    /// how many second materials it dropped.
    pub fn trim(&self, mat: &mut [u32], hw: usize, normal: &[u32]) -> i64 {
        let c = Consts { ptype: &self.types, lists: &self.lists, weight_max: 0.0, grade_k: 0.0 }; // (the last two: not the limit's)
        limit_cell_keys_at(mat, mat.len() / hw, hw, |y, x| normal[y * hw + x].to_le_bytes(), &c)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// The live patch's limit of 4 materials per texel cell is the build's own (one function), with the normals per texel instead of the texture's.
    #[test]
    fn the_live_trim_is_the_builds() {
        let lists = || jc3_patch::textures::ProjLists::new(&[0.0, 1.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0], &[1, 2]).unwrap();
        let p = Projections { types: (0..1024).map(|m| m % 2).collect(), lists: lists() };
        let (w, h) = (7usize, 5usize);
        let word = |i: usize| 0xd | ((i * 7 % 9 + 10) as u32) << 4 | 4 << 14 | ((i * 5 % 11 + 30) as u32) << 17 | ((i % 3 + 1) as u32) << 27;
        let mut live: Vec<u32> = (0..w * h).map(word).collect();
        let mut built = live.clone();
        let normal: Vec<u32> = (0..w * h).map(|i| u32::from_le_bytes([(i * 37 % 256) as u8, (i * 91 % 256) as u8, (i * 53 % 256) as u8, 120])).collect();
        let mut tex = vec![0u8; 4 * (2 * w) * (2 * h)];
        for i in 0..w * h {
            let o = 4 * (2 * (i / w) * 2 * w + 2 * (i % w));
            tex[o..o + 4].copy_from_slice(&normal[i].to_le_bytes());
        }
        let (l, c) = (lists(), &p.types);
        let k = jc3_patch::textures::Consts { ptype: c, lists: &l, weight_max: 0.0, grade_k: 0.0 };
        assert!(jc3_patch::textures::count_cell_keys(&built, h, w, &tex, 2 * w, &k).iter().any(|&n| n > 4), "the test's words need the limit");
        let dropped = jc3_patch::textures::limit_cell_keys(&mut built, h, w, &tex, 2 * w, &k);
        assert_eq!(p.trim(&mut live, w, &normal), dropped);
        assert_eq!(live, built);
        assert!(jc3_patch::textures::count_cell_keys(&live, h, w, &tex, 2 * w, &k).iter().all(|&n| n <= 4));
    }
}
