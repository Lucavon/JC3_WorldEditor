//! A navmesh tile (`ai/tiles/X_Z.navmeshc`, a Havok 2014.1 packfile): the model, `parse` and `build`. A port of tools/re/navmesh.py, whose writer
//! rebuilds all 1,366 vanilla tiles byte for byte (`tests/vanilla_roundtrip.rs` does the same from Rust).
//!
//! Layouts are the May-2016 PDB's (tools/re/pdb_types.py). The order of everything the writer emits (padding 0x7F, fixup tables in emission order)
//! is part of the contract: don't tidy it.

use jc3_core::KernelError;
use std::collections::HashMap;

pub const TILE: f64 = 512.0;
pub const WORLD0: f64 = -16384.0;
pub const NONE: u32 = 0xFFFF_FFFF;
pub const EDGE_ORIGINAL: u8 = 4;
pub const FACE_PAD: u16 = 0xCDCD;

#[derive(Clone, Copy, Debug, PartialEq)]
pub struct Face {
    pub start_edge: i32,
    pub start_user_edge: i32,
    pub num_edges: i16,
    pub num_user_edges: i16,
    pub cluster: i16,
    pub pad: u16,
}

#[derive(Clone, Copy, Debug, PartialEq)]
pub struct Edge {
    pub a: i32,
    pub b: i32,
    pub opp_edge: u32,
    pub opp_face: u32,
    pub flags: u8,
    pub pad: u8,
    pub cost: u16,
}

#[derive(Clone, Debug, PartialEq, Default)]
pub struct StreamingSet {
    pub this: u32,
    pub opp: u32,
    pub mesh: Vec<[i32; 4]>,
    /// hkaiStreamingSet::GraphConnection: i32, i32, u32, u16 (+ 2 bytes padding).
    pub graph: Vec<(i32, i32, u32, u16)>,
    pub volume: Vec<(i32, i32)>,
}

#[derive(Clone, Debug, PartialEq)]
pub struct Mesh {
    pub faces: Vec<Face>,
    pub edges: Vec<Edge>,
    pub vertices: Vec<[f32; 4]>,
    pub streaming_sets: Vec<StreamingSet>,
    pub face_data: Vec<i32>,
    pub edge_data: Vec<i32>,
    pub face_stride: i32,
    pub edge_stride: i32,
    pub flags: u8,
    pub aabb: [f32; 8],
    pub erosion_radius: f32,
    pub user_data: u64,
}

#[derive(Clone, Debug, PartialEq)]
pub struct Graph {
    pub positions: Vec<[f32; 4]>,
    /// (start edge index, edge count)
    pub nodes: Vec<(i32, i32)>,
    /// (cost as a bfloat16 raw, flags, target node)
    pub edges: Vec<(u16, u16, u32)>,
    pub node_data: Vec<u32>,
    pub edge_data: Vec<u32>,
    pub node_stride: i32,
    pub edge_stride: i32,
    pub streaming_sets: Vec<StreamingSet>,
}

#[derive(Clone, Debug, PartialEq)]
pub struct Tree {
    pub nodes: Vec<u8>,
    pub domain: [f32; 8],
    pub should_delete: u8,
}

#[derive(Clone, Debug, PartialEq)]
pub struct Tile {
    pub mesh: Mesh,
    pub graph: Option<Graph>,
    pub tree: Tree,
}

// ---------------------------------------------------------------- uid

fn rot(x: u32, k: u32) -> u32 {
    x.rotate_left(k)
}

