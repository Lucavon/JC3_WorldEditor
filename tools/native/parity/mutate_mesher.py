"""Mutation checks of the mesher's tests (RS-4): apply one textual change to a source file of crates/mesher, run `cargo test -p jc3-mesher`, restore the file.
Prints one line per mutation: the tests that fail, or "the mutation survived". The result of the last run is in build/reports/opt-RS-4.md section 5.

    python -E -P tools/native/parity/mutate_mesher.py [N ...]      # all mutations, or the numbered ones (~30 s each: a rebuild and the corpus)

Needs the dumps (dump_mesher.py). Never run it while another cargo test of this crate runs: it edits the sources for the length of a run."""
import os
import shutil
import subprocess
import sys

WS = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", ".."))
CRATE = os.path.join(WS, "tools", "native", "crates", "mesher")
NATIVE = os.path.join(WS, "tools", "native")
ENV = dict(os.environ, CARGO_TARGET_DIR=os.path.join(WS, "build", "native", "target-rs-mesher"), CARGO_BUILD_JOBS="4")

# (what, file, old text (found exactly once), new text)
MUTATIONS = [
    # rim cuts
    ("rim: a corner takes the arms' segments that START at it only", "src/rim.rs", "if (at == a || at == a + n) && n < best_n", "if at == a && n < best_n"),
    ("rim: the segment limit at a corner is >= instead of >", "src/rim.rs", "let lim = move |a: usize, n: usize| (a == e && n > m0) || (a + n == nn && n > m1);", "let lim = move |a: usize, n: usize| (a == e && n >= m0) || (a + n == nn && n > m1);"),
    ("rim: only the square on one side of the line is checked", "src/rim.rs", "let sq = if axis == 0 { [(a, f - n), (a, f)] } else { [(f - n, a), (f, a)] };", "let sq = if axis == 0 { [(a, f), (a, f)] } else { [(f, a), (f, a)] };"),
    ("rim: a segment halves into (a, n / 2) twice (the second half lost)", "src/rim.rs", "todo.push((a + n / 2, n / 2));", "todo.push((a, n / 2));"),
    # lattice maths
    ("plane: the lower triangle excludes the diagonal (s < t)", "src/lattice.rs", "} else if s <= t {", "} else if s < t {"),
    ("plane: the flipped diagonal is s + t < 1", "src/lattice.rs", "if s + t <= 1.0 {", "if s + t < 1.0 {"),
    ("plane: the first term through mul_add", "src/lattice.rs", "y00 + (y10 - y00) * s + (y01 - y00) * t\n        } else {", "(y01 - y00).mul_add(t, (y10 - y00).mul_add(s, y00))\n        } else {"),
    ("yraw rounds half away from zero", "src/lattice.rs", "let v = ((y + 128.0) * 65535.0 / 4352.0).round_ties_even();", "let v = ((y + 128.0) * 65535.0 / 4352.0).round();"),
    ("yraw multiplies by the reciprocal", "src/lattice.rs", "let v = ((y + 128.0) * 65535.0 / 4352.0).round_ties_even();", "let v = ((y + 128.0) * (65535.0 / 4352.0)).round_ties_even();"),
    ("deviation ignores the flipped diagonal (diagonal 'fixed' everywhere)", "src/lattice.rs", "    if best {\n        let d1 = max_dev(h, i, j, n, c4, true);", "    if false && best {\n        let d1 = max_dev(h, i, j, n, c4, true);"),
    ("dequant without the YQ step (a plain division)", "src/lattice.rs", "r as f64 * YQ - 128.0", "r as f64 * 4352.0 / 65535.0 - 128.0"),
    # forced splits and the greedy phase
    ("forced: the sphere limit one code higher", "src/adaptive.rs", "&& (code > top_code(n)", "&& (code > top_code(n) + 1"),
    ("forced: DISP_SAFE x 1.1", "src/adaptive.rs", "|| dev > DISP_SAFE", "|| dev > DISP_SAFE * 1.1"),
    ("forced: a rim segment shorter than the quad is <= instead of <", "src/adaptive.rs", "|| (j == 0 && (r.s[i] as usize) < n)", "|| (j == 0 && (r.s[i] as usize) <= n)"),
    ("heap: equal errors pop the larger (i, j, n) first", "src/adaptive.rs", ".then(self.q.cmp(&o.q))", ".then(o.q.cmp(&self.q))"),
    ("heap: the budget test is + 2", "src/adaptive.rs", "if w.leaves.len() as i64 + 3 > w.cap {", "if w.leaves.len() as i64 + 2 > w.cap {"),
    ("heap: stops a hair above the tolerance", "src/adaptive.rs", "if -it.neg_dev <= p.tol {", "if -it.neg_dev <= p.tol + 0.01 {"),
    ("heap: a rim-locked quad ends the phase instead of being skipped", "src/adaptive.rs", "w.stats.heap_rim_locked += 1;\n            continue;", "w.stats.heap_rim_locked += 1;\n            break;"),
    ("greedy: the cap ignores MAX_QUADS (budget only)", "src/adaptive.rs", "cap: p.budget.min(MAX_QUADS as i64),", "cap: p.budget,"),
    # constrain and settle
    ("constrain: shortest edge first", "src/adaptive.rs", "ordered.sort_by(|a, b| b.0 .2.cmp(&a.0 .2).then(a.0.cmp(&b.0)));", "ordered.sort_by(|a, b| a.0 .2.cmp(&b.0 .2).then(a.0.cmp(&b.0)));"),
    ("constrain: equal lengths in the reverse key order", "src/adaptive.rs", "ordered.sort_by(|a, b| b.0 .2.cmp(&a.0 .2).then(a.0.cmp(&b.0)));", "ordered.sort_by(|a, b| b.0 .2.cmp(&a.0 .2).then(b.0.cmp(&a.0)));"),
    ("constrain: the interpolated height rounds half away from zero", "src/adaptive.rs", "yr[jj * W + ii] = (a as f64 + ((b - a) * k as i64) as f64 / n as f64).round_ties_even() as i64;", "yr[jj * W + ii] = (a as f64 + ((b - a) * k as i64) as f64 / n as f64).round() as i64;"),
    ("constrain: the interpolation as a + (b - a) * (k / n)", "src/adaptive.rs", "yr[jj * W + ii] = (a as f64 + ((b - a) * k as i64) as f64 / n as f64).round_ties_even() as i64;", "yr[jj * W + ii] = (a as f64 + (b - a) as f64 * (k as f64 / n as f64)).round_ties_even() as i64;"),
    ("constrain: the owner of a moved vertex is the last edge, not the first", "src/adaptive.rs", "std::collections::hash_map::Entry::Occupied(_) => conflicts += 1,", "std::collections::hash_map::Entry::Occupied(mut o) => {\n                            o.insert(owner);\n                            conflicts += 1\n                        }"),
    ("constrain: a rim segment does not override a leaf edge's owner", "src/adaptive.rs", "                edges.insert(key, None);", "                edges.entry(key).or_insert(None);"),
    ("settle: a third of the room becomes a half", "src/adaptive.rs", ".div_euclid(3).max(0) as usize;", ".div_euclid(2).max(0) as usize;"),
    ("settle: the owners are not sorted before the slice (encounter order)", "src/adaptive.rs", "            owners.sort(); // sorted(...)", "            // owners.sort(); // sorted(...)"),
    ("settle: rim-locked owners may be split", "src/adaptive.rs", "&& o.2 > 2 && !self.rim_locked(*o)).collect();", "&& o.2 > 2).collect();"),
    ("settle: 15 iterations", "src/consts.rs", "pub const SETTLE_ITERS: usize = 16;", "pub const SETTLE_ITERS: usize = 15;"),
    ("final_dev: the flip needs 1e-3, not 1e-6", "src/adaptive.rs", "(if d1 < d0 { d1 } else { d0 }, d1 < d0 - 1e-6)", "(if d1 < d0 { d1 } else { d0 }, d1 < d0 - 1e-3)"),
    # directions
    ("directions: chain interpolation rounds half away from zero", "src/adaptive.rs", "r[k] = (da[k] as f64 + (db[k] - da[k]) as f64 * f).round_ties_even() as i32;", "r[k] = (da[k] as f64 + (db[k] - da[k]) as f64 * f).round() as i32;"),
    ("directions: tan_from and tan_to swapped", "src/adaptive.rs", "slope_dirs(h, &x, &z, p.tan_from, p.tan_to, &mut out);", "slope_dirs(h, &x, &z, p.tan_to, p.tan_from, &mut out);"),
    ("directions rim: the vertical reset leaves lattice row 2 (row 1 is never a leaf corner)", "src/adaptive.rs", "for j in 1..W - 1 {\n                for i in 1..W - 1 {", "for j in 3..W - 1 {\n                for i in 1..W - 1 {"),
    ("over-split: rim-locked quads are tested too", "src/adaptive.rs", "if n <= 2 || w.rim_locked(q) || !dc.iter()", "if n <= 2 || !dc.iter()"),
    ("over-split: the flipped quad's corners rotated the other way", "src/adaptive.rs", "let ord = [1, 3, 0, 2];", "let ord = [1, 3, 2, 0];"),
    ("over-split: 4 rounds", "src/consts.rs", "pub const DIRECTION_ROUNDS: usize = 5;", "pub const DIRECTION_ROUNDS: usize = 4;"),
    ("over-split: the displaced tile includes the gutter", "src/adaptive.rs", "let pts = (0..tl * tl).map(|k| {\n                let idx = (k / tl) * tile.pl + k % tl;", "let pts = (0..tile.pl * tile.pl).map(|k| {\n                let idx = k;"),
    ("over-split: the sphere limit one code higher", "src/adaptive.rs", "if sphere_code(pts.iter().copied(), 9).0 > top_code(n) {", "if sphere_code(pts.iter().copied(), 9).0 > top_code(n) + 1 {"),
    # vertices, quads, groups
    ("quads: a flipped quad's corners rotated the other way", "src/adaptive.rs", "v = [v[1], v[3], v[0], v[2]];", "v = [v[1], v[3], v[2], v[0]];"),
    ("quads: a flipped quad's param not rotated", "src/adaptive.rs", "prm = [prm[1], prm[3], prm[0], prm[2]];", "let _ = prm;"),
    ("quads: the 8-step ancestor key uses j / 4", "src/adaptive.rs", "((i / 8) as i32, (j / 8) as i32, 8)", "((i / 8) as i32, (j / 4) as i32, 8)"),
    ("quads: leaves in (i, j) order instead of (j, i)", "src/adaptive.rs", "leaves.sort_by_key(|q| (q.1, q.0));", "leaves.sort_by_key(|q| (q.0, q.1));"),
    ("groups: a flipped upper neighbour may pair", "src/adaptive.rs", "&& !flipped.contains(&(i, j, n)) && !flipped.contains(&(i, j + n, n))", "&& !flipped.contains(&(i, j, n))"),
    ("groups: the pair is the quad below, not above", "src/adaptive.rs", "let up = index.get(&(i, j + n, n)).copied();", "let up = index.get(&(i, j.wrapping_sub(n), n)).copied();"),
    ("vertices: the dedupe key ignores the direction", "src/adaptive.rs", "let key = (xr as i32, yr as i32, zr as i32, d);", "let key = (xr as i32, yr as i32, zr as i32, [0, 127, 0]);"),
    # uniform_mesh
    ("uniform: the vertical quads' direction is (0, 0, 127)", "src/uniform.rs", "let mut dirs = vec![[0i8, 127, 0]; m * m];", "let mut dirs = vec![[0i8, 0, 127]; m * m];"),
    ("uniform: the 00-11 corner order is 00, 01, 10, 11", "src/uniform.rs", "let corner = [(0, 0), (1, 0), (0, 1), (1, 1)];", "let corner = [(0, 0), (0, 1), (1, 0), (1, 1)];"),
    ("uniform: the rounding of the raw positions is half away from zero", "src/uniform.rs", "((i as f64 * q - off) * div / rng).round_ties_even() as i64", "((i as f64 * q - off) * div / rng).round() as i64"),
    ("uniform: param takes the lattice position without the origin", "src/uniform.rs", "param[k] = [gx[p], gz[p]];", "param[k] = [lx[i + a], lx[j + b]];"),
]


