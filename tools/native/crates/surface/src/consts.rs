//! The module constants of terrain_gen.py / terrain_mesh_adaptive.py / terrain_mesh.py / terrain_steep.py that the writers read. `reference.lock` hashes the
//! Python side: an edit there switches the kernel off until the lock is renewed after a byte proof.

/// `terrain_gen.TILE`: the grid path's atlas tile edge (16 segments).
pub const TILE: usize = 17;
/// `terrain_gen.PITCH`: tiles start every `TILE + 1` texels (a gutter of one).
pub const PITCH: usize = TILE + 1;
pub const ATLAS_W: usize = 512;
pub const LIMIT_ATLAS_H: usize = 496;
pub const LIMIT_TEXELS: usize = 442_368;
pub const LIMIT_BUCKETS: usize = 955;
pub const MIN_TEXEL_SPACING: f64 = 1.33;
/// `terrain_mesh_adaptive.MAX_QUADS`.
pub const MAX_QUADS: usize = 8192;
/// `terrain_steep.CODE_MAX`: the 4-bit sphere radius code.
pub const CODE_MAX: i64 = 15;
/// `terrain_mesh_adaptive.YQ`.
pub const YQ: f64 = 4352.0 / 65535.0;
/// `terrain_mesh_adaptive.SLOPE_EPS`.
pub const SLOPE_EPS: f64 = 6.0;
/// `terrain_gen.SEA`.
pub const SEA: f64 = 1024.0;
/// A group holds at most 256 triangles (u8 `GroupTriIndices`).
pub const GROUP_TRIS: usize = 256;

/// `terrain_mesh_adaptive.SPHERE_CODES`: tile -> (floor, top).
pub fn sphere_codes(tile: u8) -> Option<(i64, i64)> {
    match tile {
        3 => Some((0, 1)),
        5 => Some((1, 3)),
        9 => Some((2, 5)),
        17 => Some((3, 8)),
        _ => None,
    }
}

/// `terrain_mesh.XZ_PACK[lod]`: (offset, range, divisor).
pub fn xz_pack(lod: u32) -> (f64, f64, f64) {
    match lod {
        9 => (-128.0, 1024.0, 65536.0),
        10 => (-256.0, 1536.0, 65535.0),
        11 => (-512.0, 3072.0, 65535.0),
        12 => (-1024.0, 6144.0, 65535.0),
        13 => (-2048.0, 12288.0, 65535.0),
        _ => panic!("no XZ_PACK for LOD {lod}"),
    }
}

/// Raw u16 of a patch-local X / Z as the build writes it (`grid.rs`: `((local - off) * div / range)` rounded half to even), None outside
/// the box. One definition for every writer (the live converter `jc3_patchmesh` too), so a live-converted vertex equals the built one.
pub fn quant_xz(lod: u32, local: f64) -> Option<u16> {
    let (off, range, div) = xz_pack(lod);
    let r = ((local - off) * div / range).round_ties_even();
    (0.0..=65535.0).contains(&r).then_some(r as u16)
}
/// The patch-local X / Z of a raw u16 (`raw * range / div + off`).
pub fn dequant_xz(lod: u32, raw: u16) -> f64 {
    let (off, range, div) = xz_pack(lod);
    raw as f64 * range / div + off
}
/// Raw u16 of a world height as the build writes it (`grid.rs`: `(h + 128) * 65535 / 4352` rounded half to even), None outside 0..65535.
pub fn quant_y(y: f64) -> Option<u16> {
    let r = ((y + 128.0) * 65535.0 / 4352.0).round_ties_even();
    (0.0..=65535.0).contains(&r).then_some(r as u16)
}
/// The world height of a raw u16: `raw * YQ - 128`, as `vert_pos` reads a control vertex (the writer's corners).
pub fn dequant_y(raw: u16) -> f64 {
    raw as f64 * YQ - 128.0
}

/// `terrain_mesh.disp_range`: `64.0 * 2 ** (lod - 9)`.
pub fn disp_range(lod: u32) -> f64 {
    64.0 * (1u64 << (lod - 9)) as f64
}

/// The bounding sphere unit: `4 * 2 ** (lod - 9)`.
pub fn sphere_unit(lod: u32) -> i64 {
    4 * (1i64 << (lod - 9))
}