/// `hash_names.hashlittle` (Bob Jenkins' lookup3, little-endian, initval 0).
pub fn hashlittle(data: &[u8]) -> u32 {
    let mut length = data.len();
    let init = 0xdeadbeefu32.wrapping_add(length as u32);
    let (mut a, mut b, mut c) = (init, init, init);
    let w = |d: &[u8], i: usize| u32::from_le_bytes(d[i..i + 4].try_into().unwrap());
    let mut i = 0;
    while length > 12 {
        a = a.wrapping_add(w(data, i));
        b = b.wrapping_add(w(data, i + 4));
        c = c.wrapping_add(w(data, i + 8));
        a = a.wrapping_sub(c);
        a ^= rot(c, 4);
        c = c.wrapping_add(b);
        b = b.wrapping_sub(a);
        b ^= rot(a, 6);
        a = a.wrapping_add(c);
        c = c.wrapping_sub(b);
        c ^= rot(b, 8);
        b = b.wrapping_add(a);
        a = a.wrapping_sub(c);
        a ^= rot(c, 16);
        c = c.wrapping_add(b);
        b = b.wrapping_sub(a);
        b ^= rot(a, 19);
        a = a.wrapping_add(c);
        c = c.wrapping_sub(b);
        c ^= rot(b, 4);
        b = b.wrapping_add(a);
        length -= 12;
        i += 12;
    }
    if length == 0 {
        return c;
    }
    let mut tail = [0u8; 24];
    tail[..data.len() - i].copy_from_slice(&data[i..]);
    if length > 8 {
        c = c.wrapping_add(w(&tail, 8));
    }
    if length > 4 {
        b = b.wrapping_add(w(&tail, 4));
    }
    a = a.wrapping_add(w(&tail, 0));
    c ^= b;
    c = c.wrapping_sub(rot(b, 14));
    a ^= c;
    a = a.wrapping_sub(rot(c, 11));
    b ^= a;
    b = b.wrapping_sub(rot(a, 25));
    c ^= b;
    c = c.wrapping_sub(rot(b, 16));
    a ^= c;
    a = a.wrapping_sub(rot(c, 4));
    b ^= a;
    b = b.wrapping_sub(rot(a, 14));
    c ^= b;
    c.wrapping_sub(rot(b, 24))
}

/// `navmesh.tile_uid`: the section UID `hashlittle("ai/tiles/X_Z")`.
pub fn tile_uid(x: i32, z: i32) -> u32 {
    hashlittle(format!("ai/tiles/{x}_{z}").as_bytes())
}

/// `navmesh._origin`: the tile grid's origin.
pub fn tile_bounds(x: i32, z: i32, origin: (f64, f64)) -> (f64, f64, f64, f64) {
    let (ox, oz) = origin;
    (ox + x as f64 * TILE, oz + z as f64 * TILE, ox + (x + 1) as f64 * TILE, oz + (z + 1) as f64 * TILE)
}

// ---------------------------------------------------------------- writer

const CLASSES: [&str; 9] = [
    "hkClass",
    "hkClassMember",
    "hkClassEnum",
    "hkClassEnumItem",
    "hkRootLevelContainer",
    "hkaiNavMesh",
    "hkaiDirectedGraphExplicitCost",
    "hkcdStaticAabbTree",
    "hkcdStaticTreeDefaultTreeStorage6",
];
const SIGS: [u32; 9] = [0x33d42383, 0xb0efa719, 0x8a3609cf, 0xce6f8a6c, 0x2772c11e, 0x6d493bdb, 0x2f02d92c, 0x99e8d0cb, 0x33735476];

fn put_u32(b: &mut [u8], at: usize, v: u32) {
    b[at..at + 4].copy_from_slice(&v.to_le_bytes());
}

