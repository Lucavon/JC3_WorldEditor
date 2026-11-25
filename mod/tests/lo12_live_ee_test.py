"""Offline test of the LO bundle side (tools/editor/live_ee.py, docs/research/LO_live_objects.md §9): what `lo load` / `lo add` get.

  python mod/tests/lo12_live_ee_test.py [--keep DIR]

- --ids build: the bundle's object ids (node ids, entity ids, event tokens) are exactly the ones a real objects_place build of the
  same prop at index I of the location writes (the live object and the built one share their object map keys);
- --ids fresh: new ids per call, none shared with the build;
- user data 0 on every id (CEntityResourceLoader keeps those, so `obj get <oid48>` finds the object);
- the bundle: a SARC with the resources and <path>.epe (no .blo), the .epe holds the prop's top-level nodes;
- the slot mode (LS) is unchanged; bad arguments give one error line.
The stub bundle for the GAME REQUEST stays in build/lo/stub/ (dropzone layout: editor/live/lo12/...).
"""
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.normpath(os.path.join(HERE, "..", ".."))
for p in (os.path.join(WS, "tools", "re"), os.path.join(WS, "tools", "editor")):
    if p not in sys.path:
        sys.path.insert(0, p)

import rtpc  # noqa: E402
from objects_map import bundle  # noqa: E402

ASSET = "models/jc_environments/structures/industrial/cargo_container_a/cargo_container_a_full_white.lod"
LOC = "locations/world_locations/jc3mod_lo12/island_props"
INDEX = 2
NODE_ID, ENTITY_ID = 0xCFFF8405, 0x73D4D940
LIVE_EE = os.path.join(WS, "tools", "editor", "live_ee.py")

failed = 0


def check(ok, what):
    global failed
    print("%s  %s" % ("pass" if ok else "FAIL", what))
    if not ok:
        failed += 1


