"""ADF adapter (.revolutionc, .routec, .gadfc, .stringlookup, .light_infoc, .occludersc): three-way merge of decoded ADF values.

Decoded with `avadf` (tools/adf), merged on the value tree, re-encoded with vanilla's container (types, header) only when the
result differs from every mod's file. All inputs must share vanilla's type table and instance list, else CannotMerge.

Units (docs/modmerge.md "ADF"):
- struct member (recursive), so two mods editing different fields of one record both survive;
- array of structs: **by key field** when the element type is in KEY_TABLE (or has one of GENERIC_KEYS): element added /
  deleted / merged by key; the result keeps vanilla's order, then additions in mod order, and is sorted by key when every
  input was; **else positional** with append detection (elements past vanilla's length are appended in mod order, an element
  identical to one already appended is skipped);
- array of scalars (floats of a border spline, ids, ...) and byte blobs: one unit, except that pure appends by several mods are
  concatenated;
- scalar / string / hash: one unit.
`.stringlookup` is special: its `Text` blob is shared by all `SortedPairs` offsets, so mods are compared by (language, hash)
-> text, and the result appends new texts to vanilla's blob.
"""
import os
import sys

from .adapters import Adapter, CannotMerge, Merged, register
from .ad_common import ABSENT, Decoded, Resolver, focus_of, short, stale_from_rec, stale_notes

ADF = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "adf")
if ADF not in sys.path:
    sys.path.insert(0, ADF)
import avadf  # noqa: E402
from avadf import decode_instance, encode_instances  # noqa: E402
from avadf.values import Array, Ptr, Str, Struct  # noqa: E402

MAX_BYTES = 512 << 20
EXTS = (".revolutionc", ".routec", ".gadfc", ".stringlookup", ".light_infoc", ".occludersc", ".onlinec")      # G4: profile/task.onlinec (Tasks keyed by Name). T7a: terrain/jc3/terrain.occludersc, boxes positional with append detection

# element struct type name -> key field. Types not listed use the first of GENERIC_KEYS the element has.
KEY_TABLE = {
    "ROMInfo": "ID", "ChopInfo": "ID", "PriestInfo": "ID", "ChaosInfo": "ID", "SettlementInfo": "ID", "ProvinceInfo": "ID",
    "Task": "Name",                     # G4: profile/task.onlinec, one task per settlement / province / region (name hash)
    "RegionInfo": "ID", "ResupplyPoint": "ID", "HashPropertiesPair": "Hash",
    "LightInfo": "ObjectID",            # O6b: global/all_lightobjects.light_infoc, the distant-light dots (the engine's map key)
}
GENERIC_KEYS = ("ID", "Hash", "NameHash", "GameObjectID")


def veq(a, b, memo=None):
    """Deep value equality (Struct/Array define identity __eq__, so compare structurally). `memo` ({(id, id): (result, a, b)},
    holding a and b so ids stay unique) makes repeated comparisons of the same two subtrees free: the merge compares every
    level of a tree against the level above it."""
    if a is b:
        return True
    if isinstance(a, Struct):
        if not (isinstance(b, Struct) and a.type.type_hash == b.type.type_hash):
            return False
        if memo is not None:
            hit = memo.get((id(a), id(b)))
            if hit is not None:
                return hit[0]
        r = a.keys() == b.keys() and all(veq(a[k], b[k], memo) for k in a)
        if memo is not None:
            memo[(id(a), id(b))] = (r, a, b)
        return r
    if isinstance(a, Array) or isinstance(b, Array):
        if not (isinstance(a, Array) and isinstance(b, Array)) or len(a) != len(b):
            return False
        if a.data is not None or b.data is not None:
            return a.data is not None and b.data is not None and bytes(a.data) == bytes(b.data)
        if memo is not None:
            hit = memo.get((id(a), id(b)))
            if hit is not None:
                return hit[0]
        r = all(veq(x, y, memo) for x, y in zip(list.__iter__(a), list.__iter__(b)))
        if memo is not None:
            memo[(id(a), id(b))] = (r, a, b)
        return r
    if isinstance(a, list):
        return isinstance(b, list) and len(a) == len(b) and all(veq(x, y, memo) for x, y in zip(a, b))
    if isinstance(a, str) or isinstance(b, str):
        return isinstance(a, str) and isinstance(b, str) and str.__eq__(a, b)
    if isinstance(a, Ptr):
        return isinstance(b, Ptr) and a.type_hash == b.type_hash and veq(a.target, b.target, memo)
    if isinstance(a, float) and isinstance(b, float):
        ab, bb = getattr(a, "bits", None), getattr(b, "bits", None)
        if ab is not None or bb is not None:
            return ab == bb
        return a == b and (a != 0 or str(a) == str(b))
    return a == b


