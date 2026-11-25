"""Minimal AS3 (ABC) disassembler for Scaleform .gfx movies (2026-11-06, written to read the PDA map's border drawing).

  python -E -P tools/re/abc_dump.py MOVIE.gfx|BODY [--grep NAME ...] [--method NAME ...] [--list]

MOVIE: a .gfx/.swf file (CFX/CWS zlib, GFX/FWS plain) or an already decompressed body. --list prints every class and its methods;
--method disassembles the methods with that name (trait name, any class); --grep prints the methods whose code uses that name
(a multiname or string) and disassembles them. Stdlib only; read-only.
"""
import struct
import sys
import zlib

# opcode -> (name, operand kinds) ; kinds: u30 = index/number, s24 = branch offset, u8, mn = multiname u30, str = string u30,
# int/uint/dbl = pool index, cnt = u30 arg count, sw = lookupswitch
OPS = {
    0x01: ("bkpt", ""), 0x02: ("nop", ""), 0x03: ("throw", ""), 0x04: ("getsuper", "mn"), 0x05: ("setsuper", "mn"),
    0x06: ("dxns", "str"), 0x07: ("dxnslate", ""), 0x08: ("kill", "u30"), 0x09: ("label", ""), 0x0C: ("ifnlt", "s24"),
    0x0D: ("ifnle", "s24"), 0x0E: ("ifngt", "s24"), 0x0F: ("ifnge", "s24"), 0x10: ("jump", "s24"), 0x11: ("iftrue", "s24"),
    0x12: ("iffalse", "s24"), 0x13: ("ifeq", "s24"), 0x14: ("ifne", "s24"), 0x15: ("iflt", "s24"), 0x16: ("ifle", "s24"),
    0x17: ("ifgt", "s24"), 0x18: ("ifge", "s24"), 0x19: ("ifstricteq", "s24"), 0x1A: ("ifstrictne", "s24"),
    0x1B: ("lookupswitch", "sw"), 0x1C: ("pushwith", ""), 0x1D: ("popscope", ""), 0x1E: ("nextname", ""), 0x1F: ("hasnext", ""),
    0x20: ("pushnull", ""), 0x21: ("pushundefined", ""), 0x23: ("nextvalue", ""), 0x24: ("pushbyte", "u8"), 0x25: ("pushshort", "u30"),
    0x26: ("pushtrue", ""), 0x27: ("pushfalse", ""), 0x28: ("pushnan", ""), 0x29: ("pop", ""), 0x2A: ("dup", ""), 0x2B: ("swap", ""),
    0x2C: ("pushstring", "str"), 0x2D: ("pushint", "int"), 0x2E: ("pushuint", "uint"), 0x2F: ("pushdouble", "dbl"),
    0x30: ("pushscope", ""), 0x31: ("pushnamespace", "u30"), 0x32: ("hasnext2", "u30u30"), 0x40: ("newfunction", "u30"),
    0x41: ("call", "cnt"), 0x42: ("construct", "cnt"), 0x43: ("callmethod", "u30cnt"), 0x44: ("callstatic", "u30cnt"),
    0x45: ("callsuper", "mncnt"), 0x46: ("callproperty", "mncnt"), 0x47: ("returnvoid", ""), 0x48: ("returnvalue", ""),
    0x49: ("constructsuper", "cnt"), 0x4A: ("constructprop", "mncnt"), 0x4C: ("callproplex", "mncnt"), 0x4E: ("callsupervoid", "mncnt"),
    0x4F: ("callpropvoid", "mncnt"), 0x53: ("applytype", "cnt"), 0x55: ("newobject", "cnt"), 0x56: ("newarray", "cnt"),
    0x57: ("newactivation", ""), 0x58: ("newclass", "u30"), 0x59: ("getdescendants", "mn"), 0x5A: ("newcatch", "u30"),
    0x5D: ("findpropstrict", "mn"), 0x5E: ("findproperty", "mn"), 0x5F: ("finddef", "mn"), 0x60: ("getlex", "mn"),
    0x61: ("setproperty", "mn"), 0x62: ("getlocal", "u30"), 0x63: ("setlocal", "u30"), 0x64: ("getglobalscope", ""),
    0x65: ("getscopeobject", "u8"), 0x66: ("getproperty", "mn"), 0x68: ("initproperty", "mn"), 0x6A: ("deleteproperty", "mn"),
    0x6C: ("getslot", "u30"), 0x6D: ("setslot", "u30"), 0x6E: ("getglobalslot", "u30"), 0x6F: ("setglobalslot", "u30"),
    0x70: ("convert_s", ""), 0x71: ("esc_xelem", ""), 0x72: ("esc_xattr", ""), 0x73: ("convert_i", ""), 0x74: ("convert_u", ""),
    0x75: ("convert_d", ""), 0x76: ("convert_b", ""), 0x77: ("convert_o", ""), 0x78: ("checkfilter", ""), 0x80: ("coerce", "mn"),
    0x82: ("coerce_a", ""), 0x85: ("coerce_s", ""), 0x86: ("astype", "mn"), 0x87: ("astypelate", ""), 0x90: ("negate", ""),
    0x91: ("increment", ""), 0x92: ("inclocal", "u30"), 0x93: ("decrement", ""), 0x94: ("declocal", "u30"), 0x95: ("typeof", ""),
    0x96: ("not", ""), 0x97: ("bitnot", ""), 0xA0: ("add", ""), 0xA1: ("subtract", ""), 0xA2: ("multiply", ""), 0xA3: ("divide", ""),
    0xA4: ("modulo", ""), 0xA5: ("lshift", ""), 0xA6: ("rshift", ""), 0xA7: ("urshift", ""), 0xA8: ("bitand", ""), 0xA9: ("bitor", ""),
    0xAA: ("bitxor", ""), 0xAB: ("equals", ""), 0xAC: ("strictequals", ""), 0xAD: ("lessthan", ""), 0xAE: ("lessequals", ""),
    0xAF: ("greaterthan", ""), 0xB0: ("greaterequals", ""), 0xB1: ("instanceof", ""), 0xB2: ("istype", "mn"), 0xB3: ("istypelate", ""),
    0xB4: ("in", ""), 0xC0: ("increment_i", ""), 0xC1: ("decrement_i", ""), 0xC2: ("inclocal_i", "u30"), 0xC3: ("declocal_i", "u30"),
    0xC4: ("negate_i", ""), 0xC5: ("add_i", ""), 0xC6: ("subtract_i", ""), 0xC7: ("multiply_i", ""), 0xD0: ("getlocal_0", ""),
    0xD1: ("getlocal_1", ""), 0xD2: ("getlocal_2", ""), 0xD3: ("getlocal_3", ""), 0xD4: ("setlocal_0", ""), 0xD5: ("setlocal_1", ""),
    0xD6: ("setlocal_2", ""), 0xD7: ("setlocal_3", ""), 0xEF: ("debug", "u8u30u8u30"), 0xF0: ("debugline", "u30"), 0xF1: ("debugfile", "str"),
}


