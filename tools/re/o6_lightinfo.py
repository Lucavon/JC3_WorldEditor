"""O6: decode global/all_lightobjects.light_infoc (the distant-light dot list) and survey it.

Usage:
  python tools\\re\\o6_lightinfo.py stats [file]          counts, cell grid check, radius / colour histograms
  python tools\\re\\o6_lightinfo.py near X Z R [file]      entries within R m of (X, Z)
  python tools\\re\\o6_lightinfo.py npy [file]             write build/o6/lightinfo.npz (pos, rgb, radius, lod, id, ord, cell)
  python tools\\re\\o6_lightinfo.py add OUT [--all] SRC...  prototype writer: vanilla list + the CDynamicLightObjects of SRC
                                                          (.blo files or SARC bundles .nl/.fl/.bl/.ee); only has_distant_lod=1
                                                          unless --all; writes OUT (+ OUT.json report)
  python tools\\re\\o6_lightinfo.py selftest [file]        decode + re-encode == original bytes; entry rules on build/lights/*.blo

Default file: build/o6/raw/global/all_lightobjects.light_infoc (o6_extract.py).
Entry rules (verified 144/144 on five vanilla .blo, docs/research/O6_distant_lod.md §1): Position = light world pos (parent chain
composed), Diffuse = min(255, floor(diffuse * multiplier * 255 / 8)) per channel, Radius = min(255, int(radius)),
HasDistantLod = 1, ObjectID = lo16(id0) << 48 | hi16(id0) << 32 | lo16(id1) << 16 for CFFF8405 = (id0, id1), Ordinal = 0,
CellIndex = floor((z + 16384) / 4096) * 8 + floor((x + 16384) / 4096).
"""
import json
import struct
import os
import sys

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, os.path.join(WS, "tools", "adf"))
import avadf  # noqa: E402
from avadf import decode_instance  # noqa: E402

DEFAULT = os.path.join(WS, "build", "o6", "raw", "global", "all_lightobjects.light_infoc")
CELL = 4096.0          # CLightManager per-cell AABB: x = (cell & 7) * 4096 - 16384, z = (cell >> 3) * 4096 - 16384
HALF = 16384.0


def load(path=DEFAULT):
    adf = avadf.load(path)
    lib = adf.type_library()
    v = decode_instance(adf, adf.instances[0], lib)
    L = v["Lights"]
    n = len(L)
    a = {
        "pos": np.array([x["Position"] for x in L], np.float32).reshape(n, 3),
        "rgb": np.array([list(x["Diffuse"]) for x in L], np.uint8).reshape(n, 3),
        "radius": np.array([x["Radius"] for x in L], np.uint8),
        "lod": np.array([x["HasDistantLod"] for x in L], np.uint8),
        "id": np.array([x["ObjectID"] for x in L], np.uint64),
        "ord": np.array([x["Ordinal"] for x in L], np.uint32),
        "cell": np.array([x["CellIndex"] for x in L], np.uint16),
    }
    return a


def cell_of(x, z):
    cx = np.floor((x + HALF) / CELL).astype(int)
    cz = np.floor((z + HALF) / CELL).astype(int)
    return cz * 8 + cx


