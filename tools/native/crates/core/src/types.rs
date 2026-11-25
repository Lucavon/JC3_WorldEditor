//! The seam types the kernels share: what RS-2 to RS-5 pass each other, mirroring the Python structures field by field.
//! `#[repr(C)]` records are the bytes `write_mesh` packs, so a buffer is `bytemuck::cast_slice(&records)`.

use crate::noise::Noise;
use crate::sampler::HeightSampler;
use bytemuck::{Pod, Zeroable};

/// A patch's name.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
pub struct PatchId {
    pub lod: u8,
    pub px: i32,
    pub pz: i32,
}

impl PatchId {
    /// `512 * 2 ** (lod - 9)`, metres.
    pub fn size(&self) -> f64 {
        (512u32 << (self.lod - 9)) as f64
    }
}

/// What a kernel knows about the patch it works on. Built once per patch from a worker's state (`terrain_gen._W`): the immutable tables are
/// borrowed from the worker, the per-patch part is plain data. Constants are passed in, not compiled in (plan RS-2). The tables of one kernel only
/// (`apply_style`'s classes, sites, waters, zones) stay in that kernel's crate and hang off its own context, which holds one of these.
#[derive(Clone, Copy)]
pub struct PatchContext<'a> {
    pub id: PatchId,
    /// `worldlayout.patch_origin(px, pz, size)`.
    pub ox: f64,
    pub oz: f64,
    pub h: &'a HeightSampler<'a>,
    /// `H.seed`.
    pub seed: i64,
    /// `terrain_gen._noise(H.seed + 101)`, the table of `memberships` and `beach_factor`.
    pub noise: Noise<'a>,
    /// `len(tg.MATS)` inside this patch's `climate_scope`: the width of every per-texel array. It changes per patch.
    pub n_mats: usize,
    pub forest: bool,
    pub soft: bool,
    pub mix_all: bool,
    /// `terrain_gen.SEA`.
    pub sea: f64,
}

/// One entry of `ControlMesh.verts`: raw u16 X, Y, Z (`XZ_PACK`, `YQ`) and the s8 direction (`dir / 127` is the direction).
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
pub struct ControlVertex {
    pub xr: i32,
    pub yr: i32,
    pub zr: i32,
    pub dir: [i8; 3],
}

/// A cull-bucket key of `q["cells"]`, finest first: (i, j, n) of a mesher quad and its ancestors, (i, j, 0) of the uniform grid.
pub type CellKey = (i32, i32, i32);

/// One entry of `ControlMesh.quads`: corners `v` in the order 00, 10, 01, 11 (s along 00->10, t along 00->01; triangles (00, 01, 11), (00, 11, 10)).
#[derive(Clone, Debug, PartialEq)]
pub struct ControlQuad {
    pub v: [u32; 4],
    /// Tile edge in texels: 3, 5, 9 or 17.
    pub tile: u8,
    /// Finest first. Empty: the quad is its own bucket.
    pub cells: Vec<CellKey>,
    /// `q["leaf"]`: (i, j, n) of the mesher, (i, j, 0) of the uniform grid.
    pub leaf: CellKey,
    /// `q["param"]`: world X, Z of the corners, same order as `v`.
    pub param: [[f64; 2]; 4],
}

/// `terrain_mesh_adaptive.ControlMesh`.
/// `verts` in first-use order and `quads` in the mesher's order: the writer depends on both.
#[derive(Clone, Debug, Default, PartialEq)]
pub struct ControlMesh {
    pub lod: u8,
    pub px: i32,
    pub pz: i32,
    pub size: f64,
    pub ox: f64,
    pub oz: f64,
    pub verts: Vec<ControlVertex>,
    pub quads: Vec<ControlQuad>,
    /// One quad, or two where the second's t = 0 edge is the first's t = 1 edge: one atlas rectangle. The second index is `None` for one quad.
    pub groups: Vec<(u32, Option<u32>)>,
    /// Per quad: `q["surface"] == "fold"` (`terrain_carve.fold_mesh`). Empty: a mesh without folds.
    pub fold: Vec<bool>,
    /// Per quad: on a sculpted solid (`jc3_mesher::sculpt`, texels solved onto `solid::Solid`). Empty: a mesh without sculpt.
    pub solid: Vec<bool>,
}

