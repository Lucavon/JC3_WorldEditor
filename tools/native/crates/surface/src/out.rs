//! What the writers hand on: the per-quad records RS-5 packs (`jc3_core::QuadRecord`), the atlas arrays `write_textures` takes, the texel arrays the classes take,
//! and the stats `write_mesh` / `build_patch` return.

use crate::fans::FanVertex;
use jc3_core::{ControlVertex, QuadInfoRaw, QuadRecord, TerrainPrimitive, VertexRaw, VertexRef};

/// One cull bucket: the ranks of its quads (ascending) and the union of their boxes (`qbox`, whole metres).
#[derive(Clone, Debug, Default, PartialEq)]
pub struct Bucket {
    pub ranks: Vec<u32>,
    pub lo: [f64; 3],
    pub hi: [f64; 3],
}

/// What `write_mesh` keeps of a fan quad: the polygon, and where its pieces went. `recs[i]` = the index in the quad's `vrefs` of polygon vertex i (a corner's
/// own index 0..3, a T vertex's record), `ctr` = the index of the centre's record, `ext` = the index of its vertex in `MeshOut::ext`.
#[derive(Clone, Debug, PartialEq)]
pub struct FanInfo {
    pub poly: Vec<FanVertex>,
    pub recs: Vec<u32>,
    pub ctr: u32,
    pub ext: u32,
}

/// The texels of one quad's tile as `texel_classes(H, Xw, Zw, Ys, n, ...)` gets them: `pl * pl`, row-major `[t][s]`, world X / Z, surface Y, unit normal.
/// Passed to the sink in the order the Python loop calls the classes. A later quad of the same group overwrites the shared row of the atlas; the sink sees both.
pub struct TileView<'a> {
    pub k: usize,
    pub s: usize,
    pub t: usize,
    pub pl: usize,
    pub xw: &'a [f64],
    pub zw: &'a [f64],
    pub y: &'a [f64],
    pub n: &'a [[f64; 3]],
}

pub trait TileSink {
    fn tile(&mut self, v: &TileView<'_>);
}

impl<F: FnMut(&TileView<'_>)> TileSink for F {
    fn tile(&mut self, v: &TileView<'_>) {
        self(v)
    }
}

/// Ignores the tiles.
pub struct NoSink;

impl TileSink for NoSink {
    fn tile(&mut self, _: &TileView<'_>) {}
}

/// Where one tile sits in a [`TileStore`]: the quad, its place in the atlas, its edge in texels (`pl = tile + 1`) and the index of its first texel.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct StoredTile {
    pub k: u32,
    pub s: u16,
    pub t: u16,
    pub pl: u16,
    pub at: u32,
}

/// A sink that keeps every tile, in the order of the calls, in four flat buffers: what the classes (RS-2) take once the quad loop is done.
#[derive(Default)]
pub struct TileStore {
    pub tiles: Vec<StoredTile>,
    pub xw: Vec<f64>,
    pub zw: Vec<f64>,
    pub y: Vec<f64>,
    pub n: Vec<[f64; 3]>,
}

impl TileStore {
    /// Tile `i` as the writer gave it.
    pub fn view(&self, i: usize) -> TileView<'_> {
        let t = self.tiles[i];
        let (a, b) = (t.at as usize, t.at as usize + t.pl as usize * t.pl as usize);
        TileView { k: t.k as usize, s: t.s as usize, t: t.t as usize, pl: t.pl as usize, xw: &self.xw[a..b], zw: &self.zw[a..b], y: &self.y[a..b], n: &self.n[a..b] }
    }
}

impl TileSink for TileStore {
    fn tile(&mut self, v: &TileView<'_>) {
        self.tiles.push(StoredTile { k: v.k as u32, s: v.s as u16, t: v.t as u16, pl: v.pl as u16, at: self.xw.len() as u32 });
        self.xw.extend_from_slice(v.xw);
        self.zw.extend_from_slice(v.zw);
        self.y.extend_from_slice(v.y);
        self.n.extend_from_slice(v.n);
    }
}

