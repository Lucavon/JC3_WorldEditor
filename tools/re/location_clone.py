"""Clone the static part of vanilla locations (or a box-selected piece of one) to a new place: the building writer.

Usage (from workspace/):
  python tools/re/location_clone.py selftest <location> ...      MDIC/PFIC writers rebuild the vanilla files byte for byte,
                                                                  .pfs instances match the PFIC entries one to one
  python tools/re/location_clone.py show <location> [x0 z0 x1 z1 [regex]]  static instances (MDIC .nl + .fl) and collision entries
  python tools/re/location_clone.py build <spec.json> <out_dir>   write the clones + their location index (see build())
<location> = vanilla path without extension, e.g. locations/world_locations/48x41/48x41_ridge_settlement.

What a vanilla location's static buildings are made of (decoded 2026-10-18, docs/asset-pipeline.md "Static buildings"):
  <loc>.fl  (far bundle, loaded first, kept while near): far LOD meshes + `.lod` files, `<loc>.fl.mdic` (the building shells:
            walls, houses, church pieces, as model-collection instances), `<loc>.pfs` (all static collision: one Havok packfile,
            hknpPhysicsSceneData -> one static body at the location origin -> hknpStaticCompoundShape, one
            hknpShapeInstance per piece, transforms relative to the body), `<loc>.vegc` (vegetation)
  <loc>.nl  (near bundle): near meshes/textures, `<loc>.nl.mdic` (small details: gutters, cables, chimneys), `<loc>.pfic`
            (PFI: the location origin + per collision piece hashlittle(basename), "<model>_col.pfxc" name and the same local
            transform as the .pfs instance; the names exist only here, no such files), `<loc>.blo` (dynamic objects: lamps,
            doors, lights, triggers...), dynamic-object models and collision (.pfxc files).
Clone = keep the selected MDIC instances and collision pieces, move them (pivot -> target, yaw about +Y), rename the
location-named files, prune bundle entries to what the kept models need (vanilla order kept), a .blo with only the
source's lights round the boxes (light_blo: the standalone night lights that hang on a cloned static; the lamps as whole prefabs with their lights, O3g), and one location index entry
copied from the source location's own (near/far distances kept).
Collision pieces that are not selected stay in the .pfs with hknpShapeInstance IS_ENABLED (64, in the low bits of the
transform's column 0 w) cleared, and leave the .pfic.
"""
import copy
import json
import math
import os
import re
import struct
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from asset_catalog import hashlittle  # noqa: E402
from asset_names import aaf_decompress  # noqa: E402
from asset_bundles import sarc_entries  # noqa: E402
from asset_closure import Store, TEX_RX  # noqa: E402
from asset_test import sarc_write  # noqa: E402
import propfile  # noqa: E402
import rtpc  # noqa: E402
import terrain_physics  # noqa: E402

WS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..")
DB = os.path.join(WS, "build", "assets.db")
WORLD_BIN = os.path.join(WS, "extracted", "locations_patch", "locations", "world.bin")   # live: patch_win64/game3


class LibStore:
    """HL-3: a Store that reads a file from a library folder first (house units, tools/re/house_lib.py: <lib>/<path>), then from
    the game (archive references inside a unit's bundles still resolve to the archives)."""

    def __init__(self, base, lib):
        self.base, self.lib = base, lib
        self.bundles = {}  # unit location path -> {entry name: bytes} (embedded entries of its .nl / .fl)

    def _embedded(self, path):
        """An entry embedded in a unit's own bundle (e.g. its .blo inside <unit>.nl), else None."""
        loc = path
        while "." in loc.rsplit("/", 1)[-1]:
            loc = loc[:loc.rfind(".")]
        if loc not in self.bundles:
            ents = {}
            for ext in (".nl", ".fl"):
                f = os.path.join(self.lib, loc + ext)
                if os.path.isfile(f):
                    with open(f, "rb") as fh:
                        d = aaf_decompress(fh.read())
                    ents.update({n: d[o:o + s] for n, o, s in sarc_entries(d) if o})
            self.bundles[loc] = ents
        return self.bundles[loc].get(path)

    def read(self, path):
        f = os.path.join(self.lib, path)
        if os.path.isfile(f):
            with open(f, "rb") as fh:
                return "library", {"path": f}, fh.read()
        d = self._embedded(path)
        if d is not None:
            return "library bundle", {}, d
        return self.base.read(path)

    def __getattr__(self, k):
        return getattr(self.base, k)


def store_for(spec):
    """The Store for a spec: the game's, wrapped by LibStore when the spec names a house library ("library")."""
    st = Store(DB)
    return LibStore(st, spec["library"]) if spec.get("library") else st
H = lambda s: "%08X" % hashlittle(s.encode())
IS_ENABLED = 64


# ---------------------------------------------------------------- MDIC (model collection)
MDIC_ARRAYS = (("mats", "<f4", 16), ("idx", "<u2", 1), ("flags", "<u2", 1), ("vec", "<f4", 3), ("val", "<f4", 1),
               ("box", "<f4", 6))


def mdic_parse(d):
    """Reader traced in FUN_140505790 (called by CLocation::LoadModelCollection 0x140508670): 32-byte header 'MDI\\0',
    u32 12, u32 models, u32 instances, u32 string bytes, u32 ? (not read by the engine; kept), 2 x u32 0; NUL-separated
    .lod paths, padded to 16; then per-instance arrays: 4x4 float world transforms (rows = basis vectors, row 3 =
    translation), u16 model index, u16 flags (bit 0 -> instance flag 0x80, bit 1 -> also registered with a second system),
    3 floats (applied when non-zero and `val` is not the default), 1 float, AABB (min xyz, max xyz; unions into the
    location bounds and feeds the occluder BFBC)."""
    assert d[:4] == b"MDI\0", d[:4]
    ver, nm, ni, sb, unk = struct.unpack_from("<5I", d, 4)
    assert d[24:32] == b"\0" * 8 and sb % 16 == 0
    m = {"ver": ver, "unk": unk, "names": [n.decode() for n in d[32:32 + sb].split(b"\0")[:nm]], "strings": d[32:32 + sb]}
    p = 32 + sb
    for key, dt, k in MDIC_ARRAYS:
        a = np.frombuffer(d, dt, ni * k, p).copy()
        m[key] = a.reshape(ni, 4, 4) if key == "mats" else a.reshape(ni, k) if k > 1 else a
        p += a.nbytes
    assert p == len(d), (p, len(d))
    return m


def mdic_write(m):
    if m.get("strings") and m["strings"].split(b"\0")[:len(m["names"])] == [n.encode() for n in m["names"]]:
        s = m["strings"]
    else:
        s = b"".join(n.encode() + b"\0" for n in m["names"])
        s += b"\0" * (-len(s) % 16)
    out = b"MDI\0" + struct.pack("<5I", m["ver"], len(m["names"]), len(m["idx"]), len(s), m.get("unk", 0)) + b"\0" * 8 + s
    return out + b"".join(m[key].astype(dt).tobytes() for key, dt, _ in MDIC_ARRAYS)


MDIC_EMPTY = b"MDI" + bytes(1) + struct.pack("<5I", 12, 0, 0, 0, 0) + bytes(8)   # a collection with no models and no instances


def mdic_select(m, keep):
    """Keep instances where keep[i]; drop unused model names (indices remapped)."""
    keep = np.asarray(keep, bool)
    used = sorted(set(m["idx"][keep].tolist()))
    remap = {o: n for n, o in enumerate(used)}
    r = {"ver": m["ver"], "unk": m["unk"], "names": [m["names"][i] for i in used]}
    r["idx"] = np.array([remap[i] for i in m["idx"][keep]], np.uint16)
    for key, _, _ in MDIC_ARRAYS:
        if key != "idx":
            r[key] = m[key][keep]
    return r


