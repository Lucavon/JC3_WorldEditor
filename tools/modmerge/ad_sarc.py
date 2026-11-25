"""SARC bundle adapter (.nl / .fl / .bl) and its .toc (M3): three-way merge of bundle entries, then the .toc derived from the
merged bundle.

Bundle (raw SARC v2, or AAF-wrapped SARC; docs/asset-pipeline.md "Bundles"): unit = entry by path, value = its bytes, or a
reference (offset 0 = load the top-level file, value = its size). Per entry (ad_common rules): mods equal to vanilla don't
compete; one change or identical changes apply; a deletion against an edit is a conflict on the entry; different edits of an
entry that a registered adapter claims (the `.blo` -> rtpc, any other format with an adapter) are merged by that adapter with
the vanilla entry as base (its unit names get the prefix `entry:<name>/`), everything else is a whole-entry conflict resolved
by pick (`entry:<name>`, or "*") or order. Order of the result: vanilla's order, then additions in mod order, each new entry
at the end of its dependency group (textures -> meshes -> .lod -> collision -> other -> .epe -> .blo; asset-pipeline.md 6a
rule 1 / 6h), so a model still loads after its meshes and before the objects that use it. Written with `asset_test.sarc_write`
with 32 MB AAF blocks (no entry straddles a block boundary, 6h), AAF-compressed again when the latest mod's file was AAF.
The result is a mod's file verbatim whenever the merged entry set equals that mod's.

.toc (u32 name length, name, u32 offset, u32 size per entry; offset 0 = top-level file, 0xFFFFFFFF = from the archives, else
the entry's offset in the bundle): unit = entry by name, value = its kind (and size for the two reference kinds). It is a
companion-bound path: core passes the *merged* bundle (or vanilla's when no mod ships one), and every embedded entry's
offset and size are taken from it, so the .toc always matches the bundle that ends up in dropzone. Entries embedded in the
merged bundle that no .toc lists (a mod that shipped a bundle without a .toc) are appended in group order, with a note.

Untrusted input: bounded sizes and counts, strict index parsing (names, offsets inside the file, no duplicates), AAF inflated
with a hard output cap; anything odd = CannotMerge (whole-file fallback).
"""
import hashlib
import os
import struct
import sys
import zlib

from . import adapters
from .adapters import Adapter, CannotMerge, Merged, register
from .ad_common import ABSENT, Resolver, short

RE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "re")
if RE not in sys.path:
    sys.path.insert(0, RE)

BUNDLE_EXTS = (".nl", ".fl", ".bl")
MAX_BYTES = 1 << 30                 # vanilla's largest bundle is ~100 MB unpacked
MAX_ENTRIES = 200_000
MAX_NAME = 4096
BLOCK = 32 << 20                    # AAF block size of big vanilla bundles; no entry may straddle a block boundary
AAF_MAGIC = b"AAF\0"

# dependency groups (vanilla's mean position per extension over 5,609 bundles in assets.db: .pfs first, textures, meshes,
# .lod, collision, the rest, .epe, .blo last)
GROUPS = [((".pfs",), 0), ((".ddsc", ".hmddsc", ".dds", ".atx1", ".atx2"), 1), ((".rbm",), 2), ((".lod",), 3),
          ((".pfxc", ".physicsc", ".junction_physicsc", ".pfic"), 4), ((".epe",), 6), ((".blo",), 7)]
OTHER = 5


def group(name):
    ext = os.path.splitext(name)[1].lower()
    for exts, r in GROUPS:
        if ext in exts:
            return r
    return OTHER


def insert_grouped(order, name):
    """Insert `name` at the end of its dependency group in `order` (after the last entry of the same group; else before the
    first entry of a later group; else at the end)."""
    r = group(name)
    last_same = first_later = None
    for i, n in enumerate(order):
        g = group(n)
        if g == r:
            last_same = i
        elif g > r and first_later is None:
            first_later = i
    if last_same is not None:
        order.insert(last_same + 1, name)
    elif first_later is not None:
        order.insert(first_later, name)
    else:
        order.append(name)


# ---------------------------------------------------------------- codecs (bounded)

