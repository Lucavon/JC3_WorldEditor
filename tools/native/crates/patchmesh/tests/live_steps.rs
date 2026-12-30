//! A project's strokes drawn again step by step, as the game's worker does: the dabs, the patches' meshes and their conversion for the engine, with the
//! searches kept from step to step (`s3d_keep_searches`) and without: the same bits, and what a step costs.
//! `live_steps_hill`, `live_steps_hill_whole`: every tool on a small hill at the border of two patches, with undo, redo and a changed ground in between; no files needed.
//! `the_patches_left_alone_stay_as_they_are`: work under a long bridge whose layers reach three patches along it: what the volume calls unchanged is (`s3d_patch_same`).
//! `live_steps_project`: `S3D_FAST_PREVIEW` = a preview.json, `S3D_FAST_STROKES` = its strokes.jsonl (read only), `S3D_STEP_LAST` = how many of the last
//! strokes, `S3D_STEP_DABS` = path points a step, `S3D_STEP_UNCHECKED` = the times alone.
//! `cargo test --release -p jc3-patchmesh --test live_steps -- --ignored --nocapture --test-threads 1`.

use jc3_core::solid::{column_top, nearest, reaches, solve_quad, Ground as _};
use jc3_patchmesh::capi::{pm_convert, pm_free, PmIn, PmOut, PmSolveFn, PM_ABI};
use jc3_sculpt3d::brush::{Brush, Dab, Tool, TOOL_NAMES};
use jc3_sculpt3d::ground::Ground;
use jc3_sculpt3d::io;
use jc3_sculpt3d::preview::{ground_sampler, patch_preview, patch_same, PreviewMesh, PreviewOpts};
use jc3_sculpt3d::volume::Volume;
use std::collections::HashMap;
use std::time::Instant;

fn ms(t: Instant) -> f64 {
    t.elapsed().as_secs_f64() * 1e3
}

/// What the file's ground gives the converter: a material word every 2 m of the patch.
struct Words(Vec<f64>, Vec<u32>, Vec<f64>);

impl Words {
    fn new(ox: f64, oz: f64) -> Words {
        let at = |i: usize| (ox + 2.0 * (i % 256) as f64 + 1.0, oz + 2.0 * (i / 256) as f64 + 1.0);
        Words((0..65536).flat_map(|i| [at(i).0, at(i).1]).collect(), (0..65536u32).map(|i| 0xd | (i / 7 % 90) << 4 | 7 << 14 | 1023 << 17).collect(), (0..65536).flat_map(|_| [1100.0, 1.0]).collect())
    }
}