# ---------------------------------------------------------------- PFIC (collision piece list)
def pfic_parse(d):
    """'PFI\\0', u32 1, u32 3, u32 count, 4x4 origin (row 3 = world position), 48 zero bytes, then per piece u32
    hashlittle(basename), u32 length, path, 4x4 local transform (unaligned)."""
    assert d[:4] == b"PFI\0", d[:4]
    a, b, n = struct.unpack_from("<3I", d, 4)
    r = {"head": (a, b), "origin": np.frombuffer(d, "<f4", 16, 16).reshape(4, 4).copy(), "extra": d[80:128], "ents": []}
    p = 128
    for _ in range(n):
        h, ln = struct.unpack_from("<II", d, p)
        path = d[p + 8:p + 8 + ln].decode()
        m = np.frombuffer(d, "<f4", 16, p + 8 + ln).reshape(4, 4).copy()
        r["ents"].append([h, path, m])
        p += 8 + ln + 64
    assert p == len(d), (p, len(d))
    return r


def pfic_write(r):
    out = bytearray(b"PFI\0" + struct.pack("<3I", *r["head"], len(r["ents"])))
    out += r["origin"].astype("<f4").tobytes() + r["extra"]
    for h, path, m in r["ents"]:
        out += struct.pack("<II", h, len(path)) + path.encode() + m.astype("<f4").tobytes()
    return bytes(out)


# ---------------------------------------------------------------- PFS (static collision packfile)
class Pfs:
    """'PFX\\0' wrapper + Havok 2014.1 packfile. One static body (hknpBodyCinfo: position +0x30, orientation +0x40) and one
    hknpStaticCompoundShape (instances: hkFreeListArray at +0x60, 128-byte hknpShapeInstance)."""

    def __init__(self, data, origin):
        self.d = bytearray(data)
        off = self.d.find(b"\x57\xe0\xe0\x57\x10\xc0\xc0\x10")
        assert off >= 0
        self.pk = off
        self.pf = terrain_physics.Packfile(bytes(self.d[off:]))
        want = struct.pack("<3f", *origin[:3])
        hits = [m.start() for m in re.finditer(re.escape(want), bytes(self.d))]
        assert len(hits) == 1, ("body position", hits)
        self.pos = hits[0]                                     # hkVector4 position, then quaternion at +16
        assert struct.unpack_from("<f", self.d, self.pos + 12)[0] in (0.0, 1.0)
        # The body's m_shape (hknpBodyCinfo +0) is the location's compound; others are nested building compounds.
        cinfo = self.pos - off - self.pf.base - 0x30
        _, lf, gf, vf = struct.unpack_from("<4I", self.pf.d, 0xC0 + 20)    # data section: global fixups (src, sec, dst)
        glob = {}
        for q in range(self.pf.base + gf, self.pf.base + vf, 12):
            src, _, dst = struct.unpack_from("<3I", self.pf.d, q)
            if src == 0xFFFFFFFF:
                break
            glob[src] = dst
        root = glob[cinfo]
        assert root in self.pf.obj("hknpStaticCompoundShape"), root
        self.n = struct.unpack_from("<i", self.pf.d, self.pf.base + root + 0x68)[0]
        self.inst = off + self.pf.base + self.pf.fix[root + 0x60]

    def instance(self, i):
        return np.frombuffer(bytes(self.d[self.inst + 128 * i:self.inst + 128 * i + 64]), "<f4").reshape(4, 4)

    def flags(self, i):
        return struct.unpack_from("<I", self.d, self.inst + 128 * i + 12)[0]

    def disable(self, i):
        o = self.inst + 128 * i + 12
        struct.pack_into("<I", self.d, o, struct.unpack_from("<I", self.d, o)[0] & ~IS_ENABLED)

    def place(self, pos, quat):
        struct.pack_into("<3f", self.d, self.pos, *pos)
        struct.pack_into("<4f", self.d, self.pos + 16, *quat)


# ---------------------------------------------------------------- vanilla location access
class Location:
    def __init__(self, store, path):
        self.path = path
        self.b = {}
        for ext in (".nl", ".fl"):
            where, info, data = store.read(path + ext)
            assert data is not None, (path + ext, where)
            d = aaf_decompress(data)
            self.b[ext] = [(n, d[o:o + s] if o else None, s) for n, o, s in sarc_entries(d)]
            toc = store.read(path + ext + ".toc")[2]
            if toc:
                # The patch's .toc is the real entry list (docs/asset-pipeline.md 6b): offset 0xFFFFFFFF (or 0) = loaded
                # from the archives, e.g. models the patch moved to top-level files and no longer embeds anywhere.
                emb = {n: (dd, sz) for n, dd, sz in self.b[ext]}
                ents, p = [], 0
                while p < len(toc):
                    n = struct.unpack_from("<I", toc, p)[0]
                    name = toc[p + 4:p + 4 + n].split(bytes(1))[0].decode("latin-1")
                    off, size = struct.unpack_from("<II", toc, p + 4 + n)
                    p += 12 + n
                    dd = emb.get(name, (None, size))[0] if off not in (0, 0xFFFFFFFF) else None
                    ents.append((name, dd, size))
                self.b[ext] = ents
        self.store = store

    def get(self, ext, suffix):
        hits = [e for e in self.b[ext] if e[0].endswith(suffix) and e[1] is not None]
        assert len(hits) <= 1, hits
        if not hits:  # HL-3: a .toc reference entry (the patch moved the file to the top level, e.g. town_01_farms' statics)
            refs = [e for e in self.b[ext] if e[0].endswith(suffix) and e[0].rsplit("/", 1)[-1].startswith(self.path.rsplit("/", 1)[-1] + ".")]
            return self.store.read(refs[0][0])[2] if len(refs) == 1 else None
        return hits[0][1]

    def statics(self):
        dn, df = self.get(".nl", ".nl.mdic"), self.get(".fl", ".fl.mdic")
        mn = mdic_parse(dn if dn is not None else MDIC_EMPTY)   # HL-3: some locations have no near (or far) statics
        mf = mdic_parse(df if df is not None else MDIC_EMPTY)
        pc = pfic_parse(self.get(".nl", ".pfic"))
        pfs = Pfs(self.get(".fl", ".pfs"), pc["origin"][3])
        return mn, mf, pc, pfs


def check_pairing(pc, pfs, enabled=True):
    """The .pfs instances are the .pfic pieces, same order and transforms (rotation part; w lanes hold flags). enabled: every
    piece must be enabled (vanilla); a house unit (HL-3) keeps its source's other pieces disabled."""
    assert pfs.n == len(pc["ents"]), (pfs.n, len(pc["ents"]))
    for i, (_, _, m) in enumerate(pc["ents"]):
        a = pfs.instance(i)
        assert np.allclose(a[:, :3], m[:, :3], atol=1e-4), (i, a, m)
        assert not enabled or pfs.flags(i) & IS_ENABLED, i


def selftest(paths):
    st = Store(DB)
    for p in paths:
        loc = Location(st, p)
        for ext, suf in ((".nl", ".nl.mdic"), (".fl", ".fl.mdic")):
            d = loc.get(ext, suf)
            assert mdic_write(mdic_parse(d)) == d, (p, suf)
        d = loc.get(".nl", ".pfic")
        assert pfic_write(pfic_parse(d)) == d, p
        mn, mf, pc, pfs = loc.statics()
        check_pairing(pc, pfs)
        print(f"ok {p}: mdic {len(mn['idx'])} + {len(mf['idx'])}, collision pieces {pfs.n}")


# ---------------------------------------------------------------- transforms
def placement(pivot, target, yaw_deg, pitch_deg=0.0, roll_deg=0.0):
    """4x4 row-vector matrix: p' = p @ M moves pivot to target and turns by yaw (degrees, about +Y; +90 turns +X to -Z,
    i.e. a counter-clockwise turn seen from above with world -Z = north), plus the quaternion (x, y, z, w) of the turn.
    pitch / roll (optional): the project's full rotation (objects_place.euler_rot); 0 = the yaw-only numbers."""
    a = math.radians(yaw_deg)
    c, s = math.cos(a), math.sin(a)
    R = np.array([[c, 0, -s, 0], [0, 1, 0, 0], [s, 0, c, 0], [0, 0, 0, 1]])
    quat = (0.0, math.sin(a / 2), 0.0, math.cos(a / 2))
    if pitch_deg or roll_deg:
        from objects_place import euler_rot
        R = np.eye(4)
        R[:3, :3] = euler_rot(yaw_deg, pitch_deg, roll_deg)
        quat = mat_quat(R[:3, :3])
    T0, T1 = np.eye(4), np.eye(4)
    T0[3, :3] = -np.asarray(pivot, float)
    T1[3, :3] = target
    return T0 @ R @ T1, quat


