//! Whole strokes (`src/whole.rs`): one shape per stroke for every tool, the same however its points came, smooth and in one piece. Strokes without the flag make the
//! bricks they always made.

use jc3_sculpt3d::brush::{noise3, Brush, Dab, Falloff, Shape, Tool, FLATTEN_CUT_ONLY, FLATTEN_FILL_ONLY, FLATTEN_WALL, TUNNEL_BED, WHOLE_STROKE};
use jc3_sculpt3d::ground::{Grid, Ground};
use jc3_sculpt3d::capi::raycast;
use jc3_sculpt3d::hash::fnv1a;
use jc3_sculpt3d::io;
use jc3_sculpt3d::volume::Volume;
use rayon::prelude::*;

/// Rough ground from the kernel's own value noise (no sine or exponential of a C library in it: the hashes below hold on every PC).
fn rough() -> Ground {
    let (n, x0) = (129usize, -128.0);
    let mut data = vec![0f32; n * n];
    for r in 0..n {
        for c in 0..n {
            let (x, z) = (x0 + 2.0 * c as f64, x0 + 2.0 * (n - 1 - r) as f64);
            data[r * n + c] = (30.0 + 14.0 * noise3([x / 50.0, 0.5, z / 50.0], 5) + 2.5 * noise3([x / 9.0, 0.5, z / 9.0], 6)) as f32;
        }
    }
    Ground::Grid(Grid { data, cols: n, rows: n, x0, z0: x0, step: 2.0, north_up: true })
}

/// A scribble of 14 points over the ground around (x, z), each with a tilted normal and a move.
fn scribble(v: &Volume, x: f64, z: f64) -> Vec<Dab> {
    let h = |x: f64, z: f64| match &v.ground {
        Ground::Grid(g) => g.height(x, z),
        _ => unreachable!(),
    };
    let mut last = [x, h(x, z), z];
    (0..14)
        .map(|i| {
            let t = i as f64;
            let (px, pz) = (x + 1.7 * t, z + 6.0 * noise3([t / 3.0, 0.0, x], 9));
            let p = [px, h(px, pz) - 0.5, pz];
            let d = [p[0] - last[0], 0.8, p[2] - last[2]];
            last = p;
            Dab { p, n: [0.2, 0.9, noise3([t, 1.0, 1.0], 3) * 0.3], d }
        })
        .collect()
}

#[test]
fn old_strokes_keep_their_bricks() {
    use Tool::*;
    let b = |tool, strength, hardness, param| Brush { tool, radius: 6.5, strength, hardness, param, ..Default::default() };
    let cases: [(&str, Brush, u64); 20] = [
        ("add", b(Add, 0.4, 0.2, 0.0), 0x6ba34573a20f37b9),
        ("dig", b(Dig, 0.4, 0.0, 0.0), 0xe4bffb7e51e2dc4b),
        ("dig, spheres", Brush { shape: Shape::Sphere, falloff: Falloff::Sharp, ..b(Dig, 0.7, 0.0, 0.0) },0x8040cf105c7bf5cd),
        ("inflate", Brush { falloff: Falloff::Linear, ..b(Inflate, 0.3, 0.0, 0.0) },0x9081e9f1e30113b3),
        ("deflate", b(Deflate, 0.3, 0.5, 0.0), 0x20f7d311678f1c9a),
        ("smooth", b(Smooth, 0.8, 0.0, 0.0), 0xcc2c14c110446b2f),
        ("flatten", Brush { plane: [0.1, 0.99, 0.0, 30.0], ..b(Flatten, 0.5, 0.0, 0.0) },0x22376ef717cb1cc4),
        ("flatten, cut", Brush { flags: FLATTEN_CUT_ONLY, ..b(Flatten, 0.5, 0.0, 0.0) },0x92aa460efbc4e6bd),
        ("flatten, fill", Brush { flags: FLATTEN_FILL_ONLY, falloff: Falloff::Constant, ..b(Flatten, 0.5, 0.0, 0.0) },0xd2f370592e4c4691),
        ("pinch", b(Pinch, 0.3, 0.0, 0.0), 0x59fc3d595dd11c2f),
        ("crease", b(Crease, 0.3, 0.0, 0.4), 0x60b1ef859a27f7e0),
        ("grab", b(Grab, 0.9, 0.0, 0.0), 0xb679b9bfb745ab5a),
        ("noise", Brush { seed: 77, ..b(Noise, 0.3, 0.0, 2.5) },0x0086eba12e3f2c8c),
        ("fill", b(Fill, 0.8, 0.3, 0.0), 0x9aebf74bdc8f0a08),
        ("carve", b(Carve, 0.8, 0.3, 0.0), 0x362b4edcb5732e1a),
        ("tunnel", b(Tunnel, 1.0, 0.6, 0.6), 0xd9a9c01892f54ef5),
        ("tunnel, round", b(Tunnel, 0.5, 0.0, 0.0), 0xe0556a5576f7669d),
        ("tunnel, bed", Brush { flags: TUNNEL_BED, ..b(Tunnel, 1.0, 0.6, 0.4) },0x9927d11800530efa),
        ("extrude", b(Extrude, 0.25, 0.0, 3.0), 0x41145a4256cde200),
        ("extrude, narrow root", b(Extrude, 0.25, 0.0, 0.0), 0x2c52ff546ec6bf65),
    ];
    let mut all = Volume::new(0.5, rough()).unwrap(); // (each on the one before it, along a row that overlaps)
    let mut bad = Vec::new();
    for (i, (name, brush, want)) in cases.iter().enumerate() {
        let mut one = Volume::new(0.5, rough()).unwrap();
        for v in [&mut one, &mut all] {
            let dabs = scribble(v, -70.0 + 5.0 * i as f64, 10.0);
            v.begin_stroke(*brush);
            for d in dabs {
                v.dab(d).unwrap();
            }
            v.end_stroke();
        }
        let got = fnv1a(&[raw(&one), raw(&all)].concat());
        if got != *want {
            bad.push(format!("{name}: {got:#018x}"));
        }
    }
    assert!(bad.is_empty(), "{bad:#?}");
}

/// Every stored sample, in the bricks' order.
fn raw(v: &Volume) -> Vec<u8> {
    let mut keys: Vec<&[i32; 3]> = v.bricks.keys().collect();
    keys.sort();
    keys.iter().flat_map(|k| k.iter().flat_map(|c| c.to_le_bytes()).chain((0..512).flat_map(|i| v.bricks[*k].get(i).to_le_bytes())).collect::<Vec<u8>>()).collect()
}

