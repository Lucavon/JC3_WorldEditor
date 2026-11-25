"""Resolve JC3 property hashes (Jenkins lookup3 hashlittle, seed 0) to names.

Usage: python hash_names.py build <exe> <pdb | -> <out.tsv> [--extra names.txt]
                                                             candidate dictionary from exe strings + PDB names
       python hash_names.py resolve <dict.tsv> <file.xml>    annotate Gibbed ConvertProperty XML ids (prints table)
       python hash_names.py hash <string> [...]

Candidates: every printable ASCII run in the exe (len 2..64), PDB type/field names, and for fields `m_FooBar`
the variants FooBar, foobar, foo_bar. Collisions are listed together. `-` = no PDB (exe strings only). --extra: one name per
line, added as they are (no variants): tools/re/prop_names.txt, the property names the vanilla data uses (made from the
official PDB by `setup_vanilla.py make-names`), so a PC without the PDB resolves those the same way (tools/editor/setup_vanilla.py).
"""
import re, struct, sys, os
from collections import defaultdict, Counter


def rot(x, k):
    return ((x << k) | (x >> (32 - k))) & 0xffffffff


def hashlittle(data, initval=0):
    if isinstance(data, str):
        data = data.encode("latin-1")
    length = len(data)
    a = b = c = (0xdeadbeef + length + initval) & 0xffffffff
    i = 0
    while length > 12:
        a = (a + struct.unpack_from("<I", data, i)[0]) & 0xffffffff
        b = (b + struct.unpack_from("<I", data, i + 4)[0]) & 0xffffffff
        c = (c + struct.unpack_from("<I", data, i + 8)[0]) & 0xffffffff
        a = (a - c) & 0xffffffff; a ^= rot(c, 4); c = (c + b) & 0xffffffff
        b = (b - a) & 0xffffffff; b ^= rot(a, 6); a = (a + c) & 0xffffffff
        c = (c - b) & 0xffffffff; c ^= rot(b, 8); b = (b + a) & 0xffffffff
        a = (a - c) & 0xffffffff; a ^= rot(c, 16); c = (c + b) & 0xffffffff
        b = (b - a) & 0xffffffff; b ^= rot(a, 19); a = (a + c) & 0xffffffff
        c = (c - b) & 0xffffffff; c ^= rot(b, 4); b = (b + a) & 0xffffffff
        length -= 12; i += 12
    if length == 0:
        return c
    tail = data[i:] + b"\0" * 12
    if length > 8:
        c = (c + struct.unpack_from("<I", tail, 8)[0]) & 0xffffffff
    if length > 4:
        b = (b + struct.unpack_from("<I", tail, 4)[0]) & 0xffffffff
    a = (a + struct.unpack_from("<I", tail, 0)[0]) & 0xffffffff
    # mask out bytes beyond length (tail already zero-padded)
    c ^= b; c = (c - rot(b, 14)) & 0xffffffff
    a ^= c; a = (a - rot(c, 11)) & 0xffffffff
    b ^= a; b = (b - rot(a, 25)) & 0xffffffff
    c ^= b; c = (c - rot(b, 16)) & 0xffffffff
    a ^= c; a = (a - rot(c, 4)) & 0xffffffff
    b ^= a; b = (b - rot(a, 14)) & 0xffffffff
    c ^= b; c = (c - rot(b, 24)) & 0xffffffff
    return c


def snake(s):
    return re.sub(r"(?<=[a-z0-9])([A-Z])", r"_\1", s).lower()


def build(exe, pdb, out, extra_file=None):
    cands = set()
    for path in (exe,) + ((pdb,) if pdb and pdb != "-" else ()):
        data = open(path, "rb").read()
        for m in re.finditer(rb"[\x20-\x7e]{2,64}", data):
            s = m.group().decode("ascii")
            cands.add(s)
            for tok in re.findall(r"[A-Za-z_][A-Za-z0-9_]{1,63}", s):
                cands.add(tok)
    extra = set()
    for s in cands:
        if s.startswith("m_") and len(s) > 2:
            base = s[2:]
            extra.update({base, base.lower(), snake(base), base[0].lower() + base[1:]})
        if re.fullmatch(r"[A-Za-z][A-Za-z0-9]+", s) and any(ch.isupper() for ch in s[1:]):
            extra.update({s.lower(), snake(s)})
    cands |= extra
    if extra_file:                       # after the variants: each name is a candidate of the full dictionary already
        cands.update(l.rstrip("\n") for l in open(extra_file, encoding="ascii") if l.rstrip("\n"))
    with open(out, "w", encoding="ascii", errors="replace") as f:
        for s in sorted(cands):
            if "\t" in s or "\n" in s:
                continue
            f.write("%08X\t%s\n" % (hashlittle(s), s))
    print("candidates:", len(cands))


def load(path):
    d = defaultdict(list)
    for line in open(path, encoding="ascii", errors="replace"):
        h, s = line.rstrip("\n").split("\t", 1)
        d[h].append(s)
    return d


def resolve(dpath, xml):
    d = load(dpath)
    text = open(xml, encoding="utf-8-sig").read()
    ids = Counter(re.findall(r'<value id="([0-9A-F]{8})" type="([a-z_]+)"', text))
    found = 0
    for (h, t), n in sorted(ids.items(), key=lambda x: -x[1]):
        names = d.get(h, [])
        found += bool(names)
        print("%s %-10s x%-5d %s" % (h, t, n, " | ".join(sorted(names, key=len)[:4]) if names else "?"))
    print("resolved %d / %d ids" % (found, len(ids)))


if __name__ == "__main__":
    if len(sys.argv) < 3:
        sys.exit(__doc__)
    if sys.argv[1] == "build":
        a = sys.argv[2:]
        extra = a[a.index("--extra") + 1] if "--extra" in a else None
        build(*[x for x in a if x not in ("--extra", extra)][:3], extra_file=extra)
    elif sys.argv[1] == "resolve":
        resolve(sys.argv[2], sys.argv[3])
    else:
        for s in sys.argv[2:]:
            print("%08X %s" % (hashlittle(s), s))