def mat_quat(R):
    """Unit quaternion (x, y, z, w) of a row-vector rotation R (p' = p @ R; the column-vector matrix is R.T)."""
    m = np.asarray(R, float).T
    w = math.sqrt(max(0.0, 1 + m[0, 0] + m[1, 1] + m[2, 2])) / 2
    x = math.copysign(math.sqrt(max(0.0, 1 + m[0, 0] - m[1, 1] - m[2, 2])) / 2, m[2, 1] - m[1, 2])
    y = math.copysign(math.sqrt(max(0.0, 1 - m[0, 0] + m[1, 1] - m[2, 2])) / 2, m[0, 2] - m[2, 0])
    z = math.copysign(math.sqrt(max(0.0, 1 - m[0, 0] - m[1, 1] + m[2, 2])) / 2, m[1, 0] - m[0, 1])
    return (x, y, z, w)


def move_mats(mats, M):
    return (mats.astype(np.float64) @ M).astype(np.float32)


def move_boxes(box, M):
    out = np.empty_like(box)
    for i, b in enumerate(box.astype(np.float64)):
        c = np.array([[x, y, z, 1] for x in (b[0], b[3]) for y in (b[1], b[4]) for z in (b[2], b[5])]) @ M
        out[i, :3], out[i, 3:] = c[:, :3].min(0), c[:, :3].max(0)
    return out


def in_boxes(p, boxes):
    return any(b[0] <= p[0] <= b[2] and b[1] <= p[2] <= b[3] for b in boxes)


# ---------------------------------------------------------------- bundle pruning
def closure_names(entries, lods, store=None):
    """Names of the bundle entries the kept models need: .lod -> its .rbm lines -> textures in the meshes."""
    by = {n: d for n, d, _ in entries}
    get = lambda n: by[n] if by[n] is not None else (store.read(n)[2] if store else None)   # reference: archives
    need = set()
    for lod in lods:
        if lod not in by:
            continue
        need.add(lod)
        if get(lod) is None:
            continue
        for line in get(lod).decode("latin-1").splitlines():
            line = line.strip()
            if line.endswith(".rbm") and line in by:
                need.add(line)
                for t in TEX_RX.findall(get(line) or b""):
                    t = t.decode("latin-1")
                    t = t[:t.rfind(".")] + ".ddsc"
                    if t in by:
                        need.add(t)
    return need


# ---------------------------------------------------------------- night lights (.blo CDynamicLightObject nodes)
CLASS, WORLD, NODE_ID = 0x1473B179, 0x6CA6D4B9, 0xCFFF8405
LIGHT_MARGIN = 6.0          # m round the item's boxes (build/lights/findings.md: 0-6 m keeps fences/outbuildings out)


LAMP_PART_RADIUS = 1.0  # m: event-wired parts of one lamp (intact model, destruction pieces, timers) stand this close (O3i)
FIXTURE_TOL = 1.0      # m: a standalone light farther than this from every cloned static / lamp has nothing to hang on


DECAL_MARGIN = 0.05     # m: a decal's box must reach this close to a kept static's box (O3j)


def shell_decals(store, item, M, new, loc, out_m):
    """O3j: the source's CStaticDecalObjects in the item's boxes for a shell clone: visible ones only (the 35 % hidden in vanilla
    appear on events, e.g. POST graffiti after a liberation: nothing would show them here) whose oriented box (the `world`
    rows scale a unit box) reaches a kept MDIC instance box within DECAL_MARGIN (it projects onto the cloned wall; one on a
    neighbour's wall or on the ground of the source plaza is left out), moved by M, ids relinked (objects_place), event lists
    with no partner dropped. -> ([nodes], bundle files their textures need, {"kept", "hidden", "off the shell"})."""
    import objects_place as op
    src = rtpc.parse(store.read(item["source"] + ".blo")[2])
    boxes = item.get("boxes") or [[-1e9, -1e9, 1e9, 1e9]]
    statics = [(b[:3] - DECAL_MARGIN, b[3:] + DECAL_MARGIN) for m in out_m.values() for b in m["box"]]
    corners = np.array([[x, y, z, 1.0] for x in (-.5, .5) for y in (-.5, .5) for z in (-.5, .5)])
    picked, info = [], {"kept": 0, "hidden": 0, "off the shell": 0}
    for n in src.children:
        if n.get(CLASS) != b"CStaticDecalObject" or n.get(WORLD) is None:
            continue
        W = np.frombuffer(n.get(WORLD), "<f4").reshape(4, 4).astype(np.float64)
        if not in_boxes(W[3], boxes):
            continue
        vis = n.get(hashlittle(b"visible"))
        if vis is not None and struct.unpack("<i", vis)[0] == 0:
            info["hidden"] += 1
            continue
        c = corners @ (W @ M)
        lo, hi = c[:, :3].min(0), c[:, :3].max(0)
        if not any((lo <= b_hi).all() and (hi >= b_lo).all() for b_lo, b_hi in statics):
            info["off the shell"] += 1
            continue
        picked.append((n, W @ M))
    nodes = [op.copy_node(n) for n, _ in picked]
    op.relink(nodes, new + " decals", keep=op.GLOBAL_IDS)
    for k, (node, (_, W)) in enumerate(zip(nodes, picked)):
        node.set(WORLD, W.astype("<f4").tobytes())
        node.name = hashlittle(("%s decal %d" % (new, k)).encode())
    info["kept"] = len(nodes)
    return nodes, referenced_files(nodes, bundle_names(loc), loc), info


def fixture_check(blo, out_m):
    """O3g: drop the shell's top-level lights that are farther than FIXTURE_TOL from every kept MDIC instance box (`out_m`, the
    moved .nl / .fl instances) and every copied lamp object: their fixture is something the clone does not carry (a neighbour's
    wall, the town round a church), so they would light the air. -> (.blo bytes, number dropped)."""
    root = rtpc.parse(blo)
    boxes = [(b[:3], b[3:]) for m in out_m.values() for b in m["box"]]
    boxes += [(W[3, :3] - 0.5, W[3, :3] + 0.5) for W in (np.frombuffer(c.get(WORLD), "<f4").reshape(4, 4) for c in root.children
              if c.get(CLASS) == b"CRigidObject" and c.get(WORLD) is not None)]
    keep, gone = [], 0
    for c in root.children:
        if c.get(CLASS) == b"CDynamicLightObject" and c.get(WORLD) is not None:
            p = np.frombuffer(c.get(WORLD), "<f4").reshape(4, 4)[3, :3]
            if not boxes or min(float(np.linalg.norm(np.maximum(0, np.maximum(lo - p, p - hi)))) for lo, hi in boxes) > FIXTURE_TOL:
                gone += 1
                continue
        keep.append(c)
    if not gone:
        return blo, 0
    root.children[:] = keep
    return rtpc.build(root), gone


