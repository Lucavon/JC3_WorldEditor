"""Read JC3 binary TPropertyFile (e.g. locations/world.bin) into nested dicts; dump as JSON.

Usage: python propfile.py <file.bin> [out.json] [--dict ghidra-projects/out/hashdict.tsv]

Format (reader FUN_1400239d0 / TPropertyFile::ReadBinary*, 2026-10-16):
  node      = u8 sectionCount, sectionCount x section
  section   = u16 type, u16 count, then count items:
              4 hashed container: u32 nameHash + node        5 hashed variant: u32 hash, u8 vtype, payload
              (1 named container / 2 named variants / 3: not seen in world.bin, not implemented)
  variants  = 1 int32, 2 float, 3 string (u16 len + bytes), 5 vec3, 8 transform (12 floats, 4x3), 14 event list (u32 count + count x 8 bytes)
The sizes of vtype 8 are checked by parsing the whole file to the last byte.
"""
import json, struct, sys

VSIZE = {1: 4, 2: 4, 5: 12, 8: 48}


class Reader:
    def __init__(self, d):
        self.d, self.o = d, 0

    def u(self, fmt):
        v = struct.unpack_from(fmt, self.d, self.o)
        self.o += struct.calcsize(fmt)
        return v if len(v) > 1 else v[0]

    def variant(self):
        t = self.u("<B")
        if t == 3:
            n = self.u("<H"); s = self.d[self.o:self.o + n].decode("latin-1"); self.o += n
            return t, s
        if t == 1:
            return t, self.u("<i")
        if t == 2:
            return t, self.u("<f")
        if t == 5:
            return t, list(self.u("<3f"))
        if t == 8:
            return t, list(self.u("<12f"))
        if t == 14:
            n = self.u("<I")
            return t, ["%016X" % self.u("<Q") for _ in range(n)]
        raise ValueError("variant type %d at %#x" % (t, self.o - 1))

    def node(self):
        out = {"values": {}, "children": {}}
        for _ in range(self.u("<B")):
            st, cnt = self.u("<HH")
            for _ in range(cnt):
                if st == 4:
                    h = self.u("<I"); out["children"]["%08X" % h] = self.node()
                elif st == 5:
                    h = self.u("<I"); out["values"]["%08X" % h] = self.variant()
                else:
                    raise ValueError("section type %d at %#x" % (st, self.o - 4))
        return out


def write_variant(t, v):
    b = struct.pack("<B", t)
    if t == 3:
        s = v.encode("latin-1"); return b + struct.pack("<H", len(s)) + s
    if t == 1:
        return b + struct.pack("<i", v)
    if t == 2:
        return b + struct.pack("<f", v)
    if t == 5:
        return b + struct.pack("<3f", *v)
    if t == 8:
        return b + struct.pack("<12f", *v)
    if t == 14:
        return b + struct.pack("<I", len(v)) + b"".join(struct.pack("<Q", int(x, 16)) for x in v)
    raise ValueError(t)


def write_node(n):
    """Inverse of Reader.node for hashed nodes (keys must be hex hashes, i.e. not renamed)."""
    secs = []
    if n["values"]:
        secs.append(struct.pack("<HH", 5, len(n["values"])) + b"".join(
            struct.pack("<I", int(k, 16)) + write_variant(*v) for k, v in n["values"].items()))
    if n["children"]:
        secs.append(struct.pack("<HH", 4, len(n["children"])) + b"".join(
            struct.pack("<I", int(k, 16)) + write_node(c) for k, c in n["children"].items()))
    return struct.pack("<B", len(secs)) + b"".join(secs)


def names(path):
    d = {}
    for line in open(path, encoding="ascii", errors="replace"):
        h, s = line.rstrip("\n").split("\t", 1)
        d.setdefault(h, s)
    return d


def rename(n, nm):
    return {"values": {nm.get(k, k): v for k, v in n["values"].items()},
            "children": {k: rename(c, nm) for k, c in n["children"].items()}}


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    data = open(args[0], "rb").read()
    r = Reader(data)
    root = r.node()
    print("parsed %d of %d bytes; top-level children: %d" % (r.o, len(data), len(root["children"])))
    if "--dict" in sys.argv:
        root = rename(root, names(sys.argv[sys.argv.index("--dict") + 1]))
    if len(args) > 1:
        json.dump(root, open(args[1], "w"), indent=1)
