"""Dependency closure of vanilla assets: which files the engine needs for a model, and where each one lives
(docs/asset-pipeline.md 5.3). The packer's building block; `palette` runs it over every model for the editor's asset list.

Usage (from workspace/):
  python tools/re/asset_closure.py model <db> <path.lod> [...]       closure of one or more models (JSON to stdout)
  python tools/re/asset_closure.py palette <db> <out.json>             every .lod found in bundles (one pass, ~1 h)

Closure rules (from the data, docs/asset-pipeline.md §1-2):
  .lod      text: one LOD mesh path per line (…_lod1.rbm …), then '-' and a number          -> those .rbm
  .rbm      texture paths stored with intermediate extensions (.dds/.tga)                  -> .ddsc (+ top-level .hmddsc if any)
  collision CRigidObject.collision is its own field; by convention `<model>_col.pfxc` next to the .lod -> included if it exists
Each file gets: where = "top-level" (an archive entry: reference it, ship nothing) or "bundle-only" (the install step must
copy it: source bundle, offset, size, sha1 of the most common content), or "missing".
"""
import collections
import hashlib
import json
import os
import pickle
import re
import sqlite3
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from asset_catalog import GAME, WS, hashlittle  # noqa: E402
from asset_names import aaf_decompress  # noqa: E402

# No \b at the end: RBM strings are length-prefixed, so the next string's length byte (often a letter: 'h', 'b', 'j') follows
# the extension directly; with \b those paths were missed (e.g. every romanesque_*_dif.ddsc of the church pieces, 2026-10-18).
TEX_RX = re.compile(rb"[A-Za-z0-9_\-./]+?\.(?:ddsc|dds|tga)")

# Disk caches of what every build works out again from the vanilla data (delete the folder to rebuild them): the archives' file table, and objects_place's
# parsed .blo files and template searches, r6_build's decoded road graphs.
CACHE_DIR = os.path.join(WS, "build", "cache", "objects_place")
PIECE_BUDGET = 128 << 20    # bytes of bundle-only files one Store keeps: a prop's meshes and textures are asked for again by every copy of the prop


def cache_load(name):
    path = os.path.join(CACHE_DIR, name)
    try:
        with open(path, "rb") as f:
            return pickle.load(f)
    except (OSError, EOFError, pickle.UnpicklingError, AttributeError, ImportError, IndexError, TypeError, ValueError):
        return None


def cache_save(name, obj):
    os.makedirs(CACHE_DIR, exist_ok=True)
    tmp = os.path.join(CACHE_DIR, name + ".tmp%d" % os.getpid())
    with open(tmp, "wb") as f:
        pickle.dump(obj, f, protocol=pickle.HIGHEST_PROTOCOL)
    os.replace(tmp, os.path.join(CACHE_DIR, name))


def sources_key(paths):
    """sha1 over the bytes of these files (a missing one adds nothing): the code a cached result depends on."""
    h = hashlib.sha1()
    for p in paths:
        if os.path.exists(p):
            with open(p, "rb") as f:
                h.update(f.read())
    return h.hexdigest()