def light_blo(store, item, M, new):
    """The source location's lights in the item's boxes (+ LIGHT_MARGIN) as top-level CDynamicLightObject nodes
    (build/lights/findings.md, docs/asset-pipeline.md 6b "Night lights"). Kind A = top-level lights (world-space `world`),
    copied with world @ M, every event list emptied (type 14), a new per-node id CFFF8405 (hashlittle("<loc> light <k>"),
    second word kept, objects_place.set_ids scheme). Kind B = light children of lamp objects (wall lamps, projectors, street
    lamp heads): **not copied** (O3f bug fix, 2026-10-21): the shell does not carry the lamps (dynamic .blo objects; a street
    lamp head's pole is yet another object), so their lights floated in the air (the user saw house C's street-lamp cone over
    its roof); the shell brings those lamps as whole prefabs instead (full_blo lamps_only, O3g), and clone() drops kind A
    lights with no cloned fixture (fixture_check). Returns (.blo bytes, kind A count, kind B lights in the boxes)."""
    import rtpc
    where, _, d = store.read(item["source"] + ".blo")
    assert d is not None, (item["source"] + ".blo", where)
    src = rtpc.parse(d)
    boxes = [[b[0] - LIGHT_MARGIN, b[1] - LIGHT_MARGIN, b[2] + LIGHT_MARGIN, b[3] + LIGHT_MARGIN]
             for b in item.get("boxes") or [[-1e9, -1e9, 1e9, 1e9]]]
    mat = lambda n: np.frombuffer(n.get(WORLD), "<f4").reshape(4, 4).astype(np.float64)
    is_light = lambda n: n.get(CLASS) == b"CDynamicLightObject"
    picked = []                                  # (node, world-space matrix, kind)
    dropped = 0
    for n in src.children:
        if n.get(WORLD) is None:
            continue
        W = mat(n)
        if is_light(n):
            if in_boxes(W[3], boxes):
                picked.append((n, W, "A"))
            continue
        if in_boxes(W[3], boxes):
            for c in n.children:
                if is_light(c):
                    dropped += 1        # O3f: a lamp object's light without the lamp (not cloned) floats in the air
                for g, _ in rtpc.walk(c):
                    assert g is c or not is_light(g), f"{item['source']}: light nested deeper than one level"
    root = rtpc.Node(hashlittle(item["name"].encode()))
    for k, (n, W, kind) in enumerate(picked):
        c = rtpc.Node(hashlittle(("%s light %d" % (new, k)).encode()),
                      [(h, t, (b"\0" * 4 if t == 14 else v)) for h, t, v in n.props])
        c.set(WORLD, (W @ M).astype("<f4").tobytes())
        if c.get(NODE_ID) is not None:
            c.set(NODE_ID, struct.pack("<II", hashlittle(("%s light %d" % (new, k)).encode()),
                                       struct.unpack("<II", c.get(NODE_ID))[1]))
        root.children.append(c)
    blo = rtpc.build(root)
    assert rtpc.build(rtpc.parse(blo)) == blo
    return blo, sum(k == "A" for _, _, k in picked), dropped


# ---------------------------------------------------------------- full contents (O2): every .blo object round the building
# Classes copied with the building ("contents": "full"). The rest of a vanilla location's .blo is population / mission / AI
# content (spawn and placement rules, settlements, restart points, POIs, context actions with their animations and behaviour
# trees, destruction objects with .destc files, animated scenery, nav-mesh cutters, camera objects): not part of "the building".
FULL_CLASSES = (b"CRigidObject", b"CConstraint", b"CDamageController", b"CTimeTrigger", b"CEventTrigger", b"CCountTrigger",
                b"CEventRepeater", b"CEventRouter", b"CStaticDecalObject", b"CAOVolumeObject", b"CSpeaker",
                b"CEffectPointEmitter", b"CDynamicLightObject", b"CCoverPoint", b"CChaosReward", b"CForcePulse",
                b"CEntityObject", b"CSoundLayerEmitter")
FULL_PRUNE = (b"CInteraction", b"CContextAction", b"CExternalBehaviorTree", b"SCAChild")   # sub-objects dropped (name prefixes)
CONTENT_MARGIN = 6.0        # m round the item's boxes (the lights' LIGHT_MARGIN: 0-6 m keeps fences / outbuildings in)
LINK_RADIUS = 12.0          # m beyond that: nodes linked by id to the set (damage controllers, constraints) are pulled in
SUPPORT_XZ = 0.4            # m: a static's AABB is widened by this sideways when asked what an object stands on / hangs from
SUPPORT_Y = 0.3             # m: ... and by this up / down
GROUND_TOL = 0.5            # m above the item's ground level (pivot y) that still counts as standing on the terrain
STACK_XZ = 0.5              # m: rigid parts closer than this sideways are one object when asking what it stands on
EFFECT_DEPS = re.compile(rb"[A-Za-z0-9_\-./]+\.(?:ddsc|dds|tga|effc|etunec|ftunec|epe)")


def bundle_names(loc):
    """{hashlittle(path): path} of every entry of the source location's .nl and .fl bundles."""
    return {hashlittle(n.encode("latin-1")): n for ext in (".nl", ".fl") for n, _, _ in loc.b[ext]}


def referenced_files(nodes, by_hash, loc):
    """Bundle entries the copied nodes name: hashed paths (model `filename`, `collision`, emitter `effect`: type-1 ints equal to
    hashlittle(entry)), string paths (decal textures `.tga` -> `.ddsc`, `.etune` -> `.etunec`, `.ftune` -> `.ftunec`), then
    what the effect files themselves name (textures, tune files). Entries only the archives hold (shared etunec) are not listed:
    the engine loads those by path. -> set of names."""
    allnames = set(by_hash.values())
    found = set()
    for top in nodes:
        for m, _ in rtpc.walk(top):
            for h, t, v in m.props:
                if t == 1 and len(v) == 4:
                    u = struct.unpack("<I", v)[0]
                    if u in by_hash:
                        found.add(by_hash[u])
                elif t == 3:
                    s = v.decode("latin-1")
                    for c in (s, s[:-4] + ".ddsc", s + "c"):
                        if c in allnames:
                            found.add(c)
    data = {n: d for ext in (".nl", ".fl") for n, d, _ in loc.b[ext] if d is not None}
    todo = [n for n in found if n.endswith(".effc")]
    while todo:
        n = todo.pop()
        for p in set(EFFECT_DEPS.findall(data.get(n) or b"")):
            s = p.decode("latin-1")
            for c in (s, s[:-4] + ".ddsc"):
                if c in allnames and c not in found:
                    found.add(c)
                    if c.endswith(".effc"):
                        todo.append(c)
    return found


def support_check(prefabs, statics, cloned, ground_y, keep=None):
    """Which prefabs (lists of rigid-object nodes joined by id links) stand on / hang from something the clone has.
    A prefab's anchor is its lowest rigid part (a street light's pole foot, a wall lamp's bracket). `statics` = [(name, aabb
    min xyz, max xyz, centre)] of the source's model instances; `cloned(name, centre)` says whether the clone keeps one. The
    statics whose AABB (+ SUPPORT_XZ / SUPPORT_Y) holds the anchor are its supports:
      - one of them is cloned                                -> kept ("shell"), a lamp on the cloned wall;
      - none cloned, anchor <= GROUND_TOL above `ground_y`    -> kept ("ground"), a fence on the yard next to a wall left out;
      - none cloned, higher up                               -> dropped, it would float (fountain steps, a neighbour's wall);
      - no support at all                                    -> kept ("terrain"), the pad / terrain carries it.
    `keep` (regex on model file names, content_keep) forces a prefab with a matching part to stay.
    -> [(kept bool, why str, anchor xyz, [supporting names])] per prefab."""
    out = []
    for parts in prefabs:
        anchor = min((p for p, _ in parts), key=lambda p: p[1])
        names = [m for _, m in parts]
        sup = [(nm, cl) for nm, lo, hi, c in statics
               if lo[0] - SUPPORT_XZ <= anchor[0] <= hi[0] + SUPPORT_XZ and lo[2] - SUPPORT_XZ <= anchor[2] <= hi[2] + SUPPORT_XZ
               and lo[1] - SUPPORT_Y <= anchor[1] <= hi[1] + SUPPORT_Y
               for cl in [cloned(nm, c)]]
        if keep and any(keep.search(m) for m in names):
            out.append((True, "content_keep", anchor, [n for n, _ in sup]))
        elif any(cl for _, cl in sup):
            out.append((True, "shell", anchor, [n for n, cl in sup if cl]))
        elif not sup:
            out.append((True, "terrain", anchor, []))
        elif anchor[1] - ground_y <= GROUND_TOL:
            out.append((True, "ground", anchor, [n for n, _ in sup]))
        else:
            out.append((False, "%.2f m above the ground on %s, not cloned" % (anchor[1] - ground_y, ", ".join(sorted({n for n, _ in sup}))),
                        anchor, [n for n, _ in sup]))
    return out


