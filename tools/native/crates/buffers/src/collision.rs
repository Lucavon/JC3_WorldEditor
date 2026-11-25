//! The physics packfile of a LOD 9 patch: `terrain_gen.build_collision` with `terrain_physics.build_tree` and `build_packfile`. Only the ocean-style layout the
//! Python writes (one `SdfPrimitive` per triangle in an `hknpStaticCompoundShape`, a Codec3Axis6 tree over them), not a general Havok codec.
//!
//! The template is `terrain_physics.PACK_TEMPLATE` (extracted/ocean/unpacked/09_09_41/physics.bin): the caller reads it once and passes the bytes in.

use jc3_core::KernelError;

const INV226: f64 = 1.0 / 226.0;

pub type Box3 = ([f64; 3], [f64; 3]);

fn refuse(m: impl Into<String>) -> KernelError {
    KernelError::Refused(format!("collision: {}", m.into()))
}

fn bad(m: impl Into<String>) -> KernelError {
    KernelError::BadInput(format!("collision: {}", m.into()))
}

/// `struct.unpack("<f", struct.pack("<f", x))[0]`.
fn f32r(x: f64) -> f64 {
    x as f32 as f64
}

/// `_nibble_lo`: the largest n with `pmin + n*n/226*ext <= target` (the box only grows).
fn nibble_lo(pmin: f64, ext: f64, target: f64) -> u32 {
    let mut n = 15u32;
    while n != 0 && pmin + ((n * n) as f64 * INV226) * ext > target {
        n -= 1;
    }
    n
}

fn nibble_hi(pmax: f64, ext: f64, target: f64) -> u32 {
    let mut n = 15u32;
    while n != 0 && pmax - ((n * n) as f64 * INV226) * ext < target {
        n -= 1;
    }
    n
}

/// `decode_child`: per axis, the high nibble squared over 226 of the extent off the min, the low nibble off the max.
fn decode_child(parent: Box3, xyz: [u32; 3]) -> Box3 {
    let (mut lo, mut hi) = (parent.0, parent.1);
    for a in 0..3 {
        let ext = parent.1[a] - parent.0[a];
        lo[a] = parent.0[a] + (((xyz[a] >> 4) * (xyz[a] >> 4)) as f64 * INV226) * ext;
        hi[a] = parent.1[a] - (((xyz[a] & 15) * (xyz[a] & 15)) as f64 * INV226) * ext;
    }
    (lo, hi)
}

/// `union([...])`: min of the minima and max of the maxima; Python's `min` and `max` keep the first of equal values, which matters for -0 and +0.
fn union<'a>(bs: impl Iterator<Item = &'a Box3>) -> Box3 {
    let mut it = bs;
    let first = it.next().expect("union of nothing");
    let (mut lo, mut hi) = *first;
    for b in it {
        for a in 0..3 {
            if b.0[a] < lo[a] {
                lo[a] = b.0[a];
            }
            if b.1[a] > hi[a] {
                hi[a] = b.1[a];
            }
        }
    }
    (lo, hi)
}

#[derive(Clone, Copy)]
struct Rec {
    b: Box3,
    key: Option<usize>,
    left: usize,
}

/// The tree `build_tree` returns, plus the leaf boxes as the engine decodes them (for the coverage check).
#[derive(Clone, Debug)]
pub struct Tree {
    /// 6 bytes per node, depth first.
    pub nodes: Vec<u8>,
    /// The node index of each key.
    pub leaf_node: Vec<u32>,
    /// The root box: the union rounded outward in float32.
    pub root: Box3,
    /// What `walk` decodes for each key's leaf.
    pub leaf_box: Vec<Box3>,
}

