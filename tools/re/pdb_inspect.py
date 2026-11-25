"""Inspect a PDB without running any third-party tooling on it (stdlib only).

Usage: python pdb_inspect.py <file.pdb> [exe-to-compare]

Reports: MSF container integrity, PDB info (GUID/age/signature), named streams (flags srcsrv /
sourcelink, which can make debuggers run commands or fetch URLs), DBI header (machine, toolchain),
module/object names, compiler command lines (S_ENVBLOCK), public symbol count and samples,
the PE section table the PDB was made for, and (with an exe) whether the GUID/age and sections match.
"""
import mmap, re, struct, sys, uuid
from collections import Counter

MSF7 = b"Microsoft C/C++ MSF 7.00\r\n\x1aDS\0\0\0"


class Msf:
    def __init__(self, path):
        self.f = open(path, "rb")
        self.m = mmap.mmap(self.f.fileno(), 0, access=mmap.ACCESS_READ)
        m = self.m
        if m[:32] != MSF7:
            raise ValueError("not an MSF 7.00 file (magic %r)" % m[:32])
        self.bs, self.fpm, self.nblocks, self.dirbytes, _, self.mapaddr = struct.unpack_from("<6I", m, 32)
        if self.bs not in (512, 1024, 2048, 4096):
            raise ValueError("bad block size %d" % self.bs)
        ndirblocks = -(-self.dirbytes // self.bs)
        dirblocks = struct.unpack_from("<%dI" % ndirblocks, m, self.mapaddr * self.bs)
        d = b"".join(self._block(b) for b in dirblocks)[: self.dirbytes]
        n = struct.unpack_from("<I", d, 0)[0]
        self.sizes = list(struct.unpack_from("<%dI" % n, d, 4))
        off = 4 + 4 * n
        self.blocks = []
        for s in self.sizes:
            cnt = 0 if s == 0xFFFFFFFF else -(-s // self.bs)
            self.blocks.append(struct.unpack_from("<%dI" % cnt, d, off))
            off += 4 * cnt
        for bl in self.blocks:
            for b in bl:
                if b >= self.nblocks:
                    raise ValueError("stream block %d out of range" % b)

    def _block(self, b):
        return self.m[b * self.bs:(b + 1) * self.bs]

    def stream(self, i):
        s = self.sizes[i]
        if s == 0xFFFFFFFF:
            return b""
        return b"".join(self._block(b) for b in self.blocks[i])[:s]


def cstr(b, o):
    e = b.index(b"\0", o)
    return b[o:e].decode("utf-8", "replace"), e + 1


def info_stream(msf):
    s = msf.stream(1)
    ver, sig, age = struct.unpack_from("<3I", s, 0)
    guid = uuid.UUID(bytes_le=bytes(s[12:28]))
    o = 28
    strlen = struct.unpack_from("<I", s, o)[0]; o += 4
    strbuf = s[o:o + strlen]; o += strlen
    size, cap = struct.unpack_from("<2I", s, o); o += 8
    nwords = struct.unpack_from("<I", s, o)[0]; o += 4
    present = struct.unpack_from("<%dI" % nwords, s, o); o += 4 * nwords
    nwords_d = struct.unpack_from("<I", s, o)[0]; o += 4 + 4 * nwords_d
    names = {}
    for i in range(cap):
        if present[i // 32] >> (i % 32) & 1:
            k, v = struct.unpack_from("<2I", s, o); o += 8
            names[cstr(strbuf, k)[0]] = v
    return ver, sig, age, guid, names


def dbi(msf):
    s = msf.stream(3)
    (sigv, verh, age, gsi, build, psi, dllver, symrec, rbld, modsz, scsz, smsz, srcsz, tsmsz, mfc,
     dbgsz, ecsz, flags, machine, _) = struct.unpack_from("<iIIHHHHHHiiiiiIiiHHI", s, 0)
    o = 64
    mods = []
    end = o + modsz
    while o < end:
        sym_stream = struct.unpack_from("<H", s, o + 34)[0]
        symsz = struct.unpack_from("<I", s, o + 36)[0]
        name, o2 = cstr(s, o + 64)
        obj, o2 = cstr(s, o2)
        mods.append((name, obj, sym_stream, symsz))
        o = (o2 + 3) & ~3
    o = 64 + modsz + scsz + smsz + srcsz + tsmsz + ecsz
    dbg = struct.unpack_from("<%dH" % (dbgsz // 2), s, o)
    return dict(age=age, build=build, machine=machine, flags=flags, symrec=symrec, psi=psi, gsi=gsi, mods=mods, dbg=dbg)


def iter_syms(buf, start=0):
    o = start
    while o + 4 <= len(buf):
        ln, kind = struct.unpack_from("<HH", buf, o)
        if ln < 2:
            break
        yield kind, buf[o + 4:o + 2 + ln]
        o += 2 + ln


def main():
    path = sys.argv[1]
    exe = sys.argv[2] if len(sys.argv) > 2 else None
    msf = Msf(path)
    size = len(msf.m)
    print("== container")
    print("block size %d, blocks %d -> %d bytes (file %d) %s" % (msf.bs, msf.nblocks, msf.bs * msf.nblocks, size,
          "OK" if msf.bs * msf.nblocks == size else "MISMATCH"))
    print("streams %d" % len(msf.sizes))

    ver, sig, age, guid, names = info_stream(msf)
    print("\n== PDB info: version %d, signature 0x%08x, age %d, GUID {%s}" % (ver, sig, age, str(guid).upper()))
    print("named streams:", ", ".join("%s=%d" % kv for kv in sorted(names.items())))
    for risky in ("srcsrv", "sourcelink"):
        hits = [n for n in names if risky in n.lower()]
        for n in hits:
            print("!! %s stream present (%d bytes):" % (n, msf.sizes[names[n]]))
            print(msf.stream(names[n])[:4000].decode("utf-8", "replace"))
        if not hits:
            print("no %s stream" % risky)

    d = dbi(msf)
    print("\n== DBI: machine 0x%04x, toolchain %d.%d, age %d, modules %d" % (
        d["machine"], (d["build"] >> 8) & 0x7F, d["build"] & 0xFF, d["age"], len(d["mods"])))
    objs = [obj or name for name, obj, _, _ in d["mods"]]
    roots = Counter(re.split(r"[\\/]", o.lower())[0:4] and "\\".join(re.split(r"[\\/]", o.lower())[:4]) for o in objs)
    print("top object path prefixes:")
    for r, c in roots.most_common(8):
        print("  %6d  %s" % (c, r))

    # compiler command lines from the first few modules that have symbols
    shown = 0
    for name, obj, ss, symsz in d["mods"]:
        if ss == 0xFFFF or shown >= 2:
            continue
        buf = msf.stream(ss)[:symsz]
        for kind, rec in iter_syms(buf, 4):
            if kind == 0x113D:  # S_ENVBLOCK
                parts = [p.decode("utf-8", "replace") for p in bytes(rec[1:]).split(b"\0") if p]
                print("\nS_ENVBLOCK of %s:" % name)
                for k, v in zip(parts[::2], parts[1::2]):
                    print("  %s = %s" % (k, v[:400]))
                shown += 1
                break

    # public symbols
    syms = msf.stream(d["symrec"])
    pubs = []
    for kind, rec in iter_syms(syms):
        if kind == 0x110E:  # S_PUB32
            flags, off, seg = struct.unpack_from("<IIH", rec, 0)
            pubs.append((seg, off, cstr(rec, 10)[0]))
    print("\n== public symbols: %d" % len(pubs))
    for want in ("WaterPatchManager", "CWaterProxy", "GFSDK_WaveWorks_Simulation_UpdateProperties", "DoWaveWorksSimulation"):
        hits = [p for p in pubs if want in p[2]][:4]
        for seg, off, nm in hits:
            print("  %s:%08x  %s" % (seg, off, nm[:140]))

    # section table of the image this PDB describes
    secs = []
    if len(d["dbg"]) > 5 and d["dbg"][5] != 0xFFFF:
        sh = msf.stream(d["dbg"][5])
        for i in range(len(sh) // 40):
            nm, vs, va, rs, ro = struct.unpack_from("<8sIIII", sh, i * 40)
            secs.append((nm.rstrip(b"\0").decode(), va, vs))
        print("\n== image sections recorded in PDB")
        for nm, va, vs in secs:
            print("  %-8s va 0x%08x size 0x%08x" % (nm, va, vs))

    # embedded executables? (MZ + PE header) -- just a sanity scan
    mz = 0
    for mt in re.finditer(rb"MZ", msf.m):
        o = mt.start()
        if o + 0x40 <= size:
            pe = struct.unpack_from("<I", msf.m, o + 0x3C)[0]
            if 0 < pe < 0x1000 and msf.m[o + pe:o + pe + 4] == b"PE\0\0":
                mz += 1
    print("\nembedded PE images found: %d" % mz)

    if exe:
        import pefile
        p = pefile.PE(exe, fast_load=True)
        p.parse_data_directories(directories=[pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_DEBUG"]])
        cv = [e.entry for e in getattr(p, "DIRECTORY_ENTRY_DEBUG", []) if e.entry and hasattr(e.entry, "CvSignature")]
        if cv:
            e = cv[0]
            eguid = uuid.UUID(fields=(e.Signature_Data1, e.Signature_Data2, e.Signature_Data3,
                                      e.Signature_Data4, e.Signature_Data5,
                                      int.from_bytes(e.Signature_Data6, "big")))
            print("\n== exe expects GUID {%s} age %d -> %s" % (str(eguid).upper(), e.Age,
                  "MATCH" if eguid == guid and e.Age <= age else "different PDB"))
        esecs = [(s.Name.rstrip(b"\0").decode(), s.VirtualAddress, s.Misc_VirtualSize) for s in p.sections]
        if secs:
            print("section table identical to exe:", esecs == secs)


if __name__ == "__main__":
    main()
