//! S3D-ENG (LOD 10 sculpt children): `fan_polygons` finds a T vertex at LOD 10, where re-quantised vertices are not a whole number of raw steps
//! from the corners (4 m = 170.66 raw), within `FAN_RAW_TOL`; LOD 9 keeps the exact test.
//! Mutation proof (S3D-K2 review): with `FAN_RAW_TOL = 1e-6` (the old exact test at LOD 10) `lod10_requantised_t_vertex_fans` FAILS and the
//! other two pass (run 2026-11-17 on a scratch copy, build/s3d/eng/l10/mut).

use jc3_core::{ControlMesh, ControlQuad, ControlVertex};
use jc3_surface::{fan_polygons, quant_xz, FanKind, FAN_RAW_TOL};

/// A 64 m quad (tile 17: 4 m texels) at x 0..64, z 0..64, and two 32 m quads east of it sharing its x = 64 edge, which put a T vertex at z = `tz` on it.
fn mesh(lod: u8, tz_raw: Option<i32>) -> ControlMesh {
    let q = |m: f64| quant_xz(lod as u32, m).unwrap() as i32;
    let mut cm = ControlMesh { lod, size: 512.0 * f64::from(1u32 << (lod - 9)), ..Default::default() };
    let mut v = |x: i32, z: i32| {
        cm.verts.push(ControlVertex { xr: x, yr: 30000, zr: z, dir: [0, 127, 0] });
        (cm.verts.len() - 1) as u32
    };
    let (a, b, c, d) = (v(q(0.0), q(0.0)), v(q(64.0), q(0.0)), v(q(0.0), q(64.0)), v(q(64.0), q(64.0)));
    let t = v(q(64.0), tz_raw.unwrap_or(q(32.0)));
    let (e, f, g) = (v(q(96.0), q(0.0)), v(q(96.0), q(32.0)), v(q(96.0), q(64.0)));
    let quad = |vv: [u32; 4], tile: u8| ControlQuad { v: vv, tile, cells: vec![], leaf: (0, 0, 0), param: [[0.0; 2]; 4] };
    cm.quads.push(quad([a, b, c, d], 17));
    cm.quads.push(quad([b, e, t, f], 9));
    cm.quads.push(quad([t, f, d, g], 9));
    cm.groups = vec![(0, None), (1, None), (2, None)];
    cm
}

fn t_texels(cm: &ControlMesh) -> Option<Vec<(i32, i32)>> {
    fan_polygons(cm)[0].as_ref().map(|p| p.iter().filter(|fv| fv.kind == FanKind::T).map(|fv| (fv.s, fv.t)).collect())
}

#[test]
fn lod9_exact_t_vertex_fans() {
    assert_eq!(t_texels(&mesh(9, None)), Some(vec![(16, 8)]));
}

#[test]
fn lod10_requantised_t_vertex_fans() {
    // 32 m at LOD 10 is not a whole number of steps from the corners: the old exact test gave no fan (a crack where the quad draws flat)
    assert_eq!(t_texels(&mesh(10, None)), Some(vec![(16, 8)]));
}

#[test]
fn lod10_t_vertex_off_the_texel_stays_two_triangles() {
    let q32 = quant_xz(10, 32.0).unwrap() as i32;
    let off = FAN_RAW_TOL.ceil() as i32 + 3;
    assert_eq!(t_texels(&mesh(10, Some(q32 + off))), None);
    assert_eq!(t_texels(&mesh(9, Some(quant_xz(9, 32.0).unwrap() as i32 + 1))), None);
}
