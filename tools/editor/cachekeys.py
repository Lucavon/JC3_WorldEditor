"""Cache keys, check results and the commands that move them (OP-3, docs/sync-speed.md "Cache keys").

The per-patch cache (work/terrain/cache) names an entry `patch_09_12_44.<inputs>.<digest>.streampatch`: `<inputs>` hashes the options and the data
within reach of the patch (terrain_gen.patch_inputs), `<digest>` the generator's code (terrain_gen.tool_digest: the normalised AST of every module
it can import, no comments). Next to an entry, `<entry>.ok` holds the digest of the checker's code that passed it. Both halves are meant to be
trusted without regenerating or re-checking, so the commands that bend them need a proof:

  python tools/editor/cachekeys.py corpus [--jobs 4] [--force]
        run the corpus (tools/bench/oracle.py: the tree against golden2 on every set, then the checker on every set and the checker fault tests)
        and write a stamp for the tree's current generator and checker digests into build/cache_keys/corpus_stamps.json (every run, local) and,
        if every byte and verdict is as the reference's, into tools/editor/corpus_stamps.json too (passing runs only, tracked by git: a pull brings
        the stamps of the code it brings). About 10 minutes; when the generator's digest already has a passing stamp (only the checker changed) the
        generator's bytes are not run again (--force does).
  python tools/editor/cachekeys.py status CACHE_DIR
        which generator digests the entries of a cache carry, how many, and which of them have a passing stamp.
  python tools/editor/cachekeys.py steps PROJECT --out BUILD_DIR [--patches]
        which steps a build would run, read from the stamps alone: no step runs, nothing is assembled. Seconds, even on a 65 km world.
        --patches: also key every patch of the last terrain run as the current tree keys it and say how many the cache holds (what a terrain
        step would take from it; nothing is generated or written). One process: Europe's 21,760 keys took 555 s at idle priority beside a game.
  python tools/editor/cachekeys.py rebless CACHE_DIR --from DIGEST [--dry-run]
        re-key the entries made under generator digest DIGEST to the current one by renaming them (and their .ok markers, when the checker is
        proved the same): no patch is regenerated. Refused unless BOTH digests have a passing corpus stamp against the same goldens, i.e. both
        generators reproduce the reference's bytes on every corpus patch. A refactor that is proved byte-equal keeps a 21,760-patch cache.
        DIGEST may be a prefix when it names one digest of the cache's entries.
  python tools/editor/cachekeys.py rebless-all [--from DIGEST] [--skip DIR ...] [--dry-run]
        `rebless` on every terrain cache under build/ and projects/, from every older digest with a passing stamp (or only DIGEST) to the current
        one; check markers are carried when the current checker has a passing stamp. A cache under a --skip folder (a build or its cache) is
        reported, not touched. The command after a pull that changed the generator's code but not its bytes.
  python tools/editor/cachekeys.py carry-checks CACHE_DIR [--dry-run]
        after a refactor of the checker (its AST changed, so every `.ok` marker is stale): rewrite the markers of a checker that has a passing corpus
        stamp to the current checker's digest, without checking. Refused unless the current checker has a passing stamp (corpus checker runs + fault tests).
  python tools/editor/cachekeys.py restamp PROJECT --out BUILD_DIR --steps a,b
        rewrite the stamp.json of the named steps to the current tools without running them. Refused unless the current generator has a passing
        corpus stamp. The corpus covers the terrain patches only: for another step the stamp is rewritten on your say-so (a warning says so).
  python tools/editor/cachekeys.py migrate PROJECT --out BUILD_DIR [--verify N] [--dry-run]
        a cache made before OP-3 (entries `name.<40 hex>.streampatch`, keys that cannot be recomputed) becomes this scheme's: the entries of the last
        run (work/terrain/gen_*.json) are renamed to the key the current tree gives them. Needs a passing corpus stamp for the current digest, and
        regenerates N patches (default 5, spread over the LODs) and compares their bytes with the entries first: one difference and nothing moves.
"""
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.normpath(os.path.join(HERE, "..", ".."))
RE = os.path.join(WS, "tools", "re")
for p in (RE, HERE):
    if p not in sys.path:
        sys.path.insert(0, p)
import srckey  # noqa: E402

