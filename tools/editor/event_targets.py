"""Index of the vanilla event targets regions, provinces and settlements fire (UI round 3, R3-r3; the event picker of R3-i).

    python tools/editor/event_targets.py        # writes build/cache/event_targets.json (~1 min: every .blo of the file lists)

An event list (RTPC type 14) is pairs (u32 a, u32 b) written 'AAAAAAAA:b' (hex : decimal) in the project files. For every target
that a vanilla CRegion / CProvince / CSettlement fires, the index lists who fires it: class, name, file and the event property
(on_enter_event, do_complete_event ...), and whether a firing file is a mission location (locations/<region>/missions/<mission>/).
FINDING (2026-10-29): the targets are NOT the `_object_id` of any object in the 320 readable .blo files (tried (a, b), rot16(a),
b >> 16, swapped) nor plain bytes of the 524 compiled graphs (graphs/**/*.gdc / .gsc / .gvc), nor known name hashes: their owners
(mission graph nodes, presumably resolved at run time) are not identified, so `owner` stays empty and the picker treats every
vanilla target as risky (it may start or change a mission).
"""
import collections
import json
import os
import re
import struct
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.normpath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(WS, "tools", "re"))
sys.path.insert(0, HERE)
OUT = os.path.join(WS, "build", "cache", "event_targets.json")
FIRING = ("CRegion", "CProvince", "CSettlement")
## Event property names proved by their hash (hashlittle) that the name dictionary lacks. CSettlement fires six more event lists whose
## names are still unknown (hashes 17BBFBA3 9A42E7C3 02476A7B 4DD87B3C 79BE8A6D 051E45BF): they show as hashes.
EXTRA_NAMES = ("on_complete_event",)


def blo_files():
    from asset_catalog import filelist_names
    return sorted({line for line in filelist_names() if line.endswith(".blo")})


def build():
    import rtpc
    from asset_catalog import hashlittle as H
    from asset_closure import Store
    from location_clone import DB
    import vanilla_tables
    names = vanilla_tables.load_names()
    for extra in EXTRA_NAMES:
        names[H(extra.encode())] = extra
    st = Store(DB)
    CLASS, NAME = H(b"_class"), H(b"name")
    targets = collections.OrderedDict()
    t0 = time.time()
    for f in blo_files():
        try:
            _, _, d = st.read(f)
        except Exception:
            continue
        if not d or d[:4] != b"RTPC":
            continue
        for c, _ in rtpc.walk(rtpc.parse(d)):
            cls = c.get(CLASS)
            cls = cls.decode() if isinstance(cls, bytes) else cls
            if cls not in FIRING:
                continue
            nm = c.get(NAME)
            nm = nm.decode("latin-1") if isinstance(nm, bytes) else str(nm)
            for h, t, v in c.props:
                if t != 14:
                    continue
                n = struct.unpack_from("<I", v)[0]
                for i in range(n):
                    a, b = struct.unpack_from("<II", v, 4 + 8 * i)
                    key = "%08X:%d" % (a, b)
                    m = re.search(r"/missions/([a-z]{2}\d{3})", f)
                    targets.setdefault(key, {"id": key, "fired_by": [], "owner": None})["fired_by"].append(
                        {"class": cls, "name": nm, "file": f, "event": names.get(h, "%08X" % h), "mission": m.group(1) if m else None})
    rows = list(targets.values())
    for r in rows:
        first = r["fired_by"][0]
        r["label"] = "%s %s · %s" % (first["class"][1:], first["name"], first["event"])
        r["mission"] = next((x["mission"] for x in r["fired_by"] if x["mission"]), None)
    return {"about": __doc__.split("\n\n")[0], "seconds": round(time.time() - t0, 1), "targets": rows}


def main():
    data = build()
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT, "w", encoding="utf-8", newline="\n") as f:
        json.dump(data, f, indent=1, ensure_ascii=False)
    by = collections.Counter(x["class"] for r in data["targets"] for x in r["fired_by"])
    print("%s: %d targets (%s), %.0f s" % (OUT, len(data["targets"]), dict(by), data["seconds"]))


if __name__ == "__main__":
    main()
