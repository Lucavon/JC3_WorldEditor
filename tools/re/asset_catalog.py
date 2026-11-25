"""Asset catalogue: every file in every archive the game mounts, with names where known (level-editor research,
docs/asset-pipeline.md).

Usage (from workspace/):
  python tools/re/asset_catalog.py build [<db>]        index all .tab/.arc (base, patch, DLC) + sniff 16 magic bytes per file
  python tools/re/asset_catalog.py names <db> <file>... add candidate names (one path per line; kept if the hash is in the db)
  python tools/re/asset_catalog.py stats [<db>]        coverage by magic / archive group
  python tools/re/asset_catalog.py find <db> <regex>   named files matching a regex, with the archive that wins
  python tools/re/asset_catalog.py extract <db> <path>... <out_dir>   copy files (live copy) by path

Database (SQLite, default build/assets.db):
  entry(hash, archive, offset, size, magic, prio)   one row per archive entry; prio = VFS mount priority, lowest wins
                                                    (docs/setup.md "Mount priorities": DLC 2000 - i, patch 3001, base 3002)
  name(hash, name, source)                          hashlittle(name) == hash
The archive table format: 'TAB\\0', u16 2, u16 1, u32 alignment 0x800, then (u32 hashlittle(path), u32 offset, u32 size)
entries into the .arc (Gibbed ArchiveTableFile). Gibbed's filelists are the first name source.
"""
import glob
import os
import re
import sqlite3
import struct
import sys

WS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..")
GAME = os.path.join(WS, "..")
FILELISTS = os.path.join(WS, "community-tools-src", "bin", "projects", "Just Cause 3", "files")
DEFAULT_DB = os.path.join(WS, "build", "assets.db")


def rot(x, k):
    return ((x << k) | (x >> (32 - k))) & 0xffffffff


def hashlittle(data, initval=0):
    """Bob Jenkins lookup3 hashlittle (the engine's path/property hash)."""
    M = 0xffffffff
    length = len(data)
    a = b = c = (0xdeadbeef + length + initval) & M
    i = 0
    while length > 12:
        a = (a + int.from_bytes(data[i:i + 4], "little")) & M
        b = (b + int.from_bytes(data[i + 4:i + 8], "little")) & M
        c = (c + int.from_bytes(data[i + 8:i + 12], "little")) & M
        a = (a - c) & M; a ^= rot(c, 4); c = (c + b) & M
        b = (b - a) & M; b ^= rot(a, 6); a = (a + c) & M
        c = (c - b) & M; c ^= rot(b, 8); b = (b + a) & M
        a = (a - c) & M; a ^= rot(c, 16); c = (c + b) & M
        b = (b - a) & M; b ^= rot(a, 19); a = (a + c) & M
        c = (c - b) & M; c ^= rot(b, 4); b = (b + a) & M
        length -= 12
        i += 12
    if length == 0:
        return c
    tail = data[i:] + b"\0" * 12
    a = (a + int.from_bytes(tail[0:4], "little")) & M
    b = (b + int.from_bytes(tail[4:8], "little")) & M
    c = (c + int.from_bytes(tail[8:12], "little")) & M
    c ^= b; c = (c - rot(b, 14)) & M; a ^= c; a = (a - rot(c, 11)) & M; b ^= a; b = (b - rot(a, 25)) & M
    c ^= b; c = (c - rot(b, 16)) & M; a ^= c; a = (a - rot(c, 4)) & M; b ^= a; b = (b - rot(a, 14)) & M
    c ^= b; c = (c - rot(b, 24)) & M
    return c


assert hashlittle(b"") == 0xdeadbeef


def archives():
    """(tab path relative to the game root, priority). DLC order = sorted folder names (ProcessDLC's index is not traced)."""
    out = []
    dd = os.path.join(GAME, "dlc_win64")
    dlcs = sorted(d for d in os.listdir(dd) if os.path.isdir(os.path.join(dd, d))) if os.path.isdir(dd) else []
    for i, d in enumerate(dlcs):
        for t in sorted(glob.glob(os.path.join(GAME, "dlc_win64", d, "**", "*.tab"), recursive=True)):
            out.append((os.path.relpath(t, GAME), 2000 - i))
    for t in sorted(glob.glob(os.path.join(GAME, "patch_win64", "*.tab"))):
        out.append((os.path.relpath(t, GAME), 3001))
    for t in sorted(glob.glob(os.path.join(GAME, "archives_win64", "*.tab"))):
        out.append((os.path.relpath(t, GAME), 3002))
    return out


