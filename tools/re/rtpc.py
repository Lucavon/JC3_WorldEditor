"""RTPC property containers (.blo, .epe, ...): exact reader and a writer that rebuilds vanilla files byte for byte.

Usage (from workspace/):
  python tools/re/rtpc.py selftest <file.blo|dir> ...      parse + rebuild, compare bytes
  python tools/re/rtpc.py dump <file.blo> [depth]           tree with names from ghidra-projects/out/hashdict.tsv

Layout (Gibbed PropertyContainerFile + the vanilla writer's own placement, worked out on vanilla files; see LAYOUT below):
  'RTPC', u32 1, root node header (u32 name hash, u32 data offset, u16 property count, u16 child count).
  A node's data block: count x 9-byte properties (u32 name hash, 4 bytes inline value or file offset, u8 type), padded to 4,
  then count x 12-byte child node headers. Types: 0 unassigned, 1 int, 2 float, 3 string (NUL-terminated), 4/5/6 vec2/3/4,
  8 mat4x4, 9 int list (u32 count + i32s), 10 float list, 11 byte list, 13 objectid (2 x u32), 14 events (u32 count + pairs).
"""
import os
import struct
import sys

PRIM = (0, 1, 2)
ALIGN = {3: 1, 4: 4, 5: 4, 6: 16, 8: 16, 9: 4, 10: 4, 11: 4, 13: 4, 14: 4}


class Node:
    __slots__ = ("name", "props", "children")

    def __init__(self, name=0, props=None, children=None):
        self.name = name
        self.props = props if props is not None else []      # [(hash, type, value)] in file order
        self.children = children if children is not None else []

    def get(self, h, default=None):
        for k, t, v in self.props:
            if k == h:
                return v
        return default

    def set(self, h, v, t=None):
        for i, (k, tt, _) in enumerate(self.props):
            if k == h:
                self.props[i] = (k, tt if t is None else t, v)
                return
        raise KeyError("%08X" % h)


def _value(d, t, raw):
    if t in PRIM:
        return raw
    off = struct.unpack("<I", raw)[0]
    if t == 3:
        return d[off:d.index(b"\0", off)]
    if t in (4, 5, 6, 8):
        n = {4: 2, 5: 3, 6: 4, 8: 16}[t]
        return d[off:off + 4 * n]
    if t in (9, 10, 14):
        n = struct.unpack_from("<I", d, off)[0]
        return d[off:off + 4 + n * (8 if t == 14 else 4)]
    if t == 11:
        n = struct.unpack_from("<I", d, off)[0]
        return d[off:off + 4 + n]
    if t == 13:
        return d[off:off + 8]
    raise ValueError("type %d" % t)


def parse(d):
    """-> (root Node, layout info). Values are raw bytes (inline 4 bytes for primitives, the data block otherwise)."""
    assert d[:4] == b"RTPC" and struct.unpack_from("<I", d, 4)[0] == 1, d[:8]

    def node(off):
        name, data, np_, nc = struct.unpack_from("<IIHH", d, off)
        n = Node(name)
        for i in range(np_):
            h, raw, t = struct.unpack_from("<I4sB", d, data + 9 * i)
            n.props.append((h, t, _value(d, t, raw)))
        c = (data + 9 * np_ + 3) & ~3
        n.children = [node(c + 12 * i) for i in range(nc)]
        return n
    return node(8)


# ---------------------------------------------------------------- writer
def build(root):
    """Vanilla placement: depth-first pre-order over nodes; each node = its property table, padding to 4 with 0x50 ('P'),
    its child headers, then its out-of-line values in property order (matrices aligned to 16, the rest to 4, padding 'P');
    a string equal to one written earlier in the file is shared, other values never are."""
    out = bytearray(b"RTPC" + struct.pack("<I", 1) + bytes(12))
    strings = {}

    def node(hdr, n):
        out.extend(b"P" * (-len(out) % 4))
        data = len(out)
        struct.pack_into("<IIHH", out, hdr, n.name, data, len(n.props), len(n.children))
        out.extend(bytes(9 * len(n.props)))
        out.extend(b"P" * (-len(out) % 4))
        child = len(out)
        out.extend(bytes(12 * len(n.children)))
        for i, (h, t, v) in enumerate(n.props):
            if t in PRIM:
                raw = v
            else:
                if t == 3 and v in strings:
                    off = strings[v]
                else:
                    out.extend(b"P" * (-len(out) % ALIGN[t]))
                    off = len(out)
                    out.extend(v + (b"\0" if t == 3 else b""))
                    if t == 3:
                        strings[v] = off
                raw = struct.pack("<I", off)
            struct.pack_into("<I4sB", out, data + 9 * i, h, raw, t)
        for i, c in enumerate(n.children):
            node(child + 12 * i, c)
    node(8, root)
    return bytes(out)


