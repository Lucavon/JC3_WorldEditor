//! Mesh to tile: `navmesh_gen.make_tile` and `assemble` (faces wound and connected like vanilla, clusters, the cluster graph, the face tree).
//!
//! Every `sum` and `math.dist` of the Python is `pyfloat`'s (CPython's compensated sum, its `vector_norm`): the vertex lists are Python floats,
//! so those are the exact-float paths.

use crate::facetree::{build_face_tree, Box3};
use crate::pyfloat::{dist3, f32r, float_to_half, py_sum};
use crate::tile::*;
use jc3_core::KernelError;
use std::collections::HashMap;
use std::hash::{BuildHasherDefault, Hasher};

/// A small multiplicative hasher: the keys are pairs of small integers, SipHash would cost more than the rest of the loop.
#[derive(Default)]
pub struct Fx(u64);

impl Hasher for Fx {
    fn finish(&self) -> u64 {
        self.0
    }
    fn write(&mut self, bytes: &[u8]) {
        for &b in bytes {
            self.0 = (self.0.rotate_left(5) ^ b as u64).wrapping_mul(0x517c_c1b7_2722_0a95);
        }
    }
    fn write_u32(&mut self, v: u32) {
        self.0 = (self.0.rotate_left(5) ^ v as u64).wrapping_mul(0x517c_c1b7_2722_0a95);
    }
    fn write_u64(&mut self, v: u64) {
        self.0 = (self.0.rotate_left(5) ^ v).wrapping_mul(0x517c_c1b7_2722_0a95);
    }
    fn write_i32(&mut self, v: i32) {
        self.write_u32(v as u32);
    }
    fn write_usize(&mut self, v: usize) {
        self.write_u64(v as u64);
    }
}

pub type FxMap<K, V> = HashMap<K, V, BuildHasherDefault<Fx>>;

/// Polygons as flat vertex index lists.
#[derive(Clone, Debug, Default, PartialEq)]
pub struct PolyList {
    pub start: Vec<u32>,
    pub idx: Vec<u32>,
}

impl PolyList {
    pub fn new() -> Self {
        PolyList { start: vec![0], idx: Vec::new() }
    }

    pub fn len(&self) -> usize {
        self.start.len().saturating_sub(1)
    }

    pub fn is_empty(&self) -> bool {
        self.len() == 0
    }

    pub fn push(&mut self, p: &[u32]) {
        if self.start.is_empty() {
            self.start.push(0);
        }
        self.idx.extend_from_slice(p);
        self.start.push(self.idx.len() as u32);
    }

    pub fn get(&self, i: usize) -> &[u32] {
        &self.idx[self.start[i] as usize..self.start[i + 1] as usize]
    }

    pub fn iter(&self) -> impl Iterator<Item = &[u32]> {
        (0..self.len()).map(move |i| self.get(i))
    }
}

/// `navmesh_gen.polygon_area_xz`: shoelace sum(x_i z_i+1 - x_i+1 z_i) / 2, with CPython's sum.
#[inline]
pub fn polygon_area_xz(pts: &[[f64; 3]]) -> f64 {
    let n = pts.len();
    py_sum((0..n).map(|k| pts[k][0] * pts[(k + 1) % n][2] - pts[(k + 1) % n][0] * pts[k][2])) / 2.0
}

fn range_err(what: &str) -> KernelError {
    KernelError::Refused(format!("navmesh: {what} does not fit the tile format"))
}

