//! `terrain_gen.write_textures` and what it calls: the atlas textures of a patch from the per-texel arrays of the kernels, with the material duplex (`duplex_from_memberships`),
//! the far colour, the 4-candidate limit of the near range (`cell_keys`, `count_cell_keys`, `limit_cell_keys`, `blend/proj_slots.py`) and zlib level 9 of every buffer.
//!
//! Both material paths: `soft=True` (memberships per texel) and the hard one (`--hard-materials`: one class per texel, `Hard`). Bits are the Python's: float32 where numpy is float32
//! (`WEIGHT_MAX * ma`, `GRADE_K * (ma - mb)`, the far colour), float64 in the slots. Two things differ from the Python in how they get there and not in what they give:
//! the slot of a texel is looked up in a table keyed by the quantised direction (a function of the cube face and the two minor coordinates on the shader's 64-step grid,
//! 24,576 entries per projection type) instead of an argmax over the whole list for every texel, and only for the types of the texel's own materials.

// The sums run left to right over the materials the way numpy's float32 arithmetic does, so loops index their arrays and the result struct is filled as the Python fills `tp`.
#![allow(clippy::needless_range_loop, clippy::field_reassign_with_default)]

use jc3_core::npmath::np_sum;
use jc3_core::{zlib, KernelError};

/// `proj_slots.LISTS`: the six projection direction lists, and where each starts in the slot numbering.
pub struct ProjLists {
    pub lists: Vec<Vec<[f64; 3]>>,
    pub offsets: Vec<i64>,
}

impl ProjLists {
    /// From the flat `[x, y, z]` triples of all lists and the length of each (`proj_slots.LISTS`, `OFFSETS` = the running sum of the lengths).
    pub fn new(flat: &[f64], lens: &[i64]) -> Result<ProjLists, KernelError> {
        if lens.iter().sum::<i64>() as usize * 3 != flat.len() || lens.iter().any(|&n| n <= 0) {
            return Err(KernelError::BadInput("projection lists: lengths and directions disagree".into()));
        }
        let (mut lists, mut offsets, mut at, mut off) = (Vec::new(), Vec::new(), 0usize, 0i64);
        for &n in lens {
            lists.push(flat[at * 3..(at + n as usize) * 3].chunks(3).map(|c| [c[0], c[1], c[2]]).collect());
            offsets.push(off);
            at += n as usize;
            off += n;
        }
        Ok(ProjLists { lists, offsets })
    }
}

/// What a run holds fixed.
pub struct Consts<'a> {
    /// `PTYPE`: the projection type of each material id (1,024 entries).
    pub ptype: &'a [i64],
    pub lists: &'a ProjLists,
    /// `WEIGHT_MAX`, `GRADE_K` (Python ints; numpy takes them as float32 against a float32 array).
    pub weight_max: f32,
    pub grade_k: f32,
}

/// The hard-material path: `cls_full[::2, ::2]` as class indices (255: no class), and per class index the colour and the duplex word of `write_textures`' `for name in MAT` loop.
#[derive(Clone, Copy)]
pub struct Hard<'a> {
    pub cls: &'a [u8],
    pub colour: &'a [[u8; 4]],
    pub code: &'a [u32],
}

/// The per-texel arrays of one patch. `mem` is `mem_full[::2, ::2]`: `hh * hw * nm` float32, `hh = ceil(ah / 2)`, `hw = ceil(aw / 2)`; empty with `hard`.
pub struct TexIn<'a> {
    pub lod: u32,
    pub aw: usize,
    pub ah: usize,
    /// The displacement atlas, `aw * ah` little-endian u16 (`disp.tobytes()`).
    pub disp: &'a [u8],
    pub normal: &'a [u8],
    pub tmap: &'a [u8],
    pub mem: &'a [f32],
    /// The rock rule's factor on the colour, per half-resolution texel (`jc3_texel::rock`); empty: 1 everywhere. Not for a tinted LOD 10: the materials' tints there are the
    /// shipped files' means, which hold the dark hollows already.
    pub shade: &'a [[f32; 3]],
    pub nm: usize,
    /// `MATS`.
    pub mats: &'a [u32],
    /// `lod10_tint(m)` when `tinted`, else `MAT_ALBEDO[m]`, per entry of `mats`.
    pub albedo: &'a [[f32; 3]],
    pub tinted: bool,
    pub lod10_materials: bool,
    pub mix_all: bool,
    /// `soft=False`: the classes that take the place of `mem`.
    pub hard: Option<Hard<'a>>,
}

