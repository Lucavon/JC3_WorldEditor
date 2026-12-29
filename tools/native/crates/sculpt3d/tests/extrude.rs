//! The extrude brush (`src/tube.rs`) and the mesh of what it makes (`jc3_mesher::high_frame`): one shape per stroke, the same however it was drawn, and one
//! connected surface whatever the ground under it does.

use jc3_sculpt3d::brush::{Brush, Dab, Tool};
use jc3_sculpt3d::ground::{Grid, Ground};
use jc3_sculpt3d::preview::{ground_sampler, patch_preview, PreviewMesh, PreviewOpts};
use jc3_sculpt3d::volume::Volume;
use jc3_sculpt3d::{io, Brick};
use rayon::prelude::*;
use std::collections::{BTreeSet, HashMap};

type V3 = [f64; 3];

/// A plateau at 60 m, a cliff of `slope` down to 10 m around the line x = 0 (running wavily in z), on a grid of 2 m over the four patches around the origin.
fn cliff(slope: f64) -> Ground {
    let (n, x0) = (561usize, -560.0);
    let mut data = vec![0f32; n * n];
    for r in 0..n {
        for c in 0..n {
            let (x, z) = (x0 + 2.0 * c as f64, x0 + 2.0 * (n - 1 - r) as f64);
            let edge = 9.0 * (z / 23.0).sin() + 4.0 * (z / 7.0 + 1.0).sin();
            let u = 35.0 - slope * (x - edge);
            data[r * n + c] = (u.clamp(10.0, 60.0) + 0.6 * (x / 11.0).sin() * (z / 9.0).cos()) as f32;
        }
    }
    Ground::Grid(Grid { data, cols: n, rows: n, x0, z0: x0, step: 2.0, north_up: true })
}

fn brush(r: f64) -> Brush {
    Brush { tool: Tool::Extrude, radius: r, param: 0.5 * r, ..Default::default() }
}

fn dabs(p: &[V3]) -> Vec<Dab> {
    p.iter().map(|&p| Dab { p, ..Default::default() }).collect()
}

fn draw(v: &mut Volume, r: f64, path: &[V3]) {
    v.begin_stroke(brush(r));
    v.dabs(&dabs(path)).unwrap();
    v.end_stroke();
}

fn bricks(v: &Volume) -> Vec<([i32; 3], Brick)> {
    let mut b: Vec<_> = v.bricks.iter().map(|(k, b)| (*k, b.clone())).collect();
    b.sort_by_key(|x| x.0);
    b
}

/// An arm out of the ground at (x, z): `len` m towards the angle `az`, climbing at `up`; `arch` bends it over so it comes down again.
fn arm(v: &Volume, x: f64, z: f64, az: f64, up: f64, len: f64, arch: bool) -> Vec<V3> {
    let mut flat = [0f32; 4];
    let y = ground_sampler(v, &mut flat).unwrap().base_height(x, z);
    let n = 40;
    let mut p = vec![[x, y, z]];
    for i in 1..=n {
        let t = i as f64 / n as f64;
        let e = if arch { up * (1.0 - 2.0 * t) } else { up };
        let l = p[i - 1];
        let s = len / n as f64;
        p.push([l[0] + s * az.cos() * e.cos(), l[1] + s * e.sin(), l[2] + s * az.sin() * e.cos()]);
    }
    p
}

const PATCHES: [(i32, i32); 4] = [(0, 0), (1, 0), (0, 1), (1, 1)];

fn meshes(v: &Volume) -> Result<Vec<PreviewMesh>, String> {
    PATCHES.iter().map(|&(px, pz)| patch_preview(v, 9, px, pz, -512.0 + 512.0 * px as f64, -512.0 + 512.0 * pz as f64, &PreviewOpts::default()).map_err(|e| format!("{e:?}"))).collect()
}

fn key(p: &V3) -> [i64; 3] {
    p.map(|c| (c * 1000.0).round() as i64)
}

#[derive(Debug, Default)]
struct Report {
    /// Connected pieces of the four patches' meshes together (welded by position).
    pieces: usize,
    /// Sculpted vertices on a border one patch has and the other has not.
    rims: usize,
    /// The worst sculpted quad's longest edge over its shortest.
    aspect: f64,
    /// The farthest a sculpted quad's middle lies from the field's zero set (m).
    off: f64,
    quads: usize,
    /// Sculpted quads that face away from the shape (over 75 degrees off its normal), and their corners over 1 m off it.
    folds: usize,
    stray: usize,
    /// The sculpted quads' texels, as the writer solves them: all, those whose direction finds no rock and that lie over 0.5 m off it, and those too far off for a
    /// build (`APPROX`).
    texels: usize,
    loose: usize,
    refused: usize,
    /// Texels over 1 m off the shape in the open air (4 m from the ground): seen as a spike or a dent.
    spikes: usize,
}

