"""HL research: census of vanilla static buildings (docs/research/HL_houses_live.md §6).

Every `<loc>.fl.mdic` (with its `.nl.mdic` sibling) of the asset db is read; the far-bundle instances of building-shell models
(`models/jc_environments/structures/...` minus walls, fences, floors, pipes and other linear kit, see SKIP) are clustered into
buildings: two shells belong to one building when their world AABBs touch (gap <= GAP m). Near-bundle details and the remaining
far instances whose AABB centre lies inside a building's AABB (+ ATTACH m) join it. A building's **type** = the sorted multiset
of its shell model basenames (positions ignored); a type's **unit** = one representative (pieces relative to the shell's centre).

Usage (from workspace/): python tools/re/hl_census.py [limit] [--reuse]  (--reuse: summarise the last census.pkl) -> build/hl/census.pkl, census.txt, census_types.tsv
"""
import collections
import multiprocessing as mp
import os
import pickle
import re
import sqlite3
import sys

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, HERE)
from asset_closure import Store  # noqa: E402
import location_clone as lc  # noqa: E402

DB = os.path.join(WS, "build", "assets.db")
OUT = os.path.join(WS, "build", "hl")
SHELL = re.compile(r"^models/jc_environments/structures/|^models/jc_prototype/(militarybase|modern_stuctures)/")
SKIP = re.compile(r"wall|fence|floor|foundation|pipeline|pipe_|runway|platform|support|pier|hesco|walkway|rock|bush|grass|"
                  r"stair|tunnel|railing|bridge|road|sidewalk|kerb|curb|decal|conveyor|cable|wire|ladder|barrier|trench|"
                  r"jetty|dock|quay|bastion|vegetation|ivy|terrace|ramp|column|arch_|pillar|post|pole|antenna", re.I)
GAP, ATTACH, MIN_SIZE = 0.3, 1.0, 3.0   # m


def category(lod):
    p = lod.split("/")
    return p[3] if len(p) > 4 and p[2] == "structures" else p[2]


CIVIL = {"rural", "urban_tuscan", "modern", "commercial", "religious", "classical", "police", "harbor"}
NOT_HOUSE = re.compile(r"rubble|planter|cover|ruin|cluster|crate|container|tank|turbine|antenna|radar|bunker|tower|silo|dish|"
                       r"crusher|entrance_d|archway", re.I)
MAX_HOUSE = 45.0  # m: larger clusters are town blocks / merged neighbours (cut by hand)


def is_house(b):
    """A civilian house cluster (HL §6.1): civilian category, no rubble / props / military kit, footprint <= MAX_HOUSE."""
    ext = np.array(b["box"][3:]) - np.array(b["box"][:3])
    return bool(set(b["cats"]) & CIVIL) and not any(NOT_HOUSE.search(x) for x in b["shells"]) and max(ext[0], ext[2]) <= MAX_HOUSE


def clusters(box):
    """Union-find over AABBs (n x 6) that overlap or touch within GAP."""
    n = len(box)
    par = list(range(n))

    def f(a):
        while par[a] != a:
            par[a] = par[par[a]]
            a = par[a]
        return a
    lo, hi = box[:, :3] - GAP, box[:, 3:] + GAP
    for i in range(n):
        hit = np.all((lo[i] <= hi[i + 1:]) & (lo[i + 1:] <= hi[i]), axis=1)
        for j in np.nonzero(hit)[0]:
            a, b = f(i), f(i + 1 + j)
            if a != b:
                par[a] = b
    groups = collections.defaultdict(list)
    for i in range(n):
        groups[f(i)].append(i)
    return list(groups.values())


