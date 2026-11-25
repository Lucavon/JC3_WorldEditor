"""base_edit layer (M5, editor-gap-plan §3.4 / §3.6, docs/modmerge.md "Base edits"): edits to objects a mod doesn't own.

A mod may carry `base_edit.json` next to its `mod.json` (or in its dropzone-layout root). Its edits address any `.blo` object
of the world by its stable id, whoever put it there (vanilla, another installed mod), and the merger applies them **on top of
merge(vanilla, mods)**: after every file decision, before the companion paths (a bundle's `.toc` follows the edited bundle).

    {"format": "jc3-base-edit", "version": 1,
     "edits": [
      {"target": "locations/world_locations/51x49/51x49_house:ec42983c279a", "op": "move", "offset": [0, 0, 4]},
      {"target": "<location>:<objectid48>", "op": "move", "position": [x, y, z], "yaw": 90},   # or "world": [16 floats]
      {"target": "<location>:<objectid48>", "op": "set", "props": {"name": "crate", "0x7D3A868C": 12, "flag": null}},
      {"target": "<location>:<objectid48>", "op": "restore", "props": ["world"]},              # or "all": back to vanilla
      {"target": "<location>:<objectid48>", "op": "delete", "expect": {"class": "CRigidObject"}}]}

Ids (world-census.md "Stable object ids"): `<location>` is the location's index `file` (path without extension, any case) or
its index key `0x%08X` (= hashlittle(file)); `<objectid48>` = `(a << 16) | (b & 0xFFFF)` of the node's `_object_id` (unique
world-wide over all 10.77 M nodes at every depth). The object is looked up in the location's `.nl`, then `.bl` (every `.blo`
entry, `<location>.blo` first), then the top-level `<location>.blo`, in the merged result (or vanilla when no mod ships it).

Ops (applied per mod in file order to that mod's copy of the object, so one mod's moves compose):
- `move`: the `world` matrix (t8, row-vector, row 3 = position; for a nested node it is relative to its parent): `offset`
  adds, `position` sets row 3, `world` replaces all 16 values; `yaw` (degrees, +90 turns +X to -Z) turns the basis.
- `set`: properties by name (hashed) or `0x%08X` hash; a JSON value is encoded with the property's existing type, a new
  property needs `{"type": t, "value": v}`, any value can be raw `{"type": t, "hex": "..."}`; `null` removes the property.
- `restore`: the listed properties (or `"all"`) back to vanilla's values; orphaned when vanilla has no such object.
- `delete`: removes the node and its subtree.
- `expect` (any op): `{"class": ..., "name": ...}` must match the object, else the edit is orphaned (id reuse guard).

Conflicts (ad_common rules, per unit `edit:<oid>/prop:<hash>`; for a bundle the units are prefixed `entry:<blo>/`): edits apply
over whatever the merged mods left (overriding a mod's value is the point and is not a conflict; the record keeps the three
values vanilla / base / final). Two mods setting a unit differently = conflict, later mod or profile pick
(`picks[<container path>][<unit>]`, `picks[path]["edit:<oid>"]` for the whole object) wins. A delete against another mod's
edit of the same object = conflict on `edit:<oid>`. A target that is not found (object or location gone, mod removed, expect
failed) is **orphaned**: reported as a warning, never an error.

Untrusted input: the file is size and count bounded and validated before anything is decoded; values are encoded only from
validated JSON; containers are decoded with our parsers (`rtpc`, `ad_sarc`) and must rebuild byte for byte before an edit
re-encodes them.
"""
import hashlib
import json
import math
import os
import re
import struct

import numpy as np

from .adapters import CannotMerge
from .ad_common import ABSENT, Resolver
from . import ad_sarc, ad_tree  # noqa: F401  (ad_tree puts tools/re on sys.path)
import rtpc  # noqa: E402
from hash_names import hashlittle  # noqa: E402

FILE = "base_edit.json"
FORMAT = "jc3-base-edit"
VERSION = 3                     # part of the cache key: bump when the result for the same inputs could change
MAX_FILE = 16 << 20
MAX_EDITS = 100_000
OID, CLASS, NAME, WORLD = 0xCFFF8405, 0x1473B179, 0xD31AB684, 0x6CA6D4B9
FILE_H = hashlittle(b"file")
OPS = ("move", "set", "restore", "delete")
TARGET_RX = re.compile(r"^(?P<loc>[^:]{1,400}):(?:mdic(?P<mdic>nl|fl):(?P<idx>\d{1,7})|(?:0x)?(?P<oid>[0-9a-fA-F]{1,12}))$")
KEY_RX = re.compile(r"^0x[0-9a-fA-F]{8}$")
HASH_RX = re.compile(r"^0x[0-9a-fA-F]{8}$")
LOC_RX = re.compile(r"^[a-z0-9_./\-]+$")
DLCS = ["bavarium_sea_heist", "mech_land_assault", "skin_flame", "sky_fortress", "v0300_preorder", "v0604_preorder",
        "v0805_sportmech", "v1401_preorder", "w142_preorder", "w163_preorder", "w901_scorpiongun"]
KNOWN = {h: n for n, h in ((n, hashlittle(n.encode())) for n in
                           ("world", "name", "_class", "filename", "effect", "_object_id"))}
KNOWN.update({OID: "_object_id", CLASS: "_class", NAME: "name", WORLD: "world"})
TYPE_N = {4: 2, 5: 3, 6: 4, 8: 16}
LIGHT_LIST = "global/all_lightobjects.light_infoc"       # O6b: the distant-light dots follow a moved / deleted light
LIGHT_CLASS = b"CDynamicLightObject"


class EditFileError(Exception):
    """base_edit.json is unusable (the mod is refused, like a failed `checks`)."""


class Orphan(Exception):
    """One edit can't be applied (reported, the merge goes on)."""


# ---------------------------------------------------------------- the file

class Edit:
    __slots__ = ("mod", "n", "target", "loc", "oid", "op", "args", "expect")

    def __init__(self, mod, n, target, loc, oid, op, args, expect):
        self.mod, self.n, self.target, self.loc, self.oid, self.op, self.args, self.expect = \
            mod, n, target, loc, oid, op, args, expect

    def canon(self):
        return [self.mod, self.n, self.target, self.op, self.args, self.expect]


def prop_hash(name):
    if HASH_RX.match(name):
        return int(name[2:], 16)
    return hashlittle(name.encode("utf-8"))


def prop_label(h, given=None):
    return given or KNOWN.get(h) or "0x%08X" % h


def _num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _nums(v, n):
    return isinstance(v, list) and len(v) == n and all(_num(x) for x in v)


def _json_ok(v, depth=0):
    """Plain JSON of bounded depth (values are validated per type when they are encoded)."""
    if depth > 4:
        return False
    if v is None or isinstance(v, (bool, str)) or _num(v):
        return not isinstance(v, str) or len(v) <= 1 << 16
    if isinstance(v, list):
        return len(v) <= 1 << 16 and all(_json_ok(x, depth + 1) for x in v)
    if isinstance(v, dict):
        return len(v) <= 8 and all(isinstance(k, str) and _json_ok(x, depth + 1) for k, x in v.items())
    return False


def parse_target(s):
    """'<location>:<objectid48>' -> (location path (lower case, '/') or index key int, oid48 int); a static building
    '<location>:mdic<nl|fl>:<index>' -> (location, ("nl" | "fl", index))."""
    m = TARGET_RX.match(s) if isinstance(s, str) else None
    if not m:
        raise ValueError("target must be '<location>:<objectid48 hex>' or '<location>:mdic<nl|fl>:<index>'")
    loc = m.group("loc").strip().replace("\\", "/").lower()
    if KEY_RX.match(loc):
        loc = int(loc[2:], 16)
    else:
        for ext in (".nl", ".fl", ".bl", ".blo"):
            if loc.endswith(ext):
                loc = loc[:-len(ext)]
                break
        if not LOC_RX.match(loc) or loc.startswith("/") or any(p in ("", ".", "..") for p in loc.split("/")):
            raise ValueError("bad location %r" % m.group("loc"))
    if m.group("mdic"):
        return loc, (m.group("mdic"), int(m.group("idx")))
    return loc, int(m.group("oid"), 16)