def run(args, props):
    p = subprocess.run([sys.executable, LIVE_EE] + args, input=json.dumps(props), capture_output=True, text=True, cwd=WS)
    try:
        return json.loads(p.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        return {"ok": False, "error": "no JSON: " + p.stdout[-300:] + p.stderr[-600:]}


def sarc_entries(path):
    """{name: bytes} of a SARC bundle (the same reader objects_map.bundle uses for .nl)."""
    return bundle(path)


def ids_of(nodes):
    """node ids, entity ids, event tokens (8-byte values) of the given top-level nodes and everything below them."""
    out = {"node": set(), "entity": set(), "event": set(), "other13": set()}
    for top in nodes:
        for m, _ in rtpc.walk(top):
            for h, t, v in m.props:
                if t == 13 and v != bytes(8):
                    out["node" if h == NODE_ID else "entity" if h == ENTITY_ID else "other13"].add(v)
                elif t == 14:
                    for i in range(struct.unpack_from("<I", v)[0]):
                        out["event"].add(v[4 + 8 * i:12 + 8 * i])
    return out


def ud_zero(ids):
    return all(struct.unpack("<H", v[6:8])[0] == 0 for s in ids.values() for v in s)


def main(argv):
    keep = argv[argv.index("--keep") + 1] if "--keep" in argv else os.path.join(WS, "build", "lo", "stub")
    tmp = tempfile.mkdtemp(prefix="lo12_")
    try:
        props = {"name": "c", "asset": ASSET, "with": "prefab", "pos": [5, 0, 5], "yaw": 30}
        dz = os.path.join(tmp, "dz")
        # --- build ids ---
        rb = run(["editor/live/lo12/container_build.ee", "-", "--ids", "build", "--loc", LOC, "--index", str(INDEX),
                  "--dropzone", dz, "--work", os.path.join(tmp, "wb")], props)
        check(rb.get("ok") and rb.get("ids") == "build" and rb.get("loc") == LOC and rb.get("index") == INDEX, "--ids build: ok, loc, index: %s" % rb.get("error", ""))
        ents = sarc_entries(os.path.join(dz, "editor", "live", "lo12", "container_build.ee")) if rb.get("ok") else {}
        epe = ents.get("editor/live/lo12/container_build.epe")
        check(epe is not None and not any(n.endswith(".blo") for n in ents), "bundle: <path>.epe, no .blo")
        check(any(n.endswith((".rbm", ".lod", ".ddsc", ".pfxc", ".hrme", ".modelc", ".meshc")) for n in ents), "bundle carries resources: %s" % sorted(ents)[:6])
        live = rtpc.parse(epe).children if epe else []
        check(len(live) == len(rb.get("objects", [])) >= 1, "the .epe's top-level nodes = the reply's objects (%d)" % len(live))
        lids = ids_of(live)
        check(ud_zero(lids) and lids["node"], "build ids: user data 0 on every id (%d node ids)" % len(lids["node"]))
        # the real build of the same prop at index INDEX of LOC (other objects before it)
        filler = {"asset": "models/jc_environments/structures/modern/cafe_furniture_c/cafe_furniture_c_chair_a.lod", "with": "prefab"}
        objs = [dict(filler, pos=[float(10 * i), 0.0, 0.0], yaw=0.0) for i in range(INDEX)]
        objs.append(dict({k: v for k, v in props.items() if k != "name"}, pos=[0.0, 0.0, 0.0], yaw=0.0))
        folder, name = LOC.rsplit("/", 1)
        spec = {"name": name, "folder": folder + "/", "index": "lo12_index.bin", "objects": objs}
        sp = os.path.join(tmp, "spec.json")
        json.dump(spec, open(sp, "w"))
        import objects_place
        so = sys.stdout
        sys.stdout = open(os.devnull, "w")
        try:
            objects_place.build(sp, os.path.join(tmp, "real", "out"))
        finally:
            sys.stdout.close()
            sys.stdout = so
        real = bundle(os.path.join(tmp, "real", "out", *(LOC + ".nl").split("/")))
        bids = ids_of(rtpc.parse(real[LOC + ".blo"]).children)
        for k in ("node", "entity", "event"):
            check(lids[k] <= bids[k], "--ids build %s ids are the real build's (%d of %d)" % (k, len(lids[k]), len(bids[k])))
        # --- fresh ids ---
        r1 = run(["editor/live/lo12/container_fresh.ee", "-", "--ids", "fresh", "--dropzone", dz, "--work", os.path.join(tmp, "wf")], props)
        r2 = run(["editor/live/lo12/container_fresh2.ee", "-", "--ids", "fresh", "--dropzone", dz, "--work", os.path.join(tmp, "wf")], props)
        check(r1.get("ok") and r2.get("ok") and r1.get("ids") == "fresh", "--ids fresh twice: ok")
        f1 = ids_of(rtpc.parse(sarc_entries(os.path.join(dz, "editor", "live", "lo12", "container_fresh.ee"))["editor/live/lo12/container_fresh.epe"]).children)
        f2 = ids_of(rtpc.parse(sarc_entries(os.path.join(dz, "editor", "live", "lo12", "container_fresh2.ee"))["editor/live/lo12/container_fresh2.epe"]).children)
        check(f1["node"] and not (f1["node"] & f2["node"]) and not (f1["node"] & bids["node"]), "fresh ids: new per call (same work dir), none of the build's")
        check(ud_zero(f1) and ud_zero(f2), "fresh ids: user data 0")
        check(len(f1["node"]) == len(lids["node"]), "fresh: same object count as build")
        # --- instance ids (LO-3): fresh, user-data word 1 on every id of the set and every token, the rest unchanged ---
        ri = run(["editor/live/lo12/barrel_inst.ee", "-", "--ids", "instance", "--dropzone", dz, "--work", os.path.join(tmp, "wi")],
                 {"asset": "models/jc_environments/props/barrel/jc2_barrel_a.lod", "with": "prefab"})
        check(ri.get("ok") and ri.get("ids") == "instance", "--ids instance: ok %s" % ri.get("error", ""))
        inst = ids_of(rtpc.parse(sarc_entries(os.path.join(dz, "editor", "live", "lo12", "barrel_inst.ee"))["editor/live/lo12/barrel_inst.epe"]).children) if ri.get("ok") else {}
        word = lambda v: struct.unpack("<H", v[6:8])[0]  # noqa: E731
        own = {v[:6] for v in inst.get("node", set()) | inst.get("entity", set())}
        check(inst and all(word(v) == 1 for k in ("node", "entity", "event") for v in inst[k]) and inst["event"],
              "instance: word 1 on %d node ids, %d entity ids, %d event tokens" % (len(inst.get("node", ())), len(inst.get("entity", ())), len(inst.get("event", ()))))
        check(all(word(v) == (1 if v[:6] in own else 0) for v in inst.get("other13", set())), "instance: references into the set marked, others left")
        # --- refusals / slot mode ---
        check(not run(["editor/live/x.ee", "-", "--ids", "build", "--dropzone", dz], props).get("ok"), "--ids build without --loc refused")
        check(not run(["editor/live/x.ee", "-", "--ids", "nope", "--dropzone", dz], props).get("ok"), "--ids nope refused")
        check(not run(["../x.ee", "-", "--dropzone", dz], props).get("ok"), "path with .. refused")
        check(not run(["5", "-", "--ids", "fresh", "--dropzone", dz], props).get("ok"), "--ids on a slot refused")
        rs = run(["5", "-", "--dropzone", dz, "--work", os.path.join(tmp, "ws")], props)
        check(rs.get("ok") and rs.get("slot") == 5 and rs.get("path") == "editor/entities/jc3mod_live/slot_0005.ee" and
              "editor/entities/jc3mod_live/slot_0005.epe" in sarc_entries(os.path.join(dz, "editor", "entities", "jc3mod_live", "slot_0005.ee")),
              "slot mode unchanged (slot_0005.ee with slot_0005.epe)")
        # the stub bundles for the GAME REQUEST (fresh ids: no clash with a built island_props object)
        os.makedirs(keep, exist_ok=True)
        for f in ("container_build.ee", "container_fresh.ee", "container_fresh2.ee"):
            dst = os.path.join(keep, "editor", "live", "lo12")
            os.makedirs(dst, exist_ok=True)
            shutil.copy2(os.path.join(dz, "editor", "live", "lo12", f), dst)
        json.dump({"build": rb, "fresh": r1, "fresh2": r2}, open(os.path.join(keep, "stub_ids.json"), "w"), indent=1)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("%s (%d failed)" % ("FAILED" if failed else "all passed", failed))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