const WHOLE_TOOLS: [Tool; 11] = [Tool::Dig, Tool::Tunnel, Tool::Fill, Tool::Smooth, Tool::Flatten, Tool::Inflate, Tool::Deflate, Tool::Noise, Tool::Pinch, Tool::Crease, Tool::Grab];

/// The brush the game sends for a tool at radius `r`, strength 0.5.
fn whole(tool: Tool, r: f64) -> Brush {
    let strength = match tool {
        Tool::Noise => 0.0125 * r,
        Tool::Inflate | Tool::Deflate | Tool::Crease => 0.06 * r,
        Tool::Grab => 1.0,
        _ => 0.5,
    };
    let param = match tool {
        Tool::Dig => 0.5 * r,
        Tool::Tunnel => 0.6,
        _ => 0.0,
    };
    Brush { tool, radius: r, strength, param, seed: 7, plane: if tool == Tool::Flatten { [0.0, 1.0, 0.0, 32.0] } else { [0.0; 4] }, flags: WHOLE_STROKE, ..Default::default() }
}

fn height(v: &Volume, x: f64, z: f64) -> f64 {
    match &v.ground {
        Ground::Grid(g) => g.height(x, z),
        Ground::Flat(h) => *h,
        _ => unreachable!(),
    }
}

/// `n` points every quarter radius over the ground from (x, z) on, weaving, as deep in it as the tool has its ball.
fn walk(v: &Volume, b: &Brush, x: f64, z: f64, n: usize) -> Vec<Dab> {
    let r = b.radius;
    let deep = if matches!(b.tool, Tool::Dig | Tool::Tunnel | Tool::Fill) { 0.4 * r } else { 0.0 };
    let at = |i: usize| {
        let t = i as f64 * 0.25 * r;
        let (px, pz) = (x + t, z + 0.8 * r * noise3([t / (2.0 * r), 0.0, x], 9));
        [px, height(v, px, pz) - deep, pz]
    };
    (0..n)
        .map(|i| {
            let (p, q) = (at(i), at(i.saturating_sub(1)));
            Dab { p, n: [0.1, 0.99, 0.05], d: if b.tool == Tool::Grab { [p[0] - q[0], p[1] - q[1], p[2] - q[2]] } else { [0.0; 3] } }
        })
        .collect()
}

/// Random numbers that are the same on every run.
struct Rng(u64);

impl Rng {
    fn new(seed: u64) -> Rng {
        let mut r = Rng(seed.wrapping_mul(0x9E37_79B9_7F4A_7C15) | 1);
        (0..4).for_each(|_| _ = r.f(0.0, 1.0));
        r
    }
    fn f(&mut self, lo: f64, hi: f64) -> f64 {
        self.0 ^= self.0 << 13;
        self.0 ^= self.0 >> 7;
        self.0 ^= self.0 << 17;
        lo + (hi - lo) * (self.0 >> 11) as f64 / (1u64 << 53) as f64
    }
    fn n(&mut self, n: usize) -> usize {
        self.f(0.0, n as f64) as usize
    }
}

/// Any brush the tool can have (strength up to the most the game sends for a point) and a hand's way over the ground from (x, z) on: weaving, now and then held still or gone back, up off the ground and down into it.
fn anything(v: &Volume, tool: Tool, x: f64, z: f64, u: &mut Rng) -> (Brush, Vec<Dab>) {
    let r = u.f(1.5, 12.0);
    sized(v, tool, r, x, z, u)
}

fn sized(v: &Volume, tool: Tool, r: f64, x: f64, z: f64, u: &mut Rng) -> (Brush, Vec<Dab>) {
    let part = u.f(0.05, 1.0);
    let strength = match tool {
        Tool::Noise => 0.025 * r * part,
        Tool::Inflate | Tool::Deflate | Tool::Crease => 0.12 * r * part,
        _ => part,
    };
    let param = [0.0, u.f(0.1, 1.0) * if matches!(tool, Tool::Tunnel | Tool::Crease) { 1.0 } else { r }][u.n(2)];
    let plane = if u.n(2) == 0 { [0.0; 4] } else { [u.f(-0.3, 0.3), 1.0, u.f(-0.3, 0.3), height(v, x, z) + u.f(-3.0, 3.0)] };
    let brush = Brush {
        tool,
        shape: [Shape::Capsule, Shape::Sphere][u.n(2)],
        falloff: [Falloff::Smooth, Falloff::Linear, Falloff::Sharp, Falloff::Constant][u.n(4)],
        radius: r,
        strength,
        hardness: [0.0, u.f(0.0, 1.0)][u.n(2)],
        param,
        seed: u.n(1000) as u32,
        plane,
        flags: WHOLE_STROKE | if tool == Tool::Flatten { [0, 1, 2, 4][u.n(4)] } else { 0 },
    };
    let deep = if matches!(tool, Tool::Dig | Tool::Tunnel | Tool::Fill) { 0.4 * r } else { 0.0 };
    let (mut at, mut way, mut up) = ([x, 0.0, z], u.f(0.0, 6.28), 0.0);
    at[1] = height(v, x, z) - deep;
    let mut last = at;
    let dabs = (0..1 + u.n(40))
        .map(|_| {
            if u.n(5) != 0 {
                way += u.f(-0.6, 0.6) + if u.n(12) == 0 { 3.1 } else { 0.0 };
                up += u.f(-0.12, 0.12) * r;
                let (c, s) = (way.cos() * 0.3 * r, way.sin() * 0.3 * r);
                at = [at[0] + c, height(v, at[0] + c, at[2] + s) - deep + up, at[2] + s];
            }
            let d = [0, 1, 2].map(|c| at[c] - last[c]);
            last = at;
            Dab { p: at, n: [u.f(-0.5, 0.5), 1.0, u.f(-0.5, 0.5)], d }
        })
        .collect();
    (brush, dabs)
}

fn stroke(v: &mut Volume, b: Brush, dabs: &[Dab]) {
    v.begin_stroke(b);
    v.dabs(dabs).unwrap();
    v.end_stroke();
}