#[derive(Clone, Debug, Default, PartialEq)]
pub struct MeshStats {
    /// Texels whose displacement clamped (tile only, gutter excluded).
    pub clamped: i64,
    /// Quads whose sphere code lies above vanilla's for the tile (written as they are).
    pub too_big: i64,
    /// Largest |displacement| over the tile texels (m).
    pub dev: f64,
    /// Smallest texel spacing (m).
    pub spacing: f64,
    /// Largest distance of a written texel from its target surface (m); 0 where every direction is vertical.
    pub miss: f64,
    pub ylo: f64,
    pub yhi: f64,
    /// Quads written as fans.
    pub fans: usize,
}

/// Everything `write_mesh` leaves, apart from the classes. Indexed by quad `k` of `ControlMesh.quads` unless it says rank.
#[derive(Clone, Debug, Default)]
pub struct MeshOut {
    pub aw: usize,
    pub ah: usize,
    /// Quad index by rank (descending metric, stable) and the inverse.
    pub order: Vec<u32>,
    pub rank: Vec<u32>,
    pub metrics: Vec<f64>,
    /// Triangles per quad (2, or the fan's polygon length), the first triangle of each rank's quad (`len = nq + 1`), and the total.
    pub ntri_q: Vec<u32>,
    pub tstart: Vec<u32>,
    pub ntri: usize,
    /// The groups as used (one quad or two), the atlas place of each quad, its group and first local triangle, and the groups' first `TriangleIndices` entry.
    pub groups: Vec<Vec<u32>>,
    pub place: Vec<(u16, u16)>,
    pub local: Vec<(u32, u32)>,
    pub gstart: Vec<u32>,
    pub fans: Vec<Option<FanInfo>>,
    /// The fan centres, appended to the mesh's vertices (`Vertices2`).
    pub ext: Vec<ControlVertex>,
    /// Per quad in rank order.
    pub records: Vec<QuadRecord>,
    pub qinfo: Vec<QuadInfoRaw>,
    /// `Vertices`, `Vertices2`, `Indices`, `TriangleIndices`, `GroupTriIndices`, the triangle ids and the per-triangle slabs and boxes, as `write_mesh` builds them.
    pub vbuf: Vec<VertexRef>,
    pub pbuf: Vec<VertexRaw>,
    pub ibuf: Vec<u16>,
    pub ti: Vec<u32>,
    pub gti: Vec<u8>,
    pub tri_ids: Vec<u32>,
    pub prims: Vec<TerrainPrimitive>,
    pub tri_boxes: Vec<([f64; 3], [f64; 3])>,
    pub buckets: Vec<Bucket>,
    /// The atlas arrays `write_textures` takes: `disp` (u16, 32768 where nothing is written), `normal` (rgb + 128), `tmap`.
    pub disp: Vec<u16>,
    pub normal: Vec<u8>,
    pub tmap: Vec<u8>,
    pub stats: MeshStats,
}

/// What `build_patch` leaves (the grid path): the same arrays, with its own bookkeeping (one quad per group, two triangles per quad, no fans).
#[derive(Clone, Debug, Default)]
pub struct GridOut {
    pub aw: usize,
    pub ah: usize,
    pub nq: usize,
    pub records: Vec<QuadRecord>,
    pub qinfo: Vec<QuadInfoRaw>,
    pub vbuf: Vec<VertexRef>,
    pub pbuf: Vec<VertexRaw>,
    pub ibuf: Vec<u16>,
    pub prims: Vec<TerrainPrimitive>,
    pub tri_boxes: Vec<([f64; 3], [f64; 3])>,
    pub buckets: Vec<Bucket>,
    pub disp: Vec<u16>,
    pub normal: Vec<u8>,
    pub tmap: Vec<u8>,
    pub clamped: i64,
    pub too_big: i64,
    pub ylo: f64,
    pub yhi: f64,
}
