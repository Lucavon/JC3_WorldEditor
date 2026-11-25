"""B1: vanilla destructible bridges placed whole, like a prefab: the bridge writer (docs/research/B1_bridges.md §6, wave 3 B1a).

Usage (from workspace/):
  python tools/re/bridge_place.py spans [--json | --write]     the bridges the editor offers (C3 of docs/work-plans/wave3.md):
                                                               span, pieces, end origins, pillars with their foot windows,
                                                               footprint, all relative to the deck centre (deck-local frame);
                                                               --write: into tools/editor/schema/bridge_spans.json (the editor's copy)
  python tools/re/bridge_place.py info <from>                  one bridge: classes, bundle files, sizes, tune files
  python tools/re/bridge_place.py build <spec.json> <out_dir>  write the bridge locations + their location index rows
  python tools/re/bridge_place.py selftest [<from> ...]        rebuild vanilla bridges with the identity transform and compare
                                                               node for node (writer self-test); default: every offered one
  python tools/re/bridge_place.py schema [--write]             the `from` options of schema/kinds/bridge.json (from spans)

<from> = the location's base name (`bridge_town_06`) or its path (`locations/region_02/bridges/bridge_town_06`).

Deck-local frame (spans, C3): origin = the deck centre (midpoint of the two CBridgeEnd origins) at deck height (their mean Y);
+x along the deck from end A (the .blo's first CBridgeEnd) to end B, +z across (right-handed with +y up), so a bridge entity
with yaw 0 lays the deck along world +X; the project's yaw convention turns it (+90 turns +X to -Z, jc3proj.rot).

What a placed bridge is (build): every top-level node of the vanilla bridge location (pure bridge locations only, v1), copied
with all sub-objects, `world` @ M (one rigid transform: yaw about +Y + translation, deck height from the spec), relinked with
objects_place.relink (fresh ids from the entity's tag, so they are stable across rebuilds and the persist slot stays; objectid
links and event tokens kept inside the set; single-use tokens = the mission hooks dropped; 3EFCFA68 and the sound aliases kept
as hashes). Bundles: the vanilla .nl / .fl entry lists in their order (the patch's .toc), the location-named files renamed to
the new location (.blo, .junction_physicsc: the end shapes are end-local, copied as they are; .nl.mdic: lamp bases moved;
.nl.fmod_guids), everything else as vanilla (embedded data or reference entries). Index row = the source's row with the new
file / key, the transformed AABB, world_pos, load distances by the vanilla rule (half diagonal + 500 / + 1000; the engine's
`_bridge` name rule raises them to 1200 / 1500 at speed) and the source's num_* counts.
"""
import copy
import hashlib
import json
import math
import os
import re
import struct
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from asset_catalog import hashlittle  # noqa: E402
from asset_bundles import sarc_entries  # noqa: E402
from asset_closure import Store  # noqa: E402
from asset_test import sarc_write  # noqa: E402
import location_clone as lc  # noqa: E402
import objects_place as op  # noqa: E402
import propfile  # noqa: E402
import rbm  # noqa: E402
import rtpc  # noqa: E402

WS = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
B1 = os.path.join(WS, "build", "b1")
CACHE = os.path.join(WS, "build", "cache", "bridge_place")
SCHEMA = os.path.join(WS, "tools", "editor", "schema", "kinds", "bridge.json")
SPANS_JSON = os.path.join(WS, "tools", "editor", "schema", "bridge_spans.json")   # the editor's copy of spans --json (B1c)
H = lambda s: hashlittle(s.encode("latin-1"))
HX = lambda s: "%08X" % H(s)

CLASS, WORLD, NAME, FILENAME = op.CLASS, op.WORLD, op.NAME, op.FILENAME
MODEL = 0xDC519646                       # CHavokDestructionObject model_filename = hashlittle(<model>.lod)
END_PHYS = 0x450DF3E7                    # CBridgeEnd _physics_file (string)
LINK_HASHES = (0x3EFCFA68, 0xEA7A66D7)   # type-13 values that never resolve inside a bridge: 3EFCFA68 (B1 §2) and the destruction
                                         # effects' SDynamicAttachedEffect EA7A66D7 (the same two ids in every bridge: global objects)
KEEP = op.GLOBAL_IDS + LINK_HASHES

# v1 offer (C3): the pure destructible bridge locations (every top-level node is the bridge). Embedded ones (in a village /
# town location: 56x44, 50x54, 52x44, 53x47, 53x49, 56x47_buildings), the static 80 m / DLC2 ones and the disabled mission copy
# (mission_mm220_bridge_harbor_02) come with B1e.
OFFER = ("47x42_bridge", "bridge_entrance_03", "bridge_harbor_02", "bridge_town_02", "56x48_bridge", "bridge_entrance_01",
         "bridge_entrance_02", "bridge_town_06", "bridge_transmitter_02", "51x45_bridge", "53x49_bridge", "35x32", "50x47_bridge",
         "24x17", "35x24", "40x29", "45x26", "47x23", "47x26", "26x23", "43x25", "50x28_bridge")
# B1e (wave 3 phase 2): destructible bridges inside a village / town location (parts grown from the two CBridgeEnds and the
# bridge_tiles pieces by links inside the deck box, B1 §6 step 1), and static bridges (the deck is MDIC instances + .pfs
# collision, no destruction): the 80 m stone arch (romantic_bridge_a) and the DLC2 300 m concrete viaducts (Mech Land Assault,
# offered only when that DLC is installed: D10, badge "needs DLC"). 53x49 / 56x47_buildings (stone arch inside a town: the arch
# is one of the town's MDIC instances) and dlc2_bridge_checkpoint (a base) stay out: cutting MDIC buildings out of a town is
# a location_clone job, not a bridge.
EMBEDDED = ("56x44", "50x54", "52x44", "53x47")
STATIC = ("52x50_traintrack", "55x41_bridge")
DLC2 = ("dlc2_bridge_01", "dlc2_bridge_02", "dlc2_bridge_03")
TYPES = {"bridge_tiles_small": ("small concrete", "Small concrete"), "bridge_tiles": ("wide concrete", "Wide concrete"),
         "bridge_tiles_train": ("rail viaduct", "Rail viaduct")}     # build/b1/table.csv family (in brackets) -> type, label
