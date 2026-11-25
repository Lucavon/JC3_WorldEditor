"""Dump struct/class/union/enum layouts from a PDB's TPI stream (stdlib only, no third-party tooling).

Usage: python pdb_types.py <file.pdb> <name regex> [--all]   (default: only definitions, not forward refs)

Faster than Ghidra's PDB type import (which re-reads the PDB per type): one pass over the TPI stream.
Prints each matching type with field offsets, types and sizes; nested types are named, not expanded.
"""
import re, struct, sys
from pdb_inspect import Msf

LF_MODIFIER, LF_POINTER, LF_PROCEDURE, LF_MFUNCTION = 0x1001, 0x1002, 0x1008, 0x1009
LF_FIELDLIST, LF_BITFIELD = 0x1203, 0x1205
LF_BCLASS, LF_VBCLASS, LF_IVBCLASS, LF_INDEX, LF_VFUNCTAB = 0x1400, 0x1401, 0x1402, 0x1404, 0x1409
LF_ENUMERATE, LF_ARRAY, LF_CLASS, LF_STRUCTURE, LF_UNION, LF_ENUM = 0x1502, 0x1503, 0x1504, 0x1505, 0x1506, 0x1507
LF_MEMBER, LF_STMEMBER, LF_METHOD, LF_NESTTYPE, LF_ONEMETHOD = 0x150d, 0x150e, 0x150f, 0x1510, 0x1511
LF_INTERFACE = 0x1519

SIMPLE = {0x03: ("void", 0), 0x08: ("HRESULT", 4), 0x10: ("char", 1), 0x20: ("uchar", 1), 0x11: ("short", 2),
          0x21: ("ushort", 2), 0x12: ("long", 4), 0x22: ("ulong", 4), 0x13: ("int64", 8), 0x23: ("uint64", 8),
          0x40: ("float", 4), 0x41: ("double", 8), 0x30: ("bool", 1), 0x68: ("int8", 1), 0x69: ("uint8", 1),
          0x70: ("char", 1), 0x71: ("wchar", 2), 0x72: ("int16", 2), 0x73: ("uint16", 2), 0x74: ("int32", 4),
          0x75: ("uint32", 4), 0x76: ("int64", 8), 0x77: ("uint64", 8), 0x7a: ("char16", 2), 0x7b: ("char32", 4)}
NUM = {0x8000: ("<b", 1), 0x8001: ("<h", 2), 0x8002: ("<H", 2), 0x8003: ("<i", 4), 0x8004: ("<I", 4),
       0x8009: ("<q", 8), 0x800a: ("<Q", 8)}


def numeric(b, o):
    v = struct.unpack_from("<H", b, o)[0]
    if v < 0x8000:
        return v, o + 2
    fmt, n = NUM[v]
    return struct.unpack_from(fmt, b, o + 2)[0], o + 2 + n


def cstr(b, o):
    e = b.index(b"\0", o)
    return b[o:e].decode("utf-8", "replace"), e + 1