/// The preview as the game hands it to `pm_convert`: every byte of the patch's arrays, then the solve's and the ground texels' ms.
fn converted(v: &Volume, m: &PreviewMesh, (px, pz, ox, oz): (i32, i32, f64, f64), tpl: &[u8], w: &Words) -> (Vec<u8>, f64, f64) {
    let pos: Vec<f32> = m.pos.iter().flat_map(|p| p.map(|c| c as f32)).collect();
    let nrm: Vec<f32> = m.dirs.iter().flat_map(|d| d.map(|c| (c as f64 / 127.0) as f32)).collect();
    let quads: Vec<u32> = m.quads.iter().flat_map(|q| [q[0], q[2], q[3], q[1]]).collect();
    let solid: Vec<u8> = m.solid.iter().map(|&s| s as u8).collect();
    let pin = PmIn {
        abi: PM_ABI, lod: 9, px, pz, ox, oz, bbox_xz: [ox - 64.0, oz - 64.0, ox + 576.0, oz + 576.0], pos: pos.as_ptr(), nrm: nrm.as_ptr(), mat: std::ptr::null(),
        nverts: m.pos.len() as u32, quads: quads.as_ptr(), nquads: m.quads.len() as u32, tris: std::ptr::null(), ntris: 0, default_mat: 5,
        template_: if tpl.is_empty() { std::ptr::null() } else { tpl.as_ptr() }, template_len: tpl.len() as u32, margin: 0.0, skirt_sides: 0, skirt_pad: 0, skirt_depth: 3.0,
        skirt_lip: 0.03, quad_tiles: m.tiles.as_ptr(), quad_solid: solid.as_ptr(),
        solve_fn: Some(unsafe { std::mem::transmute::<_, PmSolveFn>(jc3_sculpt3d::capi::s3d_solve_texels as unsafe extern "C" fn(_, _, _, _, _, _, _, _, _) -> _) }),
        solve_user: v as *const Volume as *mut std::ffi::c_void,
        ground_fn: Some(unsafe {
            std::mem::transmute::<_, jc3_patchmesh::capi::PmGroundFn>(jc3_sculpt3d::capi::s3d_ground_texels as unsafe extern "C" fn(_, _, _, _, _, _, _, _, _, _) -> _)
        }),
        old_xz: w.0.as_ptr(),
        old_word: w.1.as_ptr(),
        n_old: w.1.len() as u64,
        bare: std::ptr::null(),
        old_yn: w.2.as_ptr(),
    };
    unsafe fn b<T>(p: *const T, n: usize) -> &'static [u8] {
        std::slice::from_raw_parts(p as *const u8, n * std::mem::size_of::<T>())
    }
    unsafe {
        let mut o: *mut PmOut = std::ptr::null_mut();
        assert_eq!(pm_convert(&pin, &mut o), 0, "9_{px}_{pz}");
        let r = &*o;
        let (at, mt, nt) = ((r.aw * r.ah) as usize, (r.mw * r.mh) as usize, r.ntris as usize);
        let all = [
            b(r.indices, (r.nindices * r.index_size) as usize), b(r.vertices, 8 * r.nrecords as usize), b(r.positions, 12 * r.npositions as usize),
            b(r.quad_infos, 24 * r.nquads as usize), b(r.prims, 4 * nt), b(r.buckets, 18 * r.nbuckets as usize), b(r.disp, at), b(r.normal, at), b(r.tmap, at),
            b(r.material, mt), b(r.color, mt), b(r.collision, r.collision_len as usize),
        ].concat();
        let t = (r.solve_ms, r.ground_ms);
        pm_free(o);
        (all, t.0, t.1)
    }
}

/// A patch: its indices and its origin (m).
type Key = (i32, i32, f64, f64);
/// Its mesh, the converted bytes (none without a sculpt quad) and what they cost, in words.
type Made = (PreviewMesh, Vec<u8>, String);

/// The patches `keys` at once, each on a thread of its own, as the worker does.
fn made(v: &Volume, keys: &[Key], o: &PreviewOpts, tpl: &[u8]) -> Vec<Made> {
    let one = move |k: Key| {
        let t = Instant::now();
        let m = patch_preview(v, 9, k.0, k.1, k.2, k.3, o).unwrap();
        let t_mesh = ms(t);
        if m.solid.iter().all(|&s| s == 0) {
            return (m, Vec::new(), String::new());
        }
        let w = Words::new(k.2, k.3);
        let t = Instant::now();
        let (bytes, t_solve, t_ground) = converted(v, &m, k, tpl, &w);
        let say = format!(", 9_{}_{} mesh {t_mesh:.1} + convert {:.1} (texels {t_solve:.1}, ground {t_ground:.1}), {} quads", k.0, k.1, ms(t), m.quads.len());
        (m, bytes, say)
    };
    std::thread::scope(|s| {
        let t: Vec<_> = keys.iter().map(|&k| s.spawn(move || one(k))).collect();
        t.into_iter().map(|t| t.join().unwrap()).collect()
    })
}

/// The volume that kept its searches (`got`) made what the one that keeps nothing made (`plain`), bit for bit.
fn same(what: &str, keys: &[Key], got: &[Made], plain: &[Made]) {
    for (k, ((m, b, _), (q, c, _))) in keys.iter().zip(got.iter().zip(plain)) {
        assert!(q.pos == m.pos && q.quads == m.quads && q.solid == m.solid && q.dirs == m.dirs && q.tiles == m.tiles, "{what}, 9_{}_{}: another mesh with the searches kept", k.0, k.1);
        assert!(b == c, "{what}, 9_{}_{}: other texels with the searches kept", k.0, k.1);
    }
}