/// The packfile header, the three section headers and the class names (identical to the vanilla bytes), and the name offset of each class.
fn header() -> (Vec<u8>, Vec<u8>, Vec<u8>, [u32; 9]) {
    let mut cn: Vec<u8> = Vec::new();
    let mut names = [0u32; 9];
    for (k, c) in CLASSES.iter().enumerate() {
        cn.extend_from_slice(&SIGS[k].to_le_bytes());
        cn.push(9);
        names[k] = cn.len() as u32;
        cn.extend_from_slice(c.as_bytes());
        cn.push(0);
    }
    while cn.len() % 16 != 0 {
        cn.push(0xff);
    }
    let mut h = vec![0u8; 0x50];
    h[0..8].copy_from_slice(&[0x57, 0xe0, 0xe0, 0x57, 0x10, 0xc0, 0xc0, 0x10]);
    put_u32(&mut h, 8, 0); // user tag
    put_u32(&mut h, 12, 11); // file version
    h[16..20].copy_from_slice(&[8, 1, 0, 1]); // layout rules
    for (k, v) in [3i32, 2, 0, 0, names[4] as i32].iter().enumerate() {
        h[20 + 4 * k..24 + 4 * k].copy_from_slice(&v.to_le_bytes());
    }
    h[0x28..0x38].copy_from_slice(b"hk_2014.1.0-r1\0\xff");
    put_u32(&mut h, 0x38, 0); // flags
    h[0x3c..0x3e].copy_from_slice(&0x15i16.to_le_bytes()); // max predicate
    h[0x3e..0x40].copy_from_slice(&0x10u16.to_le_bytes()); // predicate padding
    h[0x40] = 0x14; // predicate array: one entry, 20
    let mut secs = Vec::new();
    let cn_start = 0x50 + 3 * 0x40;
    let data_start = cn_start + cn.len();
    for (tag, start, size) in [("__classnames__", cn_start, Some(cn.len())), ("__types__", data_start, Some(0)), ("__data__", data_start, None)] {
        let mut s = vec![0u8; 0x40];
        s[..tag.len()].copy_from_slice(tag.as_bytes());
        s[19] = 0xff;
        let sz = size.unwrap_or(0) as u32;
        put_u32(&mut s, 20, start as u32);
        for k in 0..6 {
            put_u32(&mut s, 24 + 4 * k, sz);
        }
        for v in &mut s[0x30..] {
            *v = 0xff;
        }
        secs.extend_from_slice(&s);
    }
    (h, secs, cn, names)
}

struct Writer {
    b: Vec<u8>,
    local: Vec<(u32, u32)>,
    glob: Vec<(u32, u32)>,
}

/// One element of an `hkArray`, packed little endian.
trait Pack {
    fn pack(&self, out: &mut Vec<u8>);
}

impl Pack for Face {
    fn pack(&self, o: &mut Vec<u8>) {
        o.extend_from_slice(&self.start_edge.to_le_bytes());
        o.extend_from_slice(&self.start_user_edge.to_le_bytes());
        o.extend_from_slice(&self.num_edges.to_le_bytes());
        o.extend_from_slice(&self.num_user_edges.to_le_bytes());
        o.extend_from_slice(&self.cluster.to_le_bytes());
        o.extend_from_slice(&self.pad.to_le_bytes());
    }
}

impl Pack for Edge {
    fn pack(&self, o: &mut Vec<u8>) {
        o.extend_from_slice(&self.a.to_le_bytes());
        o.extend_from_slice(&self.b.to_le_bytes());
        o.extend_from_slice(&self.opp_edge.to_le_bytes());
        o.extend_from_slice(&self.opp_face.to_le_bytes());
        o.push(self.flags);
        o.push(self.pad);
        o.extend_from_slice(&self.cost.to_le_bytes());
    }
}

impl Pack for [f32; 4] {
    fn pack(&self, o: &mut Vec<u8>) {
        for v in self {
            o.extend_from_slice(&v.to_le_bytes());
        }
    }
}

impl Pack for [i32; 4] {
    fn pack(&self, o: &mut Vec<u8>) {
        for v in self {
            o.extend_from_slice(&v.to_le_bytes());
        }
    }
}

impl Pack for i32 {
    fn pack(&self, o: &mut Vec<u8>) {
        o.extend_from_slice(&self.to_le_bytes());
    }
}

impl Pack for u32 {
    fn pack(&self, o: &mut Vec<u8>) {
        o.extend_from_slice(&self.to_le_bytes());
    }
}

impl Pack for (i32, i32) {
    fn pack(&self, o: &mut Vec<u8>) {
        o.extend_from_slice(&self.0.to_le_bytes());
        o.extend_from_slice(&self.1.to_le_bytes());
    }
}

