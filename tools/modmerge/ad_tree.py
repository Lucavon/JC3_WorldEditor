"""RTPC tree adapter (.blo, .epe) and property-file adapter (TPropertyFile .bin): three-way merge of node trees.

Both formats decode to the same small tree (GNode: a name, properties keyed by hash, children). Units:
- a child node, keyed by its `_object_id` property when it has one (RTPC), else by its name hash (+ occurrence number for
  repeated names); a node is added, deleted or edited as a whole, or merged recursively when several mods edited inside it;
- a property, keyed by its name hash inside its node; its value is (type, raw value).
Per node: vanilla's order first, then added items in mod order; when every list involved was sorted by key (the island
builder sorts root children by name hash), the result is sorted too. A node one mod deleted and another edited is a conflict
(unit = the node). Encoding is only done when the merged tree differs semantically from every mod's tree; otherwise that
mod's file is returned verbatim.
"""
import hashlib
import operator
import os
import struct
import sys

from .adapters import Adapter, CannotMerge, Merged, register
from .ad_common import ABSENT, Decoded, Resolver, focus_of, stale_from_rec, stale_notes

RE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "re")
if RE not in sys.path:
    sys.path.insert(0, RE)
import propfile  # noqa: E402
import rtpc  # noqa: E402

MAX_BYTES = 512 << 20
MAX_NODES = 1_000_000
OID = 0xCFFF8405                    # hashlittle("_object_id"), RTPC type 13 (2 x u32)


class GNode:
    __slots__ = ("name", "props", "children", "_dig")

    def __init__(self, name, props, children):
        self.name = name
        self.props = props              # [(key, value)]; keys unique per node
        self.children = children
        self._dig = None


_first = operator.itemgetter(0)


def digest(n):
    """Order-insensitive content hash of a subtree (memoised on the node)."""
    if n._dig is None:
        props = n.props
        if len(props) > 1:
            try:
                props = sorted(props, key=_first)           # canonical order (keys are hashes); mixed key types: by repr
            except TypeError:
                props = sorted(props, key=lambda p: repr(p[0]))
        h = hashlib.sha1(repr((n.name, props)).encode())
        if n.children:
            for d in sorted([digest(c) for c in n.children]):
                h.update(d)
        n._dig = h.digest()
    return n._dig


def child_keys(nodes, keyfn):
    seen, out = {}, []
    for n in nodes:
        k = keyfn(n)
        i = seen.get(k, 0)
        seen[k] = i + 1
        out.append(k + (i,))
    return out


def fmt_key(k):
    kind, v, occ = k
    s = ("id:" + v.hex()) if kind == "o" else "%08x" % v
    return s + ("#%d" % occ if occ else "")


def is_sorted(keys):
    return all(a <= b for a, b in zip(keys, keys[1:]))


class TreeMerger:
    def __init__(self, res, keyfn, show, focus=None):
        self.res, self.keyfn, self.show = res, keyfn, show
        self.focus = focus              # deep passes only: unit-path prefixes worth visiting (ad_common.focus_of), None = all

    def _d(self, n):
        return digest(n) if n is not ABSENT and n is not None else None

    def merge(self, path, base, versions):
        """base: GNode | None; versions: [(mod, GNode)] (all present). Returns the merged GNode (may be a shared input)."""
        db = self._d(base)
        changed = [(m, n) for m, n in versions if digest(n) != db]
        if not changed:
            return base
        res = self.res
        if not res.deep and len({digest(n) for _, n in changed}) == 1:
            return changed[-1][1]
        unit = "obj:" + ("/".join(path) or "(root)")
        bname = base.name if base is not None else ABSENT
        name = res.decide(unit + "/name", bname, [(m, n.name) for m, n in versions], show=lambda v: "%08x" % v if isinstance(v, int) else repr(v))
        # properties
        bprops = dict(base.props) if base is not None else {}
        vprops = [(m, dict(n.props)) for m, n in versions]
        keys = list(bprops)
        keys += [k for k in dict.fromkeys(k for _, d in vprops for k in d) if k not in bprops]
        props = []
        for k in keys:
            v = res.decide("%s/prop:%s" % (unit, k if isinstance(k, str) else "%08x" % k),
                           bprops.get(k, ABSENT), [(m, d.get(k, ABSENT)) for m, d in vprops], show=self.show)
            if v is not ABSENT:
                props.append((k, v))
        if is_sorted([k for k, _ in (base.props if base is not None else [])]) and all(
                is_sorted([k for k, _ in n.props]) for _, n in versions):
            props.sort(key=lambda p: p[0])
        # children
        bkeys = child_keys(base.children, self.keyfn) if base is not None else []
        bmap = dict(zip(bkeys, base.children)) if base is not None else {}
        vmaps, allsorted = [], base is None or is_sorted([c.name for c in base.children])
        for m, n in versions:
            ks = child_keys(n.children, self.keyfn)
            vmaps.append((m, dict(zip(ks, n.children))))
            allsorted = allsorted and is_sorted([c.name for c in n.children])
        ckeys = list(bmap)
        ckeys += [k for k in dict.fromkeys(k for _, d in vmaps for k in d) if k not in bmap]
        kids = []
        for k in ckeys:
            r = self._child(path + [fmt_key(k)], bmap.get(k), [(m, d.get(k, ABSENT)) for m, d in vmaps])
            if r is not ABSENT:
                kids.append(r)
        if allsorted:
            kids.sort(key=lambda c: c.name)
        return GNode(name, props, kids)

    def _child(self, path, base, versions):
        if self.focus is not None and "obj:" + "/".join(path) not in self.focus:
            return base if base is not None else ABSENT
        present = [(m, n) for m, n in versions if n is not ABSENT]
        if self.res.deep:
            self.res.rec["obj:" + "/".join(path)] = {m: (digest(n) if n is not ABSENT else ABSENT) for m, n in versions
                                                     if (n is ABSENT) != (base is None) or (n is not ABSENT and base is not None and digest(n) != digest(base))}
        if base is None:
            if not self.res.deep and len({digest(n) for _, n in present}) == 1:
                return present[-1][1]
            return self.merge(path, None, present)
        deleted = [m for m, n in versions if n is ABSENT]
        db = digest(base)
        edited = [(m, n) for m, n in present if digest(n) != db]
        if not deleted:
            return self.merge(path, base, present) if edited else base
        if not edited:
            return ABSENT
        unit = "obj:" + "/".join(path)
        win, how = self.res._winner(unit, deleted + [m for m, _ in edited])
        self.res.conflict(unit, {**{m: "(deleted)" for m in deleted}, **{m: "(edited)" for m, _ in edited}}, win, how)
        if win in deleted:
            return ABSENT
        return self.merge(path, base, present)


