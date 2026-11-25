"""SL-B3: a whole vanilla location moved in place (the base edit "move" of a location target, docs/research/SL_settlements_live.md
§7; HL_houses_live.md §12 "Vanilla location moved whole").

The location keeps its path, its files' entry names and every object id (base edits of its objects still find them); what moves is
everything location_clone moves for a clone, as one rigid transform M = placement(pivot, pivot + offset, yaw):
  <loc>.nl.mdic / <loc>.fl.mdic   every model instance matrix + culling box
  <loc>.pfic + <loc>.pfs          the static collision: the piece list's origin and the Havok body's placement (pfs.place)
  <loc>.blo                       every top-level object's `world` (children are relative to their parent: they follow)
  <loc>.obc / <loc>.vegc          occluder boxes, placed plants
Embedded entries are replaced in the bundle; a reference entry (a file the patch moved to the top level) is embedded under its own
name instead. Both bundles get a .toc that lists exactly what they hold. The location index row (streaming AABB, centre) is NOT
moved: the row lives in the vanilla index, and a second row for the same file would load it twice (DECISION: offsets up to
MAX_OFFSET; the editor warns past it).

  python tools/re/location_move.py move <location path> dx dy dz [--yaw DEG] [--pivot x y z] --out DIR
  python tools/re/location_move.py check <location path>     (pairs, counts: what a move would touch)
"""
import json
import math
import os
import struct
import sys

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import location_clone as lc  # noqa: E402
import rtpc  # noqa: E402
from asset_bundles import sarc_entries  # noqa: E402
from asset_test import sarc_write  # noqa: E402
from landmark import toc_write  # noqa: E402

MAX_OFFSET = 200.0          # m: further and the index row (not moved) streams the location from its old place
CLASS, WORLD = 0x1473B179, 0x6CA6D4B9
WHOLE = [[-1e9, -1e9, 1e9, 1e9]]


def _entry(loc, ext, suffix):
    """(index in loc.b[ext], name) of the entry get(ext, suffix) reads (embedded first, then a reference), or (None, None)."""
    hits = [(i, e[0]) for i, e in enumerate(loc.b[ext]) if e[0].endswith(suffix) and e[1] is not None]
    if hits:
        return hits[0]
    base = loc.path.rsplit("/", 1)[-1] + "."
    refs = [(i, e[0]) for i, e in enumerate(loc.b[ext]) if e[0].endswith(suffix) and e[0].rsplit("/", 1)[-1].startswith(base)]
    return refs[0] if len(refs) == 1 else (None, None)


def pivot_of(loc):
    """Default pivot: the centre of the location's static instances (xz) at their lowest y (what the editor's marker shows)."""
    mn, mf, _, _ = loc.statics()
    boxes = [m["box"] for m in (mn, mf) if len(m["idx"])]
    if not boxes:
        return [0.0, 0.0, 0.0]
    b = np.concatenate(boxes)
    lo, hi = b[:, :3].min(0), b[:, 3:].max(0)
    return [float((lo[0] + hi[0]) / 2), float(lo[1]), float((lo[2] + hi[2]) / 2)]


def move_blo(blo, M):
    """Every top-level node's `world` (row-vector 4x4) times M. -> (bytes, count)."""
    root = rtpc.parse(blo)
    n = 0
    for c in root.children:
        for i, (h, t, v) in enumerate(c.props):
            if h == WORLD and t == 8 and len(v) == 64:
                W = np.frombuffer(v, "<f4").reshape(4, 4).astype(np.float64)
                c.props[i] = (h, t, (W @ M).astype("<f4").tobytes())
                n += 1
    return rtpc.build(root), n