/// Graph node: startEdgeIndex, numEdges (same bytes as a pair of i32).
impl Pack for (u16, u16, u32) {
    fn pack(&self, o: &mut Vec<u8>) {
        o.extend_from_slice(&self.0.to_le_bytes());
        o.extend_from_slice(&self.1.to_le_bytes());
        o.extend_from_slice(&self.2.to_le_bytes());
    }
}

impl Pack for (i32, i32, u32, u16) {
    fn pack(&self, o: &mut Vec<u8>) {
        o.extend_from_slice(&self.0.to_le_bytes());
        o.extend_from_slice(&self.1.to_le_bytes());
        o.extend_from_slice(&self.2.to_le_bytes());
        o.extend_from_slice(&self.3.to_le_bytes());
        o.extend_from_slice(&[0, 0]);
    }
}

impl Writer {
    fn pad(&mut self) {
        while self.b.len() % 16 != 0 {
            self.b.push(0x7f);
        }
    }

    fn put(&mut self, raw: &[u8]) -> usize {
        let off = self.b.len();
        self.b.extend_from_slice(raw);
        off
    }

    fn array_header(&mut self, at: usize, n: usize) {
        self.b[at + 8..at + 12].copy_from_slice(&(n as i32).to_le_bytes());
        self.b[at + 12..at + 16].copy_from_slice(&(0x8000_0000u32 | n as u32).to_le_bytes());
    }

    /// The elements of the hkArray whose header is at `at` (an empty array: no data, no fixup).
    fn array_data<T: Pack>(&mut self, at: usize, items: &[T]) {
        self.array_header(at, items.len());
        if items.is_empty() {
            return;
        }
        self.pad();
        let off = self.b.len();
        self.local.push((at as u32, off as u32));
        for it in items {
            it.pack(&mut self.b);
        }
    }

    fn streaming_sets(&mut self, at: usize, sets: &[StreamingSet]) {
        self.array_header(at, sets.len());
        if sets.is_empty() {
            return;
        }
        self.pad();
        let base = self.b.len();
        self.local.push((at as u32, base as u32));
        for s in sets {
            self.b.extend_from_slice(&s.this.to_le_bytes());
            self.b.extend_from_slice(&s.opp.to_le_bytes());
            self.b.extend_from_slice(&[0u8; 48]);
        }
        for (i, s) in sets.iter().enumerate() {
            let o = base + i * 56;
            self.array_data(o + 8, &s.mesh);
            self.array_data(o + 0x18, &s.graph);
            self.array_data(o + 0x28, &s.volume);
        }
    }
}

fn fixups<T: Pack>(rows: &[T]) -> Vec<u8> {
    let mut t = Vec::new();
    for r in rows {
        r.pack(&mut t);
    }
    while t.len() % 16 != 0 {
        t.push(0xff);
    }
    t
}

/// A fixup row: (source offset, dest section or class name offset, dest offset) or the two-word local form.
struct Local(u32, u32);
struct Triple(u32, u32, u32);

impl Pack for Local {
    fn pack(&self, o: &mut Vec<u8>) {
        o.extend_from_slice(&self.0.to_le_bytes());
        o.extend_from_slice(&self.1.to_le_bytes());
    }
}

impl Pack for Triple {
    fn pack(&self, o: &mut Vec<u8>) {
        o.extend_from_slice(&self.0.to_le_bytes());
        o.extend_from_slice(&self.1.to_le_bytes());
        o.extend_from_slice(&self.2.to_le_bytes());
    }
}