fn report(v: &Volume) -> Result<Report, String> {
    let ms = meshes(v)?;
    let mut flat = [0f32; 4];
    let h = ground_sampler(v, &mut flat).unwrap();
    let mut id: HashMap<[i64; 3], usize> = HashMap::new();
    let mut par: Vec<usize> = Vec::new();
    fn find(p: &mut [usize], mut a: usize) -> usize {
        while p[a] != a {
            p[a] = p[p[a]];
            a = p[a];
        }
        a
    }
    // (sideways too: a cliff)
    let open_air = |p: V3| (0..9).all(|k| p[1] - h.base_height(p[0] + 4.0 * (k % 3 - 1) as f64, p[2] + 4.0 * (k / 3 - 1) as f64) > 1.0);
    let mut out = Report::default();
    let mut used = BTreeSet::new();
    let (mut bb, mut dd) = (Vec::new(), Vec::new());
    for m in &ms {
        for (n, q) in m.quads.iter().enumerate() {
            let c = q.map(|i| {
                let k = key(&m.pos[i as usize]);
                *id.entry(k).or_insert_with(|| {
                    par.push(par.len());
                    par.len() - 1
                })
            });
            for i in 1..4 {
                let (a, b) = (find(&mut par, c[0]), find(&mut par, c[i]));
                par[a] = b;
            }
            used.insert(c[0]);
            if m.solid[n] != 0 {
                out.quads += 1;
                let p = [q[0], q[1], q[3], q[2]].map(|i| m.pos[i as usize]);
                let e: Vec<f64> = (0..4).map(|k| (0..3).map(|c| (p[(k + 1) % 4][c] - p[k][c]).powi(2)).sum::<f64>().sqrt()).collect();
                let (lo, hi) = (e.iter().copied().fold(f64::MAX, f64::min), e.iter().copied().fold(0.0, f64::max));
                // (two border vertices stay where both patches put them, however close)
                let border = |q: &V3| q[0].abs() < 1e-6 || q[2].abs() < 1e-6;
                if !(0..4).any(|k| e[k] == lo && border(&p[k]) && border(&p[(k + 1) % 4])) {
                    out.aspect = out.aspect.max(hi / lo.max(1e-6));
                }
                let mid: V3 = std::array::from_fn(|c| p.iter().map(|q| q[c]).sum::<f64>() / 4.0);
                let d = jc3_core::solid::nearest(v, &h, mid, 6.0, (false, false)).map_or(6.0, |(t, _)| t);
                out.off = out.off.max(d);
                let (a, b): (V3, V3) = (std::array::from_fn(|c| p[2][c] - p[0][c]), std::array::from_fn(|c| p[3][c] - p[1][c]));
                let nq = jc3_sculpt3d::norm(jc3_sculpt3d::cross(a, b));
                let nf = jc3_core::solid::normal(v, &h, mid, 0.5);
                out.folds += (jc3_sculpt3d::dot(nq, nf) > -0.26) as usize;
                let t = jc3_surface::Tile::new(m.tiles[n] as usize);
                jc3_surface::base_dirs(&t, &q.map(|i| m.pos[i as usize]), &q.map(|i| m.dirs[i as usize].map(|d| d as f64 / 127.0)), &mut bb, &mut dd);
                let (_, _, mut rs) = jc3_core::solid::solve(v, &h, &bb, &dd);
                // (the last row and column only pad the tile for the game's filter: they lie past the quad)
                for (i, r) in rs.iter_mut().enumerate() {
                    if t.s(i) > 1.0 || t.t(i) > 1.0 {
                        *r = 0.0;
                    }
                }
                out.texels += rs.len();
                out.spikes += rs.iter().zip(&bb).filter(|(&r, &p)| r > 1.0 && open_air(p)).count();
                out.loose += rs.iter().filter(|&&r| r > 0.5).count();
                out.refused += rs.iter().filter(|&&r| r > jc3_core::solid::APPROX).count();
                out.stray += p.iter().filter(|p| jc3_core::solid::nearest(v, &h, **p, 1.0, (false, false)).is_none()).count();
            }
        }
    }
    let roots: BTreeSet<usize> = used.iter().map(|&a| find(&mut par, a)).collect();
    out.pieces = roots.len();
    if out.pieces > 1 && std::env::var_os("S3D_RIMS").is_some() {
        for &r in &roots {
            let (mut n, mut lo, mut hi) = (0, [f64::MAX; 3], [f64::MIN; 3]);
            for (k, &i) in &id {
                if find(&mut par, i) == r {
                    n += 1;
                    for c in 0..3 {
                        lo[c] = lo[c].min(k[c] as f64 / 1e3);
                        hi[c] = hi[c].max(k[c] as f64 / 1e3);
                    }
                }
            }
            eprintln!("    piece of {n} vertices {lo:?} .. {hi:?}");
        }
    }
    // a sculpted quad's corner in the border plane is a vertex of the other patch too (there it may belong to a ground quad); on the line where four patches
    // meet a vertex may belong to the quads of some of them only
    let rim = |m: &PreviewMesh, ax: usize, all: bool| -> BTreeSet<[i64; 3]> {
        let quads = m.quads.iter().zip(&m.solid).filter(|(_, &s)| all || s != 0);
        quads.flat_map(|(q, _)| q.map(|i| m.pos[i as usize])).filter(|p| p[ax].abs() < 1e-6 && p[2 - ax].abs() > 1e-6).map(|p| key(&p)).collect()
    };
    for (a, b, ax) in [(0, 1, 0), (2, 3, 0), (0, 2, 2), (1, 3, 2)] {
        for (a, b) in [(a, b), (b, a)] {
            let miss: Vec<_> = rim(&ms[a], ax, false).difference(&rim(&ms[b], ax, true)).copied().collect();
            out.rims += miss.len();
            if std::env::var_os("S3D_RIMS").is_some() && !miss.is_empty() {
                eprintln!("    patch {a} has, {b} has not: {miss:?}");
            }
        }
    }
    Ok(out)
}