class Types:
    def __init__(self, msf):
        s = msf.stream(2)
        hdr = struct.unpack_from("<IIIII", s, 0)
        self.begin, self.end = hdr[2], hdr[3]
        o = hdr[1]
        self.recs = {}
        ti = self.begin
        while o < len(s) and ti < self.end:
            ln = struct.unpack_from("<H", s, o)[0]
            self.recs[ti] = s[o + 2:o + 2 + ln]
            o += 2 + ln
            ti += 1
        self.by_name = {}
        for ti, r in self.recs.items():
            k = struct.unpack_from("<H", r, 0)[0]
            if k in (LF_CLASS, LF_STRUCTURE, LF_INTERFACE, LF_UNION, LF_ENUM):
                name, prop, size = self.head(r)
                if not prop & 0x80:  # not a forward ref
                    self.by_name.setdefault(name, ti)

    def head(self, r):
        k = struct.unpack_from("<H", r, 0)[0]
        if k in (LF_CLASS, LF_STRUCTURE, LF_INTERFACE):
            prop = struct.unpack_from("<H", r, 4)[0]
            size, o = numeric(r, 18)
        elif k == LF_UNION:
            prop = struct.unpack_from("<H", r, 4)[0]
            size, o = numeric(r, 10)
        else:  # enum
            prop = struct.unpack_from("<H", r, 4)[0]
            size, o = None, 14
        name, _ = cstr(r, o)
        return name, prop, size

    def resolve(self, ti):
        """Forward ref -> definition, if any."""
        r = self.recs.get(ti)
        if r is None:
            return ti
        k = struct.unpack_from("<H", r, 0)[0]
        if k in (LF_CLASS, LF_STRUCTURE, LF_INTERFACE, LF_UNION, LF_ENUM):
            name, prop, _ = self.head(r)
            if prop & 0x80:
                return self.by_name.get(name, ti)
        return ti

    def size(self, ti):
        if ti < 0x1000:
            if (ti >> 8) & 0xf:
                return 8
            return SIMPLE.get(ti & 0xff, ("?", 0))[1]
        ti = self.resolve(ti)
        r = self.recs[ti]
        k = struct.unpack_from("<H", r, 0)[0]
        if k == LF_MODIFIER:
            return self.size(struct.unpack_from("<I", r, 2)[0])
        if k == LF_POINTER:
            return (struct.unpack_from("<I", r, 6)[0] >> 13) & 0x3f
        if k == LF_ARRAY:
            return numeric(r, 10)[0]
        if k in (LF_CLASS, LF_STRUCTURE, LF_INTERFACE, LF_UNION):
            return self.head(r)[2]
        if k == LF_ENUM:
            return self.size(struct.unpack_from("<I", r, 6)[0])
        if k == LF_BITFIELD:
            return self.size(struct.unpack_from("<I", r, 2)[0])
        return 0

    def name(self, ti):
        if ti < 0x1000:
            base = SIMPLE.get(ti & 0xff, ("T%#x" % ti, 0))[0]
            return base + "*" if (ti >> 8) & 0xf else base
        r = self.recs.get(ti)
        if r is None:
            return "T%#x" % ti
        k = struct.unpack_from("<H", r, 0)[0]
        if k == LF_MODIFIER:
            a = struct.unpack_from("<H", r, 6)[0]
            return ("const " if a & 1 else "") + ("volatile " if a & 2 else "") + self.name(struct.unpack_from("<I", r, 2)[0])
        if k == LF_POINTER:
            mode = (struct.unpack_from("<I", r, 6)[0] >> 5) & 7
            return self.name(struct.unpack_from("<I", r, 2)[0]) + ("&" if mode in (1, 3) else "*")
        if k == LF_ARRAY:
            el = struct.unpack_from("<I", r, 2)[0]
            n = numeric(r, 10)[0]
            es = self.size(el)
            return "%s[%s]" % (self.name(el), n // es if es else "?")
        if k in (LF_CLASS, LF_STRUCTURE, LF_INTERFACE, LF_UNION, LF_ENUM):
            return self.head(r)[0]
        if k == LF_BITFIELD:
            t, ln, pos = struct.unpack_from("<IBB", r, 2)
            return "%s:%d@%d" % (self.name(t), ln, pos)
        if k in (LF_PROCEDURE, LF_MFUNCTION):
            return "func"
        return "T%#x(kind %#x)" % (ti, k)

    def fields(self, fl):
        """Yield (kind, dict) from a field list, following LF_INDEX continuations."""
        while fl:
            r = self.recs[fl]
            o, fl = 2, 0
            while o < len(r):
                if r[o] >= 0xf0:
                    o += r[o] & 0xf
                    continue
                k = struct.unpack_from("<H", r, o)[0]
                o += 2
                if k == LF_MEMBER:
                    attr, t = struct.unpack_from("<HI", r, o)
                    off, o = numeric(r, o + 6)
                    nm, o = cstr(r, o)
                    yield k, dict(type=t, offset=off, name=nm)
                elif k == LF_BCLASS:
                    attr, t = struct.unpack_from("<HI", r, o)
                    off, o = numeric(r, o + 6)
                    yield k, dict(type=t, offset=off, name="<base>")
                elif k in (LF_VBCLASS, LF_IVBCLASS):
                    attr, t, vbp = struct.unpack_from("<HII", r, o)
                    _, o = numeric(r, o + 10)
                    _, o = numeric(r, o)
                    yield k, dict(type=t, name="<vbase>")
                elif k == LF_ENUMERATE:
                    v, o = numeric(r, o + 2)
                    nm, o = cstr(r, o)
                    yield k, dict(value=v, name=nm)
                elif k == LF_STMEMBER:
                    attr, t = struct.unpack_from("<HI", r, o)
                    nm, o = cstr(r, o + 6)
                    yield k, dict(type=t, name=nm)
                elif k == LF_METHOD:
                    cnt, ml = struct.unpack_from("<HI", r, o)
                    nm, o = cstr(r, o + 6)
                    yield k, dict(name=nm, count=cnt)
                elif k == LF_ONEMETHOD:
                    attr, t = struct.unpack_from("<HI", r, o)
                    o += 6
                    if ((attr >> 2) & 7) in (4, 6):
                        o += 4
                    nm, o = cstr(r, o)
                    yield k, dict(name=nm, count=1)
                elif k == LF_NESTTYPE:
                    t = struct.unpack_from("<I", r, o + 2)[0]
                    nm, o = cstr(r, o + 6)
                    yield k, dict(type=t, name=nm)
                elif k == LF_VFUNCTAB:
                    o += 6
                    yield k, dict(name="<vfptr>")
                elif k == LF_INDEX:
                    fl = struct.unpack_from("<I", r, o + 2)[0]
                    o += 6
                else:
                    yield k, dict(name="<unknown leaf %#x>" % k)
                    break

    def dump(self, ti, methods=False):
        r = self.recs[ti]
        k = struct.unpack_from("<H", r, 0)[0]
        name, prop, size = self.head(r)
        if k == LF_ENUM:
            ut, fl = struct.unpack_from("<II", r, 6)
            print("enum %s : %s {" % (name, self.name(ut)))
            for kk, f in self.fields(fl):
                if kk == LF_ENUMERATE:
                    print("    %s = %d," % (f["name"], f["value"]))
            print("}")
            return
        fl = struct.unpack_from("<I", r, 6)[0]
        kw = {LF_CLASS: "class", LF_STRUCTURE: "struct", LF_INTERFACE: "interface", LF_UNION: "union"}[k]
        print("%s %s  // size %#x (%d)" % (kw, name, size, size))
        nmeth = 0
        for kk, f in self.fields(fl):
            if kk in (LF_MEMBER, LF_BCLASS):
                t = f["type"]
                print("    +%#06x %-40s %-34s // %d" % (f["offset"], self.name(t), f["name"], self.size(t)))
            elif kk == LF_VFUNCTAB:
                print("    +0x0000 <vfptr>")
            elif kk == LF_STMEMBER:
                print("    static %s %s" % (self.name(f["type"]), f["name"]))
            elif kk in (LF_METHOD, LF_ONEMETHOD):
                nmeth += 1
                if methods:
                    print("    method %s" % f["name"])
            elif kk == LF_NESTTYPE:
                print("    nested %s = %s" % (f["name"], self.name(f["type"])))
        if nmeth and not methods:
            print("    // %d methods (--methods to list)" % nmeth)


def main():
    if len(sys.argv) < 3:
        sys.exit(__doc__)
    t = Types(Msf(sys.argv[1]))
    rx = re.compile(sys.argv[2])
    methods = "--methods" in sys.argv
    hits = sorted((n, ti) for n, ti in t.by_name.items() if rx.search(n))
    if "--list" in sys.argv:
        for n, ti in hits:
            print(n)
        return
    for n, ti in hits:
        t.dump(ti, methods)
        print()


if __name__ == "__main__":
    main()