fn build(boxes: &[Box3], mut keys: Vec<usize>, order: &mut Vec<Rec>) {
    let me = order.len();
    order.push(Rec { b: boxes[0], key: None, left: 0 });
    if keys.len() == 1 {
        order[me] = Rec { b: boxes[keys[0]], key: Some(keys[0]), left: 0 };
        return;
    }
    let cen = |k: usize, a: usize| (boxes[k].0[a] + boxes[k].1[a]) / 2.0;
    let (mut lo, mut hi) = ([0.0f64; 3], [0.0f64; 3]);
    for a in 0..3 {
        lo[a] = cen(keys[0], a);
        hi[a] = lo[a];
        for &k in &keys[1..] {
            let c = cen(k, a);
            if c < lo[a] {
                lo[a] = c;
            }
            if c > hi[a] {
                hi[a] = c;
            }
        }
    }
    let mut axis = 0usize; // max(range(3), key=...): the first of equal extents
    for a in 1..3 {
        if hi[a] - lo[a] > hi[axis] - lo[axis] {
            axis = a;
        }
    }
    keys.sort_by(|&x, &y| cen(x, axis).partial_cmp(&cen(y, axis)).unwrap()); // stable, as sorted()
    let half = keys.len() / 2;
    order[me] = Rec { b: union(keys.iter().map(|&k| &boxes[k])), key: None, left: half };
    let right = keys.split_off(half);
    build(boxes, keys, order);
    build(boxes, right, order);
}

/// `terrain_physics.build_tree`: a median split over the leaf boxes (key = index), depth first. The root is the union rounded outward in float32; the nodes
/// are quantised against their parent's decoded box. Refuses an empty list, a box that is not finite, or a node index that does not fit 16 bits.
pub fn build_tree(boxes: &[Box3]) -> Result<Tree, KernelError> {
    if boxes.is_empty() {
        return Err(refuse("no triangles"));
    }
    if boxes.iter().any(|b| b.0.iter().chain(&b.1).any(|v| !v.is_finite())) {
        return Err(refuse("a triangle box is not finite"));
    }
    let mut order: Vec<Rec> = Vec::with_capacity(2 * boxes.len());
    build(boxes, (0..boxes.len()).collect(), &mut order);
    let u = union(boxes.iter());
    let lo = u.0.map(|x| f32r(f32r(x) - 1e-3));
    let hi = u.1.map(|x| f32r(f32r(x) + 1e-3));
    let root = (lo, hi);
    let mut t = Tree { nodes: vec![0u8; 6 * order.len()], leaf_node: vec![0; boxes.len()], root, leaf_box: vec![([0.0; 3], [0.0; 3]); boxes.len()] };
    if order.len() > 65535 {
        return Err(refuse(format!("{} tree nodes do not fit 16 bits", order.len())));
    }
    enc(0, root, &order, &mut t);
    Ok(t)
}

fn enc(i: usize, parent: Box3, order: &[Rec], t: &mut Tree) {
    let r = order[i];
    let xyz = [0usize, 1, 2].map(|a| {
        let ext = parent.1[a] - parent.0[a];
        nibble_lo(parent.0[a], ext, r.b.0[a]) << 4 | nibble_hi(parent.1[a], ext, r.b.1[a])
    });
    let at = i * 6;
    t.nodes[at..at + 3].copy_from_slice(&xyz.map(|v| v as u8));
    let dec = decode_child(parent, xyz);
    match r.key {
        None => {
            t.nodes[at + 3] = 0x80 | (r.left >> 16) as u8;
            t.nodes[at + 4..at + 6].copy_from_slice(&((r.left & 0xFFFF) as u16).to_le_bytes());
            enc(i + 1, dec, order, t);
            enc(i + 2 * r.left, dec, order, t);
        }
        Some(key) => {
            t.nodes[at + 3] = (key >> 16) as u8;
            t.nodes[at + 4..at + 6].copy_from_slice(&((key & 0xFFFF) as u16).to_le_bytes());
            t.leaf_node[key] = i as u32;
            t.leaf_box[key] = dec;
        }
    }
}

fn rd32(t: &[u8], at: usize) -> Result<u32, KernelError> {
    t.get(at..at + 4).map(|b| u32::from_le_bytes(b.try_into().unwrap())).ok_or_else(|| bad("the template is too short"))
}

fn pad(v: &mut Vec<u8>, fill: u8) {
    while !v.len().is_multiple_of(16) {
        v.push(fill);
    }
}

fn put_f32x8(buf: &mut [u8], at: usize, lo: [f64; 4], hi: [f64; 4]) {
    for (i, v) in lo.iter().chain(&hi).enumerate() {
        buf[at + 4 * i..at + 4 * i + 4].copy_from_slice(&(*v as f32).to_le_bytes());
    }
}