/// Arms and arches off cliffs of five slopes, in eight directions, level to steep, from the cliff's foot, face and edge, with the least radius and larger ones,
/// across the borders of four patches: every one is a single connected surface with the ground, both patches of a border build the same rim, and the surface
/// lies on the shape.
#[test]
fn an_arm_over_any_ground_is_one_surface() {
    let mut cases: Vec<Case> = Vec::new();
    for slope in [0.0, 0.5, 1.0, 2.0, 3.0] {
        for (n, &(x, z)) in [(-26.0, 3.0), (2.0, -5.0), (18.0, 9.0)].iter().enumerate() {
            for a in 0..8 {
                for (up, arch) in [(0.15, false), (0.8, false), (1.0, true)] {
                    let r = [3.5, 5.0, 9.0][(n + a) % 3];
                    cases.push((slope, x, z, a as f64 * std::f64::consts::FRAC_PI_4 + 0.13, up, arch, r));
                }
            }
        }
    }
    let (open, refused, spiked) = sweep(&cases);
    assert_eq!(open, 0, "arms that are not one closed surface");
    // (on the 71 degree cliff a layer can climb over 10 m between two columns: a few arms along it keep a texel over 4 m off, which a build refuses)
    assert!(refused <= 5, "{refused} arms with texels a build refuses");
    assert!(spiked * 50 <= cases.len(), "{spiked} arms with a spike or a dent");
}

/// The same over random arms on steep ground (`S3D_ARMS` of them, 2000 without it): what the frame's constants were chosen with. A few in a thousand keep a
/// crumb of a few quads at their root, where a groove between the arm and a cliff is narrower than a cell, or a texel the builder would refuse.
#[test]
#[ignore]
fn random_arms_over_steep_ground() {
    let n = std::env::var("S3D_ARMS").ok().and_then(|s| s.parse().ok()).unwrap_or(2000usize);
    let mut seed = 0x9E37_79B9_7F4A_7C15u64;
    let mut u = |lo: f64, hi: f64| {
        seed ^= seed << 13;
        seed ^= seed >> 7;
        seed ^= seed << 17;
        lo + (hi - lo) * (seed >> 11) as f64 / (1u64 << 53) as f64
    };
    let cases: Vec<Case> = (0..n).map(|i| ([1.0, 1.5, 2.0, 3.0][i % 4], u(-30.0, 30.0), u(-30.0, 30.0), u(0.0, 6.28), u(0.0, 1.2), u(0.0, 1.0) < 0.4, u(3.5, 9.0))).collect();
    let (open, refused, spiked) = sweep(&cases);
    assert!((open + refused) * 100 <= n, "{open} not one closed surface, {refused} refused of {n} arms");
    assert!(spiked * 50 <= n, "{spiked} of {n} arms with a spike or a dent");
}

/// Ground slope, the start (x, z), the direction, the climb (radians), an arch?, the radius.
type Case = (f64, f64, f64, f64, f64, bool, f64);

/// How many of the arms are not one closed surface with equal rims, how many others have texels a build refuses, how many have a spike or a dent in the open air; what they are like
/// on stderr.
fn sweep(cases: &[Case]) -> (usize, usize, usize) {
    let got: Vec<_> = cases
        .par_iter()
        .map(|&(slope, x, z, az, up, arch, r)| {
            let mut v = Volume::new(0.5, cliff(slope)).unwrap();
            let p = arm(&v, x, z, az, up, 60.0, arch);
            draw(&mut v, r, &p);
            report(&v)
        })
        .collect();
    let (mut open, mut refused, mut spiked, mut worst) = (0, 0, 0, Report::default());
    let mut offs = Vec::new();
    for (c, g) in cases.iter().zip(&got) {
        let g = match g {
            Ok(g) => g,
            Err(e) => {
                open += 1;
                eprintln!("  {c:?}: {e}");
                continue;
            }
        };
        let torn = g.pieces != 1 || g.rims != 0 || g.quads == 0;
        if torn || g.refused != 0 {
            open += torn as usize;
            refused += !torn as usize;
            eprintln!("  slope {} at ({}, {}) towards {:.2} up {} arch {} r {}: {g:?}", c.0, c.1, c.2, c.3, c.4, c.5, c.6);
        }
        spiked += (g.spikes != 0) as usize;
        worst.aspect = worst.aspect.max(g.aspect);
        offs.push(g.off);
    }
    offs.sort_by(f64::total_cmp);
    let mut by: std::collections::BTreeMap<String, [usize; 7]> = Default::default();
    for (c, g) in cases.iter().zip(&got) {
        let Ok(g) = g else { continue };
        let (g, e) = (g, by.entry(format!("slope {}", c.0)).or_default());
        for (e, v) in e.iter_mut().zip([1, g.quads, g.folds, g.stray, g.texels, g.loose, g.refused]) {
            *e += v;
        }
    }
    for (k, [n, q, f, s, t, l, w]) in by {
        let pc = |a: usize, b: usize| 100.0 * a as f64 / b as f64;
        eprintln!("  {k}: {n} arms, {} quads each, {:.2} % fold over, {:.2} % of the corners stray, {:.2} % of the texels loose, {w} refused", q / n, pc(f, q), pc(s, 4 * q), pc(l, t));
    }
    eprintln!("{} arms: {open} not one surface, {refused} refused, {spiked} with a spike or a dent, worst aspect {:.1}, quad middles off the shape: median {:.2} m, 95 % {:.2} m, worst {:.2} m", cases.len(), worst.aspect,
        offs[offs.len() / 2], offs[offs.len() * 95 / 100], offs[offs.len() - 1]);
    (open, refused, spiked)
}

