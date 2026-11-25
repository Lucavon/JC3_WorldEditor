//! Grab (2026-11-21, user report "grab works for 2-3 pulls, then stops"): the kernel's grab keeps pulling stroke after stroke, and a long
//! pull keeps going as long as each dab's centre is the grabbed surface point (the game DLL's s3d::GrabSurface sends it so, kernel strength
//! 1). With the centre at the cursor and strength 0.5 (the DLL before), a pull topped out at about 0.6 radius.

use jc3_sculpt3d::brush::{Brush, Dab, Falloff, Shape, Tool};
use jc3_sculpt3d::ground::{Grid, Ground};
use jc3_sculpt3d::volume::Volume;

fn flat() -> Ground {
    let (n, x0) = (256usize, -64.0);
    Ground::Grid(Grid { data: vec![10f32; n * n], cols: n, rows: n, x0, z0: x0, step: 1.0, north_up: true })
}

/// The surface height above (x, z): the first sign change of the field scanning down from y_top.
fn top(v: &Volume, x: f64, z: f64) -> f64 {
    let mut y = 200.0;
    while y > -50.0 {
        if v.field([x, y, z]) < 0.0 {
            return y;
        }
        y -= 0.05;
    }
    f64::NAN
}

/// One long pull (60 m of cursor, 2 m per dab), strength 0.5: as the DLL sends it today (centre = the cursor, strength in the kernel)
/// and with the centre following the surface (the cursor's move scaled by the strength, kernel strength 1).
#[test]
fn long_pull() {
    let (x, z, s) = (32.0, 32.0, 0.5);
    for follow in [false, true] {
        let mut v = Volume::new(0.5, flat()).unwrap();
        let t0 = top(&v, x, z);
        let b = Brush { tool: Tool::Grab, shape: Shape::Capsule, radius: 15.74, strength: if follow { 1.0 } else { s }, falloff: Falloff::Smooth, ..Default::default() };
        v.begin_stroke(b);
        let anchor = [x, t0, z];
        let mut last = anchor;
        let mut row = vec![];
        for i in 1..=30 {
            let q = [x, t0 + 2.0 * i as f64, z];
            if follow {
                let a = [anchor[0], anchor[1] + s * (last[1] - anchor[1]), anchor[2]];
                let bb = [anchor[0], anchor[1] + s * (q[1] - anchor[1]), anchor[2]];
                v.dab(Dab { p: bb, n: [0.0, 1.0, 0.0], d: [0.0, bb[1] - a[1], 0.0] }).unwrap();
            } else {
                v.dab(Dab { p: last, n: [0.0, 1.0, 0.0], d: [0.0, q[1] - last[1], 0.0] }).unwrap();
            }
            last = q;
            if i % 5 == 0 {
                row.push(format!("cursor +{:.0} m: top +{:.1}", q[1] - t0, top(&v, x, z) - t0));
            }
        }
        v.end_stroke();
        println!("{}: {}", if follow { "follow" } else { "cursor" }, row.join(", "));
        let rise = top(&v, x, z) - t0;
        if follow {
            assert!(rise > 25.0, "centre on the surface: 60 m of cursor at strength 0.5 lifts the top ~30 m, got {rise:.1}");
        } else {
            assert!(rise < 12.0, "centre at the cursor: the pull stalls near 0.6 radius (why the DLL sends surface moves), got {rise:.1}");
        }
    }
}

#[test]
fn grab_keeps_pulling() {
    let mut v = Volume::new(0.5, flat()).unwrap();
    let (x, z) = (32.0, 32.0);
    let mut heights = vec![top(&v, x, z)];
    for stroke in 0..6 {
        let t0 = top(&v, x, z);
        let b = Brush { tool: Tool::Grab, shape: Shape::Capsule, radius: 15.74, strength: 0.5, falloff: Falloff::Smooth, ..Default::default() };
        v.begin_stroke(b);
        let mut last = [x, t0, z];
        for _ in 0..10 {
            let q = [last[0], last[1] + 2.0, last[2]];
            v.dab(Dab { p: last, n: [0.0, 1.0, 0.0], d: [q[0] - last[0], q[1] - last[1], q[2] - last[2]] }).unwrap();
            last = q;
        }
        v.end_stroke();
        let t1 = top(&v, x, z);
        println!("stroke {stroke}: top {t0:.2} -> {t1:.2} (+{:.2})", t1 - t0);
        assert!(t1 - t0 > 5.0, "stroke {stroke} still pulls: +{:.2}", t1 - t0);
        heights.push(t1);
    }
    println!("heights {heights:?}");
}