def _check(op, a):
    if op == "move":
        given = [k for k in ("offset", "position", "world") if k in a]
        if len(given) != 1:
            raise ValueError("move needs exactly one of offset / position / world")
        k = given[0]
        if not _nums(a[k], 16 if k == "world" else 3):
            raise ValueError("move %s: %d finite numbers expected" % (k, 16 if k == "world" else 3))
        if "yaw" in a and (k == "world" or not _num(a["yaw"])):
            raise ValueError("yaw is a number of degrees, not with 'world'")
        extra = set(a) - {k, "yaw", "linked"}
    elif op == "set":
        p = a.get("props")
        if not isinstance(p, dict) or not p or len(p) > 4096:
            raise ValueError("set needs props {name: value}")
        for k, v in p.items():
            if not (0 < len(k) <= 200) or not _json_ok(v):
                raise ValueError("bad property %r" % k[:40])
            if isinstance(v, dict):
                if not isinstance(v.get("type"), int) or not (0 <= v["type"] <= 14) or \
                        set(v) not in ({"type", "value"}, {"type", "hex"}):
                    raise ValueError("property %r: {type, value} or {type, hex}" % k[:40])
        extra = set(a) - {"props"}
    elif op == "restore":
        p = a.get("props", "all")
        if p != "all" and not (isinstance(p, list) and p and all(isinstance(x, str) and 0 < len(x) <= 200 for x in p)):
            raise ValueError("restore props: a list of names or \"all\"")
        extra = set(a) - {"props"}
    else:
        extra = set(a) - {"linked"}
    if "linked" in a and not isinstance(a["linked"], bool):
        raise ValueError("linked: true or false")
    if extra:
        raise ValueError("unknown field(s) %s" % ", ".join(sorted(extra)))


def parse(raw, mod):
    """bytes of base_edit.json -> [Edit]. Raises EditFileError."""
    if len(raw) > MAX_FILE:
        raise EditFileError("%s larger than %d MiB" % (FILE, MAX_FILE >> 20))
    try:
        doc = json.loads(raw.decode("utf-8-sig"))
    except (ValueError, UnicodeDecodeError) as e:
        raise EditFileError("%s is not JSON (%s)" % (FILE, e))
    if not isinstance(doc, dict) or doc.get("format", FORMAT) != FORMAT or doc.get("version", 1) != 1 or \
            not isinstance(doc.get("edits"), list):
        raise EditFileError("%s needs {\"format\": %r, \"version\": 1, \"edits\": [...]}" % (FILE, FORMAT))
    if len(doc["edits"]) > MAX_EDITS:
        raise EditFileError("%s: more than %d edits" % (FILE, MAX_EDITS))
    out = []
    for n, e in enumerate(doc["edits"]):
        try:
            if not isinstance(e, dict):
                raise ValueError("not an object")
            loc, oid = parse_target(e.get("target"))
            op = e.get("op")
            if op not in OPS:
                raise ValueError("op must be one of %s" % ", ".join(OPS))
            exp = e.get("expect")
            static = isinstance(oid, tuple)
            if static and op == "set":
                raise ValueError("a static building (mdic target) can be moved, deleted or restored, not set")
            if static and exp is not None and not (
                    isinstance(exp, dict) and set(exp) <= {"model", "position"} and
                    isinstance(exp.get("model", ""), str) and len(exp.get("model", "")) <= 400 and
                    ("position" not in exp or _nums(exp["position"], 3))):
                raise ValueError("expect for a static: {model: <.lod name>, position: [x, y, z]}")
            if not static and exp is not None and not (isinstance(exp, dict) and set(exp) <= {"class", "name"} and
                                                       all(isinstance(v, str) and len(v) <= 200 for v in exp.values())):
                raise ValueError("expect: {class, name} strings")
            if "note" in e and not (isinstance(e["note"], str) and len(e["note"]) <= 2000):
                raise ValueError("note: a string of up to 2000 characters")
            args = {k: v for k, v in e.items() if k not in ("target", "op", "expect", "note")}
            _check(op, args)
        except ValueError as x:
            raise EditFileError("%s edit #%d: %s" % (FILE, n, x))
        out.append(Edit(mod, n, e["target"], loc, oid, op, args, exp))
    return out


def load(mod):
    """The mod's edits ([] without a base_edit.json). Looks in its dropzone-layout root and the folders above it up to the
    mod folder (`mod.home`)."""
    for d in mod.home:
        p = os.path.join(d, FILE)
        if os.path.isfile(p) and not os.path.islink(p):
            if os.path.getsize(p) > MAX_FILE:
                raise EditFileError("%s larger than %d MiB" % (FILE, MAX_FILE >> 20))
            with open(p, "rb") as f:
                return parse(f.read(), mod.name), p
    return [], None


# ---------------------------------------------------------------- values

def enc(t, v):
    """JSON value -> RTPC raw value of type t (rtpc.Node props: PRIM = 4 raw bytes, strings without NUL, arrays with count)."""
    if isinstance(v, dict):
        if "hex" in v:
            try:
                return bytes.fromhex(v["hex"])
            except (TypeError, ValueError):
                raise Orphan("bad hex value")
        v = v["value"]
    try:
        if t == 0:
            return struct.pack("<I", v)
        if t == 1:
            return struct.pack("<i", v)
        if t == 2:
            if not _num(v):
                raise ValueError
            return struct.pack("<f", v)
        if t == 3:
            b = v.encode("utf-8")
            if b"\0" in b:
                raise ValueError
            return b
        if t in TYPE_N:
            if not _nums(v, TYPE_N[t]):
                raise ValueError
            return struct.pack("<%df" % TYPE_N[t], *v)
        if t == 9:
            return struct.pack("<I%di" % len(v), len(v), *v)
        if t == 10:
            if not all(_num(x) for x in v):
                raise ValueError
            return struct.pack("<I%df" % len(v), len(v), *v)
        if t == 11:
            b = bytes.fromhex(v) if isinstance(v, str) else bytes(v)
            return struct.pack("<I", len(b)) + b
        if t == 13:
            x = int(v, 16) if isinstance(v, str) else v
            if not 0 <= x < 1 << 48:
                raise ValueError
            return struct.pack("<II", x >> 16, x & 0xFFFF)
        if t == 14:
            return struct.pack("<I", len(v)) + b"".join(struct.pack("<II", a, b) for a, b in v)
    except (TypeError, ValueError, OverflowError, struct.error):
        raise Orphan("value %s does not fit type %d" % (json.dumps(v)[:60], t))
    raise Orphan("type %d can only be set as {type, hex}" % t)


def dec(v):
    """(type, raw) -> a JSON value for the report (None = absent)."""
    if v is ABSENT or v is None:
        return None
    t, raw = v
    try:
        if t == 0:
            return struct.unpack("<I", raw)[0]
        if t == 1:
            return struct.unpack("<i", raw)[0]
        if t == 2:
            return _f(struct.unpack("<f", raw)[0])
        if t == 3:
            return raw.decode("utf-8", "replace")
        if t in TYPE_N:
            return [_f(x) for x in struct.unpack("<%df" % TYPE_N[t], raw)]
        if t in (9, 10):
            n = struct.unpack_from("<I", raw)[0]
            vals = struct.unpack_from("<%d%s" % (n, "i" if t == 9 else "f"), raw, 4)
            return list(vals) if t == 9 else [_f(x) for x in vals]
        if t == 11:
            n = struct.unpack_from("<I", raw)[0]
            if len(raw) == 4 + n:
                return raw[4:].hex()
        if t == 13:
            a, b = struct.unpack("<II", raw)
            return "%012x" % ((a << 16) | (b & 0xFFFF))
        if t == 14:
            n = struct.unpack_from("<I", raw)[0]
            v = struct.unpack_from("<%dI" % (2 * n), raw, 4)
            return [[v[i], v[i + 1]] for i in range(0, 2 * n, 2)]
    except struct.error:
        pass
    return {"type": t, "hex": raw.hex() if len(raw) <= 256 else raw[:256].hex() + "..."}


def _f(x):
    return float("%.7g" % x) if math.isfinite(x) else repr(x)


def _show(v):
    if v is ABSENT:
        return "<absent>"
    if v[0] == 8:
        m = struct.unpack("<16f", v[1])
        return "pos (%.2f, %.2f, %.2f)" % m[12:15]
    return json.dumps(dec(v))[:60]


def oid_of(node):
    for h, t, v in node.props:
        if h == OID and t == 13:
            a, b = struct.unpack("<II", v)
            return (a << 16) | (b & 0xFFFF)
    return None


def index(root):
    """{oid48: (node, parent)} over every node at every depth (first occurrence wins)."""
    out, stack = {}, [(root, None)]
    while stack:
        n, p = stack.pop()
        k = oid_of(n)
        if k is not None and k not in out:
            out[k] = (n, p)
        stack.extend((c, n) for c in reversed(n.children))
    return out


