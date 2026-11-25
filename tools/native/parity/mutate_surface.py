"""Mutation checks of the surface kernel's tests (RS-3): apply one textual change to a source file of crates/surface, run `cargo test -p jc3-surface`, restore the file.
Prints one line per mutation: the tests that fail, or "the mutation survived". The survivors of the last run, and why they cannot be seen in the output bytes, are in
build/reports/opt-RS-3.md section 6.

    python -E -P tools/native/parity/mutate_surface.py [N ...]      # all mutations, or the numbered ones (~1 min each: a rebuild and the corpus)

Needs the dumps (dump_surface.py). Never run it while another cargo test of this crate runs: it edits the sources for the length of a run."""
import os
import shutil
import subprocess
import sys

WS = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", ".."))
CRATE = os.path.join(WS, "tools", "native", "crates", "surface")
NATIVE = os.path.join(WS, "tools", "native")
ENV = dict(os.environ, CARGO_TARGET_DIR=os.path.join(WS, "build", "native", "target-rs-surface"), CARGO_BUILD_JOBS="4")

MUTATIONS = [
    ("batched Newton: never stop early (16 iterations for every tile)", "src/heightsurface.rs", "if !nan && mx < 1e-5 {\n            break;\n        }", "if false && !nan && mx < 1e-5 {\n            break;\n        }"),
    ("Newton step e = 0.25 -> 0.2500001", "src/heightsurface.rs", "let e = 0.25;\n    for _ in 0..16", "let e = 0.2500001;\n    for _ in 0..16"),
    ("Newton fp floor 0.05 -> 0.0500001", "src/heightsurface.rs", "{ fp } else { 0.05 };", "{ fp } else { 0.0500001 };"),
    ("draw rounds half away from zero", "src/mesh.rs", "let draw = ((d0[idx] / drange + 1.0) * 65535.0 / 2.0).round_ties_even();", "let draw = ((d0[idx] / drange + 1.0) * 65535.0 / 2.0).round();"),
    ("normal length through mul_add", "src/heightsurface.rs", "let l = (n[0] * n[0] + n[1] * n[1] + n[2] * n[2]).sqrt();\n    [n[0] / l, n[1] / l, n[2] / l]", "let l = n[2].mul_add(n[2], n[0] * n[0] + n[1] * n[1]).sqrt();\n    [n[0] / l, n[1] / l, n[2] / l]"),
    ("quad metric through mul_add (a flip reorders quads)", "src/geom.rs", "a[0] * b[0] + a[1] * b[1] + a[2] * b[2]\n}\n\n/// `terrain_gen.norm3`", "a[2].mul_add(b[2], a[0] * b[0] + a[1] * b[1])\n}\n\n/// `terrain_gen.norm3`"),
    ("fan map tolerance -1e-9 -> -1e-8", "src/fans.rs", "if inside > -1e-9 && out[t * pl + s] < 0", "if inside > -1e-8 && out[t * pl + s] < 0"),
    ("fan weights: w2 = 1 - (w0 + w1)", "src/fans.rs", "let w2 = 1.0 - w0 - w1;", "let w2 = 1.0 - (w0 + w1);"),
    ("triangle map of a two-triangle quad: upper = gl", "src/mesh.rs", "} else {\n                        (gl + 1) as u8\n                    };", "} else {\n                        gl as u8\n                    };"),
    ("sphere centre rounds half up", "src/mesh.rs", "c[k] = ((lo[k] + hi[k]) / 2.0 / unit as f64).round_ties_even() as i64;", "c[k] = ((lo[k] + hi[k]) / 2.0 / unit as f64).round() as i64;"),
    ("W slab margin 2.0 -> 2.5", "src/mesh.rs", "(dmin - 2.0, dmax + 2.0, bmin, bmax)", "(dmin - 2.5, dmax + 2.0, bmin, bmax)"),
    ("group order by rank -> by index", "src/mesh.rs", "gorder.sort_by_key(|&g| groups[g].iter().map(|&k| rank[k]).min().unwrap());", "gorder.sort_by_key(|&g| g);"),
    ("grid: edge profile epsilon 1e-9 -> 1e-8", "src/grid.rs", "(f + 1e-9).floor()", "(f + 1e-8).floor()"),
    ("grid: normal step eps * 0.5 -> * 0.51", "src/grid.rs", "/ sg as f64 * 0.5; // half a texel", "/ sg as f64 * 0.51; // half a texel"),
    ("slope: smoothstep edges swapped", "src/slope.rs", "smoothstep(tan_from, tan_to,", "smoothstep(tan_to, tan_from,"),
    ("grid: edge profile without the 1e-9", "src/grid.rs", "(f + 1e-9).floor()", "f.floor()"),
    ("fan map: texels exactly on an edge are outside", "src/fans.rs", "if inside > -1e-9 && out[t * pl + s] < 0", "if inside > 0.0 && out[t * pl + s] < 0"),
    ("W slab of a fan: whole tile instead of the mask", "src/mesh.rs", "let any = tile_pts().any(|i| mask[i]);", "let any = false;"),
    ("bucket level never rises", "src/mesh.rs", "if keyed.len() <= LIMIT_BUCKETS || level >= max_cells {", "if true {"),
    ("grid: edge profile blends as y0 + g * (y1 - y0)", "src/grid.rs", "y0 * (1.0 - g) + at(u1) * g", "y0 + g * (at(u1) - y0)"),
    ("grid: vertex ids from the lattice order, not the sorted used set", "src/grid.rs", "let vid: HashMap<(usize, usize), u32> = used.iter().enumerate().map(|(k, &p)| (p, k as u32)).collect();", "let vid: HashMap<(usize, usize), u32> = used.iter().enumerate().map(|(k, &p)| (p, (k + 1) as u32)).collect();"),
    ("grid: edge profile positions the second sample a texel late (visible)", "src/grid.rs", "let u1 = lxc[c] + (t0 + 1.0) / seg * w;", "let u1 = lxc[c] + (t0 + 1.01) / seg * w;"),
    ("grid: fine quad takes the coarse edge only on the left (visible)", "src/grid.rs", "if (qi + 1) % 2 == 0 && !cell_split((ci + 1) / 2, cj / 2) {", "if false && (qi + 1) % 2 == 0 && !cell_split((ci + 1) / 2, cj / 2) {"),
    ("tile digest ignores nothing: Ys of the sink is plane without d (visible)", "src/grid.rs", "ysurf.push(plane[idx] + d); // surface as the engine reconstructs it", "ysurf.push(plane[idx] + d * 0.999999);"),
    ("fan_polygons: the last edge not reversed", "src/fans.rs", "poly.extend(e4.iter().rev().map(|&(i, j)| tv(i, j, 0)));", "poly.extend(e4.iter().map(|&(i, j)| tv(i, j, 0)));"),
    ("RS-5 layout: the atlas place read with s and t swapped", "src/mesh.rs", "place: l.place.iter().map(|p| (p[0] as usize, p[1] as usize)).collect(),", "place: l.place.iter().map(|p| (p[1] as usize, p[0] as usize)).collect(),"),
    ("loop takes the first fan centre for every fan quad", "src/mesh.rs", "let centre = &plan.ext[plan.fan_info[k].as_ref().expect(\"a fan quad has its record\").ext as usize];", "let centre = &plan.ext[0];"),
]