def _items(a):
    return list(list.__iter__(a)) if isinstance(a, Array) else list(a)


def _key_field(sample):
    if not isinstance(sample, Struct):
        return None
    f = KEY_TABLE.get(sample.type.name)
    if f is not None:
        return f if f in sample else None
    return next((k for k in GENERIC_KEYS if k in sample), None)


def _show(v):
    if v is ABSENT:
        return "<absent>"
    if isinstance(v, Struct):
        return "%s{...}" % v.type.name
    if isinstance(v, Array):
        return "array[%d]" % len(v)
    if isinstance(v, list):
        return "list[%d]" % len(v)
    if isinstance(v, Ptr):
        return "ptr"
    if isinstance(v, (int, float)) and not isinstance(v, bool) and isinstance(v, int) and abs(v) > 0xFFFF:
        return "%d (0x%X)" % (v, v & 0xFFFFFFFFFFFFFFFF)
    return short(str(v) if isinstance(v, Str) else v)


def _keys(items, field):
    seen, out = {}, []
    for e in items:
        k = e[field]
        i = seen.get(k, 0)
        seen[k] = i + 1
        out.append((k, i))
    return out


def _fmt_key(k):
    v, occ = k
    return (str(v) if not isinstance(v, int) or v < 0x10000 else "%X" % v) + ("#%d" % occ if occ else "")