/// What the game shows of each patch: the mesh made last. It leaves a patch out of a step that the volume says stays the same (`patch_same`).
type Shown = HashMap<(i32, i32), Made>;

/// `made`, and that every patch the volume calls the same is.
fn made_again(v: &Volume, keys: &[Key], o: &PreviewOpts, tpl: &[u8], shown: &mut Shown, what: &str) -> Vec<Made> {
    let left: Vec<bool> = keys.iter().map(|k| patch_same(v, k.2, k.3).unwrap()).collect();
    let mut got = made(v, keys, o, tpl);
    for ((k, g), left) in keys.iter().zip(&mut got).zip(left) {
        let was = shown.insert((k.0, k.1), g.clone());
        if left {
            let was = was.unwrap_or_else(|| panic!("{what}: 9_{}_{} was never made", k.0, k.1));
            same(&format!("{what}, called unchanged"), &[*k], std::slice::from_ref(&was), std::slice::from_ref(g));
            g.2 += " (unchanged)";
        }
    }
    got
}

/// `brush` along `dabs`, `per` points a step, on a volume that keeps its searches and on one that does not; the steps' whole times (ms).
#[allow(clippy::too_many_arguments)]
fn steps(v: &mut Volume, plain: Option<&mut Volume>, shown: &mut Shown, (brush, dabs): (Brush, &[Dab]), per: usize, org: f64, o: &PreviewOpts, tpl: &[u8], say: bool) -> Vec<f64> {
    let mut plain = plain;
    let mut out = Vec::new();
    let hashes = std::env::var_os("S3D_STEP_HASH").is_some(); // to compare two builds of the code
    v.begin_stroke(brush);
    if let Some(p) = &mut plain {
        p.begin_stroke(brush);
    }
    for (n, step) in dabs.chunks(per).enumerate() {
        let t = Instant::now();
        let (mut lo, mut hi) = ([f64::MAX; 3], [f64::MIN; 3]);
        for d in step {
            v.dab(*d).unwrap();
            for c in 0..3 {
                lo[c] = lo[c].min(d.p[c] - 3.0 * brush.radius);
                hi[c] = hi[c].max(d.p[c] + 3.0 * brush.radius);
            }
        }
        let mut all = ms(t);
        let mut line = format!("  step {n}: dabs {all:.1} ms");
        for d in step {
            if let Some(p) = &mut plain {
                p.dab(*d).unwrap();
            }
        }
        let r = v.mesh_reach([lo[0], lo[2], hi[0], hi[2]], lo[1]);
        let at = |x: f64| ((x - org) / 512.0).floor() as i32;
        let keys: Vec<Key> = (at(lo[0] - r)..=at(hi[0] + r))
            .flat_map(|px| (at(lo[2] - r)..=at(hi[2] + r)).map(move |pz| (px, pz, org + 512.0 * px as f64, org + 512.0 * pz as f64)))
            .collect();
        let what = format!("{} step {n}", brush.tool.name());
        let t = Instant::now();
        let got = if plain.is_some() { made_again(v, &keys, o, tpl, shown, &what) } else { made(v, &keys, o, tpl) };
        all += ms(t);
        line += &format!(", {:.1} ms in all", ms(t));
        for (k, (_, bytes, say)) in keys.iter().zip(&got) {
            line += say;
            if hashes && !bytes.is_empty() {
                let fnv = |h: u64, b: &u8| (h ^ *b as u64).wrapping_mul(0x0000_0100_0000_01b3);
                eprintln!("bytes {n} 9_{}_{} {} {:016x}", k.0, k.1, bytes.len(), bytes.iter().fold(0xcbf2_9ce4_8422_2325, fnv));
            }
        }
        if let Some(p) = &plain {
            same(&what, &keys, &got, &made(p, &keys, o, tpl));
        }
        if say {
            eprintln!("{line}");
        }
        out.push(all);
    }
    v.end_stroke();
    if let Some(p) = &mut plain {
        p.end_stroke();
    }
    out
}