/// `navmesh.build`: the bytes of the tile file.
pub fn build(tile: &Tile) -> Vec<u8> {
    let (mesh, graph, tree) = (&tile.mesh, &tile.graph, &tile.tree);
    let (h, mut secs, cn, names) = header();
    let mut w = Writer { b: Vec::new(), local: Vec::new(), glob: Vec::new() };
    let mut variants: Vec<(&str, &str)> = vec![("mesh", "hkaiNavMesh")];
    if graph.is_some() {
        variants.push(("graph", "hkaiDirectedGraphExplicitCost"));
    }
    variants.push(("statictree", "hkcdStaticAabbTree"));
    w.put(&[0u8; 16]);
    w.array_header(0, variants.len());
    w.local.push((0, w.b.len() as u32));
    let var0 = w.put(&vec![0u8; 24 * variants.len()]);
    for (i, (name, cls)) in variants.iter().enumerate() {
        for (k, s) in [name, cls].iter().enumerate() {
            w.local.push(((var0 + i * 24 + 8 * k) as u32, w.b.len() as u32));
            w.b.extend_from_slice(s.as_bytes());
            w.b.push(0);
            w.pad();
        }
    }
    // hkaiNavMesh
    w.pad();
    let nm = w.put(&[0u8; 0xB0]);
    w.b[nm + 0x70..nm + 0x74].copy_from_slice(&mesh.face_stride.to_le_bytes());
    w.b[nm + 0x74..nm + 0x78].copy_from_slice(&mesh.edge_stride.to_le_bytes());
    w.b[nm + 0x78] = mesh.flags;
    for (k, v) in mesh.aabb.iter().enumerate() {
        w.b[nm + 0x80 + 4 * k..nm + 0x84 + 4 * k].copy_from_slice(&v.to_le_bytes());
    }
    w.b[nm + 0xA0..nm + 0xA4].copy_from_slice(&mesh.erosion_radius.to_le_bytes());
    w.b[nm + 0xA8..nm + 0xB0].copy_from_slice(&mesh.user_data.to_le_bytes());
    w.array_data(nm + 0x10, &mesh.faces);
    w.array_data(nm + 0x20, &mesh.edges);
    w.array_data(nm + 0x30, &mesh.vertices);
    w.streaming_sets(nm + 0x40, &mesh.streaming_sets);
    w.array_data(nm + 0x50, &mesh.face_data);
    w.array_data(nm + 0x60, &mesh.edge_data);

    let mut g_off = None;
    if let Some(g) = graph {
        w.pad();
        let go = w.put(&[0u8; 0x78]);
        g_off = Some(go);
        w.b[go + 0x60..go + 0x64].copy_from_slice(&g.node_stride.to_le_bytes());
        w.b[go + 0x64..go + 0x68].copy_from_slice(&g.edge_stride.to_le_bytes());
        w.array_data(go + 0x10, &g.positions);
        w.array_data(go + 0x20, &g.nodes);
        w.array_data(go + 0x30, &g.edges);
        w.array_data(go + 0x40, &g.node_data);
        w.array_data(go + 0x50, &g.edge_data);
        w.streaming_sets(go + 0x68, &g.streaming_sets);
    }

    w.pad();
    let at = w.put(&[0u8; 0x20]);
    w.b[at + 0x10] = tree.should_delete;
    let st = w.put(&[0u8; 0x30]);
    w.glob.push(((at + 0x18) as u32, st as u32));
    for (k, v) in tree.domain.iter().enumerate() {
        w.b[st + 0x10 + 4 * k..st + 0x14 + 4 * k].copy_from_slice(&v.to_le_bytes());
    }
    let n = tree.nodes.len() / 6;
    w.b[st + 8..st + 12].copy_from_slice(&(n as i32).to_le_bytes());
    w.b[st + 12..st + 16].copy_from_slice(&(0x8000_0000u32 | n as u32).to_le_bytes());
    w.pad();
    w.local.push((st as u32, w.b.len() as u32));
    w.b.extend_from_slice(&tree.nodes);
    w.pad();

    let obj_of = |cls: &str| -> Option<usize> {
        match cls {
            "hkaiNavMesh" => Some(nm),
            "hkaiDirectedGraphExplicitCost" => g_off,
            "hkcdStaticAabbTree" => Some(at),
            "hkcdStaticTreeDefaultTreeStorage6" => Some(st),
            _ => None,
        }
    };
    for (i, (_, cls)) in variants.iter().enumerate() {
        w.glob.insert(i, ((var0 + i * 24 + 16) as u32, obj_of(cls).unwrap() as u32));
    }
    let order = ["hkRootLevelContainer", "hkaiNavMesh", "hkaiDirectedGraphExplicitCost", "hkcdStaticAabbTree", "hkcdStaticTreeDefaultTreeStorage6"];
    let mut virt = Vec::new();
    for c in order {
        let off = if c == "hkRootLevelContainer" { Some(0) } else { obj_of(c) };
        if let Some(o) = off {
            let k = CLASSES.iter().position(|x| *x == c).unwrap();
            virt.push(Triple(o as u32, 0, names[k]));
        }
    }
    let lt = fixups(&w.local.iter().map(|&(a, b)| Local(a, b)).collect::<Vec<_>>());
    let gt = fixups(&w.glob.iter().map(|&(a, b)| Triple(a, 2, b)).collect::<Vec<_>>());
    let vt = fixups(&virt);
    let lf = w.b.len();
    let (gf, vf) = (lf + lt.len(), lf + lt.len() + gt.len());
    let end = vf + vt.len();
    for (k, v) in [lf, gf, vf, end, end, end].iter().enumerate() {
        put_u32(&mut secs, 0x80 + 24 + 4 * k, *v as u32);
    }
    let mut out = Vec::with_capacity(h.len() + secs.len() + cn.len() + w.b.len() + lt.len() + gt.len() + vt.len());
    out.extend_from_slice(&h);
    out.extend_from_slice(&secs);
    out.extend_from_slice(&cn);
    out.extend_from_slice(&w.b);
    out.extend_from_slice(&lt);
    out.extend_from_slice(&gt);
    out.extend_from_slice(&vt);
    out
}

