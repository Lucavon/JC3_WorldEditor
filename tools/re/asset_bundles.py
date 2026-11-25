"""Index the contents of every bundle (AAF/SARC: .ee .blo .bl .nl .fl .epe ...) into the asset catalogue.

Usage (from workspace/): python tools/re/asset_bundles.py [<db>]

Most environment models, their textures and collision exist only inside location/entity bundles (e.g. the guard rail
models/jc_environments/structures/infrastructure/guard_rail_a/guard_rail_a_4m.lod is not a top-level archive entry; it sits
in bridge_harbor_02.nl and again in mm220_bridge_harbor_02.nl), so an editor's asset list has to come from here.

Adds to the db (asset_catalog.py):
  bentry(bundle, name, name_hash, offset, size, sha1)   bundle = hashlittle of the bundle's path (live copy only);
                                                         offset 0 = a reference, not embedded data
  name rows for every inner name (source "bundle")
SARC v2: u32 4, 'SARC', u32 2, u32 index size, then per entry u32 name length (padded to 4), name, u32 offset, u32 size
(Gibbed SmallArchiveFile); offsets are absolute in the decompressed bundle.
"""
import hashlib
import os
import sqlite3
import struct
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from asset_catalog import DEFAULT_DB, GAME, hashlittle, kind  # noqa: E402
from asset_names import aaf_decompress  # noqa: E402


def sarc_entries(d):
    if len(d) < 16 or d[4:8] != b"SARC":
        return None
    isz = struct.unpack_from("<I", d, 12)[0]
    p, end, out = 16, 16 + isz, []
    while end - p > 15:
        n = struct.unpack_from("<I", d, p)[0]
        if n > 256:
            break
        name = d[p + 4:p + 4 + n].split(b"\0")[0].decode("latin-1")
        off, size = struct.unpack_from("<II", d, p + 4 + n)
        out.append((name, off, size))
        p += 12 + n
    return out


def main(argv):
    db = argv[0] if argv else DEFAULT_DB
    con = sqlite3.connect(db)
    con.executescript("DROP TABLE IF EXISTS bentry; CREATE TABLE bentry(bundle INTEGER, name TEXT, name_hash INTEGER, "
                      "offset INTEGER, size INTEGER, sha1 TEXT);")
    known = {h for (h,) in con.execute("SELECT DISTINCT hash FROM entry")}
    live = con.execute("""SELECT e.hash, e.archive, e.offset, e.size, e.magic FROM entry e
                          JOIN (SELECT hash, MIN(prio) p FROM entry GROUP BY hash) w ON e.hash = w.hash AND e.prio = w.p""").fetchall()
    todo = [r for r in live if kind(r[4]).startswith(("AAF", "SARC"))]
    print(f"{len(todo)} bundles, {sum(r[3] for r in todo) / 2**30:.1f} GiB")
    handles, rows, names, nb, bad = {}, [], [], 0, 0
    for i, (h, arc, off, size, magic) in enumerate(sorted(todo, key=lambda r: (r[1], r[2]))):
        f = handles.get(arc) or handles.setdefault(arc, open(os.path.join(GAME, arc[:-4] + ".arc"), "rb"))
        f.seek(off)
        d = aaf_decompress(f.read(size))
        ents = sarc_entries(d)
        if ents is None:
            bad += 1
            continue
        nb += 1
        for name, eo, es in ents:
            nh = hashlittle(name.encode("latin-1"))
            sha = hashlib.sha1(d[eo:eo + es]).hexdigest() if eo else ""
            rows.append((h, name, nh, eo, es, sha))
            names.append((nh, name, "bundle"))
        if len(rows) > 50000 or i == len(todo) - 1:
            con.executemany("INSERT INTO bentry VALUES (?,?,?,?,?,?)", rows)
            con.executemany("INSERT OR IGNORE INTO name VALUES (?,?,?)", [n for n in names if n[0] in known])
            con.commit()
            rows, names = [], []
            print(f"  {i + 1}/{len(todo)} bundles", flush=True)
    con.execute("CREATE INDEX IF NOT EXISTS bentry_name ON bentry(name_hash)")
    con.commit()
    tot, emb, uniq_names, uniq_data = con.execute(
        "SELECT COUNT(*), SUM(offset != 0), COUNT(DISTINCT name_hash), COUNT(DISTINCT sha1) FROM bentry").fetchone()
    bytes_all, = con.execute("SELECT SUM(size) FROM bentry WHERE offset != 0").fetchone()
    bytes_uniq, = con.execute("SELECT SUM(s) FROM (SELECT MAX(size) s FROM bentry WHERE offset != 0 GROUP BY sha1)").fetchone()
    print(f"bundles read {nb} (not SARC: {bad}); entries {tot}, embedded {emb}, distinct inner names {uniq_names}, "
          f"distinct contents {uniq_data}; embedded bytes {bytes_all / 2**30:.2f} GiB, unique {bytes_uniq / 2**30:.2f} GiB")


if __name__ == "__main__":
    main(sys.argv[1:])
