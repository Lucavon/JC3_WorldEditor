"""Generic Havok 2014.1 binary packfile reader (hk_2014.1.0-r1, x64 layout rules 8/1/0/1).

Unlike terrain_physics.Packfile (ocean collision only), this handles the optional predicate padding after the 0x40-byte
header (navmesh tiles have maxPredicate 0x15 and 0x10 bytes of padding, so the section headers start at 0x50).

Usage: python tools/re/hkpackfile.py <file>     (prints header, sections, objects)
"""
import struct
import sys


class Section:
    def __init__(self, d, off):
        self.hdr_off = off
        self.tag = d[off:off + 19].split(b"\0")[0].decode()
        (self.start, self.lf, self.gf, self.vf, self.ex, self.im, self.end) = struct.unpack_from("<7I", d, off + 20)


class Packfile:
    def __init__(self, data):
        d = self.d = bytes(data)
        assert d[:8] == b"\x57\xe0\xe0\x57\x10\xc0\xc0\x10", "not a Havok binary packfile"
        (self.user_tag, self.file_version) = struct.unpack_from("<2I", d, 8)
        self.layout = tuple(d[0x10:0x14])
        (self.num_sections, self.contents_section, self.contents_offset, self.contents_cn_section,
         self.contents_cn_offset) = struct.unpack_from("<5i", d, 0x14)
        self.version = d[0x28:0x38].split(b"\0")[0].decode()
        (self.flags, self.max_predicate, self.pred_pad) = struct.unpack_from("<IhH", d, 0x38)
        self.sec_base = 0x40 + (self.pred_pad if self.max_predicate != -1 else 0)
        self.sections = [Section(d, self.sec_base + 0x40 * i) for i in range(self.num_sections)]
        cn = self.sections[0]
        self.classnames = {}  # offset in __classnames__ -> (signature, name)
        q = cn.start
        while q + 5 < cn.start + cn.lf and d[q:q + 4] != b"\xff\xff\xff\xff":
            sig = struct.unpack_from("<I", d, q)[0]
            end = d.index(b"\0", q + 5)
            self.classnames[q + 5 - cn.start] = (sig, d[q + 5:end].decode())
            q = end + 1
        ds = self.data = self.sections[self.contents_section]
        self.base = ds.start
        self.local = []   # (src, dst) relative to data start
        for q in range(ds.start + ds.lf, ds.start + ds.gf, 8):
            a, b = struct.unpack_from("<2I", d, q)
            if a != 0xFFFFFFFF:
                self.local.append((a, b))
        self.glob = []    # (src, dst_section, dst)
        for q in range(ds.start + ds.gf, ds.start + ds.vf - 11, 12):
            a, s, b = struct.unpack_from("<3I", d, q)
            if a != 0xFFFFFFFF:
                self.glob.append((a, s, b))
        self.objs = []    # (offset, class name) in file order of virtual fixups
        for q in range(ds.start + ds.vf, ds.start + ds.ex - 11, 12):
            a, s, b = struct.unpack_from("<3I", d, q)
            if a != 0xFFFFFFFF:
                self.objs.append((a, self.classnames[b][1]))
        self.ptr = {a: b for a, b in self.local}
        self.ptr.update({a: b for a, _, b in self.glob})

    def obj(self, cls):
        return [o for o, n in self.objs if n == cls]

    def u32(self, off):
        return struct.unpack_from("<I", self.d, self.base + off)[0]

    def array(self, off):
        """hkArray at data offset `off`: (data offset of elements or None, size, capacityAndFlags)."""
        size, cap = struct.unpack_from("<iI", self.d, self.base + off + 8)
        return self.ptr.get(off), size, cap


def main(path):
    pf = Packfile(open(path, "rb").read())
    print(f"{path}: {len(pf.d)} B, {pf.version}, layout {pf.layout}, predicates {pf.max_predicate}/{pf.pred_pad}")
    for s in pf.sections:
        print(f"  {s.tag:16} start {s.start:#x} lf {s.lf:#x} gf {s.gf:#x} vf {s.vf:#x} ex {s.ex:#x} im {s.im:#x} end {s.end:#x}")
    print(f"  {len(pf.local)} local, {len(pf.glob)} global fixups")
    for o, n in pf.objs:
        print(f"  obj {o:#8x} {n}")


if __name__ == "__main__":
    main(sys.argv[1])