// ---------------------------------------------------------------- parse

fn bad(m: &str) -> KernelError {
    KernelError::BadInput(format!("navmesh tile: {m}"))
}

struct Packfile<'a> {
    d: &'a [u8],
    base: usize,
    ptr: HashMap<u32, u32>,
    objs: Vec<(u32, String)>,
}

fn rd_u32(d: &[u8], at: usize) -> Result<u32, KernelError> {
    d.get(at..at + 4).map(|s| u32::from_le_bytes(s.try_into().unwrap())).ok_or_else(|| bad("truncated"))
}

fn rd_i32(d: &[u8], at: usize) -> Result<i32, KernelError> {
    rd_u32(d, at).map(|v| v as i32)
}

fn rd_u16(d: &[u8], at: usize) -> Result<u16, KernelError> {
    d.get(at..at + 2).map(|s| u16::from_le_bytes(s.try_into().unwrap())).ok_or_else(|| bad("truncated"))
}

fn rd_f32(d: &[u8], at: usize) -> Result<f32, KernelError> {
    rd_u32(d, at).map(f32::from_bits)
}

impl<'a> Packfile<'a> {
    /// `hkpackfile.Packfile`.
    fn new(d: &'a [u8]) -> Result<Self, KernelError> {
        if d.get(..8) != Some(&[0x57, 0xe0, 0xe0, 0x57, 0x10, 0xc0, 0xc0, 0x10]) {
            return Err(bad("not a Havok binary packfile"));
        }
        let num_sections = rd_i32(d, 0x14)?;
        let contents_section = rd_i32(d, 0x18)? as usize;
        let max_predicate = rd_u16(d, 0x3c)? as i16;
        let pred_pad = rd_u16(d, 0x3e)? as usize;
        let sec_base = 0x40 + if max_predicate != -1 { pred_pad } else { 0 };
        // (start, lf, gf, vf, ex)
        let mut secs = Vec::new();
        for i in 0..num_sections as usize {
            let off = sec_base + 0x40 * i;
            secs.push([rd_u32(d, off + 20)? as usize, rd_u32(d, off + 24)? as usize, rd_u32(d, off + 28)? as usize, rd_u32(d, off + 32)? as usize, rd_u32(d, off + 36)? as usize]);
        }
        let cn = secs.first().ok_or_else(|| bad("no sections"))?;
        let mut classnames: HashMap<u32, String> = HashMap::new();
        let mut q = cn[0];
        while q + 5 < cn[0] + cn[1] && d.get(q..q + 4) != Some(&[0xff; 4]) {
            let end = d[q + 5..].iter().position(|&b| b == 0).ok_or_else(|| bad("class name"))? + q + 5;
            classnames.insert((q + 5 - cn[0]) as u32, String::from_utf8_lossy(&d[q + 5..end]).into_owned());
            q = end + 1;
        }
        let ds = secs.get(contents_section).ok_or_else(|| bad("no data section"))?;
        let base = ds[0];
        let mut ptr = HashMap::new();
        let mut q = ds[0] + ds[1];
        while q < ds[0] + ds[2] {
            let (a, b) = (rd_u32(d, q)?, rd_u32(d, q + 4)?);
            if a != 0xFFFF_FFFF {
                ptr.insert(a, b);
            }
            q += 8;
        }
        let mut q = ds[0] + ds[2];
        while q + 11 < ds[0] + ds[3] {
            let (a, b) = (rd_u32(d, q)?, rd_u32(d, q + 8)?);
            if a != 0xFFFF_FFFF {
                ptr.insert(a, b);
            }
            q += 12;
        }
        let mut objs = Vec::new();
        let mut q = ds[0] + ds[3];
        while q + 11 < ds[0] + ds[4] {
            let (a, b) = (rd_u32(d, q)?, rd_u32(d, q + 8)?);
            if a != 0xFFFF_FFFF {
                objs.push((a, classnames.get(&b).cloned().ok_or_else(|| bad("virtual fixup"))?));
            }
            q += 12;
        }
        Ok(Packfile { d, base, ptr, objs })
    }