/// A straight stroke.
fn line(v: &mut Volume, r: f64, a: V3, b: V3) {
    draw(v, r, &(0..=80).map(|i| std::array::from_fn(|c| a[c] + (b[c] - a[c]) * i as f64 / 80.0)).collect::<Vec<_>>());
}

/// Rock far over other rock: a bridge high over a small bump beside a patch border, and arches higher than wide. The layers up there depend on the lowest rock the
/// high rock hangs together with, however far down and to the side that is; both patches of the border find the same.
#[test]
fn rock_far_over_other_rock_is_whole() {
    let bad: Vec<String> = [20.0, 40.0, 60.0, 90.0, 140.0, 220.0]
        .par_iter()
        .flat_map_iter(|&h| {
            let mut bridge = Volume::new(0.5, Ground::Flat(20.0)).unwrap();
            line(&mut bridge, 5.0, [-30.0, 20.0, 40.0], [-30.0, 24.0, 40.0]);
            line(&mut bridge, 5.0, [-90.0, 20.0 + h, 38.0], [70.0, 21.0 + h, 43.0]);
            let mut arch = Volume::new(0.5, cliff(1.0)).unwrap();
            let p: Vec<V3> = (0..=100).map(|i| i as f64 / 100.0).map(|t| [-60.0 + 100.0 * t, 60.0 - 25.0 * t + h * (std::f64::consts::PI * t).sin(), 30.0 + 20.0 * t]).collect();
            draw(&mut arch, 5.0, &p);
            [("bridge", bridge, 2), ("arch", arch, 1)].into_iter().filter_map(move |(what, v, pieces)| match report(&v) {
                Ok(g) if g.pieces == pieces && g.rims == 0 && g.refused == 0 && g.spikes == 0 => None,
                g => Some(format!("{what}, {h} m high: {g:?}")),
            })
        })
        .collect();
    assert!(bad.is_empty(), "{bad:#?}");
}

/// `Volume::mesh_reach`, by which the game picks the patches to mesh again: a bump under one end of a long bridge changes the bridge's mesh in the next patch, and
/// wherever it does, the reach says so.
#[test]
fn the_reach_covers_every_mesh_a_change_alters() {
    let mut far = 0.0f64;
    for (x, h) in [(-20.0, 30.0), (-45.0, 30.0), (-45.0, 90.0), (-80.0, 90.0), (-80.0, 30.0), (-120.0, 160.0)] {
        let mut v = Volume::new(0.5, Ground::Flat(20.0)).unwrap();
        line(&mut v, 5.0, [-150.0, 20.0 + h, 38.0], [70.0, 20.0 + h, 43.0]);
        let next = |v: &Volume| {
            let m = patch_preview(v, 9, 1, 0, 0.0, -512.0, &PreviewOpts::default()).unwrap();
            let n = patch_preview(v, 9, 1, 1, 0.0, 0.0, &PreviewOpts::default()).unwrap();
            [m, n].map(|m| m.pos.iter().map(key).collect::<Vec<_>>())
        };
        let before = next(&v);
        let b = [x - 11.0, 29.0, x + 11.0, 51.0];
        let ahead = v.mesh_reach(b, 9.0);
        line(&mut v, 5.0, [x, 20.0, 40.0], [x, 24.0, 40.0]);
        let after = v.mesh_reach(b, f64::INFINITY);
        if next(&v) != before {
            assert!(-b[2] <= ahead.min(after), "a bump at {x} under a bridge {h} m up alters the next patch, the reach is {ahead} / {after}");
            far = far.max(-b[2]);
        }
    }
    assert!(far > 60.0, "the farthest bump that altered the next patch is only {far} m from it");
}