# ---------------------------------------------------------------- helpers
def walk(n, depth=0):
    yield n, depth
    for c in n.children:
        yield from walk(c, depth + 1)


def selftest(paths):
    files = []
    for p in paths:
        if os.path.isdir(p):
            for dp, _, fs in os.walk(p):
                files += [os.path.join(dp, f) for f in fs if f.endswith((".blo", ".epe"))]
        else:
            files.append(p)
    ok = 0
    for f in files:
        d = open(f, "rb").read()
        b = build(parse(d))
        if b == d:
            ok += 1
        else:
            i = next((i for i in range(min(len(b), len(d))) if b[i] != d[i]), min(len(b), len(d)))
            print(f"DIFF {f}: {len(d)} vs {len(b)} bytes, first difference at 0x{i:x}")
    print(f"{ok}/{len(files)} identical")
    return ok == len(files)


_NAMES = None
HASHDICT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "ghidra-projects", "out", "hashdict.tsv")


def names_of(hashes):
    """{hash: name} of just these hashes, as names() gives them (the first line of a hash wins): one numpy pass over the dictionary, not 2.6 M Python strings."""
    import numpy as np
    out = {}
    if not hashes or not os.path.exists(HASHDICT):
        return out
    d = np.fromfile(HASHDICT, np.uint8)
    digit = np.full(256, 16, np.uint32)                # 16 = not a hex digit
    for chars, first in ((b"0123456789", 0), (b"abcdef", 10), (b"ABCDEF", 10)):
        digit[np.frombuffer(chars, np.uint8)] = np.arange(first, first + len(chars))
    ends = np.append(np.flatnonzero(d == 10), d.size)
    starts = np.append(0, ends[:-1] + 1)
    tabbed = (starts + 8 < ends) & (d[np.minimum(starts + 8, d.size - 1)] == 9)
    starts, ends = starts[tabbed], ends[tabbed]
    value, bad = np.zeros(starts.size, np.uint32), np.zeros(starts.size, bool)
    for i in range(8):
        x = digit[d[starts + i]]
        bad |= x == 16
        value = (value << 4) | x
    for i in np.flatnonzero(np.isin(value, np.fromiter(hashes, np.uint32)) & ~bad):
        out.setdefault(int(value[i]), bytes(d[starts[i] + 9:ends[i]]).rstrip(b"\r").decode("utf-8", "replace"))
    return out


def names():
    """hash -> name from ghidra-projects/out/hashdict.tsv (2.6 M candidates; loaded once)."""
    global _NAMES
    if _NAMES is None:
        _NAMES = {}
        p = HASHDICT
        if os.path.exists(p):
            for line in open(p, encoding="utf-8", errors="replace"):
                h, _, n = line.rstrip("\n").partition("\t")
                if len(h) == 8:
                    _NAMES.setdefault(int(h, 16), n)
    return _NAMES


def fmt(t, v):
    if t == 1:
        return str(struct.unpack("<i", v)[0])
    if t == 2:
        return "%g" % struct.unpack("<f", v)[0]
    if t == 3:
        return repr(v.decode("latin-1"))
    if t in (4, 5, 6, 8):
        return ",".join("%g" % x for x in struct.unpack("<%df" % (len(v) // 4), v))
    if t in (9, 10):
        n = struct.unpack_from("<I", v)[0]
        return "[" + ",".join(("%d" if t == 9 else "%g") % x for x in struct.unpack_from("<%d%s" % (n, "i" if t == 9 else "f"), v, 4)) + "]"
    if t == 13:
        return "%08X:%08X" % struct.unpack("<II", v)
    if t == 14:
        n = struct.unpack_from("<I", v)[0]
        return "[" + ",".join("%08X:%08X" % p for p in zip(*[iter(struct.unpack_from("<%dI" % (2 * n), v, 4))] * 2)) + "]"
    return v.hex()


def dump(n, depth=0, maxdepth=99, out=sys.stdout):
    nm = names()
    cls = n.get(0x1473B179)
    out.write("%s<node %08X%s>\n" % ("  " * depth, n.name, " " + cls.decode() if cls else ""))
    for h, t, v in n.props:
        out.write("%s  %08X %-28s t%-2d %s\n" % ("  " * depth, h, nm.get(h, "")[:28], t, fmt(t, v)[:200]))
    if depth < maxdepth:
        for c in n.children:
            dump(c, depth + 1, maxdepth, out)


def main(argv):
    if argv and argv[0] == "selftest":
        sys.exit(0 if selftest(argv[1:]) else 1)
    if argv and argv[0] == "dump":
        dump(parse(open(argv[1], "rb").read()), maxdepth=int(argv[2]) if len(argv) > 2 else 99)
        return
    sys.exit(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