STATIC_TYPES = {"romantic_bridge_a": ("static stone arch", "Stone arch (static)"),
                "nondestruct_bridge": ("static concrete", "Concrete viaduct, DLC2 (static)")}
DLC_ARCHIVE = {"mech_land_assault": "dlc_win64/mech_land_assault/arc/game0.tab"}   # B1-R item 4 (DLC2 bridges: B1e)
DECK_BOX = (30.0, 170.0, 30.0)           # embedded selection: m past the end caps along the deck, below the deck, either side
STATIC_SEAT = 4.0                        # m: a static bridge's bank seat (pads from here inside the end origin; no abutment)

# piece geometry (model headers, _lod1.rbm bbox; B1 §2): a leg segment's pivot is its top, the foundation's pivot = the lowest
# leg top and it reaches FOUND_TOP .. FOUND_BOTTOM below it; the abutment `end` piece reaches ABUT_DEPTH below the deck
FOUND_TOP, FOUND_BOTTOM = -18.86, -84.98
FOUND_HALF = 3.0                         # m: the foundation's footprint is 6 x 6 m round the leg (bbox -3.06 .. 2.94)
ABUT_DEPTH = 75.08
CAP = 16.0                               # m: the CBridgeEnd cap runs this far past the end origin onto the bank (B1 §6 step 8)
ROAD_DROP = 0.4                          # m: the road spline under the deck end origins (vanilla 0.1-0.9, B1 §3)
BAKED_SKINNING = H("_baked_skinning")    # CBridgeEnd: per bone 12 floats (bone 1 bends the cap's outer end, B1-R item 2)
WIDTH_SCALE = 0.75                       # the deck road's _width_scale (vanilla 0.7-0.8 on the deck)


def short(name):
    return name.rstrip("/").split("/")[-1]


# ---------------------------------------------------------------- reading a vanilla bridge
class Source:
    """A vanilla bridge location: its bundle entries (vanilla order), parsed .blo, junction physics and index row."""

    def __init__(self, store, path, embedded=False):
        self.path = path
        self.loc = lc.Location(store, path)
        self.store = store
        self.blo_bytes = self.member(path + ".blo")
        self.root = rtpc.parse(self.blo_bytes)
        self.names = {hashlittle(n.encode("latin-1")): n for ext in (".nl", ".fl") for n, _, _ in self.loc.b[ext]}
        self.embedded = embedded
        self.nodes = self.select() if embedded else list(self.root.children)     # the bridge's top-level nodes, vanilla order
        mf = self.member(path + ".fl.mdic")
        self.static = not embedded and not any(n.get(CLASS) == b"CHavokDestructionObject" for n in self.nodes) and mf is not None

    def select(self):
        """B1e, a bridge inside a village / town location: the two CBridgeEnds and the bridge_tiles pieces, grown by objectid
        links and shared event tokens (objects_place.node_ids, as group_nodes) among the top-level nodes inside the deck box
        (span + caps + DECK_BOX[0] along the deck, DECK_BOX[1] below it, DECK_BOX[2] either side)."""
        ends = [n for n in self.root.children if n.get(CLASS) == b"CBridgeEnd"]
        if len(ends) != 2:
            raise ValueError("%s: %d CBridgeEnd objects (an embedded bridge needs exactly 2)" % (self.path, len(ends)))
        a, b = (wmat(n)[3, :3] for n in ends)
        c = (a + b) / 2
        L = to_local(c, math.degrees(math.atan2(-(b[2] - a[2]), b[0] - a[0])))
        half = float(np.linalg.norm((b - a)[[0, 2]])) / 2 + CAP + DECK_BOX[0]

        def inside(n):
            if n.get(WORLD) is None:
                return True             # scripts / repeaters without a place (the persist script): join only through links
            q = np.array([*wmat(n)[3, :3], 1.0]) @ L
            return abs(q[0]) <= half and -DECK_BOX[1] <= q[1] <= 30.0 and abs(q[2]) <= DECK_BOX[2]
        cand = [n for n in self.root.children if inside(n)]
        seed = [n for n in cand if n.get(CLASS) == b"CBridgeEnd" or "bridge_tiles" in self.model(n)]
        info = {id(n): op.node_ids(n) for n in cand}
        ids, refs, toks = set(), set(), set()
        out = []
        for n in seed:
            out.append(n)
            i, r, t = info[id(n)]
            ids |= i
            refs |= r
            toks |= t
        grew = True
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
        order = {id(n): k for k, n in enumerate(self.root.children)}
        return sorted(out, key=lambda n: order[id(n)])

    def member(self, name):
        """Bytes of a bundle member: embedded, else the top-level file the patch's .toc points at (offset 0)."""
        for ext in (".nl", ".fl"):
            for n, d, _ in self.loc.b[ext]:
                if n == name:
                    return d if d is not None else self.store.read(name)[2]
        return None

    def model(self, n):
        for h in (MODEL, FILENAME):
            v = n.get(h)
            if v is not None and len(v) == 4:
                return self.names.get(struct.unpack("<I", v)[0], "")
        return ""


def wmat(n):
    return np.frombuffer(n.get(WORLD), "<f4").reshape(4, 4).astype(np.float64)


END_MODEL = 0x0F94740B                   # CBridgeEnd: its render model (<model>.model_xml -> <model>.lod -> _lod1.rbm)