/// `terrain_physics.build_packfile`: the Havok packfile of `ids.len()` primitives. `ids[k]` is the engine triangle id of primitive k, `leaf_node[k]` its leaf
/// in the tree, `nodes` the tree's 6 * (2N - 1) bytes, `domain` and `aabb` (default: the domain) the tree domain and the shape's box as (x, y, z, w) pairs.
pub fn build_packfile(
    ids: &[u32],
    leaf_node: &[u32],
    nodes: &[u8],
    domain: ([f64; 4], [f64; 4]),
    aabb: Option<([f64; 4], [f64; 4])>,
    template: &[u8],
) -> Result<Vec<u8>, KernelError> {
    let t = template;
    let n = ids.len();
    if n == 0 || leaf_node.len() != n || nodes.len() != 6 * (2 * n - 1) {
        return Err(bad("ids, leaf nodes and nodes disagree"));
    }
    let b = rd32(t, 0xC0 + 20)? as usize;
    let (vf, ex) = (rd32(t, 0xC0 + 32)? as usize, rd32(t, 0xC0 + 36)? as usize);
    // the class names of the virtual fixups, and how many primitives the template holds (Packfile.__init__ bounds the table by the file's end)
    let entry = |q: usize| -> Result<Option<(u32, String)>, KernelError> {
        if rd32(t, q)? == 0xFFFF_FFFF {
            return Ok(None);
        }
        let name = rd32(t, q + 8)?;
        let from = 0x100 + name as usize;
        let end = t.get(from..).and_then(|s| s.iter().position(|&c| c == 0)).ok_or_else(|| bad("a class name has no end"))? + from;
        Ok(Some((name, String::from_utf8_lossy(&t[from..end]).into_owned())))
    };
    let mut n0 = 0usize;
    let mut q = b + vf;
    while q < (b + ex).min(t.len().saturating_sub(11)) {
        match entry(q)? {
            None => break,
            Some((_, name)) => n0 += (name == "SdfPrimitive") as usize,
        }
        q += 12;
    }
    let mut cls: std::collections::HashMap<String, u32> = Default::default();
    let mut q = b + vf;
    while q < (b + ex).saturating_sub(11) {
        match entry(q)? {
            None => break,
            Some((name, text)) => {
                cls.insert(text, name);
            }
        }
        q += 12;
    }
    let class = |s: &str| cls.get(s).copied().ok_or_else(|| bad(format!("the template has no class {s}")));
    let tdata = t.get(b..).ok_or_else(|| bad("the template is too short"))?;
    let (inst0, prim0, sd0) = (0x170usize, 0x170 + n0 * 128, 0x170 + n0 * 192);
    if tdata.len() < sd0 + 0x40 {
        return Err(bad("the template is too short"));
    }
    let aabb = aabb.unwrap_or(domain);
    let mut head = tdata[..0x170].to_vec();
    head[0x108..0x10C].copy_from_slice(&(n as u32).to_le_bytes());
    head[0x10C..0x110].copy_from_slice(&(0x8000_0000u32 | n as u32).to_le_bytes());
    head[0xA0 + 0x12] = (usize::BITS - n.leading_zeros()) as u8; // n.bit_length()
    put_f32x8(&mut head, 0x120, aabb.0, aabb.1);
    let (inst_t, prim_t) = (&tdata[inst0..inst0 + 128], &tdata[prim0..prim0 + 64]);
    let mut inst = Vec::with_capacity(n * 128);
    let mut prim = Vec::with_capacity(n * 64);
    for k in 0..n {
        if leaf_node[k] > 0xFFFF {
            return Err(refuse("a leaf node index does not fit 16 bits"));
        }
        let mut v = inst_t.to_vec();
        v[0x3C..0x3E].copy_from_slice(&(leaf_node[k] as u16).to_le_bytes());
        inst.extend_from_slice(&v);
        let mut v = prim_t.to_vec();
        v[0x38..0x3C].copy_from_slice(&ids[k].to_le_bytes());
        prim.extend_from_slice(&v);
    }
    let mut sd = tdata[sd0..sd0 + 0x40].to_vec();
    sd[0x18..0x1C].copy_from_slice(&((2 * n - 1) as u32).to_le_bytes());
    sd[0x1C..0x20].copy_from_slice(&(0x8000_0000u32 | (2 * n - 1) as u32).to_le_bytes());
    put_f32x8(&mut sd, 0x20, domain.0, domain.1);
    let (p_inst, p_prim) = (0x170usize, 0x170 + n * 128);
    let p_sd = p_prim + n * 64;
    let mut data = [head.as_slice(), &inst, &prim, &sd, nodes].concat();
    pad(&mut data, 0x7F);

    let u = |x: usize| x as u32;
    let mut ltab: Vec<u8> = Vec::new();
    for (a, c) in [(0x0usize, 0x10usize), (0x10, 0x28), (0x18, 0x40), (0x100, p_inst), (p_sd + 0x10, p_sd + 0x40)] {
        ltab.extend_from_slice(&[u(a).to_le_bytes(), u(c).to_le_bytes()].concat());
    }
    let mut glo: Vec<(usize, usize)> = vec![(0x20, 0x50), (0x80, 0x90), (0x88, 0xA0)];
    glo.extend((0..n).map(|k| (p_inst + k * 128 + 0x50, p_prim + k * 64)));
    glo.push((0x160, p_sd));
    glo.extend((0..n).map(|k| (p_prim + k * 64 + 0x30, 0x90)));
    let mut gtab: Vec<u8> = Vec::with_capacity(glo.len() * 12);
    for (a, c) in glo {
        gtab.extend_from_slice(&[u(a).to_le_bytes(), 2u32.to_le_bytes(), u(c).to_le_bytes()].concat());
    }
    let mut vir: Vec<(usize, u32)> =
        vec![(0x0, class("hkRootLevelContainer")?), (0x50, class("SdfCompound")?), (0x90, class("SdfPrimitiveSharedData")?), (0xA0, class("hknpStaticCompoundShape")?)];
    let sdf = class("SdfPrimitive")?;
    vir.extend((0..n).map(|k| (p_prim + k * 64, sdf)));
    vir.push((p_sd, class("hknpStaticCompoundShapeData")?));
    let mut vtab: Vec<u8> = Vec::with_capacity(vir.len() * 12);
    for (a, c) in vir {
        vtab.extend_from_slice(&[u(a).to_le_bytes(), 0u32.to_le_bytes(), c.to_le_bytes()].concat());
    }
    pad(&mut ltab, 0xFF);
    pad(&mut gtab, 0xFF);
    pad(&mut vtab, 0xFF);
    let mut out = t[..b].to_vec();
    let l_off = data.len();
    let g_off = l_off + ltab.len();
    let v_off = g_off + gtab.len();
    let e_off = v_off + vtab.len();
    for (i, v) in [b, l_off, g_off, v_off, e_off, e_off, e_off].iter().enumerate() {
        out[0xC0 + 20 + 4 * i..0xC0 + 24 + 4 * i].copy_from_slice(&u(*v).to_le_bytes());
    }
    out.extend_from_slice(&data);
    out.extend_from_slice(&ltab);
    out.extend_from_slice(&gtab);
    out.extend_from_slice(&vtab);
    Ok(out)
}

