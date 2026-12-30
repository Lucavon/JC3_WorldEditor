//! The engine's limit of 4 materials per texel cell on a live patch: the build's own function (`jc3_patch::textures`) with the build's own tables, which
//! `terrain_sculpt3d.py preview` writes into preview.json (`projections`). Without it a live patch showed wedges of the wrong ground where the settled one
//! did not (2026-12-29).

use jc3_core::KernelError;
use jc3_patch::textures::{limit_cell_keys_at, lone, rock_word, Consts, ProjLists};
use jc3_texel::rock::{Texel, FORMS};

/// The projection type of each material and the projection lists (preview.json `projections`: `types`, `lists` flattened, `lens`;
/// `tools/re/native_patch.py` `projections`).
pub struct Projections {
    pub types: Vec<i64>,
    pub lists: ProjLists,
    pub rock: Option<RockLook>,
}

/// The rock on sculpted faces as the build makes it (preview.json `rock`, `terrain_gen.rock_look`).
pub struct RockLook {
    /// The materials of the rule's forms in the open (None: the palette keeps its own rock) and under a roof.
    pub open: Option<[i64; FORMS]>,
    pub bare: [i64; FORMS],
    /// Per material id: the game grows something on it, or it shows grass; the ground's own looks use it, so where it lies nothing is painted.
    pub grows: Vec<bool>,
    pub own: Vec<bool>,
    pub weight_max: f32,
    pub grade_k: f32,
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
        Ok(Some(Projections { types, lists: ProjLists::new(&flat, &lens)?, rock: RockLook::of_preview(&j["rock"]).map_err(bad)? }))
    }

    /// The rule's rock in `mats`, `share` of it over the ground's own (`under`, a word of the file).
    fn rock_word(&self, l: &RockLook, t: &Texel, mats: &[i64; FORMS], share: f64, under: Option<u32>) -> u32 {
        let (mut w, mut m) = ([0.0; FORMS + 2], [mats[0]; FORMS + 2]);
        let share = if under.is_some() { share } else { 1.0 };
        for k in 0..FORMS {
            (w[k], m[k]) = (share * t.w[k], mats[k]);
        }
        if let Some(u) = under.filter(|_| share < 1.0) {
            let (a, b) = ((u >> 14 & 7) as f64, if (u >> 17) & 1023 == 1023 { 0.0 } else { (u >> 27 & 7) as f64 });
            let all = (a + b).max(1.0);
            (w[FORMS], m[FORMS]) = ((1.0 - share) * (1.0 - b / all), (u >> 4 & 1023) as i64);
            if b > 0.0 {
                (w[FORMS + 1], m[FORMS + 1]) = ((1.0 - share) * b / all, (u >> 17 & 1023) as i64);
            }
        }
        rock_word(&w, &m, &Consts { ptype: &self.types, lists: &self.lists, weight_max: l.weight_max, grade_k: l.grade_k })
    }

    /// The word of a texel of a sculpted patch: `up` its normal y, `like(cliff)` the word of the file's texel most like it. A wall the sculpt made is the rule's rock, blended into the
    /// ground's own as in the build, unless the file's walls there are painted; under a roof rock takes the place of what grows. None: the caller's own word.
    pub fn sculpted_word(&self, roofed: bool, t: &Texel, up: f64, like: impl Fn(bool) -> Option<u32>) -> Option<u32> {
        let l = self.rock.as_ref()?;
        let is = |set: &[bool], m: u32| set.get(m as usize) == Some(&true);
        if let (Some(open), true) = (&l.open, t.share > 0.0 && up < 0.7) {
            let w = like(true);
            return match w {
                Some(w) if !is(&l.own, (w >> 4) & 1023) => Some(w),
                w => Some(self.rock_word(l, t, if roofed { &l.bare } else { open }, t.share, w)),
            };
        }
        if !roofed {
            return None;
        }
        let w = like(up < 0.7).or_else(|| like(up >= 0.7))?;
        let (a, b) = ((w >> 4) & 1023, (w >> 17) & 1023);
        Some(if is(&l.grows, a) {
            self.rock_word(l, t, &l.bare, 1.0, None)
        } else if is(&l.grows, b) {
            lone(a)
        } else {
            w
        })
    }

    /// Trim `mat` (`hw` texels a row) as the build trims its patches; `normal`: the rgba of the normal texture at 2 * texel, per texel of `mat`. Returns
    /// how many second materials it dropped.
    pub fn trim(&self, mat: &mut [u32], hw: usize, normal: &[u32]) -> i64 {
        let c = Consts { ptype: &self.types, lists: &self.lists, weight_max: 0.0, grade_k: 0.0 }; // (the last two: not the limit's)
        limit_cell_keys_at(mat, mat.len() / hw, hw, |y, x| normal[y * hw + x].to_le_bytes(), &c)
    }
}