impl ControlMesh {
    /// Is quad `k` on the fold surface?
    #[inline]
    pub fn is_fold(&self, k: usize) -> bool {
        self.fold.get(k).copied().unwrap_or(false)
    }

    /// Is quad `k` on a sculpted solid?
    #[inline]
    pub fn is_solid(&self, k: usize) -> bool {
        self.solid.get(k).copied().unwrap_or(false)
    }

    /// Is quad `k` off the height field (a fold or a solid): no fan, its texels are solved by its own surface.
    #[inline]
    pub fn off_ground(&self, k: usize) -> bool {
        self.is_fold(k) || self.is_solid(k)
    }
}

/// `struct.pack("<IIHHHHIf", ...)` of `qinfo` in `write_mesh`: `QuadInfos`, one per quad in rank order.
#[repr(C)]
#[derive(Clone, Copy, Debug, Default, PartialEq, Pod, Zeroable)]
pub struct QuadInfoRaw {
    /// `tstart[r] | ntri_q[k] << 24`.
    pub start_count: u32,
    /// `gstart[group]`.
    pub group_start: u32,
    pub s0: u16,
    pub t0: u16,
    pub s1: u16,
    pub t1: u16,
    /// `bx | c[1] << 8 | bz << 20 | max(need, floor) << 28`.
    pub sphere: u32,
    /// The quad metric (largest squared edge), float32 of the float64 sort key.
    pub metric: f32,
}

/// `struct.pack("<IHH", vid, u, v)`: `Vertices`, one per vertex record.
#[repr(C)]
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq, Pod, Zeroable)]
pub struct VertexRef {
    pub vid: u32,
    pub u: u16,
    pub v: u16,
}

/// `struct.pack("<HHHHbbbb", x, y, z, 0, dx, dy, dz, 0)`: `Vertices2`, the mesh's vertices and then the fan centres.
#[repr(C)]
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq, Pod, Zeroable)]
pub struct VertexRaw {
    pub x: u16,
    pub y: u16,
    pub z: u16,
    pub w: u16,
    pub dir: [i8; 4],
}

/// `TerrainPrimitive`: one per triangle in rank order.
#[derive(Clone, Copy, Debug, Default, PartialEq)]
pub struct TerrainPrimitive {
    pub min_w: f64,
    pub max_w: f64,
    pub detail_min_w: f64,
    pub detail_max_w: f64,
}

/// What the per-quad loop of `write_mesh` leaves for one quad (RS-3 fills it, RS-5 packs it). Atlas and texture arrays are per patch, not here.
#[derive(Clone, Debug, Default, PartialEq)]
pub struct QuadRecord {
    /// The quad's index `k` in `ControlMesh.quads`.
    pub k: u32,
    /// `rank[k]`: descending metric, stable.
    pub rank: u32,
    /// `metrics[k]`, float64: the sort key.
    pub metric: f64,
    /// `tile`, atlas place `place[k]` and the quad's triangle count `ntri_q[k]` (2, or 5 and more for a fan).
    pub tile: u8,
    pub s: u16,
    pub t: u16,
    pub ntri: u32,
    /// `vrefs[k]`: the corners, then for a fan the T vertices and the centre.
    pub vrefs: Vec<VertexRef>,
    /// `prims[tstart[r]..]`, `tri_boxes[tstart[r]..]`.
    pub prims: Vec<TerrainPrimitive>,
    pub tri_boxes: Vec<([f64; 3], [f64; 3])>,
    /// `qboxes[r]`: floors and ceilings of the texels' box.
    pub qbox: ([f64; 3], [f64; 3]),
    /// The packed bounding-sphere word of `QuadInfoRaw::sphere`.
    pub sphere: u32,
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn records_have_the_packed_sizes() {
        assert_eq!(std::mem::size_of::<QuadInfoRaw>(), 24);
        assert_eq!(std::mem::size_of::<VertexRef>(), 8);
        assert_eq!(std::mem::size_of::<VertexRaw>(), 12);
    }
}
