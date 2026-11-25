"""Write a game archive pair <stem>.tab + <stem>.arc (the format the game's VFS mounts: patch_win64, archives_win64, dlc_win64/*).

  .tab  'TAB\\0', u16 2, u16 1, u32 alignment 0x800, then per file (u32 hashlittle(path), u32 offset, u32 size), in file order
        (the loader sorts them itself: VfsArchiveOpenArchive 0x14118d340, VfsArchiveTabEntrySortPred)
  .arc  the files back to back, each starting on a 0x800 boundary, padded with ASCII '0' (0x30, as the game's own archives),
        the whole file padded to 0x800

A mount loads game0, game1, ... until the first missing number (VfsArchiveMount 0x14118d7a0) and a lookup searches them from the
highest number down (VfsArchiveSearchEntry 0x14118ccc0): the next free gameN in a folder overrides every earlier one. That is how a
file a DLC ships can be replaced without the mod DLL (docs/map-packages.md "Terrain shadows without the DLL").

  python tools/re/tab_archive.py pack <src_dir> <out_dir> [--index N]     every file under src_dir, stored under its relative path,
                                                                        as out_dir/game<N>.tab/.arc (default N = 0); read back and checked
  python tools/re/tab_archive.py selftest <folder with gameN.tab/.arc> N     rebuild that pair from its own entries, byte for byte
  python tools/re/tab_archive.py list <stem.tab>
"""
import os
import struct
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from asset_catalog import hashlittle, read_tab  # noqa: E402

ALIGN = 0x800
PAD = b"0"                      # the filler byte of every vanilla archive (byte-identical rebuild of dlc_win64 game archives)


def path_hash(path):
    return hashlittle(path.replace("\\", "/").lower().encode("latin-1"))


def rows(tab):
    """[(hash, offset, size)] of a .tab's bytes; ValueError unless it is a 'TAB\\0' 2.1 table with 0x800 alignment the game opens."""
    if len(tab) < 12 or (len(tab) - 12) % 12:
        raise ValueError("not a table: %d bytes" % len(tab))
    magic, v1, v2, align = struct.unpack_from("<4sHHI", tab, 0)
    if (magic, v1, v2, align) != (b"TAB\0", 2, 1, ALIGN):
        raise ValueError("header %r %d.%d %#x" % (magic, v1, v2, align))
    return [struct.unpack_from("<III", tab, 12 + 12 * k) for k in range((len(tab) - 12) // 12)]


def write(stem, files):
    """files = [(path or u32 hash, bytes or a file path)] in archive order. Writes <stem>.tab / <stem>.arc through .partial names.
    Returns [(hash, offset, size)]."""
    rows, off = [], 0
    arc_tmp, tab_tmp = stem + ".arc.partial", stem + ".tab.partial"
    with open(arc_tmp, "wb") as arc:
        for name, data in files:
            h = name if isinstance(name, int) else path_hash(name)
            if not isinstance(data, (bytes, bytearray)):
                with open(data, "rb") as f:
                    data = f.read()
            pad = (-off) % ALIGN
            arc.write(PAD * pad)
            off += pad
            arc.write(data)
            rows.append((h, off, len(data)))
            off += len(data)
        arc.write(PAD * ((-off) % ALIGN))
    with open(tab_tmp, "wb") as tab:
        tab.write(struct.pack("<4sHHI", b"TAB\0", 2, 1, ALIGN) + b"".join(struct.pack("<III", *r) for r in rows))
    os.replace(arc_tmp, stem + ".arc")
    os.replace(tab_tmp, stem + ".tab")
    return rows


def pack(src_dir, out_dir, index=0):
    """Every file under src_dir as out_dir/game<index>.tab/.arc, stored under its relative path; read back and compared. Returns the
    paths in archive order. Raises ValueError when two paths share a hash."""
    paths = sorted(os.path.relpath(os.path.join(d, n), src_dir).replace("\\", "/") for d, _, ns in os.walk(src_dir) for n in ns)
    hashes = [path_hash(p) for p in paths]
    if len(set(hashes)) != len(hashes):
        raise ValueError("two paths share a hash")
    os.makedirs(out_dir, exist_ok=True)
    stem = os.path.join(out_dir, "game%d" % index)
    write(stem, [(p, os.path.join(src_dir, *p.split("/"))) for p in paths])
    got = {h: (o, s) for h, o, s in read_tab(stem + ".tab")}
    with open(stem + ".arc", "rb") as arc:
        for p, h in zip(paths, hashes):
            arc.seek(got[h][0])
            with open(os.path.join(src_dir, *p.split("/")), "rb") as f:
                if arc.read(got[h][1]) != f.read():
                    raise ValueError("%s does not read back" % p)
    return paths


def selftest(folder, n, scratch):
    """Rebuild <folder>/game<n> from its own entries into scratch; True when both files are byte-identical."""
    src = os.path.join(folder, "game%d" % n)
    rows = read_tab(src + ".tab")
    with open(src + ".arc", "rb") as f:
        blob = f.read()
    order = sorted(range(len(rows)), key=lambda i: rows[i][1])          # data order = offset order
    files = [(rows[i][0], blob[rows[i][1]:rows[i][1] + rows[i][2]]) for i in order]
    os.makedirs(scratch, exist_ok=True)
    out = os.path.join(scratch, "game%d" % n)
    got = write(out, files)
    by_hash = {h: (o, s) for h, o, s in got}
    tab_same = [(h, *by_hash[h]) for h, _, _ in rows] == rows             # same rows; the file order of the .tab may differ
    arc_same = open(out + ".arc", "rb").read() == blob
    return tab_same, arc_same, len(rows)


if __name__ == "__main__":
    a = sys.argv[1:]
    if a[:1] == ["pack"] and len(a) >= 3:
        got = pack(a[1], a[2], int(a[a.index("--index") + 1]) if "--index" in a else 0)
        print("%d files -> %s, read back identical" % (len(got), a[2]))
    elif a[:1] == ["selftest"] and len(a) >= 3:
        print(selftest(a[1], int(a[2]), a[3] if len(a) > 3 else os.path.join(os.environ.get("TEMP", "."), "tab_selftest")))
    elif a[:1] == ["list"] and len(a) == 2:
        for h, o, s in read_tab(a[1]):
            print("%08X %10d %10d" % (h, o, s))
    else:
        sys.exit(__doc__)