class Store:
    """Reads file bytes by path from the live archives or, failing that, from the smallest bundle that embeds them."""

    def __init__(self, db):
        self.con = sqlite3.connect(db)
        st = os.stat(db)
        key = "top_%d_%d.pkl" % (st.st_size, int(st.st_mtime))       # the file table (183k rows, a GROUP BY: ~0.7-2 s per process) while the DB is unchanged
        self.top = cache_load(key)
        if self.top is None:
            self.top = {h: (a, o, s) for h, a, o, s in self.con.execute(
                """SELECT e.hash, e.archive, e.offset, e.size FROM entry e
                   JOIN (SELECT hash, MIN(prio) p FROM entry GROUP BY hash) w ON e.hash = w.hash AND e.prio = w.p""")}
            cache_save(key, self.top)
        self.cache = collections.OrderedDict()
        self.handles = {}
        self.found = {}                                # path -> what _find said: one query per file, not one per request
        self.pieces = collections.OrderedDict()        # (bundle, offset, size) -> bytes, oldest first, at most PIECE_BUDGET bytes
        self.pieces_size = 0

    def _arc(self, arc, off, size):
        f = self.handles.get(arc) or self.handles.setdefault(arc, open(os.path.join(GAME, arc[:-4] + ".arc"), "rb"))
        f.seek(off)
        return f.read(size)

    def _bundle(self, bh):
        if bh in self.cache:
            self.cache.move_to_end(bh)
            return self.cache[bh]
        d = aaf_decompress(self._arc(*self.top[bh]))
        self.cache[bh] = d
        if len(self.cache) > 8:
            self.cache.popitem(last=False)
        return d

    def _piece(self, bh, off, size):
        """The bytes of a file inside a bundle (a copy: it does not keep the bundle alive)."""
        key = (bh, off, size)
        d = self.pieces.get(key)
        if d is not None:
            self.pieces.move_to_end(key)
            return d
        d = self.pieces[key] = self._bundle(bh)[off:off + size]
        self.pieces_size += size
        while self.pieces_size > PIECE_BUDGET and len(self.pieces) > 1:
            self.pieces_size -= len(self.pieces.popitem(last=False)[1])
        return d

    def _find(self, path):
        """(where, info, (bundle, offset, size) when the bytes are in a bundle) from the asset DB."""
        h = hashlittle(path.encode("latin-1"))
        if h in self.top:
            a, o, s = self.top[h]
            return "top-level", {"archive": a, "size": s}, None
        # correlated subquery (uses the entry_hash index): the old JOIN on a GROUP BY over all entries cost ~0.2 s per call
        rows = self.con.execute("""SELECT * FROM (SELECT b.bundle, b.offset, b.size, b.sha1,
                                   (SELECT MIN(size) FROM entry WHERE hash = b.bundle) bs FROM bentry b
                                   WHERE b.name_hash = ? AND b.offset != 0) WHERE bs IS NOT NULL""", (h,)).fetchall()
        if not rows:
            return "missing", {}, None
        common = collections.Counter(r[3] for r in rows).most_common(1)[0][0]
        bh, off, size, sha, bsize = min((r for r in rows if r[3] == common), key=lambda r: r[4])
        name = self.con.execute("SELECT name FROM name WHERE hash = ?", (bh,)).fetchone()
        info = {"bundle": name[0] if name else f"{bh:08x}", "offset": off, "size": size, "sha1": sha,
                "copies": len(rows), "variants": len({r[3] for r in rows})}
        return "bundle-only", info, (bh, off, size)

    def locate(self, path):
        """(where, info, bytes)"""
        hit = self.found.get(path)
        if hit is None:
            hit = self.found[path] = self._find(path)
        where, info, src = hit
        return where, dict(info), None if src is None or src[2] > 64 << 20 else self._piece(*src)

    def read(self, path):
        where, info, data = self.locate(path)
        if where == "top-level":
            a, o, s = self.top[hashlittle(path.encode("latin-1"))]
            data = self._arc(a, o, s)
        return where, info, data


def closure(store, lod):
    files, seen = [], set()

    def add(path, role):
        if path in seen:
            return None
        seen.add(path)
        where, info, data = store.read(path)
        files.append({"path": path, "role": role, "where": where, **info})
        return data

    data = add(lod, "model")
    rbms = []
    if data:
        for line in data.decode("latin-1").splitlines():
            line = line.strip()
            if line.endswith(".rbm") and line not in rbms:
                rbms.append(line)
    for r in rbms:
        rd = add(r, "mesh")
        for m in sorted(set(TEX_RX.findall(rd or b""))):
            t = m.decode("latin-1")
            t = t[: t.rfind(".")] + ".ddsc"
            add(t, "texture")
            hm = t[:-5] + ".hmddsc"
            if hashlittle(hm.encode()) in store.top:
                add(hm, "texture high mips")
    col = lod[:-4] + "_col.pfxc"
    if store.locate(col)[0] != "missing":
        add(col, "collision")
    size = lambda w: sum(f.get("size", 0) for f in files if f["where"] == w)
    return {"model": lod, "files": files, "bytes_top_level": size("top-level"), "bytes_to_copy": size("bundle-only"),
            "missing": [f["path"] for f in files if f["where"] == "missing"]}