/// A hill on the border x = 0 between the patches (0, 0) and (1, 0) (origins (-512, -512) and (0, -512)), with a 12 m bank along it and bumps.
fn hill_at(x: f64, z: f64) -> f64 {
    let z = z + 256.0;
    30.0 + 40.0 * (-(x * x + z * z) / 4000.0).exp() + 12.0 / (1.0 + (-z / 2.5).exp()) + 1.5 * (x / 9.0).sin() * (z / 7.0).cos()
}

/// Its height every 2 m of the box x0 .. x1, z0 .. z1, columns and rows, as `set_ground_region` takes them.
fn hill(x0: i32, z0: i32, x1: i32, z1: i32) -> (Vec<f32>, usize, usize) {
    let (cols, rows) = (((x1 - x0) / 2 + 1) as usize, ((z1 - z0) / 2 + 1) as usize);
    ((0..cols * rows).map(|i| hill_at((x0 + 2 * (i % cols) as i32) as f64, (z0 + 2 * (i / cols) as i32) as f64) as f32).collect(), cols, rows)
}

/// The highest point of the rock over (x, z).
fn surface(v: &Volume, x: f64, z: f64) -> f64 {
    (0..800).map(|i| 120.0 - 0.25 * i as f64).find(|&y| v.field([x, y, z]) < 0.0).expect("rock")
}

/// The searches the mesher and the texels make, at 300 points that stay where they are, within 9 m of the bare hill's surface around the strokes: a kept
/// answer that a change should have taken shows here even where no vertex moved with it.
fn asked(v: &Volume) -> Vec<u64> {
    let mut flat = [0f32; 4];
    let h = ground_sampler(v, &mut flat).unwrap();
    let mut out = Vec::new();
    let mut say = |a: Option<(f64, [f64; 3])>| out.extend(a.map_or([1, 0, 0, 0], |(t, d)| [t.to_bits(), d[0].to_bits(), d[1].to_bits(), d[2].to_bits()]));
    for i in 0..300 {
        let f = |k: f64| (0.5 + k * i as f64).fract();
        let (x, z) = (-24.0 + 48.0 * f(0.819_172_5), -280.0 + 48.0 * f(0.671_043_6));
        let p = [x, hill_at(x, z) - 9.0 + 18.0 * f(0.549_700_5), z];
        let reach = [2.0, 4.0, 12.0][i % 3];
        for fixed in [(false, false), (true, false), (false, true), (true, true)] {
            say(nearest(v, &h, p, reach, fixed));
        }
        say(reaches(v, &h, p, reach, (false, false)).then_some((1.0, p)));
        say(Some((column_top(v, &h, h.ground(x, z), x, z), p)));
        let q = solve_quad(v, &h, &[p, [x + 1.0, p[1], z]], &[[0.0, 1.0, 0.0], [0.6, 0.0, 0.8]]);
        (0..2).for_each(|k| say(Some((q.0[k], q.1[k]))));
        (0..2).for_each(|k| say(Some((q.2[k], p))));
    }
    out
}

/// Every tool draws a short stroke over the border, meshed after every two points; after each stroke undo and redo, now and then another ground.
#[test]
fn live_steps_hill() {
    hill_strokes((0..TOOL_NAMES.len()).map(|t| (t, 0)));
}

/// ... and the tools whose stroke is one shape (flag 8, as the game draws; an extrude always is one, add, carve and optimize never are).
#[test]
fn live_steps_hill_whole() {
    let whole = (0..TOOL_NAMES.len()).filter(|&t| ![Tool::Add, Tool::Carve, Tool::Optimize, Tool::Extrude].iter().any(|&o| o as usize == t));
    hill_strokes(whole.map(|t| (t, 8)));
}