def end_caps(store, src):
    """Per CBridgeEnd (in .blo order = ends A, B): {"top", "len"} of its cap's OUTER edge from the cap's own render model: the
    model's skinned vertices (GeneralMK3 blocks with the skinned flag: per vertex 4 u8 weights at +8 and 4 u8 bone indices at +12 of
    its 16-byte position record) bent by the end's `_baked_skinning` (12 floats per bone, 3 x 4 rows, applied to [x, y, z, 1] in model
    space); the cap runs along model +z from the end origin, so the outer edge is the largest z. top = the highest skinned point of
    the edge in metres above the end origin (bridge_town_06: end A -0.508, end B -0.289; bone 1 pitches as well as drops, so its y
    translation alone, round 5, was off by 0.37 m), len = the cap's length (16 m concrete ends, 6 m static ramps). G2 rounds 4 / 5:
    banks levelled without this stood above / below the cap's edge (a dip, then a kerb-high step)."""
    out = []
    for n in src.nodes:
        if n.get(CLASS) != b"CBridgeEnd":
            continue
        rec = {"top": -ROAD_DROP, "len": CAP}
        try:
            mx = (n.get(END_MODEL) or b"").split(b"\0")[0].decode("latin-1")
            lod = mx[:-len(".model_xml")] + ".lod" if mx.endswith(".model_xml") else mx
            ld = src.member(lod) or store.read(lod)[2]
            rb_ = next(l.strip() for l in ld.decode("latin-1").splitlines() if l.strip().endswith(".rbm"))
            d = src.member(rb_) or store.read(rb_)[2]
            v = n.get(BAKED_SKINNING)
            bones = np.frombuffer(v[4:4 + 4 * struct.unpack_from("<I", v)[0]], "<f4").reshape(-1, 3, 4).astype(np.float64)
            pts = []
            for _, b_, _ in rbm.blocks(d)[1]:
                if not b_ or not b_["flags"] & rbm.SKINNED:
                    continue
                raw, s = b_["positions"], b_["pos_stride"]
                for i in range(b_["nv"]):
                    p = np.r_[np.array(struct.unpack_from("<3h", raw, i * s), float) / 32767 * b_["scale"], 1.0]
                    w = np.frombuffer(raw[i * s + 8:i * s + 12], np.uint8).astype(float) / 255.0
                    bi = raw[i * s + 12:i * s + 16]
                    q = sum(w[k] * (bones[bi[k]] @ p) for k in range(4) if w[k] > 0 and bi[k] < len(bones))
                    pts.append((p[2], float(q[1]) if not isinstance(q, int) else p[1]))
            if pts:
                zmax = max(z for z, _ in pts)
                rec = {"top": round(max(y for z, y in pts if z > zmax - 0.1), 3), "len": round(float(zmax), 2)}
        except (StopIteration, AttributeError, TypeError, ValueError, struct.error):
            pass
        out.append(rec)
    return out


def frame(src):
    """Deck-local frame of a vanilla bridge: (centre xyz, axis yaw in the project convention, ends [A, B] world xyz, deck_y)."""
    ends = [wmat(n)[3, :3] for n in src.nodes if n.get(CLASS) == b"CBridgeEnd"]
    if len(ends) != 2:
        raise ValueError("%s: %d CBridgeEnd objects (a bridge has 2)" % (src.path, len(ends)))
    a, b = ends
    c = (a + b) / 2
    c[1] = (a[1] + b[1]) / 2
    yaw = math.degrees(math.atan2(-(b[2] - a[2]), b[0] - a[0]))      # (cos y, -sin y) = the deck axis A -> B
    return c, yaw, ends, float(c[1])


def to_local(c, yaw):
    """Row-vector matrix world -> deck-local (inverse of the placement with pivot 0)."""
    M, _ = lc.placement(c, [0, 0, 0], 0.0)
    a = math.radians(-yaw)
    R = np.array([[math.cos(a), 0, -math.sin(a), 0], [0, 1, 0, 0], [math.sin(a), 0, math.cos(a), 0], [0, 0, 0, 1]])
    return M @ R


def placement(src_centre, src_yaw, pos, yaw, deck_y):
    """M (p' = p @ M): the source deck centre -> (pos x, deck_y, pos z), the deck axis turned from src_yaw to yaw."""
    return to_local(src_centre, src_yaw) @ lc.placement([0, 0, 0], [pos[0], deck_y, pos[1]], yaw)[0]


def bbox(store, lod):
    """AABB (min xyz, max xyz) of a model's first .rbm (its finest LOD)."""
    d = store.read(lod)[2]
    if not d:
        return None
    for line in d.decode("latin-1").splitlines():
        line = line.strip()
        if line.endswith(".rbm"):
            r = store.read(line)[2]
            if r:
                b = rbm.header(r)["bbox"]
                return np.array(b[:3]), np.array(b[3:])
    return None