def _yaw(deg):
    a = math.radians(deg)
    c, s = math.cos(a), math.sin(a)
    return np.array([[c, 0, -s], [0, 1, 0], [s, 0, c]])     # row vectors: +90 turns +X (1,0,0) to -Z


def _get(state, h):
    return state.get(h, ABSENT)


def apply_ops(edits, base, vanilla):
    """One mod's edits of one object, in order, on a copy of its properties. base / vanilla: {hash: (type, raw)} (vanilla None
    when vanilla has no such object). Returns (state, deleted, [(edit, None or orphan reason)], {hash: given name})."""
    state, deleted, done, names = dict(base), False, [], {}
    for e in edits:
        try:
            if e.op == "move":
                w = state.get(WORLD)
                if w is None or w[0] != 8:
                    raise Orphan("object has no world matrix")
                M = np.frombuffer(w[1], "<f4").reshape(4, 4).astype(np.float64)
                if "world" in e.args:
                    M = np.array(e.args["world"], np.float64).reshape(4, 4)
                else:
                    if "yaw" in e.args:
                        M[:3, :3] = M[:3, :3] @ _yaw(e.args["yaw"])
                    if "offset" in e.args:
                        M[3, :3] += e.args["offset"]
                    else:
                        M[3, :3] = e.args["position"]
                state[WORLD] = (8, M.astype("<f4").tobytes())
            elif e.op == "xform":                       # internal: an object linked to a moved one follows it (M @ T)
                w = state.get(WORLD)
                if w is None or w[0] != 8:
                    raise Orphan("linked object has no world matrix")
                M = np.frombuffer(w[1], "<f4").reshape(4, 4).astype(np.float64) @ e.args["T"]
                state[WORLD] = (8, M.astype("<f4").tobytes())
            elif e.op == "set":
                new = {}
                for k, v in e.args["props"].items():
                    h = prop_hash(k)
                    names[h] = k
                    if v is None:
                        new[h] = ABSENT
                    elif isinstance(v, dict):
                        new[h] = (v["type"], enc(v["type"], v))
                    else:
                        cur = state.get(h) or base.get(h)
                        if cur is None:
                            raise Orphan("property %s is not on the object: give {\"type\": t, \"value\": v}" % k)
                        new[h] = (cur[0], enc(cur[0], v))
                for h, v in new.items():                # all or nothing per edit
                    if v is ABSENT:
                        state.pop(h, None)
                    else:
                        state[h] = v
            elif e.op == "restore":
                if vanilla is None:
                    raise Orphan("vanilla has no such object")
                if e.args.get("props", "all") == "all":
                    state = dict(vanilla)
                else:
                    for k in e.args["props"]:
                        h = prop_hash(k)
                        names[h] = k
                        if h in vanilla:
                            state[h] = vanilla[h]
                        else:
                            state.pop(h, None)
            elif e.op == "delete":
                deleted = True
            done.append((e, None))
        except Orphan as x:
            done.append((e, str(x)))
    return state, deleted, done, names


def moved_matrix(W, args):
    """A move's result for world matrix W (4x4 float64): offset / position / world, yaw about +Y."""
    M = np.array(W, np.float64)
    if "world" in args:
        return np.array(args["world"], np.float64).reshape(4, 4)
    if "yaw" in args:
        M[:3, :3] = M[:3, :3] @ _yaw(args["yaw"])
    if "offset" in args:
        M[3, :3] += args["offset"]
    else:
        M[3, :3] = args["position"]
    return M


# ---------------------------------------------------------------- linked objects ("linked": true on move / delete)

LINK_RADIUS = 10.0              # m (horizontal) round the object, as objects_place.group_nodes (prefabs: street lights ...)
ENTITY_ID = 0x73D4D940          # _entity_object_id: shared by a prefab's parts, not a link by itself


def node_links(n):
    """(object ids defined in the subtree, object ids it references, event tokens it uses): objects_place.node_ids."""
    ids, refs, toks = set(), set(), set()
    for m, _ in rtpc.walk(n):
        for h, t, v in m.props:
            if t == 13 and h == OID:
                ids.add(v)
            elif t == 13 and h != ENTITY_ID and v != bytes(8):
                refs.add(v)
            elif t == 14:
                k = struct.unpack_from("<I", v)[0]
                toks.update(v[4 + 8 * i:12 + 8 * i] for i in range(k))
    return ids, refs, toks


def linked_nodes(root, node, radius=LINK_RADIUS):
    """Top-level nodes of the same `.blo` linked to `node` (a top-level node), repeated until nothing joins: linked = it
    references an id of the set (CConstraint bodies, CDamageController master_object, SDCRef), the set references one of its
    ids, or they share an event token; only nodes within `radius` m horizontally (objects_place.group_nodes' rule)."""
    def pos(n):
        w = n.get(WORLD)
        return np.frombuffer(w, "<f4").reshape(4, 4)[3, [0, 2]] if isinstance(w, bytes) and len(w) == 64 else None
    p0 = pos(node)
    if p0 is None:
        return []
    cand = [n for n in root.children if n is not node and pos(n) is not None and np.hypot(*(pos(n) - p0)) <= radius]
    info = {id(n): node_links(n) for n in cand + [node]}
    ids, refs, toks = (set(x) for x in info[id(node)])
    out, grew = [], True
    while grew:
        grew = False
        for n in cand:
            if any(n is o for o in out):
                continue
            i, r, t = info[id(n)]
            if i & refs or r & ids or t & toks:
                out.append(n)
                ids |= i
                refs |= r
                toks |= t
                grew = True
    return out


def obc_corners(obc, b, M):
    """World corners (8, 3) of occluder box b of a location's .obc (u32 1, u32 n, n x (3 half extents + 4x4 matrix)) under M."""
    h = np.frombuffer(bytes(obc[8 + 76 * b:8 + 76 * b + 12]), "<f4").astype(np.float64)
    c = np.array([[x, y, z, 1.0] for x in (-h[0], h[0]) for y in (-h[1], h[1]) for z in (-h[2], h[2])])
    return (c @ M)[:, :3]


# ---------------------------------------------------------------- distant-light list (O6b)

def light_key(a, b):
    """SLightInfo.ObjectID of a light with `_object_id` (a, b): the key CDynamicLightObject::HandleEvent builds
    (docs/research/O6_distant_lod.md 1.3), so a destroyed lamp's dot goes dark."""
    return ((a & 0xFFFF) << 48) | ((a >> 16) << 32) | ((b & 0xFFFF) << 16)


def chain_world(idx, parent):
    """The composed world matrix (row vectors: local @ parent @ ...) of everything above a node (identity at top level)."""
    W, p = np.eye(4), parent
    for _ in range(64):
        if p is None:
            break
        w = p.get(WORLD)
        if isinstance(w, bytes) and len(w) == 64:
            W = W @ np.frombuffer(w, "<f4").reshape(4, 4).astype(np.float64)
        k = oid_of(p)
        p = idx[k][1] if k in idx else None
    return W


def lights_under(node, Wp):
    """[(list key, world position)] of the CDynamicLightObjects at or below `node` (parent chain composed from `Wp`)."""
    out = []

    def rec(n, W0):
        w = n.get(WORLD)
        W = np.frombuffer(w, "<f4").reshape(4, 4).astype(np.float64) @ W0 if isinstance(w, bytes) and len(w) == 64 else W0
        o = n.get(OID)
        if n.get(CLASS) == LIGHT_CLASS and isinstance(o, bytes) and len(o) == 8:
            out.append((light_key(*struct.unpack("<II", o)), W[3, :3].copy()))
        for c in n.children:
            rec(c, W)
    rec(node, Wp)
    return out


# ---------------------------------------------------------------- containers

def containers(loc):
    """Paths that may hold a location's objects, in lookup order: bundles, then the top-level .blo."""
    return [loc + ".nl", loc + ".bl", loc + ".blo"]


