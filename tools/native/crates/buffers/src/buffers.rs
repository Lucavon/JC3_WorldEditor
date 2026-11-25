//! The six patch buffers, the cull buckets and the bounding box, from a [`Layout`] and the per-quad results of the loop (`write_mesh` / `build_patch` after
//! their per-quad loop). The buffers are the bytes `terrain_edit.set_buffer` compresses with zlib level 9.

use crate::layout::Layout;
use crate::Params;
use jc3_core::{KernelError, QuadInfoRaw, VertexRaw, VertexRef};
use std::collections::HashMap;

/// What the per-quad loop leaves for quad `k` (RS-3): the packed bounding-sphere word of `QuadInfos` and the floors and ceilings of the texels' box
/// (`qboxes`: floor of the minimum on X, Y, Z, then ceiling of the maximum).
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct QuadOut {
    pub sphere: u32,
    pub qbox: [i64; 6],
}

/// The loop's results for a patch: per quad (index `k` of the control mesh) and the lowest and highest texel height.
pub struct PatchOut<'a> {
    pub quads: &'a [QuadOut],
    pub ylo: f64,
    pub yhi: f64,
}

/// `CullBuckets[i]`: `Start`, `Count`, `AABBMin`, `AABBMax` (`BFBCOcludeeHandle` is always 0xFFFF).
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Bucket {
    pub start: u32,
    pub count: u32,
    pub lo: [i64; 3],
    pub hi: [i64; 3],
}

/// The `Uncompressed*Size` fields of the mesh.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Sizes {
    pub index_type_size: u32,
    pub index: usize,
    pub vertex: usize,
    pub vertex2: usize,
    pub quad_infos: usize,
    pub triangle_indices: usize,
    pub group_tri_indices: usize,
}

#[derive(Clone, Debug)]
pub struct Buffers {
    pub indices: Vec<u16>,
    pub vertices: Vec<VertexRef>,
    pub vertices2: Vec<VertexRaw>,
    pub quad_infos: Vec<QuadInfoRaw>,
    pub triangle_indices: Vec<u32>,
    pub group_tri_indices: Vec<u8>,
    /// The engine triangle id of each triangle: `rank << 8 | local`. For `build_collision`.
    pub tri_ids: Vec<u32>,
    /// `TerrainMesh.BoundingBox`: min X, min Y, min Z, max X, max Y, max Z.
    pub bounding_box: [f64; 6],
    pub buckets: Vec<Bucket>,
    /// `CullingInfo.QuadBuffer`: the ranks of each bucket's quads, bucket by bucket.
    pub quad_buffer: Vec<u32>,
}

/// The names of the six buffers in the order `compressed()` returns them.
pub const NAMES: [&str; 6] = ["Indices", "Vertices", "Vertices2", "QuadInfos", "TriangleIndices", "GroupTriIndices"];

impl Buffers {
    /// The six buffers as bytes (little endian), in `NAMES` order.
    pub fn raw(&self) -> [Vec<u8>; 6] {
        [
            bytemuck::cast_slice(&self.indices).to_vec(),
            bytemuck::cast_slice(&self.vertices).to_vec(),
            bytemuck::cast_slice(&self.vertices2).to_vec(),
            bytemuck::cast_slice(&self.quad_infos).to_vec(),
            bytemuck::cast_slice(&self.triangle_indices).to_vec(),
            self.group_tri_indices.clone(),
        ]
    }

    /// `zlib.compress(buffer, 9)` of each, what the A[uint8] arrays hold (through `jc3_core::zlib`).
    pub fn compressed(&self) -> [Vec<u8>; 6] {
        let mut out: [Vec<u8>; 6] = Default::default();
        for (o, b) in out.iter_mut().zip(self.raw()) {
            jc3_core::zlib::compress(&b, 9, o);
        }
        out
    }

    pub fn sizes(&self) -> Sizes {
        Sizes {
            index_type_size: 2,
            index: self.indices.len() * 2,
            vertex: self.vertices.len() * 8,
            vertex2: self.vertices2.len() * 12,
            quad_infos: self.quad_infos.len() * 24,
            triangle_indices: self.triangle_indices.len() * 4,
            group_tri_indices: self.group_tri_indices.len(),
        }
    }
}

fn refuse(m: impl Into<String>) -> KernelError {
    KernelError::Refused(format!("buffers: {}", m.into()))
}

/// A bucket key: the quad's cell at the current level, or its own rank when it has none (`("q", r)` in the Python).
#[derive(Clone, Copy, PartialEq, Eq, Hash)]
enum Key {
    Cell(i32, i32, i32),
    Own(u32),
}

