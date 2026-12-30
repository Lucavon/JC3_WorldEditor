//! The roads' beds over the strokes (`beds.rs`): whatever is drawn, undone or redone under them, and however the beds or the ground change, the volume is the one a
//! replay of the strokes' log and then of the beds' gives, brick for brick: the build's order (`tools/editor/steps/sculpt3d.py` `logs`).

use jc3_sculpt3d::brush::{Brush, Dab, Falloff, Shape, Tool, TUNNEL_BED, WHOLE_STROKE};
use jc3_sculpt3d::capi::raycast;
use jc3_sculpt3d::ground::{Grid, Ground};
use jc3_sculpt3d::io;
use jc3_sculpt3d::volume::Volume;

/// A slope with a hill on it, a 1 m grid over [-64, 128)², `lift` m higher in the strip x 40 .. 60.
fn ground(lift: f32) -> Ground {
    let (n, x0) = (192usize, -64.0);
    let at = |x: f64, z: f64| 10.0 + 0.2 * x + 22.0 * (-((x - 30.0).powi(2) + (z - 30.0).powi(2)) / 900.0).exp() + if (40.0..=60.0).contains(&x) { lift as f64 } else { 0.0 };
    let data = (0..n * n).map(|i| at(x0 + (i % n) as f64, x0 + (n - 1 - i / n) as f64) as f32).collect();
    Ground::Grid(Grid { data, cols: n, rows: n, x0, z0: x0, step: 1.0, north_up: true })
}

fn new(lift: f32) -> Volume {
    Volume::new(0.5, ground(lift)).unwrap()
}

/// A road's bed along x at height `y` (at x = 0) and z, climbing 6 %, as `r6_track.py` `bed_strokes` writes it.
fn bed(y: f64, z: f64) -> String {
    let b = Brush { tool: Tool::Tunnel, shape: Shape::Capsule, radius: 7.0, strength: 1.0, hardness: 0.6, param: 0.4, flags: TUNNEL_BED, ..Default::default() };
    let dabs: Vec<Dab> = (0..12).map(|i| Dab { p: [-10.0 + 8.0 * i as f64, y + 0.4 * 7.0 + 0.06 * (8.0 * i as f64 - 10.0), z + 0.4 * i as f64], n: [0.0, 1.0, 0.0], d: [0.0; 3] }).collect();
    io::stroke_json(0.5, &b, &dabs) + "\n"
}

fn whole(tool: Tool, radius: f64, strength: f64) -> Brush {
    Brush { tool, shape: Shape::Capsule, falloff: Falloff::Smooth, radius, strength, hardness: 0.4, param: 0.0, seed: 7, plane: [0.0; 4], flags: WHOLE_STROKE }
}

/// Strokes across and along the roads: whole ones and dab by dab, what digs the floor away, what buries the road, what reads the field beside it.
fn strokes() -> Vec<(Brush, Vec<Dab>)> {
    use Tool::*;
    let line = |a: [f64; 3], b: [f64; 3], n: usize, d: [f64; 3]| -> Vec<Dab> {
        (0..n).map(|i| Dab { p: std::array::from_fn(|c| a[c] + (b[c] - a[c]) * i as f64 / (n - 1) as f64), n: [0.0, 1.0, 0.0], d: if i == 0 { [0.0; 3] } else { d } }).collect()
    };
    let (a, b) = ([20.0, 22.0, 12.0], [34.0, 22.0, 46.0]);
    let mut out = vec![
        (whole(Tunnel, 9.0, 1.0), line([-6.0, 16.0, 28.0], [70.0, 21.0, 34.0], 9, [0.0; 3])),
        (whole(Dig, 5.0, 0.6), line([10.0, 13.0, 30.0], [40.0, 15.0, 32.0], 7, [0.0; 3])),
        (whole(Extrude, 6.0, 1.0), line(a, b, 5, [0.0; 3])),
        (whole(Smooth, 9.0, 0.8), line([24.0, 16.0, 26.0], [30.0, 17.0, 38.0], 5, [0.0; 3])),
        (whole(Fill, 5.0, 1.0), line([44.0, 17.0, 26.0], [44.0, 17.0, 40.0], 4, [0.0; 3])),
        (whole(Grab, 8.0, 1.0), line([20.0, 16.0, 30.0], [20.0, 22.0, 33.0], 5, [0.0, 1.5, 0.75])),
        (whole(Noise, 8.0, 1.0), line([5.0, 13.0, 30.0], [18.0, 14.0, 31.0], 4, [0.0; 3])),
    ];
    for t in [Add, Dig, Smooth, Pinch, Carve, Inflate] {
        out.push((Brush { flags: 0, strength: 0.5, radius: 6.0, ..whole(t, 6.0, 0.5) }, line([30.0, 15.0, 25.0], [38.0, 16.0, 38.0], 4, [0.0; 3])));
    }
    out
}