class Container:
    """One decoded file that holds objects: a bundle (entries; each `.blo` entry decoded on demand) or a top-level `.blo`."""

    def __init__(self, path, data):
        self.path, self.data = path, data
        self.bundle = path.endswith(ad_sarc.BUNDLE_EXTS)
        self.trees = {}                                 # entry (None for a top-level file) -> (bytes, root, index)
        if self.bundle:
            self.aaf, self.entries = ad_sarc.decode_bundle(data)
        else:
            self.aaf, self.entries = None, [(None, data, len(data))]

    def blo_entries(self, loc):
        if not self.bundle:
            return [None]
        names = [n for n, b, _ in self.entries if b is not None and n.lower().endswith(".blo")]
        own = [n for n in names if n.lower() == loc + ".blo"]
        return own + [n for n in names if n not in own]

    def has(self, entry):
        return any(n == entry and b is not None for n, b, _ in self.entries)

    def tree(self, entry):
        if entry not in self.trees:
            raw = next(b for n, b, _ in self.entries if n == entry)
            if len(raw) > ad_tree.MAX_BYTES:
                raise CannotMerge("file too large")
            try:
                ad_tree._rtpc_budget(raw)
                root = rtpc.parse(raw)
            except CannotMerge:
                raise
            except Exception as e:      # noqa: BLE001  (untrusted bytes)
                raise CannotMerge("not a readable RTPC file (%s: %s)" % (type(e).__name__, e))
            self.trees[entry] = (raw, root, index(root))
        return self.trees[entry]

    def find(self, loc, oid):
        """(True, entry) for the `.blo` entry holding the object (entry None = this top-level file), else (False, None)."""
        for entry in self.blo_entries(loc):
            try:
                _, _, idx = self.tree(entry)
            except CannotMerge:
                continue
            if oid in idx:
                return True, entry
        return False, None

    def encode(self, new_entries):
        """new_entries {entry: bytes} -> the container's new bytes."""
        if not self.bundle:
            return new_entries[None]
        ents = [(n, new_entries.get(n, b), len(new_entries[n]) if n in new_entries else s) for n, b, s in self.entries]
        return ad_sarc.encode_bundle(ents, self.aaf)


# ---------------------------------------------------------------- the pass

def _props(node):
    return {h: (t, v) for h, t, v in node.props}


def _set_props(node, state):
    old = [h for h, _, _ in node.props]
    srt = all(a <= b for a, b in zip(old, old[1:]))
    keep = [h for h in old if h in state] + [h for h in state if h not in set(old)]
    if srt:
        keep.sort()
    node.props = [(h, state[h][0], state[h][1]) for h in keep]


def _cls(node):
    c = node.get(CLASS)
    return c.decode("latin-1") if isinstance(c, bytes) else None


def _name(node):
    c = node.get(NAME)
    return c.decode("latin-1") if isinstance(c, bytes) else None


