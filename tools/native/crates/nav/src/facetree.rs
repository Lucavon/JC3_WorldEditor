//! The face tree (hkcdStaticTree, Codec3Axis6): `navmesh_gen.build_face_tree`, `decode_child` and `walk_tree`.
//!
//! A median-split BVH over the face boxes (leaf key = face index), depth first, left child next. The domain is the exact vertex bounds; a child box is
//! quantised conservatively against the parent's decoded box with nibbles whose scale is n^2 / 226.

pub const INV226: f64 = 1.0 / 226.0;

/// (min, max) of one face's vertices.
pub type Box3 = ([f64; 3], [f64; 3]);

/// `terrain_physics._nibble_lo`: the largest n with pmin + n^2/226*ext <= target (the box only grows).
#[inline]
pub fn nibble_lo(pmin: f64, ext: f64, target: f64) -> u32 {
    let mut n = 15u32;
    while n != 0 && pmin + (n * n) as f64 * INV226 * ext > target {
        n -= 1;
    }
    n
}

/// `terrain_physics._nibble_hi`.
#[inline]
pub fn nibble_hi(pmax: f64, ext: f64, target: f64) -> u32 {
    let mut n = 15u32;
    while n != 0 && pmax - (n * n) as f64 * INV226 * ext < target {
        n -= 1;
    }
    n
}

/// `terrain_physics.decode_child`: per axis, high nibble^2 / 226 of the extent off the min, low nibble^2 / 226 off the max.
#[inline]
pub fn decode_child(parent: &Box3, xyz: [u8; 3]) -> Box3 {
    let (mut lo, mut hi) = *parent;
    for a in 0..3 {
        let ext = parent.1[a] - parent.0[a];
        let (h, l) = ((xyz[a] >> 4) as u32, (xyz[a] & 15) as u32);
        lo[a] = parent.0[a] + (h * h) as f64 * INV226 * ext;
        hi[a] = parent.1[a] - (l * l) as f64 * INV226 * ext;
    }
    (lo, hi)
}

struct Node {
    lo: [f64; 3],
    hi: [f64; 3],
    key: Option<u32>,
    left: u32,
}

fn build(boxes: &[Box3], cen: &[[f64; 3]], keys: &mut [u32], order: &mut Vec<Node>) {
    let me = order.len();
    order.push(Node { lo: [0.0; 3], hi: [0.0; 3], key: None, left: 0 });
    if keys.len() == 1 {
        let k = keys[0];
        order[me] = Node { lo: boxes[k as usize].0, hi: boxes[k as usize].1, key: Some(k), left: 0 };
        return;
    }
    // axis = max(range(3), key=lambda a: max(c[a]) - min(c[a])): the first of equal spreads
    let mut spread = [0.0f64; 3];
    for a in 0..3 {
        let (mut mx, mut mn) = (cen[keys[0] as usize][a], cen[keys[0] as usize][a]);
        for &k in keys.iter() {
            let v = cen[k as usize][a];
            if v > mx {
                mx = v;
            }
            if v < mn {
                mn = v;
            }
        }
        spread[a] = mx - mn;
    }
    let mut axis = 0;
    for a in 1..3 {
        if spread[a] > spread[axis] {
            axis = a;
        }
    }
    keys.sort_by(|&p, &q| cen[p as usize][axis].partial_cmp(&cen[q as usize][axis]).unwrap_or(std::cmp::Ordering::Equal));
    let half = keys.len() / 2;
    let (mut lo, mut hi) = (boxes[keys[0] as usize].0, boxes[keys[0] as usize].1);
    for &k in keys.iter() {
        for a in 0..3 {
            if boxes[k as usize].0[a] < lo[a] {
                lo[a] = boxes[k as usize].0[a];
            }
            if boxes[k as usize].1[a] > hi[a] {
                hi[a] = boxes[k as usize].1[a];
            }
        }
    }
    order[me] = Node { lo, hi, key: None, left: half as u32 };
    let (l, r) = keys.split_at_mut(half);
    build(boxes, cen, l, order);
    build(boxes, cen, r, order);
}