/// The shape depends on the hand's path alone: drawn point by point, in lumps, in one go, or replayed from its log line on another number of threads, it is
/// bit for bit the same; undo gives the ground back.
#[test]
fn a_stroke_is_its_path_however_it_was_drawn() {
    let base = Volume::new(0.5, cliff(1.0)).unwrap();
    let path = arm(&base, 2.0, -5.0, 0.4, 1.0, 60.0, true);
    let mut whole = Volume::new(0.5, cliff(1.0)).unwrap();
    draw(&mut whole, 5.0, &path);
    assert!(whole.bricks.len() > 100);
    let mut line = String::new();
    for lump in [1usize, 7] {
        let mut v = Volume::new(0.5, cliff(1.0)).unwrap();
        v.begin_stroke(brush(5.0));
        for c in path.chunks(lump) {
            v.dabs(&dabs(c)).unwrap();
        }
        let (b, d) = v.end_stroke().unwrap();
        assert!(bricks(&v) == bricks(&whole), "drawn {lump} points at a time");
        line = io::stroke_json(0.5, &b, &d);
        assert!(v.undo());
        assert!(v.bricks.is_empty(), "undo leaves {} bricks", v.bricks.len());
    }
    let mut v = Volume::new(0.5, cliff(1.0)).unwrap();
    v.set_threads(1);
    io::replay(&mut v, &(line + "\n")).unwrap();
    assert!(bricks(&v) == bricks(&whole), "the replay differs");
}

/// Sampling the same path ten times as densely gives the same rock to a few centimetres: no build-up where the hand is slow.
#[test]
fn a_slow_hand_adds_nothing() {
    let v0 = Volume::new(0.5, cliff(1.0)).unwrap();
    let path = arm(&v0, 2.0, -5.0, 0.4, 0.5, 60.0, false);
    let dense: Vec<V3> = path.windows(2).flat_map(|w| (0..10).map(move |i| std::array::from_fn(|c| w[0][c] + (w[1][c] - w[0][c]) * i as f64 / 10.0))).chain([path[40]]).collect();
    let (mut a, mut b) = (Volume::new(0.5, cliff(1.0)).unwrap(), Volume::new(0.5, cliff(1.0)).unwrap());
    draw(&mut a, 5.0, &path);
    draw(&mut b, 5.0, &dense);
    let worst = a.bricks.keys().map(|k| k.map(|c| (c * 8 + 4) as f64 * 0.5)).map(|p| (a.field(p) - b.field(p)).abs()).fold(0.0, f64::max);
    assert!(worst < 0.05, "{worst} m");
}

/// While the shape is drawn the cursor's ray meets the ground it grows from, afterwards the shape.
#[test]
fn the_ray_meets_the_surface_from_before_the_stroke() {
    let mut v = Volume::new(0.5, Ground::Flat(20.0)).unwrap();
    let ray = |v: &Volume| jc3_sculpt3d::capi::raycast(v, [0.0, 60.0, 0.0], [0.0, -1.0, 0.0], 100.0).unwrap();
    v.begin_stroke(brush(5.0));
    v.dabs(&dabs(&[[0.0, 20.0, 0.0], [0.0, 32.0, 0.0]])).unwrap();
    let (p, n) = ray(&v);
    assert!((p[1] - 20.0).abs() < 0.01 && n[1] > 0.99, "{p:?} {n:?}");
    v.end_stroke();
    assert!((ray(&v).0[1] - 37.0).abs() < 0.1);
}

/// The game's grab: a ball of `r` m that carries half of it as it is, pulled from the surface at `at` (normal `n`) by `d`, in steps as the hand moves.
fn grab(v: &mut Volume, r: f64, at: V3, n: V3, d: V3) {
    v.begin_stroke(Brush { tool: Tool::Grab, radius: r, strength: 1.0, param: if std::env::var_os("S3D_NO_CORE").is_some() { 0.0 } else { 0.5 * r }, flags: jc3_sculpt3d::brush::WHOLE_STROKE, ..Default::default() });
    let steps = 24;
    let p: Vec<Dab> = (1..=steps).map(|i| Dab { p: std::array::from_fn(|c| at[c] + d[c] * i as f64 / steps as f64), n, d: d.map(|c| c / steps as f64) }).collect();
    v.dabs(&p).unwrap();
    v.end_stroke();
}

/// The surface's normal where a hand takes hold.
fn face(v: &Volume, p: V3) -> V3 {
    let mut flat = [0f32; 4];
    let h = ground_sampler(v, &mut flat).unwrap();
    jc3_core::solid::normal(v, &h, p, 0.5)
}