/// `navmesh_gen.make_tile`: tile from world-space vertices and faces (any winding). `quad_of[fi]` is the grid quad a face came from; clusters are the
/// connected faces within one block of `cluster` x `cluster` quads. `neighbours`: tiles that exist next to this one. `extra`: a parsed vanilla tile whose
/// mesh and graph are appended unchanged (the `_tile_write` merge).
#[allow(clippy::too_many_arguments)]
pub fn make_tile(
    x: i32,
    z: i32,
    verts: &[[f64; 3]],
    polys: &PolyList,
    quad_of: &[(i32, i32)],
    cluster: i32,
    neighbours: &[(i32, i32)],
    extra: Option<&Tile>,
) -> Result<Tile, KernelError> {
    let verts: Vec<[f64; 3]> = verts.iter().map(|v| [f32r(v[0]), f32r(v[1]), f32r(v[2])]).collect();
    let nf = polys.len();
    let mut faces: Vec<(i32, i32)> = Vec::with_capacity(nf);
    let mut edges: Vec<(i32, i32, u32, u32)> = Vec::with_capacity(polys.idx.len());
    let mut owner: FxMap<(u32, u32), u32> = FxMap::default();
    owner.reserve(polys.idx.len());
    let mut pts: Vec<[f64; 3]> = Vec::new();
    let mut rev: Vec<u32> = Vec::new();
    for fi in 0..nf {
        let p = polys.get(fi);
        pts.clear();
        pts.extend(p.iter().map(|&i| verts[i as usize]));
        let p: &[u32] = if polygon_area_xz(&pts) > 0.0 {
            rev.clear();
            rev.extend(p.iter().rev());
            &rev
        } else {
            p
        };
        let start = edges.len();
        for k in 0..p.len() {
            let (a, b) = (p[k], p[(k + 1) % p.len()]);
            owner.insert((a, b), edges.len() as u32);
            edges.push((a as i32, b as i32, NONE, NONE));
        }
        faces.push((start as i32, p.len() as i32));
    }
    let mut edge_face = Vec::with_capacity(edges.len());
    for (fi, &(_, n)) in faces.iter().enumerate() {
        edge_face.extend(std::iter::repeat(fi as u32).take(n as usize));
    }
    for e in edges.iter_mut() {
        if let Some(&o) = owner.get(&(e.1 as u32, e.0 as u32)) {
            e.2 = o;
            e.3 = edge_face[o as usize];
        }
    }
    // clusters: connected components within blocks
    let key = |fi: usize| (quad_of[fi].0.div_euclid(cluster), quad_of[fi].1.div_euclid(cluster));
    let mut cl = vec![-1i32; nf];
    let mut nclusters = 0i32;
    let mut stack: Vec<usize> = Vec::new();
    for fi in 0..nf {
        if cl[fi] >= 0 {
            continue;
        }
        let k = key(fi);
        stack.clear();
        stack.push(fi);
        cl[fi] = nclusters;
        while let Some(f) = stack.pop() {
            let (s, n) = faces[f];
            for e in &edges[s as usize..(s + n) as usize] {
                if e.3 != NONE {
                    let g = e.3 as usize;
                    if cl[g] < 0 && key(g) == k {
                        cl[g] = nclusters;
                        stack.push(g);
                    }
                }
            }
        }
        nclusters += 1;
    }
    let face_data = vec![0i32; nf];
    assemble(x, z, &verts, &faces, &edges, &cl, nclusters, &face_data, neighbours, extra)
}

fn min_first(v: impl Iterator<Item = f64>) -> f64 {
    let mut it = v;
    let mut m = it.next().unwrap();
    for x in it {
        if x < m {
            m = x;
        }
    }
    m
}

fn max_first(v: impl Iterator<Item = f64>) -> f64 {
    let mut it = v;
    let mut m = it.next().unwrap();
    for x in it {
        if x > m {
            m = x;
        }
    }
    m
}