fn hill_strokes(strokes: impl Iterator<Item = (usize, u32)>) {
    let keys: [Key; 2] = [(0, 0, -512.0, -512.0), (1, 0, 0.0, -512.0)];
    let o = PreviewOpts::default();
    let mut two: Vec<Volume> = [true, false]
        .map(|keep| {
            let mut v = Volume::new(0.5, Ground::Flat(0.0)).unwrap();
            let (data, cols, rows) = hill(-544, -544, 544, 32);
            v.set_ground_grid(data, cols, rows, -544.0, -544.0, 2.0, false, 1).unwrap();
            v.keep_searches(keep);
            v
        })
        .into();
    // both volumes' patches: the same bits
    let shown = std::cell::RefCell::new(Shown::new());
    let look = |two: &[Volume], what: &str| -> Vec<Made> {
        let got = made_again(&two[0], &keys, &o, &[], &mut shown.borrow_mut(), what);
        same(what, &keys, &got, &made(&two[1], &keys, &o, &[]));
        // (the meshing dropped what the changes since the last one take: the answers asked now are the kept ones where they still hold)
        assert!(asked(&two[0]) == asked(&two[1]), "{what}: another answer with the searches kept");
        got
    };
    let differ = |a: &[Made], b: &[Made]| a.iter().zip(b).any(|(a, b)| a.1 != b.1);
    let mut log: Vec<String> = Vec::new();
    let mut before = look(&two, "the bare hill");
    for (t, flags) in strokes {
        let (tool, name) = (Tool::from_i32(t as i32).unwrap(), format!("{}{}", TOOL_NAMES[t], if flags == 0 { "" } else { ", whole" }));
        let (radius, strength, hardness, param) = match tool {
            Tool::Fill | Tool::Carve => (4.0, 1.0, 0.5, 0.0),
            Tool::Tunnel => (4.0, 1.0, 0.6, 0.6),
            Tool::Extrude => (4.0, 1.0, 0.0, 3.0),
            Tool::Grab => (4.0, 1.0, 0.0, 0.0),
            Tool::Optimize => (12.0, 3.0, 0.0, 0.0),
            Tool::Dig if flags != 0 => (4.0, 0.6, 0.0, 3.0),
            _ => (4.0, 0.6, 0.0, 0.0),
        };
        let brush = Brush { tool, radius, strength, hardness, param, seed: t as u32, flags, ..Default::default() };
        // three lanes 4 m apart: a stroke meets what the ones before it left
        let z = -260.0 + 4.0 * (t % 3) as f64;
        let dabs: Vec<Dab> = (0..6)
            .map(|i| {
                let x = -7.0 + 3.0 * i as f64;
                let up = match tool {
                    Tool::Tunnel => -3.0,
                    Tool::Extrude => 4.0 * i as f64, // (its end 20 m over the ground: columns whose only change is far from the surface under it)
                    _ => 0.0,
                };
                Dab { p: [x, surface(&two[0], x, z) + up, z], n: [0.0, 0.8, 0.6], d: if tool == Tool::Grab { [0.4, 1.2, 0.5] } else { [0.0; 3] } }
            })
            .collect();
        let (v, plain) = two.split_at_mut(1);
        steps(&mut v[0], Some(&mut plain[0]), &mut shown.borrow_mut(), (brush, &dabs), 2, -512.0, &o, &[], false);
        log.push(io::stroke_json(0.5, &brush, &dabs));
        let after = look(&two, &format!("{name}, the stroke done"));
        assert!(differ(&before, &after), "{name}: the stroke changed nothing");
        assert!(two.iter_mut().all(Volume::undo));
        assert!(!differ(&before, &look(&two, &format!("{name}, undone"))), "{name}: undo left something");
        assert!(two.iter_mut().all(Volume::redo));
        assert!(!differ(&after, &look(&two, &format!("{name}, redone"))), "{name}: redo made something else");
        before = after;
        // another ground, as the ground brush and the roads make it: beside the sculpt, then under it (the caller replays the log)
        for (at, (x, z), under) in [(4, (20, -290), false), (9, (-40, -270), true)] {
            if t == at && flags == 0 {
                let (mut data, cols, rows) = hill(x, z, x + 40, z + 40);
                data.iter_mut().enumerate().for_each(|(i, h)| *h += 3.0 + (i % 5) as f32 * 0.25);
                for v in &mut two {
                    let (changed, stale) = v.set_ground_region(&data, cols, rows, x as f64, z as f64, 2.0, 2 + t as u64).unwrap();
                    assert!(changed.is_some() && stale == under);
                }
                let mut now = look(&two, "another ground");
                if under {
                    for v in &mut two {
                        v.clear();
                        io::replay(v, &log.join("\n")).unwrap();
                    }
                    now = look(&two, "another ground, the strokes replayed");
                }
                assert!(now.iter().zip(&before).any(|(a, b)| a.0.pos != b.0.pos), "the ground changed nothing");
                before = now;
            }
        }
    }
    // (both patches held a part of the sculpt)
    assert!(before.iter().all(|m| m.0.solid.iter().filter(|&&s| s != 0).count() > 50));
}

