"""Recover asset path names for the catalogue (asset_catalog.py) by mining the game's own data.

Usage (from workspace/): python tools/re/asset_names.py [<db>] [--max-mb N] [--derive-only]
  --derive-only: skip mining, only derive siblings (also from bundle inner names, after asset_bundles.py)

Sources, each candidate kept only if hashlittle(name) is an archive entry:
  1. path-like strings ([a-z0-9_./-]+ with a '/' and an extension) in every live RBM / ADF / RTPC / AAF / SARC / text file
     (AAF bundles are decompressed: 'AAF\\0', v1, "AVALANCHEARCHIVEFORMATISCOOL", total, block size, count, then per block
     u32 compressed, u32 uncompressed, u32 next-block offset, 'EWAM', deflate data; Gibbed CoolArchiveFile), plus the exe;
  2. partners of known names: .ddsc <-> .hmddsc, .rbm/.modelc/.lod siblings, .ee <-> .epe/.bl/.blo/.nl/.fl, *_mip variants;
repeated until no new names appear. Source column in the db: "mined" / "derived".
"""
import os
import re
import sqlite3
import struct
import sys
import zlib

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from asset_catalog import DEFAULT_DB, GAME, hashlittle, kind  # noqa: E402

PATH_RX = re.compile(rb"[A-Za-z0-9_\-./\\]{3,200}\.[A-Za-z0-9_]{1,16}")
MINE_KINDS = ("RBM", "ADF", "RTPC", "AAF", "SARC", "XML", "Scaleform", "DDS")
SIBLINGS = {".ddsc": [".hmddsc", ".atx1", ".atx2"], ".hmddsc": [".ddsc"], ".rbm": [".modelc", ".lod", ".pfx", ".hkx"],
            ".modelc": [".rbm", ".lod"], ".ee": [".epe", ".bl", ".blo", ".nl", ".fl", ".obc"], ".blo": [".ee", ".epe", ".obc"],
            ".bl": [".ee", ".nl", ".fl", ".obc", ".blo"], ".nl": [".fl", ".bl", ".obc"], ".fl": [".nl", ".bl", ".obc"],
            ".wavc": [".fsb", ".bnk"], ".streampatch": []}


def aaf_decompress(d):
    if d[:4] != b"AAF\0" or d[8:36] != b"AVALANCHEARCHIVEFORMATISCOOL":
        return d
    total, bsize, count = (int.from_bytes(d[o:o + 4], "little") for o in (36, 40, 44))
    out, p = [], 48
    for _ in range(count):
        csize, usize, nxt = (int.from_bytes(d[p + o:p + o + 4], "little") for o in (0, 4, 8))
        data = d[p + 16:p + 16 + csize]
        try:
            out.append(zlib.decompress(data, -15))
        except zlib.error:
            try:
                out.append(zlib.decompress(data))
            except zlib.error:
                break
        p += nxt
    return b"".join(out)


def aaf_compress(d, bsize=32 << 20, level=6):
    """Inverse of aaf_decompress, laid out like vanilla global/landmarks_gen.bl: 32 MB blocks of raw deflate, each record
    (u32 compressed, u32 uncompressed, u32 offset to the next record, 'EWAM', data) padded to 16 bytes."""
    blocks = []
    for o in range(0, len(d), bsize):
        c = zlib.compressobj(level, zlib.DEFLATED, -15)
        z = c.compress(d[o:o + bsize]) + c.flush()
        rec = len(z) + 16
        rec += -rec % 16
        blocks.append(struct.pack("<3I4s", len(z), len(d[o:o + bsize]), rec, b"EWAM") + z + bytes(rec - 16 - len(z)))
    head = b"AAF\0" + struct.pack("<I", 1) + b"AVALANCHEARCHIVEFORMATISCOOL" + struct.pack("<3I", len(d), bsize, len(blocks))
    return head + b"".join(blocks)


def candidates(blob):
    for m in PATH_RX.finditer(blob):
        s = m.group().replace(b"\\", b"/").lstrip(b"./")
        if b"/" in s:
            t = s.decode("latin-1")
            yield t
            if t != t.lower():
                yield t.lower()


def main(argv):
    db = next((a for a in argv if not a.startswith("--") and a.endswith(".db")), DEFAULT_DB)
    max_mb = float(argv[argv.index("--max-mb") + 1]) if "--max-mb" in argv else 64.0
    con = sqlite3.connect(db)
    known = {h for (h,) in con.execute("SELECT DISTINCT hash FROM entry")}
    names = {h: n for h, n in con.execute("SELECT hash, name FROM name")}
    print(f"start: {len(names)} named of {len(known)}")

    def add(nm, source, new):
        h = hashlittle(nm.encode("latin-1", "replace"))
        if h in known and h not in names:
            names[h] = nm
            new.append((h, nm, source))

    if "--derive-only" in argv:
        derive(con, names, add)
        return
    new = []
    exe = open(os.path.join(GAME, "JustCause3.exe"), "rb").read()
    for c in candidates(exe):
        add(c, "mined:exe", new)
    print(f"exe: +{len(new)}")
    live = con.execute("""SELECT e.hash, e.archive, e.offset, e.size, e.magic FROM entry e
                          JOIN (SELECT hash, MIN(prio) p FROM entry GROUP BY hash) w ON e.hash = w.hash AND e.prio = w.p""").fetchall()
    todo = [r for r in live if any(k in kind(r[4]) for k in MINE_KINDS) and r[3] <= max_mb * 2**20]
    print(f"mining {len(todo)} files ({sum(r[3] for r in todo) / 2**30:.1f} GiB)")
    handles = {}
    for i, (h, arc, off, size, magic) in enumerate(sorted(todo, key=lambda r: (r[1], r[2]))):
        f = handles.get(arc) or handles.setdefault(arc, open(os.path.join(GAME, arc[:-4] + ".arc"), "rb"))
        f.seek(off)
        blob = aaf_decompress(f.read(size))
        for c in candidates(blob):
            add(c, "mined", new)
        if i % 5000 == 0:
            print(f"  {i}/{len(todo)}: +{len(new)}", flush=True)
            con.executemany("INSERT OR IGNORE INTO name VALUES (?,?,?)", new)
            con.commit()
            new = []
    con.executemany("INSERT OR IGNORE INTO name VALUES (?,?,?)", new)
    con.commit()
    derive(con, names, add)


def derive(con, names, add):
    """Sibling names of known names (and of bundle inner names, if the bentry table exists), to a fixpoint."""
    seeds = dict(names)
    if con.execute("SELECT name FROM sqlite_master WHERE name='bentry'").fetchone():
        seeds.update({h: n for h, n in con.execute("SELECT DISTINCT name_hash, name FROM bentry")})
    while True:
        new = []
        for h, nm in list(seeds.items()):
            base, ext = os.path.splitext(nm)
            for e in SIBLINGS.get(ext.lower(), []):
                add(base + e, "derived", new)
        con.executemany("INSERT OR IGNORE INTO name VALUES (?,?,?)", new)
        con.commit()
        seeds.update({h: n for h, n, _ in new})
        print(f"derived: +{len(new)}")
        if not new:
            break
    known = con.execute("SELECT COUNT(DISTINCT hash) FROM entry").fetchone()[0]
    print(f"end: {len(names)} named of {known} ({len(names) / known:.1%})")


if __name__ == "__main__":
    main(sys.argv[1:])