class R:
    def __init__(self, b, p=0):
        self.b, self.p = b, p

    def u8(self):
        v = self.b[self.p]
        self.p += 1
        return v

    def u16(self):
        v = struct.unpack_from("<H", self.b, self.p)[0]
        self.p += 2
        return v

    def s24(self):
        v = int.from_bytes(self.b[self.p:self.p + 3], "little", signed=True)
        self.p += 3
        return v

    def u30(self):
        r, s = 0, 0
        while True:
            c = self.b[self.p]
            self.p += 1
            r |= (c & 0x7F) << s
            if not c & 0x80:
                return r
            s += 7

    def d64(self):
        v = struct.unpack_from("<d", self.b, self.p)[0]
        self.p += 8
        return v


def movie_body(path):
    d = open(path, "rb").read()
    if d[:3] in (b"CFX", b"CWS"):
        return zlib.decompress(d[8:])
    if d[:3] in (b"GFX", b"FWS"):
        return d[8:]
    return d


def abc_blocks(body):
    p = (5 + 4 * (body[0] >> 3) + 7) // 8 + 4
    out = []
    while p < len(body):
        cl = struct.unpack_from("<H", body, p)[0]
        p += 2
        code, ln = cl >> 6, cl & 63
        if ln == 63:
            ln = struct.unpack_from("<I", body, p)[0]
            p += 4
        if code == 82:                                   # DoABC: flags u32, name string, abc
            q = body.index(b"\0", p + 4) + 1
            out.append(body[q:p + ln])
        elif code == 72:
            out.append(body[p:p + ln])
        p += ln
    return out