class EditPass:
    """Applies every selected mod's edits to the merged result. `read(path)` / `sha(path)`: bytes / sha1 (None when absent) of a
    path as merged so far (the plan first, then vanilla); `vread(path)`: vanilla's bytes or None. `store` / `blob_ok` are set
    by core (write a blob and return its sha1 / is a cached blob still there)."""

    def __init__(self, edits, order, picks, read, sha, vread, cache, stamp, index_paths):
        self.edits, self.order, self.picks = edits, list(order), picks
        self.read, self.sha, self.vread, self.cache, self.stamp = read, sha, vread, cache, stamp
        self.index_paths = index_paths
        self.outputs = {}           # path -> {"data": bytes, "edited_by": [mods], "conflicts": [...], "notes": [...]}
        self.records = []           # per (mod, edit): what happened
        self.light_fx = []          # O6b: [list key, new world position or None (deleted), mods] of lights the edits moved / removed
        self.warnings = []
        self.cached = self.computed = 0

    # -- location keys
    def _keys(self):
        return location_keys(self.read, self.index_paths, self.warnings)

    def run(self):
        by_loc = {}
        keyed = [e for e in self.edits if isinstance(e.loc, int)]
        if keyed:
            keys = self._keys()
            for e in keyed:
                if e.loc in keys:
                    e.loc = keys[e.loc]
        for e in self.edits:
            if isinstance(e.loc, int):
                self._orphan(e, "location key 0x%08X is in no location index" % e.loc)
            else:
                by_loc.setdefault(e.loc, []).append(e)
        for loc in sorted(by_loc):
            self._location(loc, by_loc[loc])
        self._light_list()
        return self

    _quiet = False

    def _orphan(self, e, why, **kw):
        if self._quiet:
            return
        rec = {"mod": e.mod, "n": e.n, "target": e.target, "op": e.op, "status": "orphaned", "why": why}
        rec.update(kw)
        self.records.append(rec)
        self.warnings.append("base edit orphaned: mod %s #%d %s %s: %s" % (e.mod, e.n, e.op, e.target, why))

    def _location(self, loc, edits):
        files = containers(loc)
        extra = [loc + ".fl", loc + ".nl.toc", loc + ".bl.toc"]          # statics' far bundle; a .toc picks the live copy
        state = [(p, self.sha(p)) for p in files + extra]
        mods = sorted({e.mod for e in edits}, key=self.order.index)
        picks = {p: self.picks.get(p, {}) for p in files + [loc + ".fl"]}
        ckey = hashlib.sha1(json.dumps(["base_edit", VERSION, self.stamp, loc, state, [e.canon() for e in edits],
                                        sorted((p, sorted(v.items())) for p, v in picks.items()), mods]).encode()).hexdigest()
        hit = self.cache.get(ckey)
        if hit is not None and all(self.blob_ok(sha) for sha in hit["outputs"].values()):
            self.cached += 1
            for p, o in hit["outputs"].items():
                self.outputs[p] = dict(hit["meta"][p], sha1=o)
            self.records += hit["records"]
            self.warnings += hit["warnings"]
            self.light_fx += hit.get("lights", [])
            return
        self.computed += 1
        n_rec, n_warn, n_fx, before = len(self.records), len(self.warnings), len(self.light_fx), set(self.outputs)
        self._compute(loc, edits, files, picks)
        new = {p: self.outputs[p] for p in self.outputs if p not in before}
        for p, o in new.items():
            o["sha1"] = self.store(o.pop("data"))
        self.cache[ckey] = {"outputs": {p: o["sha1"] for p, o in new.items()},
                            "meta": {p: {k: v for k, v in o.items() if k != "sha1"} for p, o in new.items()},
                            "records": self.records[n_rec:], "warnings": self.warnings[n_warn:], "lights": self.light_fx[n_fx:]}

    def _light_list(self):
        """O6b: the distant-light list (`global/all_lightobjects.light_infoc`, merged by the ADF adapter) follows the edits: the
        dot of a light that was moved goes to its new position (and cell), the dot of a deleted light (or of a deleted prefab's
        lights) is dropped. The key is the light's own `_object_id` (light_key), so only lights that have a dot are touched."""
        fx = {}
        for key, pos, mods in self.light_fx:
            fx[key] = (pos, mods)                       # later edits of the same light win (locations run in sorted order)
        if not fx:
            return
        data = self.read(LIGHT_LIST)
        if data is None:
            return                                      # no list in this world: nothing to follow
        from . import ad_adf
        try:
            adf, lib, vals = ad_adf.decode_adf(data)
            lights = vals[0]["Lights"]
            if len(vals) != 1 or not len(lights) or lights[0].type.name != "LightInfo":
                raise CannotMerge("not the distant-light list")
        except (CannotMerge, KeyError, IndexError, AttributeError) as x:
            self.warnings.append("base edits: %s unreadable (%s); the dots of the edited lights are not updated" % (LIGHT_LIST, x))
            return
        items, moved, dropped, mods, off = [], 0, 0, set(), 0
        for e in ad_adf._items(lights):
            hit = fx.get(e["ObjectID"])
            if hit is None:
                items.append(e)
                continue
            pos, ms = hit
            mods.update(ms)
            if pos is not None:
                x, y, z = (float(np.float32(c)) for c in pos)
                if all(abs(c) < 16383.0 for c in (x, y, z)):
                    e["Position"] = [x, y, z]
                    e["CellIndex"] = int(math.floor((z + 16384.0) / 4096.0)) * 8 + int(math.floor((x + 16384.0) / 4096.0))
                    items.append(e)
                    moved += 1
                    continue
                off += 1                                # moved out of the dot grid: no dot
            dropped += 1
        if not moved and not dropped:
            return
        vals[0]["Lights"] = ad_adf.Array(lights.type, items, None, lights.own_storage)
        try:
            ad_adf.encode_instances(adf, vals, lib)
            out = adf.to_bytes()
        except Exception as x:  # noqa: BLE001
            self.warnings.append("base edits: %s could not be re-encoded (%s: %s); the dots are not updated" % (LIGHT_LIST, type(x).__name__, x))
            return
        notes = ["distant-light dots: %d moved with their lights, %d removed" % (moved, dropped)]
        if off:
            notes.append("%d moved light(s) left the +-16,383 m dot grid: their dots are removed" % off)
            self.warnings.append("base edits: %d moved light(s) left the +-16,383 m dot grid; their dots are removed" % off)
        self.outputs[LIGHT_LIST] = {"conflicts": [], "notes": notes, "sha1": self.store(out),
                                    "edited_by": sorted(mods, key=self.order.index), "entries": []}

    def store(self, data):          # set by core: write a blob, return its sha1
        raise NotImplementedError

    def blob_ok(self, sha):         # set by core
        raise NotImplementedError

    def _live_top_level(self, loc):
        """True when the location's bundle .toc (the real entry list) takes `<loc>.blo` from the top-level file (offset 0) or
        the archives (0xFFFFFFFF) instead of the copy embedded in the bundle (51x49_re ships both)."""
        for t in (loc + ".nl.toc", loc + ".bl.toc"):
            d = self.read(t)
            if d is None:
                continue
            try:
                for n, o, _ in ad_sarc.toc_parse(d):
                    if n.lower() == loc + ".blo":
                        return o in (ad_sarc.KIND_TOP, ad_sarc.KIND_ARC)
            except CannotMerge:
                continue
        return False

    def _cont(self, p):
        """The merged-so-far container of a path (decoded once per location; None when absent or unreadable)."""
        if p not in self._conts:
            d = self.read(p)
            try:
                self._conts[p] = Container(p, d) if d is not None else None
            except CannotMerge as x:
                self.warnings.append("base edits: %s unreadable (%s); its objects can't be edited" % (p, x))
                self._conts[p] = None
        return self._conts[p]

    def _pending(self, c):
        """Collects one container's new entries, conflicts and notes from both passes (statics, objects)."""
        return self._pend.setdefault(c.path, {"c": c, "entries": {}, "conflicts": [], "notes": [], "edited_by": set()})

    def _compute(self, loc, edits, files, picks):
        self._conts, self._pend = {}, {}
        statics = [e for e in edits if isinstance(e.oid, tuple)]
        objs = [e for e in edits if not isinstance(e.oid, tuple)]
        if statics:
            self._statics(loc, statics, picks)
        if objs:
            self._objects(loc, objs, files, picks)
        for p, pd in sorted(self._pend.items()):
            if pd["entries"]:
                self.outputs[p] = {"data": pd["c"].encode(pd["entries"]), "conflicts": pd["conflicts"], "notes": pd["notes"],
                                   "edited_by": sorted(pd["edited_by"], key=self.order.index),
                                   "entries": sorted(e for e in pd["entries"] if e)}

    def _objects(self, loc, edits, files, picks):
        if self._live_top_level(loc):
            files = [loc + ".blo"] + [p for p in files if p != loc + ".blo"]
        found = {}                                      # oid -> [(path, entry)], the live copy first
        conts = {}
        for p in files:
            if self._cont(p) is None:
                continue
            conts[p] = self._cont(p)
            for oid in sorted({e.oid for e in edits}):
                ok, ent = conts[p].find(loc, oid)
                if ok:
                    found.setdefault(oid, []).append((p, ent))
        if not conts:
            for e in edits:
                self._orphan(e, "location %s not found (no %s)" % (loc, " / ".join(files)))
            return
        groups = {}
        for e in edits:
            if e.oid not in found:
                self._orphan(e, "object %012x not in %s" % (e.oid, " / ".join(p for p in files if p in conts)))
            else:
                for i, where in enumerate(found[e.oid]):    # every copy gets the edit; only the live one reports it
                    groups.setdefault(where, []).append((e, i == 0))
        by_path = {}
        for (p, entry), es in groups.items():
            by_path.setdefault(p, {})[entry] = es
        for p, per_entry in sorted(by_path.items()):
            self._container(conts[p], per_entry, picks[p])

    def _container(self, c, per_entry, picks):
        vc = None
        vd = self.vread(c.path)
        if vd is not None:
            try:
                vc = c if vd == c.data else Container(c.path, vd)
            except CannotMerge:
                vc = None
        pd = self._pending(c)
        new_entries, conflicts, notes, edited_by = pd["entries"], pd["conflicts"], pd["notes"], pd["edited_by"]
        for entry, es in sorted(per_entry.items(), key=lambda kv: kv[0] or ""):
            raw, root, idx = c.tree(entry)
            if rtpc.build(root) != raw:
                for e, live in es:
                    if live:
                        self._orphan(e, "%s%s does not rebuild byte for byte; not editing it"
                                     % (c.path, "/" + entry if entry else ""))
                continue
            vidx = None
            if vc is not None and vc.has(entry):
                try:
                    vidx = vc.tree(entry)[2]
                except CannotMerge:
                    vidx = None
            prefix = "entry:%s/" % entry if entry else ""
            sub = {u[len(prefix):]: m for u, m in picks.items() if u.startswith(prefix + "edit:")}
            es = es + self._linked(root, idx, es, notes)
            changed = False
            for oid in sorted({e.oid for e, _ in es}):
                mine = [e for e, _ in es if e.oid == oid]
                live = next(lv for e, lv in es if e.oid == oid)
                self._quiet = not live
                try:
                    r = self._object(c, entry, idx, vidx, oid, mine, sub, prefix, conflicts)
                finally:
                    self._quiet = False
                if r and not live:
                    notes.append("%012x also edited in this copy (the .toc loads another one)" % oid)
                changed = changed or r
                if r:
                    edited_by.update(e.mod for e in mine)
            if changed:
                nb = rtpc.build(root)
                if nb != raw:  # VE: an edit that changes nothing (offset 0, a value set to what it is) leaves the file alone
                    new_entries[entry] = nb

    def _linked(self, root, idx, es, notes):
        """Edits for the objects linked to a moved / deleted one ("linked": true): the same transform relative to it (an
        internal `xform` edit: W' = W @ inv(W_target) @ W_target', the target's transform before this edit) or the delete.
        Returns [(edit, live)] to add; they decide and report like the mod's own edits of those objects."""
        out = []
        for e, live in es:
            if not e.args.get("linked") or e.op not in ("move", "delete") or e.oid not in idx:
                continue
            node, parent = idx[e.oid]
            if parent is not root:
                if live:
                    notes.append("linked ignored for %012x: not a top-level object" % e.oid)
                continue
            T = None
            if e.op == "move":
                w = node.get(WORLD)
                if not (isinstance(w, bytes) and len(w) == 64):
                    continue
                W = np.frombuffer(w, "<f4").reshape(4, 4).astype(np.float64)
                T = np.linalg.inv(W) @ moved_matrix(W, e.args)
                if np.allclose(T, np.eye(4), rtol=0, atol=1e-9):
                    T = np.eye(4)                       # a no-op move: the linked parts keep their exact bytes (VE)
            for n in linked_nodes(root, node):
                k = oid_of(n)
                if k is None:
                    continue
                t = "%s:%012x (linked to %s)" % (e.loc, k, e.target)
                out.append((Edit(e.mod, e.n, t, e.loc, k, "xform" if T is not None else "delete",
                                 {"T": T} if T is not None else {}, None), live))
        return out

    # -- static buildings: MDIC instances, their .pfs collision pieces and .obc occluders
    def _statics(self, loc, edits, picks):
        import location_clone as lc
        import pfs as P
        nl, fl = self._cont(loc + ".nl"), self._cont(loc + ".fl")
        names = {"nl.mdic": loc + ".nl.mdic", "pfic": loc + ".pfic", "obc": loc + ".obc", "fl.mdic": loc + ".fl.mdic",
                 "pfs": loc + ".pfs"}

        def entry(c, n):
            return next((b for nm, b, _ in c.entries if nm.lower() == n), None) if c is not None else None
        raw = {"nl.mdic": entry(nl, names["nl.mdic"]), "pfic": entry(nl, names["pfic"]), "obc": entry(nl, names["obc"]),
               "fl.mdic": entry(fl, names["fl.mdic"]), "pfs": entry(fl, names["pfs"])}
        try:
            mdic = {"nl": lc.mdic_parse(raw["nl.mdic"]) if raw["nl.mdic"] else None,
                    "fl": lc.mdic_parse(raw["fl.mdic"]) if raw["fl.mdic"] else None}
            pc = lc.pfic_parse(raw["pfic"]) if raw["pfic"] else None
            pm = P.parse(raw["pfs"]) if raw["pfs"] else None
            ok = all(lc.mdic_write(mdic[k]) == raw[k + ".mdic"] for k in ("nl", "fl") if mdic[k] is not None) and \
                (pc is None or lc.pfic_write(pc) == raw["pfic"]) and (pm is None or P.build(pm) == raw["pfs"]) and \
                ((pc is None) == (pm is None)) and (pc is None or len(pc["ents"]) == len(pm.inst))
        except Exception as x:          # noqa: BLE001  (untrusted bytes; the parsers assert)
            ok, why = False, "%s: %s" % (type(x).__name__, x)
        else:
            why = "a statics file does not rebuild byte for byte (or .pfic and .pfs disagree)"
        if not ok:
            for e in edits:
                self._orphan(e, "statics of %s unusable: %s" % (loc, why))
            return
        vmd = self._vanilla_mdic(loc)
        # groups: a target, its twins (same matrix in either MDIC: one building's shell + details) and its collision pieces
        o = pc["origin"][3][:3].astype(np.float64) if pc is not None else np.zeros(3)
        pworld = []
        if pc is not None:
            for _, path, m in pc["ents"]:
                W = m.astype(np.float64).copy()
                W[3, :3] += o
                pworld.append((W, path.rsplit("/", 1)[-1].lower().replace("_col.pfxc", "")))

        def model(k, i):
            return mdic[k]["names"][mdic[k]["idx"][i]]

        def stem(k, i):
            return model(k, i).rsplit("/", 1)[-1].lower().replace(".lod", "")

        def members(k, i, linked):
            W = mdic[k]["mats"][i].astype(np.float64)
            ms = [(k, i)]
            if linked:
                for k2 in ("nl", "fl"):
                    if mdic[k2] is None:
                        continue
                    d = np.abs(mdic[k2]["mats"].astype(np.float64) - W).max((1, 2))
                    ms += [(k2, int(j)) for j in np.nonzero(d < 2e-3)[0] if (k2, int(j)) != (k, i)]
            stems = {stem(a, b) for a, b in ms}
            pieces = [j for j, (PW, st) in enumerate(pworld) if st in stems and np.abs(PW - W).max() < 2e-3]
            return ms, pieces

        groups, by_key = [], {}
        for e in edits:
            k, i = e.oid
            if mdic[k] is None or not 0 <= i < len(mdic[k]["idx"]):
                self._orphan(e, "no %s.mdic instance %d in %s" % (k, i, loc))
                continue
            if e.expect:
                bad = None
                if "model" in e.expect and e.expect["model"].lower().replace(".lod", "").rsplit("/", 1)[-1] != stem(k, i):
                    bad = "expected model %s, found %s" % (e.expect["model"], model(k, i))
                elif "position" in e.expect and \
                        np.abs(mdic[k]["mats"][i][3, :3] - np.array(e.expect["position"])).max() > 0.05:
                    bad = "expected position %s, found %s" % (e.expect["position"],
                                                              [round(float(x), 2) for x in mdic[k]["mats"][i][3, :3]])
                if bad:
                    self._orphan(e, bad, path=loc + "." + k, entry=names[k + ".mdic"], **{"class": "static"},
                                 name=model(k, i))
                    continue
            ms, pieces = members(k, i, e.args.get("linked", True))
            key = min(ms)
            if key not in by_key:
                by_key[key] = len(groups)
                groups.append({"key": key, "members": ms, "pieces": pieces, "edits": []})
            g = groups[by_key[key]]
            if e.oid not in g["members"]:           # same building through another member (or unlinked): widen to the union
                g["members"] += [m for m in ms if m not in g["members"]]
            g["pieces"] = sorted(set(g["pieces"]) | set(pieces))
            g["edits"].append(e)
        obc = bytearray(raw["obc"]) if raw["obc"] else None
        obc_n = struct.unpack_from("<I", obc, 4)[0] if obc else 0
        # an occluder box belongs to the smallest instance box (either MDIC) holding its centre: an annex's box is not the house's
        obc_owner = {}
        for b in range(obc_n):
            ctr = np.frombuffer(bytes(obc[8 + 76 * b + 60:8 + 76 * b + 72]), "<f4").astype(np.float64)
            best = None
            for k in ("nl", "fl"):
                if mdic[k] is None or not len(mdic[k]["idx"]):
                    continue
                B = mdic[k]["box"].astype(np.float64)
                inside = np.all((B[:, :3] - 0.5 <= ctr) & (ctr <= B[:, 3:] + 0.5), 1)
                vol = np.prod(B[:, 3:] - B[:, :3], 1)
                for i in np.nonzero(inside)[0]:
                    if best is None or vol[i] < best[0]:
                        best = (vol[i], (k, int(i)))
            if best:
                obc_owner[b] = best[1]
        moved_pieces, dels, conflicts, notes, edited_by, recs = set(), set(), [], [], set(), []
        drop_obc = set()
        for g in groups:
            k0, i0 = g["key"]
            Wb = mdic[k0]["mats"][i0].astype(np.float64)
            unit = "static:mdic%s:%d" % (k0, i0)
            vW = None
            if vmd is not None and vmd.get(k0) is not None and i0 < len(vmd[k0]["idx"]) and \
                    vmd[k0]["names"][vmd[k0]["idx"][i0]] == model(k0, i0):
                vW = vmd[k0]["mats"][i0].astype(np.float64)
            per_mod = []
            for m in self.order:
                es = [e for e in g["edits"] if e.mod == m]
                if not es:
                    continue
                W, deleted, done = Wb.copy(), False, []
                for e in es:
                    # an edit names one member; members share the building's transform: apply it to the group's key matrix
                    Wm = mdic[e.oid[0]]["mats"][e.oid[1]].astype(np.float64)
                    try:
                        if e.op == "move":
                            rel = Wm @ np.linalg.inv(Wb)                    # member = rel @ key
                            W = np.linalg.inv(rel) @ moved_matrix(rel @ W, e.args)
                        elif e.op == "restore":
                            if vW is None:
                                raise Orphan("vanilla has no such instance (same index and model)")
                            W = vW.copy()
                        elif e.op == "delete":
                            deleted = True
                        done.append(e)
                    except Orphan as x:
                        self._orphan(e, str(x), path=loc + "." + k0, **{"class": "static"}, name=model(k0, i0))
                if done:
                    per_mod.append((m, ("deleted",) if deleted else ("w", W.astype("<f4").tobytes()), done))
            if not per_mod:
                continue
            allp = {u: v for p in (loc + ".nl", loc + ".fl") for u, v in picks.get(p, {}).items()}
            res = Resolver([m for m, _, _ in per_mod], {unit: allp[unit]} if unit in allp else {})
            base_v = ("w", Wb.astype("<f4").tobytes())
            fin = res.decide(unit, base_v, [(m, v) for m, v, _ in per_mod],
                             show=lambda v: "(deleted)" if v[0] == "deleted" else
                             "pos (%.2f, %.2f, %.2f)" % struct.unpack("<16f", v[1])[12:15])
            conflicts += [c.to_json() for c in res.conflicts]
            ms, pieces = g["members"], g["pieces"]
            occ = [b for b in range(obc_n) if obc_owner.get(b) in ms] \
                if any(e.args.get("linked", True) for e in g["edits"]) else []
            occ_dropped = []
            if fin == base_v:
                status_final = None
            elif fin[0] == "deleted":
                status_final = "deleted"
                dels.update(ms)
                for j in pieces:
                    r = pm.inst[j][0]
                    struct.pack_into("<I", r, 12, struct.unpack_from("<I", r, 12)[0] & ~P.IS_ENABLED)
                    moved_pieces.add(j)
                drop_obc.update(occ)
            else:
                status_final = "moved"
                Wf = np.frombuffer(fin[1], "<f4").reshape(4, 4).astype(np.float64)
                T = np.linalg.inv(Wb) @ Wf
                for k, i in ms:
                    mdic[k]["mats"][i] = (mdic[k]["mats"][i].astype(np.float64) @ T).astype("<f4")
                    b = mdic[k]["box"][i].astype(np.float64)
                    corners = np.array([[x, y, z, 1.0] for x in (b[0], b[3]) for y in (b[1], b[4]) for z in (b[2], b[5])])
                    c2 = corners @ T
                    mdic[k]["box"][i] = np.concatenate([c2[:, :3].min(0), c2[:, :3].max(0)]).astype("<f4")
                for j in pieces:
                    Wp = pworld[j][0] @ T
                    loc_m = Wp.copy()
                    loc_m[3, :3] -= o
                    pc["ents"][j][2] = loc_m.astype("<f4")
                    r = pm.inst[j][0]
                    rows = np.frombuffer(bytes(r[:64]), "<f4").reshape(4, 4).copy()
                    rows[:3, :3], rows[3, :3] = loc_m[:3, :3], loc_m[3, :3]
                    flags = struct.unpack_from("<I", r, 12)[0]
                    w = [struct.unpack_from("<I", r, 16 * q + 12)[0] for q in range(4)]
                    r[:64] = rows.astype("<f4").tobytes()
                    for q in range(4):
                        struct.pack_into("<I", r, 16 * q + 12, w[q])
                    flags = (flags & ~(P.HAS_TRANSLATION | P.HAS_ROTATION)) | \
                        (P.HAS_TRANSLATION if np.any(rows[3, :3] != 0) else 0) | \
                        (P.HAS_ROTATION if np.abs(rows[:3, :3] - np.eye(3)).max() > 1e-3 else 0)
                    struct.pack_into("<I", r, 12, flags)
                    moved_pieces.add(j)
                # a box that reaches out of the moved parts' own boxes is shared with the building they are attached to (in-game
                # 2026-10-21: the 51x49 annex's box sticks 1.7 m into the main house; moved with the annex it showed as a black
                # slab). Such a box is removed instead (an occluder only culls; without it nothing is drawn wrong).
                lo = np.min([mdic[k]["box"][i][:3] for k, i in ms], 0).astype(np.float64) - 0.5
                hi = np.max([mdic[k]["box"][i][3:] for k, i in ms], 0).astype(np.float64) + 0.5
                for b in occ:
                    at = 8 + 76 * b + 12
                    M = np.frombuffer(bytes(obc[at:at + 64]), "<f4").reshape(4, 4).astype(np.float64) @ T
                    if not np.all((obc_corners(obc, b, M) >= lo) & (obc_corners(obc, b, M) <= hi)):
                        drop_obc.add(b)
                        occ_dropped.append(b)
                        continue
                    obc[at:at + 64] = M.astype("<f4").tobytes()
            for m, v, es in per_mod:
                st = "applied" if v == fin else "lost"
                if st == "applied" and status_final:
                    edited_by.add(m)
                rec = {"mod": m, "edits": [e.n for e in es], "ops": sorted({e.op for e in es}), "target": es[0].target,
                       "oid": "mdic%s:%d" % (k0, i0), "path": loc + "." + k0, "entry": names[k0 + ".mdic"], "class": "static",
                       "name": model(k0, i0), "status": st, "deleted": status_final == "deleted", "in_vanilla": vW is not None,
                       "linked": {"instances": ["mdic%s:%d" % x for x in ms if x != (k0, i0)], "collision": len(pieces),
                                  "occluders": len(occ) - len(occ_dropped), "occluders_removed": len(occ_dropped)},
                       "units": [] if v[0] == "deleted" else [
                           {"prop": "world", "hash": "%08x" % WORLD, "vanilla": None if vW is None else [_f(x) for x in vW.ravel()],
                            "base": [_f(x) for x in Wb.ravel()], "value": [_f(x) for x in np.frombuffer(v[1], "<f4")],
                            "final": None if fin[0] == "deleted" else [_f(x) for x in np.frombuffer(fin[1], "<f4")]}]}
                recs.append(rec)
                if st != "applied":
                    self.warnings.append("base edit lost: mod %s %s (conflict, see report)" % (m, es[0].target))
        self.records += recs
        if not (dels or moved_pieces or any(r["status"] == "applied" and not r["deleted"] for r in recs) or drop_obc):
            return
        # encode: deletions last (indices of the others stay valid until here)
        for k in ("nl", "fl"):
            if mdic[k] is None:
                continue
            gone = [i for kk, i in dels if kk == k]
            if gone:
                keep = np.ones(len(mdic[k]["idx"]), bool)
                keep[gone] = False
                mdic[k] = lc.mdic_select(mdic[k], keep)
        if moved_pieces and pm is not None:
            bx = []
            for r, c in pm.inst:
                M = np.frombuffer(bytes(r[:64]), "<f4").reshape(4, 4).astype(np.float64)
                pts, rad = P.block_points(pm.blocks[c])
                bx.append(P.box_of(pts, rad, M))
            pm.root_head, pm.sd = P.compound_parts(pm.root_head, [r for r, _ in pm.inst], pm.sd, bx)
        if drop_obc:
            keep = [b for b in range(obc_n) if b not in drop_obc]
            obc = bytearray(obc[:4] + struct.pack("<I", len(keep)) + b"".join(obc[8 + 76 * b:8 + 76 * b + 76] for b in keep)
                            + obc[8 + 76 * obc_n:])
        new_nl = {names["nl.mdic"]: lc.mdic_write(mdic["nl"])} if mdic["nl"] is not None else {}
        if pc is not None:
            new_nl[names["pfic"]] = lc.pfic_write(pc)
        if obc is not None:
            new_nl[names["obc"]] = bytes(obc)
        new_fl = {names["fl.mdic"]: lc.mdic_write(mdic["fl"])} if mdic["fl"] is not None else {}
        if pm is not None:
            new_fl[names["pfs"]] = P.build(pm)
        for c, new in ((nl, new_nl), (fl, new_fl)):
            if c is None:
                continue
            pd = self._pending(c)
            for n, b in new.items():
                real = next(nm for nm, bb, _ in c.entries if nm.lower() == n)
                if b != entry(c, n):
                    pd["entries"][real] = b
            pd["conflicts"] += conflicts if c is nl else []
            pd["edited_by"] |= edited_by
            if pd["entries"] and c is nl and notes:
                pd["notes"] += notes

    def _vanilla_mdic(self, loc):
        """Vanilla's two MDICs of the location (for restore and the three values), or None."""
        import location_clone as lc
        out = {}
        for k, ext in (("nl", ".nl"), ("fl", ".fl")):
            d = self.vread(loc + ext)
            out[k] = None
            if d is None:
                continue
            try:
                c = Container(loc + ext, d)
                b = next((bb for nm, bb, _ in c.entries if nm.lower() == loc + "." + k + ".mdic" and bb), None)
                out[k] = lc.mdic_parse(b) if b else None
            except Exception:       # noqa: BLE001
                out[k] = None
        return out

    def _object(self, c, entry, idx, vidx, oid, edits, picks, prefix, conflicts):
        node, parent = idx[oid]
        base = _props(node)
        Wp = chain_world(idx, parent)
        lights0 = lights_under(node, Wp)                # O6b: their dots follow the move / delete
        vnode = vidx.get(oid) if vidx is not None else None
        vprops = _props(vnode[0]) if vnode is not None else None
        where = {"path": c.path, "entry": entry, "class": _cls(node), "name": _name(node)}
        per_mod, names = [], {}
        for m in self.order:
            es = [e for e in edits if e.mod == m]
            if not es:
                continue
            ok = []
            for e in es:
                bad = None
                if e.expect:
                    if "class" in e.expect and e.expect["class"] != where["class"]:
                        bad = "expected class %s, found %s" % (e.expect["class"], where["class"])
                    elif "name" in e.expect and e.expect["name"] != where["name"]:
                        bad = "expected name %s, found %s" % (e.expect["name"], where["name"])
                if bad:
                    self._orphan(e, bad, **where)
                else:
                    ok.append(e)
            if not ok:
                continue
            st, deleted, done, nm = apply_ops(ok, base, vprops)
            names.update(nm)
            for e, why in done:
                if why:
                    self._orphan(e, why, **where)
            if not any(why is None for _, why in done):
                continue
            changed = {h for h in set(st) | set(base) if st.get(h, ABSENT) != base.get(h, ABSENT)}
            per_mod.append((m, st, deleted, changed, [e for e, why in done if why is None]))
        if not per_mod:
            return False
        unit0 = "edit:%012x" % oid
        res = Resolver([m for m, *_ in per_mod], dict(picks, **({"*": picks[unit0]} if unit0 in picks else {})))
        dels = [m for m, _, d, _, _ in per_mod if d]
        eds = [m for m, _, d, ch, _ in per_mod if not d and ch]
        delete = False
        if dels and eds:
            win, how = res._winner(unit0, [m for m, *_ in per_mod if m in dels or m in eds])
            res.conflict(unit0, {**{m: "(deleted)" for m in dels}, **{m: "(edited)" for m in eds}}, win, how)
            delete = win in dels
        elif dels:
            delete = True
        final = dict(base)
        if delete:
            if parent is None:
                for m, *_ , es in per_mod:
                    for e in es:
                        self._orphan(e, "the root node can't be deleted", **where)
                return False
            parent.children = [ch for ch in parent.children if ch is not node]
        else:
            live = [(m, st) for m, st, d, ch, _ in per_mod if not d and ch]
            keys = [h for h in base] + sorted({h for _, st in live for h in st if h not in base})
            for h in keys:
                if not any(h in ch for m, st, d, ch, _ in per_mod if not d):
                    continue
                v = res.decide("%s/prop:%08x" % (unit0, h), base.get(h, ABSENT), [(m, _get(st, h)) for m, st in live],
                               show=_show)
                if v is ABSENT:
                    final.pop(h, None)
                else:
                    final[h] = v
            if final != base:
                _set_props(node, final)
        for cf in res.conflicts:
            d = cf.to_json()
            d["unit"] = prefix + d["unit"]
            conflicts.append(d)
        for m, st, d, ch, es in per_mod:
            if delete:
                status = "applied" if d else "lost"
            elif d:
                status = "lost"
            else:
                won = [final.get(h, ABSENT) == st.get(h, ABSENT) for h in ch]
                status = "applied" if all(won) else ("lost" if not any(won) else "partly")
            units = [] if d else [
                {"prop": prop_label(h, names.get(h)), "hash": "%08x" % h, "vanilla": dec(vprops.get(h, ABSENT)) if vprops else None,
                 "base": dec(base.get(h, ABSENT)), "value": dec(st.get(h, ABSENT)), "final": dec(final.get(h, ABSENT))}
                for h in sorted(ch)]
            if self._quiet:
                continue
            self.records.append(dict(where, mod=m, edits=[e.n for e in es], ops=sorted({e.op for e in es}),
                                     target=es[0].target, oid="%012x" % oid, status=status,
                                     deleted=delete, units=units, in_vanilla=vprops is not None))
            if status != "applied":
                self.warnings.append("base edit %s: mod %s %s %s (%s)" % (status, m, "/".join(sorted({e.op for e in es})),
                                                                       es[0].target, "conflict, see report"))
        if lights0 and not self._quiet and (delete or final != base):
            after = {} if delete else dict(lights_under(node, Wp))
            mods = [m for m, *_ in per_mod]
            for key, p0 in lights0:
                p1 = after.get(key)
                if p1 is None or np.abs(p1 - p0).max() > 1e-4:
                    self.light_fx.append([key, None if p1 is None else [float(c) for c in p1], mods])
        return delete or final != base