/// Loose pieces of rock in the air and bubbles of air in the rock, of samples joined along the axes: (rock?, samples, one of them), in the box round the stored bricks.
fn loose(v: &Volume) -> Vec<(bool, usize, [i32; 3])> {
    if v.bricks.is_empty() {
        return Vec::new();
    }
    let lo: [i32; 3] = std::array::from_fn(|c| v.bricks.keys().map(|k| k[c]).min().unwrap() * 8 - 2);
    let n: [usize; 3] = std::array::from_fn(|c| (v.bricks.keys().map(|k| k[c]).max().unwrap() * 8 + 10 - lo[c]) as usize);
    let d = v.gather(lo[0], lo[1], lo[2], n[0], n[1], n[2], 1);
    let step = [1, n[0], n[0] * n[1]];
    let mut seen = vec![false; d.v.len()];
    let (mut out, mut todo) = (Vec::new(), Vec::new());
    for s in 0..seen.len() {
        if seen[s] {
            continue;
        }
        let rock = d.v[s] <= 0;
        let (mut size, mut open) = (0, false);
        seen[s] = true;
        todo.push(s);
        while let Some(i) = todo.pop() {
            size += 1;
            let l = [i % n[0], i / n[0] % n[1], i / step[2]];
            for c in 0..3 {
                for (out, j) in [(l[c] == 0, i.wrapping_sub(step[c])), (l[c] + 1 == n[c], i + step[c])] {
                    if out {
                        open = true;
                    } else if !seen[j] && (d.v[j] <= 0) == rock {
                        seen[j] = true;
                        todo.push(j);
                    }
                }
            }
        }
        if !open {
            out.push((rock, size, [lo[0] + (s % n[0]) as i32, lo[1] + (s / n[0] % n[1]) as i32, lo[2] + (s / step[2]) as i32]));
        }
    }
    out
}

/// Rough ground with a few strokes in it, old ones and whole ones: what a stroke starts from.
fn worked(seed: u64) -> Volume {
    let mut v = Volume::new(0.5, rough()).unwrap();
    let u = &mut Rng::new(seed);
    for i in 0..5 {
        let (x, z) = (u.f(-15.0, 15.0), u.f(-15.0, 15.0));
        let tool = [Tool::Fill, Tool::Dig, Tool::Noise, Tool::Tunnel, Tool::Inflate, Tool::Extrude][u.n(6)];
        let (mut b, dabs) = anything(&v, tool, x, z, u);
        if i % 2 == 0 {
            b.flags = 0;
        }
        stroke(&mut v, b, &dabs);
    }
    v
}

/// The box the last call gave holds all that differs from `was`.
fn in_box(v: &Volume, was: &std::collections::HashMap<[i32; 3], jc3_sculpt3d::Brick>) {
    let b = v.changed_box();
    let keys = v.bricks.keys().chain(was.keys());
    for k in keys.filter(|k| v.bricks.get(*k) != was.get(*k)) {
        let b = b.expect("a box");
        for c in 0..3 {
            let (lo, hi) = (k[c] as f64 * 4.0, k[c] as f64 * 4.0 + 3.5);
            assert!(b[c] <= lo && b[c + 3] >= hi, "brick {k:?} changed, box {b:?}");
        }
    }
}

/// How many random cases of each tool (`S3D_CASES` for more).
fn cases(or: usize) -> usize {
    std::env::var("S3D_CASES").ok().and_then(|s| s.parse().ok()).unwrap_or(or)
}

/// `f` of 0..n on up to eight threads, in order. (Not rayon's: each volume has a pool of its own, and a worker that waits for one would run other cases on top.)
fn each<R: Send>(n: usize, f: impl Fn(usize) -> R + Sync) -> Vec<R> {
    let next = std::sync::atomic::AtomicUsize::new(0);
    let threads = std::thread::available_parallelism().map_or(1, |n| n.get()).min(8);
    let mut all: Vec<(usize, R)> = std::thread::scope(|s| {
        let work = || {
            let mut out = Vec::new();
            loop {
                let i = next.fetch_add(1, std::sync::atomic::Ordering::Relaxed);
                if i >= n {
                    return out;
                }
                out.push((i, f(i)));
            }
        };
        let hs: Vec<_> = (0..threads).map(|_| s.spawn(work)).collect();
        hs.into_iter().flat_map(|h| h.join().unwrap()).collect()
    });
    all.sort_by_key(|a| a.0);
    all.into_iter().map(|a| a.1).collect()
}

/// Point by point, in random lots, all at once, on one thread or many, replayed from the log, undone and done again: the same bits, also halfway through.
#[test]
fn one_shape_however_the_points_came() {
    let tools: Vec<Tool> = WHOLE_TOOLS.into_iter().chain([Tool::Extrude]).collect();
    each(tools.len() * cases(6), |i| {
        let (tool, u) = (tools[i % tools.len()], &mut Rng::new(i as u64 + 900));
        let mut start = worked(i as u64);
        start.set_threads(if i % 4 == 0 { 3 } else { 1 });
        let (b, dabs) = anything(&start, tool, u.f(-10.0, 10.0), u.f(-10.0, 10.0), u);
        let ground = raw(&start);
        let all = |v: &mut Volume| {
            v.begin_stroke(b);
            v.dabs(&dabs).unwrap();
        };
        let again = || {
            let mut v = worked(i as u64);
            v.set_threads(1);
            v
        };
        let (mut one, mut lots, mut whole) = (start, again(), again());
        let half = u.n(dabs.len() + 1);
        one.begin_stroke(b);
        for (n, d) in dabs.iter().enumerate() {
            if n == half {
                break;
            }
            let was = one.bricks.iter().map(|(k, b)| (*k, b.clone())).collect();
            one.dab(*d).unwrap();
            in_box(&one, &was);
        }
        lots.begin_stroke(b);
        let mut n = 0;
        while n < half {
            let m = (n + 1 + u.n(6)).min(half);
            lots.dabs(&dabs[n..m]).unwrap();
            n = m;
        }
        let what = format!("case {i}: {b:?}, {half} of {} points", dabs.len());
        assert!(raw(&one) == raw(&lots), "{what}: lots differ halfway");
        for d in &dabs[half..] {
            one.dab(*d).unwrap();
        }
        lots.dabs(&dabs[half..]).unwrap();
        all(&mut whole);
        assert!(raw(&one) == raw(&lots) && raw(&one) == raw(&whole), "{what}: the end differs");
        let done = raw(&whole);
        let (br, rec) = whole.end_stroke().unwrap();
        one.end_stroke();
        assert!(raw(&whole) == done && raw(&one) == done, "{what}: the stroke's end changed something");
        if tool != Tool::Grab {
            assert_eq!(rec.len(), dabs.len());
        }
        let mut log = again();
        io::apply_stroke(&mut log, &io::stroke_json(0.5, &br, &rec)).unwrap();
        assert!(raw(&log) == done, "{what}: the replay differs");
        if done != ground {
            assert!(whole.undo() && raw(&whole) == ground, "{what}: undo");
            assert!(whole.redo() && raw(&whole) == done, "{what}: redo");
        }
    });
}

