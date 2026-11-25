//! The 64 vanilla ocean physics packfiles (extracted/ocean/unpacked/09_*/physics.bin) rebuilt from their own ids, leaf nodes, tree and boxes: byte for byte,
//! as `terrain_physics.selftest` does. No corpus on this PC: says so and passes.

mod common;

use jc3_buffers::collision::build_packfile;
use std::collections::HashMap;

struct Pack {
    base: usize,
    fix: HashMap<u32, u32>,
    objs: Vec<(u32, String)>,
}

fn u32at(d: &[u8], at: usize) -> u32 {
    u32::from_le_bytes(d[at..at + 4].try_into().unwrap())
}

impl Pack {
    fn new(d: &[u8]) -> Pack {
        let base = u32at(d, 0xC0 + 20) as usize;
        let (lf, gf, vf, ex) = (u32at(d, 0xC0 + 24) as usize, u32at(d, 0xC0 + 28) as usize, u32at(d, 0xC0 + 32) as usize, u32at(d, 0xC0 + 36) as usize);
        let mut objs = Vec::new();
        let mut q = base + vf;
        while q < (base + ex).min(d.len() - 11) {
            let (src, name) = (u32at(d, q), u32at(d, q + 8) as usize);
            if src == 0xFFFF_FFFF {
                break;
            }
            let end = d[0x100 + name..].iter().position(|&c| c == 0).unwrap() + 0x100 + name;
            objs.push((src, String::from_utf8_lossy(&d[0x100 + name..end]).into_owned()));
            q += 12;
        }
        let mut fix = HashMap::new();
        let mut q = base + lf;
        while q < base + gf {
            let (a, b) = (u32at(d, q), u32at(d, q + 4));
            if a == 0xFFFF_FFFF {
                break;
            }
            fix.insert(a, b);
            q += 8;
        }
        Pack { base, fix, objs }
    }

    fn obj(&self, cls: &str) -> Vec<u32> {
        self.objs.iter().filter(|(_, n)| n == cls).map(|(o, _)| *o).collect()
    }
}

fn f4(d: &[u8], at: usize) -> [f64; 4] {
    let mut v = [0.0; 4];
    for (i, x) in v.iter_mut().enumerate() {
        *x = f32::from_le_bytes(d[at + 4 * i..at + 4 * i + 4].try_into().unwrap()) as f64;
    }
    v
}

#[test]
fn the_vanilla_packfiles_are_rebuilt_byte_for_byte() {
    let dir = common::workspace().join("extracted/ocean/unpacked");
    let Ok(rd) = std::fs::read_dir(&dir) else {
        eprintln!("no extracted/ocean/unpacked: the vanilla packfiles are not compared on this PC");
        return;
    };
    let template = std::fs::read(dir.join("09_09_41/physics.bin")).unwrap();
    let mut names: Vec<_> = rd.filter_map(|e| e.ok()).map(|e| e.file_name().to_string_lossy().into_owned()).filter(|n| n.starts_with("09_")).collect();
    names.sort();
    let mut same = 0;
    let mut report = common::Report::default();
    let mut prims = 0usize;
    for n in &names {
        let d = std::fs::read(dir.join(n).join("physics.bin")).unwrap();
        let pf = Pack::new(&d);
        let p = pf.obj("SdfPrimitive");
        let ids: Vec<u32> = p.iter().map(|&o| u32at(&d, pf.base + o as usize + 0x38)).collect();
        let shape = pf.obj("hknpStaticCompoundShape")[0];
        let inst = pf.base + pf.fix[&(shape + 0x60)] as usize;
        let leaf: Vec<u32> = (0..p.len()).map(|k| u16::from_le_bytes(d[inst + k * 128 + 0x3C..inst + k * 128 + 0x3E].try_into().unwrap()) as u32).collect();
        let scs = pf.obj("hknpStaticCompoundShapeData")[0];
        let count = (u32at(&d, pf.base + scs as usize + 0x18) & 0x3FFF_FFFF) as usize;
        let (dom, nodes) = (pf.base + scs as usize + 0x20, pf.base + pf.fix[&(scs + 0x10)] as usize);
        let shp = pf.base + shape as usize + 0x80;
        let out = build_packfile(&ids, &leaf, &d[nodes..nodes + 6 * count], (f4(&d, dom), f4(&d, dom + 16)), Some((f4(&d, shp), f4(&d, shp + 16))), &template).unwrap();
        report.bytes(n, &out, &d);
        same += (out == d) as usize;
        prims += p.len();
    }
    eprintln!("{same} of {} vanilla physics packfiles rebuilt byte for byte ({prims} primitives)", names.len());
    assert!(names.len() >= 64 || names.is_empty(), "expected the 64 LOD 9 ocean packfiles, found {}", names.len());
    report.finish("vanilla packfiles", names.len());
}