def read_tab(path):
    d = open(path, "rb").read()
    magic, v1, v2, align = struct.unpack_from("<IHHI", d, 0)
    assert magic == 0x00424154 and (v1, v2, align) == (2, 1, 0x800), path
    n = (len(d) - 12) // 12
    return [struct.unpack_from("<III", d, 12 + 12 * k) for k in range(n)]


def build(db):
    if os.path.exists(db):
        os.remove(db)
    con = sqlite3.connect(db)
    con.executescript("""
        CREATE TABLE entry(hash INTEGER, archive TEXT, offset INTEGER, size INTEGER, magic BLOB, prio INTEGER);
        CREATE TABLE name(hash INTEGER PRIMARY KEY, name TEXT, source TEXT);
    """)
    for tab, prio in archives():
        arc = os.path.join(GAME, tab[:-4] + ".arc")
        ents = read_tab(os.path.join(GAME, tab))
        rows = []
        with open(arc, "rb") as f:
            for h, off, size in sorted(ents, key=lambda e: e[1]):
                f.seek(off)
                rows.append((h, tab.replace("\\", "/"), off, size, f.read(min(16, size)), prio))
        con.executemany("INSERT INTO entry VALUES (?,?,?,?,?,?)", rows)
        print(f"{tab}: {len(rows)} entries")
    con.execute("CREATE INDEX entry_hash ON entry(hash)")
    con.commit()
    n = 0
    for fl in glob.glob(os.path.join(FILELISTS, "**", "*.filelist"), recursive=True):
        n += add_names(con, (l.strip() for l in open(fl, encoding="utf-8", errors="replace") if l.strip() and not l.startswith(";")),
                       "gibbed:" + os.path.relpath(fl, FILELISTS).replace("\\", "/"))
    con.commit()
    print(f"names from Gibbed filelists: {n}")
    return con


def filelist_names(db=DEFAULT_DB):
    """Every path of the Gibbed filelists: the files themselves when community-tools-src/bin is there, else the names the catalogue
    took from them (source "gibbed:...": the same set minus paths no archive holds; a PC set up by tools/editor/setup_vanilla.py
    has no filelists)."""
    fls = glob.glob(os.path.join(FILELISTS, "**", "*.filelist"), recursive=True)
    if fls:
        for fl in fls:
            for line in open(fl, encoding="latin-1"):
                yield line.strip()
    elif os.path.exists(db):
        yield from (n for (n,) in sqlite3.connect(db).execute("SELECT name FROM name WHERE source LIKE 'gibbed:%'"))


def add_names(con, names, source):
    known = {h for (h,) in con.execute("SELECT DISTINCT hash FROM entry")} if not hasattr(con, "_known") else con._known
    added = 0
    rows = []
    for nm in names:
        nm = nm.replace("\\", "/")
        h = hashlittle(nm.encode("latin-1", "replace"))
        if h in known:
            rows.append((h, nm, source))
    before = con.execute("SELECT COUNT(*) FROM name").fetchone()[0]
    con.executemany("INSERT OR IGNORE INTO name VALUES (?,?,?)", rows)
    added = con.execute("SELECT COUNT(*) FROM name").fetchone()[0] - before
    return added


MAGICS = [(b"AAF\0", "AAF (compressed bundle: .ee/.blo/.bl/.nl/.flo/.epe...)"), (b"\x04\0\0\0SARC", "SARC (small archive)"),
          (b" FDA", "ADF"), (b"RTPC", "RTPC (property container)"), (b"AVTX", "AVTX texture (.ddsc)"), (b"DDS ", "DDS"),
          (b"BKHD", "Wwise bank"), (b"RIFF", "RIFF (wav/wem)"), (b"FSB5", "FMOD bank"), (b"BIKi", "Bink"), (b"KB2", "Bink 2"),
          (b"\x57\xe0\xe0\x57", "Havok packfile (.hkx/.pfx/.navmeshc)"), (b"FEV1", "FMOD event"), (b"\x05\0\0\0RBMDL", "RBM model (.rbm)"),
          (b"<", "XML/text"), (b"\x89PNG", "PNG"), (b"GFX", "Scaleform GFX"), (b"CFX", "Scaleform CFX"), (b"FWS", "SWF")]