    fn obj(&self, cls: &str) -> Option<usize> {
        self.objs.iter().find(|(_, n)| n == cls).map(|(o, _)| *o as usize)
    }

    /// hkArray at data offset `off`: (data offset of the elements, size).
    fn array(&self, off: usize) -> Result<(Option<usize>, usize), KernelError> {
        let size = rd_i32(self.d, self.base + off + 8)?;
        if size < 0 {
            return Err(bad("negative array size"));
        }
        Ok((self.ptr.get(&(off as u32)).map(|&p| p as usize), size as usize))
    }

    fn items<T>(&self, off: usize, size: usize, f: impl Fn(&[u8], usize) -> Result<T, KernelError>) -> Result<Vec<T>, KernelError> {
        let (p, n) = self.array(off)?;
        match p {
            None => {
                if n != 0 {
                    return Err(bad("array without data"));
                }
                Ok(Vec::new())
            }
            Some(p) => (0..n).map(|i| f(self.d, self.base + p + i * size)).collect(),
        }
    }

    fn ssets(&self, off: usize) -> Result<Vec<StreamingSet>, KernelError> {
        let (p, n) = self.array(off)?;
        let mut out = Vec::new();
        for i in 0..n {
            let o = p.ok_or_else(|| bad("streaming sets without data"))? + i * 56;
            let at = self.base + o;
            out.push(StreamingSet {
                this: rd_u32(self.d, at)?,
                opp: rd_u32(self.d, at + 4)?,
                mesh: self.items(o + 8, 16, |d, a| Ok([rd_i32(d, a)?, rd_i32(d, a + 4)?, rd_i32(d, a + 8)?, rd_i32(d, a + 12)?]))?,
                graph: self.items(o + 0x18, 16, |d, a| Ok((rd_i32(d, a)?, rd_i32(d, a + 4)?, rd_u32(d, a + 8)?, rd_u16(d, a + 12)?)))?,
                volume: self.items(o + 0x28, 8, |d, a| Ok((rd_i32(d, a)?, rd_i32(d, a + 4)?)))?,
            });
        }
        Ok(out)
    }
}

fn vec4(d: &[u8], a: usize) -> Result<[f32; 4], KernelError> {
    Ok([rd_f32(d, a)?, rd_f32(d, a + 4)?, rd_f32(d, a + 8)?, rd_f32(d, a + 12)?])
}