/// Work under a bridge that spans three patches: its layers follow the lowest surface along it, so a change under one end is asked for in the patches of the other. The volume
/// tells them apart: a patch it calls unchanged is, bit for bit, and it calls none so that another field, tolerance, bed or ground alters.
#[test]
fn the_patches_left_alone_stay_as_they_are() {
    let o = PreviewOpts::default();
    let keys: Vec<Key> = (-1..=1).map(|px| (px, 0, 512.0 * px as f64, 0.0)).collect();
    let mut v = Volume::new(0.5, Ground::Flat(20.0)).unwrap();
    v.keep_searches(true);
    let line = |tool, r: f64, param: f64, path: &[[f64; 3]]| {
        let b = Brush { tool, radius: r, strength: 1.0, param, ..Default::default() };
        io::stroke_json(0.5, &b, &path.iter().map(|&p| Dab { p, ..Default::default() }).collect::<Vec<_>>())
    };
    // (from 100 m before the middle patch to 60 m past it, 60 m up)
    io::apply_stroke(&mut v, &line(Tool::Extrude, 5.0, 2.5, &[[-100.0, 80.0, 250.0], [572.0, 80.0, 256.0]])).unwrap();
    let mut shown = Shown::new();
    let left = std::cell::Cell::new([0; 3]); // how often each patch was called unchanged
    let far = std::cell::Cell::new(0); // how often the last one changed (no brick near it does before the end)
    let mut look = |v: &Volume, what: &str| -> [bool; 3] {
        let was = keys.iter().map(|k| shown.get(&(k.0, k.1)).map(|m| m.1.clone())).collect::<Vec<_>>();
        let got = made_again(v, &keys, &o, &[], &mut shown, what);
        let same: [bool; 3] = std::array::from_fn(|i| got[i].2.ends_with("(unchanged)"));
        left.set(std::array::from_fn(|i| left.get()[i] + same[i] as i32));
        far.set(far.get() + (was[2].is_some() && was[2].as_ref() != Some(&got[2].1)) as i32);
        same
    };
    assert_eq!(look(&v, "the bridge"), [false; 3], "nothing was made before");
    assert_eq!(look(&v, "again"), [true; 3], "nothing changed");
    let bump = |x: f64, h: f64| line(Tool::Extrude, 5.0, 2.5, &[[x, 20.0, 252.0], [x, 20.0 + h, 252.0]]);
    // under the west end: a bump that joins the bridge's columns lowers its layers there; how far along, the slope of the levels says
    for (n, (x, h)) in [(-80.0, 4.0), (100.0, 6.0), (300.0, 4.0), (440.0, 4.0)].into_iter().enumerate() {
        io::apply_stroke(&mut v, &bump(x, h)).unwrap();
        look(&v, &format!("bump {n}"));
        assert_eq!(look(&v, "again"), [true; 3]);
    }
    // a second one beside the first changes only what is near it
    io::apply_stroke(&mut v, &bump(-84.0, 3.0)).unwrap();
    assert_eq!(look(&v, "beside the first"), [false, true, true]);
    assert!(v.undo());
    assert_eq!(look(&v, "undone"), [false, true, true]);
    assert!(v.redo());
    assert_eq!(look(&v, "redone"), [false, true, true]);
    // the tool Optimize moves no field
    io::apply_stroke(&mut v, &line(Tool::Optimize, 12.0, 0.0, &[[-80.0, 78.0, 250.0]])).unwrap();
    assert_eq!(look(&v, "optimized"), [false, true, true]);
    assert!(v.undo());
    assert_eq!(look(&v, "optimize undone"), [false, true, true]);
    // a road's bed under the bridge
    v.set_beds(&line(Tool::Tunnel, 6.0, 0.6, &[[-95.0, 22.0, 250.0], [-80.0, 22.0, 250.0]]).replace("\"flags\":0", "\"flags\":4")).unwrap();
    let bed = look(&v, "a bed");
    assert!(!bed[0] && bed[2], "a bed: {bed:?}");
    v.set_beds("").unwrap();
    assert!(!look(&v, "the bed gone")[0]);
    assert!(left.get().iter().all(|&n| n > 4) && far.get() > 0, "left alone {left:?}, changed from afar {far:?}");
    v.clear();
    look(&v, "cleared");
    v.keep_searches(false);
    assert!(keys.iter().all(|k| !patch_same(&v, k.2, k.3).unwrap()), "a volume that keeps nothing cannot tell");
}

