//! The guards of the two writers, `slope_dirs`, and the 256-triangle group budget, against the synthetic dumps of `dump_surface.py --synthetic` / `--slope`.
//!
//! A guard is a refusal (`KernelError::Refused`, code 2): Python then builds the patch and raises the real message, so the ladder (`MESH_GUARDS`) stays Python's.
//! A PC without the dumps says so and passes.

mod common;

use common::*;
use jc3_core::seam::Case;
use jc3_surface::*;

/// Every guard of `write_mesh` has a hand-made mesh in the synthetic set: the kernel refuses it with the guard of Python's message (and a code).
#[test]
fn every_guard_has_its_code() {
    let files = set_cases("synth");
    if files.is_empty() {
        eprintln!("synth: no seam dumps: run tools/native/parity/dump_surface.py --synthetic (nothing compared)");
        return;
    }
    let h = height_sampler("synth");
    let mut seen: Vec<Guard> = Vec::new();
    for f in files.iter().filter(|f| file_name(f).starts_with("synth_g_")) {
        let c = Case::open(f).unwrap();
        let Some(e) = c.meta.get("error") else { continue };
        let want = expected_guard(e.as_str().unwrap(), c.meta["error_kind"].as_str().unwrap());
        let opts = MeshOpts { fans: c.num("fans") != 0.0, sphere_strict: c.num("sphere_strict") != 0.0, relax: c.num("relax") != 0.0, solid_share: true };
        match write_mesh(h, &mesh_of(&c), &opts, &mut NoSink) {
            Err(err @ SurfaceError::Guard(g, _)) => {
                assert_eq!(g, want, "{}: {err}", file_name(f));
                let k: jc3_core::KernelError = err.into();
                assert_eq!(k.code(), 2, "a guard is a refusal (Python builds the patch)");
                seen.push(g);
            }
            other => panic!("{}: want {want:?}, got {:?}", file_name(f), other.map(|_| "a written patch")),
        }
    }
    let all = [
        Guard::TooManyQuads,
        Guard::BadTile,
        Guard::MixedGroup,
        Guard::AtlasLimit,
        Guard::TexelSpacing,
        Guard::SphereCodeMax,
        Guard::SphereCodeVanilla,
        Guard::Buckets,
        Guard::SphereCentre,
        Guard::VertexLimit,
    ];
    for g in all {
        assert!(seen.contains(&g), "no hand-made mesh trips {g:?}");
    }
    let mut codes: Vec<i32> = all.iter().map(|g| g.code()).collect();
    codes.sort();
    codes.dedup();
    assert_eq!(codes, (1..=10).collect::<Vec<_>>(), "the codes are distinct and stable");
    assert_eq!(Guard::SolidShare.code(), 11); // (no guard of Python's: build/s3d/tools2/fuzz_strokes.py seed 833 trips it)
    eprintln!("write_mesh: {} guards, each refused as Python did", all.len());
}

/// The grid writer's own guards: texel spacing and the sphere code are in the dumps (`gs_*`, `gp_*`); the atlas / bucket limits cannot be reached with valid
/// inputs (the texel spacing guard stops a LOD 9 grid of more than 24 cells first), so they are tested at the function.
#[test]
fn grid_guards() {
    let files = set_cases("synth");
    if files.is_empty() {
        eprintln!("synth: no seam dumps (nothing compared)");
        return;
    }
    let h = height_sampler("synth");
    let mut seen: Vec<Guard> = Vec::new();
    for f in files.iter().filter(|f| file_name(f).starts_with("synth_g") && !file_name(f).starts_with("synth_g_")) {
        let c = Case::open(f).unwrap();
        let Some(e) = c.meta.get("error") else { continue };
        let want = expected_guard(e.as_str().unwrap(), c.meta["error_kind"].as_str().unwrap());
        let split = split_of(&c);
        let origin = c.array::<f64>("origin").data;
        let gi = GridIn { lod: c.num("lod") as u32, px: c.num("px") as i32, pz: c.num("pz") as i32, ox: origin[0], oz: origin[1], grid: c.num("grid") as usize, split: split.as_ref() };
        match build_patch(h, &gi, &mut NoSink) {
            Err(SurfaceError::Guard(g, _)) => {
                assert_eq!(g, want, "{}", file_name(f));
                seen.push(g);
            }
            other => panic!("{}: want {want:?}, got {:?}", file_name(f), other.map(|_| "a written patch")),
        }
    }
    assert!(seen.contains(&Guard::TexelSpacing) && seen.contains(&Guard::SphereCodeMax), "the grid dumps trip {seen:?}");
    assert!(matches!(check_limits(9, 512, 504, 10, "p"), Err(SurfaceError::Guard(Guard::AtlasLimit, _))));
    assert!(matches!(check_limits(9, 512, 496, 956, "p"), Err(SurfaceError::Guard(Guard::AtlasLimit, _))));
    assert!(check_limits(9, 512, 496, 955, "p").is_ok());
    assert!(check_limits(10, 512, 9000, 9000, "p").is_ok(), "the limits are LOD 9's");
}