/// Long pulls out of the ground, out of an extruded arm and into the ground, as the user drew them (2026-12-29: needles that came apart in the mesh): one closed surface
/// each. `S3D_GRABS` = how many.
#[test]
fn a_long_grab_is_one_smooth_horn() {
    let n = std::env::var("S3D_GRABS").ok().and_then(|s| s.parse().ok()).unwrap_or(60usize);
    let mut seed = 0xD1B5_4A32_D192_ED03u64;
    let mut u = |lo: f64, hi: f64| {
        seed ^= seed << 13;
        seed ^= seed >> 7;
        seed ^= seed << 17;
        lo + (hi - lo) * (seed >> 11) as f64 / (1u64 << 53) as f64
    };
    let cases: Vec<_> = (0..n).map(|i| (i % 3, [1.0, 1.5, 2.0][i / 3 % 3], u(-30.0, 30.0), u(-30.0, 30.0), u(0.0, 6.28), u(8.0, 14.0), u(0.5, 5.0), [u(-1.0, 1.0), u(-1.0, 1.0), u(-1.0, 1.0)])).collect();
    let got: Vec<_> = cases
        .par_iter()
        .map(|&(kind, slope, x, z, az, r, long, off)| {
            let mut v = Volume::new(0.5, cliff(slope)).unwrap();
            let (at, n) = if kind == 1 {
                // the middle of an arm, taken from above
                let p = arm(&v, x, z, az, 0.3, 50.0, false);
                draw(&mut v, 6.0, &p);
                let m = p[p.len() * 2 / 3];
                let at = jc3_sculpt3d::capi::raycast(&v, [m[0], m[1] + 60.0, m[2]], [0.0, -1.0, 0.0], 120.0).unwrap().0;
                (at, face(&v, at))
            } else {
                let at = jc3_sculpt3d::capi::raycast(&v, [x, 200.0, z], [0.0, -1.0, 0.0], 400.0).unwrap().0;
                (at, face(&v, at))
            };
            // out of the surface, leaning up to 45 degrees to a side; the third kind goes in (not deeper than twice the ball)
            let way = jc3_sculpt3d::norm(std::array::from_fn(|c| n[c] + 0.6 * off[c]));
            let l = if kind == 2 { -r * long.min(2.0) } else { r * long };
            grab(&mut v, r, at, n, way.map(|c| c * l));
            let tip: V3 = std::array::from_fn(|c| at[c] + way[c] * l);
            // the tip is where the hand is, and a core's depth behind it the horn is a ball's width thick to every side
            let inside = |p: V3| v.field(p) < 0.0;
            let sides = jc3_sculpt3d::norm(jc3_sculpt3d::cross(way, if way[1].abs() < 0.9 { [0.0, 1.0, 0.0] } else { [1.0, 0.0, 0.0] }));
            let up = jc3_sculpt3d::cross(way, sides);
            let core = 0.5 * r;
            let axis = |t: f64| -> V3 { std::array::from_fn(|i| at[i] + way[i] * t - 0.9 * core * n[i] * l.signum()) };
            let thick = (0..8).all(|k| {
                let (s, c) = (k as f64 * 0.7854).sin_cos();
                [0.45, 0.6, 0.8].iter().all(|&q| q * l.abs() < 1.6 * core || inside(std::array::from_fn(|i| axis(q * l)[i] + 0.7 * core * (c * sides[i] + s * up[i])))== (kind != 2))
            });
            (v.field(tip).abs(), thick, report(&v))
        })
        .collect();
    let mut bad = 0;
    for (c, (tip, thick, g)) in cases.iter().zip(&got) {
        let ok = *tip < 0.6 && (*thick || c.0 != 0) && g.as_ref().is_ok_and(|g| g.pieces == 1 && g.rims == 0 && g.refused == 0);
        if !ok {
            bad += 1;
            eprintln!("  {c:?}: tip {tip:.2} m off the hand, thick {thick}, {g:?}");
        }
    }
    assert!(bad * 50 <= n, "{bad} of {n} grabs");
}