def move(store, path, offset, yaw=0.0, pivot=None):
    """-> ({".nl": entries, ".fl": entries} with entries [(name, bytes or None, size)], report dict)."""
    loc = lc.Location(store, path)
    mn, mf, pc, pfs = loc.statics()
    lc.check_pairing(pc, pfs, enabled=False)
    pivot = list(pivot) if pivot is not None else pivot_of(loc)
    target = [p + o for p, o in zip(pivot, offset)]
    M, quat = lc.placement(pivot, target, float(yaw))
    rep = {"location": path, "pivot": pivot, "offset": list(offset), "yaw": float(yaw)}
    new = {}                                                   # (ext, suffix) -> bytes
    for ext, m, suf in ((".nl", mn, ".nl.mdic"), (".fl", mf, ".fl.mdic")):
        if len(m["idx"]):
            k = dict(m)
            k["mats"], k["box"] = lc.move_mats(m["mats"], M), lc.move_boxes(m["box"], M)
            new[(ext, suf)] = lc.mdic_write(k)
            rep["mdic" + ext[1:]] = len(m["idx"])
    pc2 = dict(pc)
    pc2["origin"] = (pc["origin"].astype(np.float64) @ M).astype(np.float32)
    pfs.place(pc2["origin"][3][:3], quat)
    new[(".nl", ".pfic")] = lc.pfic_write(pc2)
    new[(".fl", ".pfs")] = bytes(pfs.d)
    rep["collision_pieces"] = len(pc["ents"])
    blo = loc.get(".nl", path.rsplit("/", 1)[-1] + ".blo")
    if blo is not None:
        new[(".nl", path.rsplit("/", 1)[-1] + ".blo")], rep["blo_objects"] = move_blo(blo, M)
    for ext, suf, fn in ((".nl", ".obc", lc.obc_select), (".fl", ".vegc", lc.vegc_select)):
        d = loc.get(ext, suf)
        if d is not None:
            r = fn(d, WHOLE, M)
            if r[0] is not None:
                new[(ext, suf)] = r[0]
                rep[suf[1:]] = r[1]
    res = {}
    for ext in (".nl", ".fl"):
        ents = list(loc.b[ext])
        for (e2, suf), data in new.items():
            if e2 != ext:
                continue
            i, name = _entry(loc, ext, suf)
            assert i is not None, ("no entry", path + ext, suf)
            ents[i] = (name, data, len(data))
        res[ext] = ents
    off = math.hypot(offset[0], offset[2])
    rep["warnings"] = ["%s moved %.0f m: its index row stays at the old place (streaming uses it): past %.0f m it may load late"
                       % (path, off, MAX_OFFSET)] if off > MAX_OFFSET else []
    return res, rep


def write(res, path, out):
    """<out>/<path>.nl / .fl (SARC) + their .toc. -> written paths."""
    done = []
    for ext, ents in res.items():
        data = sarc_write(ents, block=32 << 20)     # no entry across a 32 MB block (jc3-editor-assets: the load never ends)
        dst = os.path.join(out, *(path + ext).split("/"))
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        with open(dst, "wb") as f:
            f.write(data)
        toc = [(n, o, s) for n, o, s in sarc_entries(data)]
        with open(dst + ".toc", "wb") as f:
            f.write(toc_write(toc))
        assert [e[0] for e in sarc_entries(data)] == [e[0] for e in ents]
        done += [dst, dst + ".toc"]
    return done


def main(argv):
    if len(argv) >= 6 and argv[0] == "move":
        path, d = argv[1], [float(v) for v in argv[2:5]]
        yaw = float(argv[argv.index("--yaw") + 1]) if "--yaw" in argv else 0.0
        pv = [float(v) for v in argv[argv.index("--pivot") + 1:argv.index("--pivot") + 4]] if "--pivot" in argv else None
        out = argv[argv.index("--out") + 1]
        res, rep = move(lc.Store(lc.DB), path, d, yaw, pv)
        rep["files"] = write(res, path, out)
        print(json.dumps(rep))
        return 0
    if len(argv) == 2 and argv[0] == "check":
        loc = lc.Location(lc.Store(lc.DB), argv[1])
        mn, mf, pc, pfs = loc.statics()
        lc.check_pairing(pc, pfs, enabled=False)
        print(json.dumps({"location": argv[1], "pivot": pivot_of(loc), "mdic": [len(mn["idx"]), len(mf["idx"])], "pieces": len(pc["ents"]),
                          "nl": len(loc.b[".nl"]), "fl": len(loc.b[".fl"])}))
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