ENTRY = re.compile(r"^(patch_\d\d_\d+_\d+)\.([0-9a-f]{20})\.([0-9a-f]{20})\.streampatch$")       # (a 65 km world's LOD 9 numbers reach 127)
LEGACY = re.compile(r"^(patch_\d\d_\d+_\d+)\.([0-9a-f]{40})\.streampatch$")
TAG = 20
REFERENCE_SETS = ("hm_island", "isla_nicla", "zoo-cliff", "zoo-plants", "zoo-audio", "zoo-sculpt", "europe")


# ---------------------------------------------------------------- digests

def cuts():
    """The import edges the generator's closure does not follow (terrain_gen.DIGEST_CUTS): functions of the builder and of the data tools that no
    patch is made or checked by. The terrain step's stamp and the checker's digest leave them out too."""
    import terrain_gen
    return terrain_gen.DIGEST_CUTS


SAMPLED = "+sampled"      # a check result's tier: chk + SAMPLED = passed under --sample, most patches by the light checks alone. A run with every check does not trust it
SAMPLE_FROM = 1000        # patches or navmesh tiles in one check run: from here on it is sampled (D4); below, every one gets every check, which costs seconds


def full_check():
    """JC3_CHECK=full: every check on every patch and tile (100 % on request), and sampled results do not count."""
    return os.environ.get("JC3_CHECK", "").strip().lower() == "full"


def check_sampled(count):
    """Is a check run over `count` patches or tiles sampled?"""
    return count >= SAMPLE_FROM and not full_check()


def checker_digest():
    """The checker's code as one hex string: the normalised AST of terrain_gen_check.py and everything it can import (the generator included: it
    is the checker's oracle for the ground), without the cut edges."""
    return srckey.closure_digest([os.path.join(RE, "terrain_gen_check.py")], cut=cuts())[0]


def generator_digest():
    sys.path.insert(0, RE)
    import terrain_gen
    return terrain_gen.tool_digest()


def parse_entry(path):
    """(name, inputs tag, digest tag) of a cache entry's file name, or None (a legacy entry, or not an entry)."""
    m = ENTRY.match(os.path.basename(path))
    return m.groups() if m else None


# ---------------------------------------------------------------- check results (OP-3c)

class Checked:
    """Which patch bytes the checker has passed. An entry's `.ok` marker is the fast path (it holds the checker digest that passed the entry, whose
    name already says which inputs and which generator). The store `cache/checked.json` is the second: sha1(bytes) -> the tokens that passed them,
    token = sha1(checker digest + inputs tag). A generator edit that gives the same bytes again (new key, same data, same checker) is thereby not
    checked again; other data, or another checker, is."""
    CAP = 200000

    def __init__(self, cache_dir):
        self.path = os.path.join(cache_dir, "checked.json")
        try:
            with open(self.path, encoding="utf-8") as f:
                self.by_bytes = json.load(f)["by_bytes"]
        except (OSError, ValueError, KeyError, TypeError):
            self.by_bytes = {}
        self.dirty = False

    @staticmethod
    def token(chk, entry):
        tags = parse_entry(entry)
        return hashlib.sha1((chk + ":" + tags[1]).encode()).hexdigest() if tags else None

    def marked(self, entry, chk, sampled=False):
        """Has the checker `chk` passed this entry? sampled: a result of a sampled run counts too."""
        try:
            with open(entry + ".ok") as f:
                body = f.read()
        except OSError:
            return False
        return body == chk or (sampled and body == chk + SAMPLED)

    def mark(self, entry, chk):
        with open(entry + ".ok", "w") as f:
            f.write(chk)

    def passed(self, entries, chk, workers=8, sampled=False):
        """{entry: True/False}: the entries whose bytes the checker with digest `chk` has passed on these inputs (their markers are written). sampled: as in marked."""
        def sha(e):
            h = hashlib.sha1()
            with open(e, "rb") as f:
                for b in iter(lambda: f.read(1 << 22), b""):
                    h.update(b)
            return h.hexdigest()
        todo = [e for e in entries if self.token(chk, e)]
        with ThreadPoolExecutor(workers) as ex:
            shas = dict(zip(todo, ex.map(sha, todo)))
        out = {e: False for e in entries}
        for e, s in shas.items():
            for c in (chk, chk + SAMPLED) if sampled else (chk,):
                if self.token(c, e) in self.by_bytes.get(s, ()):
                    out[e] = True
                    self.mark(e, c)
                    break
        self._shas = shas
        return out

    def add(self, entries, chk):
        """Record that the checker passed these entries (after a check run with exit 0)."""
        for e in entries:
            s = getattr(self, "_shas", {}).get(e)
            if s is None:
                with open(e, "rb") as f:
                    s = hashlib.sha1(f.read()).hexdigest()
            t = self.token(chk, e)
            if t:
                toks = self.by_bytes.setdefault(s, [])
                if t not in toks:
                    toks.append(t)
                    del toks[:-3]
                    self.dirty = True
            self.mark(e, chk)

    def save(self):
        if not self.dirty:
            return
        if len(self.by_bytes) > self.CAP:
            for k in list(self.by_bytes)[:len(self.by_bytes) - self.CAP]:
                del self.by_bytes[k]
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        tmp = "%s.%d.tmp" % (self.path, os.getpid())
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"by_bytes": self.by_bytes}, f)
        os.replace(tmp, self.path)
        self.dirty = False