def buildings_of(mf, mn):
    """The buildings of one location: far shells clustered by touching boxes, + the near details / other far instances inside
    each building's box. Per building: shells (names), shell_lods, cats, fl_extra, nl (names), fl_idx / nl_idx (MDIC indices:
    shells + far extras / near details), box, centre, n_shell, rel, pivot_y (median shell pivot height)."""
    names = [mf["names"][k] for k in mf["idx"]]
    sel = [i for i, nm in enumerate(names) if SHELL.search(nm) and not SKIP.search(nm.rsplit("/", 1)[1])]
    if not sel:
        return []
    box = mf["box"][sel].astype(np.float64)
    blds = []
    for g in clusters(box):
        idx = [sel[k] for k in g]
        b = np.concatenate([mf["box"][idx, :3].min(0), mf["box"][idx, 3:].max(0)])
        ext = b[3:] - b[:3]
        if max(ext[0], ext[2]) < MIN_SIZE:
            continue
        lo, hi = b[:3] - ATTACH, b[3:] + ATTACH
        fc = (mf["box"][:, :3] + mf["box"][:, 3:]) / 2
        extra_fl = [i for i in np.nonzero(np.all((lo <= fc) & (fc <= hi), axis=1))[0].tolist() if i not in idx]
        nl = []
        if mn is not None and len(mn["idx"]):
            c = (mn["box"][:, :3] + mn["box"][:, 3:]) / 2
            nl = np.nonzero(np.all((lo <= c) & (c <= hi), axis=1))[0].tolist()
        centre = (b[:3] + b[3:]) / 2
        blds.append({
            "shells": sorted(names[i].rsplit("/", 1)[1][:-4] for i in idx),
            "shell_lods": sorted({names[i] for i in idx}),
            "cats": sorted({category(names[i]) for i in idx}),
            "fl_extra": [names[i] for i in extra_fl],
            "nl": [mn["names"][mn["idx"][i]] for i in nl] if nl else [],
            "fl_idx": sorted(idx + extra_fl), "nl_idx": nl,
            "box": b.tolist(), "centre": centre.tolist(), "n_shell": len(idx),
            "pivot_y": float(np.median([mf["mats"][i][3][1] for i in idx])),
            "rel": [(names[i].rsplit("/", 1)[1][:-4], (mf["mats"][i][3][:3] - centre).round(2).tolist()) for i in idx],
        })
    return blds


def read_pair(st, base):
    """(far MDIC, near MDIC or None) of a location path without extension, from the asset db's bundle entries."""
    mf = lc.mdic_parse(st.read(base + ".fl.mdic")[2])
    try:
        d = st.read(base + ".nl.mdic")[2]
        mn = lc.mdic_parse(d) if d else None
    except Exception:  # noqa: BLE001
        mn = None
    return mf, mn


def work(paths):
    st = Store(DB)
    out = []
    for fl in paths:
        base = fl[:-len(".fl.mdic")]
        try:
            mf, mn = read_pair(st, base)
        except Exception as e:  # noqa: BLE001
            out.append((base, "err", repr(e)[:80]))
            continue
        out.append((base, "ok", buildings_of(mf, mn)))
    return out


def size_of(con, names, cache):
    """Bytes of the distinct files a set of .lod paths pulls in (lod + rbm + textures, largest bundle copy), from bentry."""
    if not cache:
        cache.update(con.execute("select name, max(size) from bentry group by name").fetchall())
    return sum(cache.get(n) or 0 for n in names)


def lod_closure(st, lods, memo):
    need = set()
    for lod in lods:
        if lod in memo:
            need |= memo[lod]
            continue
        s = {lod}
        d = st.read(lod)[2]
        if d:
            for line in d.decode("latin-1").splitlines():
                line = line.strip()
                if line.endswith(".rbm"):
                    s.add(line)
                    r = st.read(line)[2]
                    for t in lc.TEX_RX.findall(r or b""):
                        t = t.decode("latin-1")
                        s.add(t[:t.rfind(".")] + ".ddsc")
        memo[lod] = s
        need |= s
    return need