class ValueMerger:
    def __init__(self, res, memo=None, focus=None):
        self.res = res
        self.memo = {} if memo is None else memo        # veq results, shared by every pass over the same decoded values
        self.focus = focus                              # deep passes only: unit-path prefixes worth visiting (focus_of)

    def eq(self, a, b):
        return veq(a, b, self.memo)

    # -- generic dispatch
    def merge(self, path, base, versions):
        """base: value or ABSENT; versions [(mod, value)]; every version present. Returns the merged value."""
        res, eq = self.res, self.eq
        if self.focus is not None and "/".join(path) not in self.focus:
            return base
        changed = [(m, v) for m, v in versions if not eq(v, base)]
        if not changed:
            return base
        first = changed[0][1]
        if not res.deep and all(eq(first, v) for _, v in changed):
            return changed[-1][1]
        unit = "/".join(path) or "(root)"
        if base is ABSENT:
            return res.decide(unit, ABSENT, versions, eq=eq, show=_show)
        if isinstance(base, Struct) and all(isinstance(v, Struct) and v.type.type_hash == base.type.type_hash and v.keys() == base.keys()
                                            for _, v in versions):
            out = Struct(base.type, dict(base), base.raw)
            for k in base:
                out[k] = self.merge(path + [k], base[k], [(m, v[k]) for m, v in versions])
            return out
        if isinstance(base, Ptr) and all(isinstance(v, Ptr) and v.type_hash == base.type_hash for _, v in versions):
            return Ptr(self.merge(path, base.target, [(m, v.target) for m, v in versions]), base.type_hash)
        if isinstance(base, Array) and base.data is None and all(
                isinstance(v, Array) and v.data is None for _, v in versions):
            return self.array(path, unit, base, versions)
        if isinstance(base, Array) and base.data is not None and all(isinstance(v, Array) and v.data is not None for _, v in versions):
            return self.append_only(unit, base, versions, bytes_mode=True)
        return res.decide(unit, base, versions, eq=eq, show=_show)

    # -- arrays
    def array(self, path, unit, base, versions):
        bi = _items(base)
        vi = [(m, _items(v)) for m, v in versions]
        sample = next(iter(bi + [e for _, l in vi for e in l]), None)
        field = _key_field(sample)
        if field is None or not all(isinstance(e, Struct) and field in e for e in bi + [e for _, l in vi for e in l]):
            if sample is not None and isinstance(sample, Struct):
                return self.positional(path, base, bi, vi)
            return self.append_only(unit, base, versions)
        return self.keyed(path, unit, base, bi, vi, field)

    def _new_array(self, proto, items):
        out = Array(proto.type, items, None, proto.own_storage)
        return out

    def keyed(self, path, unit, base, bi, vi, field):
        res = self.res
        bk = _keys(bi, field)
        bmap = dict(zip(bk, bi))
        vmaps, srt = [], all(a[0] <= b[0] for a, b in zip(bk, bk[1:]))
        for m, items in vi:
            ks = _keys(items, field)
            srt = srt and all(a[0] <= b[0] for a, b in zip(ks, ks[1:]))
            vmaps.append((m, dict(zip(ks, items))))
        keys = list(bmap) + [k for k in dict.fromkeys(k for _, d in vmaps for k in d) if k not in bmap]
        out = []
        for k in keys:
            r = self.elem(path + ["[%s]" % _fmt_key(k)], bmap.get(k, ABSENT), [(m, d.get(k, ABSENT)) for m, d in vmaps])
            if r is not ABSENT:
                out.append(r)
        if srt and all(isinstance(e[field], (int, float, str)) for e in out):
            out.sort(key=lambda e: e[field])
        return self._new_array(base, out)

    def elem(self, path, base, versions):
        """One array element that may be absent in vanilla or in some mods."""
        if self.focus is not None and "/".join(path) not in self.focus:
            return base
        present = [(m, v) for m, v in versions if v is not ABSENT]
        unit = "/".join(path)
        if self.res.deep:
            self.res.rec[unit + "(elem)"] = {m: v for m, v in versions if (v is ABSENT) != (base is ABSENT)}
        if base is ABSENT:
            if not self.res.deep and all(self.eq(present[0][1], v) for _, v in present):
                return present[-1][1]
            return self._added(path, present)
        deleted = [m for m, v in versions if v is ABSENT]
        edited = [(m, v) for m, v in present if not self.eq(v, base)]
        if not deleted:
            return self.merge(path, base, present) if edited else base
        if not edited:
            return ABSENT
        win, how = self.res._winner(unit, deleted + [m for m, _ in edited])
        self.res.conflict(unit, {**{m: "(deleted)" for m in deleted}, **{m: "(edited)" for m, _ in edited}}, win, how)
        return ABSENT if win in deleted else self.merge(path, base, present)

    def _added(self, path, present):
        """Same new element from several mods, differing: merge them against the first as base (field-wise conflicts)."""
        (m0, v0) = present[0]
        return self.merge(path, v0, present[1:]) if len(present) > 1 else v0

    def positional(self, path, base, bi, vi):
        n = len(bi)
        out = []
        for i in range(n):
            r = self.elem(path + ["[%d]" % i], bi[i], [(m, l[i] if i < len(l) else ABSENT) for m, l in vi])
            if r is not ABSENT:
                out.append(r)
        extra = []
        for m, l in vi:
            for e in l[n:]:
                if not any(self.eq(e, x) for x in extra):
                    extra.append(e)
        return self._new_array(base, out + extra)

    def append_only(self, unit, base, versions, bytes_mode=False):
        """Arrays of scalars / blobs: pure appends by several mods are concatenated, anything else is one unit."""
        res, eq = self.res, self.eq
        bl = bytes(base.data) if bytes_mode else _items(base)
        vl = [(m, bytes(v.data) if bytes_mode else _items(v)) for m, v in versions]
        changed = [(m, l) for m, l in vl if not (l == bl or (len(l) == len(bl) and all(eq(a, b) for a, b in zip(l, bl))))]
        if all(len(l) > len(bl) and (l[:len(bl)] == bl if bytes_mode else all(eq(a, b) for a, b in zip(l, bl)))
               for _, l in changed) and len(changed) > 1:
            tails = [l[len(bl):] for _, l in changed]
            if all(t == tails[0] if bytes_mode else eq(t, tails[0]) for t in tails):
                pass                                    # identical appends: handled by the caller's equal-changes shortcut
            else:
                res.notes.append("%s: several mods appended different tails; concatenated in mod order" % unit)
                merged = bl + b"".join(tails) if bytes_mode else bl + [x for t in tails for x in t]
                if bytes_mode:
                    return Array(base.type, (), merged, base.own_storage)
                return self._new_array(base, merged)
        win = res.decide(unit, base, versions, eq=eq, show=_show)
        return win


