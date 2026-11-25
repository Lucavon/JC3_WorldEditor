"""B1: extract the vanilla bridge locations (every location whose index row has num_bridge_ends > 0) offline.

Usage (from workspace/, needs build/assets.db and build/r5_census/locations_full.csv):
  python tools/re/b1_extract.py            -> build/b1/loc/<location basename>/<member files>, build/b1/locations.json

Reads the LIVE copy of each .nl/.fl bundle (lowest mount priority, as r5_census) and writes every embedded member
(offset != 0 in bentry) as a plain file; reference entries (offset 0) are listed in members.txt only.
"""
import csv
import json
import os
import sqlite3
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from asset_catalog import hashlittle  # noqa: E402
from r5_bundle import Bundle  # noqa: E402
from r5_census import live_map  # noqa: E402

WS = os.path.join(HERE, "..", "..")
OUT = os.path.join(WS, "build", "b1")


def bridge_locations():
    rows = list(csv.DictReader(open(os.path.join(WS, "build", "r5_census", "locations_full.csv"))))
    return [r for r in rows if r["idx_bridge_ends"] not in ("", "0")]


def main():
    con = sqlite3.connect(os.path.join(WS, "build", "assets.db"))
    top = live_map(con)
    handles = {}
    locs = bridge_locations()
    meta = []
    for l in locs:
        f = l["file"]
        base = f.rsplit("/", 1)[-1]
        if "missions" in f:
            base = "mission_" + base
        d = os.path.join(OUT, "loc", base)
        os.makedirs(d, exist_ok=True)
        lst = []
        for ext in l["exts"].split():
            h = hashlittle((f + ext).encode())
            if h not in top:
                lst.append(f"# {ext}: not in archives")
                continue
            a, o, s = top[h]
            b = Bundle(handles, a, o, s)
            for name, off, size in con.execute("SELECT name, offset, size FROM bentry WHERE bundle = ?", (h if h < 2**31 else h,)):
                lst.append(f"{ext}\t{off}\t{size}\t{name}")
                if off == 0:
                    continue
                fn = name.replace("/", "__")
                if len(fn) > 120:   # Windows MAX_PATH
                    fn = "%08X_%s" % (hashlittle(name.encode()), fn[-80:])
                p = os.path.join(d, fn)
                if not os.path.exists(p):
                    open(p, "wb").write(b.read(off, size))
        open(os.path.join(d, "members.txt"), "w").write("\n".join(lst) + "\n")
        meta.append({k: l[k] for k in ("file", "exts", "source", "enabled", "pos_x", "pos_y", "pos_z", "min_x", "min_y", "min_z",
                                        "max_x", "max_y", "max_z", "idx_bridge_ends", "idx_havok", "idx_chaos", "idx_dyn_rigid",
                                        "near", "far")} | {"dir": base, "members": len(lst)})
        print(f"{base:32s} {len(lst):5d} members")
    json.dump(meta, open(os.path.join(OUT, "locations.json"), "w"), indent=1)


if __name__ == "__main__":
    main()