/// What the build makes of the strokes' log and the beds'.
fn built(lift: f32, log: &[String], beds: &str) -> Volume {
    let mut v = new(lift);
    io::replay(&mut v, &log.concat()).unwrap();
    io::replay(&mut v, beds).unwrap();
    v
}

fn same(what: &str, v: &Volume, b: &Volume) {
    assert_eq!(v.bricks.len(), b.bricks.len(), "{what}: other bricks stored");
    let n = b.bricks.iter().filter(|(k, x)| v.bricks.get(*k) != Some(x)).count();
    assert_eq!(n, 0, "{what}: {n} of {} bricks differ from the build's", b.bricks.len());
    assert!(v.columns == b.columns, "{what}: another column index");
}

#[test]
fn every_stroke_ends_up_under_the_beds() {
    let beds = bed(15.0, 28.0) + &bed(21.0, 8.0);
    let mut v = new(0.0);
    v.set_beds(&beds).unwrap();
    same("beds on bare ground", &v, &built(0.0, &[], &beds));
    let mut log = Vec::new();
    let all = strokes();
    for (i, (b, dabs)) in all.iter().enumerate() {
        let what = format!("stroke {i}, {}", b.tool.name());
        v.begin_stroke(*b);
        for (n, lot) in dabs.chunks(2).enumerate() {
            v.dabs(lot).unwrap();
            if n == 1 {
                // (half drawn: a stroke's rock shows under the beds at every step, not at its end)
                let part = io::stroke_json(0.5, b, &v.stroke.as_ref().unwrap().dabs) + "\n";
                same(&format!("{what}, half way"), &v, &built(0.0, &[log.concat(), part], &beds));
            }
        }
        let (b, dabs) = v.end_stroke().unwrap();
        log.push(io::stroke_json(0.5, &b, &dabs) + "\n");
        same(&what, &v, &built(0.0, &log, &beds));
    }
    let snap = io::snapshot(&v, (0, 0));
    assert!(snap == io::snapshot(&built(0.0, &log, ""), (0, 0)), "a snapshot holds the log's bricks, not the beds'");
    // the history knows no beds
    let n = v.undo.len();
    for i in (n - 5..n).rev() {
        assert!(v.undo());
        same(&format!("undo to {i}"), &v, &built(0.0, &log[..i], &beds));
    }
    for i in n - 5..n {
        assert!(v.redo());
        same(&format!("redo of {i}"), &v, &built(0.0, &log[..=i], &beds));
    }
    // other beds: a road moved, went, came back
    for b in [bed(16.0, 30.0), String::new(), beds.clone()] {
        v.take_dirty();
        v.set_beds(&b).unwrap();
        same("other beds", &v, &built(0.0, &log, &b));
        assert!(!v.take_dirty().is_empty(), "it says where");
    }
    v.set_beds(&beds).unwrap();
    assert!(v.take_dirty().is_empty(), "the same beds change nothing");
    assert_eq!(v.undo.len(), n);
    v.clear();
    assert!(v.bricks.is_empty() && v.columns.is_empty());
}