def stats(a):
    n = len(a["lod"])
    print(f"entries {n}")
    print("HasDistantLod:", dict(zip(*[x.tolist() for x in np.unique(a['lod'], return_counts=True)])))
    p = a["pos"]
    print("pos min", p.min(0), "max", p.max(0))
    c = cell_of(p[:, 0], p[:, 2])
    ok = (c == a["cell"]).mean()
    print(f"CellIndex == floor((x,z)+16384)/4096 (z*8+x): {ok*100:.2f} %")
    bad = np.nonzero(c != a["cell"])[0][:5]
    for i in bad:
        print("  mismatch", p[i], a["cell"][i], c[i])
    print("cells used", np.unique(a["cell"]).size, "max", a["cell"].max())
    cnt = np.bincount(a["cell"], minlength=64).reshape(8, 8)
    print("per cell (rows z, cols x):\n", cnt)
    print("ids unique", np.unique(a["id"]).size, "sorted by id:", bool(np.all(np.diff(a["id"].astype(np.float64)) >= 0)))
    ids = a["id"]
    print("id low16 zero:", float(((ids & np.uint64(0xffff)) == 0).mean()))
    print("id examples:", [f"{int(x):016x}" for x in ids[:8]])
    print("ordinal: min", a["ord"].min(), "max", a["ord"].max(), "unique", np.unique(a["ord"]).size,
          "== index", bool(np.all(a["ord"] == np.arange(n))))
    r, rc = np.unique(a["radius"], return_counts=True)
    top = np.argsort(-rc)[:15]
    print("radius (u8) top:", [(int(r[i]), int(rc[i])) for i in top])
    rgb = a["rgb"].astype(int)
    key = rgb[:, 0] << 16 | rgb[:, 1] << 8 | rgb[:, 2]
    k, kc = np.unique(key, return_counts=True)
    top = np.argsort(-kc)[:12]
    print("colour top:", [(f"{int(k[i]):06x}", int(kc[i])) for i in top])
    print("black (000000):", int((key == 0).sum()))
    for lod in (0, 1):
        m = a["lod"] == lod
        print(f"lod={lod}: radius mean {a['radius'][m].mean():.1f}, mean rgb {rgb[m].mean(0).round(1)}")


def near(a, x, z, r):
    p = a["pos"]
    d = np.hypot(p[:, 0] - x, p[:, 2] - z)
    idx = np.nonzero(d < r)[0]
    idx = idx[np.argsort(d[idx])]
    print(f"{idx.size} entries within {r} m of ({x}, {z})")
    for i in idx[:60]:
        print(f"  #{i} ord {a['ord'][i]} cell {a['cell'][i]} pos {p[i].round(2).tolist()} rgb {a['rgb'][i].tolist()} "
              f"radius {a['radius'][i]} lod {a['lod'][i]} id {int(a['id'][i]):016x}")


def object_key(id0, id1):
    """SLightInfo.ObjectID / CLightManager map key for a node's CFFF8405 (id0, id1) (CDynamicLightObject::HandleEvent
    builds the same key from the runtime object id before UpdateStaticLight)."""
    return ((id0 & 0xFFFF) << 48) | ((id0 >> 16) << 32) | ((id1 & 0xFFFF) << 16)


def entry_for(light):
    """SLightInfo dict for one light from o6_blo_lights.lights()."""
    x, y, z = (float(v) for v in light["pos"])
    if not (-HALF < x < HALF and -HALF < z < HALF and abs(y) < HALF):
        raise ValueError(f"light outside the +-16384 m grid / short range: {light['pos']}")
    d = np.array(light["diffuse"], np.float32) * np.float32(light["mult"])
    rgb = np.minimum(255, np.floor(d * np.float32(255 / 8))).astype(int)
    return {"Position": [x, y, z], "Diffuse": bytes(int(c) for c in rgb), "Radius": min(255, max(0, int(light["radius"]))),
            "HasDistantLod": 1, "ObjectID": object_key(*light["oid"]), "Ordinal": 0, "CellIndex": int(cell_of(x, z))}


def blos_from(path):
    """[(name, bytes)] of the .blo files in a loose .blo or a SARC bundle."""
    sys.path.insert(0, HERE)
    from asset_bundles import sarc_entries
    d = open(path, "rb").read()
    if d[:4] == b"RTPC":
        return [(os.path.basename(path), d)]
    ents = sarc_entries(d)
    if ents is None:
        raise ValueError(f"{path}: neither RTPC nor SARC")
    return [(n, d[o:o + s]) for n, o, s in ents if n.endswith(".blo") and o]