# ---------------------------------------------------------------- corpus stamps

STAMPS_KEPT = 50


def stamps_path():
    """The local stamp file: every corpus run of this PC, passed or not (build/cache_keys/corpus_stamps.json; build/ is not in git)."""
    return os.path.join(srckey.keys_dir(), "corpus_stamps.json")


def tracked_stamps_path():
    """The tracked stamp file: the passing runs only, next to this module in git (tools/editor/corpus_stamps.json). A stamp is a statement about the
    code's digest, so it is committed with the code it proves and a pull brings both: another PC can then rebless its caches without running the
    corpus on the old and the new tree. It is still checked against that PC's goldens (pack 3). JC3_TRACKED_STAMPS: another file (tests)."""
    return os.environ.get("JC3_TRACKED_STAMPS") or os.path.join(HERE, "corpus_stamps.json")


def _read_records(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)["records"]
    except (OSError, ValueError, KeyError, TypeError):
        return []


def _stamp_key(r):
    return (r.get("digest"), r.get("checker"), json.dumps(r.get("goldens"), sort_keys=True))


def read_stamps():
    """The corpus stamps this checkout knows: the tracked file's and the local file's, one record per (generator, checker, goldens); local last."""
    local = _read_records(stamps_path())
    have = {_stamp_key(r) for r in local}
    return [r for r in _read_records(tracked_stamps_path()) if _stamp_key(r) not in have] + local


def write_stamp(rec):
    """Keep a corpus run's record: in the local file always, in the tracked file when it passed (replacing a record of the same generator, checker
    and goldens; the last STAMPS_KEPT of each)."""
    for path, wanted in ((stamps_path(), True), (tracked_stamps_path(), rec["passed"])):
        if not wanted:
            continue
        recs = [r for r in _read_records(path) if _stamp_key(r) != _stamp_key(rec)] + [rec]
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            json.dump({"records": recs[-STAMPS_KEPT:]}, f, indent=1)
            f.write("\n")


def golden_hashes(sets=REFERENCE_SETS):
    """{set: sha1 of its golden table}: which reference the stamp was made against."""
    sys.path.insert(0, os.path.join(WS, "tools", "bench"))
    import common
    out = {}
    for s in sets:
        d = os.path.join(common.ORACLE, s, common.GOLDEN + ".json")
        out[s] = srckey.file_sha1(d)
    return out


def passing(digest, checker=None, goldens=None):
    """The stamp record of a generator digest (full hex or a TAG-long prefix) whose corpus run passed on every set against the current goldens, or None."""
    goldens = golden_hashes() if goldens is None else goldens
    for r in reversed(read_stamps()):
        if r["digest"].startswith(digest[:TAG]) and r["goldens"] == goldens and r["passed"] and (checker is None or r["checker"] == checker):
            return r
    return None


def require_stamp(what, digest=None):
    """The passing record for the current tree's generator (or `digest`), or exit with the command that makes one."""
    d = digest or generator_digest()
    r = passing(d)
    if r is None:
        sys.exit("%s refused: the generator (digest %s) has no passing corpus stamp against the current goldens.\n"
                 "  Run: python -E -P tools/editor/cachekeys.py corpus --jobs 4   (about 10 minutes, every byte of every corpus patch must equal the reference)" % (what, d[:TAG]))
    return r


