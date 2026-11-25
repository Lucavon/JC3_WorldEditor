"""Which vanilla locations hold a model's static collision, so `collision: vanilla` needs no hand-typed location (issue #13).

Usage (from workspace/):
  python tools/re/vanilla_collision_index.py ensure            make build/cache/vanilla_collision.json if missing or older than build/assets.db
  python tools/re/vanilla_collision_index.py                   regenerate it now
  python tools/re/vanilla_collision_index.py find <model.lod>  the locations that have the model's collision, best first

A location's .pfic names its static pieces "<model>_col.pfxc" (no such file exists; the shape is the matching instance of the location's .pfs,
docs/asset-pipeline.md 6d). The scan reads every vanilla .pfic of a location that also has a .pfs, through bentry offsets (r5_bundle inflates only
the blocks that hold the member). Output (generated, never in git): {"format": 1, "db": [size, mtime of assets.db], "locations": [path, ...],
"pieces": {"<model>_col.pfxc": [index into locations, ...]}}; a piece's locations are base game before DLC, then sorted by path.
"""
import json
import os
import sqlite3
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from asset_catalog import hashlittle  # noqa: E402
from location_clone import DB, pfic_parse  # noqa: E402
from r5_bundle import Bundle  # noqa: E402
import r5_census  # noqa: E402

OUT = os.path.join(os.path.dirname(DB), "cache", "vanilla_collision.json")
_loaded = None


def _db_key():
    st = os.stat(DB)
    return [st.st_size, int(st.st_mtime)]


def _rank(path):
    return (path.startswith("dlc/"), path)


def build():
    t0 = time.time()
    con = sqlite3.connect(DB)
    top = r5_census.live_map(con)
    with_pfs = {n[:-4] for (n,) in con.execute("SELECT name FROM bentry WHERE name LIKE '%.pfs'")}
    handles, pieces, errors = {}, {}, []
    rows = con.execute("SELECT bundle, name, offset, size FROM bentry WHERE name LIKE '%.pfic'").fetchall()
    rows = sorted((r for r in rows if r[1][:-5] in with_pfs and r[0] == hashlittle((r[1][:-5] + ".nl").encode("latin-1")) and r[0] in top),
                  key=lambda r: _rank(r[1]))
    locations = [r[1][:-5] for r in rows]
    for i, (bundle, name, off, size) in enumerate(rows):
        try:
            a, o, s = top[bundle]
            for piece in {e[1] for e in pfic_parse(Bundle(handles, a, o, s).read(off, size))["ents"]}:
                pieces.setdefault(piece, []).append(i)
        except (AssertionError, OSError, ValueError, IndexError) as e:
            errors.append((name, repr(e)))
    if errors:
        print("  %d .pfic not read, e.g. %s" % (len(errors), errors[:2]))
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    tmp = "%s.%d.tmp" % (OUT, os.getpid())
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        json.dump({"format": 1, "db": _db_key(), "locations": locations, "pieces": pieces}, f, separators=(",", ":"))
    os.replace(tmp, OUT)
    print("%s: %d pieces in %d locations, %.0f s" % (OUT, len(pieces), len(locations), time.time() - t0))


def _index():
    global _loaded
    if _loaded is None:
        try:
            doc = json.load(open(OUT, encoding="utf-8"))
        except (OSError, ValueError):
            doc = None
        if doc is None or doc.get("db") != _db_key():
            build()
            doc = json.load(open(OUT, encoding="utf-8"))
        _loaded = doc
    return _loaded


def locations(lod):
    """The vanilla locations that have the collision of the model `lod` (".lod" path), best first; [] = the game has none."""
    doc = _index()
    return [doc["locations"][i] for i in doc["pieces"].get(lod[:-4] + "_col.pfxc", [])]


def resolve(ob):
    """Settle `collision: vanilla` of a spec object (in place): a missing "collision_from", or one that does not have this model's collision, becomes
    the best location that does; a model the game has no static collision for gets generated collision ("decomp") instead. Other objects
    and a location that is right stay untouched (their bytes do not change). Returns the warning to show, or None."""
    if ob.get("collision") != "vanilla":
        return None
    named, found = ob.get("collision_from"), locations(ob["asset"])
    if named and named in found:
        return None
    if found:
        ob["collision_from"] = found[0]
        return "%s has no collision for this model: using %s" % (named, found[0]) if named else None
    ob.pop("collision_from", None)
    ob["collision"] = "decomp"
    return "the game has no ready-made collision for %s: generated collision used instead" % ob["asset"].rsplit("/", 1)[1]


def main(argv):
    if argv and argv[0] == "ensure":
        _index()
    elif len(argv) == 2 and argv[0] == "find":
        for p in locations(argv[1]):
            print(p)
    elif not argv:
        build()
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