def location_keys(read, paths, warnings):
    """{index key: location file (lower case)} from the location index files (read through `read`)."""
    import propfile
    out = {}
    for p in paths:
        d = read(p)
        if d is None or len(d) < 2:
            continue
        try:
            r = propfile.Reader(d)
            root = r.node()
        except Exception:       # noqa: BLE001  (untrusted: an unreadable index resolves nothing)
            warnings.append("base edits: location index %s unreadable; keys in it don't resolve" % p)
            continue
        for k, c in root["children"].items():
            f = c["values"].get("%08X" % FILE_H)
            if f and isinstance(f[1], str):
                out.setdefault(int(k, 16), f[1].lower())
    return out


# ---------------------------------------------------------------- top-level sizes in a bundle's .toc

def toc_sizes(toc, sizes):
    """A .toc lists top-level files (offset 0) with their size. sizes {entry name: new size}; returns new .toc bytes, or None
    when nothing changes."""
    ents = ad_sarc.toc_parse(toc)
    out, hit = [], False
    for n, o, s in ents:
        if o == ad_sarc.KIND_TOP and n.lower() in sizes and sizes[n.lower()] != s:
            out.append((n, o, sizes[n.lower()]))
            hit = True
        else:
            out.append((n, o, s))
    return ad_sarc.toc_write(out) if hit else None