/// `write_mesh` / `build_patch` from the end of their per-quad loop on. Refusals: a Vertices2 or Vertices index that does not fit 16 bits (the assert of the
/// Python), more cull buckets than the vanilla limit at LOD 9, a loop result that is missing.
pub fn assemble(l: &Layout, out: &PatchOut, p: &Params) -> Result<Buffers, KernelError> {
    let nq = l.nq;
    if out.quads.len() != nq {
        return Err(KernelError::BadInput(format!("buffers: {} quad results for {nq} quads", out.quads.len())));
    }
    let ntri = l.ntri();
    let nrec_total: usize = l.vrefs.iter().map(|v| v.len()).sum();
    if nrec_total > 65535 || l.verts2.len() > 65535 {
        return Err(refuse(format!("{nrec_total} vertex records and {} vertices do not fit 16 bits", l.verts2.len())));
    }
    let mut vertices: Vec<VertexRef> = Vec::with_capacity(nrec_total);
    let mut indices: Vec<u16> = Vec::with_capacity(6 * nq);
    let mut gti = vec![0u8; ntri];
    let mut tri_ids: Vec<u32> = Vec::with_capacity(ntri);
    let mut quad_infos: Vec<QuadInfoRaw> = Vec::with_capacity(nq);
    let mut nrec = 0u32;
    for (r, &k) in l.order.iter().enumerate() {
        let k = k as usize;
        vertices.extend_from_slice(&l.vrefs[k]);
        let t0 = l.tstart[r] as usize;
        let base = l.local[k].1;
        if let Some(f) = &l.fan[k] {
            let m = f.recs.len();
            for j in 0..m {
                let (ib, ic) = (f.recs[j], f.recs[(j + 1) % m]);
                indices.extend_from_slice(&[(nrec + f.ctr) as u16, (nrec + ib) as u16, (nrec + ic) as u16]);
                gti[t0 + j] = (base + j as u32) as u8;
            }
        } else {
            indices.extend_from_slice(&[nrec, nrec + 2, nrec + 3, nrec, nrec + 3, nrec + 1].map(|v| v as u16));
            gti[t0] = base as u8;
            gti[t0 + 1] = (base + 1) as u8;
        }
        tri_ids.extend((0..l.ntri_q[k]).map(|j| (r as u32) << 8 | j));
        nrec += l.vrefs[k].len() as u32;
        let sg = l.tile[k] as u32 - 1;
        let (s, t) = (l.place[k][0], l.place[k][1]);
        quad_infos.push(QuadInfoRaw {
            start_count: l.tstart[r] | l.ntri_q[k] << 24,
            group_start: l.gstart[l.local[k].0 as usize],
            s0: s as u16,
            t0: t as u16,
            s1: (s + sg) as u16,
            t1: (t + sg) as u16,
            sphere: out.quads[k].sphere,
            metric: l.metrics[k] as f32,
        });
    }
    let triangle_indices = l.ti.clone();

    // Cull buckets: one quad each (vanilla land p50) while that fits the limit, else the coarser keys of the quads.
    let deepest = l.cells.iter().map(|c| c.len()).max().unwrap_or(0).max(1);
    let mut level = 0usize;
    let keyed: Vec<Vec<u32>> = loop {
        let mut map: HashMap<Key, Vec<u32>> = HashMap::new();
        for (r, &k) in l.order.iter().enumerate() {
            let cells = &l.cells[k as usize];
            let key = if cells.is_empty() {
                Key::Own(r as u32)
            } else {
                let c = cells[level.min(cells.len() - 1)];
                Key::Cell(c.0, c.1, c.2)
            };
            map.entry(key).or_default().push(r as u32);
        }
        if map.len() <= p.limit_buckets || level >= deepest {
            break map.into_values().collect();
        }
        level += 1;
    };
    let mut keyed = keyed;
    keyed.sort_by_key(|v| v[0]);
    if l.limits && keyed.len() > p.limit_buckets {
        return Err(refuse(format!("{} buckets exceed the vanilla limit {}", keyed.len(), p.limit_buckets)));
    }
    let mut buckets = Vec::with_capacity(keyed.len());
    let mut quad_buffer: Vec<u32> = Vec::with_capacity(nq);
    let mut start = 0u32;
    for ranks in &keyed {
        let mut lo = [i64::MAX; 3];
        let mut hi = [i64::MIN; 3];
        for &r in ranks {
            let b = &out.quads[l.order[r as usize] as usize].qbox;
            for a in 0..3 {
                lo[a] = lo[a].min(b[a]);
                hi[a] = hi[a].max(b[3 + a]);
            }
        }
        buckets.push(Bucket { start, count: ranks.len() as u32, lo, hi });
        quad_buffer.extend_from_slice(ranks);
        start += ranks.len() as u32;
    }

    // BoundingBox: the patch's box plus a skirt, clipped to the world; Y rounded outward to 32 m.
    let [wx0, wz0, wx1, wz1] = p.world_box;
    let maxf = |a: f64, b: f64| if b > a { b } else { a }; // Python max(a, b): the first one on a tie
    let minf = |a: f64, b: f64| if b < a { b } else { a };
    let bounding_box = [
        maxf(wx0, l.ox - p.skirt),
        ((out.ylo / 32.0).floor() as i64 * 32) as f64,
        maxf(wz0, l.oz - p.skirt),
        minf(wx1, l.ox + l.size + p.skirt),
        ((out.yhi / 32.0).ceil() as i64 * 32) as f64,
        minf(wz1, l.oz + l.size + p.skirt),
    ];
    Ok(Buffers { indices, vertices, vertices2: l.verts2.clone(), quad_infos, triangle_indices, group_tri_indices: gti, tri_ids, bounding_box, buckets, quad_buffer })
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::layout::plan_adaptive;
    use jc3_core::{ControlMesh, ControlQuad, ControlVertex};

    /// `n` quads of tile 3 on a row-by-row lattice, each with the given cell keys.
    fn mesh(n: usize, cells: impl Fn(usize) -> Vec<(i32, i32, i32)>) -> ControlMesh {
        let mut cm = ControlMesh { lod: 9, size: 512.0, ox: -128.0, oz: -128.0, ..Default::default() };
        for k in 0..n {
            let (bx, bz) = ((k % 50) as i32 * 1200, (k / 50) as i32 * 1200);
            let first = cm.verts.len() as u32;
            for (dx, dz) in [(0, 0), (1000, 0), (0, 1000), (1000, 1000)] {
                cm.verts.push(ControlVertex { xr: bx + dx, yr: 3000, zr: bz + dz, dir: [0, 127, 0] });
            }
            cm.quads.push(ControlQuad { v: [first, first + 1, first + 2, first + 3], tile: 3, cells: cells(k), leaf: (0, 0, 0), param: [[0.0; 2]; 4] });
            cm.groups.push((k as u32, None));
        }
        cm
    }

    fn out(n: usize) -> Vec<QuadOut> {
        (0..n).map(|k| QuadOut { sphere: 0, qbox: [k as i64, 0, 0, k as i64 + 1, 1, 1] }).collect()
    }

    #[test]
    fn more_buckets_than_the_vanilla_limit_are_refused_at_lod_9() {
        let p = Params::reference([-16384.0, -16384.0, 16384.0, 16384.0]);
        let cm = mesh(1100, |_| Vec::new());
        let l = plan_adaptive(&cm, &vec![Vec::new(); 1100], &p).unwrap();
        let e = assemble(&l, &PatchOut { quads: &out(1100), ylo: 0.0, yhi: 1.0 }, &p).unwrap_err();
        assert!(matches!(&e, KernelError::Refused(m) if m.contains("buckets exceed")), "{e}");
        // the same patch at another LOD has no limit
        let mut cm10 = cm.clone();
        cm10.lod = 10;
        let l = plan_adaptive(&cm10, &vec![Vec::new(); 1100], &p).unwrap();
        assert_eq!(assemble(&l, &PatchOut { quads: &out(1100), ylo: 0.0, yhi: 1.0 }, &p).unwrap().buckets.len(), 1100);
    }

    #[test]
    fn coarser_keys_are_used_while_the_buckets_do_not_fit() {
        let p = Params::reference([-16384.0, -16384.0, 16384.0, 16384.0]);
        // 1100 quads: their own 2-cell keys are all different, the 8-cell keys are 11 groups of 100 quads
        let cm = mesh(1100, |k| vec![(k as i32, 0, 2), (k as i32 / 100, 0, 8)]);
        let l = plan_adaptive(&cm, &vec![Vec::new(); 1100], &p).unwrap();
        let b = assemble(&l, &PatchOut { quads: &out(1100), ylo: 0.0, yhi: 1.0 }, &p).unwrap();
        assert_eq!(b.buckets.len(), 11);
        assert_eq!(b.buckets.iter().map(|b| b.count).sum::<u32>(), 1100);
        assert_eq!(b.buckets[1].start, b.buckets[0].count);
        assert_eq!(b.quad_buffer.len(), 1100);
    }

    #[test]
    fn a_vertex_index_over_16_bits_is_refused() {
        let p = Params::reference([-16384.0, -16384.0, 16384.0, 16384.0]);
        let mut cm = mesh(10, |k| vec![(k as i32, 0, 2)]);
        cm.verts.resize(70000, ControlVertex { xr: 0, yr: 0, zr: 0, dir: [0, 127, 0] });
        let l = plan_adaptive(&cm, &vec![Vec::new(); 10], &p).unwrap();
        assert!(matches!(assemble(&l, &PatchOut { quads: &out(10), ylo: 0.0, yhi: 1.0 }, &p), Err(KernelError::Refused(_))));
    }

    #[test]
    fn a_missing_quad_result_is_a_bad_input() {
        let p = Params::reference([-16384.0, -16384.0, 16384.0, 16384.0]);
        let cm = mesh(10, |k| vec![(k as i32, 0, 2)]);
        let l = plan_adaptive(&cm, &vec![Vec::new(); 10], &p).unwrap();
        assert!(matches!(assemble(&l, &PatchOut { quads: &out(9), ylo: 0.0, yhi: 1.0 }, &p), Err(KernelError::BadInput(_))));
    }
}