/// The same for large brushes, whose sums and distances stand on a coarser lattice: a brick just out of reach must not know of a change it is not rebuilt for.
#[test]
fn large_brushes_too() {
    let tools = [Tool::Dig, Tool::Tunnel, Tool::Fill, Tool::Grab, Tool::Smooth, Tool::Pinch];
    let bad: Vec<String> = each(tools.len() * cases(6), |i| {
        let (tool, u) = (tools[i % tools.len()], &mut Rng::new(i as u64 + 31_000));
        let mut one = Volume::new(0.5, rough()).unwrap();
        one.set_threads(1);
        let r = u.f(16.0, 30.0);
        let (mut b, mut dabs) = sized(&one, tool, r, 0.0, 0.0, u);
        b.hardness = u.f(0.4, 1.0);
        dabs.truncate(16);
        let mut whole = Volume::new(0.5, rough()).unwrap();
        whole.set_threads(1);
        stroke(&mut whole, b, &dabs);
        one.begin_stroke(b);
        dabs.iter().for_each(|d| one.dab(*d).unwrap());
        (raw(&one) != raw(&whole)).then(|| format!("case {i}: {b:?}, {} points", dabs.len()))
    })
    .into_iter()
    .flatten()
    .collect();
    assert!(bad.is_empty(), "{bad:#?}");
}

/// How far from its points a stroke changes the field: the caller and the build pick what to mesh again by this. A tube blends out past its radius, the others stop there.
#[test]
fn nothing_changes_out_of_reach() {
    let far = each(WHOLE_TOOLS.len() * 2, |i| {
        let (tool, r) = (WHOLE_TOOLS[i / 2], [8.0, 24.0][i % 2]);
        let mut v = Volume::new(0.5, rough()).unwrap();
        v.set_threads(1);
        let b = whole(tool, r);
        let dabs = walk(&v, &b, -10.0, 0.0, 8);
        v.begin_stroke(b);
        v.dabs(&dabs).unwrap();
        let may = if matches!(tool, Tool::Dig | Tool::Tunnel | Tool::Fill) { jc3_sculpt3d::tube::reach(&b) - r } else { 0.0 };
        let (mut field, mut most) = (0f64, 0f64);
        for (k, brick) in &v.bricks {
            for i in 0..512 {
                let p: [f64; 3] = std::array::from_fn(|c| 0.5 * (k[c] * 8 + [i % 8, i / 64, i / 8 % 8][[0, 2, 1][c]]) as f64);
                let (now, was) = (brick.get(i as usize), jc3_sculpt3d::ground::quant(v.field_before(p), 0.5));
                if now != was {
                    let d = dabs.windows(2).map(|w| to_segment(p, w[0].p, w[1].p)).fold(f64::INFINITY, f64::min) - r;
                    field = field.max(d);
                    // (deep in the rock the field changes by metres where a wall came near: only a sample that turned tells how far the surface went)
                    if d > may && (now > 0) != (was > 0) {
                        most = most.max((now as f64 - was as f64).abs() / 512.0);
                    }
                }
            }
        }
        (tool, r, field, most, may)
    });
    for (tool, r, field, most, may) in far {
        eprintln!("{:8} r {r:4}: the field changes up to {field:5.2} m past the radius (may: {may:.2}), the surface moves {most:.3} m beyond that", tool.name());
        // (a sample reads the lattice up to a cell away, at most an eighth of the radius: the stroke's faint end)
        assert!(field <= may + r / 8.0 && most <= 0.01 * r, "{tool:?} r {r}: {field} m past the radius, {may} allowed; the surface moves {most} m beyond that");
    }
}

fn to_segment(p: [f64; 3], a: [f64; 3], b: [f64; 3]) -> f64 {
    use jc3_sculpt3d::{add, dot, len, scale, sub};
    let ab = sub(b, a);
    let t = (dot(sub(p, a), ab) / dot(ab, ab).max(1e-12)).clamp(0.0, 1.0);
    len(sub(p, add(a, scale(ab, t))))
}

/// How far apart two volumes' surfaces lie: the farthest a point of one, met from above or from the sides, is from the other (m).
fn apart(a: &Volume, b: &Volume, at: [f64; 3], r: f64) -> f64 {
    let mut worst = 0.0f64;
    for (v, w) in [(a, b), (b, a)] {
        for i in 0..900 {
            let (s, t) = (((i % 30) as f64 / 14.5 - 1.0) * r, ((i / 30) as f64 / 14.5 - 1.0) * r);
            for (o, d) in [([at[0] + s, at[1] + 60.0, at[2] + t], [0.0, -1.0, 0.0]), ([at[0] + s, at[1] + t, at[2] + 60.0], [0.0, 0.0, -1.0]), ([at[0] + 60.0, at[1] + s, at[2] + t], [-1.0, 0.0, 0.0])] {
                let Some((p, _)) = (v.field(o) > 0.0).then(|| raycast(v, o, d, 120.0)).flatten() else { continue };
                let g = w.gradient(p);
                worst = worst.max((w.field(p) / (g[0] * g[0] + g[1] * g[1] + g[2] * g[2]).sqrt().max(0.3)).abs());
            }
        }
    }
    worst
}

/// The same way of the hand in 24, 60 or 240 points makes the same tube, to half a hundredth of the radius, and a grab only knows its ends.
#[test]
fn the_shape_does_not_depend_on_the_frame_rate() {
    for tool in [Tool::Dig, Tool::Tunnel, Tool::Fill, Tool::Extrude, Tool::Grab] {
        for r in [3.0, 8.0] {
            let b = whole(tool, r);
            let draw = |n: usize| {
                let mut v = Volume::new(0.5, rough()).unwrap();
                let way = |t: f64| {
                    let (x, z) = (4.0 * r * (t - 0.5), 1.5 * r * noise3([3.0 * t, 0.5, 0.5], 4));
                    [x, height(&v, x, z) - 0.2 * r + 2.0 * r * t * (1.0 - t), z]
                };
                let dabs: Vec<Dab> = (0..=n)
                    .map(|i| {
                        let (p, q) = (way(i as f64 / n as f64), way(i.saturating_sub(1) as f64 / n as f64));
                        Dab { p, n: [0.0, 1.0, 0.0], d: [p[0] - q[0], p[1] - q[1], p[2] - q[2]] }
                    })
                    .collect();
                stroke(&mut v, b, &dabs);
                v
            };
            let fine = draw(240);
            for n in [24, 60] {
                let v = draw(n);
                if tool == Tool::Grab {
                    assert!(raw(&v) == raw(&fine), "grab r {r}: {n} points");
                    continue;
                }
                let off = apart(&fine, &v, [0.0, 30.0, 0.0], 3.0 * r);
                eprintln!("{} r {r}: {n} points against 240: {off:.3} m apart", tool.name());
                assert!(off <= 0.005 * r, "{} r {r}: {n} points {off} m apart", tool.name());
            }
        }
    }
}