def describe(store, src, name, family):
    """The C3 record of one vanilla bridge (deck-local geometry); family = its build/b1/table.csv family (TYPES key)."""
    c, yaw, ends, deck = frame(src)
    L = to_local(c, yaw)
    loc_xyz = lambda p: (np.array([*p, 1.0]) @ L)[:3]
    pieces = []
    for n in src.nodes:
        if n.get(CLASS) == b"CHavokDestructionObject" or (n.get(CLASS) == b"CRigidObject" and "foundation" in src.model(n)):
            m = src.model(n)
            nm = (n.get(NAME) or b"").split(b"\0")[0].decode("latin-1")
            pieces.append((nm, m, wmat(n)))
    heads = [(m, W) for nm, m, W in pieces if nm == "base01"]
    legs = [W[3, :3] for nm, m, W in pieces if nm == "20m_segment"]
    founds = [W[3, :3] for nm, m, W in pieces if "foundation" in m]
    pillars = []
    for m, W in sorted(heads, key=lambda h: loc_xyz(h[1][3, :3])[0]):
        hp = loc_xyz(W[3, :3])
        mine = [p for p in legs if abs(loc_xyz(p)[0] - hp[0]) < 6.0]
        cols = {}
        for p in mine:
            q = loc_xyz(p)
            key = round(q[2])
            cols.setdefault(key, []).append(q)
        lows = [min(v, key=lambda q: q[1]) for v in cols.values()]
        low = min(q[1] for q in lows) if lows else hp[1] - 7.35
        levels = max((len(v) for v in cols.values()), default=0)
        fl = [loc_xyz(p) for p in founds if abs(loc_xyz(p)[0] - hp[0]) < 6.0]
        if fl:
            low = min(q[1] for q in fl)        # the foundation pivot = the lowest leg top
        pillars.append({"pos": [round(float(hp[0]), 2), round(float(hp[2]), 2)], "levels": levels,
                        "legs": [[round(float(q[0]), 2), round(float(q[2]), 2)] for q in sorted(lows, key=lambda q: q[2])],
                        "leg_top": round(float(low), 2),
                        "window": [round(float(low + FOUND_BOTTOM), 2), round(float(low + FOUND_TOP), 2)]})
    span = float(np.linalg.norm((ends[1] - ends[0])[[0, 2]]))
    head_box = bbox(store, next((m for m, _ in heads), "")) if heads else None
    surf = next((m for nm, m, _ in pieces if nm == "surface"), None)
    sb = bbox(store, surf) if surf else None
    deck_width = float(sb[1][0] - sb[0][0]) if sb else 0.0
    end_piece = next((m for nm, m, _ in pieces if nm == "end"), None)
    eb = bbox(store, end_piece) if end_piece else None
    half_w = float(max(abs(eb[0][0]), abs(eb[1][0]))) if eb else max(deck_width / 2, 5.0)
    if head_box is not None:
        half_w = max(half_w, float(max(abs(head_box[0][0]), abs(head_box[1][0]))))
    fx, fz = round(span / 2 + CAP, 2), round(half_w, 2)
    foot = [[-fx, -fz], [fx, -fz], [fx, fz], [-fx, fz]]                # deck + caps, as wide as the abutment / pillar heads
    counts = {}
    for n in src.nodes:
        k = n.get(CLASS).decode()
        counts[k] = counts.get(k, 0) + 1
    obstacles = [n for n in src.nodes if n.get(CLASS) == b"CAIRoadObstacle"]
    lamps = sum(1 for n in src.nodes for c2 in n.children if c2.get(CLASS) == b"CDynamicLightObject")
    kind, label = TYPES.get(family, ("bridge", "Bridge"))
    ab = [round(span / 2 - 24.0 - 4.66, 2), round(span / 2, 2)]     # abutment along x: front face .. end origin (each side)
    depth, piers, cap_len = ABUT_DEPTH, [], CAP
    if src.static:          # B1e: the deck = .fl.mdic instances (piers inside the meshes), banks = a short seat, no abutment
        m = lc.mdic_parse(src.member(src.path + ".fl.mdic"))
        kind, label = next((v for k, v in STATIC_TYPES.items() if any(k in x for x in m["names"])), ("static", "Static bridge"))
        mb = {nm: bbox(store, nm) for nm in set(m["names"])}       # the model's own box through its instance matrix (exact)
        boxes = []
        for i in range(len(m["idx"])):
            b0 = mb[m["names"][m["idx"][i]]]
            P = np.array([[x, y, z, 1.0] for x in (b0[0][0], b0[1][0]) for y in (b0[0][1], b0[1][1]) for z in (b0[0][2], b0[1][2])])
            Q = (P @ m["mats"][i].astype(np.float64) @ L)[:, :3]
            boxes.append([*Q.min(0), *Q.max(0)])
        boxes = np.array(boxes)
        half_w = float(max(np.abs(boxes[:, [2, 5]]).max(), 3.0))
        deck_width = 2 * half_w
        depth = round(float(-boxes[:, 1].min()), 2)
        for i in np.argsort((boxes[:, 0] + boxes[:, 3]) / 2):
            piers.append({"pos": [round(float((boxes[i, 0] + boxes[i, 3]) / 2), 2), round(float((boxes[i, 2] + boxes[i, 5]) / 2), 2)],
                          "bottom": round(float(boxes[i, 1]), 2), "length": round(float(boxes[i, 3] - boxes[i, 0]), 2)})
        ab = [round(span / 2 - STATIC_SEAT, 2), round(span / 2, 2)]
        cap_len = max([c["len"] for c in end_caps(store, src)] or [CAP])
        fx, fz = round(span / 2 + CAP, 2), round(half_w, 2)
        foot = [[-fx, -fz], [fx, -fz], [fx, fz], [-fx, fz]]
    dlc = next((k for k in DLC_ARCHIVE if src.path.startswith("dlc/%s/" % k)), None)
    return {"from": name, "location": src.path, "label": "%s, %g m (%s)" % (label, round(span), name),
            "type": kind, "span": round(span, 2), "n": 0 if src.static else int(round(span / 48.0)), "deck_width": round(deck_width, 2),
            "half_width": round(half_w, 2), "deck_y": round(deck, 2), **cap_fields(store, src, ends, loc_xyz),
            "ends": [[round(float(v), 2) for v in loc_xyz(e)] for e in ends],
            "abutment": {"x": ab, "depth": depth, "cap": cap_len if src.static else CAP},
            "pillars": pillars, "footprint": foot, "dlc": dlc,
            "persist": counts.get("CGraphScriptGameObject", 0), "obstacle": len(obstacles),
            "lamps": lamps, "objects": len(src.nodes), "classes": dict(sorted(counts.items())),
            "static": bool(src.static), "embedded": bool(src.embedded), "piers": piers,
            "source": {"centre": [round(float(v), 4) for v in c], "yaw": round(float(yaw), 6)}}