#[test]
#[ignore]
fn live_steps_project() {
    let (Some(pj), Some(sl)) = (std::env::var_os("S3D_FAST_PREVIEW"), std::env::var_os("S3D_FAST_STROKES")) else {
        eprintln!("S3D_FAST_PREVIEW / S3D_FAST_STROKES not set: skipped");
        return;
    };
    let num = |k: &str, d: f64| std::env::var(k).ok().and_then(|s| s.parse().ok()).unwrap_or(d);
    let (org, last, per) = (num("S3D_FAST_ORIGIN", -16384.0), num("S3D_STEP_LAST", 3.0) as usize, num("S3D_STEP_DABS", 4.0) as usize);
    let ws = std::env::var("JC3_WS").map(std::path::PathBuf::from).unwrap_or_else(|_| std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("../../../.."));
    let tpl = std::fs::read(ws.join("extracted/ocean/unpacked/09_09_41/physics.bin")).unwrap_or_default();
    let log = std::fs::read_to_string(&sl).unwrap();
    let lines: Vec<&str> = log.lines().filter(|l| !l.trim().is_empty()).collect();
    let (old, new) = lines.split_at(lines.len() - last.min(lines.len()));
    let load = |keep: bool| {
        let mut v = Volume::new(0.5, Ground::Flat(0.0)).unwrap();
        let o = jc3_sculpt3d::preview::load_preview(&mut v, std::path::Path::new(&pj)).unwrap();
        io::replay(&mut v, &old.join("\n")).unwrap();
        v.keep_searches(keep);
        (v, o)
    };
    let (mut v, o) = load(true);
    let mut plain = std::env::var_os("S3D_STEP_UNCHECKED").is_none().then(|| load(false).0);
    let mut shown = Shown::new();
    for line in new {
        let (_, brush, dabs) = io::parse_stroke(line).unwrap();
        let mut t = steps(&mut v, plain.as_mut(), &mut shown, (brush, &dabs), per, org, &o, &tpl, true);
        let first = t[0];
        t.sort_by(f64::total_cmp);
        eprintln!("{:?}, {} points: first step {first:.0} ms, median {:.0}, worst {:.0}", brush.tool, dabs.len(), t[t.len() / 2], t[t.len() - 1]);
    }
}