def run():
    r = subprocess.run(["cargo", "test", "-p", "jc3-surface", "--no-fail-fast", "--", "--test-threads", "2"], cwd=NATIVE, env=ENV, capture_output=True, text=True)
    out = r.stdout + r.stderr
    failed = [l.split()[1] for l in out.splitlines() if l.startswith("test ") and l.endswith("FAILED")]
    compile_err = "error[" in out or "error: could not compile" in out
    return r.returncode, failed, compile_err, out


def main(only):
    for i, (name, rel, old, new) in enumerate(MUTATIONS):
        if only and str(i) not in only:
            continue
        path = os.path.join(CRATE, rel)
        backup = path + ".mut_backup"
        src = open(path, encoding="utf-8", newline="").read()
        if src.count(old) != 1:
            print(f"[{i}] {name}: pattern found {src.count(old)} times, skipped")
            continue
        shutil.copyfile(path, backup)
        try:
            open(path, "w", encoding="utf-8", newline="").write(src.replace(old, new))
            code, failed, cerr, out = run()
            print(f"[{i}] {name}: " + ("COMPILE ERROR" if cerr else ("tests FAILED: " + ", ".join(failed) if code else "tests PASSED (the mutation survived!)")), flush=True)
        finally:
            shutil.move(backup, path)
            os.utime(path)                      # the restored copy has an old mtime: cargo would keep the mutated build


if __name__ == "__main__":
    main(set(sys.argv[1:]))
