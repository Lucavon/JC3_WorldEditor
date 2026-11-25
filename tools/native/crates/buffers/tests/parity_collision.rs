//! `build_tree`, `build_packfile` and `build_collision` against the seam dumps of tools/native/parity/dump_buffers.py: the synthetic trees (`tree_*`) and every
//! LOD 9 patch of the corpus (`coll_*`), byte for byte.

mod common;

use jc3_buffers::collision::{build_collision, build_packfile, build_tree, Box3};
use jc3_core::seam::Case;

fn boxes6(a: &[f64]) -> Vec<Box3> {
    a.chunks(6).map(|c| ([c[0], c[1], c[2]], [c[3], c[4], c[5]])).collect()
}

fn template() -> Option<Vec<u8>> {
    let f = common::cases(|n| n == "template.seam");
    f.first().map(|p| Case::open(p).unwrap().array::<u8>("template").data)
}

#[test]
fn trees_and_packfiles_are_byte_equal() {
    let Some(template) = template() else {
        eprintln!("no seam dumps: run tools/native/parity/dump_buffers.py physics (nothing compared)");
        return;
    };
    let files = common::cases(|n| n.starts_with("tree_") || n.starts_with("coll_"));
    let mut r = common::Report::default();
    let (mut leaves, mut trees, mut packs, mut zbytes) = (0usize, 0usize, 0usize, 0usize);
    for f in &files {
        let c = Case::open(f).unwrap();
        let what = common::name(&c);
        let want_nodes = c.array::<u8>("nodes").data;
        let want_leaf: Vec<u32> = c.array::<i32>("leaf_node").data.iter().map(|&v| v as u32).collect();
        let want_root = c.array::<f64>("root").data;
        let want_pack = c.array::<u8>("pack").data;
        let ids = c.array::<u32>("ids").data;
        let (boxes, tri_boxes) = if what.starts_with("tree_") {
            (boxes6(&c.array::<f64>("boxes").data), None)
        } else {
            let tb = boxes6(&c.array::<f64>("tri_boxes").data);
            let m = c.num("margin");
            (tb.iter().map(|b| ([b.0[0] - m, b.0[1] - m, b.0[2] - m], [b.1[0] + m, b.1[1] + m, b.1[2] + m])).collect(), Some((tb, m)))
        };
        let t = build_tree(&boxes).unwrap();
        r.bytes(&format!("{what} nodes"), &t.nodes, &want_nodes);
        r.eq(&format!("{what} leaf_node"), &t.leaf_node, &want_leaf);
        let root: Vec<f64> = t.root.0.iter().chain(&t.root.1).copied().collect();
        r.bits(&format!("{what} root"), &root, &want_root);
        let dom = ([t.root.0[0], t.root.0[1], t.root.0[2], 1.0], [t.root.1[0], t.root.1[1], t.root.1[2], 1.0]);
        let pack = build_packfile(&ids, &t.leaf_node, &t.nodes, dom, None, &template).unwrap();
        r.bytes(&format!("{what} packfile"), &pack, &want_pack);
        if c.has("z_pack") {
            let mut z = Vec::new();
            jc3_core::zlib::compress(&pack, 9, &mut z);
            r.bytes(&format!("{what} packfile zlib"), &z, &c.array::<u8>("z_pack").data);
            zbytes += pack.len();
        }
        if let Some((tb, m)) = tri_boxes {
            let whole = build_collision(&tb, m, Some(&ids), &template).unwrap();
            r.bytes(&format!("{what} build_collision"), &whole, &want_pack);
            if c.meta["default_ids"].as_bool() == Some(true) {
                let dflt = build_collision(&tb, m, None, &template).unwrap();
                r.bytes(&format!("{what} build_collision, default ids"), &dflt, &want_pack);
            }
        }
        leaves += boxes.len();
        trees += 1;
        packs += 1;
    }
    eprintln!("{trees} trees ({leaves} leaves) and {packs} packfiles byte-equal in {} cases; their zlib level 9 bytes too ({zbytes} packfile bytes compressed)", files.len());
    r.finish("collision", files.len());
}

#[test]
fn bad_input_is_refused_not_a_panic() {
    let Some(template) = template() else { return };
    assert!(build_tree(&[]).is_err());
    assert!(build_tree(&[([f64::NAN, 0.0, 0.0], [1.0, 1.0, 1.0])]).is_err());
    assert!(build_collision(&[], 1.0, None, &template).is_err());
    assert!(build_packfile(&[1], &[0], &[0; 6], ([0.0; 4], [1.0; 4]), None, &template[..100]).is_err());
}