def kind(m):
    m = bytes(m)
    for k, nm in MAGICS:
        if m.startswith(k) or m[4:].startswith(k[4:]) and k.startswith(b"\x04\0\0\0") and m[:4] == k[:4]:
            return nm
    if m[4:9] == b"RBMDL":
        return "RBM model (.rbm)"
    if len(m) >= 8 and m[4:8] == b"SARC":
        return "SARC (small archive)"
    return "other " + m[:4].hex()


def stats(con):
    total = con.execute("SELECT COUNT(DISTINCT hash) FROM entry").fetchone()[0]
    named = con.execute("SELECT COUNT(*) FROM name").fetchone()[0]
    nent = con.execute("SELECT COUNT(*) FROM entry").fetchone()[0]
    size = con.execute("SELECT SUM(size) FROM entry").fetchone()[0]
    print(f"entries {nent}, distinct paths {total}, named {named} ({named / total:.1%}), {size / 2**30:.1f} GiB")
    # the live copy of each hash = lowest prio
    rows = con.execute("""SELECT e.hash, e.magic, e.size, e.archive, n.name FROM entry e
                          JOIN (SELECT hash, MIN(prio) p FROM entry GROUP BY hash) w ON e.hash = w.hash AND e.prio = w.p
                          LEFT JOIN name n ON n.hash = e.hash""").fetchall()
    by = {}
    for h, m, sz, arc, nm in rows:
        k = kind(m)
        c = by.setdefault(k, [0, 0, 0])
        c[0] += 1; c[1] += nm is not None; c[2] += sz
    print(f"{'kind':55s} {'files':>7s} {'named':>7s} {'GiB':>6s}")
    for k, (n, nn, sz) in sorted(by.items(), key=lambda t: -t[1][0]):
        print(f"{k:55s} {n:7d} {nn / n:7.1%} {sz / 2**30:6.2f}")
    # overrides: hashes in more than one archive group
    multi = con.execute("SELECT COUNT(*) FROM (SELECT hash FROM entry GROUP BY hash HAVING COUNT(DISTINCT prio) > 1)").fetchone()[0]
    print(f"paths shipped by more than one archive group (patch/DLC overrides): {multi}")
    ext = {}
    for (nm,) in con.execute("SELECT name FROM name"):
        e = os.path.splitext(nm)[1].lower() or "(none)"
        ext[e] = ext.get(e, 0) + 1
    print("named files by extension:", ", ".join(f"{e} {n}" for e, n in sorted(ext.items(), key=lambda t: -t[1])[:40]))


def main(argv):
    cmd = argv[0] if argv else ""
    db = argv[1] if len(argv) > 1 else DEFAULT_DB
    if cmd == "build":
        os.makedirs(os.path.dirname(db), exist_ok=True)
        stats(build(db))
    elif cmd == "names":
        con = sqlite3.connect(db)
        n = 0
        for f in argv[2:]:
            n += add_names(con, (l.strip() for l in open(f, encoding="utf-8", errors="replace") if l.strip()), os.path.basename(f))
        con.commit()
        print(f"added {n} names")
    elif cmd == "stats":
        stats(sqlite3.connect(db))
    elif cmd == "find":
        con = sqlite3.connect(db)
        rx = re.compile(argv[2])
        for h, nm in con.execute("SELECT hash, name FROM name"):
            if rx.search(nm):
                arc, sz = con.execute("SELECT archive, size FROM entry WHERE hash=? ORDER BY prio LIMIT 1", (h,)).fetchone()
                print(f"{h:08x} {sz:10d} {arc:45s} {nm}")
    elif cmd == "extract":
        con = sqlite3.connect(db)
        out = argv[-1]
        for nm in argv[2:-1]:
            row = con.execute("SELECT archive, offset, size FROM entry WHERE hash=? ORDER BY prio LIMIT 1",
                              (hashlittle(nm.encode()),)).fetchone()
            if not row:
                print(f"{nm}: not in any archive")
                continue
            arc, off, size = row
            with open(os.path.join(GAME, arc[:-4] + ".arc"), "rb") as f:
                f.seek(off)
                data = f.read(size)
            dst = os.path.join(out, nm)
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            open(dst, "wb").write(data)
            print(f"{nm}: {size} B from {arc}")
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except (BrokenPipeError, OSError) as e:          # `find ... | head` closes stdout early
        if not isinstance(e, BrokenPipeError) and getattr(e, "errno", None) != 22:
            raise
