"""Per-class RTPC property histograms over all vanilla .blo / .bl (moved here from build/r9/prophist.py so a fresh checkout can
make them from the game files alone). Output pickle: {class: {(hash,type): [n, locs, {value:count}]}}

Usage (from workspace/):  python tools/editor/prophist.py [out.pkl]     default build/r9/r9_prophist.pkl, ~30 s on 14 cores
Needs build/assets.db (python tools/re/asset_catalog.py build) and build/r5_census/locations.csv (made here when missing:
python tools/re/r5_census.py locations). Normally run through `python tools/editor/vanilla_tables.py ensure`.
"""
import sys, os, collections, pickle, struct, time, sqlite3
import multiprocessing as mp
WS = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
sys.path.insert(0, os.path.join(WS, "tools", "re"))
import r5_census as R
import rtpc
from asset_catalog import hashlittle
CAP = 300
def work(arg):
    loc, rows = arg
    top, handles = R.G["top"], R.G["h"]
    f = loc["file"]; out = {}
    def feed(d):
        root = rtpc.parse(d)
        for n, dep in rtpc.walk(root):
            cls = (n.get(R.CLASS_H) or b"?").decode("latin-1")
            c = out.setdefault(cls, {})
            for h, t, v in n.props:
                e = c.setdefault((h, t), [0, 0, {}])
                e[0] += 1
                if t in (0, 1, 2, 3, 13):
                    if len(e[2]) < CAP or v in e[2]:
                        e[2][v] = e[2].get(v, 0) + 1
                elif t in (4, 5, 6, 9, 10, 11, 14, 8):
                    k = (len(v),) if t in (9, 10, 11, 14) else v
                    if t == 8: k = ("m",)
                    if len(e[2]) < CAP or k in e[2]:
                        e[2][k] = e[2].get(k, 0) + 1
    try:
        for ext in loc["exts"].split():
            h = hashlittle((f + ext).encode())
            if h not in top: continue
            a, o, s = top[h]
            b = Bundle = R.Bundle(handles, a, o, s)
            members = {n: (off, sz) for n, off, sz in rows.get(ext, []) if off}
            if ext == ".bl":
                d = b.read(0, b.total)
                if d[:4] == b"RTPC": feed(d)
            m = members.get(f + ".blo")
            if m: feed(b.read(*m))
    except Exception as e:
        return {"err": (f, repr(e))}
    return {"out": out, "f": f}
def main(out):
    if not os.path.exists(os.path.join(R.OUT, "locations.csv")):
        R.stage_locations()
    locs = R.read_csv(os.path.join(R.OUT, "locations.csv"))
    con = sqlite3.connect(R.DB)
    top = R.live_map(con)
    need = {}
    for l in locs:
        for ext in l["exts"].split():
            need[hashlittle((l["file"] + ext).encode())] = (l["idx"], ext)
    rows = collections.defaultdict(lambda: collections.defaultdict(list))
    for bundle, name, off, size in con.execute("SELECT bundle, name, offset, size FROM bentry"):
        k = need.get(bundle)
        if k: rows[k[0]][k[1]].append((name, off, size))
    args = [(l, dict(rows[l["idx"]])) for l in locs]
    tot = {}
    t0 = time.time(); errs = []
    with mp.Pool(min(14, os.cpu_count() or 1), initializer=R.init_worker, initargs=(top,)) as pool:
        for n, r in enumerate(pool.imap(work, args, chunksize=2), 1):          # ordered: the 2,000-value cap is deterministic
            if "err" in r: errs.append(r["err"]); continue
            for cls, props in r["out"].items():
                c = tot.setdefault(cls, {})
                for k, (cnt, _, vals) in props.items():
                    e = c.setdefault(k, [0, 0, {}])
                    e[0] += cnt; e[1] += 1
                    for v, x in vals.items():
                        if len(e[2]) < 2000 or v in e[2]:
                            e[2][v] = e[2].get(v, 0) + x
            if n % 200 == 0: print(n, int(time.time() - t0), flush=True)
    os.makedirs(os.path.dirname(out), exist_ok=True)
    pickle.dump(tot, open(out, "wb"))
    print("done", len(errs), errs[:5])


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else os.path.join(WS, "build", "r9", "r9_prophist.pkl"))