def full_nodes(root, boxes, margin, exclude=None, by_hash=None, support=None, seed=None, classes=FULL_CLASSES, token_radius=None):
    """The source .blo's top-level nodes that belong to the building: classes of FULL_CLASSES whose `world` position lies in
    a box (+ `margin`), then, repeated until nothing joins, nodes of those classes that are linked by id to the set (it
    references their CFFF8405 / they reference the set's) within LINK_RADIUS of the boxes, and `world`-less ones (event
    repeaters) that are linked by id or share an event token. `exclude` (regex on a rigid object's model file name,
    `by_hash` = bundle_names): every picked prefab (nodes joined by id links) that contains a matching rigid object is dropped
    whole, e.g. the railings of a platform or the chimneys of the neighbouring houses that a partial clone leaves behind.
    `support` (optional dict: statics, cloned, ground_y, keep; support_check) drops, after that, every picked prefab whose
    rigid anchor stands on / hangs from a source static the clone does not keep (the fountain a spotlight stands on, the
    neighbour's wall a lamp hangs from): it would float; support["report"] gets {"kept": {why: prefabs}, "dropped": [{"models",
    "pos" (source anchor), "why"}]}. `seed` (optional predicate): only matching nodes start the set (the shell's lamp objects,
    O3g); `classes`: the classes that may join; `token_radius` (m, O3i): a placed node that shares an event token with the set
    also joins when it stands within this distance of a picked placed node (a lamp's intact model and its timers are wired to
    the destruction pieces by events only). -> (picked nodes in vanilla order, {class: count} left out in the box)."""
    wm = lambda n: np.frombuffer(n.get(WORLD), "<f4").reshape(4, 4).astype(np.float64)
    grow = lambda r: [[b[0] - r, b[1] - r, b[2] + r, b[3] + r] for b in (boxes or [[-1e9, -1e9, 1e9, 1e9]])]
    near, far = grow(margin), grow(margin + LINK_RADIUS)
    allowed = lambda n: n.get(CLASS) in classes
    pick = [n for n in root.children if allowed(n) and n.get(WORLD) is not None and in_boxes(wm(n)[3], near)
            and (seed is None or seed(n))]
    pool = [n for n in root.children if allowed(n) and not any(n is p for p in pick)
            and (n.get(WORLD) is None or in_boxes(wm(n)[3], far))]
    import objects_place as op
    info = {id(n): op.node_ids(n) for n in pool + pick}
    ids, refs, toks = (set().union(*(info[id(n)][k] for n in pick)) for k in range(3))
    spots = [wm(n)[3, :3] for n in pick if n.get(WORLD) is not None]
    close = lambda n: (token_radius is not None and n.get(WORLD) is not None
                       and any(np.linalg.norm(wm(n)[3, :3] - q) <= token_radius for q in spots))
    grew = True
    while grew:
        grew = False
        for n in list(pool):
            i, r, t = info[id(n)]
            if i & refs or r & ids or (n.get(WORLD) is None and t & toks) or (t & toks and close(n)):
                pick.append(n)
                pool.remove(n)
                ids |= i
                refs |= r
                toks |= t
                if n.get(WORLD) is not None:
                    spots.append(wm(n)[3, :3])
                grew = True
    order = {id(n): k for k, n in enumerate(root.children)}
    pick.sort(key=lambda n: order[id(n)])
    left = {}
    model = lambda n: (by_hash or {}).get(struct.unpack("<I", n.get(op.FILENAME))[0], "") if n.get(op.FILENAME) else ""
    mname = lambda n: model(n).rsplit("/", 1)[-1]
    if exclude or support:
        comp = list(range(len(pick)))                 # union-find over id links between picked nodes

        def root_of(a):
            while comp[a] != a:
                comp[a] = comp[comp[a]]
                a = comp[a]
            return a
        for a in range(len(pick)):
            for b in range(a):
                ia, ra, _ = info[id(pick[a])]
                ib, rb, _ = info[id(pick[b])]
                if ia & rb or ib & ra:
                    comp[root_of(a)] = root_of(b)

        def drop(bad, kind):
            nonlocal pick, comp
            for a, n in enumerate(pick):
                if root_of(a) in bad:
                    left[kind + n.get(CLASS).decode()] = left.get(kind + n.get(CLASS).decode(), 0) + 1
            keep = [a for a in range(len(pick)) if root_of(a) not in bad]
            roots = [root_of(a) for a in keep]
            pick = [pick[a] for a in keep]
            comp = [roots.index(r) for r in roots]       # re-index; same grouping
    if exclude:
        rx = re.compile(exclude)
        drop({root_of(a) for a, n in enumerate(pick) if n.get(CLASS) == b"CRigidObject" and rx.search(mname(n))}, "excluded ")
    if support:
        groups = {}
        for a, n in enumerate(pick):
            if n.get(CLASS) == b"CRigidObject" and n.get(WORLD) is not None:
                groups.setdefault(root_of(a), []).append((wm(n)[3, :3], mname(n) or "(no model)"))
        # parts of one object that carry no id link between them (a street light's stacked pole pieces, a projector's fixture /
        # light / destroyed state) stand at the same xz: one prefab for the support question
        roots = list(groups)
        stack = list(range(len(roots)))
        top = lambda i: i if stack[i] == i else top(stack[i])
        for i in range(len(roots)):
            for j in range(i):
                if any(np.hypot(p[0] - q[0], p[2] - q[2]) < STACK_XZ for p, _ in groups[roots[i]] for q, _ in groups[roots[j]]):
                    stack[top(i)] = top(j)
        merged = {}
        for i, r in enumerate(roots):
            merged.setdefault(top(i), []).append(r)
        merged = list(merged.values())
        res = support_check([[x for r in rs for x in groups[r]] for rs in merged], support["statics"], support["cloned"],
                            support["ground_y"], support.get("keep"))
        bad = {r for rs, (ok, _, _, _) in zip(merged, res) if not ok for r in rs}
        dropped = [{"models": sorted({m for r in rs for _, m in groups[r]}), "pos": [round(float(v), 1) for v in res[i][2]],
                    "why": res[i][1]} for i, rs in enumerate(merged) if not res[i][0]]
        support["report"] = {"kept": {w: sum(1 for r in res if r[0] and r[1] == w) for w in ("shell", "ground", "terrain", "content_keep")},
                             "dropped": dropped}
        gone = [n for a, n in enumerate(pick) if root_of(a) in bad]
        drop(bad, "unsupported ")
        # what only served the dropped objects goes with them: triggers, emitters, speakers, lights linked (ids / event tokens)
        # to dropped nodes and to nothing that stays
        linked = lambda a, b: bool(a[0] & b[1] or b[0] & a[1] or a[2] & b[2])
        more = True
        while more and gone:
            more = False
            for n in list(pick):
                if n.get(CLASS) == b"CRigidObject":
                    continue
                nb = [m for m in pick + gone if m is not n and linked(info[id(n)], info[id(m)])]
                if nb and all(any(m is g for g in gone) for m in nb):
                    pick.remove(n)
                    gone.append(n)
                    left["unlinked " + n.get(CLASS).decode()] = left.get("unlinked " + n.get(CLASS).decode(), 0) + 1
                    more = True
    for n in root.children if seed is None else ():
        if not allowed(n) and n.get(WORLD) is not None and in_boxes(wm(n)[3], near):
            left[n.get(CLASS).decode()] = left.get(n.get(CLASS).decode(), 0) + 1
    return pick, left


def prune_children(n):
    n.children[:] = [prune_children(c) for c in n.children if not (c.get(CLASS) or b"").startswith(FULL_PRUNE)]
    return n