/// `navmesh_gen.assemble`: build the tile. `edges` are (a, b, opposite edge, opposite face).
#[allow(clippy::too_many_arguments)]
pub fn assemble(
    x: i32,
    z: i32,
    verts: &[[f64; 3]],
    faces: &[(i32, i32)],
    edges: &[(i32, i32, u32, u32)],
    cl: &[i32],
    nclusters: i32,
    face_data: &[i32],
    neighbours: &[(i32, i32)],
    extra: Option<&Tile>,
) -> Result<Tile, KernelError> {
    let mut f_out: Vec<Face> = Vec::with_capacity(faces.len());
    for (fi, &(s, n)) in faces.iter().enumerate() {
        let c = i16::try_from(cl[fi]).map_err(|_| range_err("a cluster index"))?;
        f_out.push(Face { start_edge: s, start_user_edge: -1, num_edges: n as i16, num_user_edges: 0, cluster: c, pad: FACE_PAD });
    }
    let mut e_out: Vec<Edge> = edges.iter().map(|&(a, b, oe, of)| Edge { a, b, opp_edge: oe, opp_face: of, flags: EDGE_ORIGINAL, pad: 0, cost: 0 }).collect();
    let mut v_out: Vec<[f32; 4]> = verts.iter().map(|v| [v[0] as f32, v[1] as f32, v[2] as f32, 0.0]).collect();
    let mut fd: Vec<i32> = face_data.to_vec();

    // cluster graph
    let mut members: Vec<Vec<u32>> = vec![Vec::new(); nclusters as usize];
    for (fi, &c) in cl.iter().enumerate() {
        members[c as usize].push(fi as u32);
    }
    let centroid = |fi: usize| -> [f64; 3] {
        let (s, n) = faces[fi];
        let pts: Vec<[f64; 3]> = (0..n).map(|k| verts[edges[(s + k) as usize].0 as usize]).collect();
        let nf = n as f64;
        [py_sum(pts.iter().map(|p| p[0])) / nf, py_sum(pts.iter().map(|p| p[1])) / nf, py_sum(pts.iter().map(|p| p[2])) / nf]
    };
    let mut pos: Vec<[f32; 4]> = Vec::with_capacity(nclusters as usize);
    let mut pos_d: Vec<[f64; 3]> = Vec::with_capacity(nclusters as usize);
    for c in 0..nclusters as usize {
        let cs: Vec<[f64; 3]> = members[c].iter().map(|&f| centroid(f as usize)).collect();
        let k = cs.len() as f64;
        let mean = [py_sum(cs.iter().map(|v| v[0])) / k, py_sum(cs.iter().map(|v| v[1])) / k, py_sum(cs.iter().map(|v| v[2])) / k];
        // min(cs, key=dist): the first of equal distances
        let (mut best, mut bd) = (0usize, dist3(cs[0], mean));
        for (i, v) in cs.iter().enumerate().skip(1) {
            let d = dist3(*v, mean);
            if d < bd {
                bd = d;
                best = i;
            }
        }
        let p = [f32r(cs[best][0]), f32r(cs[best][1]), f32r(cs[best][2])];
        pos_d.push(p);
        pos.push([p[0] as f32, p[1] as f32, p[2] as f32, 0.0]);
    }
    let mut adj: Vec<Vec<u32>> = vec![Vec::new(); nclusters as usize];
    for (fi, &(s, n)) in faces.iter().enumerate() {
        for e in &edges[s as usize..(s + n) as usize] {
            if e.3 != NONE && cl[e.3 as usize] != cl[fi] {
                adj[cl[fi] as usize].push(cl[e.3 as usize] as u32);
            }
        }
    }
    for a in adj.iter_mut() {
        a.sort_unstable();
        a.dedup();
    }
    let mut nodes: Vec<(i32, i32)> = Vec::with_capacity(nclusters as usize);
    let mut gedges: Vec<(u16, u16, u32)> = Vec::new();
    for c in 0..nclusters as usize {
        nodes.push((gedges.len() as i32, adj[c].len() as i32));
        for &t in &adj[c] {
            gedges.push((float_to_half(dist3(pos_d[c], pos_d[t as usize])), 0, t));
        }
    }
    if let Some(van) = extra {
        let vg = van.graph.as_ref().ok_or_else(|| KernelError::BadInput("the vanilla tile has no graph".into()))?;
        let (v0, e0, f0, c0, n0) = (v_out.len() as i32, e_out.len() as i32, f_out.len() as i32, nclusters, nodes.len() as i32);
        let off = |v: u32, o: i32| if v == NONE { v } else { (v as i64 + o as i64) as u32 };
        v_out.extend_from_slice(&van.mesh.vertices);
        e_out.extend(van.mesh.edges.iter().map(|e| Edge {
            a: e.a + v0,
            b: e.b + v0,
            opp_edge: off(e.opp_edge, e0),
            opp_face: off(e.opp_face, f0),
            flags: e.flags,
            pad: e.pad,
            cost: e.cost,
        }));
        for f in &van.mesh.faces {
            let c = i16::try_from(f.cluster as i32 + c0).map_err(|_| range_err("a cluster index"))?;
            f_out.push(Face {
                start_edge: f.start_edge + e0,
                start_user_edge: f.start_user_edge,
                num_edges: f.num_edges,
                num_user_edges: f.num_user_edges,
                cluster: c,
                pad: f.pad,
            });
        }
        fd.extend_from_slice(&van.mesh.face_data);
        pos.extend_from_slice(&vg.positions);
        let ge0 = gedges.len() as i32;
        nodes.extend(vg.nodes.iter().map(|&(s, n)| (s + ge0, n)));
        gedges.extend(vg.edges.iter().map(|&(cst, fl, t)| (cst, fl, t + n0 as u32)));
    }
    let uid = tile_uid(x, z);
    let sets: Vec<StreamingSet> = neighbours.iter().map(|&(a, b)| StreamingSet { this: uid, opp: tile_uid(a, b), ..Default::default() }).collect();
    let vd = |i: usize, c: usize| v_out[i][c] as f64;
    let nv = v_out.len();
    let lo = [min_first((0..nv).map(|i| vd(i, 0))), min_first((0..nv).map(|i| vd(i, 1))), min_first((0..nv).map(|i| vd(i, 2)))];
    let hi = [max_first((0..nv).map(|i| vd(i, 0))), max_first((0..nv).map(|i| vd(i, 1))), max_first((0..nv).map(|i| vd(i, 2)))];
    let mut boxes: Vec<Box3> = Vec::with_capacity(f_out.len());
    for f in &f_out {
        let (s, n) = (f.start_edge as usize, f.num_edges as usize);
        let mut b: Box3 = ([0.0; 3], [0.0; 3]);
        for c in 0..3 {
            b.0[c] = min_first((0..n).map(|k| vd(e_out[s + k].a as usize, c)));
            b.1[c] = max_first((0..n).map(|k| vd(e_out[s + k].a as usize, c)));
        }
        boxes.push(b);
    }
    let aabb = [
        f32r(lo[0] - 0.05) as f32,
        f32r(lo[1] - 0.05) as f32,
        f32r(lo[2] - 0.05) as f32,
        f32r(-0.05) as f32,
        f32r(hi[0] + 0.05) as f32,
        f32r(hi[1] + 0.05) as f32,
        f32r(hi[2] + 0.05) as f32,
        f32r(0.05) as f32,
    ];
    let ne = e_out.len();
    let mesh = Mesh {
        faces: f_out,
        edges: e_out,
        vertices: v_out,
        streaming_sets: sets.clone(),
        face_data: fd,
        edge_data: vec![0; ne],
        face_stride: 1,
        edge_stride: 1,
        flags: 0,
        aabb,
        erosion_radius: 0.0,
        user_data: uid as u64,
    };
    let graph = Graph { positions: pos, nodes, edges: gedges, node_data: Vec::new(), edge_data: Vec::new(), node_stride: 0, edge_stride: 0, streaming_sets: sets };
    let nodes_b = build_face_tree(&boxes, &(lo, hi));
    let tree = Tree { nodes: nodes_b, domain: [lo[0] as f32, lo[1] as f32, lo[2] as f32, 0.0, hi[0] as f32, hi[1] as f32, hi[2] as f32, 0.0], should_delete: 0 };
    Ok(Tile { mesh, graph: Some(graph), tree })
}
