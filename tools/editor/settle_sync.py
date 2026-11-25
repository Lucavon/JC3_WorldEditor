"""SL: settlement / outpost / province / region changes of a Sync as live `settle` commands (DLL settle_live, docs/research/
SL_settlements_live.md §4). sync_plan calls this for global/revolution.revolutionc, the regions global location and the
settlement names / tasks instead of planning a restart, when the running game's DLL answers `settle`.

What is live (records in memory, read every frame / on every lookup / at each PDA map open):
  - a region / province / settlement border (`settle put` with the build's own Border / Center / RadiusSq / Clockwise),
  - a settlement's type, invisible flag, name hash, a new settlement record (the engine's builder adds it; PDA, spawn / traffic
    lookups), a removed settlement (`settle drop`: no border, off the PDA, not counted),
  - a chaos record's position (`settle chaos`).
What waits for the next world start (listed, no restart prompt: "later"):
  - a new settlement's CSettlement object (discovery, banner, liberation), its profile task (progress saved), its label.
What needs a restart (with the reason): a region / province added or removed or renamed, a settlement renamed or moved to
another province, chaos records added / removed / re-typed, any other field, any other change of the regions location (restart
points, music, rebel swaps ...).

  python tools/editor/settle_sync.py diff OLD.revolutionc NEW.revolutionc     prints the plan part (JSON)
"""
import json
import os
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.normpath(os.path.join(HERE, "..", ".."))
for p in (os.path.join(WS, "tools", "re"), os.path.join(WS, "tools", "adf")):
    if p not in sys.path:
        sys.path.insert(0, p)

BORDER = ("Border", "Center", "RadiusSq", "Clockwise")
SET_LIVE = BORDER + ("Type", "Invisible", "LocalizedName")
OID, CLASS = 0xCFFF8405, 0x1473B179
# .blo properties of these classes the engine never reads (hashes absent from the exe, revolution.md §3): border, aabb, winding,
# number; plus the settlement's own matrix (m_Transform: `settle put` moves it with the border's centre, where the builder stands it)
UNREAD = {b"CRegion": {"border", "winding", "number"}, b"CProvince": {"border", "winding", "number"},
          b"CSettlement": {"border", "aabb", "winding", "number", "world"}}
PROBE = None            # tests: callable() -> bool instead of asking the running game


def _h(name):
    from asset_catalog import hashlittle
    return hashlittle(name.encode())


def records(data):
    """{"Regions" | "Provinces" | "Settlements" | "Chaos": {ID: {field: value}}} of revolution.revolutionc bytes."""
    import avadf
    from avadf import decode_instance
    adf = avadf.load(data)
    rev = decode_instance(adf, adf.instances[0], adf.type_library())
    out = {}
    for k in ("Regions", "Provinces", "Settlements", "Chaos", "ROMs", "Chops", "Priests", "ResupplyPoints"):
        rows = {}
        for i, r in enumerate(rev[k]):
            d = {f: _plain(v) for f, v in dict(r).items()}
            rows[int(d.get("ID", i)) if "ID" in d else ("#%d" % i)] = d
        out[k] = rows
    return out


def _plain(v):
    if isinstance(v, (list, tuple)) or (hasattr(v, "__iter__") and not isinstance(v, (str, bytes, dict))):
        try:
            return [_plain(x) for x in v]
        except TypeError:
            pass
    if isinstance(v, float):
        return float(v)
    if isinstance(v, int):
        return int(v)
    return str(v)


def _num(v):
    return ("%.9g" % v) if isinstance(v, float) else str(int(v))


def put_line(kind, r):
    """`settle put` of a record as built: NAME ID LOC TYPE INVIS CW CX CY CZ RSQ F..."""
    c = r["Center"]
    vals = [r.get("LocalizedName", 0), r.get("Type", 0) if kind == "s" else 0, r.get("Invisible", 0) if kind == "s" else 0,
            r["Clockwise"], c[0], c[1], c[2], r["RadiusSq"]] + list(r["Border"])
    return "settle put %s:%s %016x %s" % (kind, _name_arg(r["Name"]), int(r["ID"]), " ".join(_num(v) for v in vals))


def _name_arg(name):
    """A record name as one link token: %XX for '%' and whitespace (the DLL's sm::Unescape)."""
    return "".join("%%%02X" % ord(ch) if ch == "%" or ch.isspace() else ch for ch in name)


