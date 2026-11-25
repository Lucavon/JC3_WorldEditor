"""HL-5: a library house appears in the running game before any build (docs/research/HL_houses_live.md §4, §7 step 3).

  python tools/editor/live_house.py add <unit id> <name> <x> <y> <z> <yaw> [--dropzone DIR] [--lib DIR]
      the unit cloned at the pose (the builder's own transform: footprint centre at the ground point -> (x, y, z), turned by the
      entity yaw) into <dropzone>/locations/world_locations/jc3mod_live/<name>.nl / .fl, and its index row into
      <dropzone>/editor/live/houses/<name>.locadd.bin (world.bin format, for `world locadd <file>`).
      stdout, last line: {"ok", "location", "locadd", "aabb", "ms"}
  python tools/editor/live_house.py remove <name> [--dropzone DIR]
      deletes those files (the editor disables the row first: `world locenable <location> 0`; rows cannot be removed).

The game streams the location in after the `world locadd` (a live CLocation, V hot-reload.md); from then on the editor moves it with
`house move <location> F M` like a built house. A build writes the house under its build name; the editor then disables the live row.
"""
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, os.path.join(WS, "tools", "re"))

import location_clone as lc  # noqa: E402
import propfile  # noqa: E402
from asset_test import sarc_write  # noqa: E402

DROPZONE = os.path.normpath(os.path.join(WS, "..", "dropzone"))
LIB = os.path.join(WS, "build", "house_lib")
FOLDER = "locations/world_locations/jc3mod_live/"
LOCADD = "editor/live/houses/"


def paths(name, dropzone):
    dropzone = os.path.abspath(dropzone)  # `world locadd` reads the file by path
    loc = FOLDER + name
    return loc, [os.path.join(dropzone, *(loc + ext).split("/")) for ext in (".nl", ".fl")], \
        os.path.join(dropzone, *(LOCADD + name + ".locadd.bin").split("/"))


def add(uid, name, pos, yaw, dropzone=DROPZONE, lib=LIB):
    t0 = time.time()
    unit = json.load(open(os.path.join(lib, "units", uid + ".json")))
    x0, z0, x1, z1 = unit["footprint"]
    st = lc.LibStore(lc.Store(lc.DB), lib)
    # buildings_spec's item for a unit: pivot = the footprint centre at the ground point (y 0), yaw = the entity's world yaw
    item = {"name": name, "source": unit["location"], "boxes": [[-1000.0, -1000.0, 1000.0, 1000.0]], "match": "", "unit": True,
            "row_source": unit["source"], "pivot": [(x0 + x1) / 2, 0.0, (z0 + z1) / 2], "target": [float(v) for v in pos],
            "yaw": float(yaw)}
    res, lo, hi, counts = lc.clone(st, item, FOLDER)
    loc, files, locadd = paths(name, dropzone)
    for (ext, ents), p in zip(sorted(res.items(), key=lambda kv: kv[0] != ".nl"), files):
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "wb") as f:
            f.write(sarc_write(ents))
    root_src = propfile.Reader(open(lc.WORLD_BIN, "rb").read()).node()
    e = lc.world_entry(root_src, unit["source"], loc, lo, hi, counts)
    lc.stream_distances(e, item, lo, hi)
    os.makedirs(os.path.dirname(locadd), exist_ok=True)
    with open(locadd, "wb") as f:
        f.write(propfile.write_node({"values": {}, "children": {lc.H(loc): e}}))
    return {"ok": True, "location": loc, "locadd": locadd, "files": files, "aabb": [[float(v) for v in lo], [float(v) for v in hi]],
            "ms": int((time.time() - t0) * 1000)}


def remove(name, dropzone=DROPZONE):
    _, files, locadd = paths(name, dropzone)
    gone = []
    for p in files + [locadd]:
        if os.path.isfile(p):
            os.remove(p)
            gone.append(p)
    return {"ok": True, "removed": gone}


def main(argv):
    opt = lambda k, d: argv[argv.index(k) + 1] if k in argv else d
    dz, lib = opt("--dropzone", DROPZONE), opt("--lib", LIB)
    try:
        if argv and argv[0] == "add" and len(argv) >= 7:
            r = add(argv[1], argv[2], [float(v) for v in argv[3:6]], float(argv[6]), dz, lib)
        elif argv and argv[0] == "remove" and len(argv) >= 2:
            r = remove(argv[1], dz)
        else:
            sys.exit(__doc__)
    except Exception as ex:  # noqa: BLE001  (the editor reads the last line)
        r = {"ok": False, "error": repr(ex)[:300]}
    print(json.dumps(r))


if __name__ == "__main__":
    main(sys.argv[1:])
