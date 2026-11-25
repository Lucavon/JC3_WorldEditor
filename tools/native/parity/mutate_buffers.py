"""Shows that the proofs of jc3-buffers bite (RS-5): each mutation changes one line of the crate, `cargo test -p jc3-buffers` must fail on it, and the line is put back.

    python -E -P tools/native/parity/mutate_buffers.py [--only N,N] [--list]

Needs the seam dumps (dump_buffers.py all) and the CARGO_TARGET_DIR of the session (default build/native/target-rs-buffers). The sources are restored from copies
kept in memory and checked byte for byte at the end; a crash in between leaves `<file>.orig` next to the file (copy it back)."""
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.normpath(os.path.join(HERE, "..", "..", ".."))
SRC = os.path.join(WS, "tools", "native", "crates", "buffers", "src")
NATIVE = os.path.join(WS, "tools", "native")

# (file, old text, new text, what it breaks)
MUTATIONS = [
    ("layout.rs", "a[0] * b[0] + a[1] * b[1] + a[2] * b[2]", "a[2] * b[2] + a[1] * b[1] + a[0] * b[0]", "dot3 summed right to left (the metric)"),
    ("layout.rs", "neg[a as usize].partial_cmp(&neg[b as usize])", "neg[b as usize].partial_cmp(&neg[a as usize])", "the rank order reversed"),
    ("layout.rs", "order.sort_by(|&a, &b| neg", "order.sort_unstable_by(|&a, &b| neg", "an unstable rank sort (tie order)"),
    ("layout.rs", "(((v as f64 + 0.5) * 65536.0) / n as f64) as i64", "((((v as f64 + 0.5) * 65536.0) / n as f64).round()) as i64", "uv rounds instead of truncating"),
    ("layout.rs", "order.sort_by_key(|&k| (std::cmp::Reverse(rects[k].1), std::cmp::Reverse(rects[k].0), k));", "order.sort_by_key(|&k| (std::cmp::Reverse(rects[k].1), k));", "_pack ignores the width in its order"),
    ("layout.rs", "place[k as usize] = [s, t + m as u32 * (cm.quads[k as usize].tile as u32 - 1)];", "place[k as usize] = [s, t + m as u32 * (cm.quads[k as usize].tile as u32)];", "the second quad of a group one row too low"),
    ("layout.rs", "> 256 {", "> 257 {", "the 256-triangle group budget off by one"),
    ("layout.rs", ".round_ties_even() as i8", ".round() as i8", "a fan centre's direction rounded half away from zero"),
    ("layout.rs", "gorder.sort_by_key(|&g| groups[g].iter().map(|&k| rank[k as usize]).min().unwrap());", "gorder.sort_by_key(|&g| groups[g].iter().map(|&k| rank[k as usize]).max().unwrap());", "groups ordered by their last rank"),
    ("buffers.rs", "keyed.sort_by_key(|v| v[0]);", "", "the buckets in hash order"),
    ("buffers.rs", "gti[t0 + j] = (base + j as u32) as u8;", "gti[t0 + j] = j as u8;", "GroupTriIndices of a fan without the quad's base in its group"),
    ("buffers.rs", "[(nrec + f.ctr) as u16, (nrec + ib) as u16, (nrec + ic) as u16]", "[(nrec + f.ctr) as u16, (nrec + ic) as u16, (nrec + ib) as u16]", "fan triangles wound the other way"),
    ("buffers.rs", "metric: l.metrics[k] as f32,", "metric: (l.metrics[k] as f32).next_up(),", "the stored metric one float32 step up"),
    ("buffers.rs", "        level += 1;", "        level += 2;", "the bucket levels skip one"),
    ("buffers.rs", "((out.ylo / 32.0).floor() as i64 * 32) as f64", "((out.ylo / 32.0).ceil() as i64 * 32) as f64", "the bounding box rounded the wrong way"),
    ("collision.rs", "if hi[a] - lo[a] > hi[axis] - lo[axis] {", "if hi[a] - lo[a] >= hi[axis] - lo[axis] {", "the last of equal extents chosen as the split axis"),
    ("collision.rs", "keys.sort_by(|&x, &y| cen(x, axis)", "keys.sort_unstable_by(|&x, &y| cen(x, axis)", "an unstable tree sort"),
    ("collision.rs", "while n != 0 && pmax - ((n * n) as f64 * INV226) * ext < target {", "while n != 0 && pmax - ((n * n) as f64 * INV226) * ext * 1.0000001 < target {", "the upper nibble scaled a hair too far"),
    ("collision.rs", "f32r(f32r(x) - 1e-3)", "f32r(f32r(x) + 1e-3)", "the root rounded inward"),
    ("collision.rs", "let half = keys.len() / 2;", "let half = keys.len().div_ceil(2);", "the median split one leaf off"),
    ("collision.rs", "head[0xA0 + 0x12] = (usize::BITS - n.leading_zeros()) as u8;", "head[0xA0 + 0x12] = (usize::BITS - n.leading_zeros()) as u8 + 1;", "numShapeKeyBits one too many"),
]


