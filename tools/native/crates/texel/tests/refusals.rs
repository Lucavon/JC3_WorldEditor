//! What the texel kernel refuses, and with which error code: every one of these is a `KernelError::Refused` (code 2), and the patch (or the run, for a table) fails with
//! its text. The corpus and the synthetic cases hold no refusal; these are the calls and tables the kernel cannot take.

use jc3_core::{KernelError, Noise};
use jc3_texel::climate::Raster;
use jc3_texel::coast::DistWindow;
use jc3_texel::kernel::{BlockIn, ClimateTables, Ground, Kernel, PatchData, Tables};
use jc3_texel::paint::{Look, PaintLayer, PaintTables};
use jc3_texel::sites::{Corridor, Shape, Site, Sites};
use jc3_texel::{Palette, N_CLASSES};

struct Flat;
impl Ground for Flat {
    fn height(&self, _k: usize, _i: usize, _x: f64, _z: f64) -> f64 {
        1030.0
    }
}

const MATS: [i64; 6] = [8, 948, 74, 957, 1011, 210];

fn tables<'a>(g: &'a dyn Ground, table: &'a [f64], forest: bool) -> Tables<'a> {
    let mut mat = [0i64; N_CLASSES];
    for (i, m) in mat.iter_mut().enumerate() {
        *m = MATS[i % MATS.len()];
    }
    Tables::new(g, forest, true, 1024.0, [480.0, 620.0], [55.0, 7.0], 16.0, Noise::new(table).unwrap(), Noise::new(table).unwrap(), mat, vec![None; N_CLASSES])
}

fn corridor(half: Option<f64>, clear: f64, pad: bool) -> Corridor {
    Corridor { points: (0..40).map(|i| [i as f64 * 4.0, 50.0]).collect(), clear, half, road_half: None, ramp: None, pad, yard: true, flat: vec![] }
}

fn run(t: &Tables, p: &PatchData, n: usize) -> Result<(), KernelError> {
    let x: Vec<f64> = (0..n).map(|i| (i % 70) as f64 * 2.0).collect();
    let z: Vec<f64> = (0..n).map(|i| (i / 70) as f64 * 2.0).collect();
    let y = vec![1030.0; n];
    let ny = vec![0.95; n];
    let b = [BlockIn { x: &x, z: &z, y: &y, ny: &ny, off: 0, roofed: &[], rock: &[], coast: 0, boxes: u32::MAX, kinds: u32::MAX }];
    let mut cls = vec![0u8; n];
    let mut mem = vec![0.0; n * p.mats.len()];
    Kernel::new().texel_classes(t, p, &b, &mut cls, &mut mem)
}

fn refused(r: Result<(), KernelError>) -> String {
    match r {
        Err(e @ KernelError::Refused(_)) => {
            assert_eq!(e.code(), 2);
            e.to_string()
        }
        other => panic!("expected a refusal, got {other:?}"),
    }
}

#[test]
fn a_pad_corridor_without_half_is_refused() {
    let table = vec![0.0; 65536];
    let mut t = tables(&Flat, &table, false);
    t.sites = Some(Sites { sites: vec![], corridors: vec![corridor(None, 14.0, true)] }.into());
    assert!(refused(t.prepare().map(|_| ())).contains("half"));
}

#[test]
fn a_palette_of_more_than_64_variants_is_refused() {
    let table = vec![0.0; 65536];
    let mut t = tables(&Flat, &table, false);
    t.class_pal[2] = Some(Palette { items: (0..65).map(|i| (i as i64, 0.0)).collect() });
    assert!(refused(t.prepare()).contains("65 variants"));
}

#[test]
fn a_material_missing_from_mats_is_refused() {
    let table = vec![0.0; 65536];
    let mut t = tables(&Flat, &table, false);
    t.prepare().unwrap();
    let mats = [8i64, 948]; // class_mat names 74, 957, ...: Python would raise a KeyError on `col[m]`
    let p = PatchData { mats: &mats, active: &[], coast: &[], boxes: &[], kinds: &[], rock: false };
    assert!(refused(run(&t, &p, 100)).contains("MATS"));
}

#[test]
fn a_call_over_4096_texels_with_a_corridor_python_would_bin_differently_is_refused() {
    let table = vec![0.0; 65536];
    let mut t = tables(&Flat, &table, false);
    // half 40 m but a clearing of only 10 m: the pad edge lies beyond the segment test's reach (clear + 1), so Python's binned distance would change the pad
    t.sites = Some(Sites { sites: vec![], corridors: vec![corridor(Some(40.0), 10.0, true)] }.into());
    t.prepare().unwrap();
    let p = PatchData { mats: &MATS, active: &[], coast: &[], boxes: &[], kinds: &[], rock: false };
    assert!(run(&t, &p, 4000).is_ok(), "below 4,096 points Python tests the whole box and so does the kernel");
    assert!(refused(run(&t, &p, 5000)).contains("binned"));
}