/// How rough a line of heights is: the mean size of its second difference over `step` (m).
fn rough_line(h: &[f64], step: usize) -> f64 {
    let d: Vec<f64> = (step..h.len() - step).map(|i| (h[i - step] - 2.0 * h[i] + h[i + step]).abs()).collect();
    d.iter().sum::<f64>() / d.len() as f64
}

/// A dig dragged along lumpy ground leaves an even floor and even walls, and smooth levels the lumps, both far better than dab by dab.
#[test]
fn whole_strokes_are_smoother() {
    let lumps = |x: f64, z: f64| 30.0 + 0.9 * noise3([x / 3.0, 0.5, z / 3.0], 21) + 0.5 * noise3([x / 1.5, 0.5, z / 1.5], 22);
    let new = || Volume::new(0.5, shaped(lumps)).unwrap();
    let line = |v: &Volume, z: f64| -> Vec<f64> { (0..80).map(|i| raycast(v, [-10.0 + 0.25 * i as f64, 60.0, z], [0.0, -1.0, 0.0], 100.0).unwrap().0[1]).collect() };
    let mean = |v: &Volume, zs: &[f64]| zs.iter().map(|&z| rough_line(&line(v, z), 4)).sum::<f64>() / zs.len() as f64;
    let ground = mean(&new(), &[-2.0, 0.0, 2.0]);
    for r in [4.0, 8.0] {
        // dig: the hand follows the ground, a little unsteady; without the flag at the strength that digs about as deep
        let (mut old, mut now) = (new(), new());
        let dabs = |deep: f64| -> Vec<Dab> {
            (0..120)
                .map(|i| {
                    let (x, z) = (-18.0 + 0.3 * i as f64, 0.15 * r * noise3([i as f64 / 2.0, 0.5, 0.5], 8));
                    Dab { p: [x, lumps(x, z) - deep, z], n: [0.0, 1.0, 0.0], ..Default::default() }
                })
                .collect()
        };
        stroke(&mut old, Brush { flags: 0, param: 0.0, ..whole(Tool::Dig, r) }, &dabs(0.0));
        stroke(&mut now, whole(Tool::Dig, r), &dabs(0.4 * r));
        let (o, n) = (mean(&old, &[-0.4 * r, 0.0, 0.4 * r]), mean(&now, &[-0.4 * r, 0.0, 0.4 * r]));
        eprintln!("dig r {r}: uneven by {o:.4} m dab by dab, {n:.4} m whole (ground {ground:.4})");
        assert!(n < 0.35 * o && n < 0.2 * ground, "dig r {r}: {n} against {o}");
        // smooth: to and fro over the place
        let (mut old, mut now) = (new(), new());
        let dabs: Vec<Dab> = (0..160)
            .map(|i| {
                let (x, z) = ((i % 40) as f64 / 20.0 - 1.0, (i / 40) as f64 - 1.5);
                let (x, z) = (13.0 * if i / 40 % 2 == 0 { x } else { -x }, 0.5 * r * z);
                Dab { p: [x, lumps(x, z), z], n: [0.0, 1.0, 0.0], ..Default::default() }
            })
            .collect();
        stroke(&mut old, Brush { flags: 0, ..whole(Tool::Smooth, r) }, &dabs);
        stroke(&mut now, whole(Tool::Smooth, r), &dabs);
        let (o, n) = (mean(&old, &[-1.0, 0.0, 1.0]), mean(&now, &[-1.0, 0.0, 1.0]));
        eprintln!("smooth r {r}: uneven by {o:.4} m dab by dab, {n:.4} m whole (ground {ground:.4})");
        assert!(n < 0.35 * o && n < 0.1 * ground, "smooth r {r}: {n} against {o}");
    }
}

/// Random strokes of every tool, on fresh ground, at its edge and on top of each other: nothing a stroke cut loose floats in the air or is missing in the rock.
#[test]
fn no_loose_bits() {
    let bad: Vec<String> = each(WHOLE_TOOLS.len() * cases(25), |i| {
        let (tool, u) = (WHOLE_TOOLS[i % WHOLE_TOOLS.len()], &mut Rng::new(i as u64 + 77_000));
        let mut v = Volume::new(0.5, rough()).unwrap();
        v.set_threads(1);
        // a third of them at the corner of the ground (128, 128)
        let (x, z) = if i % 3 == 0 { (u.f(118.0, 130.0), u.f(118.0, 130.0)) } else { (u.f(-80.0, 80.0), u.f(-80.0, 80.0)) };
        let (b, dabs) = anything(&v, tool, x, z, u);
        stroke(&mut v, b, &dabs);
        let first = loose(&v);
        // more on top: there larger pieces may come off (a fin dug through), specks not
        for _ in 0..2 {
            let (b, dabs) = anything(&v, WHOLE_TOOLS[u.n(11)], x + u.f(-5.0, 5.0), z + u.f(-5.0, 5.0), u);
            stroke(&mut v, b, &dabs);
        }
        let specks: Vec<_> = loose(&v).into_iter().filter(|l| l.1 <= 7).collect();
        (!first.is_empty() || !specks.is_empty()).then(|| format!("case {i}, {b:?}: {first:?}, later {specks:?}"))
    })
    .into_iter()
    .flatten()
    .collect();
    assert!(bad.is_empty(), "{} strokes: {:#?}", bad.len(), &bad[..bad.len().min(5)]);
}