/// One texture as `tex()` writes it: its sizes and the compressed bytes.
#[derive(Default, Clone)]
pub struct OutTex {
    pub width: u32,
    pub height: u32,
    pub uncompressed: u32,
    pub data: Vec<u8>,
}

#[derive(Default)]
pub struct TexOut {
    pub displacement: OutTex,
    pub normal: OutTex,
    pub triangle_map: OutTex,
    pub material_duplex: OutTex,
    pub color: OutTex,
    pub quality: OutTex,
    pub indirection: OutTex,
    pub ssdf_atlas: OutTex,
    pub baked_displacement: OutTex,
    /// The material B weights the 4-key limit dropped (LOD 9).
    pub b_dropped: i64,
}

fn z(raw: &[u8], width: usize, height: usize) -> OutTex {
    let mut data = Vec::new();
    zlib::compress(raw, 9, &mut data);
    OutTex { width: width as u32, height: height as u32, uncompressed: raw.len() as u32, data }
}

fn bad(m: &str) -> KernelError {
    KernelError::BadInput(format!("textures: {m}"))
}

// ---------------------------------------------------------------------------------------------------------------- the duplex

/// `duplex_from_memberships` for one texel: the top two materials of `m` (the first of equal values wins, as numpy's stable `argsort(-m)`), their weights, the pair mixed when both have the same projection type.
pub fn duplex(m: &[f32], c: &Consts<'_>, mats: &[u32], mix_all: bool) -> u32 {
    let (mut a, mut ma) = (0usize, m[0]);
    for (k, &v) in m.iter().enumerate().skip(1) {
        if v > ma {
            a = k;
            ma = v;
        }
    }
    let mut b = usize::MAX;
    let mut mb = f32::NEG_INFINITY;
    for (k, &v) in m.iter().enumerate() {
        if k != a && (b == usize::MAX || v > mb) {
            b = k;
            mb = v;
        }
    }
    let clip = |x: f32, lo: f32, hi: f32| {
        if x < lo {
            lo
        } else if x > hi {
            hi
        } else {
            x
        }
    };
    let mut wa = clip((c.weight_max * ma).round_ties_even(), 1.0, 7.0) as u32;
    let mut wb = clip((c.weight_max * mb).round_ties_even(), 0.0, 7.0) as u32;
    let (ia, ib) = (mats[a], mats[b]);
    if !mix_all {
        let cross = c.ptype[ia as usize] != c.ptype[ib as usize];
        let graded = clip(1.0 + (c.grade_k * (ma - mb)).round_ties_even(), 1.0, 7.0) as u32;
        if cross {
            wa = graded;
            wb = 0;
        }
    }
    let mb_id = if wb > 0 { ib } else { 1023 };
    0xd | ia << 4 | wa << 14 | mb_id << 17 | wb << 27
}

/// The duplex of one material alone.
pub fn lone(mat: u32) -> u32 {
    0xd | mat << 4 | 7 << 14 | 1023 << 17
}

/// The duplex of sculpted rock where no palette is at hand (the shipped land, the quick view): the forms of the rock rule (`jc3_texel::rock`) in their materials. Two forms of one
/// material are one, as in a patch's `MATS`; one alone has the whole weight.
pub fn rock_word<const N: usize>(w: &[f64; N], mats: &[i64; N], c: &Consts<'_>) -> u32 {
    let (mut m, mut ids) = ([0.0f32; N], [0u32; N]);
    let mut n = 0;
    for k in 0..N {
        let id = mats[k] as u32;
        let j = ids[..n].iter().position(|&i| i == id).unwrap_or(n);
        if j == n {
            ids[n] = id;
            n += 1;
        }
        m[j] += w[k] as f32;
    }
    if m[..n].iter().filter(|&&v| v > 0.0).count() == 1 {
        let a = m[..n].iter().position(|&v| v > 0.0).unwrap();
        return lone(ids[a]);
    }
    let n = n.max(2); // (nothing at all: the first)
    duplex(&m[..n], c, &ids[..n], false)
}