#[test]
fn slope_dirs_are_bit_equal() {
    let mut n = 0;
    for set in ["synth", "hm_island", "europe"] {
        let path = jc3_core::seam::seam_dir(KERNEL).join(format!("slope_{set}.seam"));
        if !path.exists() {
            eprintln!("{set}: no slope dump (nothing compared)");
            continue;
        }
        let c = Case::open(&path).unwrap();
        let (x, z, t) = (c.array::<f64>("x").data, c.array::<f64>("z").data, c.array::<f64>("t").data);
        let want = c.array::<i8>("dirs").data;
        let mut got = vec![[0i8; 3]; x.len()];
        slope_dirs(height_sampler(set), &x, &z, t[0], t[1], &mut got);
        let flat: Vec<i8> = got.iter().flatten().copied().collect();
        let bad = flat.iter().zip(&want).filter(|(a, b)| a != b).count();
        assert_eq!(flat.len(), want.len());
        assert_eq!(bad, 0, "{set}: {bad} of {} direction components differ", want.len());
        n += x.len();
    }
    eprintln!("slope_dirs: {n} points bit-equal");
}

/// The group budget (a group holds at most 256 triangles; one over turns its fans back into two triangles) cannot trip with tiles of at most 17 texels (a fan has at
/// most 64 triangles, a group two quads), so Python never reaches it. The rule is tested at its function and, with the limit lowered, through the whole writer:
/// every fan dropped must give exactly the patch written with fans off.
#[test]
fn group_budget_turns_fans_back_into_two_triangles() {
    let mut polys = vec![Some(vec![]), Some(vec![]), None];
    let mut ntri = vec![130usize, 126, 2];
    group_budget(&[vec![0, 1], vec![2]], &mut ntri, &mut polys, 256);
    assert_eq!(ntri, vec![130, 126, 2], "256 is within the budget");
    ntri[1] = 127;
    group_budget(&[vec![0, 1], vec![2]], &mut ntri, &mut polys, 256);
    assert_eq!(ntri, vec![2, 2, 2]);
    assert!(polys[0].is_none() && polys[1].is_none());

    let path = jc3_core::seam::seam_dir(KERNEL).join("synth_ad_10_42_slope_300_1_0.seam");
    if !path.exists() {
        eprintln!("no synthetic dump (nothing compared)");
        return;
    }
    let c = Case::open(&path).unwrap();
    let h = height_sampler("synth");
    let cm = mesh_of(&c);
    let on = write_mesh(h, &cm, &MeshOpts { fans: true, ..Default::default() }, &mut NoSink).unwrap();
    assert!(on.stats.fans > 0, "the case should have fan quads");
    let off = write_mesh(h, &cm, &MeshOpts { fans: false, ..Default::default() }, &mut NoSink).unwrap();
    let limited = write_mesh_limited(h, &cm, &MeshOpts { fans: true, ..Default::default() }, 4, &mut NoSink).unwrap();
    assert_eq!(limited.stats.fans, 0);
    assert_eq!(limited.ntri, 2 * cm.quads.len());
    assert_eq!(bytemuck::cast_slice::<_, u8>(&limited.qinfo), bytemuck::cast_slice::<_, u8>(&off.qinfo));
    assert_eq!(limited.disp, off.disp);
    assert_eq!(limited.tmap, off.tmap);
    assert_eq!(limited.normal, off.normal);
    assert_eq!(limited.ibuf, off.ibuf);
    assert!(on.ntri > off.ntri);
}

