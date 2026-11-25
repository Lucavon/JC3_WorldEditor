"""Builds the asset-reference tests T1/T2 of docs/asset-pipeline.md: a row of vanilla guard rails on the generated island.

Usage (from workspace/): python tools/re/asset_test.py t1|t2|t2e|t4|t7 [--n 8]

The rails are CRigidObjects copied from locations/region_02/bridges/bridge_harbor_02.blo (filename =
hashlittle("models/.../guard_rail_a_4m.lod"), collision = hashlittle(".../guard_rail_a_4m_col.pfxc")). Their model exists
only inside vanilla bundles (that one and mm220_bridge_harbor_02.nl), never as a top-level archive file.
  t1: our .nl holds only the .blo -> does the engine find the bundle-only model anyway?   (expected: no rails)
  t2: the rail's files are loose top-level files in dropzone at their vanilla paths and our .nl lists them as SARC
      reference entries (offset 0, real size), like vanilla bundles reference global textures -> one copy per mod works?
  t2e: fallback, the same files embedded in our .nl (what vanilla bundles do)              (expected: rails)
  t4:  t2e's bundle, but listed in dlc/w901_scorpiongun/w901_scorpiongun_world.bin (1 byte = empty in vanilla; the DLC
       loads it through the VFS, so the dropzone copy wins) instead of locations/world.bin -> a project can bring its own
       location index without editing world.bin (needs that DLC installed; restart)                (expected: rails)
  t2c / t2f: t2 (loose + references, z 1040) / t2e (embedded, z 1060) with world.bin num_dynamic_rigid_objects = the rail
       count instead of 0 (vanilla rule; t1/t2/t2e/t4/t7 keep 0). With --base <world.bin> and --out <dir> several tests
       share one package (the matrix run of docs/asset-pipeline.md 6a).
  t7:  a NEW model: models/jc3mod/asset_tests/rail_giant.lod + 3 LOD meshes = the rail scaled 3x by rbm.py, at a path
       the game has never seen, embedded with the vanilla texture/collision; 4 giant rails 12 m apart (expected: giant rails)
Output: build/asset_<t>/dropzone/ (copy its contents into ..\\dropzone; needs a restart because of world.bin):
  locations/world.bin (live patch_win64/game3 copy + one entry), locations/world_locations/asset_tests/asset_<t>.nl,
  t2 also the rail's .lod/.rbm/.pfxc/.ddsc. Rails: x -10256 + 4k, z 1010 (t1), 1030 (t2), 1050 (t2e), 1070 (t4), 1090 (t7), y = generator height, so F5
(island north beach; world -Z = north) is next to them.
"""
import os
import re
import struct
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import terrain_gen  # noqa: E402
from asset_catalog import hashlittle  # noqa: E402
from asset_names import aaf_decompress  # noqa: E402
from asset_bundles import sarc_entries  # noqa: E402
from roads_clone import add_location  # noqa: E402
import propfile  # noqa: E402

WS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..")
SRC_NL = os.path.join(WS, "extracted", "cell_3_5", "raw", "locations", "region_02", "bridges", "bridge_harbor_02.nl")
SRC_BLO = os.path.join(SRC_NL + "_unpacked", "locations", "region_02", "bridges", "bridge_harbor_02.blo")
WORLD_BIN = os.path.join(WS, "extracted", "locations_patch", "locations", "world.bin")   # live: patch_win64/game3
CONVERT = os.path.join(WS, "community-tools-src", "bin", "Gibbed.JustCause3.ConvertProperty.exe")
RAIL = "models/jc_environments/structures/infrastructure/guard_rail_a/guard_rail_a_4m"
CLOSURE = [RAIL + ".lod", RAIL + "_lod1.rbm", RAIL + "_lod2.rbm", RAIL + "_lod3.rbm", RAIL + "_col.pfxc",
           "models/jc_environments/structures/infrastructure/road/textures/atlas_power_line_addons_01_dif.ddsc"]