def cmd_corpus(argv):
    jobs = argv[argv.index("--jobs") + 1] if "--jobs" in argv else "4"
    sets = REFERENCE_SETS
    d0, c0 = generator_digest(), checker_digest()
    goldens = golden_hashes(sets)
    oracle = os.path.join(WS, "tools", "bench", "oracle.py")
    res, t0 = {}, time.time()
    proven = None if "--force" in argv else next((r for r in reversed(read_stamps()) if r["digest"] == d0 and r["goldens"] == goldens
                                                  and all(v["ok"] for v in r["sets"].values())), None)
    for s in sets:
        if proven is not None:                              # the generator's bytes are a property of its digest: a checker edit does not redo them
            res[s] = dict(proven["sets"][s], reused=proven["at"])
            print("%-10s generator: ok (%d of %d identical, proved by the stamp of %s for the same digest)" % (s, res[s]["identical"], res[s]["patches"], proven["at"]), flush=True)
            continue
        t = time.time()
        r = subprocess.run([sys.executable, "-E", "-P", oracle, "check", s, "--jobs", jobs], cwd=WS, capture_output=True, text=True, encoding="utf-8", errors="replace")
        m = re.search(r"(\d+) patches, (\d+) identical to the golden, (\d+) differ, (\d+) missing, (\d+) not in the set", r.stdout)
        ok = r.returncode == 0 and m is not None and m.group(2) == m.group(1) and m.group(3) == m.group(4) == m.group(5) == "0"
        res[s] = {"patches": int(m.group(1)) if m else 0, "identical": int(m.group(2)) if m else 0, "ok": ok, "seconds": round(time.time() - t, 1)}
        print("%-10s generator: %s (%d of %d identical, %.0f s)" % (s, "ok" if ok else "FAILED", res[s]["identical"], res[s]["patches"], res[s]["seconds"]), flush=True)
        if not ok:
            print(r.stdout[-1500:] + r.stderr[-500:])
    for s in sets:
        t = time.time()
        r = subprocess.run([sys.executable, "-E", "-P", oracle, "checker", s, "--jobs", jobs], cwd=WS, capture_output=True, text=True, encoding="utf-8", errors="replace")
        res[s]["checker_ok"] = r.returncode == 0
        print("%-10s checker:   %s (%.0f s)" % (s, "ok" if r.returncode == 0 else "FAILED", time.time() - t), flush=True)
    r = subprocess.run([sys.executable, "-E", "-P", os.path.join(HERE, "test_checker_faults.py")], cwd=WS, capture_output=True, text=True, encoding="utf-8", errors="replace")
    faults = r.returncode == 0
    print("checker fault tests: %s" % ("ok" if faults else "FAILED\n" + (r.stdout + r.stderr)[-800:]), flush=True)
    d1, c1 = generator_digest(), checker_digest()
    if (d0, c0) != (d1, c1):
        sys.exit("the generator or the checker changed while the corpus ran: no stamp (run it again)")
    passed = all(v["ok"] and v["checker_ok"] for v in res.values()) and faults
    rec = {"digest": d0, "checker": c0, "reference": os.environ.get("JC3_REFERENCE", "opt-baseline-2"), "goldens": goldens, "sets": res,
           "faults": faults, "passed": passed, "at": time.strftime("%Y-%m-%d %H:%M:%S"), "seconds": round(time.time() - t0)}
    write_stamp(rec)
    print("%s: generator %s checker %s (%.0f s)" % ("STAMPED" if passed else "NOT STAMPED", d0[:TAG], c0[:TAG], time.time() - t0))
    sys.exit(0 if passed else 1)


# ---------------------------------------------------------------- the commands on a cache or a build

def opt(argv, key, default=None):
    return argv[argv.index(key) + 1] if key in argv else default


def cache_of(path):
    """A cache folder: the path itself, or the terrain cache of a build folder."""
    c = os.path.join(path, "work", "terrain", "cache")
    return c if os.path.isdir(c) else path


def builds(proj_path, out):
    """The Build objects of a project's layers (one per island layer; steps/context.py), made like build.py makes them, not run."""
    import jc3proj as jp
    from steps.context import Build
    proj = jp.Project(proj_path)
    out = os.path.abspath(out or os.path.join(WS, proj.meta.get("build", {}).get("out", "build/" + proj.name)))
    islands = [l for l in proj.layers if l["kind"] == "island" and l.get("enabled", True)]
    if len(islands) > 1:
        return [Build(proj, os.path.join(out, "layers", os.path.basename(l["_dir"])), None, None, False, 0, layer=l, extra_layers=(i == 0)) for i, l in enumerate(islands)]
    return [Build(proj, out, None, None, False, 0)]