def cap_fields(store, src, ends, loc_xyz):
    """Spans fields of the two caps: cap_tops = each cap's outer-edge top relative to the deck height (the end origin's own height
    above the deck centre + end_caps top), cap_lens = their lengths (end_caps)."""
    caps = end_caps(store, src)
    if len(caps) != 2:
        return {}
    ys = [float(loc_xyz(e)[1]) for e in ends]
    return {"cap_tops": [round(ys[k] + caps[k]["top"], 3) for k in range(2)], "cap_lens": [caps[k]["len"] for k in range(2)]}


def resolve_from(name, table=None):
    """`from` (base name or path) -> its spans record."""
    table = table if table is not None else spans()
    for r in table:
        if name in (r["from"], r["location"]):
            return r
    raise KeyError("bridge %r is not offered (python tools/re/bridge_place.py spans)" % name)


def _cache_key():
    h = hashlib.sha1(open(os.path.abspath(__file__), "rb").read())
    st = os.stat(lc.DB)
    h.update(("%d %d" % (st.st_size, int(st.st_mtime))).encode())
    return h.hexdigest()


def spans(store=None):
    """C3 records of every offered bridge, cached (build/cache/bridge_place/spans.json; keyed by this script and assets.db)."""
    path = os.path.join(CACHE, "spans.json")
    key = _cache_key()
    try:
        d = json.load(open(path, encoding="utf-8"))
        if d.get("key") == key:
            return d["bridges"]
    except (OSError, ValueError):
        pass
    store = store or Store(lc.DB)
    rows = {r["dir"]: r for r in json.load(open(os.path.join(B1, "locations.json"), encoding="utf-8"))}
    import csv
    fam = {r["dir"]: r["type"].rsplit("(", 1)[-1].rstrip(")") for r in csv.DictReader(open(os.path.join(B1, "table.csv"), encoding="utf-8"))}
    out = []
    for name in OFFER + EMBEDDED + STATIC + tuple(n for n in DLC2 if dlc_available("mech_land_assault")):
        src = Source(store, rows[name]["file"], embedded=name in EMBEDDED)
        out.append(describe(store, src, name, fam[name]))
    out.sort(key=lambda r: (r["span"], r["type"], r["from"]))
    os.makedirs(CACHE, exist_ok=True)
    json.dump({"key": key, "bridges": out}, open(path, "w", encoding="utf-8"), indent=1)
    return out


def spans_doc(table=None):
    """The `spans --json` document (C3); also tools/editor/schema/bridge_spans.json (spans --write)."""
    return {"frame": "deck-local: x along the deck from end A to end B (yaw 0 = world +X), z across, y up; origin = deck centre at "
                     "deck height; window = ground range under each leg relative to the deck (foundation reach)",
            "bridges": table if table is not None else spans()}


def dlc_available(dlc):
    return dlc is None or os.path.exists(os.path.join(WS, "..", DLC_ARCHIVE.get(dlc, "dlc_win64/%s" % dlc)))


# ---------------------------------------------------------------- deck-local geometry -> world (used by steps/bridges.py)
def local_to_world(rec, pos, yaw, deck_y, p):
    """A deck-local point (x, [y,] z) of `rec` -> world (x, y, z) for a bridge at pos (x, z), yaw, deck_y."""
    x, y, z = (p[0], 0.0, p[1]) if len(p) == 2 else p
    wx, wz = rot(yaw, x, z)
    return [pos[0] + wx, deck_y + y, pos[1] + wz]


def rot(yaw_deg, x, z):
    """jc3proj.rot: +90 turns +X to -Z."""
    a = math.radians(yaw_deg)
    return x * math.cos(a) + z * math.sin(a), -x * math.sin(a) + z * math.cos(a)


# ---------------------------------------------------------------- writing
def transform_mdic(data, M):
    m = lc.mdic_parse(data)
    m["mats"], m["box"] = lc.move_mats(m["mats"], M), lc.move_boxes(m["box"], M)
    return lc.mdic_write(m)