/// `TileStore` keeps exactly the arrays the sink was given, in call order: its tiles digest to what a closure saw, for both writers.
#[test]
fn tile_store_keeps_the_tiles_in_call_order() {
    let files = [("synth_ad_10_42_slope_300_1_0", true), ("synth_gs_10_4_21_g16_k1", false)];
    for (name, mesh) in files {
        let path = jc3_core::seam::seam_dir(KERNEL).join(format!("{name}.seam"));
        if !path.exists() {
            eprintln!("{name}: no synthetic dump (nothing compared)");
            continue;
        }
        let c = Case::open(&path).unwrap();
        let h = height_sampler("synth");
        let (mut seen, mut store) = (Vec::new(), TileStore::default());
        if mesh {
            write_mesh(h, &mesh_of(&c), &MeshOpts::default(), &mut |v: &TileView<'_>| seen.push(tile_digest(v.xw, v.zw, v.y, v.n))).unwrap();
            write_mesh(h, &mesh_of(&c), &MeshOpts::default(), &mut store).unwrap();
        } else {
            let split = split_of(&c);
            let o = c.array::<f64>("origin").data;
            let gi = GridIn { lod: c.num("lod") as u32, px: c.num("px") as i32, pz: c.num("pz") as i32, ox: o[0], oz: o[1], grid: c.num("grid") as usize, split: split.as_ref() };
            build_patch(h, &gi, &mut |v: &TileView<'_>| seen.push(tile_digest(v.xw, v.zw, v.y, v.n))).unwrap();
            build_patch(h, &gi, &mut store).unwrap();
        }
        assert!(!seen.is_empty());
        let kept: Vec<u64> = (0..store.tiles.len()).map(|i| {
            let v = store.view(i);
            tile_digest(v.xw, v.zw, v.y, v.n)
        }).collect();
        assert_eq!(kept, seen, "{name}");
        assert_eq!(kept, c.array::<u64>("h_tile").data, "{name}: and both are Python's");
    }
}

/// Small rules of the writers, at their functions: the shelf packer, the atlas UV pair, the tile's lower triangle, fan triangles.
#[test]
fn small_rules() {
    // _pack: tallest first, 512 wide rows, the atlas height a multiple of 8
    let (pos, ah) = pack(&[(18, 18), (18, 18), (4, 4)]);
    assert_eq!(pos, vec![(0, 0), (18, 0), (36, 0)]);
    assert_eq!(ah, 24);
    let (pos, _) = pack(&vec![(18, 18); 29]);
    assert_eq!(pos[28], (0, 18), "28 tiles of 18 fill a 512 wide row, the 29th starts the next");
    // uv(): int((s + 0.5) * 65536 / aw), capped at 65535
    assert_eq!(atlas_uv(0, 0, 512, 248), (64, 132));
    assert_eq!(atlas_uv(511, 247, 512, 248), (65472, 65403), "247.5 * 65536 / 248 = 65403.87 truncates");
    assert_eq!(atlas_uv(511, 247, 512, 247), (65472, 65535), "a texel centre past the last row is capped");
    // the lower triangle of a tile includes the diagonal; the gutter runs past 1
    let t = Tile::new(3);
    assert_eq!(t.toff, vec![0.0, 0.5, 1.0, 1.5]);
    assert!(t.lower[4 + 1] && t.lower[2 * 4 + 1] && !t.lower[4 + 2]);
    assert_eq!(fan_tri(5, 4), (5, 4, 0));
    assert_eq!(sphere_codes(17), Some((3, 8)));
    assert_eq!(sphere_codes(4), None);
}