def cmd_status(argv):
    cache = cache_of(argv[0])
    cur = generator_digest()
    tags, legacy, other = {}, 0, 0
    for f in os.listdir(cache):
        t = parse_entry(f)
        if t:
            row = tags.setdefault(t[2], [0, 0])
            row[0] += 1
            row[1] += os.path.exists(os.path.join(cache, f + ".ok"))
        elif LEGACY.match(f):
            legacy += 1
        elif f.endswith(".streampatch"):
            other += 1
    print("cache %s" % cache)
    print("current generator digest %s, checker %s" % (cur[:TAG], checker_digest()[:TAG]))
    for tag, (n, ok) in sorted(tags.items(), key=lambda kv: -kv[1][0]):
        st = passing(tag)
        print("  %s%s  %6d entries, %6d with a check marker, corpus stamp: %s" % (tag, " (current)" if tag == cur[:TAG] else "          ", n, ok, "passing" if st else "none"))
    if legacy:
        print("  %d entries from before OP-3 (key not recomputable): `migrate` them or they are regenerated" % legacy)
    if other:
        print("  %d other .streampatch files" % other)


def cache_tags(cache):
    """{generator digest tag: entries} of a cache."""
    out = {}
    for f in os.listdir(cache):
        t = parse_entry(f)
        if t:
            out[t[2]] = out.get(t[2], 0) + 1
    return out


def stamped_checkers(frm, goldens):
    """The checkers that passed the corpus together with generator digest `frm` (they marked its entries)."""
    return {r["checker"] for r in read_stamps() if r["digest"].startswith(frm) and r["goldens"] == goldens and r["passed"]}


def carried_marker(body, chk, olds, carry):
    """The check marker an entry keeps under the checker `chk`: `chk` + the marker's tier (SAMPLED or nothing) when `chk` wrote it, or with carry when
    a checker of `olds` (stamped) wrote it; None = dropped (the patch is checked again). A sampled result stays sampled."""
    base, tier = (body[:-len(SAMPLED)], SAMPLED) if body.endswith(SAMPLED) else (body, "")
    return chk + tier if base == chk or (carry and base in olds) else None


def rebless_cache(cache, frm, cur, chk, carry, olds, dry):
    """Rename the entries of generator digest tag `frm` in `cache` to the digest `cur`; an entry's check marker goes with it (carried_marker) when it
    is the current checker's (`chk`), or with carry when one of `olds` wrote it. The stamps are the caller's to check. Returns (entries to rename /
    renamed, entries the current generator already has, markers kept)."""
    moves, there = [], 0
    for f in sorted(os.listdir(cache)):
        t = parse_entry(f)
        if not t or t[2] != frm:
            continue
        dst = "%s.%s.%s.streampatch" % (t[0], t[1], cur[:TAG])
        if os.path.exists(os.path.join(cache, dst)):
            there += 1                                     # (the current generator made this entry too: the old one is just pruned later)
            continue
        moves.append((f, dst))
    marks = 0
    if dry:
        return len(moves), there, marks
    for f, dst in moves:
        os.replace(os.path.join(cache, f), os.path.join(cache, dst))
        mk = os.path.join(cache, f + ".ok")
        if os.path.exists(mk):
            with open(mk) as g:
                body = g.read()
            os.remove(mk)
            new = carried_marker(body, chk, olds, carry)
            if new:
                with open(os.path.join(cache, dst + ".ok"), "w") as g:
                    g.write(new)
                marks += 1
    return len(moves), there, marks