def build_one(store, item, folder):
    """item: {"name" (entity name), "location" (the new location path, without extension), "from", "pos": [x, z] (deck centre),
    "yaw", "deck_y", "tag" (id tag), "persist": bool}. -> (.nl entries, .fl entries, index row, report dict)."""
    rec = resolve_from(item["from"])
    src = Source(store, rec["location"], embedded=rec.get("embedded", False))
    c, syaw, _, _ = frame(src)
    M = placement(c, syaw, item["pos"], item.get("yaw", 0.0), item["deck_y"])
    new = item["location"]
    nodes = [op.copy_node(n) for n in src.nodes]
    dropped = {}
    if not item.get("persist", True):
        keep = []
        for n in nodes:
            if n.get(CLASS) == b"CGraphScriptGameObject":
                dropped["CGraphScriptGameObject"] = dropped.get("CGraphScriptGameObject", 0) + 1
                continue
            keep.append(n)
        nodes = keep
    warn = op.relink(nodes, item["tag"], share_entities=True, keep=KEEP, entity_node=True)
    root = rtpc.Node(H(short(new)))
    lo, hi = np.full(3, 1e9), np.full(3, -1e9)
    phys_old, phys_new = src.path + ".junction_physicsc", new + ".junction_physicsc"
    for k, n in enumerate(nodes):
        if n.get(WORLD) is not None:
            W = wmat(n) @ M
            n.set(WORLD, W.astype("<f4").tobytes())
            lo, hi = np.minimum(lo, W[3, :3]), np.maximum(hi, W[3, :3])
        if n.get(CLASS) == b"CBridgeEnd":
            v = n.get(END_PHYS)
            if v is None or v.split(b"\0")[0].decode("latin-1") != phys_old:
                raise ValueError("%s: a CBridgeEnd names %r, expected %s" % (src.path, v, phys_old))
            n.set(END_PHYS, phys_new.encode("latin-1"))
        n.name = H("%s obj %d" % (new, k))
        root.children.append(n)
    blo = rtpc.build(root)
    assert rtpc.build(rtpc.parse(blo)) == blo
    rename = {src.path + ".blo": (new + ".blo", blo), phys_old: (phys_new, src.member(phys_old)),
              src.path + ".nl.fmod_guids": (new + ".nl.fmod_guids", src.member(src.path + ".nl.fmod_guids")),
              src.path + ".nl.mdic": (new + ".nl.mdic", None)}
    md = src.member(src.path + ".nl.mdic")
    keep_mdic = None
    if md is not None and src.embedded:                    # B1e: only the village's details on the deck (lamp bases)
        mm = lc.mdic_parse(md)
        Lc = to_local(c, syaw)
        half = rec["span"] / 2 + CAP
        keep_mdic = [bool(abs(q[0]) <= half and abs(q[2]) <= rec["half_width"] + 2.0 and -DECK_BOX[1] <= q[1] <= 30.0)
                     for q in (np.array([*mm["mats"][i][3, :3], 1.0]) @ Lc for i in range(len(mm["idx"])))]
        k = lc.mdic_select(mm, keep_mdic)
        k["mats"], k["box"] = lc.move_mats(k["mats"], M), lc.move_boxes(k["box"], M)
        rename[src.path + ".nl.mdic"] = (new + ".nl.mdic", lc.mdic_write(k))
        keep_mdic = sorted({k["names"][i] for i in k["idx"]})
    elif md is not None:
        rename[src.path + ".nl.mdic"] = (new + ".nl.mdic", transform_mdic(md, M))
    else:
        rename.pop(src.path + ".nl.mdic")
    if src.static:                                         # B1e: the deck (MDIC shells) and placed plants move too
        rename[src.path + ".fl.mdic"] = (new + ".fl.mdic", transform_mdic(src.member(src.path + ".fl.mdic"), M))
        vg = src.member(src.path + ".vegc")
        if vg is not None:
            vd, _ = lc.vegc_select(vg, [[-1e9, -1e9, 1e9, 1e9]], M)
            if vd is not None:
                rename[src.path + ".vegc"] = (new + ".vegc", vd)
    pc_d, pfs_d = src.member(src.path + ".pfic"), src.member(src.path + ".pfs")
    if (pc_d is not None or pfs_d is not None) and not src.embedded:   # static collision (26x23, static decks): moves along
        pc = lc.pfic_parse(pc_d)
        pfs = lc.Pfs(pfs_d, pc["origin"][3])
        q0 = struct.unpack_from("<4f", pfs.d, pfs.pos + 16)
        if np.abs(np.array(q0) - (0, 0, 0, 1)).max() > 1e-6:
            raise ValueError("%s: .pfs body orientation %s is not the identity" % (src.path, q0))
        pc["origin"] = (pc["origin"].astype(np.float64) @ M).astype(np.float32)
        pfs.place(pc["origin"][3][:3], lc.mat_quat(M[:3, :3]))
        rename[src.path + ".pfic"] = (new + ".pfic", lc.pfic_write(pc))
        rename[src.path + ".pfs"] = (new + ".pfs", bytes(pfs.d))
    drop_files = set()
    if not item.get("persist", True):
        drop_files = {n for n, _, _ in src.loc.b[".nl"] if n.startswith("graphs/mission/mission_persist_boolean.")}
    need = None
    if src.embedded:                                       # the village's statics stay; its bundle is pruned to what we use
        drop_files |= {src.path + x for x in (".fl.mdic", ".pfic", ".pfs", ".obc", ".vegc")}
        need = embedded_needs(src, nodes, blo, keep_mdic or [])
    res = {}
    for ext in (".nl", ".fl"):
        ents = []
        for n, d, s in src.loc.b[ext]:
            if n in drop_files:
                continue
            if need is not None and n not in rename and n not in need:
                continue
            if n in rename:
                nn, nd = rename[n]
                if nd is None:
                    raise ValueError("%s: %s has no data" % (src.path, n))
                ents.append((nn, nd, len(nd)))
            elif n.startswith(src.path + "."):
                raise ValueError("%s: location-named member %s not handled" % (src.path, n))
            else:
                ents.append((n, d, s))
        res[ext] = ents
    blo_last = [e[0] for e in res[".nl"]][-1]
    # the source AABB (abutments 75 m deep, foundations) moved: its 8 corners @ M
    row_src = source_row(src.path, store)
    v = row_src["values"]
    smin, smax = np.array(v["ABFB1DC7"][1], float), np.array(v["B37D021F"][1], float)
    corners = np.array([[x, y, z, 1.0] for x in (smin[0], smax[0]) for y in (smin[1], smax[1]) for z in (smin[2], smax[2])]) @ M
    if src.embedded:        # the village's box is not the bridge's: the deck box (caps, abutments, pillars) instead
        hx, hz, dy = rec["span"] / 2 + CAP, rec["half_width"] + 5.0, max(ABUT_DEPTH, -min((p["window"][0] for p in rec["pillars"]),
                                                                                         default=-ABUT_DEPTH))
        corners = np.array([[x, y, z, 1.0] for x in (-hx, hx) for y in (-dy, 15.0) for z in (-hz, hz)]) @ (
            np.linalg.inv(to_local(c, syaw)) @ M)
    alo, ahi = np.minimum(corners[:, :3].min(0), lo), np.maximum(corners[:, :3].max(0), hi)
    e = copy.deepcopy(row_src)
    ev = e["values"]
    ev[HX("file")] = (3, new)
    ev["B37D021F"] = (5, [float(a) for a in ahi])
    ev["ABFB1DC7"] = (5, [float(a) for a in alo])
    ev[HX("world_pos")] = (5, [float(a + b) / 2 for a, b in zip(alo, ahi)])
    r = float(np.linalg.norm(ahi - alo)) / 2
    ev[HX("near_load_distance")] = (2, r + op.NEAR_EXTRA)
    ev[HX("far_load_distance")] = (2, r + op.NEAR_EXTRA + op.FAR_EXTRA)
    if HX("enabled") in ev:
        ev[HX("enabled")] = (ev[HX("enabled")][0], 1)
    rep = {"from": rec["from"], "location": new, "objects": len(nodes), "dropped": dropped, "warnings": warn,
           "blo_last": blo_last == new + ".blo", "aabb": [alo.round(1).tolist(), ahi.round(1).tolist()],
           "near_far": [round(r + op.NEAR_EXTRA, 1), round(r + op.NEAR_EXTRA + op.FAR_EXTRA, 1)],
           "nl_mb": round(sum(len(d) for _, d, _ in res[".nl"] if d) / 1e6, 2), "M": M.round(6).tolist()}
    return res, e, rep