def full_blo(store, item, M, new, loc, lamps_only=False):
    """"contents": "full" (docs/asset-pipeline.md 6b "Complete clones"): the source .blo's objects round the building
    (full_nodes: doors, shutters, fences + constraints, decals, AO volumes, speakers, effect emitters, cover points, chaos
    rewards, lights, street lights and wall lamps with their destruction groups) with every sub-object, `world @ M`, and the
    prefab relink of objects_place (new ids, objectid links and event tokens remapped inside the set, links that leave it
    zeroed). Lights come with their parents and keep their events (the shell path flattens them, light_blo).
    lamps_only (O3g, the shell's lamps): only lamp objects (rigid objects with light children) within LIGHT_MARGIN start the
    set, and the id-link closure brings the rest of each lamp prefab (poles, bases, constraints, damage controllers, timers);
    top-level lights stay light_blo's. The support check drops a lamp whose wall is not cloned, lights included.
    -> {"blo", "files" (bundle entries the nodes name), "counts", "warnings", "lo", "hi"}."""
    import objects_place as op
    where, _, d = store.read(item["source"] + ".blo")
    assert d is not None, (item["source"] + ".blo", where)
    src = rtpc.parse(d)
    boxes = item.get("boxes")
    rx = re.compile(item.get("match", ""))
    cloned = lambda name, c: (in_boxes(c, boxes) if boxes else True) and bool(rx.search(name.rsplit("/", 1)[-1]))   # clone()'s sel
    statics = []
    for ext, suf in ((".nl", ".nl.mdic"), (".fl", ".fl.mdic")):
        m = mdic_parse(loc.get(ext, suf))
        statics += [(m["names"][m["idx"][i]], m["box"][i][:3], m["box"][i][3:], m["mats"][i][3]) for i in range(len(m["idx"]))]
    support = {"statics": statics, "cloned": cloned, "ground_y": item["pivot"][1],
               "keep": re.compile(item["content_keep"]) if item.get("content_keep") else None}
    if lamps_only:
        lamp = lambda n: n.get(CLASS) == b"CRigidObject" and any(c.get(CLASS) == b"CDynamicLightObject" for c in n.children)
        picked, left = full_nodes(src, boxes, LIGHT_MARGIN, item.get("content_exclude"), bundle_names(loc), support, seed=lamp,
                                  classes=tuple(c for c in FULL_CLASSES if c != b"CDynamicLightObject"), token_radius=LAMP_PART_RADIUS)
        # triggers / timers that joined through an event token of a lamp the support check then dropped: nothing left to drive
        wpos = lambda n: np.frombuffer(n.get(WORLD), "<f4").reshape(4, 4)[3, :3]
        rigid = [wpos(n) for n in picked if n.get(CLASS) == b"CRigidObject" and n.get(WORLD) is not None]
        orphans = [n for n in picked if n.get(CLASS) != b"CRigidObject" and n.get(WORLD) is not None
                   and not any(np.linalg.norm(wpos(n) - q) <= 2 * LAMP_PART_RADIUS for q in rigid)]
        picked = [n for n in picked if not any(n is o for o in orphans)]
        if orphans:
            left["orphan lamp parts"] = len(orphans)
    else:
        picked, left = full_nodes(src, boxes, item.get("content_margin", CONTENT_MARGIN), item.get("content_exclude"),
                                  bundle_names(loc), support)
    nodes = [prune_children(op.copy_node(n)) for n in picked]
    tag = new + (" lamps" if lamps_only else " full")
    warn = op.relink(nodes, tag, share_entities=True, keep=op.GLOBAL_IDS)   # sound aliases are global (O3c)
    root = rtpc.Node(hashlittle(item["name"].encode()))
    lo, hi = np.full(3, 1e9), np.full(3, -1e9)
    counts = {}
    for k, n in enumerate(nodes):
        cls = n.get(CLASS).decode()
        counts[cls] = counts.get(cls, 0) + 1
        if n.get(WORLD) is not None:
            W = np.frombuffer(n.get(WORLD), "<f4").reshape(4, 4).astype(np.float64) @ M
            n.set(WORLD, W.astype("<f4").tobytes())
            lo, hi = np.minimum(lo, W[3, :3] - 1), np.maximum(hi, W[3, :3] + 1)
        n.name = hashlittle(("%s %s %d" % (new, "lamp" if lamps_only else "obj", k)).encode())
        root.children.append(n)
    blo = rtpc.build(root)
    assert rtpc.build(rtpc.parse(blo)) == blo
    files = referenced_files(nodes, bundle_names(loc), loc)
    return {"blo": blo, "files": files, "counts": counts, "left": left, "warnings": warn, "lo": lo, "hi": hi,
            "support": support.get("report", {"kept": {}, "dropped": []}), "M": M, "nodes": nodes}


def obc_select(data, boxes, M):
    """The location's own occluder boxes (`.obc`: u32 1, u32 n, n x (3 f32 half extents + 4x4 matrix)) centred in one of
    `boxes`, moved by M. -> (bytes or None when none, count, largest half extent)."""
    ver, n = struct.unpack_from("<II", data)
    assert ver == 1 and len(data) == 8 + 76 * n, (ver, n, len(data))
    a = np.frombuffer(data, "<f4", n * 19, 8).reshape(n, 19)
    sel = np.array([in_boxes(r[3 + 12:3 + 15], boxes) for r in a], bool) if n else np.zeros(0, bool)
    if not sel.any():
        return None, 0, 0.0
    he, mats = a[sel, :3], a[sel, 3:].reshape(-1, 4, 4)
    out = np.concatenate([he, move_mats(mats, M).reshape(-1, 16)], 1).astype("<f4")
    return struct.pack("<II", 1, len(out)) + out.tobytes(), int(sel.sum()), float(he.max())


def vegc_select(data, boxes, M):
    """Placed plants (`.vegc`: u32 3, u32 3, u32 count, count x (f32 x, y, z, u32 name hash, u32 0)) in one of `boxes`, moved
    by M (position only). -> (bytes or None when none, count)."""
    a, b, n = struct.unpack_from("<3I", data)
    assert (a, b) == (3, 3) and len(data) == 12 + 20 * n, (a, b, n, len(data))
    rec = np.frombuffer(data, np.dtype([("p", "<f4", 3), ("h", "<u4"), ("z", "<u4")]), n, 12)
    sel = np.array([in_boxes(r, boxes) for r in rec["p"]], bool) if n else np.zeros(0, bool)
    if not sel.any():
        return None, 0
    out = rec[sel].copy()
    out["p"] = (np.c_[out["p"].astype(np.float64), np.ones(len(out))] @ M)[:, :3]
    return struct.pack("<3I", 3, 3, len(out)) + out.tobytes(), len(out)


GLOBAL_LINKS = (0xC9084562, 0x994C6DB3, 0x3D9ADACF, 0xC71FAF09)   # = objects_place.GLOBAL_IDS (sound_object, sound_layer_alias, alias)


def verify_blo(blo, resolve=None):
    """Offline check of a written .blo (docs/asset-pipeline.md 6b "Complete clones"): every CFFF8405 unique; every objectid link
    (type 13 other than CFFF8405 / _entity_object_id) holds the id of a node of the file or is zero; every event token is used
    in two or more slots (an emitter and a listener); `resolve(hash)` (optional) says whether a model / collision / effect hash
    names a file the engine can load. -> list of problem strings (empty = OK)."""
    root = rtpc.parse(blo)
    ids, ents, refs, toks, files, bad = set(), set(), [], {}, [], []
    FILE_PROPS = {(b"CRigidObject", 0x32B409E0), (b"CRigidObject", 0xF16ECA7D), (b"CEffectPointEmitter", 0x8370EA1C)}
    for m, _ in rtpc.walk(root):
        for h, t, v in m.props:
            if t == 13 and h == NODE_ID:
                if v in ids:
                    bad.append("duplicate CFFF8405 %08X:%08X" % struct.unpack("<II", v))
                ids.add(v)
            elif t == 13 and h == 0x73D4D940:
                ents.add(v)
            elif t == 13 and v != bytes(8) and h not in GLOBAL_LINKS:      # global sound aliases are no links (O3c)
                refs.append((m.get(0xD31AB684, b"?").decode("latin-1"), h, v))
            elif t == 14:
                for tok in {v[4 + 8 * i:12 + 8 * i] for i in range(struct.unpack_from("<I", v)[0])}:
                    toks[tok] = toks.get(tok, 0) + 1
            elif t == 1 and (m.get(CLASS), h) in FILE_PROPS and v != bytes(4) and v != bytes([255]) * 4:
                files.append((m.get(CLASS).decode(), m.get(0xD31AB684, b"?").decode("latin-1"), struct.unpack("<I", v)[0]))
    for name, h, v in refs:
        if v not in ids and v not in ents:
            bad.append("%s.%08X -> %08X:%08X is not a node of the file" % (name, h, *struct.unpack("<II", v)))
    for tok, c in toks.items():
        if c < 2:
            bad.append("event token %08X:%08X used once" % struct.unpack("<II", tok))
    if resolve:
        for cls, name, u in files:
            if not resolve(u):
                bad.append("%s '%s': file hash %08X not in the bundle or the archives" % (cls, name, u))
    return bad