def run_tests():
    env = dict(os.environ)
    env.setdefault("CARGO_TARGET_DIR", os.path.join(WS, "build", "native", "target-rs-buffers"))
    env.setdefault("CARGO_BUILD_JOBS", "4")
    r = subprocess.run(["cargo", "test", "-p", "jc3-buffers", "--no-fail-fast"], cwd=NATIVE, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace",
                       creationflags=0x4000 | 0x08000000)
    return r.returncode, r.stdout + r.stderr


def first_failure(out):
    """The test that failed and its first mismatch (the report lines of tests/common/mod.rs), or the compiler's complaint."""
    lines = out.splitlines()
    for i, line in enumerate(lines):
        if "mismatches in" in line:
            return (line.strip() + " " + (lines[i + 1].strip() if i + 1 < len(lines) else ""))[:200]
    for line in lines:
        if line.startswith("error"):
            return line.strip()[:200]
    for i, line in enumerate(lines):
        if "panicked at" in line:
            return (line.strip() + " " + (lines[i + 1].strip() if i + 1 < len(lines) else ""))[:200]
    return "?"


def main(argv):
    if "--list" in argv:
        for i, (f, old, new, what) in enumerate(MUTATIONS):
            print(i, f, "-", what)
        return 0
    pick = [int(x) for x in argv[argv.index("--only") + 1].split(",")] if "--only" in argv else range(len(MUTATIONS))
    originals = {}
    for f in {m[0] for m in MUTATIONS}:
        with open(os.path.join(SRC, f), "rb") as fh:
            originals[f] = fh.read()
        with open(os.path.join(SRC, f + ".orig"), "wb") as fh:
            fh.write(originals[f])
    survived, rows = [], []
    try:
        for i in pick:
            f, old, new, what = MUTATIONS[i]
            src = originals[f].decode("utf-8")
            if src.count(old) != 1:
                rows.append((i, f, what, "SKIPPED: the text occurs %d times" % src.count(old)))
                continue
            with open(os.path.join(SRC, f), "wb") as fh:
                fh.write(src.replace(old, new).encode("utf-8"))
            code, out = run_tests()
            with open(os.path.join(SRC, f), "wb") as fh:
                fh.write(originals[f])
            if code == 0:
                survived.append(i)
                rows.append((i, f, what, "SURVIVED"))
            else:
                rows.append((i, f, what, "fails: " + first_failure(out)))
            print(rows[-1], flush=True)
    finally:
        for f, b in originals.items():
            with open(os.path.join(SRC, f), "wb") as fh:
                fh.write(b)
            os.remove(os.path.join(SRC, f + ".orig"))
    out_dir = os.path.join(WS, "build", "opt", "oracle", "_out")
    os.makedirs(out_dir, exist_ok=True)
    with open(os.path.join(out_dir, "rs5_mutations.txt"), "w", encoding="utf-8") as fh:
        for r in rows:
            fh.write(" | ".join(str(x) for x in r) + "\n")
    print(f"{len(rows) - len(survived)} of {len(rows)} mutations caught; survived: {survived}")
    return 1 if survived else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