_ROWS = {}


def source_row(path, store=None):
    """The source location's row of the live location index (world.bin; a DLC location's in dlc/<name>/<name>_world.bin)."""
    if "root" not in _ROWS:
        _ROWS["root"] = propfile.Reader(open(lc.WORLD_BIN, "rb").read()).node()
    roots = [(lc.WORLD_BIN, _ROWS["root"])]
    if path.startswith("dlc/"):                                       # B1e: DLC2 bridges
        dlc = path.split("/")[1]
        idx = "dlc/%s/%s_world.bin" % (dlc, dlc)
        if idx not in _ROWS:
            d = (store or Store(lc.DB)).read(idx)[2]
            _ROWS[idx] = propfile.Reader(d).node() if d else {"children": {}}
        roots.insert(0, (idx, _ROWS[idx]))
    for _, root in roots:
        for c in root["children"].values():
            if c["values"].get(HX("file"), (0, ""))[1] == path:
                return c
    raise KeyError("%s: no row in %s" % (path, ", ".join(r for r, _ in roots)))


PATH_RX = re.compile(rb"[A-Za-z0-9_\-]+(?:/[A-Za-z0-9_\-.]+)+\.(?:lod|rbm|ddsc|dds|tga|destc|pfxc|effc|etunec|etune|ftunec|ftune|bsk|"
                     rb"gsc|gdc|xvmc|model_xml|meshc|hrmeshc|trim|vmodc)")


def embedded_needs(src, nodes, blo, mdic_lods):
    """B1e: the bundle entries an embedded bridge needs from its village's bundles: what the nodes name (location_clone
    referenced_files: hashed model / collision / destruction / effect paths, string paths), the kept MDIC models' closure
    (closure_names), and every bundle path any of those files names in its bytes (destruction files name their debris
    models, effects their textures), repeated until nothing joins; a top-level (reference) entry is read from the archives."""
    by_hash = lc.bundle_names(src.loc)
    allnames = set(by_hash.values())
    need = lc.referenced_files(nodes, by_hash, src.loc) | set(mdic_lods)
    need |= {m.group(0).decode("latin-1") for m in PATH_RX.finditer(blo)} & allnames
    data = {n: d for ext in (".nl", ".fl") for n, d, _ in src.loc.b[ext]}
    todo = list(need)
    seen = set()
    while todo:
        n = todo.pop()
        if n in seen:
            continue
        seen.add(n)
        d = data.get(n)
        if d is None and n in data:
            d = src.store.read(n)[2]
        for m in PATH_RX.finditer(d or b""):
            s = m.group(0).decode("latin-1")
            for cand in (s, s[:s.rfind(".")] + ".ddsc"):
                if cand in allnames and cand not in need:
                    need.add(cand)
                    todo.append(cand)
    for ext in (".nl", ".fl"):
        need |= lc.closure_names(src.loc.b[ext], {n for n in need if n.endswith(".lod")}, src.store)
    return need


def verify(store, nl, fl):
    """location_clone.verify_location minus the type-13 hashes bridges keep on purpose (LINK_HASHES)."""
    bad = lc.verify_location(store, nl, fl)
    return [b for b in bad if not any(".%08X ->" % h in b for h in LINK_HASHES)]


def build(spec_path, out):
    """spec: {"folder": unused (locations carry full paths), "index": <index path>, "bridges": [build_one items]}. Writes
    <out>/<location>.nl/.fl per bridge and <out>/<index> with only our rows; prints one summary line per bridge and
    `CHECK OK` when every written .blo resolves (links, tokens, files) and every tune file is in the bundle or the archives."""
    spec = json.load(open(spec_path, encoding="utf-8"))
    st = Store(lc.DB)
    index = {"values": {}, "children": {}}
    ok = True
    report = []
    for item in spec["bridges"]:
        res, row, rep = build_one(st, item, spec.get("folder", ""))
        paths = {}
        for ext, ents in res.items():
            p = os.path.join(out, item["location"] + ext)
            os.makedirs(os.path.dirname(p), exist_ok=True)
            open(p, "wb").write(sarc_write(ents))
            assert [c[0] for c in sarc_entries(open(p, "rb").read())] == [x[0] for x in ents]
            paths[ext] = p
        bad = verify(st, paths[".nl"], paths[".fl"])
        names = {x[0] for ents in res.values() for x in ents}
        nodes = rtpc.parse(next(d for n, d, _ in res[".nl"] if n.endswith(".blo"))).children
        missing = [p for p, _ in op.tune_files(st, nodes) if p not in names and st.read(p)[2] is None]
        for b_ in bad:
            print("  CHECK FAILED %s: %s" % (item["name"], b_))
        for p in missing:
            print("  CHECK FAILED %s: tune file %s neither in the bundle nor the archives" % (item["name"], p))
        if not rep["blo_last"]:
            print("  CHECK FAILED %s: the .blo is not the last .nl entry" % item["name"])
            ok = False
        ok = ok and not bad and not missing
        index["children"][HX(item["location"])] = row
        for w in rep["warnings"]:
            print("  %s: %s" % (item["name"], w if len(w) < 400 else w[:400] + " ..."))
        print("%s: %s -> %s, %d objects%s, .nl %.1f MB, AABB %s .. %s, near / far %g / %g m" % (
            item["name"], rep["from"], item["location"], rep["objects"],
            (" (left out: %s)" % rep["dropped"]) if rep["dropped"] else "", rep["nl_mb"], rep["aabb"][0], rep["aabb"][1],
            *rep["near_far"]))
        report.append(rep)
    dst = os.path.join(out, spec["index"])
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    open(dst, "wb").write(propfile.write_node(index))
    json.dump(report, open(os.path.join(out, "..", "bridges_report.json"), "w"), indent=1)
    print("index %s: %d locations" % (dst, len(index["children"])))
    print("CHECK OK" if ok else "CHECK FAILED")
    return 0 if ok else 1