def run(limit=600):
    """cargo test of the crate (library and test binaries; the examples are not built). A mutant can make a loop run forever (a rim segment of length 0 never advances): after
    `limit` seconds the whole process tree is killed and the mutation counts as caught (the run does not finish)."""
    p = subprocess.Popen(["cargo", "test", "-p", "jc3-mesher", "--lib", "--tests", "--no-fail-fast", "--", "--test-threads", "3"], cwd=NATIVE, env=ENV, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        out, _ = p.communicate(timeout=limit)
    except subprocess.TimeoutExpired:
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(p.pid)], capture_output=True)
        out, _ = p.communicate()
        return 1, ["TIMEOUT (the tests do not finish in %d s)" % limit], False, out
    failed = [l.split()[1] for l in out.splitlines() if l.startswith("test ") and l.endswith("FAILED")]
    compile_err = "error[" in out or "error: could not compile" in out
    return p.returncode, failed, compile_err, out


def main(only):
    for i, (name, rel, old, new) in enumerate(MUTATIONS):
        if only and str(i) not in only:
            continue
        path = os.path.join(CRATE, rel)
        backup = path + ".mut_backup"
        src = open(path, encoding="utf-8", newline="").read()
        nl = "\r\n" if "\r\n" in src else "\n"          # the working copy may have CRLF line endings; the patterns are written with \n
        old, new = old.replace("\n", nl), new.replace("\n", nl)
        if src.count(old) != 1:
            print(f"[{i}] {name}: pattern found {src.count(old)} times, skipped", flush=True)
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