/// `navmesh.parse`.
pub fn parse(data: &[u8]) -> Result<Tile, KernelError> {
    let pf = Packfile::new(data)?;
    let (b, d) = (pf.base, pf.d);
    let nm = pf.obj("hkaiNavMesh").ok_or_else(|| bad("no hkaiNavMesh"))?;
    let faces = pf.items(nm + 0x10, 16, |d, a| {
        Ok(Face {
            start_edge: rd_i32(d, a)?,
            start_user_edge: rd_i32(d, a + 4)?,
            num_edges: rd_u16(d, a + 8)? as i16,
            num_user_edges: rd_u16(d, a + 10)? as i16,
            cluster: rd_u16(d, a + 12)? as i16,
            pad: rd_u16(d, a + 14)?,
        })
    })?;
    let edges = pf.items(nm + 0x20, 20, |d, a| {
        Ok(Edge { a: rd_i32(d, a)?, b: rd_i32(d, a + 4)?, opp_edge: rd_u32(d, a + 8)?, opp_face: rd_u32(d, a + 12)?, flags: d[a + 16], pad: d[a + 17], cost: rd_u16(d, a + 18)? })
    })?;
    let mut aabb = [0f32; 8];
    for (k, v) in aabb.iter_mut().enumerate() {
        *v = rd_f32(d, b + nm + 0x80 + 4 * k)?;
    }
    let mesh = Mesh {
        faces,
        edges,
        vertices: pf.items(nm + 0x30, 16, vec4)?,
        streaming_sets: pf.ssets(nm + 0x40)?,
        face_data: pf.items(nm + 0x50, 4, rd_i32)?,
        edge_data: pf.items(nm + 0x60, 4, rd_i32)?,
        face_stride: rd_i32(d, b + nm + 0x70)?,
        edge_stride: rd_i32(d, b + nm + 0x74)?,
        flags: d[b + nm + 0x78],
        aabb,
        erosion_radius: rd_f32(d, b + nm + 0xA0)?,
        user_data: u64::from_le_bytes(d[b + nm + 0xA8..b + nm + 0xB0].try_into().unwrap()),
    };
    let graph = match pf.obj("hkaiDirectedGraphExplicitCost") {
        None => None,
        Some(g) => Some(Graph {
            positions: pf.items(g + 0x10, 16, vec4)?,
            nodes: pf.items(g + 0x20, 8, |d, a| Ok((rd_i32(d, a)?, rd_i32(d, a + 4)?)))?,
            edges: pf.items(g + 0x30, 8, |d, a| Ok((rd_u16(d, a)?, rd_u16(d, a + 2)?, rd_u32(d, a + 4)?)))?,
            node_data: pf.items(g + 0x40, 4, rd_u32)?,
            edge_data: pf.items(g + 0x50, 4, rd_u32)?,
            node_stride: rd_i32(d, b + g + 0x60)?,
            edge_stride: rd_i32(d, b + g + 0x64)?,
            streaming_sets: pf.ssets(g + 0x68)?,
        }),
    };
    let st = pf.obj("hkcdStaticTreeDefaultTreeStorage6").ok_or_else(|| bad("no tree storage"))?;
    let (p, n) = pf.array(st)?;
    let nodes = match p {
        Some(p) => d.get(b + p..b + p + 6 * n).ok_or_else(|| bad("tree nodes"))?.to_vec(),
        None => Vec::new(),
    };
    let mut domain = [0f32; 8];
    for (k, v) in domain.iter_mut().enumerate() {
        *v = rd_f32(d, b + st + 0x10 + 4 * k)?;
    }
    let aabb_tree = pf.obj("hkcdStaticAabbTree").ok_or_else(|| bad("no hkcdStaticAabbTree"))?;
    Ok(Tile { mesh, graph, tree: Tree { nodes, domain, should_delete: d[b + aabb_tree + 0x10] } })
}