// ---------------------------------------------------------------------------------------------------------------- projection slots

/// The slot of a normal for one projection type: `proj_slots.slots` for the direction `quantise` gives (face, two minor coordinates), memoised.
struct Slots<'a> {
    c: &'a Consts<'a>,
    /// Per type: `-1` = not computed yet.
    memo: Vec<Vec<i32>>,
}

impl<'a> Slots<'a> {
    fn new(c: &'a Consts<'a>) -> Slots<'a> {
        Slots { c, memo: vec![Vec::new(); c.lists.lists.len()] }
    }

    /// `n` = the texel's normal as `cell_keys` decodes it (float64, `u8 / 255 * 2 - 1`, z y x order).
    fn slot(&mut self, ty: usize, n: [f64; 3]) -> i64 {
        let list = &self.c.lists.lists[ty];
        let off = self.c.lists.offsets[ty];
        if list.len() == 1 {
            return off;
        }
        // quantise(n): n / max |n|, the major axis (first of equal |n|), the minor coordinates on the 64-step grid, the major kept as it is
        let mx = n[0].abs().max(n[1].abs()).max(n[2].abs());
        let u = [n[0] / mx, n[1] / mx, n[2] / mx];
        let mut major = 0;
        for k in 1..3 {
            if u[k].abs() > u[major].abs() {
                major = k;
            }
        }
        let qz = |v: f64| ((v + 1.0) / 2.0 * 63.0).round_ties_even();
        let (m1, m2) = ((major + 1) % 3, (major + 2) % 3);
        let (r1, r2) = (qz(u[m1]), qz(u[m2]));
        // the memo key: the major axis, its sign, and the two minor steps (the minor coordinates in axis order)
        let (lo, hi) = if m1 < m2 { (r1, r2) } else { (r2, r1) };
        let key = ((major * 2 + (u[major] > 0.0) as usize) * 64 + lo as usize) * 64 + hi as usize;
        if self.memo[ty].is_empty() {
            self.memo[ty] = vec![-1; 6 * 64 * 64];
        }
        if self.memo[ty][key] >= 0 {
            return off + self.memo[ty][key] as i64;
        }
        let mut d = [0.0f64; 3];
        for (k, v) in d.iter_mut().enumerate() {
            *v = if k == major { u[major] } else { qz(u[k]) / 63.0 * 2.0 - 1.0 };
        }
        let len = (d[0] * d[0] + d[1] * d[1] + d[2] * d[2]).sqrt();
        let d = [d[0] / len, d[1] / len, d[2] / len];
        let (mut best, mut at) = (f64::NEG_INFINITY, 0usize);
        for (j, l) in list.iter().enumerate() {
            let dot = d[0] * l[0] + d[1] * l[1] + d[2] * l[2];
            if dot > best || j == 0 {
                best = dot;
                at = j;
            }
        }
        self.memo[ty][key] = at as i32;
        off + at as i64
    }
}