def index_paths(known_paths):
    """Location index files to resolve `0x%08X` location keys: the base index, the DLC indexes, plus any other DLC index a mod
    ships."""
    out = ["locations/world.bin"] + ["dlc/%s/%s_world.bin" % (d, d) for d in DLCS]
    rx = re.compile(r"^dlc/[^/]+/[^/]+_world\.bin$")
    out += sorted(p for p in known_paths if rx.match(p) and p not in out)
    return out


# ---------------------------------------------------------------- what the editor shows: one object, vanilla vs a merged folder

def core_norm(rel):
    return rel.replace("\\", "/").lower()


def inspect(target, folder, vanilla):
    """The object `target` as a merged folder (a staging or merge_view folder) holds it, next to vanilla's copy: the property
    window's data (docs/modmerge.md "Base edits"). Returns a dict, or raises Orphan when the object is not there."""
    loc, oid = parse_target(target)

    def read(p):
        f = os.path.join(folder, *p.split("/"))
        if os.path.isfile(f):
            with open(f, "rb") as h:
                return h.read()
        return vanilla.read(p) if vanilla is not None and vanilla.exists(p) else None

    ep = EditPass([], [], {}, read, lambda p: None, lambda p: None, {}, "", [])
    if isinstance(loc, int):
        known = [core_norm(os.path.relpath(os.path.join(d, f), folder)) for d, _, fs in os.walk(folder) for f in fs
                 if f.endswith("_world.bin")]
        loc = location_keys(read, index_paths(known), []).get(loc)
        if loc is None:
            raise Orphan("location key not in the location indexes")
    if isinstance(oid, tuple):
        return _inspect_static(loc, oid, read, vanilla, target)
    files = containers(loc)
    if ep._live_top_level(loc):
        files = [loc + ".blo"] + files[:2]
    for p in files:
        d = read(p)
        if d is None:
            continue
        c = Container(p, d)
        ok, entry = c.find(loc, oid)
        if not ok:
            continue
        node = c.tree(entry)[2][oid][0]
        van = None
        vd = vanilla.read(p) if vanilla is not None and vanilla.exists(p) else None
        if vd is not None:
            vc = Container(p, vd)
            if vc.has(entry):
                hit = vc.tree(entry)[2].get(oid)
                van = _props(hit[0]) if hit else None
        mine = _props(node)
        keys = list(mine) + [h for h in (van or {}) if h not in mine]
        return {"target": target, "path": p, "entry": entry, "class": _cls(node), "name": _name(node),
                "in_vanilla": van is not None,
                "props": [{"prop": prop_label(h), "hash": "%08x" % h, "type": (mine.get(h) or van.get(h))[0],
                           "vanilla": dec(van.get(h, ABSENT)) if van is not None else None, "value": dec(mine.get(h, ABSENT)),
                           "changed": van is not None and mine.get(h) != van.get(h)} for h in keys],
                "children": ["%012x" % k for k in (oid_of(ch) for ch in node.children) if k is not None]}
    raise Orphan("object %012x not in %s" % (oid, " / ".join(files)))