def aaf_unpack(d):
    """AAF -> (payload, block size). Same layout as asset_names.aaf_decompress, but every block is inflated with a cap and the
    sizes must add up."""
    if len(d) < 48 or d[8:36] != b"AVALANCHEARCHIVEFORMATISCOOL":
        raise CannotMerge("bad AAF header")
    total, bsize, count = struct.unpack_from("<3I", d, 36)
    if total > MAX_BYTES or count > (total // max(1, bsize)) + 2 or bsize == 0:
        raise CannotMerge("AAF sizes out of range")
    out, p = [], 48
    for _ in range(count):
        if p + 16 > len(d):
            raise CannotMerge("truncated AAF block")
        csize, usize, nxt, tag = struct.unpack_from("<3I4s", d, p)
        if tag != b"EWAM" or usize > bsize or p + 16 + csize > len(d) or nxt < 16:
            raise CannotMerge("bad AAF block")
        z = zlib.decompressobj(-15)
        try:
            blk = z.decompress(d[p + 16:p + 16 + csize], usize + 1)
        except zlib.error as e:
            raise CannotMerge("AAF block does not inflate (%s)" % e)
        if len(blk) != usize:
            raise CannotMerge("AAF block size mismatch")
        out.append(blk)
        p += nxt
    data = b"".join(out)
    if len(data) != total:
        raise CannotMerge("AAF total size mismatch")
    return data, bsize


def sarc_index(d):
    """Strict SARC v2 index -> [(name, offset, size)] in file order (offset 0 = reference entry)."""
    if len(d) < 16:
        raise CannotMerge("not a SARC bundle")
    a, magic, ver, isz = struct.unpack_from("<I4sII", d, 0)
    if a != 4 or magic != b"SARC" or ver != 2 or 16 + isz > len(d):
        raise CannotMerge("not a SARC v2 bundle")
    p, end, out, names = 16, 16 + isz, [], set()
    while end - p >= 16:
        n = struct.unpack_from("<I", d, p)[0]
        if n == 0:
            break
        if n > MAX_NAME or p + 4 + n + 8 > end:
            raise CannotMerge("bad SARC index entry")
        raw = d[p + 4:p + 4 + n].split(b"\0")[0]
        try:
            name = raw.decode("ascii")
        except UnicodeDecodeError:
            raise CannotMerge("non-ASCII entry name")
        if not name or name in names or any(c < " " for c in name):
            raise CannotMerge("bad or duplicate entry name %r" % name[:80])
        off, size = struct.unpack_from("<II", d, p + 4 + n)
        if off and (off < end or off + size > len(d)):
            raise CannotMerge("entry %s outside the bundle" % name)
        out.append((name, off, size))
        names.add(name)
        p += 12 + n
        if len(out) > MAX_ENTRIES:
            raise CannotMerge("too many entries")
    if any(d[p:end]):
        raise CannotMerge("junk at the end of the SARC index")
    return out


def sarc_parse(d):
    """-> [(name, bytes or None, size)] in file order (None = reference entry)."""
    return [(n, d[o:o + s] if o else None, s) for n, o, s in sarc_index(d)]


def unpack(d):
    """Bundle bytes -> (aaf block size or None, raw SARC bytes)."""
    if len(d) > MAX_BYTES:
        raise CannotMerge("file too large")
    if d[:4] == AAF_MAGIC:
        u, block = aaf_unpack(d)
        return block, u
    return None, d


def decode_bundle(d):
    """bytes -> (aaf block size or None, [(name, bytes or None, size)])."""
    if d is None:
        return None
    block, raw = unpack(d)
    return block, sarc_parse(raw)


def encode_bundle(entries, aaf_block=None):
    from asset_test import sarc_write                   # tools/re (lazy: heavy imports)
    data = sarc_write([(n, b, s) for n, b, s in entries], block=BLOCK)
    if aaf_block:
        from asset_names import aaf_compress
        data = aaf_compress(data, BLOCK)
    return data


def toc_parse(t):
    """Strict .toc -> [(name, offset, size)]."""
    if len(t) > 64 << 20:
        raise CannotMerge("toc too large")
    p, out, names = 0, [], set()
    while p < len(t):
        if p + 4 > len(t):
            raise CannotMerge("truncated toc")
        n = struct.unpack_from("<I", t, p)[0]
        if n == 0 or n > MAX_NAME or p + 4 + n + 8 > len(t):
            raise CannotMerge("bad toc entry")
        raw = t[p + 4:p + 4 + n].split(b"\0")[0]
        try:
            name = raw.decode("ascii")
        except UnicodeDecodeError:
            raise CannotMerge("non-ASCII toc name")
        if not name or name in names:
            raise CannotMerge("bad or duplicate toc name %r" % name[:80])
        off, size = struct.unpack_from("<II", t, p + 4 + n)
        out.append((name, off, size))
        names.add(name)
        p += 12 + n
        if len(out) > MAX_ENTRIES:
            raise CannotMerge("too many toc entries")
    return out


def toc_write(ents):
    from landmark import toc_write as tw                # tools/re (lazy)
    return tw(ents)


# ---------------------------------------------------------------- bundle merge

def _show_entry(v):
    if v is ABSENT:
        return "<absent>"
    if v[0] == "ref":
        return "reference (%d bytes)" % v[1]
    return "%d bytes sha1 %s" % (len(v[1]), hashlib.sha1(v[1]).hexdigest()[:10])


def _is_bundle_adapter(ad):
    return isinstance(ad, (SarcAdapter, TocAdapter))


def _sub_picks(picks, unit):
    pre = unit + "/"
    sub = {u[len(pre):]: m for u, m in picks.items() if u.startswith(pre)}
    if unit in picks:
        sub.setdefault("*", picks[unit])
    elif "*" in picks:
        sub.setdefault("*", picks["*"])
    return sub


def merge_entries(base, versions, res, base_order, vers_order):
    """base {name: value} (or {} when vanilla has no bundle), versions [(mod, {name: value})] in profile order; values are
    ("emb", bytes) / ("ref", size). Returns [(name, value)] in output order."""
    order = list(base_order)
    placed = set(order)
    for m, names in vers_order:
        for n in names:
            if n not in placed:
                insert_grouped(order, n)
                placed.add(n)
    out = []
    for n in order:
        r = _entry(n, base.get(n, ABSENT), [(m, d.get(n, ABSENT)) for m, d in versions], res)
        if r is not ABSENT:
            out.append((n, r))
    return out


def _entry(name, bval, vv, res):
    unit = "entry:" + name
    changed = [(m, v) for m, v in vv if v != bval]
    if not changed:
        return bval
    if all(v == changed[0][1] for _, v in changed):
        return changed[-1][1]
    present = [(m, v) for m, v in vv if v is not ABSENT]
    if bval is not ABSENT:
        deleted = [m for m, v in changed if v is ABSENT]
        edited = [(m, v) for m, v in changed if v is not ABSENT]
        if deleted and edited:
            win, how = res._winner(unit, [m for m, _ in changed])
            res.conflict(unit, {**{m: "(deleted)" for m in deleted}, **{m: _show_entry(v) for m, v in edited}}, win, how)
            if win in deleted:
                return ABSENT
            vv = [(m, v) for m, v in vv if v is not ABSENT]
            present = vv
            if len({v for _, v in edited}) == 1:
                return edited[-1][1]
    # several different edits / additions: merge inside the entry if a format adapter claims it
    ad = adapters.find(name.lower())
    if ad is not None and not _is_bundle_adapter(ad) and all(v[0] == "emb" for _, v in present) and \
            (bval is ABSENT or bval[0] == "emb"):
        try:
            r = ad.merge(name.lower(), bval[1] if bval is not ABSENT else None, [(m, v[1]) for m, v in present],
                         _sub_picks(res.picks, unit))
            for c in r.conflicts:
                res.conflict(unit + "/" + c.unit, c.values, c.winner, c.how)
            res.notes += ["%s: %s" % (unit, n) for n in r.notes]
            return ("emb", r.data if r.data is not None else dict(present)[r.source][1])
        except CannotMerge as e:
            res.notes.append("%s: adapter %s could not merge (%s); whole entry by pick/order" % (unit, ad.name, e))
    return res.decide(unit, bval, vv, show=_show_entry)


def _values(entries):
    return {n: ("ref", s) if b is None else ("emb", b) for n, b, s in entries}


class SarcAdapter(Adapter):
    name = "sarc"
    version = 1

    def claims(self, path):
        return path.endswith(BUNDLE_EXTS)

    def merge(self, path, vanilla, inputs, picks):
        vb = decode_bundle(vanilla)
        ins = [(m, decode_bundle(d)) for m, d in inputs]
        base = _values(vb[1]) if vb else {}
        border = [n for n, _, _ in vb[1]] if vb else []
        versions = [(m, _values(b[1])) for m, b in ins]
        res = Resolver([m for m, _ in inputs], picks)
        try:
            merged = merge_entries(base, versions, res, border, [(m, [n for n, _, _ in b[1]]) for m, b in ins])
        except RecursionError:
            raise CannotMerge("entry tree too deep")
        notes = res.finish_notes()
        md = dict(merged)
        same = [m for m, d in versions if d == md]
        if same:
            return Merged(source=same[-1], conflicts=res.conflicts, notes=notes)
        if sum(len(v[1]) for _, v in merged if v[0] == "emb") > MAX_BYTES:
            raise CannotMerge("merged bundle too large")
        aaf = ins[-1][1][0]
        data = encode_bundle([(n, v[1], len(v[1])) if v[0] == "emb" else (n, None, v[1]) for n, v in merged], aaf)
        return Merged(data=data, conflicts=res.conflicts, notes=notes)


# ---------------------------------------------------------------- .toc

KIND_TOP, KIND_ARC = 0, 0xFFFFFFFF


def _toc_value(off, size):
    if off == KIND_TOP:
        return ("top", size)
    if off == KIND_ARC:
        return ("arc", size)
    return ("emb",)


def _show_toc(v):
    if v is ABSENT:
        return "<absent>"
    return {"top": "top-level file (%s bytes)", "arc": "from the archives (%s bytes)"}.get(v[0], "in the bundle%s") % (
        v[1] if len(v) > 1 else "")


class TocAdapter(Adapter):
    name = "toc"
    version = 1

    def claims(self, path):
        return path.endswith(".toc") and path[:-4].endswith(BUNDLE_EXTS)

    def companion(self, path):
        return path[:-4]

    def dependent(self, path):
        return path + ".toc" if path.endswith(BUNDLE_EXTS) else None

    def merge(self, path, vanilla, inputs, picks, companion=None):
        vt = toc_parse(vanilla) if vanilla is not None else []
        ins = [(m, toc_parse(d)) for m, d in inputs]
        res = Resolver([m for m, _ in inputs], picks)
        base = {n: _toc_value(o, s) for n, o, s in vt}
        versions = [(m, {n: _toc_value(o, s) for n, o, s in t}) for m, t in ins]
        raw = {}                                        # name -> (offset, size) of the latest toc listing it
        for _, t in [("(vanilla)", vt)] + ins:
            for n, o, s in t:
                raw[n] = (o, s)
        order = [n for n, _, _ in vt]
        placed = set(order)
        for _, t in ins:
            for n, _, _ in t:
                if n not in placed:
                    insert_grouped(order, n)
                    placed.add(n)
        merged = []
        for n in order:
            r = res.decide("toc:" + n, base.get(n, ABSENT), [(m, d.get(n, ABSENT)) for m, d in versions], show=_show_toc)
            if r is not ABSENT:
                merged.append((n, r))
        final = offs = None
        if companion is not None and companion.final is not None:
            idx = sarc_index(unpack(companion.final)[1])
            final = {n: (o, s) for n, o, s in idx}
            offs = {n: (o, s) for n, o, s in idx if o}
        notes = res.finish_notes()
        out = []
        listed = {n for n, _ in merged}
        for n, v in merged:
            if v[0] == "top":
                out.append((n, KIND_TOP, v[1]))
            elif v[0] == "arc":
                out.append((n, KIND_ARC, v[1]))
            elif final is None:
                out.append((n,) + raw[n])
            elif n in offs:
                out.append((n,) + offs[n])
            else:
                notes.append("toc:%s is listed as embedded but the merged bundle %s"
                             % (n, "references it (offset 0)" if n in final else "lacks it; kept as a top-level reference"))
                out.append((n, KIND_TOP, final[n][1] if n in final else raw[n][1]))
        if final is not None:
            # only entries new to the bundle: vanilla's own .toc may leave some of vanilla's entries out on purpose
            # (landmarks_gen.bl: 2 dummy textures, traffic_lights_test.nl: its .fmod_guids)
            old = {n for n, _, _ in sarc_index(unpack(companion.vanilla)[1])} if companion.vanilla is not None else set()
            dropped = {n for n in base if n not in listed} | {n for _, d in versions for n in d if n not in listed}
            extra = [n for n in offs if n not in listed and n not in dropped and n not in old]
            if extra:
                names = [n for n, _, _ in out]
                for n in extra:
                    insert_grouped(names, n)
                pos = {n: e for n, *e in out}
                for n in extra:
                    pos[n] = offs[n]
                out = [(n,) + tuple(pos[n]) for n in names]
                notes.append("%d entr%s of the merged bundle listed by no .toc appended (e.g. %s)"
                             % (len(extra), "y" if len(extra) == 1 else "ies", short(extra[0], 80)))
        data = toc_write(out)
        if not inputs and data == vanilla:
            return None                                 # derived without inputs and nothing changed
        same = [m for m, d in inputs if d == data]
        if same:
            return Merged(source=same[-1], conflicts=res.conflicts, notes=notes)
        return Merged(data=data, conflicts=res.conflicts, notes=notes)


def install():
    register(SarcAdapter())
    register(TocAdapter())