/// A wiped wall (Ctrl + Flatten in the game): the face is the plane, the ground above it and at its foot stays where it was, and the mesh is one piece.
#[test]
fn a_wall_is_flat_and_keeps_its_top_and_foot() {
    // (`S3D_WALLS` = how many more, at random)
    let more = std::env::var("S3D_WALLS").ok().and_then(|s| s.parse().ok()).unwrap_or(0usize);
    let mut seed = 0x2545_F491_4F6C_DD1Du64;
    let mut u = |lo: f64, hi: f64| {
        seed ^= seed << 13;
        seed ^= seed >> 7;
        seed ^= seed << 17;
        lo + (hi - lo) * (seed >> 11) as f64 / (1u64 << 53) as f64
    };
    let cases = (0..24).map(|i| ([1.0, 1.5, 2.0, 3.0][i % 4], [8.0, 12.0, 20.0][i / 4 % 3], -0.35 + 0.1 * (i / 3) as f64, i >= 12, 5.0));
    let cases: Vec<_> = cases.chain((0..more).map(|i| ([1.0, 1.5, 2.0, 3.0][i % 4], u(6.0, 24.0), u(-0.4, 0.4), i % 8 > 3, u(-30.0, 30.0)))).collect();
    let got: Vec<_> = cases
        .par_iter()
        .map(|&(slope, r, turn, noise, z)| {
            let mut v = Volume::new(0.5, cliff(slope)).unwrap();
            let top = |v: &Volume, x: f64, z: f64| jc3_sculpt3d::capi::raycast(v, [x, 200.0, z], [0.0, -1.0, 0.0], 400.0).unwrap().0;
            let at = top(&v, 0.0, z);
            // the open side lies along +x or −x; the wall is turned against the cliff
            let open = if top(&v, 5.0, z)[1] < at[1] { 0.0 } else { std::f64::consts::PI };
            let n: V3 = [(open + turn).cos(), 0.0, (open + turn).sin()];
            let along: V3 = [-n[2], 0.0, n[0]];
            if noise {
                let p: Vec<Dab> = (0..20).map(|i| Dab { p: std::array::from_fn(|c| at[c] + along[c] * (2.0 * i as f64 - 20.0)), n: [0.0, 1.0, 0.0], ..Default::default() }).collect();
                v.begin_stroke(Brush { tool: Tool::Noise, radius: 10.0, strength: 1.5, param: 8.0, seed: 7, flags: jc3_sculpt3d::brush::WHOLE_STROKE, ..Default::default() });
                v.dabs(&p).unwrap();
                v.end_stroke();
            }
            let before: Vec<f64> = (-12..=12).map(|i| top(&v, at[0] + 2.0 * i as f64 * n[0], at[2] + 2.0 * i as f64 * n[2])[1]).collect();
            let w = n[0] * at[0] + n[2] * at[2];
            // the spots of the face that have rock half a radius behind them and none a radius in front of them, past the blunt edges
            let spots: Vec<V3> = (-8..=8).flat_map(|i| [-0.3, -0.2, -0.1].map(|y| std::array::from_fn(|c| at[c] + along[c] * 2.0 * i as f64 + if c == 1 { y * r } else { 0.0 }))).collect();
            let out = |p: V3, d: f64| -> V3 { std::array::from_fn(|c| p[c] + n[c] * d) };
            let spots: Vec<V3> = spots.into_iter().filter(|&p| v.field(out(p, -0.5 * r)) < -2.0 && v.field(out(p, r)) > 4.0).collect();
            v.begin_stroke(Brush { tool: Tool::Flatten, radius: r, strength: 0.5, param: 0.1, plane: [n[0], 0.0, n[2], w], flags: jc3_sculpt3d::brush::WHOLE_STROKE | jc3_sculpt3d::brush::FLATTEN_WALL, ..Default::default() });
            let steps = (50.0 / (0.25 * r)) as usize;
            // (there and back)
            let p = (0..=steps).chain((0..steps).rev()).map(|i| Dab { p: std::array::from_fn(|c| at[c] + along[c] * 0.25 * r * (i as f64 - 0.5 * steps as f64)), n, ..Default::default() });
            v.dabs(&p.collect::<Vec<Dab>>()).unwrap();
            v.end_stroke();
            // (from a third of a radius before the plane to as far behind it)
            let face = |p: V3| jc3_sculpt3d::capi::raycast(&v, out(p, 0.33 * r), n.map(|c| -c), 0.66 * r).map_or(9.0, |(p, _)| (n[0] * p[0] + n[2] * p[2] - w).abs());
            let off = spots.iter().map(|&p| face(p)).fold(0.0, f64::max);
            let mut moved = 0.0f64;
            for (i, h) in (-12..=12).zip(&before) {
                let d = 2.0 * i as f64;
                if d.abs() > 1.05 * r {
                    moved = moved.max((top(&v, at[0] + d * n[0], at[2] + d * n[2])[1] - h).abs());
                }
            }
            (off, moved, spots.len(), report(&v))
        })
        .collect();
    let (mut bad, mut crumbs) = (0, 0);
    for (i, (c, (off, moved, spots, g))) in cases.iter().zip(&got).enumerate() {
        // (a random press can lie where little of the cliff is thick enough to measure)
        let shape = (*spots > 15 || i >= 24) && *off < 0.2 && *moved < 0.05;
        let whole = g.as_ref().is_ok_and(|g| g.pieces == 1 && g.rims == 0 && g.refused == 0);
        bad += !shape as usize;
        crumbs += !whole as usize;
        if !shape || !whole {
            eprintln!("  {}{c:?}: face {off:.2} m off the plane at {spots} spots, ground past the brush moved {moved:.2} m, {g:?}", if shape { "" } else { "BAD " });
        }
    }
    eprintln!("{} walls: {bad} not flat, {crumbs} with a crumb at the rim", cases.len());
    // (natural ground this steep: every tool that cuts it leaves such crumbs, the mesher's layers lean with it. Of 1500: 4 % at slope 1 to 2, 22 % at 3; plain flatten
    // 2 % and 19 %, dig 0 and 17 %. On sculpted rock about 1 %: the next test)
    assert!(bad == 0 && crumbs * 100 <= cases.len() * 15, "{bad} and {crumbs} of {} walls", cases.len());
}