def main(argv):
    if len(argv) < 3 or argv[0] not in ("model", "palette"):
        sys.exit(__doc__)
    store = Store(argv[1])
    if argv[0] == "model":
        print(json.dumps([closure(store, p) for p in argv[2:]], indent=1))
        return
    palette(store, argv[2])


def palette(store, out):
    """One pass over the bundles (each decompressed once): parse every .lod and .rbm the first time it is seen, then build
    each model's closure from those maps and the catalogue (where each file lives, its size, copies, variants)."""
    con = store.con
    lod_rbms, rbm_tex = {}, {}
    todo = collections.defaultdict(list)
    for b, name, o, s in con.execute("SELECT bundle, name, offset, size FROM bentry WHERE offset != 0 AND "
                                     "(name LIKE '%.lod' OR name LIKE '%.rbm')"):
        todo[b].append((name, o, s))
    order = sorted((b for b in todo if b in store.top), key=lambda b: store.top[b][:2])
    print(f"{len(order)} bundles hold .lod/.rbm files", flush=True)
    for i, b in enumerate(order):
        items = [(n, o, s) for n, o, s in todo[b] if n not in lod_rbms and n not in rbm_tex]
        if not items:
            continue
        d = aaf_decompress(store._arc(*store.top[b]))
        for n, o, s in items:
            blob = d[o:o + s]
            if n.endswith(".lod"):
                lines = [l.strip() for l in blob.decode("latin-1").splitlines()]
                lod_rbms[n] = list(dict.fromkeys(l for l in lines if l.endswith(".rbm")))
            else:
                ts = []
                for m in sorted(set(TEX_RX.findall(blob))):
                    t = m.decode("latin-1")
                    ts.append(t[: t.rfind(".")] + ".ddsc")
                rbm_tex[n] = ts
        if i % 250 == 0:
            print(f"  {i}/{len(order)} bundles, {len(lod_rbms)} lods, {len(rbm_tex)} rbms", flush=True)
    # where each needed file lives
    emb = {}
    for h, s, sha, n in con.execute("SELECT name_hash, size, sha1, COUNT(*) FROM bentry WHERE offset != 0 GROUP BY name_hash, sha1"):
        e = emb.setdefault(h, {"size": s, "copies": 0, "variants": 0})
        e["copies"] += n
        e["variants"] += 1
    def where(path):
        h = hashlittle(path.encode("latin-1"))
        if h in store.top:
            return {"path": path, "where": "top-level", "size": store.top[h][2]}
        if h in emb:
            return {"path": path, "where": "bundle-only", **emb[h]}
        return {"path": path, "where": "missing"}
    res = []
    for lod in sorted(lod_rbms):
        files = [dict(where(lod), role="model")]
        seen = {lod}
        for r in lod_rbms[lod]:
            if r not in seen:
                seen.add(r)
                files.append(dict(where(r), role="mesh"))
            for t in rbm_tex.get(r, []):
                for p, role in ((t, "texture"), (t[:-5] + ".hmddsc", "texture high mips")):
                    if p in seen:
                        continue
                    w = where(p)
                    if role == "texture high mips" and w["where"] == "missing":
                        continue
                    seen.add(p)
                    files.append(dict(w, role=role))
        col = where(lod[:-4] + "_col.pfxc")
        if col["where"] != "missing":
            files.append(dict(col, role="collision"))
        size = lambda w: sum(f.get("size", 0) for f in files if f["where"] == w)
        res.append({"model": lod, "files": files, "bytes_top_level": size("top-level"),
                    "bytes_to_copy": size("bundle-only"), "missing": [f["path"] for f in files if f["where"] == "missing"]})
    json.dump(res, open(out, "w"), indent=0)
    nf = sorted(len(c["files"]) for c in res)
    bc = sorted(c["bytes_to_copy"] for c in res)
    print(f"{len(res)} models -> {out}; with missing files {sum(bool(c['missing']) for c in res)}; median files "
          f"{nf[len(nf) // 2]}, median bytes to copy {bc[len(bc) // 2] / 1024:.0f} KB, p95 {bc[int(len(bc) * .95)] / 2**20:.1f} MB")


if __name__ == "__main__":
    main(sys.argv[1:])