/// The live edits of the ground go under the beds too, without a replay where no stroke stands.
#[test]
fn beds_follow_the_ground() {
    let beds = bed(15.0, 28.0) + &bed(24.0, 60.0);
    let mut v = new(0.0);
    v.set_beds(&beds).unwrap();
    let Ground::Grid(g) = ground(2.5) else { unreachable!() };
    let rows: Vec<f32> = g.data.chunks(g.cols).rev().flatten().copied().collect(); // (row 0 = the smallest z)
    let (box_, stale) = v.set_ground_region(&rows, g.cols, g.rows, g.x0, g.z0, 1.0, 0).unwrap();
    assert!(box_.is_some() && !stale, "only beds stand there");
    same("a raised strip", &v, &built(2.5, &[], &beds));
}

/// The hand meets the road, not what lies under it, and a stroke the bed hides is told apart from one that did nothing.
#[test]
fn the_brush_works_on_the_road() {
    let mut v = new(0.0);
    let log = strokes();
    v.begin_stroke(log[0].0);
    v.dabs(&log[0].1).unwrap();
    v.end_stroke();
    let down = |v: &Volume| raycast(v, [30.0, 19.0, 30.4], [0.0, -1.0, 0.0], 30.0).unwrap().0[1];
    assert_eq!(v.outcome(0.1), 1);
    let bare = down(&v);
    v.set_beds(&bed(15.0, 28.0)).unwrap();
    let road = down(&v);
    assert!((road - (15.0 + 0.06 * 30.0)).abs() < 0.1, "the road's floor: {road}");
    assert!((road - bare).abs() > 0.5, "the bore's own floor lies elsewhere: {bare}");
    // digging into the road: nothing shows, and the ray still meets it while the stroke is drawn
    v.begin_stroke(whole(Tool::Dig, 2.5, 0.5));
    v.dabs(&[Dab { p: [30.0, road, 30.4], n: [0.0, 1.0, 0.0], d: [0.0; 3] }, Dab { p: [31.0, road, 30.4], n: [0.0, 1.0, 0.0], d: [0.0; 3] }]).unwrap();
    assert!((down(&v) - road).abs() < 1e-9);
    v.end_stroke();
    assert_eq!((v.outcome(0.1), v.undo.len()), (2, 1), "the strokes' own floor lies metres lower: the hand never reached it");
    // rock in the bore under the road is a stroke, and it shows once the road is gone
    v.begin_stroke(whole(Tool::Fill, 1.5, 1.0));
    v.dabs(&[Dab { p: [30.0, road - 3.0, 30.4], n: [0.0, 1.0, 0.0], d: [0.0; 3] }]).unwrap();
    v.end_stroke();
    assert_eq!((v.outcome(0.1), v.undo.len()), (2, 2));
    assert!((down(&v) - road).abs() < 1e-9);
    v.set_beds("").unwrap();
    assert_eq!(v.outcome(0.1), 1);
    assert!(down(&v) > bare + 1.0);
}

/// A line of a log is one undo step, also where it changes nothing: whoever keeps the log counts its lines.
#[test]
fn every_line_is_an_undo_step() {
    let mut v = new(0.0);
    let far = io::stroke_json(0.5, &whole(Tool::Dig, 3.0, 0.5), &[Dab { p: [30.0, 90.0, 30.0], n: [0.0, 1.0, 0.0], d: [0.0; 3] }]);
    let (b, d) = &strokes()[0];
    io::replay(&mut v, &(io::stroke_json(0.5, b, d) + "\n" + &far + "\n")).unwrap();
    let n = v.bricks.len();
    assert!(n > 0 && v.undo.len() == 2);
    assert!(v.undo() && v.bricks.len() == n, "the stroke in the air");
    assert!(v.undo() && v.bricks.is_empty());
}

#[test]
fn what_is_no_bed_is_refused() {
    let mut v = new(0.0);
    v.set_beds(&bed(15.0, 28.0)).unwrap();
    let n = v.bricks.len();
    let (b, d) = &strokes()[1];
    for bad in [io::stroke_json(0.5, b, d), io::stroke_json(1.0, b, d), bed(15.0, 28.0).replace("\"vs\":0.5", "\"vs\":1.0")] {
        assert!(v.set_beds(&bad).is_err());
        assert_eq!(v.bricks.len(), n, "the last beds stay");
    }
}