/// The keys of every texel's A and B of the half-resolution duplex (`-1`: none): `material << 10 | the slot of the normal at 2 * texel`. `at(y, x)`: that normal's rgba.
fn texel_keys(mat: &[u32], hh: usize, hw: usize, at: impl Fn(usize, usize) -> [u8; 4], c: &Consts<'_>) -> (Vec<i64>, Vec<i64>) {
    let mut slots = Slots::new(c);
    // the key of each texel's A and B: material << 10 | the slot of the normal at 2 * texel for the material's projection type
    let n_at = |y: usize, x: usize| -> [f64; 3] {
        // normal[..., 2::-1]: channels 2, 1, 0
        let n = at(y, x);
        [n[2] as f64 / 255.0 * 2.0 - 1.0, n[1] as f64 / 255.0 * 2.0 - 1.0, n[0] as f64 / 255.0 * 2.0 - 1.0]
    };
    let mut ka = vec![-1i64; hh * hw];
    let mut kb = vec![-1i64; hh * hw];
    for y in 0..hh {
        for x in 0..hw {
            let v = mat[y * hw + x];
            let (ma, mb) = (((v >> 4) & 1023) as usize, ((v >> 17) & 1023) as usize);
            let (wa, wb) = ((v >> 14) & 7, (v >> 27) & 7);
            let mut n = None;
            let mut key = |m: usize, w: u32, slots: &mut Slots| -> i64 {
                if w > 0 && m != 1023 {
                    let ty = c.ptype[m] as usize;
                    let nn = *n.get_or_insert_with(|| n_at(y, x));
                    (m as i64) << 10 | slots.slot(ty, nn)
                } else {
                    -1
                }
            };
            ka[y * hw + x] = key(ma, wa, &mut slots);
            kb[y * hw + x] = key(mb, wb, &mut slots);
        }
    }
    (ka, kb)
}

/// The distinct candidate keys of the cell whose corners are (cy, cx) .. (cy + 1, cx + 1).
fn cell_count(ka: &[i64], kb: &[i64], hw: usize, cy: usize, cx: usize) -> i32 {
    // corners (0,0), (0,1), (1,0), (1,1) x (A, B)
    let mut k = [0i64; 8];
    let mut i = 0;
    for (dy, dx) in [(0, 0), (0, 1), (1, 0), (1, 1)] {
        let at = (cy + dy) * hw + cx + dx;
        k[i] = ka[at];
        k[i + 1] = kb[at];
        i += 2;
    }
    k.sort_unstable();
    let mut n = (k[0] >= 0) as i32;
    for j in 1..8 {
        n += (k[j] != k[j - 1] && k[j] >= 0) as i32;
    }
    n
}

/// The rgba of the full-resolution normal texture at 2 * texel. `aw`: its width.
fn at_twice(normal: &[u8], aw: usize) -> impl Fn(usize, usize) -> [u8; 4] + '_ {
    move |y, x| {
        let o = (2 * y * aw + 2 * x) * 4;
        [normal[o], normal[o + 1], normal[o + 2], normal[o + 3]]
    }
}

/// `count_cell_keys`: distinct candidate keys per duplex cell, `(hh - 1) * (hw - 1)` values.
pub fn count_cell_keys(mat: &[u32], hh: usize, hw: usize, normal: &[u8], aw: usize, c: &Consts<'_>) -> Vec<u8> {
    let (ka, kb) = texel_keys(mat, hh, hw, at_twice(normal, aw), c);
    let mut out = Vec::with_capacity(hh.saturating_sub(1) * hw.saturating_sub(1));
    for cy in 0..hh.saturating_sub(1) {
        for cx in 0..hw.saturating_sub(1) {
            out.push(cell_count(&ka, &kb, hw, cy, cx) as u8);
        }
    }
    out
}

/// `limit_cell_keys` on the half-resolution duplex `mat` (hh x hw u32) and the full-resolution normal texture: at most 4 candidate keys per cell. Returns how many B entries it dropped.
pub fn limit_cell_keys(mat: &mut [u32], hh: usize, hw: usize, normal: &[u8], aw: usize, c: &Consts<'_>) -> i64 {
    limit_cell_keys_at(mat, hh, hw, at_twice(normal, aw), c)
}