def add(out, srcs, all_lights=False, base=DEFAULT):
    sys.path.insert(0, HERE)
    import rtpc
    from o6_blo_lights import lights
    adf = avadf.load(base)
    lib = adf.type_library()
    v = decode_instance(adf, adf.instances[0], lib)
    keys = {x["ObjectID"]: i for i, x in enumerate(v["Lights"])}
    report = []
    for src in srcs:
        for name, d in blos_from(src):
            for L in lights(rtpc.parse(d)):
                if L["pos"] is None or L["oid"] is None or (L["lod"] != 1 and not all_lights):
                    continue
                e = entry_for(L)
                k = e["ObjectID"]
                act = "replace" if k in keys else "add"
                if k in keys:
                    v["Lights"][keys[k]] = e
                else:
                    keys[k] = len(v["Lights"])
                    v["Lights"].append(e)
                report.append({"src": name, "light": L["name"], "action": act, "pos": [round(c, 2) for c in e["Position"]],
                               "rgb": list(e["Diffuse"]), "radius": e["Radius"], "cell": e["CellIndex"], "id": f"{k:016x}"})
    avadf.encode_instances(adf, [v], lib)
    adf.save(out)
    back = decode_instance(avadf.load(out), avadf.load(out).instances[0], lib)
    assert len(back["Lights"]) == len(v["Lights"]) and back["Lights"][-1]["ObjectID"] == v["Lights"][-1]["ObjectID"]
    with open(out + ".json", "w") as f:
        json.dump(report, f, indent=1)
    print(f"{len(report)} lights ({sum(r['action'] == 'add' for r in report)} new) -> {out} ({len(back['Lights'])} entries)")
    return report


def selftest(path=DEFAULT):
    sys.path.insert(0, HERE)
    import rtpc
    from o6_blo_lights import lights
    raw = open(path, "rb").read()
    adf = avadf.load(path)
    lib = adf.type_library()
    v = decode_instance(adf, adf.instances[0], lib)
    avadf.encode_instances(adf, [v], lib)
    tmp = os.path.join(WS, "build", "o6", "selftest.light_infoc")
    adf.save(tmp)
    same = open(tmp, "rb").read() == raw
    print(f"decode + encode byte-identical: {same}")
    by = {x["ObjectID"]: x for x in v["Lights"]}
    ok = n = 0
    folder = os.path.join(WS, "build", "lights")
    for f in sorted(os.listdir(folder)):
        if not f.endswith(".blo"):
            continue
        for L in lights(rtpc.parse(open(os.path.join(folder, f), "rb").read())):
            if L["lod"] != 1:
                continue
            n += 1
            e, ref = entry_for(L), by.get(object_key(*L["oid"]))
            if ref and e["Diffuse"] == bytes(ref["Diffuse"]) and e["Radius"] == ref["Radius"] \
                    and e["CellIndex"] == ref["CellIndex"] and np.allclose(e["Position"], ref["Position"], atol=0.02):
                ok += 1
    print(f"entry rules reproduce vanilla: {ok}/{n} has_distant_lod=1 lights of build/lights/*.blo")
    return same and ok == n


def main(argv):
    cmd = argv[0] if argv else "stats"
    if cmd == "add":
        rest = argv[2:]
        add(argv[1], [s for s in rest if s != "--all"], "--all" in rest)
        return
    if cmd == "selftest":
        sys.exit(0 if selftest(*(argv[1:2] or [DEFAULT])) else 1)
    if cmd == "stats":
        stats(load(*(argv[1:2] or [DEFAULT])))
    elif cmd == "near":
        near(load(*(argv[4:5] or [DEFAULT])), float(argv[1]), float(argv[2]), float(argv[3]))
    elif cmd == "npy":
        a = load(*(argv[1:2] or [DEFAULT]))
        out = os.path.join(WS, "build", "o6", "lightinfo.npz")
        np.savez_compressed(out, **a)
        print("wrote", out)
    else:
        print(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