class Abc:
    def __init__(self, b):
        r = R(b, 4)
        n = r.u30()
        self.ints = [0] + [self._s32(r) for _ in range(max(0, n - 1))]
        n = r.u30()
        self.uints = [0] + [r.u30() for _ in range(max(0, n - 1))]
        n = r.u30()
        self.dbls = [0.0] + [r.d64() for _ in range(max(0, n - 1))]
        n = r.u30()
        self.strs = [""]
        for _ in range(max(0, n - 1)):
            ln = r.u30()
            self.strs.append(b[r.p:r.p + ln].decode("utf-8", "replace"))
            r.p += ln
        n = r.u30()
        self.ns = [None] + [(r.u8(), r.u30()) for _ in range(max(0, n - 1))]
        n = r.u30()
        self.nss = [None] + [[r.u30() for _ in range(r.u30())] for _ in range(max(0, n - 1))]
        n = r.u30()
        self.mn = [None]
        for _ in range(max(0, n - 1)):
            k = r.u8()
            if k in (0x07, 0x0D):
                self.mn.append(("q", r.u30(), r.u30()))
            elif k in (0x0F, 0x10):
                self.mn.append(("rtq", r.u30()))
            elif k in (0x11, 0x12):
                self.mn.append(("rtql",))
            elif k in (0x09, 0x0E):
                self.mn.append(("m", r.u30(), r.u30()))
            elif k in (0x1B, 0x1C):
                self.mn.append(("ml", r.u30()))
            elif k == 0x1D:
                base = r.u30()
                self.mn.append(("tn", base, [r.u30() for _ in range(r.u30())]))
            else:
                raise ValueError("multiname kind %x" % k)
        n = r.u30()
        self.methods = []
        for _ in range(n):
            pc = r.u30()
            r.u30()
            for _ in range(pc):
                r.u30()
            name = r.u30()
            flags = r.u8()
            if flags & 0x08:
                for _ in range(r.u30()):
                    r.u30()
                    r.u8()
            if flags & 0x80:
                for _ in range(pc):
                    r.u30()
            self.methods.append({"name": self.strs[name], "params": pc})
        for _ in range(r.u30()):                         # metadata
            r.u30()
            c = r.u30()
            for _ in range(2 * c):
                r.u30()
        nc = r.u30()
        self.inst = []
        for _ in range(nc):
            name = r.u30()
            r.u30()
            fl = r.u8()
            if fl & 0x08:
                r.u30()
            for _ in range(r.u30()):
                r.u30()
            iinit = r.u30()
            self.inst.append({"name": self.mname(name), "init": iinit, "traits": self.traits(r)})
        self.cls = []
        for _ in range(nc):
            cinit = r.u30()
            self.cls.append({"init": cinit, "traits": self.traits(r)})
        for _ in range(r.u30()):                         # scripts
            r.u30()
            self.traits(r)
        self.bodies = {}
        for _ in range(r.u30()):
            m = r.u30()
            r.u30(), r.u30(), r.u30(), r.u30()
            ln = r.u30()
            code = b[r.p:r.p + ln]
            r.p += ln
            for _ in range(r.u30()):
                r.u30(), r.u30(), r.u30(), r.u30(), r.u30()
            self.traits(r)
            self.bodies[m] = code
        self.owner = {}
        for i, (ins, cl) in enumerate(zip(self.inst, self.cls)):
            self.owner[ins["init"]] = (ins["name"], "<init>")
            self.owner[cl["init"]] = (ins["name"], "<cinit>")
            for t in ins["traits"] + cl["traits"]:
                if t[1] is not None:
                    self.owner[t[1]] = (ins["name"], t[0])

    @staticmethod
    def _s32(r):
        v = r.u30()
        return v - (1 << 32) if v & 0x80000000 else v

    def traits(self, r):
        out = []
        for _ in range(r.u30()):
            name = r.u30()
            kind = r.u8()
            k = kind & 0x0F
            meth = None
            if k in (0, 6):
                r.u30(), r.u30()
                vi = r.u30()
                if vi:
                    r.u8()
            elif k in (1, 2, 3):
                r.u30()
                meth = r.u30()
            elif k == 4:
                r.u30(), r.u30()
            elif k == 5:
                r.u30()
                meth = r.u30()
            if kind & 0x40:
                for _ in range(r.u30()):
                    r.u30()
            out.append((self.mname(name), meth))
        return out

    def mname(self, i):
        m = self.mn[i] if 0 < i < len(self.mn) else None
        if not m:
            return "*"
        if m[0] in ("q", "m"):
            return self.strs[m[2] if m[0] == "q" else m[1]]
        if m[0] == "rtq":
            return self.strs[m[1]]
        if m[0] == "tn":
            return "%s.<%s>" % (self.mname(m[1]), ",".join(self.mname(x) for x in m[2]))
        return "<rt>"

    def disasm(self, code):
        r = R(code)
        out = []
        while r.p < len(code):
            at = r.p
            op = r.u8()
            name, kinds = OPS.get(op, ("op_%02x" % op, ""))
            args = []
            if kinds == "sw":
                base = at
                default = r.s24()
                cnt = r.u30()
                args = ["default %d" % (base + default)] + ["%d" % (base + r.s24()) for _ in range(cnt + 1)]
            else:
                k = kinds
                while k:
                    if k.startswith("u30"):
                        args.append(str(r.u30()))
                        k = k[3:]
                    elif k.startswith("u8"):
                        args.append(str(r.u8()))
                        k = k[2:]
                    elif k.startswith("s24"):
                        off = r.s24()
                        args.append("-> %d" % (r.p + off))
                        k = k[3:]
                    elif k.startswith("mn"):
                        args.append(self.mname(r.u30()))
                        k = k[2:]
                    elif k.startswith("str"):
                        args.append(repr(self.strs[r.u30()]))
                        k = k[3:]
                    elif k.startswith("int"):
                        args.append(str(self.ints[r.u30()]))
                        k = k[3:]
                    elif k.startswith("uint"):
                        args.append(str(self.uints[r.u30()]))
                        k = k[4:]
                    elif k.startswith("dbl"):
                        args.append(repr(self.dbls[r.u30()]))
                        k = k[3:]
                    elif k.startswith("cnt"):
                        args.append("(%s)" % r.u30())
                        k = k[3:]
                    else:
                        raise ValueError(k)
            out.append("%5d  %-16s %s" % (at, name, " ".join(args)))
        return out


def main(argv):
    if not argv:
        sys.exit(__doc__)
    body = movie_body(argv[0])
    grep = [argv[i + 1] for i, a in enumerate(argv) if a == "--grep"]
    meth = [argv[i + 1] for i, a in enumerate(argv) if a == "--method"]
    for blk in abc_blocks(body):
        a = Abc(blk)
        if "--list" in argv:
            for (cls, m) in sorted(set(a.owner.values())):
                print(cls, m)
        for mi, code in a.bodies.items():
            cls, m = a.owner.get(mi, ("?", a.methods[mi]["name"] or "#%d" % mi))
            lines = None
            if m in meth:
                lines = a.disasm(code)
            elif grep:
                dl = a.disasm(code)
                if any(any(g in l for g in grep) for l in dl):
                    lines = dl
            if lines:
                print("==== %s.%s (method %d, %d bytes)" % (cls, m, mi, len(code)))
                print("\n".join(lines))


if __name__ == "__main__":
    main(sys.argv[1:])