/// What each tool is for, with the strengths the game sends: a short stroke does it, and a longer one does more of it.
#[test]
fn every_tool_does_its_work() {
    let r = 8.0;
    let ridge = |x: f64| 30.0 + 4.0 / (1.0 + (x / 4.0f64).powi(2));
    let run = |tool: Tool, n: usize, sign: f64| {
        let mut v = Volume::new(0.5, shaped(|x, _| ridge(x))).unwrap();
        let b = Brush { plane: [0.0; 4], ..whole(tool, r) };
        let deep = if matches!(tool, Tool::Dig | Tool::Tunnel) { 0.4 * r } else { 0.0 };
        let dabs: Vec<Dab> = (0..n)
            .map(|i| match tool {
                Tool::Grab => Dab { p: [0.0, 34.0 + sign * 0.5 * (i + 1) as f64, 0.0], n: [0.0, 1.0, 0.0], d: [0.0, sign * 0.5, 0.0] },
                _ => Dab { p: [0.0, 34.0 - deep, 0.5 * (i % 9) as f64 - 2.0], n: [0.0, 1.0, 0.0], ..Default::default() },
            })
            .collect();
        stroke(&mut v, b, &dabs);
        // the top of the ridge, and how much wider it is 4 m below its old top than it was
        let h = |x: f64| raycast(&v, [x, 90.0, 0.01], [0.0, -1.0, 0.0], 100.0).unwrap().0[1];
        (h(0.01) - 34.0, h(3.0) - ridge(3.0))
    };
    for (tool, up, side) in [
        (Tool::Dig, -1.0, -1.0),
        (Tool::Tunnel, -1.0, -1.0),
        (Tool::Fill, 1.0, 1.0),
        (Tool::Inflate, 1.0, 1.0),
        (Tool::Deflate, -1.0, -1.0),
        (Tool::Smooth, -1.0, 0.0),
        (Tool::Flatten, 0.0, 1.0),
        (Tool::Pinch, 0.0, -1.0),
        (Tool::Crease, -1.0, -1.0),
        (Tool::Grab, 1.0, 1.0),
    ] {
        let (few, many) = (run(tool, 4, 1.0), run(tool, 40, 1.0));
        eprintln!("{:8} 4 points: top {:+.2}, side {:+.2}; 40 points: top {:+.2}, side {:+.2}", tool.name(), few.0, few.1, many.0, many.1);
        for (dir, few, many) in [(up, few.0, many.0), (side, few.1, many.1)] {
            if dir != 0.0 {
                assert!(few * dir > 0.15 && many * dir >= few * dir - 0.01, "{}: {few} then {many}", tool.name());
            }
        }
    }
    let down = run(Tool::Grab, 4, -1.0);
    assert!((run(Tool::Grab, 4, 1.0).0 - 2.0).abs() < 0.02 && (down.0 + 2.0).abs() < 0.02, "the rock in the hand moves with it");
}

/// A grab that comes back to where it started leaves the ground as it was, bit for bit, and no brick behind.
#[test]
fn a_grab_can_go_back() {
    let mut v = worked(3);
    let was = raw(&v);
    let p = [2.0, height(&v, 2.0, 1.0), 1.0];
    v.begin_stroke(whole(Tool::Grab, 7.0));
    let at = [[0.0, 0.0, 0.0], [3.0, 4.0, 1.0], [9.0, 11.0, -4.0], [2.0, 5.0, 0.0], [0.0, 0.0, 0.0]];
    for w in at.windows(2) {
        let d = Dab { p: std::array::from_fn(|c| p[c] + w[1][c]), n: [0.0, 1.0, 0.0], d: std::array::from_fn(|c| w[1][c] - w[0][c]) };
        v.dab(d).unwrap();
        if w[1] != at[0] {
            assert!(raw(&v) != was);
        }
    }
    assert!(raw(&v) == was);
    let undos = v.undo.len();
    let (_, dabs) = v.end_stroke().unwrap();
    assert_eq!((dabs.len(), v.undo.len()), (2, undos));
}

/// Input past the limits is refused with a reason, costs nothing, and the points round it still count.
#[test]
fn too_large_is_refused() {
    let good = Dab { p: [0.0, 30.0, 0.0], n: [0.0, 1.0, 0.0], ..Default::default() };
    let far = |x: f64| Dab { p: [x, 30.0, 0.0], d: [x, 0.0, 0.0], ..good };
    for tool in WHOLE_TOOLS {
        let b = whole(tool, 6.0);
        let (mut v, mut only) = (Volume::new(0.5, rough()).unwrap(), Volume::new(0.5, rough()).unwrap());
        v.begin_stroke(b);
        let e = v.dabs(&[good, far(f64::NAN), far(9e5), far(4.0)]).unwrap_err();
        assert!(!e.is_empty());
        stroke(&mut only, b, &[good, far(4.0)]);
        assert!(raw(&v) == raw(&only), "{}: {e}", tool.name());
        // over the largest radius: nothing at all
        let mut v = Volume::new(0.5, rough()).unwrap();
        v.begin_stroke(Brush { radius: 300.0, ..b });
        let e = v.dab(good).unwrap_err();
        assert!(e.contains("300"), "{e}");
        assert!(v.changed_box().is_none() && v.bricks.is_empty());
        // a small brush over a long way, as one jump of the hand
        let mut v = Volume::new(0.5, rough()).unwrap();
        v.begin_stroke(Brush { radius: 0.5, ..b });
        let _ = v.dabs(&[good, far(600.0)]);
    }
}

/// Rayon's waiting jobs run others on top of themselves: a brick's arrays must not pile up there (a grab at 256 m once ran out of 2 MB).
#[test]
fn a_small_stack_is_enough() {
    let pool = rayon::ThreadPoolBuilder::new().num_threads(8).stack_size(256 << 10).build().unwrap();
    pool.install(|| {
        for tool in WHOLE_TOOLS {
            let mut v = Volume::new(0.5, rough()).unwrap();
            let b = whole(tool, 30.0);
            let dabs = walk(&v, &b, -20.0, 0.0, 5);
            v.begin_stroke(b);
            dabs.iter().for_each(|d| v.dab(*d).unwrap());
        }
    });
}