# ---------------------------------------------------------------- stringlookup

def _lookup_texts(inst):
    blob = bytes(inst["Text"].data)
    out = {}
    for li, lang in enumerate(inst["Languages"]):
        if len(lang["SortedDialogueLines"]):
            raise CannotMerge("stringlookup with dialogue lines")
        for p in lang["SortedPairs"]:
            o = p["TextOffset"]
            e = blob.find(b"\0", o)
            if e < 0:
                raise CannotMerge("unterminated string in stringlookup")
            out[(li, p["Hash"])] = blob[o:e]
    return out, blob


def merge_lookup(base, versions, res):
    """base: decoded StringLookup | None; versions [(mod, decoded)]. Returns the merged value (a new Struct) or a version."""
    proto = base if base is not None else versions[0][1]
    for _, v in versions:
        if len(v["Languages"]) != len(proto["Languages"]):
            raise CannotMerge("stringlookup language counts differ")
    bt, bblob = _lookup_texts(base) if base is not None else ({}, b"")
    vt = [(m, _lookup_texts(v)[0]) for m, v in versions]
    keys = list(bt) + [k for k in dict.fromkeys(k for _, d in vt for k in d) if k not in bt]
    merged = {}
    for k in keys:
        r = res.decide("text:%d/%08x" % (k[0], k[1]), bt.get(k, ABSENT), [(m, d.get(k, ABSENT)) for m, d in vt],
                       show=lambda v: v if v is ABSENT else short(v.decode("utf-8", "replace")))
        if r is not ABSENT:
            merged[k] = r
    blob, added = bytearray(bblob), {}
    langs = []
    for li, lang in enumerate(proto["Languages"]):
        pairs = []
        for (l2, h), s in merged.items():
            if l2 != li:
                continue
            if bt.get((l2, h)) == s and base is not None:
                off = next(p["TextOffset"] for p in base["Languages"][li]["SortedPairs"] if p["Hash"] == h)
            else:
                if s not in added:
                    added[s] = len(blob)
                    blob += s + b"\0"
                off = added[s]
            pairs.append((h, off))
        proto_pair = (base or proto)["Languages"][li]["SortedPairs"]
        if not len(proto_pair):
            proto_pair = next((v["Languages"][li]["SortedPairs"] for _, v in versions if len(v["Languages"][li]["SortedPairs"])), proto_pair)
        items = []
        for h, off in sorted(pairs):
            if not len(proto_pair):
                raise CannotMerge("no prototype pair for stringlookup")
            e = Struct(proto_pair[0].type, dict(proto_pair[0]), proto_pair[0].raw)
            e["Hash"], e["TextOffset"] = h, off
            items.append(e)
        nl = Struct(lang.type, dict(lang), lang.raw)
        nl["SortedPairs"] = Array(lang["SortedPairs"].type, items, None, lang["SortedPairs"].own_storage)
        langs.append(nl)
    out = Struct(proto.type, dict(proto), proto.raw)
    out["Languages"] = Array(proto["Languages"].type, langs, None, proto["Languages"].own_storage)
    out["Text"] = Array(proto["Text"].type, (), bytes(blob), proto["Text"].own_storage)
    return out


def lookup_equal(a, b):
    try:
        return _lookup_texts(a)[0] == _lookup_texts(b)[0]
    except CannotMerge:
        return False


# ---------------------------------------------------------------- adapter

def decode_adf(d, fit=True):
    """(adf, lib, [instance values]). fit=False skips the layout fit (re-encodes every instance, ~80% of the decode time): the
    values compare the same but empty arrays may have the wrong own_storage, so only for values that never reach an output."""
    if len(d) > MAX_BYTES:
        raise CannotMerge("file too large")
    try:
        adf = avadf.load(d)
        lib = adf.type_library()
        vals = [decode_instance(adf, i, lib, fit) for i in adf.instances]
        return adf, lib, vals
    except Exception as e:      # noqa: BLE001  (untrusted bytes)
        raise CannotMerge("not a readable ADF file (%s: %s)" % (type(e).__name__, e))