/// [`limit_cell_keys`] with the normals given per duplex texel (`at(y, x)`: rgba): the live patch, whose converter holds no such texture yet.
pub fn limit_cell_keys_at(mat: &mut [u32], hh: usize, hw: usize, at: impl Fn(usize, usize) -> [u8; 4], c: &Consts<'_>) -> i64 {
    let (ka, mut kb) = texel_keys(mat, hh, hw, at, c);
    let mut dropped = 0i64;
    if hh < 2 || hw < 2 {
        return 0;
    }
    loop {
        let mut bad: Vec<(usize, usize)> = Vec::new();
        for cy in 0..hh - 1 {
            for cx in 0..hw - 1 {
                if cell_count(&ka, &kb, hw, cy, cx) > 4 {
                    bad.push((cy, cx));
                }
            }
        }
        if bad.is_empty() {
            return dropped;
        }
        let mut targets: Vec<(usize, usize)> = Vec::with_capacity(bad.len());
        for &(cy, cx) in &bad {
            let mut best = (i32::MAX, 0usize);
            for (j, (dy, dx)) in [(0, 0), (0, 1), (1, 0), (1, 1)].into_iter().enumerate() {
                let v = mat[(cy + dy) * hw + cx + dx];
                let w = if ((v >> 17) & 1023) != 1023 { ((v >> 27) & 7) as i32 } else { 99 };
                if w < best.0 {
                    best = (w, j);
                }
            }
            let (dy, dx) = [(0, 0), (0, 1), (1, 0), (1, 1)][best.1];
            targets.push((cy + dy, cx + dx));
        }
        targets.sort_unstable();
        targets.dedup();
        for &(ty, tx) in &targets {
            let v = &mut mat[ty * hw + tx];
            *v = (*v & !(1023u32 << 17 | 7u32 << 27)) | (1023u32 << 17);
            kb[ty * hw + tx] = -1;
        }
        dropped += targets.len() as i64;
    }
}

// ---------------------------------------------------------------------------------------------------------------- write_textures

/// The colour texture of a near patch where nothing darkens it: neutral (the materials bring their own colour).
pub const LOD9_COLOUR: [u8; 4] = [127, 127, 127, 255];

/// A colour under the rock rule's shade.
pub fn shaded(rgb: [f32; 3], shade: [f32; 3]) -> [u8; 3] {
    std::array::from_fn(|k| (rgb[k] * shade[k]).round_ties_even().clamp(0.0, 255.0) as u8)
}

/// What both ends of `write_textures` need: the checks, and the colour and the duplex before the 4-key limit, per half-resolution texel.
fn colour_and_duplex(c: &Consts<'_>, t: &TexIn<'_>) -> Result<(Vec<u8>, Vec<u32>), KernelError> {
    let (aw, ah, nm) = (t.aw, t.ah, t.nm);
    let (hw, hh) = (aw.div_ceil(2), ah.div_ceil(2));
    if t.disp.len() != aw * ah * 2 || t.normal.len() != aw * ah * 4 || t.tmap.len() != aw * ah {
        return Err(bad("array shapes"));
    }
    let mut col = vec![0u8; hh * hw * 4];
    let mut mat = vec![0u32; hh * hw];
    if let Some(h) = t.hard {
        if h.cls.len() != hh * hw || h.colour.len() != h.code.len() {
            return Err(bad("the classes of the hard materials"));
        }
        for (i, &k) in h.cls.iter().enumerate() {
            if let (Some(rgba), Some(&code)) = (h.colour.get(k as usize), h.code.get(k as usize)) {
                col[i * 4..i * 4 + 4].copy_from_slice(rgba);
                mat[i] = code;
            }
        }
        return Ok((col, mat));
    }
    if t.mem.len() != hh * hw * nm || t.mats.len() != nm || t.albedo.len() != nm || !(t.shade.is_empty() || t.shade.len() == hh * hw) {
        return Err(bad("array shapes"));
    }
    if nm < 2 {
        return Err(KernelError::Refused("textures: fewer than two materials".into()));
    }
    if t.mats.iter().any(|&m| m >= 1024) || c.ptype.len() < 1024 {
        return Err(KernelError::Refused("textures: a material id outside the projection table".into()));
    }
    for i in 0..hh * hw {
        let m = &t.mem[i * nm..(i + 1) * nm];
        if np_sum(m) > 0.0 {
            mat[i] = duplex(m, c, t.mats, t.mix_all);
            if t.lod == 9 {
                col[i * 4..i * 4 + 4].copy_from_slice(&LOD9_COLOUR);
                if let Some(&s) = t.shade.get(i) {
                    col[i * 4..i * 4 + 3].copy_from_slice(&shaded([LOD9_COLOUR[0], LOD9_COLOUR[1], LOD9_COLOUR[2]].map(f32::from), s));
                }
            } else {
                let alpha: u8 = if t.tinted { 255 } else { 0 };
                let far: [f32; 3] = std::array::from_fn(|ch| (1..nm).fold(m[0] * t.albedo[0][ch], |far, k| far + m[k] * t.albedo[k][ch]));
                match t.shade.get(i) {
                    Some(&s) if !t.tinted => col[i * 4..i * 4 + 3].copy_from_slice(&shaded(far, s)),
                    _ => col[i * 4..i * 4 + 3].copy_from_slice(&far.map(|v| v.round_ties_even() as i32 as u8)), // numpy's float32 -> uint8 is a C cast through int
                }
                col[i * 4 + 3] = alpha;
            }
        }
    }
    Ok((col, mat))
}