/// The same along the side of an extruded arm, which has air all round it: the side becomes flat over the middle of the brush, the arm stays one piece and keeps its back.
/// `S3D_WALLS` = how many more.
#[test]
fn an_arm_gets_a_flat_side() {
    let n = 40 + std::env::var("S3D_WALLS").ok().and_then(|s| s.parse().ok()).unwrap_or(0usize);
    let mut seed = 0x9FB2_1C65_1E98_DF25u64;
    let mut u = |lo: f64, hi: f64| {
        seed ^= seed << 13;
        seed ^= seed >> 7;
        seed ^= seed << 17;
        lo + (hi - lo) * (seed >> 11) as f64 / (1u64 << 53) as f64
    };
    let cases: Vec<_> = (0..n).map(|i| ([1.0, 1.5, 2.0][i % 3], u(0.0, 6.28), u(0.0, 0.5), u(9.0, 16.0), u(0.5, 1.2), u(0.0, 0.35), i % 2 == 0)).collect();
    let got: Vec<_> = cases
        .par_iter()
        .map(|&(slope, az, up, thick, size, deep, left)| {
            let mut v = Volume::new(0.5, cliff(slope)).unwrap();
            let p = arm(&v, 0.0, 5.0, az, up, 70.0, false);
            draw(&mut v, thick, &p);
            let (a, b) = (p[p.len() * 2 / 5], p[p.len() * 9 / 10]);
            let way = jc3_sculpt3d::norm([b[0] - a[0], 0.0, b[2] - a[2]]);
            let side = if left { 1.0 } else { -1.0 };
            let n: V3 = [-way[2] * side, 0.0, way[0] * side];
            let r = size * thick;
            // the plane lies `deep` of the arm's radius inside its side; its back has at least half a radius left
            let q = |t: f64| -> V3 { std::array::from_fn(|c| a[c] + (b[c] - a[c]) * t + n[c] * thick * (1.0 - deep)) };
            let w = n[0] * q(0.0)[0] + n[2] * q(0.0)[2];
            let back = |v: &Volume, t: f64| v.field(std::array::from_fn(|c| q(t)[c] - n[c] * thick * (1.9 - deep)));
            let was: Vec<f64> = (0..=10).map(|i| back(&v, i as f64 / 10.0)).collect();
            // (an arm that runs along a hillside has rock before its side in places: there the wall leaves it)
            let open: Vec<bool> = (0..=10).map(|i| (0..=4).all(|k| v.field(std::array::from_fn(|c| q(i as f64 / 10.0)[c] + n[c] * r * k as f64 / 4.0)) > if k == 0 { -99.0 } else { 0.0 } || k < 2)).collect();
            v.begin_stroke(Brush { tool: Tool::Flatten, radius: r, strength: 0.5, param: 0.1, plane: [n[0], 0.0, n[2], w], flags: jc3_sculpt3d::brush::WHOLE_STROKE | jc3_sculpt3d::brush::FLATTEN_WALL, ..Default::default() });
            let steps = (len3(&a, &b) / (0.25 * r)).ceil() as usize;
            let p: Vec<Dab> = (0..=steps).chain((0..steps).rev()).map(|i| Dab { p: q(i as f64 / steps as f64), n, ..Default::default() }).collect();
            v.dabs(&p).unwrap();
            v.end_stroke();
            // on the plane, at the arm's own height: rock behind it, air in front of it
            let near = |t: f64, d: f64| v.field(std::array::from_fn(|c| q(t)[c] + n[c] * d));
            let flat = (1..10).filter(|&i| open[i]).all(|i| near(i as f64 / 10.0, 0.4) > 0.0 && (deep * thick < 0.8 || near(i as f64 / 10.0, -0.4) < 0.0));
            let kept = (0..=10).zip(&was).all(|(i, h)| (back(&v, i as f64 / 10.0) - h).abs() < 0.1);
            (flat, kept, report(&v))
        })
        .collect();
    let mut bad = 0;
    for (c, (flat, kept, g)) in cases.iter().zip(&got) {
        let ok = *flat && *kept && g.as_ref().is_ok_and(|g| g.pieces == 1 && g.rims == 0 && g.refused == 0);
        bad += !ok as usize;
        if !ok {
            eprintln!("  {c:?}: flat {flat}, back kept {kept}, {g:?}");
        }
    }
    eprintln!("{bad} of {n} arms");
    assert!(bad * 50 <= n, "{bad} of {n} arms");
}

fn len3(a: &V3, b: &V3) -> f64 {
    (0..3).map(|c| (a[c] - b[c]).powi(2)).sum::<f64>().sqrt()
}

/// What the tool tells a user whose stroke did nothing (`s3d_stroke_moved`): a wall wiped over nearly level ground is one of those, on a cliff it is not; an undone or empty stroke
/// moved nothing either.
#[test]
fn a_stroke_knows_whether_it_moved_the_surface() {
    let wall = |slope: f64| {
        let mut v = Volume::new(0.5, cliff(slope)).unwrap();
        assert!(!v.moved(0.01));
        let at = jc3_sculpt3d::capi::raycast(&v, [0.0, 200.0, 0.0], [0.0, -1.0, 0.0], 400.0).unwrap().0;
        let open = if jc3_sculpt3d::capi::raycast(&v, [5.0, 200.0, 0.0], [0.0, -1.0, 0.0], 400.0).unwrap().0[1] < at[1] { 1.0 } else { -1.0 };
        let n: V3 = [open, 0.0, 0.0];
        v.begin_stroke(Brush { tool: Tool::Flatten, radius: 12.0, strength: 0.5, param: 0.1, plane: [open, 0.0, 0.0, open * at[0]], flags: jc3_sculpt3d::brush::WHOLE_STROKE | jc3_sculpt3d::brush::FLATTEN_WALL, ..Default::default() });
        v.dabs(&(0..12).map(|i| Dab { p: [at[0], at[1], 3.0 * i as f64], n, ..Default::default() }).collect::<Vec<Dab>>()).unwrap();
        v.end_stroke();
        v
    };
    let mut v = wall(2.0);
    assert!(v.moved(0.5) && v.moved(2.0) && !v.moved(60.0));
    v.undo();
    assert!(!v.moved(0.01));
    assert!(!wall(0.05).moved(0.5));
}