# ---------------------------------------------------------------- self-test and info
def selftest(names):
    """Identity rebuild: every node keeps its class, name, world and property set (ids remapped consistently, links resolve)."""
    st = Store(lc.DB)
    fails = 0
    for name in names or [r["from"] for r in spans()]:
        rec = resolve_from(name)
        src = Source(st, rec["location"], embedded=rec.get("embedded", False))
        c, yaw, _, deck = frame(src)
        item = {"name": name, "location": rec["location"] + "_selftest", "from": name, "pos": [c[0], c[2]], "yaw": yaw,
                "deck_y": deck, "tag": "selftest/" + name}
        res, row, rep = build_one(st, item, "")
        got = rtpc.parse(next(d for n, d, _ in res[".nl"] if n.endswith(".blo"))).children
        want = src.nodes
        bad = []
        if len(got) != len(want):
            bad.append("node count %d != %d" % (len(got), len(want)))
        idmap = {}
        for g, w in zip(got, want):
            if g.get(CLASS) != w.get(CLASS):
                bad.append("class %s != %s" % (g.get(CLASS), w.get(CLASS)))
                break
            if w.get(WORLD) is not None and not np.allclose(wmat(g), wmat(w), atol=2e-3):
                bad.append("%s world moved by %.4f" % (w.get(NAME), np.abs(wmat(g) - wmat(w)).max()))
            for (gm, _), (wm_, _) in zip(rtpc.walk(g), rtpc.walk(w)):
                gp, wp = {h: (t, v) for h, t, v in gm.props}, {h: (t, v) for h, t, v in wm_.props}
                if set(gp) - {END_PHYS} != set(wp) - {END_PHYS} and set(gp) != set(wp):
                    bad.append("%s: property set differs" % wm_.get(NAME))
                for h, (t, v) in wp.items():
                    if t == 13 and v != bytes(8):
                        nv = gp[h][1]
                        if h in KEEP:
                            if nv != v:
                                bad.append("%08X kept hash changed" % h)
                        elif idmap.setdefault(v, nv) != nv:
                            bad.append("%08X id remapped inconsistently" % h)
                    elif t not in (13, 14) and h not in (WORLD, END_PHYS) and gp[h][1] != v:
                        bad.append("%s.%08X changed" % (wm_.get(NAME), h))
        bad = sorted(set(bad))
        fails += bool(bad)
        print("%s %s: %d nodes%s" % ("FAIL" if bad else "ok", name, len(got), (": " + "; ".join(bad[:6])) if bad else ""))
    print("SELFTEST", "FAILED" if fails else "OK")
    return 1 if fails else 0


def info(name):
    st = Store(lc.DB)
    rec = resolve_from(name)
    src = Source(st, rec["location"])
    print(json.dumps({k: v for k, v in rec.items() if k not in ("pillars",)}, indent=1))
    for p in rec["pillars"]:
        print("pillar", p)
    for ext in (".nl", ".fl"):
        emb = sum(d is not None for _, d, _ in src.loc.b[ext])
        print("%s: %d entries (%d embedded, %.1f MB)" % (ext, len(src.loc.b[ext]), emb,
                                                        sum(len(d) for _, d, _ in src.loc.b[ext] if d) / 1e6))
    print("tune files:", sorted(p for p, _ in op.tune_files(st, src.root.children)))


def schema_options(table=None):
    table = table if table is not None else spans()
    return [{"value": r["from"], "label": r["label"]} for r in table]


def main(argv):
    if not argv:
        sys.exit(__doc__)
    cmd = argv[0]
    if cmd == "spans":
        t = spans()
        if "--write" in argv:              # the editor's copy (B1c reads it first): checked in, test_b1 keeps it equal
            with open(SPANS_JSON, "w", encoding="utf-8", newline="\n") as f:
                f.write(json.dumps(spans_doc(t), indent=1) + "\n")
            print("wrote", SPANS_JSON)
        elif "--json" in argv:
            print(json.dumps(spans_doc(t), indent=1))
        else:
            for r in t:
                print("%-22s %-15s %6.1f m  n %d  deck %5.1f m wide  pillars %d (levels %s)  persist %d  obstacle %d" % (
                    r["from"], r["type"], r["span"], r["n"], r["deck_width"], len(r["pillars"]),
                    ",".join(str(p["levels"]) for p in r["pillars"]), r["persist"], r["obstacle"]))
    elif cmd == "info":
        info(argv[1])
    elif cmd == "build":
        sys.exit(build(argv[1], argv[2]))
    elif cmd == "selftest":
        sys.exit(selftest(argv[1:]))
    elif cmd == "schema":
        print(json.dumps(schema_options(), indent=1))
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
