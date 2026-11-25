"""O6a: the distant-light list (night dots seen from kilometres away) for a build: vanilla `global/all_lightobjects.light_infoc`
plus an entry per light of the given locations.

Usage (from workspace/):
  python tools/re/distant_lights.py build OUT [--mode auto|all] [--vanilla FILE] [--report FILE] SRC...
  python tools/re/distant_lights.py selftest

SRC = .blo files or SARC bundles (.nl/.fl/.bl/.ee). Mode `auto`: the CDynamicLightObjects with has_distant_lod = 1 (the lights
the tool that wrote the .blo marked: a placed light with `distant`, the street / wall-lamp prefab lights, a cloned vanilla
building's lights keep the source's flag); `all`: every light. Entry rules, verified 155/155 on vanilla (docs/research/
O6_distant_lod.md 1.3): Position = world position (parent chain composed), Diffuse = min(255, floor(diffuse * multiplier *
255 / 8)), Radius = min(255, int(radius)), HasDistantLod 1, ObjectID = the key CDynamicLightObject::HandleEvent builds from the
node's CFFF8405 (so a destroyed lamp's dot goes dark), Ordinal 0, CellIndex = floor((z+16384)/4096)*8 + floor((x+16384)/4096).

The engine reads the list once at start and keeps it in a map keyed by ObjectID (only 48 of the id's 64 bits survive), and
draws a dot at short(position * 2): |x|, |y|, |z| < 16384 m. So the writer
- skips a light outside +-16,383 m (a problem record, no entry),
- gives a light whose key is already taken (a vanilla dot, or another light of the project: a clone that kept its source's ids)
  another key, vanilla's first free (key + n << 16); its dot then no longer darkens with the lamp (a problem record says so),
- takes the exact same light seen twice (a .blo both embedded in a bundle and loose) once,
- checks the result: decode(encode(list)) has every entry we wrote and every vanilla entry unchanged.
Nothing is written for an empty selection (build() returns the report with no entries).
"""
import json
import os
import sys

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(WS, "tools", "adf"))
import avadf  # noqa: E402
from avadf import decode_instance  # noqa: E402
import rtpc  # noqa: E402
from o6_blo_lights import lights  # noqa: E402
from o6_lightinfo import CELL, HALF, blos_from, cell_of, object_key  # noqa: E402

LIST_PATH = "global/all_lightobjects.light_infoc"
DB = os.path.join(WS, "build", "assets.db")
LIMIT = HALF - 1.0                  # |coordinate| < 16,383 m: the vertex is short(position * 2) (16384 m would overflow)
MODES = ("auto", "all")


def vanilla_bytes(path=None):
    """The live vanilla list (the archives, patch over base game), or the file at `path` (or the bytes passed as `path`)."""
    if isinstance(path, (bytes, bytearray)):
        return bytes(path)
    if path:
        return open(path, "rb").read()
    from asset_closure import Store
    where, _, data = Store(DB).read(LIST_PATH)
    if data is None:
        raise RuntimeError("%s: %s (build/assets.db?)" % (LIST_PATH, where))
    return data


def collect(srcs, mode="auto"):
    """[light dict of o6_blo_lights.lights() + "src"] of every selected light of the .blo files / bundles."""
    if mode not in MODES:
        raise ValueError("lights.distant mode %r: one of %s" % (mode, ", ".join(MODES)))
    out = []
    for src in srcs:
        for name, d in blos_from(src):
            for L in lights(rtpc.parse(d)):
                if mode == "auto" and L["lod"] != 1:
                    continue
                out.append(dict(L, src="%s:%s" % (os.path.basename(src), os.path.basename(name))))
    return out


def entry(light, key):
    """SLightInfo dict of one light under `key` (positions as float32, as stored)."""
    x, y, z = (float(np.float32(v)) for v in light["pos"])
    d = np.array(light["diffuse"], np.float32) * np.float32(light["mult"])
    rgb = np.minimum(255, np.floor(d * np.float32(255 / 8))).astype(int)
    return {"Position": [x, y, z], "Diffuse": bytes(int(c) for c in rgb), "Radius": min(255, max(0, int(light["radius"]))),
            "HasDistantLod": 1, "ObjectID": key, "Ordinal": 0, "CellIndex": int(cell_of(x, z))}


def in_range(pos):
    return all(abs(float(c)) < LIMIT for c in pos)