/// `s3d_stroke_dabs`: the box, the return codes, tools without the flag, and the ray on the surface from before the stroke.
#[test]
fn the_c_call() {
    use jc3_sculpt3d::capi::{s3d_last_error, s3d_raycast, s3d_stroke_begin, s3d_stroke_dabs, s3d_stroke_end, S3dBrush, S3dDab};
    let c = |b: Brush| S3dBrush {
        tool: b.tool as i32,
        shape: 1,
        falloff: 0,
        flags: b.flags,
        radius: b.radius,
        strength: b.strength,
        hardness: b.hardness,
        param: b.param,
        seed: b.seed,
        pad: 0,
        plane: b.plane,
    };
    for flags in [0, WHOLE_STROKE] {
        for tool in WHOLE_TOOLS {
            let mut v = Volume::new(0.5, rough()).unwrap();
            let b = Brush { flags, ..whole(tool, 6.0) };
            let dabs = walk(&v, &b, 0.0, 0.0, 9);
            let mut d: Vec<S3dDab> = dabs.iter().map(|d| S3dDab { p: d.p, n: d.n, d: d.d }).collect();
            let ray = |v: &mut Volume| {
                let (mut p, mut n, mut hit) = ([0.0; 3], [0.0; 3], 0);
                assert_eq!(unsafe { s3d_raycast(v, [6.0, 90.0, dabs[4].p[2]].as_ptr(), [0.0, -1.0, 0.0].as_ptr(), 100.0, p.as_mut_ptr(), n.as_mut_ptr(), &mut hit) }, 0);
                assert_eq!(hit, 1);
                p[1]
            };
            let before = ray(&mut v);
            let mut bx = [9.0; 6];
            unsafe {
                assert_eq!(s3d_stroke_dabs(&mut v, 1, d.as_ptr(), bx.as_mut_ptr()), 3, "no stroke");
                assert!(bx[0] > bx[3]);
                assert_eq!(s3d_stroke_begin(&mut v, &c(b)), 0);
                assert_eq!(s3d_stroke_dabs(&mut v, 0, std::ptr::null(), bx.as_mut_ptr()), 0);
                assert!(bx[0] > bx[3], "nothing changed");
                assert_eq!(s3d_stroke_dabs(&mut v, 3, std::ptr::null(), bx.as_mut_ptr()), 3);
                assert_eq!(s3d_stroke_dabs(&mut v, u64::MAX, d.as_ptr(), bx.as_mut_ptr()), 3);
                d[8].p[1] = f64::NAN;
                assert_eq!(s3d_stroke_dabs(&mut v, 9, d.as_ptr(), bx.as_mut_ptr()), 2);
                assert!(s3d_last_error(std::ptr::null_mut(), 0) > 0);
                in_box(&v, &Default::default());
                assert!(bx[0] <= bx[3] && bx[1] <= bx[4] && bx[2] <= bx[5]);
                assert_eq!(v.changed_box().unwrap(), bx);
                d[8].p[1] = dabs[8].p[1];
                assert_eq!(s3d_stroke_dabs(&mut v, 1, &d[8], std::ptr::null_mut()), 0);
            }
            let during = ray(&mut v);
            assert_eq!(unsafe { s3d_stroke_end(&mut v, std::ptr::null_mut(), 0, std::ptr::null_mut()) }, 0);
            let after = ray(&mut v);
            if flags != 0 && matches!(tool, Tool::Dig | Tool::Tunnel | Tool::Fill) {
                assert!(during == before && (after - before).abs() > 1.0, "{}: {before} {during} {after}", tool.name());
            } else {
                assert_eq!(during, after, "{}", tool.name());
            }
            let mut one = Volume::new(0.5, rough()).unwrap();
            one.begin_stroke(b);
            dabs.iter().for_each(|d| one.dab(*d).unwrap());
            assert!(raw(&one) == raw(&v), "{}", tool.name());
        }
    }
}

/// Random strokes: how many leave loose bits, by tool (`S3D_N` of each; `S3D_FLAG=0` for the tools without the flag).
#[test]
#[ignore]
fn survey_loose_bits() {
    let env = |k: &str, or: usize| std::env::var(k).ok().and_then(|s| s.parse().ok()).unwrap_or(or);
    let (n, flag) = (env("S3D_N", 300), env("S3D_FLAG", 1));
    for tool in WHOLE_TOOLS.into_iter().filter(|t| std::env::var("S3D_TOOL").map_or(true, |n| n == t.name())) {
        let bad: Vec<_> = each(n, |i| {
            let u = &mut Rng::new(i as u64 * 100 + tool as u64);
            let mut v = Volume::new(0.5, rough()).unwrap();
            v.set_threads(1);
            let edge = i % 3 == 0;
            let (x, z) = if edge { (u.f(118.0, 130.0), u.f(118.0, 130.0)) } else { (u.f(-80.0, 80.0), u.f(-80.0, 80.0)) };
            let (mut b, dabs) = anything(&v, tool, x, z, u);
            if flag == 0 {
                b.flags &= !WHOLE_STROKE;
            }
            stroke(&mut v, b, &dabs);
            let l = loose(&v);
            (!l.is_empty()).then(|| (i, l, b, dabs.len()))
        })
        .into_iter()
        .flatten()
        .collect();
        let more = |rock: bool| bad.iter().flat_map(|b| &b.1).filter(|l| l.0 == rock).map(|l| l.1).collect::<Vec<_>>();
        eprintln!("{:8} {} of {n} strokes leave loose bits: rock of {:?} samples, air of {:?}", tool.name(), bad.len(), more(true), more(false));
        for b in bad.iter().take(env("S3D_SHOW", 0)) {
            eprintln!("    {b:?}");
        }
    }
}

/// The topmost surface over a square of `n` × `n` points 0.5 m apart round (x, z).
fn heights(v: &Volume, x: f64, z: f64, n: usize) -> Vec<f64> {
    let at = |i: usize| (i as f64 - 0.5 * n as f64) * 0.5;
    let one = |i: usize| raycast(v, [x + at(i % n), 120.0, z + at(i / n)], [0.0, -1.0, 0.0], 200.0).map_or(f64::NAN, |h| h.0[1]);
    (0..n * n).into_par_iter().map(one).collect()
}

/// How uneven a square of heights is over `step` points: the middle half of the height differences to the mean of the four neighbours (m).
fn uneven(h: &[f64], n: usize, step: usize) -> f64 {
    let mut d: Vec<f64> = Vec::new();
    for z in step..n - step {
        for x in step..n - step {
            let i = z * n + x;
            d.push((h[i] - 0.25 * (h[i - step] + h[i + step] + h[i - step * n] + h[i + step * n])).abs());
        }
    }
    d.sort_by(f64::total_cmp);
    let mid = &d[d.len() / 4..d.len() * 3 / 4];
    mid.iter().sum::<f64>() / mid.len() as f64
}

/// Every tool with and without the flag, the same points: how far it moved the ground in the middle and how uneven that is.
#[test]
#[ignore]
fn survey_effect() {
    for r in [4.0, 8.0, 20.0] {
        for tool in WHOLE_TOOLS {
            let mut line = format!("r {r:3} {:8}", tool.name());
            for flags in [0, WHOLE_STROKE] {
                let mut v = Volume::new(0.5, rough()).unwrap();
                let b = Brush { flags, ..whole(tool, r) };
                let n = 24;
                let dabs = walk(&v, &b, -0.125 * r * n as f64, 0.0, n);
                let c = dabs[n / 2].p;
                let m = ((r / 0.5) as usize).max(8);
                let was = heights(&v, c[0], c[2], m);
                stroke(&mut v, b, &dabs);
                let now = heights(&v, c[0], c[2], m);
                let (mean, most) = (was.iter().zip(&now).map(|(a, b)| b - a).sum::<f64>() / was.len() as f64, was.iter().zip(&now).map(|(a, b)| (b - a).abs()).fold(0.0, f64::max));
                line += &format!(" | {}: mean {mean:+6.2} m, most {most:5.2}, uneven {:.3} {:.3} (ground {:.3} {:.3})", if flags == 0 { "old" } else { "whole" }, uneven(&now, m, 1), uneven(&now, m, 4.min(m / 4)), uneven(&was, m, 1), uneven(&was, m, 4.min(m / 4)));
            }
            eprintln!("{line}");
        }
    }
}