def cmd_rebless(argv):
    if len(argv) < 1 or "--from" not in argv:
        sys.exit(__doc__)
    cache, frm = cache_of(argv[0]), opt(argv, "--from")[:TAG]
    cur = generator_digest()
    if frm == cur[:TAG]:
        sys.exit("nothing to do: --from is the current generator digest")
    if len(frm) < TAG:                                     # a prefix: the one digest of the cache's entries it names
        hits = sorted(t for t in cache_tags(cache) if t.startswith(frm))
        if len(hits) > 1:
            sys.exit("rebless refused: --from %s names %d digests of this cache (%s); give more of it" % (frm, len(hits), ", ".join(hits)))
        frm = hits[0] if hits else frm
    require_stamp("rebless", cur)
    old = passing(frm)
    if old is None:
        sys.exit("rebless refused: the old generator (digest %s) has no passing corpus stamp against the current goldens, so nothing says its entries equal the reference's bytes.\n"
                 "  A stamp is made by running the corpus on the tree as it was; `status` shows which digests the cache carries." % frm)
    carry = "--carry-checks" in argv
    chk = checker_digest()
    if carry and passing(cur, chk) is None:
        sys.exit("rebless --carry-checks refused: the current checker (digest %s) has no passing corpus stamp (the checker runs and the fault tests); run `corpus` first" % chk[:TAG])
    dry = "--dry-run" in argv
    n, there, marks = rebless_cache(cache, frm, cur, chk, carry, stamped_checkers(frm, golden_hashes()), dry)
    print("rebless %s -> %s: %d entries to rename%s; checker now %s: %s" % (
        frm, cur[:TAG], n, (", %d already there" % there) if there else "", chk[:TAG],
        "markers of a stamped checker are carried (--carry-checks)" if carry else "markers of another checker are dropped (the patches are checked again); --carry-checks keeps those of a stamped one"))
    if not dry:
        print("renamed %d entries, %d check markers kept" % (n, marks))


def find_caches(roots=("build", "projects")):
    """Every terrain cache under the workspace's `roots`: a folder `cache` in a folder `terrain` (<build>/work/terrain/cache, a layer's too)."""
    out = []
    for root in roots:
        for d, subs, _files in os.walk(os.path.join(WS, root)):
            if os.path.basename(d) == "cache" and os.path.basename(os.path.dirname(d)) == "terrain":
                out.append(d)
                subs[:] = []
    return sorted(out)


def cmd_rebless_all(argv):
    """`rebless` on every terrain cache of this checkout (find_caches): from each older digest of its entries that has a passing stamp (or only
    --from's) to the current one. Markers are carried when the current checker has a passing stamp, else dropped (those patches are checked again).
    A cache under a --skip folder is counted and named, not touched."""
    dry = "--dry-run" in argv
    frm = opt(argv, "--from")
    skips = [os.path.normcase(os.path.abspath(os.path.join(WS, a))) for i, a in enumerate(argv) if i and argv[i - 1] == "--skip"]     # (relative: to workspace/)
    cur = generator_digest()
    require_stamp("rebless-all", cur)
    chk = checker_digest()
    carry = passing(cur, chk) is not None
    goldens = golden_hashes()
    olds = {}                                              # digest tag -> checkers stamped with it, None = no passing stamp

    def stamped(tag):
        if tag not in olds:
            olds[tag] = stamped_checkers(tag, goldens) if passing(tag, goldens=goldens) else None
        return olds[tag]

    print("rebless-all -> %s; checker %s: %s%s" % (cur[:TAG], chk[:TAG], "stamped, markers are carried" if carry else "no passing stamp, markers of another checker are dropped",
                                                 " (dry run)" if dry else ""))
    done = skipped = unstamped = caches = 0
    for c in find_caches():
        tags = cache_tags(c)
        todo = sorted(t for t in tags if t != cur[:TAG] and (frm is None or t.startswith(frm[:TAG])) and stamped(t) is not None)
        unstamped += sum(n for t, n in tags.items() if t != cur[:TAG] and stamped(t) is None)
        if not todo:
            continue
        rel = os.path.relpath(c, WS)
        n = os.path.normcase(os.path.abspath(c))
        if any(n == k or n.startswith(k + os.sep) for k in skips):
            k = sum(rebless_cache(c, t, cur, chk, carry, stamped(t), True)[0] for t in todo)
            print("  %s: skipped (--skip), %d entries of %s would be renamed" % (rel, k, ", ".join(todo)))
            skipped += k
            continue
        for t in todo:
            k, there, marks = rebless_cache(c, t, cur, chk, carry, stamped(t), dry)
            print("  %s: %s %d entries of %s%s%s" % (rel, "would rename" if dry else "renamed", k, t, (", %d already there" % there) if there else "",
                                                    "" if dry else ", %d check markers kept" % marks))
            done += k
        caches += 1
    print("%s %d entries in %d caches; %d skipped (--skip); %d entries of digests without a passing stamp stay (made again when a build needs them)" % (
        "would rename" if dry else "renamed", done, caches, skipped, unstamped))