def diff(da, db):
    """Plan part for the revolution file: {"lines": [...], "restart": [reason], "later": [detail], "notes": [...]}"""
    out = {"lines": [], "restart": [], "later": [], "notes": []}
    if da is None:
        out["restart"].append("the old revolution records are not available: what the running game holds is unknown")
        return out
    A, B = records(da), records(db)
    for k, kind in (("Regions", "r"), ("Provinces", "p"), ("Settlements", "s")):
        a, b = A[k], B[k]
        live = SET_LIVE if kind == "s" else BORDER + ("LocalizedName",)
        for rid in sorted(set(a) | set(b), key=str):
            ra, rb = a.get(rid), b.get(rid)
            if ra is None:
                if kind != "s":
                    out["restart"].append("%s %s added: its CRegion / CProvince object and record load together at a world start" % (k[:-1].lower(), rb["Name"]))
                    continue
                out["lines"].append(put_line("s", rb))
                out["later"].append("new settlement %s: border, PDA icon and spawn / traffic lookups are live; discovery, its banner and "
                                    "liberation need its CSettlement object (next game start)" % rb["Name"])
                continue
            if rb is None:
                if kind != "s":
                    out["restart"].append("%s %s removed: a world start drops its record" % (k[:-1].lower(), ra["Name"]))
                    continue
                out["lines"].append("settle drop s:%s" % _name_arg(ra["Name"]))
                out["notes"].append("settlement %s removed: dropped live (no border, off the PDA, not counted); gone for good at the next start" % ra["Name"])
                continue
            if ra == rb:
                continue
            other = sorted(f for f in set(ra) | set(rb) if ra.get(f) != rb.get(f) and f not in live)
            if other:
                out["restart"].append("%s %s: %s changed (no live path)" % (k[:-1].lower(), ra["Name"], ", ".join(other)))
                continue
            out["lines"].append(put_line(kind, rb))
    if A["Settlements"] != B["Settlements"]:                   # a settlement whose centre left its province
        homes_a, homes_b = _homes(A), _homes(B)
        for rid, h in homes_b.items():
            if rid in homes_a and homes_a[rid] != h:
                out["restart"].append("settlement %s moved from province %s to %s: the record stays in its old province until a restart"
                                      % (B["Settlements"][rid]["Name"], homes_a[rid], h))
    ca, cb = A["Chaos"], B["Chaos"]
    for rid in sorted(set(ca) | set(cb), key=str):
        x, y = ca.get(rid), cb.get(rid)
        if x == y:
            continue
        if x is None or y is None:
            out["restart"].append("chaos object record %s %s: chaos records are matched to their objects at a world start"
                                  % ((y or x)["Name"], "added" if x is None else "removed"))
            continue
        other = sorted(f for f in set(x) | set(y) if x.get(f) != y.get(f) and f != "Position")
        if other:
            out["restart"].append("chaos object %s: %s changed" % (x["Name"], ", ".join(other)))
            continue
        p = y["Position"]
        out["lines"].append("settle chaos %016x %s %s %s" % (int(rid), _num(p[0]), _num(p[1]), _num(p[2])))
    for k in ("ROMs", "Chops", "Priests", "ResupplyPoints"):
        if A[k] != B[k]:
            out["restart"].append("revolution %s changed (no live path)" % k)
    return out


def _homes(recs):
    """settlement ID -> the name of the first province whose border holds its centre (the builder's rule)."""
    import settlement_place as sp
    provs = []
    for p in recs["Provinces"].values():
        loop = sp.loop_of(p["Border"])
        provs.append((p["Name"], loop, p["Clockwise"], p["Center"], p["RadiusSq"]))
    out = {}
    for rid, s in recs["Settlements"].items():
        cx, cz = s["Center"][0], s["Center"][2]
        out[rid] = next((n for n, loop, cw, c, r2 in provs if len(loop) >= 4 and sp.engine_inside(loop, cw, c, r2, cx, cz)), None)
    return out


def _blo_nodes(data):
    """{object id (a, b) or path: (class, {prop hash: value}, child count)} of every node of a .bl / .blo."""
    import rtpc
    from asset_bundles import sarc_entries
    out = {}
    try:
        entries = sarc_entries(data)
        roots = [(n, rtpc.parse(data[o:o + ln])) for n, o, ln in entries]
    except Exception:
        roots = [("", rtpc.parse(data))]

    def walk(n, path):
        oid = n.get(OID)
        key = tuple(struct.unpack("<II", oid)) if isinstance(oid, (bytes, bytearray)) and len(oid) == 8 else path
        out[key] = (n.get(CLASS), {k: v for k, _, v in n.props}, len(n.children))
        for i, c in enumerate(n.children):
            walk(c, path + (i,))
    for name, r in roots:
        walk(r, (name,))
    return out


def regions_bl(da, db):
    """Plan part for the regions global location: {"covered": bool, "restart": [...], "later": [...], "notes": [...]}. Covered =
    every difference is a property the engine does not read (border / aabb / winding / number) or a CSettlement added / removed /
    moved (its record is handled by `settle`)."""
    out = {"covered": True, "restart": [], "later": [], "notes": []}
    if da is None or db is None:
        out["covered"] = False
        out["restart"].append("the old or new regions location is not readable")
        return out
    unread = {cls: {_h(p) for p in props} for cls, props in UNREAD.items()}
    A, B = _blo_nodes(da), _blo_nodes(db)
    for k in sorted(set(A) | set(B), key=str):
        a, b = A.get(k), B.get(k)
        if a == b:
            continue
        cls = (b or a)[0]
        if a is None or b is None:
            if cls == b"CSettlement":
                if a is None:
                    out["later"].append("a new CSettlement object loads at the next game start (discovery, banner, liberation)")
                continue
            out["covered"] = False
            out["restart"].append("%s %s in the regions location: objects of a global location load once per session"
                                  % (cls.decode(errors="replace") if cls else "node", "added" if a is None else "removed"))
            continue
        skip = unread.get(cls, set())
        props = sorted(h for h in set(a[1]) | set(b[1]) if a[1].get(h) != b[1].get(h) and h not in skip)
        if props or a[2] != b[2]:
            out["covered"] = False
            out["restart"].append("%s changed in the regions location (%s): read once at load" % (
                cls.decode(errors="replace") if cls else "node", ", ".join("%08X" % h for h in props) or "children"))
    return out


def answers(cache):
    """Does the running game's DLL do `settle` with its gate on? (cached per plan)"""
    if "settle" not in cache:
        probe = PROBE
        if probe is None:
            tools = os.path.join(WS, "tools")
            if tools not in sys.path:
                sys.path.insert(0, tools)
            import game_link
            probe = game_link.settle_answers
        cache["settle"] = bool(probe())
    return cache["settle"]


def main(argv):
    if len(argv) == 4 and argv[1] == "diff":
        print(json.dumps(diff(open(argv[2], "rb").read(), open(argv[3], "rb").read()), indent=1))
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