def _shape(adf):
    return (sorted(t.type_hash for t in adf.types), [(i.name_hash, i.type_hash) for i in adf.instances])


class AdfAdapter(Adapter):
    name = "adf"
    version = 2
    wants_older = True

    def claims(self, path):
        return path.endswith(EXTS)

    def merge(self, path, vanilla, inputs, picks, older=()):
        if vanilla is None:
            raise CannotMerge("vanilla has no such file; no base to merge against")
        dec = Decoded("adf", decode_adf)
        vadf, vlib, vvals = dec(vanilla, vanilla=True)
        ins = []
        for m, d in inputs:
            a, lib, vals = dec(d)
            if _shape(a) != _shape(vadf) or len(vals) != len(vvals):
                raise CannotMerge("mod %s: type table or instance list differs from vanilla" % m)
            ins.append((m, vals))
        res = Resolver([m for m, _ in inputs], picks)
        memo = {}
        special = path.endswith(".stringlookup")
        try:
            if special and len(vvals) == 1:
                merged = [merge_lookup(vvals[0], [(m, v[0]) for m, v in ins], res)]
                same = [m for m, v in ins if lookup_equal(v[0], merged[0])]
            else:
                vm = ValueMerger(res, memo)
                merged = [vm.merge(["inst%d" % i] if len(vvals) > 1 else [], vvals[i], [(m, v[i]) for m, v in ins])
                          for i in range(len(vvals))]
                same = [m for m, v in ins if all(vm.eq(a, b) for a, b in zip(v, merged))]
        except RecursionError:
            raise CannotMerge("value tree too deep")
        notes = res.finish_notes()
        if older:
            notes += self._stale(path, vadf, vvals, [(m, v) for (m, d), (_, v) in zip(inputs, ins) if d != vanilla], older, dec, memo)
        if same:
            return Merged(source=same[-1], conflicts=res.conflicts, notes=notes)
        try:
            dec.drop(vanilla)                   # encoding rewrites the container (and its string table): never reuse it
            encode_instances(vadf, merged, vlib)
            data = vadf.to_bytes()
        except Exception as e:  # noqa: BLE001
            raise CannotMerge("merged ADF could not be encoded (%s: %s)" % (type(e).__name__, e))
        return Merged(data=data, conflicts=res.conflicts, notes=notes)

    def _stale(self, path, vadf, vvals, ins, older, dec, memo):
        """Units where a mod equals a superseded vanilla copy (deep three-way runs against the older copy and the mods).
        `ins` = the mods that differ from vanilla (the others record nothing); the mod pass only visits the paths where the
        older copy differs from vanilla."""
        notes, rec_m, rec_focus = [], None, None
        if not ins:
            return notes
        lookup = path.endswith(".stringlookup") and len(vvals) == 1
        nofit = Decoded("adf-nofit", lambda d: decode_adf(d, fit=False))

        def run(res, versions, focus=None):
            if lookup:
                merge_lookup(vvals[0], [(m, v[0]) for m, v in versions], res)
            else:
                vm = ValueMerger(res, memo, focus)
                for i in range(len(vvals)):
                    vm.merge(["inst%d" % i] if len(vvals) > 1 else [], vvals[i], [(m, v[i]) for m, v in versions])
        for arc, od in older:
            try:
                oadf, _, ovals = dec.local.get(od) or nofit(od)
                if _shape(oadf) != _shape(vadf):
                    continue
                ro = Resolver(["older"], {}, deep=True)
                run(ro, [("older", ovals)])
                if not ro.rec:
                    continue
                if rec_m is None or (not lookup and not focus_of(ro.rec) <= rec_focus):
                    rf = None if lookup else (focus_of(ro.rec) | (rec_focus or set()))
                    rm = Resolver([m for m, _ in ins], {}, deep=True)
                    run(rm, ins, rf)
                    rec_m, rec_focus = rm.rec, rf
            except (CannotMerge, RecursionError):
                continue
            notes += stale_notes(arc, stale_from_rec(ro.rec, rec_m, lambda a, b: veq(a, b, memo)))
        return notes


def install():
    register(AdfAdapter())