impl RockLook {
    /// Null: a preview.json of before the rule.
    fn of_preview(p: &serde_json::Value) -> Result<Option<RockLook>, String> {
        if p.is_null() {
            return Ok(None);
        }
        let ids = |k: &str| -> Result<Vec<i64>, String> {
            let v = p[k].as_array().and_then(|a| a.iter().map(|v| v.as_i64().filter(|m| (0..1023).contains(m))).collect::<Option<Vec<i64>>>());
            v.ok_or_else(|| format!("rock {k}"))
        };
        let forms = |k: &str| ids(k)?.try_into().map_err(|_| format!("rock {k}: not {FORMS} materials"));
        let set = |k: &str| -> Result<Vec<bool>, String> {
            let mut s = vec![false; 1024];
            ids(k)?.into_iter().for_each(|m| s[m as usize] = true);
            Ok(s)
        };
        let num = |k: &str| p[k].as_f64().map(|v| v as f32).ok_or_else(|| format!("rock {k}"));
        let open = if p["open"].is_null() { None } else { Some(forms("open")?) };
        Ok(Some(RockLook { open, bare: forms("bare")?, grows: set("grows")?, own: set("own")?, weight_max: num("weight_max")?, grade_k: num("grade_k")? }))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A sculpted wall is the rule's rock, blended into the ground's own at its foot; painted walls stay; under a roof nothing grows.
    #[test]
    fn a_sculpted_texel_takes_the_builds_rock() {
        let set = |ids: &[usize]| (0..1024).map(|m| ids.contains(&m)).collect::<Vec<bool>>();
        let look = RockLook { open: Some([8, 9, 11, 12, 13, 14]), bare: [12, 9, 11, 12, 13, 14], grows: set(&[8, 74, 226]), own: set(&[8, 9, 11, 12, 13, 14, 74]), weight_max: 6.0, grade_k: 12.0 };
        let p = Projections { types: vec![0; 1024], lists: ProjLists::new(&[0.0, 1.0, 0.0], &[1]).unwrap(), rock: Some(look) };
        let main = |w: Option<u32>| w.map(|w| (w >> 4) & 1023);
        let of = |share, w| Texel { share, w, shade: [1.0; 3] };
        let (convex, rough) = ([1.0, 0.0, 0.0, 0.0, 0.0, 0.0], [0.0, 0.0, 0.0, 0.0, 0.0, 1.0]);
        let grass = |_| Some(lone(74));
        assert_eq!(p.sculpted_word(false, &of(1.0, rough), 0.1, |_| None), Some(lone(14)), "a new wall");
        assert_eq!(main(p.sculpted_word(false, &of(0.8, rough), 0.5, grass)), Some(14));
        assert_eq!(main(p.sculpted_word(false, &of(0.2, rough), 0.5, grass)), Some(74), "its foot is still the ground's");
        assert_eq!(p.sculpted_word(false, &of(1.0, rough), 0.1, |_| Some(lone(300))), Some(lone(300)), "a painted wall");
        assert_eq!(p.sculpted_word(false, &of(1.0, rough), 0.9, grass), None, "flat ground in the open is the caller's");
        assert_eq!(p.sculpted_word(true, &of(1.0, convex), 0.1, |_| None), Some(lone(12)), "no rubble with plants under a roof");
        assert_eq!(p.sculpted_word(true, &of(1.0, convex), 0.9, grass), Some(lone(12)), "nor grass");
        assert_eq!(p.sculpted_word(true, &of(1.0, convex), 0.9, |_| Some(lone(211))), Some(lone(211)), "sand stays");
    }

    /// The live patch's limit of 4 materials per texel cell is the build's own (one function), with the normals per texel instead of the texture's.
    #[test]
    fn the_live_trim_is_the_builds() {
        let lists = || jc3_patch::textures::ProjLists::new(&[0.0, 1.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0], &[1, 2]).unwrap();
        let p = Projections { types: (0..1024).map(|m| m % 2).collect(), lists: lists(), rock: None };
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