def _stale(vanilla, mods, older, decode, keyfn, show):
    """Notes for units where a mod equals a superseded vanilla copy: merge vanilla against the older copy and against the mods
    in 'deep' mode (every changed leaf recorded), then intersect. `mods` = [(mod, tree)] of the mods that differ from vanilla
    (the others record nothing); the mod pass only visits the subtrees where the older copy differs from vanilla."""
    notes, rec_m, rec_focus = [], None, None
    if not mods:
        return notes
    for arc, od in older:
        try:
            ot = decode(od)
            ro = Resolver(["older"], {}, deep=True)
            TreeMerger(ro, keyfn, show).merge([], vanilla, [("older", ot)])
            if not ro.rec:
                continue
            focus = focus_of(ro.rec)
            if rec_m is None or not focus <= rec_focus:
                rf = focus if rec_m is None else rec_focus | focus
                rm = Resolver([m for m, _ in mods], {}, deep=True)
                TreeMerger(rm, keyfn, show, rf).merge([], vanilla, mods)
                rec_m, rec_focus = rm.rec, rf
        except (CannotMerge, RecursionError):
            continue
        notes += stale_notes(arc, stale_from_rec(ro.rec, rec_m, lambda a, b: a == b))
    return notes


def _merge_trees(vanilla, inputs, picks, keyfn, show):
    res = Resolver([m for m, _ in inputs], picks)
    tm = TreeMerger(res, keyfn, show)
    root = tm.merge([], vanilla, inputs)
    srcs = [m for m, t in inputs if digest(t) == digest(root)]
    return root, (srcs[-1] if srcs else None), res


# ---------------------------------------------------------------- RTPC

def _rtpc_budget(d):
    """Reject files whose node graph reaches more than MAX_NODES nodes (shared child offsets can make a tiny file explode)."""
    stack, seen = [8], 0
    while stack:
        off = stack.pop()
        seen += 1
        if seen > MAX_NODES:
            raise CannotMerge("RTPC node graph too large")
        _, data, np_, nc = struct.unpack_from("<IIHH", d, off)
        c = (data + 9 * np_ + 3) & ~3
        stack += [c + 12 * i for i in range(nc)]


def rtpc_to_g(n):
    return GNode(n.name, [(h, (t, v)) for h, t, v in n.props], [rtpc_to_g(c) for c in n.children])


def g_to_rtpc(g):
    return rtpc.Node(g.name, [(h, t, v) for h, (t, v) in g.props], [g_to_rtpc(c) for c in g.children])


def _rtpc_key(n):
    for h, (t, v) in n.props:
        if h == OID and t == 13:
            return ("o", bytes(v))
    return ("n", n.name)


def _rtpc_show(v):
    if v is ABSENT:
        return "<absent>"
    t, raw = v
    if t == 1:
        return "int %d" % struct.unpack("<i", raw)[0]
    if t == 2:
        return "float %g" % struct.unpack("<f", raw)[0]
    if t == 3:
        return "str %r" % raw.decode("latin-1")[:50]
    return "t%d %s" % (t, raw.hex() if len(raw) <= 24 else raw[:24].hex() + "...")