def verify_location(store, nl, fl=None):
    """verify_blo on the .blo inside a written .nl bundle (SARC), with file hashes resolved against both written bundles'
    entries and the archives' top-level files."""
    blobs, names = {}, set()
    for p in (nl, fl):
        if p and os.path.exists(p):
            d = open(p, "rb").read()
            for n, o, s in sarc_entries(d):
                names.add(hashlittle(n.encode("latin-1")))
                if n.endswith(".blo"):
                    blobs[n] = d[o:o + s]
    assert len(blobs) == 1, list(blobs)
    return verify_blo(next(iter(blobs.values())), lambda u: u in names or u in store.top)


# ---------------------------------------------------------------- build
def clone(store, item, folder):
    """item: {"name", "source", "boxes": [[x0,z0,x1,z1], ...] (world xz of the source; omitted = everything), "match": regex
    on the model / collision piece file name (e.g. "^romanesque_"; "_col.pfxc" names follow their model's),
    "pivot": [x,y,z] (source world point), "target": [x,y,z], "yaw": degrees}. Returns (.nl entries, .fl entries, AABB).
    HL-3 keys: "indices": {"fl": [...], "nl": [...]} selects MDIC instances by index (boxes then only steer lights / contents) and
    the collision pieces at their positions; "pfic_all": the written .pfic keeps every piece (paired with the .pfs, whose other
    pieces stay disabled: a house unit); "unit": the source is such a unit (disabled pieces allowed)."""
    loc = Location(store, item["source"])
    mn, mf, pc, pfs = loc.statics()
    check_pairing(pc, pfs, enabled=not item.get("unit"))
    boxes = item.get("boxes")
    rx = re.compile(item.get("match", ""))
    sel = lambda p, name: (in_boxes(p, boxes) if boxes else True) and bool(rx.search(name.rsplit("/", 1)[-1]))
    idx_sel = item.get("indices")
    if idx_sel is not None:
        picked = {".nl": set(idx_sel.get("nl", [])), ".fl": set(idx_sel.get("fl", []))}
        at = np.array([m["mats"][i][3][:3] for ext, m in ((".nl", mn), (".fl", mf)) for i in sorted(picked[ext])], float).reshape(-1, 3)
        sel_piece = lambda p, name: bool(len(at)) and float(np.abs(at - np.asarray(p[:3], float)).sum(1).min()) < 0.03
    M, quat = placement(item["pivot"], item["target"], item.get("yaw", 0.0), item.get("pitch", 0.0), item.get("roll", 0.0))
    new = folder + item["name"]
    out_m = {}
    lo, hi = np.full(3, 1e9), np.full(3, -1e9)
    slo, shi = np.full(3, 1e9), np.full(3, -1e9)          # the kept shell's AABB in the source (occluder selection)
    for ext, m in ((".nl", mn), (".fl", mf)):
        if idx_sel is not None:
            keep = [i in picked[ext] for i in range(len(m["idx"]))]
        else:
            keep = [sel(m["mats"][i][3], m["names"][m["idx"][i]]) for i in range(len(m["idx"]))]
        k = mdic_select(m, keep)
        if len(k["idx"]):
            slo, shi = np.minimum(slo, k["box"][:, :3].min(0)), np.maximum(shi, k["box"][:, 3:].max(0))
        k["mats"], k["box"] = move_mats(k["mats"], M), move_boxes(k["box"], M)
        if len(k["idx"]):
            lo, hi = np.minimum(lo, k["box"][:, :3].min(0)), np.maximum(hi, k["box"][:, 3:].max(0))
        out_m[ext] = k
        print(f"  {item['name']} {ext}.mdic: {len(k['idx'])} of {len(m['idx'])} instances")
    origin = pc["origin"][3]
    kept_pc = []
    for i, e in enumerate(pc["ents"]):
        world = e[2][3] + np.array([*origin[:3], 0.0])
        if (sel_piece(world, e[1]) if idx_sel is not None else sel(world, e[1])) and pfs.flags(i) & IS_ENABLED:
            kept_pc.append(e)
        else:
            pfs.disable(i)
    pc2 = dict(pc, ents=list(pc["ents"]) if item.get("pfic_all") else kept_pc)
    pc2["origin"] = (pc["origin"].astype(np.float64) @ M).astype(np.float32)
    pfs.place(pc2["origin"][3][:3], quat)
    print(f"  {item['name']} collision: {len(kept_pc)} of {len(pc['ents'])} pieces enabled")
    contents = item.get("contents", "shell")
    if contents not in ("shell", "full"):
        raise ValueError("%s: contents %r: shell | full" % (item["name"], contents))
    extra, counts, fb = set(), None, None
    if contents == "full":
        fb = full_blo(store, item, M, new, loc)
        blo, extra, counts = fb["blo"], fb["files"], fb["counts"]
        if len(fb["lo"]) and fb["lo"][0] < 1e8:
            lo, hi = np.minimum(lo, fb["lo"]), np.maximum(hi, fb["hi"])
        print(f"  {item['name']} contents full: {sum(counts.values())} objects {dict(sorted(counts.items()))}; "
              f"{len(extra)} bundle files; left out in the box: {fb['left'] or 'nothing'}")
        sr = fb["support"]
        print(f"  {item['name']} support: kept prefabs {sr['kept']}; dropped {len(sr['dropped'])} (nothing under them in the clone):")
        for dd in sr["dropped"]:
            w = (np.array([*dd["pos"], 1.0]) @ M)[:3]
            print(f"     drop {', '.join(dd['models'])}: source {dd['pos']} -> world {np.round(w, 1).tolist()}, {dd['why']}")
        for w in fb["warnings"]:
            print(f"     warning: {w}")
    else:
        # the shell: the source's standalone lights (light_blo) + its lamps as whole prefabs with their lights (O3g: a light
        # always has its fixture; lamps whose wall is not cloned are dropped with their lights)
        blo, na, nb = light_blo(store, item, M, new)
        fb = full_blo(store, item, M, new, loc, lamps_only=True)
        lamps = sum(1 for n in fb["nodes"] for c in n.children if c.get(CLASS) == b"CDynamicLightObject")
        if fb["nodes"]:
            root = rtpc.parse(blo)
            root.children += [rtpc.parse(fb["blo"]).children[k] for k in range(len(fb["nodes"]))]
            blo = rtpc.build(root)
            extra, counts = fb["files"], dict(fb["counts"], CDynamicLightObject=na)
            if fb["lo"][0] < 1e8:
                lo, hi = np.minimum(lo, fb["lo"]), np.maximum(hi, fb["hi"])
        blo, gone = fixture_check(blo, out_m)
        na -= gone
        # O3j: the facade decals (damp stains, dirt, cracks) that project onto the cloned shell
        dn, dfiles, dinfo = shell_decals(store, item, M, new, loc, out_m)
        if dn:
            root = rtpc.parse(blo)
            root.children += dn
            blo = rtpc.build(root)
            extra = set(extra) | dfiles
            counts = dict(counts or {}, CStaticDecalObject=len(dn))
        print(f"  {item['name']} decals: {dinfo}")
        if counts is not None:
            counts["CDynamicLightObject"] = na
        sr = fb["support"]
        print(f"  {item['name']} standalone lights with no cloned fixture within {FIXTURE_TOL:g} m left out: {gone}")
        print(f"  {item['name']} lights: {na} top-level + {lamps} on {sum(1 for n in fb['nodes'] if any(c.get(CLASS) == b'CDynamicLightObject' for c in n.children))} "
              f"lamps ({nb} lamp lights in the boxes); lamp prefabs {dict(sorted(fb['counts'].items()))}; support {sr['kept']}, "
              f"dropped {len(sr['dropped'])}")
        for dd in sr["dropped"]:
            w = (np.array([*dd["pos"], 1.0]) @ M)[:3]
            print(f"     drop {', '.join(dd['models'])}: source {dd['pos']} -> world {np.round(w, 1).tolist()}, {dd['why']}")
        for w in fb["warnings"]:
            print(f"     warning: {w}")
    rename = {item["source"] + ".nl.mdic": (new + ".nl.mdic", mdic_write(out_m[".nl"])),
              item["source"] + ".fl.mdic": (new + ".fl.mdic", mdic_write(out_m[".fl"])),
              item["source"] + ".pfic": (new + ".pfic", pfic_write(pc2)),
              item["source"] + ".pfs": (new + ".pfs", bytes(pfs.d)),
              item["source"] + ".blo": (new + ".blo", blo)}
    if contents == "full":
        # occluder boxes (.nl) centred in the item's boxes and placed plants (.fl) in them (+ margin) move with the building
        boxes = item.get("boxes") or [[-1e9, -1e9, 1e9, 1e9]]
        m = item.get("content_margin", CONTENT_MARGIN)
        # an occluder must lie inside the building (a box poking out of the walls draws opaque black): its centre must be
        # within the kept shell's footprint (+1 m); with no shell instances, within the item's boxes
        obx = [[slo[0] - 1, slo[2] - 1, shi[0] + 1, shi[2] + 1]] if slo[0] < 1e8 else boxes
        for ext, suf, fn, bx in ((".nl", ".obc", obc_select, obx),
                                 (".fl", ".vegc", vegc_select, [[b[0] - m, b[1] - m, b[2] + m, b[3] + m] for b in boxes])):
            d = loc.get(ext, suf)
            if d is None:
                continue
            r = fn(d, bx, M)
            if r[0] is not None:
                rename[item["source"] + suf] = (new + suf, r[0])
            print(f"  {item['name']} {suf}: {r[1]} kept" + (f" (largest half extent {r[2]:.1f} m)" if suf == ".obc" else ""))
    res = {}
    for ext in (".nl", ".fl"):
        lods = set(out_m[".nl"]["names"]) | set(out_m[".fl"]["names"]) | {f for f in extra if f.endswith(".lod")}
        need = closure_names(loc.b[ext], lods, loc.store) | extra
        ents = []
        for n, d, s in loc.b[ext]:
            if n in rename:
                ents.append((rename[n][0], rename[n][1], None))
            elif n in need:
                ents.append((n, d, s))
        res[ext] = ents
        print(f"  {item['name']}{ext}: {len(ents)} of {len(loc.b[ext])} entries, "
              f"{sum(len(d) for _, d, _ in ents if d) / 1e6:.1f} MB embedded")
    return res, lo, hi, counts


