//! The `TerrainPatch` and `PhysicsStreamPatchType` instances, byte for byte what `avadf`'s encoder writes (tools/adf/avadf/values.py `Encoder`), for the one shape of value the
//! generator makes. Fixed schema: the types are the ones of the templates (patch_09_12_44 and the others, the same `TerrainPatch` in all four), every array is not empty (a
//! compressed buffer never is), so the engine's null-pointer quirk for empty arrays never comes up and a patch that would need it is refused.
//!
//! The encoder writes every value twice, once in place (pass 0) and once for what it references (pass 1), then rewrites pass 0 with the references known; referenced blocks
//! start at a multiple of 16; a plain-data inline array (`SourceChecksum`, `BoundingBox`) is written again in pass 1, which leaves a copy of it before the first block. This
//! file lays the value out the same way: pass 1 first (it fixes every offset), then the in-place structs.

use jc3_core::KernelError;

/// A compressed buffer and the sizes the texture records beside it.
pub struct Tex<'a> {
    pub width: u32,
    pub height: u32,
    pub uncompressed: u32,
    /// `TerrainNormalTexture` only: IsGPUCompressed, which sits before UncompressedSize.
    pub gpu: u32,
    pub data: &'a [u8],
}

/// One `CullBucket`: 18 bytes.
#[derive(Clone, Copy, Debug)]
pub struct Bucket {
    pub start: u16,
    pub count: u16,
    pub lo: [i16; 3],
    pub hi: [i16; 3],
    pub handle: u16,
}

pub struct MeshFields<'a> {
    pub bbox: [f32; 6],
    /// MinW, MaxW, DetailMinW, DetailMaxW per triangle.
    pub prims: &'a [[f32; 4]],
    pub unc_index: u32,
    pub unc_vertex: u32,
    pub unc_vertex2: u32,
    pub index_type_size: u32,
    pub indices: &'a [u8],
    pub vertices: &'a [u8],
    pub vertices2: &'a [u8],
    pub unc_quad_infos: u32,
    pub quad_infos: &'a [u8],
    pub unc_triangle_indices: u32,
    pub triangle_indices: &'a [u8],
    pub unc_group_tri_indices: u32,
    pub group_tri_indices: &'a [u8],
}

/// The value of a `TerrainPatch`, in the order of its members. `source_checksum` is zero bytes in every patch the generator writes.
pub struct TerrainFields<'a> {
    pub source_checksum: [u8; 32],
    pub mesh: MeshFields<'a>,
    pub displacement: Tex<'a>,
    pub normal: Tex<'a>,
    pub triangle_map: Tex<'a>,
    pub material_duplex: Tex<'a>,
    pub color: Tex<'a>,
    pub quality: Tex<'a>,
    pub indirection: Tex<'a>,
    pub ssdf_atlas: Tex<'a>,
    pub baked_displacement: Tex<'a>,
    pub buckets: &'a [Bucket],
    pub quad_buffer: &'a [u16],
}

struct Enc {
    buf: Vec<u8>,
    pos: usize,
}

impl Enc {
    fn new(root: usize) -> Enc {
        Enc { buf: vec![0; root], pos: root }
    }
    fn write(&mut self, b: &[u8]) {
        let end = self.pos + b.len();
        if end > self.buf.len() {
            self.buf.resize(end, 0);
        }
        self.buf[self.pos..end].copy_from_slice(b);
        self.pos = end;
    }
    fn align(&mut self, n: usize) {
        let to = self.pos.next_multiple_of(n);
        if to > self.buf.len() {
            self.buf.resize(to, 0);
        }
        self.pos = to;
    }
    /// A referenced block: aligned to 16, its offset returned.
    fn block(&mut self, data: &[u8]) -> u32 {
        self.align(16);
        let at = self.pos as u32;
        self.write(data);
        at
    }
    fn put(&mut self, at: usize, b: &[u8]) {
        self.buf[at..at + b.len()].copy_from_slice(b);
    }
    fn put32(&mut self, at: usize, v: u32) {
        self.put(at, &v.to_le_bytes());
    }
    /// An array header: offset, 0, count, 0.
    fn header(&mut self, at: usize, off: u32, n: usize) {
        self.put32(at, off);
        self.put32(at + 4, 0);
        self.put32(at + 8, n as u32);
        self.put32(at + 12, 0);
    }
}

fn empty(what: &str) -> KernelError {
    KernelError::Refused(format!("patch writer: {what} is empty"))
}

fn floats(v: &[f32]) -> Vec<u8> {
    v.iter().flat_map(|x| x.to_le_bytes()).collect()
}