def plan(base_keys, selected):
    """([(light, entry)], [problem]): the entries to add to a list whose keys are `base_keys`. A problem is {"severity", "light",
    "src", "pos": [x, z], "msg"}; the order of `selected` decides who keeps a contested key."""
    taken, seen, out, problems = set(base_keys), {}, [], []
    for L in selected:
        where = {"light": L["name"], "src": L["src"], "pos": None if L["pos"] is None else [float(L["pos"][0]), float(L["pos"][2])]}
        if L["pos"] is None or L["oid"] is None or L["diffuse"] is None:
            problems.append(dict(where, severity="warning", msg="light '%s' has no position, id or colour: no distant dot" % L["name"]))
            continue
        if not in_range(L["pos"]):
            problems.append(dict(where, severity="warning", msg="light '%s' at (%.0f, %.0f, %.0f) is outside +-16,383 m: the "
                                 "distant dot cannot show it, so it gets none" % ((L["name"],) + tuple(float(c) for c in L["pos"]))))
            continue
        key = object_key(*L["oid"])
        sig = (key, tuple(round(float(c), 3) for c in L["pos"]))
        if sig in seen:
            continue                                              # the same light read twice (embedded + loose .blo)
        seen[sig] = True
        e = entry(L, key)
        if key in taken:
            n = 1
            while ((key + (n << 16)) & 0xFFFFFFFFFFFFFFFF) in taken:
                n += 1
            e["ObjectID"] = (key + (n << 16)) & 0xFFFFFFFFFFFFFFFF
            problems.append(dict(where, severity="warning", msg="light '%s': its id is already in the distant list (a copy of a "
                                 "vanilla light?); the dot got a new id, so it stays lit when the lamp is destroyed" % L["name"]))
        taken.add(e["ObjectID"])
        out.append((L, e))
    return out, problems


def build(out, srcs, mode="auto", vanilla=None, report=None, selected=None):
    """Write the list to `out`: vanilla + the lights of `srcs` (or the already collected `selected`). Returns the report dict
    {"mode", "vanilla", "entries": [...], "problems": [...], "total"}; no file is written without entries."""
    selected = collect(srcs, mode) if selected is None else selected
    adf = avadf.load(vanilla_bytes(vanilla))
    lib = adf.type_library()
    v = decode_instance(adf, adf.instances[0], lib)
    base = len(v["Lights"])
    adds, problems = plan({int(x["ObjectID"]) for x in v["Lights"]}, selected)
    rep = {"mode": mode, "vanilla": base, "problems": problems, "total": base + len(adds), "entries": [
        {"src": L["src"], "light": L["name"], "pos": [round(c, 2) for c in e["Position"]], "rgb": list(e["Diffuse"]),
         "radius": e["Radius"], "cell": e["CellIndex"], "id": "%016x" % e["ObjectID"], "rerolled": e["ObjectID"] != object_key(*L["oid"])}
        for L, e in adds]}
    if not adds:
        return rep
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    for _, e in adds:
        v["Lights"].append(e)
    avadf.encode_instances(adf, [v], lib)
    adf.save(out)
    back = avadf.load(out)
    bv = decode_instance(back, back.instances[0], back.type_library())["Lights"]
    assert len(bv) == base + len(adds), (len(bv), base, len(adds))
    for (_, e), g in zip(adds, list(bv)[base:]):
        assert g["ObjectID"] == e["ObjectID"] and tuple(g["Position"]) == tuple(e["Position"]) and bytes(g["Diffuse"]) == e["Diffuse"] \
            and g["Radius"] == e["Radius"] and g["CellIndex"] == e["CellIndex"], "decode after encode differs: %r" % (e,)
    if report:
        with open(report, "w", encoding="utf-8", newline="\n") as f:
            json.dump(rep, f, indent=1)
    return rep


def selftest():
    """Vanilla list decode + encode is byte-identical, and the entry rules reproduce the vanilla entries of build/lights/*.blo."""
    import o6_lightinfo
    return o6_lightinfo.selftest()


def main(argv):
    if argv and argv[0] == "selftest":
        sys.exit(0 if selftest() else 1)
    if len(argv) < 3 or argv[0] != "build":
        print(__doc__)
        sys.exit(2)
    opts, rest, i = {}, [], 2
    while i < len(argv):
        if argv[i] in ("--mode", "--vanilla", "--report"):
            opts[argv[i]] = argv[i + 1]
            i += 2
        else:
            rest.append(argv[i])
            i += 1
    rep = build(argv[1], rest, opts.get("--mode", "auto"), opts.get("--vanilla"), opts.get("--report"))
    for p in rep["problems"]:
        print("warning: " + p["msg"])
    if not rep["entries"]:
        print("no light selected: nothing written")
        return
    print("%d distant light(s) added to %d vanilla entries -> %s" % (len(rep["entries"]), rep["vanilla"], argv[1]))


if __name__ == "__main__":
    main(sys.argv[1:])
