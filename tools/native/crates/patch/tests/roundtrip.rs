//! The writer against the corpus: decode a golden patch's `TerrainPatch` (and collision) with the fixed layout, write it again, and compare the instance and the whole file.
//! No corpus (another PC): the test says so and passes.

use jc3_patch::{adf, assemble, encode_physics, encode_terrain_patch, Bucket, MeshFields, Part, Skeleton, TerrainFields, Tex};
use std::path::PathBuf;

fn u32at(b: &[u8], at: usize) -> u32 {
    u32::from_le_bytes(b[at..at + 4].try_into().unwrap())
}

fn same(a: &[u8], b: &[u8], what: &str) {
    if a != b {
        let at = a.iter().zip(b).position(|(x, y)| x != y).unwrap_or(a.len().min(b.len()));
        panic!("{what}: {} bytes against {}, first difference at {at}", a.len(), b.len());
    }
}

fn goldens() -> Vec<PathBuf> {
    let root = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../../../../build/opt/oracle");
    let mut out = Vec::new();
    let Ok(sets) = std::fs::read_dir(&root) else { return out };
    let mut sets: Vec<_> = sets.flatten().map(|e| e.path()).collect();
    sets.sort();
    for s in sets {
        let g = s.join("golden2");
        let Ok(files) = std::fs::read_dir(&g) else { continue };
        let mut files: Vec<_> = files.flatten().map(|e| e.path()).filter(|p| p.extension().is_some_and(|x| x == "streampatch")).collect();
        files.sort();
        out.extend(files.into_iter().step_by(5));
    }
    out
}

struct Owned {
    prims: Vec<[f32; 4]>,
    buckets: Vec<Bucket>,
    qbuf: Vec<u16>,
}

fn arr(b: &[u8], hdr: usize) -> (usize, usize) {
    (u32at(b, hdr) as usize, u32at(b, hdr + 8) as usize)
}

fn tex<'a>(b: &'a [u8], at: usize, normal: bool) -> Tex<'a> {
    let (off, n) = arr(b, at + 16);
    Tex {
        width: u32at(b, at),
        height: u32at(b, at + 4),
        gpu: if normal { u32at(b, at + 8) } else { 0 },
        uncompressed: u32at(b, at + if normal { 12 } else { 8 }),
        data: &b[off..off + n],
    }
}

#[test]
fn golden_patches_are_written_again_byte_for_byte() {
    let files = goldens();
    if files.is_empty() {
        eprintln!("no corpus (build/opt/oracle/*/golden2): nothing to compare");
        return;
    }
    let mut physics_seen = 0;
    for path in &files {
        let file = std::fs::read(path).unwrap();
        let skel = Skeleton::parse(&file).unwrap();
        let n = skel.instances();
        let tp = adf::instance_data(&file, 2).unwrap();
        // decode the TerrainPatch with the fixed layout
        let (mesh_at, one) = arr(tp, 32);
        assert_eq!(one, 1);
        let f = |at: usize| f32::from_le_bytes(tp[mesh_at + at..mesh_at + at + 4].try_into().unwrap());
        let mut bbox = [0f32; 6];
        for (k, v) in bbox.iter_mut().enumerate() {
            *v = f(4 * k);
        }
        let (po, pn) = arr(tp, mesh_at + 24);
        let mut o = Owned { prims: Vec::new(), buckets: Vec::new(), qbuf: Vec::new() };
        for k in 0..pn {
            let r = |j: usize| f32::from_le_bytes(tp[po + 16 * k + 4 * j..po + 16 * k + 4 * j + 4].try_into().unwrap());
            o.prims.push([r(0), r(1), r(2), r(3)]);
        }
        let bytes = |hdr: usize| {
            let (off, n) = arr(tp, hdr);
            &tp[off..off + n]
        };
        let (bo, bn) = arr(tp, 336);
        for k in 0..bn {
            let s = &tp[bo + 18 * k..bo + 18 * k + 18];
            let h = |j: usize| i16::from_le_bytes(s[j..j + 2].try_into().unwrap());
            o.buckets.push(Bucket { start: h(0) as u16, count: h(2) as u16, lo: [h(4), h(6), h(8)], hi: [h(10), h(12), h(14)], handle: h(16) as u16 });
        }
        let (qo, qn) = arr(tp, 352);
        for k in 0..qn {
            o.qbuf.push(u16::from_le_bytes(tp[qo + 2 * k..qo + 2 * k + 2].try_into().unwrap()));
        }
        let fields = TerrainFields {
            source_checksum: tp[..32].try_into().unwrap(),
            mesh: MeshFields {
                bbox,
                prims: &o.prims,
                unc_index: u32at(tp, mesh_at + 40),
                unc_vertex: u32at(tp, mesh_at + 44),
                unc_vertex2: u32at(tp, mesh_at + 48),
                index_type_size: u32at(tp, mesh_at + 52),
                indices: bytes(mesh_at + 56),
                vertices: bytes(mesh_at + 72),
                vertices2: bytes(mesh_at + 88),
                unc_quad_infos: u32at(tp, mesh_at + 104),
                quad_infos: bytes(mesh_at + 112),
                unc_triangle_indices: u32at(tp, mesh_at + 128),
                triangle_indices: bytes(mesh_at + 136),
                unc_group_tri_indices: u32at(tp, mesh_at + 152),
                group_tri_indices: bytes(mesh_at + 160),
            },
            displacement: tex(tp, 48, false),
            normal: tex(tp, 80, true),
            triangle_map: tex(tp, 112, false),
            material_duplex: tex(tp, 144, false),
            color: tex(tp, 176, false),
            quality: tex(tp, 208, false),
            indirection: tex(tp, 240, false),
            ssdf_atlas: tex(tp, 272, false),
            baked_displacement: tex(tp, 304, false),
            buckets: &o.buckets,
            quad_buffer: &o.qbuf,
        };
        let again = encode_terrain_patch(&fields).unwrap();
        same(&again, tp, &format!("{}: TerrainPatch", path.display()));
        // the whole file: every instance from its parts
        let lod = u32at(adf::instance_data(&file, 1).unwrap(), 20);
        let mut parts: Vec<Part> = Vec::new();
        for i in 0..n {
            let d = adf::instance_data(&file, i).unwrap();
            let is_header = d.len() == 24 && (i % 2 == 1 || i == 0);
            if i == 0 {
                parts.push(Part::FileHeader { version: u32at(d, 0), dynamic: u32at(d, 8), px: u32at(d, 12) as i32, pz: u32at(d, 16) as i32, lod: u32at(d, 20) as i32 });
            } else if is_header && i % 2 == 1 {
                parts.push(Part::BlockHeader { version: u32at(d, 0), memory_type: u32at(d, 4), px: u32at(d, 12) as i32, pz: u32at(d, 16) as i32, lod: u32at(d, 20) as i32 });
            } else if i == 2 {
                parts.push(Part::Data(again.clone()));
            } else if i == 4 && lod == 9 {
                // physics: its compressed packfile and the unpacked size
                let (off, nn) = arr(d, 0);
                let again = encode_physics(&d[off..off + nn], u32at(d, 16)).unwrap();
                same(&again, d, &format!("{}: physics", path.display()));
                physics_seen += 1;
                parts.push(Part::Data(again));
            } else {
                parts.push(Part::Data(d.to_vec()));
            }
        }
        let whole = assemble(&skel, &parts).unwrap();
        assert!(whole == file, "{}: the file ({} bytes against {})", path.display(), whole.len(), file.len());
    }
    eprintln!("{} golden patches written again byte for byte, {} with collision", files.len(), physics_seen);
}