def cmd_carry_checks(argv):
    """A checker edit that changes its AST makes every `.ok` marker stale, and every patch is checked once more. When the edit is a refactor, the corpus
    says so: both checker runs (the corpus sets and the fault tests) passed for the OLD and the NEW checker. Then the markers are rewritten to the new
    digest without checking, on your say-so for the patches of this cache."""
    if len(argv) < 1:
        sys.exit(__doc__)
    cache = cache_of(argv[0])
    new = require_stamp("carry-checks")
    cur = checker_digest()
    if new["checker"] != cur:
        sys.exit("carry-checks refused: the stamp was made for checker %s, the tree's is %s" % (new["checker"][:TAG], cur[:TAG]))
    olds = {r["checker"] for r in read_stamps() if r["passed"] and r["goldens"] == new["goldens"]}
    kept = changed = 0
    for f in sorted(os.listdir(cache)):
        if not f.endswith(".streampatch.ok"):
            continue
        p = os.path.join(cache, f)
        with open(p) as g:
            body = g.read()
        new = carried_marker(body, cur, olds, True)        # (marked by a checker that passed the corpus and the fault tests; a sampled tier stays)
        if new == body:
            kept += 1
        elif new:
            changed += 1
            if "--dry-run" not in argv:
                with open(p, "w") as g:
                    g.write(new)
    print("check markers: %d current, %d carried from a checker with a passing corpus stamp%s" % (kept, changed, " (dry run)" if "--dry-run" in argv else ""))


def cmd_restamp(argv):
    if len(argv) < 1 or "--steps" not in argv:
        sys.exit(__doc__)
    steps = set(opt(argv, "--steps").split(","))
    require_stamp("restamp")
    other = sorted(steps - {"terrain"})
    if other:
        print("note: the corpus proves the terrain patches only. %s: restamped on your say-so, nothing here shows its output is unchanged." % ", ".join(other))
    from steps import plan_all
    for b in builds(argv[0], opt(argv, "--out")):
        b.restamp = steps
        plan_all(b)
        b.pool.shutdown(wait=True)
        print("%s: %s" % (b.work, ", ".join(b.ran) or "no stamp needed rewriting"))


def cmd_steps(argv):
    """Which steps a build would run, from their stamps alone: nothing runs, nothing is assembled (seconds, even on a 65 km world)."""
    if len(argv) < 1:
        sys.exit(__doc__)
    from steps import plan_all
    t0 = time.time()
    bs = builds(argv[0], opt(argv, "--out"))
    for b in bs:
        b.restamp = set()
        plan_all(b)
        b.pool.shutdown(wait=True)
    print("stamps checked in %.1f s" % (time.time() - t0))
    if "--patches" in argv:
        import terrain_gen as tg
        digest = tg.tool_digest()
        for b in bs:
            t1 = time.time()
            keys = last_run_keys(b, digest)
            hit = sum(os.path.exists(k[1]) for k in keys)
            print("%s: terrain: %d of %d patches of the last run are in the cache under the current keys (digest %s), %d would be generated (%.1f s)" % (
                b.work, hit, len(keys), digest[:TAG], len(keys) - hit, time.time() - t1))


def last_run_keys(b, digest, want=None):
    """[(the entry the last run used, the entry the current tree keys the patch by, patch name, LOD, the pass's arguments)] for every patch of the build's
    last terrain run (work/terrain/gen_*.json and their .args.json), keyed as terrain_gen._probe keys it (patch_split, patch_key) under `digest`, with
    the inputs as they are on disk now. want(report row): only those rows (None: all). Nothing runs, nothing is written."""
    import glob
    import terrain_gen as tg
    tdir = b.d("terrain")
    cache = os.path.join(tdir, "cache")
    out = []
    for ap in sorted(glob.glob(os.path.join(tdir, "gen_*.args.json"))):
        rp = ap[:-len(".args.json")] + ".json"
        if not os.path.exists(rp):
            continue
        with open(ap, encoding="utf-8") as f:
            pass_argv = json.load(f)
        with open(rp, encoding="utf-8") as f:
            report = json.load(f)
        rows = [(name, r) for name, r in report.items() if want is None or want(r)]
        if not rows:
            continue
        a, _opts, H = tg.prepare(pass_argv)
        a["digest"] = digest
        tg._W["a"], tg._W["H"] = a, H
        for name, r in rows:
            lod, px, pz = (int(v) for v in name[len("patch_"):-len(".streampatch")].split("_"))
            _split, flags = tg.patch_split(a, H, lod, px, pz)
            key = tg.patch_key(H, digest, lod, px, pz, flags)
            if key:
                out.append((r.get("cache"), os.path.join(cache, "%s.%s.streampatch" % (name[:-len(".streampatch")], key)), name, lod, pass_argv))
    return out