/// `terrain_gen.build_collision`: the packfile for the triangles' boxes (each grown by `margin`). `ids` are the engine triangle ids (`rank << 8 | local`);
/// `None` is two triangles per quad, `(t >> 1) << 8 | (t & 1)`. Refuses when a leaf box, as the engine decodes it, does not cover its triangle (the
/// Python's assert).
pub fn build_collision(tri_boxes: &[Box3], margin: f64, ids: Option<&[u32]>, template: &[u8]) -> Result<Vec<u8>, KernelError> {
    let n = tri_boxes.len();
    let boxes: Vec<Box3> = tri_boxes.iter().map(|b| ([b.0[0] - margin, b.0[1] - margin, b.0[2] - margin], [b.1[0] + margin, b.1[1] + margin, b.1[2] + margin])).collect();
    let tree = build_tree(&boxes)?;
    let dom = ([tree.root.0[0], tree.root.0[1], tree.root.0[2], 1.0], [tree.root.1[0], tree.root.1[1], tree.root.1[2], 1.0]);
    let default: Vec<u32>;
    let ids = match ids {
        Some(i) => i,
        None => {
            default = (0..n as u32).map(|k| (k >> 1) << 8 | (k & 1)).collect();
            &default
        }
    };
    let pack = build_packfile(ids, &tree.leaf_node, &tree.nodes, dom, None, template)?;
    for (k, t) in tri_boxes.iter().enumerate() {
        let bx = tree.leaf_box[k];
        if !(0..3).all(|a| bx.0[a] <= t.0[a] + 1e-3 && bx.1[a] >= t.1[a] - 1e-3) {
            return Err(refuse(format!("the leaf box of triangle {k} does not cover it")));
        }
    }
    Ok(pack)
}