fn enc(order: &[Node], nodes: &mut [u8], i: usize, parent: &Box3) {
    let n = &order[i];
    let mut xyz = [0u8; 3];
    for a in 0..3 {
        let ext = parent.1[a] - parent.0[a];
        xyz[a] = ((nibble_lo(parent.0[a], ext, n.lo[a]) << 4) | nibble_hi(parent.1[a], ext, n.hi[a])) as u8;
    }
    let at = i * 6;
    nodes[at..at + 3].copy_from_slice(&xyz);
    match n.key {
        None => {
            nodes[at + 3] = (0x80 | (n.left >> 16)) as u8;
            nodes[at + 4..at + 6].copy_from_slice(&((n.left & 0xFFFF) as u16).to_le_bytes());
            let dec = decode_child(parent, xyz);
            enc(order, nodes, i + 1, &dec);
            enc(order, nodes, i + 2 * n.left as usize, &dec);
        }
        Some(k) => {
            nodes[at + 3] = (k >> 16) as u8;
            nodes[at + 4..at + 6].copy_from_slice(&((k & 0xFFFF) as u16).to_le_bytes());
        }
    }
}

/// `navmesh_gen.build_face_tree(boxes, domain)`: the node bytes. `boxes` is not empty.
pub fn build_face_tree(boxes: &[Box3], domain: &Box3) -> Vec<u8> {
    let cen: Vec<[f64; 3]> = boxes.iter().map(|b| [(b.0[0] + b.1[0]) / 2.0, (b.0[1] + b.1[1]) / 2.0, (b.0[2] + b.1[2]) / 2.0]).collect();
    let mut keys: Vec<u32> = (0..boxes.len() as u32).collect();
    let mut order = Vec::with_capacity(2 * boxes.len());
    build(boxes, &cen, &mut keys, &mut order);
    let mut nodes = vec![0u8; 6 * order.len()];
    enc(&order, &mut nodes, 0, domain);
    nodes
}

/// `navmesh_gen.walk_tree`: [(node, box, is_leaf, value)] of a face tree (the decoder the checker uses).
pub fn walk_tree(nodes: &[u8], domain: &Box3) -> Vec<(usize, Box3, bool, u32)> {
    fn rec(nodes: &[u8], i: usize, parent: &Box3, out: &mut Vec<(usize, Box3, bool, u32)>) {
        let a = i * 6;
        let (x, y, z, hi) = (nodes[a], nodes[a + 1], nodes[a + 2], nodes[a + 3]);
        let lo = u16::from_le_bytes([nodes[a + 4], nodes[a + 5]]) as u32;
        let b = decode_child(parent, [x, y, z]);
        if hi & 0x80 != 0 {
            let r = lo | ((hi & 0x7F) as u32) << 16;
            out.push((i, b, false, r));
            rec(nodes, i + 1, &b, out);
            rec(nodes, i + 2 * r as usize, &b, out);
        } else {
            out.push((i, b, true, lo | (hi as u32) << 16));
        }
    }
    let mut out = Vec::new();
    rec(nodes, 0, domain, &mut out);
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn walk_finds_every_face_once_and_boxes_contain_theirs() {
        let mut boxes = Vec::new();
        for i in 0..37 {
            let (x, z) = ((i % 7) as f64 * 8.0, (i / 7) as f64 * 8.0);
            boxes.push(([x, 1.0 + 0.1 * i as f64, z], [x + 8.0, 3.0 + 0.1 * i as f64, z + 8.0]));
        }
        let lo = [0.0, 1.0, 0.0];
        let hi = [56.0, 6.7, 48.0];
        let nodes = build_face_tree(&boxes, &(lo, hi));
        let walked = walk_tree(&nodes, &(lo, hi));
        let mut leaves: Vec<u32> = walked.iter().filter(|n| n.2).map(|n| n.3).collect();
        leaves.sort_unstable();
        assert_eq!(leaves, (0..37).collect::<Vec<u32>>());
        for (_, b, leaf, key) in &walked {
            if *leaf {
                let f = &boxes[*key as usize];
                for a in 0..3 {
                    assert!(b.0[a] <= f.0[a] + 1e-9 && b.1[a] >= f.1[a] - 1e-9, "leaf box must contain its face (conservative quantisation)");
                }
            }
        }
    }
}