def decode_rtpc(d):
    if len(d) > MAX_BYTES:
        raise CannotMerge("file too large")
    try:
        _rtpc_budget(d)
        return rtpc_to_g(rtpc.parse(d))
    except CannotMerge:
        raise
    except Exception as e:      # noqa: BLE001  (untrusted bytes: any decode problem = fall back to a whole-file decision)
        raise CannotMerge("not a readable RTPC file (%s: %s)" % (type(e).__name__, e))


def _vanilla_rtpc(d):
    v = decode_rtpc(d)
    if rtpc.build(g_to_rtpc(v)) != d:
        raise CannotMerge("vanilla file does not rebuild byte for byte")
    return v


class RtpcAdapter(Adapter):
    name = "rtpc"
    version = 2
    wants_older = True

    def claims(self, path):
        return path.endswith((".blo", ".epe"))

    def merge(self, path, vanilla, inputs, picks, older=()):
        dec = Decoded("rtpc", decode_rtpc)
        v = None
        if vanilla is not None:
            v = Decoded("rtpc-vanilla", _vanilla_rtpc)(vanilla, vanilla=True)
            dec.local[vanilla] = v                  # a mod shipping vanilla's bytes shares the decode
        ins = [(m, dec(d)) for m, d in inputs]
        try:
            root, src, res = _merge_trees(v, ins, picks, _rtpc_key, _rtpc_show)
        except RecursionError:
            raise CannotMerge("tree too deep")
        notes = res.finish_notes()
        if older and v is not None:
            notes += _stale(v, [(m, t) for (m, d), (_, t) in zip(inputs, ins) if d != vanilla], older, dec, _rtpc_key, _rtpc_show)
        if src is not None:
            return Merged(source=src, conflicts=res.conflicts, notes=notes)
        return Merged(data=rtpc.build(g_to_rtpc(root)), conflicts=res.conflicts, notes=notes)


# ---------------------------------------------------------------- property files

def _tup(v):
    return tuple(v) if isinstance(v, list) else v


def prop_to_g(d, name=0):
    return GNode(name, [(k, (t, _tup(v))) for k, (t, v) in d["values"].items()],
                 [prop_to_g(c, int(k, 16)) for k, c in d["children"].items()])


def g_to_prop(g, name=0):
    return {"values": {k: (t, list(v) if isinstance(v, tuple) else v) for k, (t, v) in g.props},
            "children": {"%08X" % c.name: g_to_prop(c) for c in g.children}}


def _prop_show(v):
    if v is ABSENT:
        return "<absent>"
    t, x = v
    s = repr(x) if t != 14 else "%d events" % len(x)
    return "t%d %s" % (t, s if len(s) <= 60 else s[:57] + "...")


def decode_prop(d):
    if len(d) > MAX_BYTES:
        raise CannotMerge("file too large")
    try:
        r = propfile.Reader(d)
        root = r.node()
        if r.o != len(d):
            raise CannotMerge("property file has %d unparsed trailing bytes" % (len(d) - r.o))
        return prop_to_g(root)
    except CannotMerge:
        raise
    except Exception as e:      # noqa: BLE001
        raise CannotMerge("not a readable property file (%s: %s)" % (type(e).__name__, e))


def _vanilla_prop(d):
    v = decode_prop(d)
    if propfile.write_node(g_to_prop(v)) != d:
        raise CannotMerge("vanilla file does not rewrite byte for byte")
    return v


def _prop_key(n):
    return ("n", n.name)


class PropfileAdapter(Adapter):
    name = "propfile"
    version = 2
    wants_older = True

    def claims(self, path):
        return path.endswith(".bin") and path.split("/")[0] in ("locations", "dlc", "settings")

    def merge(self, path, vanilla, inputs, picks, older=()):
        dec = Decoded("prop", decode_prop)
        v = None
        if vanilla is not None:
            v = Decoded("prop-vanilla", _vanilla_prop)(vanilla, vanilla=True)
            dec.local[vanilla] = v
        ins = [(m, dec(d)) for m, d in inputs]
        try:
            root, src, res = _merge_trees(v, ins, picks, _prop_key, _prop_show)
        except RecursionError:
            raise CannotMerge("tree too deep")
        notes = res.finish_notes()
        if older and v is not None:
            notes += _stale(v, [(m, t) for (m, d), (_, t) in zip(inputs, ins) if d != vanilla], older, dec, _prop_key, _prop_show)
        if src is not None:
            return Merged(source=src, conflicts=res.conflicts, notes=notes)
        return Merged(data=propfile.write_node(g_to_prop(root)), conflicts=res.conflicts, notes=notes)


def install():
    for a in (RtpcAdapter(), PropfileAdapter()):
        register(a)