/// The LOD 9 duplex before the 4-key limit (what `patch_material` hands to the live ground), without the textures. `limit_cell_keys` of it is the file's map.
pub fn raw_duplex(c: &Consts<'_>, t: &TexIn<'_>) -> Result<Vec<u32>, KernelError> {
    Ok(colour_and_duplex(c, t)?.1)
}

/// `write_textures`. `normal` is the full-resolution `aw x ah x 4` texture the near range reads.
pub fn write_textures(c: &Consts<'_>, t: &TexIn<'_>) -> Result<TexOut, KernelError> {
    let (aw, ah) = (t.aw, t.ah);
    let (hw, hh) = (aw.div_ceil(2), ah.div_ceil(2));
    let (col, mut mat) = colour_and_duplex(c, t)?;
    let mut out = TexOut::default();
    out.displacement = z(t.disp, aw, ah);
    out.normal = z(t.normal, aw, ah);
    out.triangle_map = z(t.tmap, aw, ah);
    let mut baked = Vec::with_capacity(hh * hw * 2);
    for y in (0..ah).step_by(2) {
        for x in (0..aw).step_by(2) {
            baked.extend_from_slice(&t.disp[(y * aw + x) * 2..(y * aw + x) * 2 + 2]);
        }
    }
    out.baked_displacement = z(&baked, aw / 2, ah / 2);
    out.color = z(&col, aw / 2, ah / 2);
    if t.lod == 9 {
        out.b_dropped = limit_cell_keys(&mut mat, hh, hw, t.normal, aw, c);
        let raw: Vec<u8> = mat.iter().flat_map(|v| v.to_le_bytes()).collect();
        out.material_duplex = z(&raw, aw / 2, ah / 2);
    } else if t.lod == 10 && t.lod10_materials {
        let raw: Vec<u8> = mat.iter().flat_map(|v| v.to_le_bytes()).collect();
        out.material_duplex = z(&raw, aw / 2, ah / 2);
    } else {
        out.material_duplex = z(&[], 0, 0);
    }
    out.quality = z(&[0u8; 4], 2, 2);
    let (iw, ih) = (aw.div_ceil(15), ah.div_ceil(15));
    let ind: Vec<u8> = (0..iw * ih).flat_map(|_| 1.0f32.to_le_bytes()).collect();
    out.indirection = z(&ind, iw, ih);
    let mut ssdf = vec![0u8; 256];
    ssdf.extend_from_slice(&[255u8; 256]);
    out.ssdf_atlas = z(&ssdf, 16, 32);
    out.normal.uncompressed = t.normal.len() as u32;
    Ok(out)
}

#[cfg(test)]
mod tests {
    use super::*;