#[test]
fn a_coast_window_that_does_not_hold_the_texels_is_refused() {
    let table = vec![0.0; 65536];
    let mut t = tables(&Flat, &table, false);
    t.beach_reach = Some(24.0);
    t.prepare().unwrap();
    let d = vec![10.0f32; 6 * 6];
    let w = [DistWindow { bbox: [-1e6, -1e6, 1e6, 1e6], i0: 1000, j0: 1000, ni: 6, nj: 6, d: &d }]; // nodes at 4000 m and beyond; the texels are at 0..140 m
    let p = PatchData { mats: &MATS, active: &[], coast: &w, boxes: &[], kinds: &[], rock: false };
    assert!(refused(run(&t, &p, 100)).contains("window"));
}

#[test]
fn a_coast_window_without_the_pad_round_the_call_is_refused() {
    let table = vec![0.0; 65536];
    let mut t = tables(&Flat, &table, false);
    t.beach_reach = Some(24.0);
    t.prepare().unwrap();
    let d = vec![10.0f32; 64 * 64];
    // the nodes the texels (0..140 m) read are in the array, but the window's box reaches only 20 m past them and the pad of a 24 m coast is 80 m (3 x 24 + 8)
    let w = [DistWindow { bbox: [-20.0, -20.0, 160.0, 160.0], i0: 0, j0: 0, ni: 64, nj: 64, d: &d }];
    let p = PatchData { mats: &MATS, active: &[], coast: &w, boxes: &[], kinds: &[], rock: false };
    assert!(refused(run(&t, &p, 100)).contains("pad"));
    let w = [DistWindow { bbox: [-81.0, -81.0, 221.0, 221.0], i0: 0, j0: 0, ni: 64, nj: 64, d: &d }];
    let p = PatchData { mats: &MATS, active: &[], coast: &w, boxes: &[], kinds: &[], rock: false };
    assert!(run(&t, &p, 100).is_ok());
}

#[test]
fn a_climate_raster_window_that_does_not_hold_the_call_is_refused() {
    let table = vec![0.0; 65536];
    let mut t = tables(&Flat, &table, false);
    let q: Vec<f64> = (0..129).map(|i| i as f64 / 128.0 - 0.5).collect();
    let fp: Vec<f64> = (0..129).map(|i| i as f64 / 128.0).collect();
    let data = vec![255u8; 2 * 2 * 2];
    let raster = Raster { data: &data, rows: 64, cols: 64, zones: 2, w_rows: 2, w_cols: 2, r0: 40, c0: 40, texel: 32.0, ox: 0.0, oz: 0.0 }; // rows 40..42; the texels are in rows 0..5
    let mut zones = vec![jc3_texel::climate::ZoneTables::new(); 2];
    for z in zones.iter_mut() {
        z.variants = vec![Palette { items: vec![(8, 0.0)] }; N_CLASSES];
    }
    t.climate = Some(ClimateTables {
        zones,
        tl_lo: vec![480.0; 2],
        tl_hi: vec![620.0; 2],
        fo_lo: vec![8.0; 2],
        fo_hi: vec![30.0; 2],
        canopy: vec![1.0; 2],
        has_bank: false,
        has_bed: false,
        q: &q,
        fp: &fp,
        dither: Noise::new(&table).unwrap(),
        raster,
    });
    t.prepare().unwrap();
    let p = PatchData { mats: &MATS, active: &[true, true], coast: &[], boxes: &[], kinds: &[], rock: false };
    assert!(refused(run(&t, &p, 100)).contains("raster"));
}

#[test]
fn more_than_64_paint_layers_are_refused() {
    let table = vec![0.0; 65536];
    let mut t = tables(&Flat, &table, false);
    let layer = PaintLayer { stack: None, slope: [0.0, 90.0], height: [-1000.0, 3000.0], look: Look::Class(2), canopy: 0.0 };
    t.paint = Some(PaintTables { x0: 0.0, z0: 0.0, layers: vec![layer; 65], clump: Noise::new(&table).unwrap() });
    assert!(refused(t.prepare()).contains("65 paint layers"));
}

#[test]
fn bad_input_is_not_a_refusal() {
    let table = vec![0.0; 65536];
    let t = tables(&Flat, &table, false);
    let p = PatchData { mats: &MATS, active: &[], coast: &[], boxes: &[], kinds: &[], rock: false };
    // prepare() was not called
    let e = run(&t, &p, 10).unwrap_err();
    assert_eq!(e.code(), 3);
    // an output array of the wrong size
    let mut t = tables(&Flat, &table, false);
    t.sites = Some(
        Sites {
            sites: vec![Site { x: 0.0, z: 0.0, yaw: 0.0, length: 1.0, width: 1.0, clear: 20.0, shape: Shape::Rect, corner: 0.25, asphalt: false, gravel: false }],
            corridors: vec![],
        }
        .into(),
    );
    t.prepare().unwrap();
    let (x, z, y, ny) = ([0.0; 4], [0.0; 4], [1030.0; 4], [0.9; 4]);
    let b = [BlockIn { x: &x, z: &z, y: &y, ny: &ny, off: 0, roofed: &[], rock: &[], coast: 0, boxes: 0, kinds: 0 }];
    let (mut cls, mut mem) = (vec![0u8; 3], vec![0.0; 4 * MATS.len()]);
    let e = Kernel::new().texel_classes(&t, &p, &b, &mut cls, &mut mem).unwrap_err();
    assert_eq!(e.code(), 3);
}