def world_entry(root_src, source, new, lo, hi, counts=None):
    src = next(c for c in root_src["children"].values() if c["values"].get(H("file"), (0, ""))[1] == source)
    e = copy.deepcopy(src)
    v = e["values"]
    v[H("file")] = (3, new)
    v["B37D021F"] = (5, [float(a) for a in hi])           # AABB max
    v["ABFB1DC7"] = (5, [float(a) for a in lo])           # AABB min
    v[H("world_pos")] = (5, [float(a + b) / 2 for a, b in zip(lo, hi)])
    for k in ("num_dynamic_rigid_objects", "num_large_dynamic_rigid_objects", "num_havok_destruction_objects",
              "num_large_havok_destruction_objects", "num_chaos_objects", "num_bridge_ends"):
        if H(k) in v:
            v[H(k)] = (1, 0)                              # counts of .blo objects (load priority); ours has none
    if counts:                                            # contents "full": the copied .blo's top-level counts
        if H("num_dynamic_rigid_objects") in v:
            v[H("num_dynamic_rigid_objects")] = (1, counts.get("CRigidObject", 0))
        if H("num_chaos_objects") in v:
            v[H("num_chaos_objects")] = (1, counts.get("CChaosReward", 0))
    return e


def stream_distances(e, item, lo, hi):
    """O4: a clone's load distances. "distances": "source" (default: the source location's row, unchanged) | "rule" (the
    vanilla rule on the clone's own AABB: half diagonal + 500 / + 1000); then "near_distance" / "far_distance" (m) replace
    them (objects_place.set_distances). Advice (near inside the AABB, engine name rules) is printed."""
    import objects_place as op
    mode = item.get("distances", "source")
    if mode not in ("source", "rule"):
        raise SystemExit("%s: distances %r: source | rule" % (item["name"], mode))
    if mode == "rule":
        r = float(np.linalg.norm(np.asarray(hi) - np.asarray(lo))) / 2
        e["values"][H("near_load_distance")] = (2, r + op.NEAR_EXTRA)
        e["values"][H("far_load_distance")] = (2, r + (op.NEAR_EXTRA + op.FAR_EXTRA))
    op.set_distances(e, item.get("near_distance"), item.get("far_distance"), item["name"])
    v = e["values"]
    if mode != "source" or item.get("near_distance") is not None or item.get("far_distance") is not None:
        print(f"  {item['name']}: load distances near {v[H('near_load_distance')][1]:.0f} m, far "
              f"{v[H('far_load_distance')][1]:.0f} m ({mode})")
    for w in op.stream_warnings(e["values"][H("file")][1], e):
        print("  warning: " + w)


def build(spec_path, out):
    """spec: {"folder": "locations/world_locations/jc3mod/", "index": "dlc/w901_scorpiongun/w901_scorpiongun_world.bin",
    "items": [clone items]}. Writes <out>/<folder><name>.nl/.fl and <out>/<index> (only our entries)."""
    spec = json.load(open(spec_path))
    st = store_for(spec)
    folder = spec["folder"]
    root_src = propfile.Reader(open(WORLD_BIN, "rb").read()).node()
    index = {"values": {}, "children": {}}
    for item in spec["items"]:
        res, lo, hi, counts = clone(st, item, folder)
        for ext, ents in res.items():
            p = os.path.join(out, folder + item["name"] + ext)
            os.makedirs(os.path.dirname(p), exist_ok=True)
            open(p, "wb").write(sarc_write(ents))
            assert [c[0] for c in sarc_entries(open(p, "rb").read())] == [e[0] for e in ents]
        if counts is not None:
            bad = verify_location(st, os.path.join(out, folder + item["name"] + ".nl"), os.path.join(out, folder + item["name"] + ".fl"))
            for b_ in bad:
                print(f"  CHECK FAILED {item['name']}: {b_}")
            if bad:
                sys.exit(f"{item['name']}: {len(bad)} unresolved links / files in the written .blo")
            print(f"  {item['name']}: links and files resolve inside the written location")
        e = world_entry(root_src, item.get("row_source", item["source"]), folder + item["name"], lo, hi, counts)
        stream_distances(e, item, lo, hi)
        index["children"][H(folder + item["name"])] = e
        print(f"{item['name']}: AABB {np.round(lo).tolist()} .. {np.round(hi).tolist()}, extensions "
              f"{e['values'].get(H('extensions'), (0, '?'))[1]!r}")
    dst = os.path.join(out, spec["index"])
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    open(dst, "wb").write(propfile.write_node(index))
    print(f"index {dst}: {len(index['children'])} locations")


def show(path, box=None, match=""):
    st = Store(DB)
    loc = Location(st, path)
    mn, mf, pc, pfs = loc.statics()
    check_pairing(pc, pfs)
    for ext, m in ((".nl", mn), (".fl", mf)):
        for i in range(len(m["idx"])):
            p = m["mats"][i][3]
            if box and not in_boxes(p, [box]) or not re.search(match, m["names"][m["idx"][i]].rsplit("/", 1)[1]):
                continue
            b = m["box"][i]
            print("%s %8.1f %7.1f %8.1f  size %5.1f %5.1f %5.1f  %s" % (ext, *p[:3], *(b[3:] - b[:3]),
                                                                       m["names"][m["idx"][i]].rsplit("/", 1)[1]))
    o = pc["origin"][3]
    for h, n, m in pc["ents"]:
        p = m[3][:3] + o[:3]
        if box and not in_boxes(p, [box]) or not re.search(match, n.rsplit("/", 1)[1]):
            continue
        print("col %8.1f %7.1f %8.1f  %s" % (*p, n.rsplit("/", 1)[1]))


def main(argv):
    if not argv:
        sys.exit(__doc__)
    if argv[0] == "selftest":
        selftest(argv[1:])
    elif argv[0] == "show":
        show(argv[1], [float(a) for a in argv[2:6]] if len(argv) >= 6 else None, argv[6] if len(argv) > 6 else "")
    elif argv[0] == "build":
        build(argv[1], argv[2])
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