def _inspect_static(loc, oid, read, vanilla, target):
    """inspect() for `<loc>:mdic<nl|fl>:<i>`: the instance's model, world matrix and box, next to vanilla's at that index."""
    import location_clone as lc
    k, i = oid

    def mdic_of(d):
        if d is None:
            return None
        c = Container(loc + "." + k, d)
        b = next((bb for nm, bb, _ in c.entries if nm.lower() == loc + "." + k + ".mdic" and bb), None)
        return lc.mdic_parse(b) if b else None
    m = mdic_of(read(loc + "." + k))
    if m is None or not 0 <= i < len(m["idx"]):
        raise Orphan("no %s.mdic instance %d in %s" % (k, i, loc))
    v = mdic_of(vanilla.read(loc + "." + k)) if vanilla is not None and vanilla.exists(loc + "." + k) else None
    model = m["names"][m["idx"][i]]
    vin = v is not None and i < len(v["idx"]) and v["names"][v["idx"][i]] == model
    props = []
    for name, cur, van in (("model", model, model if vin else None),
                           ("world", [_f(x) for x in m["mats"][i].ravel()], [_f(x) for x in v["mats"][i].ravel()] if vin else None),
                           ("box", [_f(x) for x in m["box"][i]], [_f(x) for x in v["box"][i]] if vin else None),
                           ("flags", int(m["flags"][i]), int(v["flags"][i]) if vin else None)):
        props.append({"prop": name, "hash": "%08x" % (WORLD if name == "world" else hashlittle(name.encode())), "type": 0,
                      "vanilla": van, "value": cur, "changed": vin and cur != van})
    W = m["mats"][i]
    twins = []
    for k2 in ("nl", "fl"):
        o = m if k2 == k else mdic_of(read(loc + "." + k2))
        if o is None:
            continue
        d = np.abs(o["mats"] - W).max((1, 2))
        twins += ["mdic%s:%d" % (k2, j) for j in np.nonzero(d < 2e-3)[0] if (k2, int(j)) != (k, i)]
    return {"target": target, "path": loc + "." + k, "entry": loc + "." + k + ".mdic", "class": "static",
            "name": model.rsplit("/", 1)[-1], "in_vanilla": vin, "props": props, "children": twins}