def _regenerate(pass_argv, names, dest):
    """terrain_gen.py with a pass's own arguments into `dest`, without cache or report, for the named patches (X_Z). Returns the CompletedProcess."""
    argv, it = [], iter(pass_argv[1:])
    for a in it:
        if a in ("--cache", "--report", "--only", "--jobs"):
            next(it)
        else:
            argv.append(a)
    cmd = [sys.executable, "-E", "-P", os.path.join(RE, "terrain_gen.py"), dest] + argv + ["--only", ",".join(names), "--jobs", "1"]
    import worldlayout
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    env.pop("PYTHONPATH", None)
    if worldlayout.env():
        env[worldlayout.ENV] = worldlayout.env()
    else:
        env.pop(worldlayout.ENV, None)
    return subprocess.run(cmd, cwd=WS, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace")


def cmd_migrate(argv):
    if len(argv) < 1:
        sys.exit(__doc__)
    require_stamp("migrate")
    import tempfile
    import terrain_gen as tg
    digest = tg.tool_digest()
    for b in builds(argv[0], opt(argv, "--out")):
        cache = os.path.join(b.d("terrain"), "cache")
        if not os.path.isdir(cache):
            print("%s: no terrain cache" % b.work)
            continue
        plan = last_run_keys(b, digest, want=lambda r: r.get("cache") and os.path.exists(r["cache"]) and LEGACY.match(os.path.basename(r["cache"])))   # (legacy entry, new entry, name, lod, the pass's arguments)
        print("%s: %d entries of the last run to migrate" % (b.work, len(plan)))
        if not plan:
            continue
        n = max(1, int(opt(argv, "--verify", "5")))
        by_lod = {}
        for p in plan:
            by_lod.setdefault(p[3], []).append(p)
        picks, order = [], sorted(by_lod)
        for k in range(min(n, len(plan))):                  # round robin over the LODs, evenly spaced inside each
            lst = by_lod[order[k % len(order)]]
            j = k // len(order)
            picks.append(lst[(2 * j + 1) * len(lst) // (2 * (-(-n // len(order))))])
        picks = list({p[2] + str(id(p[4])): p for p in picks}.values())
        bad = []
        for pass_argv in {id(p[4]): p[4] for p in picks}.values():
            mine = [p for p in picks if p[4] is pass_argv]
            with tempfile.TemporaryDirectory(prefix="migrate_") as tmp:
                r = _regenerate(pass_argv, [p[2][len("patch_09_"):-len(".streampatch")] for p in mine], tmp)
                for p in mine:
                    got = os.path.join(tmp, p[2])
                    if r.returncode or not os.path.exists(got):
                        bad.append(p[2] + " (no output)")
                        continue
                    with open(got, "rb") as f1, open(p[0], "rb") as f2:
                        if f1.read() != f2.read():
                            bad.append(p[2])
        print("verified %d regenerated patches against their entries: %s" % (len(picks), "all identical" if not bad else "DIFFERENT: " + ", ".join(bad)))
        if bad:
            sys.exit("migrate refused: the entries are not what this tree makes (nothing moved). The cache belongs to another generator; regenerate it.")
        if "--dry-run" in argv:
            continue
        for src, dst, *_ in plan:
            os.replace(src, dst)
            if os.path.exists(src + ".ok"):
                os.remove(src + ".ok")                      # the old marker named a checker we cannot recompute: the patch is checked once more
        print("migrated %d entries to digest %s" % (len(plan), digest[:TAG]))


COMMANDS = {"corpus": cmd_corpus, "status": cmd_status, "steps": cmd_steps, "rebless": cmd_rebless, "rebless-all": cmd_rebless_all, "carry-checks": cmd_carry_checks,
            "restamp": cmd_restamp, "migrate": cmd_migrate}


def main(argv):
    if not argv or argv[0] not in COMMANDS:
        print(__doc__)
        sys.exit(2)
    COMMANDS[argv[0]](argv[1:])


if __name__ == "__main__":
    main(sys.argv[1:])