    /// `proj_slots.quantise` + the dots + `argmax`, written out for one normal (no memo): what `Slots::slot` must give.
    fn direct(list: &[[f64; 3]], n: [f64; 3]) -> usize {
        let mx = n[0].abs().max(n[1].abs()).max(n[2].abs());
        let u = [n[0] / mx, n[1] / mx, n[2] / mx];
        let mut major = 0;
        for k in 1..3 {
            if u[k].abs() > u[major].abs() {
                major = k;
            }
        }
        let mut d = [0.0; 3];
        for k in 0..3 {
            d[k] = if k == major { u[k] } else { (((u[k] + 1.0) / 2.0 * 63.0).round_ties_even()) / 63.0 * 2.0 - 1.0 };
        }
        let l = (d[0] * d[0] + d[1] * d[1] + d[2] * d[2]).sqrt();
        let d = [d[0] / l, d[1] / l, d[2] / l];
        let dots: Vec<f64> = list.iter().map(|v| d[0] * v[0] + d[1] * v[1] + d[2] * v[2]).collect();
        let mut at = 0;
        for (j, &x) in dots.iter().enumerate() {
            if x > dots[at] {
                at = j;
            }
        }
        at
    }

    #[test]
    fn the_slot_table_gives_what_the_argmax_gives() {
        let mut list = Vec::new();
        for k in 0..37 {
            let a = k as f64 * 0.37;
            let v = [a.sin(), (a * 1.7).cos(), (a * 0.9).sin() * 0.5 + 0.1];
            let l = (v[0] * v[0] + v[1] * v[1] + v[2] * v[2]).sqrt();
            list.push([v[0] / l, v[1] / l, v[2] / l]);
        }
        let flat: Vec<f64> = list.iter().flatten().copied().collect();
        let lists = ProjLists::new(&flat, &[37]).unwrap();
        let ptype = vec![0i64; 1024];
        let c = Consts { ptype: &ptype, lists: &lists, weight_max: 6.0, grade_k: 12.0 };
        let mut slots = Slots::new(&c);
        let mut seed = 12345u64;
        let mut rnd = || {
            seed = seed.wrapping_mul(6364136223846793005).wrapping_add(1442695040888963407);
            (seed >> 11) as f64 / (1u64 << 53) as f64
        };
        for _ in 0..20000 {
            let n = [rnd() * 2.0 - 1.0, rnd() * 2.0 - 1.0, rnd() * 2.0 - 1.0];
            let want = direct(&list, n) as i64;
            assert_eq!(slots.slot(0, n), want);
            assert_eq!(slots.slot(0, n), want, "the memo answers the same");
        }
    }

    #[test]
    fn the_duplex_takes_the_first_of_equal_materials() {
        let ptype = vec![0i64; 1024];
        let lists = ProjLists::new(&[0.0, 1.0, 0.0], &[1]).unwrap();
        let c = Consts { ptype: &ptype, lists: &lists, weight_max: 6.0, grade_k: 12.0 };
        let mats = [74u32, 160, 1009];
        // all equal: A = the first, B = the second; same projection type, so they mix: weights round(6 * 1/3) = 2 each
        let v = duplex(&[1.0 / 3.0; 3], &c, &mats, false);
        assert_eq!((v >> 4) & 1023, 74);
        assert_eq!((v >> 17) & 1023, 160);
        assert_eq!((v >> 14) & 7, 2);
        assert_eq!((v >> 27) & 7, 2);
        // a clear winner: B has weight 0 and reads 1023
        let v = duplex(&[0.0, 1.0, 0.0], &c, &mats, false);
        assert_eq!((v >> 4) & 1023, 160);
        assert_eq!((v >> 17) & 1023, 1023);
        assert_eq!((v >> 14) & 7, 6);
    }

    #[test]
    fn a_rock_word_adds_the_forms_of_one_material() {
        let ptype = vec![0i64; 1024];
        let lists = ProjLists::new(&[0.0, 1.0, 0.0], &[1]).unwrap();
        let c = Consts { ptype: &ptype, lists: &lists, weight_max: 6.0, grade_k: 12.0 };
        let parts = |v: u32| ((v >> 4) & 1023, (v >> 14) & 7, (v >> 17) & 1023, (v >> 27) & 7);
        assert_eq!(parts(rock_word(&[0.3, 0.4, 0.3], &[1011, 1009, 1011], &c)), (1011, 4, 1009, 2));
        assert_eq!(parts(rock_word(&[0.3, 0.7, 0.0], &[966, 966, 966], &c)), (966, 7, 1023, 0));
    }
}