def main(argv):
    argv = [a for a in argv if not a.startswith("--")]
    limit = int(argv[0]) if argv else 10 ** 9
    os.makedirs(OUT, exist_ok=True)
    con = sqlite3.connect(DB)
    fls = sorted({r[0] for r in con.execute("select distinct name from bentry where name like '%.fl.mdic'")})[:limit]
    pkl = os.path.join(OUT, "census.pkl")
    if "--reuse" in sys.argv and os.path.exists(pkl):
        res = pickle.load(open(pkl, "rb"))
    else:
        with mp.Pool(12) as pool:
            res = [x for part in pool.map(work, [fls[i::12] for i in range(12)]) for x in part]
        pickle.dump(res, open(pkl, "wb"))
    st = Store(DB)
    types = collections.defaultdict(list)
    errs = [r for r in res if r[1] == "err"]
    for base, ok, blds in res:
        if ok != "ok":
            continue
        for b in blds:
            types[tuple(b["shells"])].append((base, b))
    memo, sz = {}, {}
    rows = []
    for key, inst in types.items():
        b0 = inst[0][1]
        files = lod_closure(st, b0["shell_lods"] + sorted(set(b0["nl"]) | set(b0["fl_extra"])), memo)
        ext = np.array(b0["box"][3:]) - np.array(b0["box"][:3])
        rows.append({"key": key, "count": len(inst), "locs": len({i[0] for i in inst}), "cats": b0["cats"],
                     "n_shell": b0["n_shell"], "n_nl": len(b0["nl"]), "n_fl_extra": len(b0["fl_extra"]),
                     "size": ext.round(1).tolist(), "bytes": size_of(con, files, sz), "files": len(files),
                     "example": inst[0][0], "centre": b0["centre"]})
    rows.sort(key=lambda r: -r["count"])
    pickle.dump(rows, open(os.path.join(OUT, "census_types.pkl"), "wb"))
    with open(os.path.join(OUT, "census_types.tsv"), "w") as fo:
        fo.write("count\tlocs\tcats\tn_shell\tn_nl\tn_fl_extra\tsize_xyz\tbytes\tfiles\texample\tcentre\tshells\n")
        for r in rows:
            fo.write("\t".join(str(x) for x in (r["count"], r["locs"], ",".join(r["cats"]), r["n_shell"], r["n_nl"],
                                                 r["n_fl_extra"], r["size"], r["bytes"], r["files"], r["example"],
                                                 [round(c, 1) for c in r["centre"]], " ".join(r["key"]))) + "\n")
    nb = sum(r["count"] for r in rows)
    cat = collections.Counter()
    for r in rows:
        for c in r["cats"]:
            cat[c] += r["count"]
    single = [r for r in rows if r["n_shell"] == 1]
    lines = [f"far mdic files {len(fls)}, read errors {len(errs)}, locations with buildings "
             f"{sum(1 for r in res if r[1] == 'ok' and r[2])}",
             f"buildings {nb}, types {len(rows)}; types seen once {sum(1 for r in rows if r['count'] == 1)}; "
             f"one-shell types {len(single)} ({sum(r['count'] for r in single)} buildings)",
             f"types covering 50/80/95 % of buildings: " + ", ".join(
                 str(next(i + 1 for i, c in enumerate(np.cumsum([r['count'] for r in rows])) if c >= q * nb))
                 for q in (0.5, 0.8, 0.95)),
             f"by category (buildings): {cat.most_common(20)}",
             f"unit bytes: median {int(np.median([r['bytes'] for r in rows]))}, sum over types "
             f"{sum(r['bytes'] for r in rows) / 2**20:.0f} MiB, max {max(r['bytes'] for r in rows) / 2**20:.1f} MiB",
             f"shells per building: median {np.median([r['n_shell'] for r in rows])}, "
             f"max {max(r['n_shell'] for r in rows)}",
             "top 25 types:"]
    for r in rows[:25]:
        lines.append(f"  {r['count']:4d} x  {r['size']} m  {r['bytes'] / 2**20:5.1f} MiB  {r['example']}  "
                     f"{' '.join(r['key'])[:110]}")
    if errs:
        lines.append(f"errors: {errs[:5]}")
    open(os.path.join(OUT, "census.txt"), "w").write("\n".join(lines) + "\n")
    print("\n".join(lines))


if __name__ == "__main__":
    main(sys.argv[1:])