FOLDER = "locations/world_locations/asset_tests/"
NEW_BASE = "models/jc3mod/asset_tests/rail_giant"   # t7: a model path that exists nowhere in the game
NEW_LOD = NEW_BASE + ".lod"
T7_SCALE = 3.0


def mk3_only(rbm, data):
    """True when the mesh file holds GeneralMK3 blocks only (the one kind scale_rbm can scale) and parses to its end."""
    h, bl, end = rbm.blocks(data)
    return end == len(data) and all(f for _, f, _ in bl)


def scale_rbm(rbm, data, k):
    """A vanilla GeneralMK3 mesh scaled k x: positions are s16 snorm times the block's `scale`, so scaling `scale` and the
    header bounding box scales the model (normals and UVs unchanged). k = a number, or [kx, ky, kz] (per axis, all > 0): the
    block scale then takes the largest factor and the s16 positions of the other axes shrink by their ratio (an axis scaled
    down loses a little position precision; normals stay those of the unscaled mesh). Equal factors = the number's bytes."""
    kk = [float(v) for v in k] if hasattr(k, "__len__") else [float(k)] * 3
    if kk[0] == kk[1] == kk[2]:
        kk = kk[0]
    h, bl, end = rbm.blocks(data)
    assert mk3_only(rbm, data), "only GeneralMK3-only meshes"
    out = bytearray(data[:h["data"]])
    n = struct.unpack_from("<I", data, 0)[0]
    axes = kk if isinstance(kk, list) else [kk] * 3
    struct.pack_into("<6f", out, 16 + n, *(v * a for v, a in zip(h["bbox"], axes * 2)))
    for t, f, _ in bl:
        if isinstance(kk, list):
            import numpy as np
            kmax = max(kk)
            pos = np.frombuffer(f["positions"], "<i2").reshape(-1, f["pos_stride"] // 2).copy()
            pos[:, :3] = np.round(pos[:, :3] * (np.array(kk) / kmax)).astype("<i2")
            f = dict(f, scale=f["scale"] * kmax, positions=pos.tobytes())
        else:
            f = dict(f, scale=f["scale"] * kk)
        out += struct.pack("<I", t) + rbm.write_mk3(f)
    return bytes(out)


def sarc_write(entries, block=None):
    """entries: [(name, bytes or None, size)] -> SARC v2 (Gibbed SmallPack layout; None = reference entry, offset 0).
    block: AAF block size of the bundle (32 MB for big vanilla bundles): an entry that would straddle a block boundary starts
    at the boundary instead, as in vanilla global/landmarks_gen.bl (the streaming loader never finishes otherwise)."""
    al = lambda n, a: (n + a - 1) // a * a
    head = al(16 + sum(4 + al(len(n), 4) + 8 for n, _, _ in entries), 16)
    body, index, pos = bytearray(), bytearray(), head
    for name, data, size in entries:
        nb = name.encode("ascii")
        nb += b"\0" * (al(len(nb), 4) - len(nb))
        if data is None:
            off = 0
        else:
            pad = al(pos, 4) - pos
            if block and (pos + pad) // block != (pos + pad + len(data) - 1) // block:
                pad = al(pos, block) - pos
            body += b"\0" * pad
            pos += pad
            off, size = pos, len(data)
            body += data
            pos += len(data)
        index += struct.pack("<I", len(nb)) + nb + struct.pack("<II", off, size)
    index += b"\0" * (al(len(index), 16) - len(index))
    out = struct.pack("<I4sII", 4, b"SARC", 2, len(index)) + index
    assert len(out) <= head
    return out + b"\0" * (head - len(out)) + bytes(body)


def rail_objects(test, n):
    t = open(SRC_XML, encoding="utf-8-sig").read()
    objs = re.findall(r'(\t\t<object id="[0-9A-F]+">.*?\n\t\t</object>\n)', t, re.S)
    tpl = next(o for o in objs if 'type="int">1988639222<' in o)
    tpl = re.sub(r'\t\t\t<object id="[0-9A-F]+">\s*<value id="1473B179" type="string">SDCRef</value>.*?\t\t\t</object>\n', "",
                 tpl, flags=re.S)                                       # no damage controller in our location
    tpl = re.sub(r'(type="vec_events">)[^<]*(<)', r"\1\2", tpl)          # no links to vanilla event targets
    root_open = re.match(r'(.*?<container[^>]*>\s*<object id="[0-9A-F]+">)', t, re.S).group(1)
    if test == "t7":                                                    # our new model instead of the vanilla one
        h = hashlittle(NEW_LOD.encode())
        tpl = tpl.replace('type="int">1988639222<', 'type="int">%d<' % (h - (1 << 32) if h >= 1 << 31 else h))
    H = terrain_gen.Island(1, 4)
    z = {"t1": 1010.0, "t2": 1030.0, "t2c": 1040.0, "t2e": 1050.0, "t2f": 1060.0, "t4": 1070.0, "t7": 1090.0}[test]
    step = 4.0 * (T7_SCALE if test == "t7" else 1)
    out, lo, hi = [], [1e9] * 3, [-1e9] * 3
    for k in range(n):
        x = -10256.0 + step * k
        y = float(H(x, z))
        o = tpl
        o = re.sub(r'(<value id="6CA6D4B9" type="mat">)[^<]*', r"\g<1>1,0,0,0, 0,1,0,0, 0,0,1,0, %.3f,%.3f,%.3f,1" % (x, y, z), o, count=1)
        # Vanilla id rules (bridge_harbor_02): _entity_object_id (73D4D940, the CGameObjectMap key) is the parent's value in
        # every sub-object (334/334); the per-node id (CFFF8405) is unique; sub-node RTPC ids are per-type constants
        # (70C1649E SPhysicsParams 40x), so only the top-level node id is new.
        ent = hashlittle(("asset_%s rail %d" % (test, k)).encode())
        ids = iter(range(1000))
        o = re.sub(r'(<value id="73D4D940" type="objectid">)\d+,(\d+)<', lambda m: "%s%d,%s<" % (m.group(1), ent, m.group(2)), o)
        o = re.sub(r'(<value id="CFFF8405" type="objectid">)\d+,(\d+)<',
                   lambda m: "%s%d,%s<" % (m.group(1), hashlittle(("asset_%s rail %d %d" % (test, k, next(ids))).encode()), m.group(2)), o)
        o = re.sub(r'^\t\t<object id="[0-9A-F]+">', '\t\t<object id="%08X">' % hashlittle(("asset_%s obj %d" % (test, k)).encode()), o)
        out.append(o)
        for i, v in enumerate((x, y, z)):
            lo[i], hi[i] = min(lo[i], v - 6 * step / 4), max(hi[i], v + 6 * step / 4)
    return root_open + "\n" + "".join(out) + "\t</object>\n</container>\n", lo, hi


def main(argv):
    test = argv[0] if argv else ""
    if test not in ("t1", "t2", "t2c", "t2e", "t2f", "t4", "t7"):
        sys.exit(__doc__)
    if test == "t7":
        n = int(argv[argv.index("--n") + 1]) if "--n" in argv else 4
    else:
        n = int(argv[argv.index("--n") + 1]) if "--n" in argv else 8
    name = "asset_" + test
    out = argv[argv.index("--out") + 1] if "--out" in argv else os.path.join(WS, "build", name, "dropzone")
    base_wb = argv[argv.index("--base") + 1] if "--base" in argv else WORLD_BIN
    tmp = os.path.join(WS, "build", name, "work")
    os.makedirs(tmp, exist_ok=True)
    global SRC_XML
    SRC_XML = os.path.join(tmp, "bridge_harbor_02.xml")
    subprocess.run([CONVERT, "-e", SRC_BLO, SRC_XML], check=True, capture_output=True)
    xml, lo, hi = rail_objects(test, n)
    open(os.path.join(tmp, name + ".xml"), "w", encoding="utf-8").write(xml)
    blo = os.path.join(tmp, name + ".blo")
    subprocess.run([CONVERT, "-i", os.path.join(tmp, name + ".xml"), blo], check=True, capture_output=True)
    entries = [(FOLDER + name + ".blo", open(blo, "rb").read(), None)]
    if test in ("t2", "t2c", "t2e", "t2f", "t4"):
        d = aaf_decompress(open(SRC_NL, "rb").read())
        inner = {nm: (o, s) for nm, o, s in sarc_entries(d)}
        for path in CLOSURE:
            o, s = inner[path]
            assert o, path
            if test in ("t2e", "t2f", "t4"):
                entries.append((path, d[o:o + s], None))         # embedded copy
                print(f"  {path}: {s} B embedded")
                continue
            dst = os.path.join(out, path)
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            open(dst, "wb").write(d[o:o + s])
            entries.append((path, None, s))                     # reference entry: resolved through the VFS
            print(f"  {path}: {s} B loose + reference entry")
    if test == "t7":
        # A new asset at a path the game has never seen: the rail's LOD meshes scaled T7_SCALE x (rbm.py writes them; its
        # rebuild of vanilla GeneralMK3 meshes is byte-identical), a new .lod listing them, the vanilla texture and the
        # vanilla collision embedded as in t2e (so only "is a new model path loaded?" is tested).
        import rbm
        d = aaf_decompress(open(SRC_NL, "rb").read())
        inner = {nm: (o, s) for nm, o, s in sarc_entries(d)}
        lines = []
        for k in (1, 2, 3):
            src = d[slice(*(lambda o, s: (o, o + s))(*inner[f"{RAIL}_lod{k}.rbm"]))]
            entries.append((f"{NEW_BASE}_lod{k}.rbm", scale_rbm(rbm, src, T7_SCALE), None))
            lines.append(f"{NEW_BASE}_lod{k}.rbm")
        lod = "\r\n".join(lines + [lines[-1], "-", "3.0"]) + "\r\n"     # same shape as the vanilla .lod
        entries.append((NEW_LOD, lod.encode("ascii"), None))
        for path in CLOSURE[4:]:                                         # collision + texture, embedded
            o, s = inner[path]
            entries.append((path, d[o:o + s], None))
        print(f"  new model {NEW_LOD}: 3 LOD meshes scaled {T7_SCALE}x + vanilla texture/collision embedded")
    # Vanilla dependency order (127 extracted .nl/.fl: every .lod after its .rbm 7571/7571, textures before meshes 88/88,
    # .blo last 122/122): a TLodModel binds its LOD meshes when it is created, so meshes listed after it never attach
    # (empty model bbox, NaN instance bbox, culled; docs/asset-pipeline.md 6a). --unordered keeps the old order (A/B).
    if "--unordered" not in argv:
        rank = {"ddsc": 0, "hmddsc": 0, "rbm": 1, "lod": 2, "pfxc": 3, "blo": 9}
        entries.sort(key=lambda e: rank.get(e[0].rsplit(".", 1)[-1], 5))
    nl = os.path.join(out, FOLDER + name + ".nl")
    os.makedirs(os.path.dirname(nl), exist_ok=True)
    open(nl, "wb").write(sarc_write(entries))
    check = sarc_entries(open(nl, "rb").read())
    assert [c[0] for c in check] == [e[0] for e in entries], check
    wb = add_location(base_wb, name, lo, hi, folder=FOLDER, num_dynamic_rigid_objects=n if test in ("t2c", "t2f") else 0)
    if test == "t4":
        root = propfile.Reader(wb).node()
        key = "%08X" % hashlittle((FOLDER + name).encode())
        own = {"values": {}, "children": {key: root["children"][key]}}
        dst = os.path.join(out, "dlc", "w901_scorpiongun", "w901_scorpiongun_world.bin")
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        open(dst, "wb").write(propfile.write_node(own))
        print(f"  DLC location index {dst}: 1 location")
    else:
        os.makedirs(os.path.join(out, "locations"), exist_ok=True)
        open(os.path.join(out, "locations", "world.bin"), "wb").write(wb)
    print(f"{name}: {n} rails, AABB {[round(v) for v in lo]} .. {[round(v) for v in hi]}; files in {out}")


if __name__ == "__main__":
    main(sys.argv[1:])