/// The bytes of the `TerrainPatch` instance.
pub fn encode_terrain_patch(t: &TerrainFields<'_>) -> Result<Vec<u8>, KernelError> {
    let m = &t.mesh;
    let texs = [&t.displacement, &t.normal, &t.triangle_map, &t.material_duplex, &t.color, &t.quality, &t.indirection, &t.ssdf_atlas, &t.baked_displacement];
    if m.prims.is_empty()
        || m.indices.is_empty()
        || m.vertices.is_empty()
        || m.vertices2.is_empty()
        || m.quad_infos.is_empty()
        || m.triangle_indices.is_empty()
        || m.group_tri_indices.is_empty()
    {
        return Err(empty("a mesh array"));
    }
    if texs.iter().any(|x| x.data.is_empty()) {
        return Err(empty("a texture"));
    }
    if t.buckets.is_empty() || t.quad_buffer.is_empty() {
        return Err(empty("the culling info"));
    }
    let mut e = Enc::new(368);
    // pass 1 of the root: the checksum again, then the mesh block
    e.write(&t.source_checksum);
    e.align(16);
    let mesh_at = e.pos;
    e.pos += 176;
    // pass 1 of the mesh: the bounding box again, then its arrays in member order
    e.write(&floats(&m.bbox));
    let prims: Vec<u8> = m.prims.iter().flat_map(|p| floats(p)).collect();
    let prims_at = e.block(&prims);
    let idx_at = e.block(m.indices);
    let vert_at = e.block(m.vertices);
    let vert2_at = e.block(m.vertices2);
    let qi_at = e.block(m.quad_infos);
    let tri_at = e.block(m.triangle_indices);
    let grp_at = e.block(m.group_tri_indices);
    // the mesh struct in place (176 bytes)
    e.put(mesh_at, &floats(&m.bbox));
    e.header(mesh_at + 24, prims_at, m.prims.len());
    e.put32(mesh_at + 40, m.unc_index);
    e.put32(mesh_at + 44, m.unc_vertex);
    e.put32(mesh_at + 48, m.unc_vertex2);
    e.put32(mesh_at + 52, m.index_type_size);
    e.header(mesh_at + 56, idx_at, m.indices.len());
    e.header(mesh_at + 72, vert_at, m.vertices.len());
    e.header(mesh_at + 88, vert2_at, m.vertices2.len());
    e.put32(mesh_at + 104, m.unc_quad_infos);
    e.header(mesh_at + 112, qi_at, m.quad_infos.len());
    e.put32(mesh_at + 128, m.unc_triangle_indices);
    e.header(mesh_at + 136, tri_at, m.triangle_indices.len());
    e.put32(mesh_at + 152, m.unc_group_tri_indices);
    e.header(mesh_at + 160, grp_at, m.group_tri_indices.len());
    // the textures, in member order, then the culling info
    let mut tex_at = [0u32; 9];
    for (k, x) in texs.iter().enumerate() {
        tex_at[k] = e.block(x.data);
    }
    let bytes: Vec<u8> = t.buckets.iter().flat_map(bucket_bytes).collect();
    let buckets_at = e.block(&bytes);
    let qbuf: Vec<u8> = t.quad_buffer.iter().flat_map(|q| q.to_le_bytes()).collect();
    let qbuf_at = e.block(&qbuf);
    // the root struct in place (368 bytes)
    e.put(0, &t.source_checksum);
    e.header(32, mesh_at as u32, 1);
    for (k, x) in texs.iter().enumerate() {
        let at = 48 + 32 * k;
        e.put32(at, x.width);
        e.put32(at + 4, x.height);
        if k == 1 {
            e.put32(at + 8, x.gpu);
            e.put32(at + 12, x.uncompressed);
        } else {
            e.put32(at + 8, x.uncompressed);
        }
        e.header(at + 16, tex_at[k], x.data.len());
    }
    e.header(336, buckets_at, t.buckets.len());
    e.header(352, qbuf_at, t.quad_buffer.len());
    let end = e.pos;
    e.buf.truncate(end);
    Ok(e.buf)
}

fn bucket_bytes(b: &Bucket) -> Vec<u8> {
    let mut v = Vec::with_capacity(18);
    v.extend_from_slice(&b.start.to_le_bytes());
    v.extend_from_slice(&b.count.to_le_bytes());
    for x in b.lo.iter().chain(b.hi.iter()) {
        v.extend_from_slice(&x.to_le_bytes());
    }
    v.extend_from_slice(&b.handle.to_le_bytes());
    v
}

/// The `PhysicsStreamPatchType` instance: the compressed Havok packfile and its unpacked size.
pub fn encode_physics(compressed: &[u8], unpacked: u32) -> Result<Vec<u8>, KernelError> {
    if compressed.is_empty() {
        return Err(empty("the collision"));
    }
    let mut e = Enc::new(24);
    let at = e.block(compressed);
    e.align(4); // pass 1 aligns for the u32 member that follows the array, which leaves up to 3 bytes at the end of the instance
    e.header(0, at, compressed.len());
    e.put32(16, unpacked);
    Ok(e.buf)
}