/// Ground of `h(x, z)` on a 1 m grid, 128 m each way.
fn shaped(h: impl Fn(f64, f64) -> f64) -> Ground {
    let (n, x0) = (129usize, -64.0);
    let data = (0..n * n).map(|i| h(x0 + (i % n) as f64, x0 + (n - 1 - i / n) as f64) as f32).collect();
    Ground::Grid(Grid { data, cols: n, rows: n, x0, z0: x0, step: 1.0, north_up: true })
}

/// Pinch and crease along the top of a round ridge, and the profile across it.
#[test]
#[ignore]
fn survey_ridge() {
    for r in [4.0, 8.0, 16.0] {
        for (tool, up) in [(Tool::Pinch, 1.0), (Tool::Pinch, -1.0), (Tool::Crease, 1.0), (Tool::Crease, -1.0)] {
            for flags in [0, WHOLE_STROKE] {
                let ridge = |x: f64| 30.0 + up * 0.5 * r / (1.0 + (x / (0.5 * r)).powi(2));
                let mut v = Volume::new(0.5, shaped(|x, _| ridge(x))).unwrap();
                let b = Brush { flags, ..whole(tool, r) };
                let dabs: Vec<Dab> = (0..12).map(|i| Dab { p: [0.0, ridge(0.0), (i as f64 - 6.0) * 0.25 * r], n: [0.0, 1.0, 0.0], ..Default::default() }).collect();
                stroke(&mut v, b, &dabs);
                let at = |x: f64| raycast(&v, [x + 0.01, 120.0, 0.01], [0.0, -1.0, 0.0], 200.0).unwrap().0[1];
                let line: Vec<String> = (0..=8).map(|i| 0.125 * r * i as f64).map(|x| format!("{:6.2}{:+.2}", at(x), at(x) - ridge(x))).collect();
                eprintln!("r {r:2} {} {} {}: {}", tool.name(), if up > 0.0 { "ridge " } else { "valley" }, if flags == 0 { "old  " } else { "whole" }, line.join(" "));
            }
        }
    }
}

/// Scrubbing over the same place for minutes (`S3D_N` points at 12 per second, in ticks of one): what a step costs at the start and at the end (`S3D_R`, `S3D_T`, `S3D_TOOL`).
#[test]
#[ignore]
fn timing_long() {
    let list = |k: &str, or: &str| std::env::var(k).unwrap_or(or.into()).split(',').map(|s| s.parse::<f64>().unwrap()).collect::<Vec<_>>();
    let n = list("S3D_N", "2000")[0] as usize;
    for t in list("S3D_T", "16") {
        for r in list("S3D_R", "8") {
            for tool in [Tool::Extrude].into_iter().chain(WHOLE_TOOLS).filter(|t| std::env::var("S3D_TOOL").map_or(true, |n| n == t.name())) {
                let mut v = Volume::new(0.5, rough()).unwrap();
                v.set_threads(t as usize);
                let mut b = whole(tool, r);
                if tool == Tool::Extrude {
                    b.param = 0.5 * r;
                }
                v.begin_stroke(b);
                let mut last = [0.0; 3];
                let mut refused = 0;
                let ms: Vec<f64> = (0..n)
                    .map(|i| {
                        let a = i as f64 / 4.0;
                        let (x, z) = (1.5 * r * noise3([a / 4.0, 0.5, 0.5], 4), 1.5 * r * noise3([0.5, a / 4.0, 0.5], 5));
                        let p = [x, height(&v, x, z) - 0.4 * r, z];
                        let d = std::array::from_fn(|c| if i == 0 { 0.0 } else { p[c] - last[c] });
                        last = p;
                        let t = std::time::Instant::now();
                        refused += v.dab(Dab { p, n: [0.0, 1.0, 0.0], d }).is_err() as usize;
                        t.elapsed().as_secs_f64() * 1e3
                    })
                    .collect();
                let mid = |m: &[f64]| {
                    let mut m = m.to_vec();
                    m.sort_by(f64::total_cmp);
                    (m[m.len() / 2], m[m.len() - 1])
                };
                let (a, z) = (mid(&ms[..n / 10]), mid(&ms[n - n / 10..]));
                eprintln!("{t:2} threads r {r:3} {:8} {n} points: first tenth {:.2} ms (worst {:.2}), last {:.2} (worst {:.2}), {refused} refused", tool.name(), a.0, a.1, z.0, z.1);
            }
        }
    }
}

/// What one step of a running stroke costs (`--ignored --nocapture --test-threads 1`; `S3D_R` = radii, `S3D_T` = thread counts, `S3D_N` = points).
#[test]
#[ignore]
fn timing_steps() {
    let list = |k: &str, or: &str| std::env::var(k).unwrap_or(or.into()).split(',').map(|s| s.parse::<f64>().unwrap()).collect::<Vec<_>>();
    for t in list("S3D_T", "16,4") {
        for r in list("S3D_R", "8,16") {
            // (Flatten twice: the second is a wall)
            for (i, tool) in [Tool::Extrude].into_iter().chain(WHOLE_TOOLS).chain([Tool::Flatten]).enumerate().filter(|(_, t)| std::env::var("S3D_TOOL").map_or(true, |n| n == t.name())) {
                let mut v = Volume::new(0.5, rough()).unwrap();
                v.set_threads(t as usize);
                let mut b = whole(tool, r);
                if i > WHOLE_TOOLS.len() {
                    (b.flags, b.plane) = (b.flags | FLATTEN_WALL, [0.0, 0.0, 1.0, 0.0]);
                }
                let dabs = walk(&v, &b, -80.0, 0.0, list("S3D_N", "40")[0] as usize);
                v.begin_stroke(b);
                let mut ms: Vec<f64> = dabs
                    .iter()
                    .map(|d| {
                        let t = std::time::Instant::now();
                        v.dab(*d).unwrap();
                        t.elapsed().as_secs_f64() * 1e3
                    })
                    .collect();
                let first = ms[0];
                ms.sort_by(f64::total_cmp);
                let n = v.bricks.len();
                let t1 = std::time::Instant::now();
                v.end_stroke();
                eprintln!("{t:2} threads r {r:3} {:8}: median {:6.2} ms, worst {:6.2}, first {first:6.2}; end {:5.2} ms, {n} bricks, {} MB", tool.name(), ms[ms.len() / 2], ms[ms.len() - 1], t1.elapsed().as_secs_f64() * 1e3, v.bytes() >> 20);
            }
        }
    }
}
