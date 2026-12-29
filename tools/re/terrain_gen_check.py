"""Offline check of patches written by terrain_gen.py (run it before every in-game test).

Usage: python tools/re/terrain_gen_check.py <patch file or dir> [...] --cell X Z [--seed N] [--spike M] [--heightmap FILE [--hm-range LO,HI]] [--jobs N] [--style FILE] [--list FILE] [--paint FILE] [--sites FILE] [--waters FILE] [--cliffs FILE] [--sculpt3d FILE] [--sample [--sample-pct P] [--sample-seed N]]
       --list FILE: more patch paths, one per line (long lists: the Windows command line holds ~32 K characters)
       --sample: full checks only for the patches that look risky (a fallback rung or a limit warning, see sample_reasons) and for P % of
       the rest (default 5, chosen by a hash of the file's bytes and the seed); the others get the light checks (everything that needs
       no walk over every texel: corner texels stand in for the spheres, boxes and leaf boxes, and are held against the heightfield). Without --sample every patch gets every check.

Per patch: decodes it once with terrain_unpack.read / terrain_mesh.mesh_arrays (independently of the generator's writer) and checks the
format rules from docs/terrain.md:
quads sorted by metric, the quad-group invariant TriangleIndices[group start + GroupTriIndices[t]] == t, every covered texel
inside its quad's tile and labelled with its triangle in the triangle map, quad bounding spheres and cull-bucket AABBs
containing every texel, the triangles' corner texels within CORNER_OFF of the generator's heightmap, and the decoded surface against it
(sampled on every 7th quad; a figure, no verdict). LOD 9: the
collision tree (unique leaves, every triangle inside its leaf box) and numShapeKeyBits = N.bit_length(). LOD 12: the far
forest (check_forest). LOD 10 with a material map (terrain_gen --style lod10_materials): its size and the material ids (check_lod10_duplex).
--style FILE = the generator's style (palette / species), so the baked trees and materials checked are the ones it asked for.
--paint FILE = the build's paint layers (terrain_paint spec): their trees count as known objects; LOD 9 small plants <= PLANT_MAX_PER_FILE.
--sites FILE / --waters FILE = the build's sites and water boxes: no baked tree may stand within TREE_CLEAR_MARGIN of a clearing, water
box or fully erased paint (B-4: the baked list is the tree collision, docs/terrain.md). Without them that rule is not checked.
T6b / T6c: in a LOD 9 patch with sloped displacement directions every texel lies on its target within TEXEL_MISS (the ground along
its normal, or the fold of --cliffs FILE inside a cliff's strip); every texel of a triangle lies in that triangle's collision leaf
box (all LOD 9 patches); the hole test counts rim lattice points a fold moved off the 512 m line as rim. S3D: with --sculpt3d FILE (a 3D
sculpt's op log, terrain_sculpt3d.py) texels in a sculpted column are held against the solid's zero set instead of H.
"""
import glob
import hashlib
import io
import json
import math
import os
import struct
import sys

import numpy as np
from PIL import Image

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pools  # noqa: E402  (OP-5: a pool that fails instead of hanging, e.g. a worker initializer that raises)
import terrain_gen as tg  # noqa: E402
import terrain_mesh as tm  # noqa: E402
import terrain_physics as tph  # noqa: E402
import terrain_unpack  # noqa: E402
import worldlayout  # noqa: E402


def _read(f):
    """A patch file's terrain_unpack.Unpacked (decoded once), or f itself when the caller already has one."""
    return f if isinstance(f, terrain_unpack.Unpacked) else terrain_unpack.read(f)


_TEMPLATE = {}        # per process: LOD -> (the template patch's DynamicMemoryRequirements, its baked instances)
_PLANT_SETS = {}      # per process: the vegetation sets' plant objects by channel


def template_dmr(lod):
    """(DynamicMemoryRequirements, number of baked instances) of the generator's template patch of that LOD; read once per process."""
    if lod not in _TEMPLATE:
        t = terrain_unpack.read(os.path.join(tg.TEMPLATE_DIR, tg.TEMPLATES[lod] + ".streampatch"))
        n = sum(len(L["Instances"]) for name, v in zip(t.names, t.values) if name == "InstanceDataPatch" for L in v["InstanceDataLayers"])
        _TEMPLATE[lod] = (t.first("StreamPatchFileHeader")["DynamicMemoryRequirements"], n)
    return _TEMPLATE[lod]


def check_forest(f, H, ox, oz, size, errs):
    """LOD 12 far forest (docs/terrain.md "Far forest"): ForestMesh grid vs H, slope bytes, bounds, coverage texture
    (decoded by PIL, independently of the generator's BC3 encoder)."""
    u = _read(f)
    names, values = u.names, u.values
    if "ForestMesh" not in names:
        return ", no far forest"
    fm, vb = values[names.index("ForestMesh")], values[names.index("VegetationDataBuffer")]
    n = int(round(math.sqrt(len(fm["Vertices"]))))
    if n * n != len(fm["Vertices"]) or n != 129:
        errs.append("forest vertex count")
        return ""
    v = np.array([(e["Y"], e["Slope"][0], e["Slope"][1]) for e in fm["Vertices"]], float).reshape(n, n, 3)
    y = v[..., 0] / 65535 * 4096
    c = np.arange(n) * (size / (n - 1))
    gx, gz = np.meshgrid(ox + c, oz + c)                        # row = Z (south first), col = X
    g = tg.forest_ground(H, gx, gz, H.seed)                     # the ground; bare sculpted rock does not carry the canopy
    if (y < g - 0.1).any():
        errs.append(f"forest below ground {float((g - y).max()):.2f} m")
    mn, mx = fm["BoundingMin"], fm["BoundingMax"]
    if (mn[0], mn[2], mx[0], mx[2]) != (ox, oz, ox + size, oz + size):
        errs.append("forest bbox x/z")
    if mn[1] > y.min() + 1e-3 or mx[1] < y.max() - 1e-3:
        errs.append("forest bbox y")
    sx, sz = np.gradient(y, size / (n - 1) / 2)
    enc = lambda s: np.clip(np.round((s + 4) / 8 * 255), 0, 255)
    if max(np.abs(enc(sx) - v[..., 1]).max(), np.abs(enc(sz) - v[..., 2]).max()) > 1:
        errs.append("forest slope bytes")
    b = bytes(vb["Buffer"].data)
    if b[:4] != b"DDS " or b[84:88] != b"DXT5" or struct.unpack_from("<II", b, 12) != (512, 512) or len(b) != 128 + 512 * 512:
        errs.append("forest texture header")
        return ""
    A = np.asarray(Image.open(io.BytesIO(b)).convert("RGBA"))[..., 3].astype(float)
    t = (np.arange(512) + 0.5) * (size / 512)
    tx, tz = np.meshgrid(ox + t, oz + t)
    wet = H(tx, tz) < tg.SEA
    trees = A >= 128
    if (trees & wet).any():
        errs.append(f"forest in water ({int((trees & wet).sum())} texels)")
    return f", forest {trees.mean() * 100:.0f}% (Y - ground median {np.median(y - g):.1f} m, canopy up to {canopy_over_ground(y, trees, H(tx, tz)):.0f} m over its ground)"


def canopy_over_ground(y, trees, ground):
    """How far (m) the canopy grid `y` (129 x 129) hangs over the `ground` (512 x 512 texels) where `trees` stand: the slope's part, or a spike."""
    if not trees.any():
        return 0.0
    r, c = np.nonzero(trees)
    fr, fc = (r + 0.5) / 4, (c + 0.5) / 4
    i, j = fr.astype(int), fc.astype(int)
    u, v = fr - i, fc - j
    at = (y[i, j] * (1 - u) + y[i + 1, j] * u) * (1 - v) + (y[i, j + 1] * (1 - u) + y[i + 1, j + 1] * u) * v
    return float((at - ground[r, c]).max())


def room_in_cell(H, x, z, box, q):
    """tree_room for trees that failed it at their baked point (x, z): True where some position that rounds to the baked value passes.
    The generator tests the exact point and bakes the floor of it (terrain_gen._set_instances: min(int(lx / size * 65536), 65535)), so the exact
    point lies in [baked, baked + q) on each axis, q = size / 65536; a tree is a real failure only when all four corners of that cell fail."""
    ok = np.zeros(len(x), bool)
    for dx in (0.0, q):
        for dz in (0.0, q):
            ok |= tg.tree_room(H, np.asarray(x, float) + dx, np.asarray(z, float) + dz, box)
    return ok


ONLY_GROWN = "  ONLY ITS TREES AND PLANTS"      # ends the line of a refused patch that is fine without them (the terrain step then leaves them out: grown_refused)


def _worst(spots, off, ox, oz, lx, lz):
    """The largest of `off`; its place goes to `spots` as (off, world x, world z)."""
    k = int(np.argmax(off))
    spots.append((float(off[k]), float(ox + lx[k]), float(oz + lz[k])))
    return float(off[k])


def _at(spots):
    """" at (x, z)" of the worst place."""
    return " at (%.0f, %.0f)" % max(spots)[1:]


def check_trees(f, H, lod, px, pz, errs):
    """Baked trees (docs/terrain.md "Mid-range trees"): LOD 10 / 12 files hold 4 InstanceDataPatch blocks for the child tiles
    (LOD 9 / 11), block header at the tile, one tree layer; instances on the ground, inside the tile and the layer bounds,
    upright, known objects; Stats.NumInstances = count."""
    u = _read(f)
    names, values = u.names, u.values
    tiles = [(values[k - 1], values[k]) for k, n in enumerate(names) if n == "InstanceDataPatch"]
    if not tiles:
        return ", no baked trees"
    want = {(2 * px + a, 2 * pz + b) for a in (0, 1) for b in (0, 1)}
    if len(tiles) != 4 or {(t["PatchX"], t["PatchZ"]) for _, t in tiles} != want:
        errs.append("tree tiles")
    known = set(tg.TREES_FOREST) | set(tg.TREES_RIDGE)
    if getattr(H, "climate", None) is not None:                # CZ2: every zone's mixes
        known |= H.climate.tree_hashes()
    paint = getattr(H, "paint", None)
    if paint is not None:                                      # V1: painted layers' trees (their ground's tree objects)
        for k in range(len(paint.layers)):
            known |= set(paint.veg(k)["mix"])
    total, worst_y, worst_tilt, spots = 0, 0.0, 0.0, []
    for head, t in tiles:
        if (head["PatchPositionX"], head["PatchPositionZ"], head["PatchLod"], t["PatchLod"]) != (t["PatchX"], t["PatchZ"], lod - 1, lod - 1):
            errs.append("tree block header")
        if (head["Version"], head["MemoryType"]) != (4, 1):
            errs.append("tree block header version")
        size = 128 << (lod - 1 - 7)
        ox, oz = worldlayout.patch_origin(t["PatchX"], t["PatchZ"], size)
        layers = t["InstanceDataLayers"]
        if len(layers) != 1 or layers[0]["Name"] != tg.TREE_LAYER:
            errs.append("tree layer")
            continue
        L = layers[0]
        I = L["Instances"]
        total += len(I)
        if L["VegetationDebugData"]["Stats"]["NumInstances"] != len(I):
            errs.append("tree stats count")
        if len(I) > (tg.RIDGE_MAX_PER_TILE if lod == 12 else tg.TREE_MAX_PER_TILE):
            errs.append("too many trees in a tile")
        if not I:
            continue
        lx = np.array([i["X"] for i in I]) * size / 65536
        lz = np.array([i["Z"] for i in I]) * size / 65536
        y = np.array([i["Y"] for i in I]) / 4096
        g = H(lx + ox, lz + oz)
        worst_y = max(worst_y, _worst(spots, np.abs(y - (g - 0.2)), ox, oz, lx, lz))
        if (g < tg.SEA).any():
            errs.append("tree in water")
        box = (ox, oz, ox + size, oz + size)
        room = tg.tree_room(H, lx + ox, lz + oz, box)
        if not room.all():                                     # only the trees that fail at their baked point: could the exact point have passed?
            bad = ~room
            room[bad] = room_in_cell(H, (lx + ox)[bad], (lz + oz)[bad], box, size / 65536.0)
        if not room.all():
            errs.append("tree inside a cleared zone")
        mn, mx = L["BoundingMin"], L["BoundingMax"]
        if lx.min() < mn[0] or lz.min() < mn[2] or y.min() < mn[1] or lx.max() > mx[0] or lz.max() > mx[2] or y.max() > mx[1]:
            errs.append("tree bounds")
        if any(i["NameHash"] not in known for i in I):
            errs.append("unknown tree object")
        if any((i["Color_R"], i["Color_G"], i["Color_B"], i["ZoneIndex"], i["IsPlanted"], i["IsDestroyed"]) != (127, 127, 127, 0, 0, 0) for i in I):
            errs.append("tree flags/colour")
        for i in I[::17]:
            q = tg.unpack_rotation(i["Rotation"])
            up_y = 1 - 2 * (q[0] ** 2 + q[2] ** 2)
            worst_tilt = max(worst_tilt, math.degrees(math.acos(max(-1.0, min(1.0, up_y)))))
    # runtime allocation: template's fixed part + 24 B per instance (an undersized value corrupts the heap)
    tdmr, t_inst = template_dmr(lod)
    base = tdmr - 24 * t_inst
    dmr = values[names.index("StreamPatchFileHeader")]["DynamicMemoryRequirements"]
    if dmr < base + 24 * total:
        errs.append(f"DynamicMemoryRequirements {dmr} < {base} + 24 x {total}")
    if worst_y > 0.1:
        errs.append(f"tree height off ground {worst_y:.2f} m{_at(spots)}")
    if worst_tilt > 4:
        errs.append(f"tree tilt {worst_tilt:.1f} deg")
    return f", {total} baked trees (|Y - ground + 0.2| max {worst_y:.3f} m, tilt max {worst_tilt:.1f} deg)"


def check_audio(f, H, px, pz, errs):
    """World audio zones (T5, terrain_gen.build_audio): the last block of a LOD 9 file written with style "audio": header Version 3 /
    MemoryType 1; entries sorted by (128 m cell, zone), zone < 19, points a multiple of 4 in SoA blocks, inside their cell, bounds
    tight, land points on the ground (|y - H| <= 0.05 m) or sea points at sea level, DynamicMemoryRequirements covering the block.
    No block: an error only when the style asked for audio."""
    u = _read(f)
    names, values = u.names, u.values
    if "WorldAudioPatchData" not in names:
        if tg.AUDIO:
            errs.append("audio asked for, no WorldAudioPatchData block")
        return ""
    k = names.index("WorldAudioPatchData")
    head = values[k - 1]
    if k != len(names) - 1 or (head["Version"], head["MemoryType"], head["PatchLod"]) != (3, 1, 9):
        errs.append("audio block header / position")
    dyn = sum(v["MemorySize"] for v, n in zip(values, names) if n == "StreamPatchBlockHeader" and v["MemoryType"] == 1)
    if values[0]["DynamicMemoryRequirements"] < dyn + 64:
        errs.append("DynamicMemoryRequirements below the dynamic blocks (audio)")
    ox, oz = worldlayout.patch_origin(px, pz, 512)
    order, n, worst = [], 0, 0.0
    for e in values[k]["ZoneData"]:
        pts = np.array(e["Points"], np.float64)
        if len(pts) % 16 or not 0 <= e["ZoneIndex"] < len(tg.AUDIO_ZONES):
            errs.append("audio entry layout")
            continue
        p = pts.reshape(-1, 4, 4)
        x, y, z = p[:, 0].ravel(), p[:, 1].ravel(), p[:, 2].ravel()
        cx, cz = int((x.mean() - ox) // 128), int((z.mean() - oz) // 128)
        order.append((cz * 4 + cx, e["ZoneIndex"]))
        if (x.min() < ox + cx * 128 - 1e-3 or x.max() > ox + cx * 128 + 128 + 1e-3 or z.min() < oz + cz * 128 - 1e-3
                or z.max() > oz + cz * 128 + 128 + 1e-3):
            errs.append("audio points outside their cell")
        if not (np.allclose([x.min(), y.min(), z.min()], e["MinBounds"], atol=1e-2) and np.allclose([x.max(), y.max(), z.max()], e["MaxBounds"], atol=1e-2)):
            errs.append("audio bounds")
        want = np.full(len(x), tg.SEA) if e["ZoneIndex"] == 0 else H(x, z)
        worst = max(worst, float(np.abs(y - want).max()))
        n += len(x)
    if order != sorted(order) or len(set(order)) != len(order):
        errs.append("audio entry order")
    if worst > 0.05:
        errs.append(f"audio points off the ground by {worst:.2f} m")
    return f", audio {len(order)} entries / {n} points"


def check_plants(f, H, px, pz, errs):
    """Baked small plants (docs/terrain.md "Small plants: baked LOD 9 layers"): a LOD 9 file written with small_plants holds the
    template's 16 InstanceDataPatch blocks (LOD 7 tiles of 128 m, block header Version 4 / MemoryType 1) with the two layers
    1597888816 (channel 6) and 779591004 (channel 9): instances on the ground, in the tile and the layer bounds, objects of the
    channel's vegetation sets, upright-ish, no flags, Stats.NumInstances = count, <= PLANT_MAX_PER_TILE per layer and tile; and
    DynamicMemoryRequirements >= the dynamic blocks + 64 B (vanilla LOD 9: +64..168) and >= the template's. A file without the
    blocks is an error when the style asked for plants and fine otherwise."""
    u = _read(f)
    names, values = u.names, u.values
    tiles = [(values[k - 1], values[k]) for k, n in enumerate(names) if n == "InstanceDataPatch"]
    if not tiles:
        if tg.SMALL_PLANTS > 0:
            errs.append("small plants asked for, no instance blocks")         # only when --style carries small_plants
        return ", no baked small plants"
    want = {(4 * px + a, 4 * pz + b) for a in range(4) for b in range(4)}
    if len(tiles) != 16 or {(t["PatchX"], t["PatchZ"]) for _, t in tiles} != want:
        errs.append("plant tiles")
    import terrain_gen_vegetation as tv
    if not _PLANT_SETS:
        plants = tv.load()["plants"]
        _PLANT_SETS.update({ch: {int(h) for row in plants.values() for h in row.get(str(ch), {})} for _, ch in tg.SMALL_LAYERS})
    known = _PLANT_SETS
    total, worst_y, worst_tilt, dyn, spots = 0, 0.0, 0.0, 0, []
    for head, t in tiles:
        if (head["PatchPositionX"], head["PatchPositionZ"], head["PatchLod"], t["PatchLod"]) != (t["PatchX"], t["PatchZ"], 7, 7):
            errs.append("plant block header")
        if (head["Version"], head["MemoryType"]) != (4, 1):
            errs.append("plant block header version")
        dyn += head["MemorySize"]
        ox, oz = worldlayout.patch_origin(t["PatchX"], t["PatchZ"], 128)
        if sorted(L["Name"] for L in t["InstanceDataLayers"]) != sorted(n for n, _ in tg.SMALL_LAYERS):
            errs.append("plant layers")
            continue
        for L in t["InstanceDataLayers"]:
            I = L["Instances"]
            total += len(I)
            if L["VegetationDebugData"]["Stats"]["NumInstances"] != len(I):
                errs.append("plant stats count")
            if len(I) > tg.PLANT_MAX_PER_TILE:
                errs.append("too many plants in a tile")
            if not I:
                continue
            lx = np.array([i["X"] for i in I]) * 128 / 65536
            lz = np.array([i["Z"] for i in I]) * 128 / 65536
            y = np.array([i["Y"] for i in I]) / 4096
            g = H(lx + ox, lz + oz)
            worst_y = max(worst_y, _worst(spots, np.abs(y - g), ox, oz, lx, lz))
            if (g < tg.SEA).any():
                errs.append("plant in water")
            mn, mx = L["BoundingMin"], L["BoundingMax"]
            if lx.min() < mn[0] or lz.min() < mn[2] or y.min() < mn[1] or lx.max() > mx[0] or lz.max() > mx[2] or y.max() > mx[1]:
                errs.append("plant bounds")
            ch = dict(tg.SMALL_LAYERS)[L["Name"]]
            if any(i["NameHash"] not in known[ch] for i in I):
                errs.append("plant object not in the channel %d sets" % ch)
            if any((i["Color_R"], i["Color_G"], i["Color_B"], i["ZoneIndex"], i["IsPlanted"], i["IsDestroyed"]) != (127, 127, 127, 0, 0, 0) for i in I):
                errs.append("plant flags/colour")
            for i in I[::13]:
                q = tg.unpack_rotation(i["Rotation"])
                worst_tilt = max(worst_tilt, math.degrees(math.acos(max(-1.0, min(1.0, 1 - 2 * (q[0] ** 2 + q[2] ** 2))))))
    if total > tg.PLANT_MAX_PER_FILE:
        errs.append(f"{total} plants in the file (cap {tg.PLANT_MAX_PER_FILE}, the largest vanilla file)")
    dmr = values[names.index("StreamPatchFileHeader")]["DynamicMemoryRequirements"]
    tdmr = template_dmr(9)[0]
    if dmr < dyn + 64 or dmr < tdmr:
        errs.append(f"DynamicMemoryRequirements {dmr} < dynamic blocks {dyn} + 64 / template {tdmr}")
    if worst_y > 0.05:
        errs.append(f"plant height off ground {worst_y:.2f} m{_at(spots)}")
    if worst_tilt > tg.PLANT_TILT_MAX + 3:
        errs.append(f"plant tilt {worst_tilt:.1f} deg")
    return f", {total} baked small plants (|Y - ground| max {worst_y:.3f} m, tilt max {worst_tilt:.1f} deg, DMR {dmr} vs blocks {dyn})"


def check_lod10_duplex(duplex, w, h, errs):
    """LOD 10 material map (terrain_gen_materials B9): half the atlas size, every texel a known material with weight >= 1."""
    if len(duplex) != (w // 2) * (h // 2) * 4:
        errs.append("LOD 10 material map size")
        return ""
    mat = np.frombuffer(duplex, "<u4")
    mat = mat[mat != 0]                                         # atlas texels no quad covers stay 0
    a, wa = (mat >> 4) & 1023, (mat >> 14) & 7
    table = tg.material_table()
    bad = sorted({int(m) for m in np.unique(a) if int(m) not in table})
    if bad:
        errs.append("LOD 10 material map: unknown materials %s" % bad[:5])
    if (wa < 1).any():
        errs.append("LOD 10 material map: weight 0 in A")
    return ", LOD 10 material map %d materials" % len(np.unique(a))


# LOD 9 (tile edge, sphere radius code) pairs vanilla uses (docs/research/T6_terrain_mesh.md section 3, 100,319 land quads):
# code range per tile. A code below the range is an error (E1: a small code with a 17-texel tile was in the black-tile run); above
# it is counted only (a larger sphere culls later; terrain_mesh_adaptive refuses it, the frozen uniform island has a few).
VANILLA_SPHERE = {3: (0, 1), 5: (0, 3), 9: (0, 5), 17: (1, 8)}
TEXEL_MISS = 0.05      # m: T6b / T6c, a texel displaced along a sloped direction must land on its target (terrain_mesh_adaptive)
SOLID_APPROX = 4.0     # m: S3D, how far a sculpt texel may stay off the solid (jc3_core::solid::APPROX: the writer's own limit)
SOLID_FAR = 1.0        # m and share: S3D-R P6-1, the max alone is weak at 6 m, so at most this share of a patch's sculpt texels may be over SOLID_FAR
SOLID_VERTEX_WARN = 2.5  # m: S3D (R pass 7b), a sculpt control corner further from the solid is warned about (jc3_mesher::sculpt::OFF_FREE)
# (LOD 11 and 12 are solved in the world shrunk to 1 : 2 and 1 : 4, jc3_core::solid::scale, and held to the limits there: SOLID_FAR x 2 and x 4 in the world)
SOLID_FAR_SHARE = 0.04  # 4 % (the writer refuses the same: jc3_core::solid::FAR, FAR_SHARE): the blessed zoo-sculpt3d (jc3kern-10e2c5e5) has 0.25-2.49 % (worst 9_10_44), so a margin of 1.6x; the 6 m cap stays
_CODE_LO = np.zeros(18, np.int64)                              # VANILLA_SPHERE as tables indexed by the tile edge
_CODE_HI = np.zeros(18, np.int64)
for _t, (_lo, _hi) in VANILLA_SPHERE.items():
    _CODE_LO[_t], _CODE_HI[_t] = _lo, _hi
QUAD_INFO = np.dtype([("a", "<u4"), ("g", "<u4"), ("s0", "<u2"), ("t0", "<u2"), ("s1", "<u2"), ("t1", "<u2"), ("bi", "<u4"), ("m", "<f4")])   # 24 B
TEXEL_CHUNK = 1 << 18  # candidate texels per step of the texel walk (memory: ~15 arrays of this many values)


# ---------------------------------------------------------------------------------------------------- holes

def _weld(idx, pos):
    """The triangles over welded vertices: equal raw positions first, then the 3-decimal rounding (atlas-seam duplicates of one position are one
    vertex). Returns (tri (T, 3) rows of P, P (V, 3))."""
    idx = np.asarray(idx, np.int64)
    pos = np.asarray(pos, float)
    raw, inv = np.unique(pos, axis=0, return_inverse=True)
    rounded = [(round(a, 3), round(b, 3), round(c, 3)) for a, b, c in raw.tolist()]
    uniq = sorted(set(rounded))
    vid = {p: k for k, p in enumerate(uniq)}
    key = np.array([vid[p] for p in rounded], np.int64)[inv.ravel()]    # vertex entry -> row of P
    return key[idx].reshape(-1, 3), np.array(uniq)


def winding_errors(idx, pos):
    """Welded edges shared wrongly (S3D-R Z-3): (edges used by more than two triangles, edges whose two triangles run the same way = neighbours wound
    against each other). Edges used once (the rim, T-junction pieces) are the hole test's."""
    tri, P = _weld(idx, pos)
    u = np.concatenate([tri[:, 0], tri[:, 1], tri[:, 2]])
    v = np.concatenate([tri[:, 1], tri[:, 2], tri[:, 0]])
    keep = u != v
    u, v = u[keep], v[keep]
    V = max(len(P), 1)
    und, cnt = np.unique(np.minimum(u, v) * V + np.maximum(u, v), return_counts=True)
    _d, dcnt = np.unique(u * V + v, return_counts=True)
    return int((cnt > 2).sum()), int((dcnt > 1).sum())


def open_edges_arrays(idx, pos, size, rim_extra=None):
    """open_edges on arrays: idx = vertex entry per triangle corner (3 per triangle), pos = (n, 3) positions of the vertex entries.
    A spatial hash on a 2-D grid (x, z) finds the vertices that lie on a triangle edge, so the cost is O(edges), not O(edges x vertices)."""
    tri, P = _weld(idx, pos)
    V = len(P)
    u = np.concatenate([tri[:, 0], tri[:, 1], tri[:, 2]])
    v = np.concatenate([tri[:, 1], tri[:, 2], tri[:, 0]])
    keep = u != v                                                       # (old: L2 == 0)
    a, b = np.minimum(u, v)[keep], np.maximum(u, v)[keep]
    ukey, mult = np.unique(a * V + b, return_counts=True)               # each undirected edge once, with how many triangles use it
    ea, eb = ukey // V, ukey % V
    E = len(ea)
    A, AB = P[ea], P[eb] - P[ea]
    L2 = np.einsum("ij,ij->i", AB, AB)
    # grid of vertex cells
    cell = max(2.0, size / 128.0)
    while True:
        cx = np.floor(P[:, 0] / cell).astype(np.int64)
        cz = np.floor(P[:, 2] / cell).astype(np.int64)
        cx0, cz0 = cx.min(), cz.min()
        ncx, ncz = int(cx.max() - cx0 + 1), int(cz.max() - cz0 + 1)
        if ncx * ncz <= 4_000_000:
            break
        cell *= 2
    cid = (cx - cx0) * ncz + (cz - cz0)
    order = np.argsort(cid, kind="stable")
    first = np.searchsorted(cid[order], np.arange(ncx * ncz + 1))      # first[c]:first[c + 1] = the vertices of cell c
    # the cells each edge's padded box covers
    lo = np.minimum(P[ea], P[eb]) - 0.06
    hi = np.maximum(P[ea], P[eb]) + 0.06
    ix0 = np.clip(np.floor(lo[:, 0] / cell).astype(np.int64) - cx0, 0, ncx - 1)
    ix1 = np.clip(np.floor(hi[:, 0] / cell).astype(np.int64) - cx0, 0, ncx - 1)
    iz0 = np.clip(np.floor(lo[:, 2] / cell).astype(np.int64) - cz0, 0, ncz - 1)
    iz1 = np.clip(np.floor(hi[:, 2] / cell).astype(np.int64) - cz0, 0, ncz - 1)
    nz = iz1 - iz0 + 1
    ncells = (ix1 - ix0 + 1) * nz
    cum = np.cumsum(ncells)
    cut_e, cut_w, cut_p = [], [], []
    e0 = 0
    while e0 < E:                                                       # edges in chunks, so a pair list stays a few million long
        base = cum[e0 - 1] if e0 else 0
        e1 = max(int(np.searchsorted(cum, base + 2_000_000, side="right")), e0 + 1)
        n = ncells[e0:e1]
        rep = np.repeat(np.arange(e0, e1), n)
        loc = np.arange(int(n.sum())) - np.repeat(np.cumsum(n) - n, n)
        c = (ix0[rep] + loc // nz[rep]) * ncz + (iz0[rep] + loc % nz[rep])
        cnt = first[c + 1] - first[c]
        pe = np.repeat(rep, cnt)
        pv = order[np.arange(int(cnt.sum())) - np.repeat(np.cumsum(cnt) - cnt, cnt) + np.repeat(first[c], cnt)]
        Ap, ABp = A[pe], AB[pe]
        Pv = P[pv]
        w = np.einsum("ij,ij->i", Pv - Ap, ABp) / L2[pe]
        on = (w > 1e-4) & (w < 1 - 1e-4)
        pe, pv, w, Ap, ABp, Pv = pe[on], pv[on], w[on], Ap[on], ABp[on], Pv[on]
        on = np.linalg.norm(Ap + w[:, None] * ABp - Pv, axis=1) < 0.05
        cut_e.append(pe[on])
        cut_w.append(w[on])
        cut_p.append(pv[on])
        e0 = e1
    ce, cw, cp = np.concatenate(cut_e), np.concatenate(cut_w), np.concatenate(cut_p)
    # every edge as the chain  a, its cut vertices by position along it, b: consecutive pairs are its pieces
    eid = np.concatenate([np.arange(E), np.arange(E), ce])
    wpos = np.concatenate([np.full(E, -np.inf), np.full(E, np.inf), cw])
    pt = np.concatenate([ea, eb, cp])
    o = np.lexsort((wpos, eid))
    eid, pt = eid[o], pt[o]
    same = eid[1:] == eid[:-1]
    p, r, wgt = pt[:-1][same], pt[1:][same], mult[eid[:-1][same]]
    pk, pinv = np.unique(np.minimum(p, r) * V + np.maximum(p, r), return_inverse=True)
    total = np.bincount(pinv.ravel(), weights=wgt, minlength=len(pk))
    single = pk[total == 1]
    sa, sb = single // V, single % V
    if len(single) == 0:
        return []
    # off the patch rim (a hole in the surface; vanilla has none): rim = on a patch side, or one of rim_extra's points (a fold moved it)
    extra = np.asarray(rim_extra if rim_extra is not None else np.zeros((0, 3)), float).reshape(-1, 3)
    ends = np.unique(np.concatenate([sa, sb]))
    X = P[ends]
    is_rim = np.minimum(np.minimum(X[:, 0], X[:, 2]), np.minimum(size - X[:, 0], size - X[:, 2])) < 1e-3
    if len(extra):
        rest = np.flatnonzero(~is_rim)
        step = max(1, 2_000_000 // len(extra))
        for s in range(0, len(rest), step):
            sel = rest[s:s + step]
            is_rim[sel] = np.linalg.norm(extra[None, :, :] - X[sel][:, None, :], axis=2).min(axis=1) < 0.05
    rim = dict(zip(ends.tolist(), is_rim.tolist()))
    return [(int(x), int(y)) for x, y in zip(sa.tolist(), sb.tolist()) if not (rim[x] and rim[y])]


def open_edges(idx, verts, size, rim_extra=None):
    """Control-mesh edges used by one triangle only once T-junctions are matched against the collinear pieces of the other side,
    off the patch rim (a hole in the surface; vanilla has none, docs/research/T6_terrain_mesh.md D5). rim_extra: patch-local
    points that count as rim too (rim lattice points moved by a fold, terrain_carve.rim_keys). verts = terrain_mesh.load's list."""
    return open_edges_arrays(idx, np.array([v[0] for v in verts]), size, rim_extra)


# ---------------------------------------------------------------------------------------------------- texels

def walk_texels(lod, tri_ids, qrep, v3, pos, nrm, tc, disp, w, h, tmap, gt, q_tile, errs):
    """Every texel each visited triangle covers (barycentric over its texel box, the old loop's expressions, in its order: quad, triangle, row,
    column), as arrays. Returns (P (n, 3) the displaced point of the texel, vis (n,) the index into tri_ids of its triangle, qd (n,) its quad),
    and appends the texel rules to errs: inside the quad's tile, labelled with its triangle in the triangle map."""
    nv = len(tri_ids)
    x, y = tc[v3, 0], tc[v3, 1]
    x0, x1, x2 = x[:, 0], x[:, 1], x[:, 2]
    y0, y1, y2 = y[:, 0], y[:, 1], y[:, 2]
    den = (y1 - y2) * (x0 - x2) + (x2 - x1) * (y0 - y2)
    flat = den == 0
    if flat.any():
        errs.append("triangle without area in texel space")
        den = np.where(flat, 1, den)
    xmin, ymin = x.min(1), y.min(1)
    bw = x.max(1) - xmin + 1
    ncand = bw * (y.max(1) - ymin + 1)
    ncand[flat] = 0
    ca, cb, cc, cd = y1 - y2, x2 - x1, y2 - y0, x0 - x2
    cs = np.cumsum(ncand)
    drange = tm.disp_range(lod)
    out_P, out_v, out_q = [], [], []
    outside = wrong_map = out_atlas = False
    a = 0
    while a < nv:
        b = max(int(np.searchsorted(cs, (cs[a - 1] if a else 0) + TEXEL_CHUNK, side="right")), a + 1)
        n = ncand[a:b]
        tot = int(n.sum())
        if tot:
            rep = np.repeat(np.arange(a, b), n)
            loc = np.arange(tot) - np.repeat(np.cumsum(n) - n, n)
            ii = xmin[rep] + loc % bw[rep]
            jj = ymin[rep] + loc // bw[rep]
            D = den[rep]
            wa = (ca[rep] * (ii - x2[rep]) + cb[rep] * (jj - y2[rep])) / D
            wb = (cc[rep] * (ii - x2[rep]) + cd[rep] * (jj - y2[rep])) / D
            wc = 1 - wa - wb
            mn = np.minimum(np.minimum(wa, wb), wc)
            k = ~(mn < -1e-6)
            rep, ii, jj, wa, wb, wc, mn = rep[k], ii[k], jj[k], wa[k], wb[k], wc[k], mn[k]
            qd = qrep[rep]
            tile = q_tile[qd]                                               # (s0, t0, s1, t1) of the texel's quad
            if (~((tile[:, 0] <= ii) & (ii <= tile[:, 2]) & (tile[:, 1] <= jj) & (jj <= tile[:, 3]))).any():
                outside = True
            lin = jj * w + ii
            inside = (lin >= 0) & (lin < len(tmap)) & (lin < len(disp))
            if not inside.all():
                out_atlas = True
                rep, ii, jj, wa, wb, wc, mn, qd, lin = (z[inside] for z in (rep, ii, jj, wa, wb, wc, mn, qd, lin))
            if ((tmap[lin] != gt[tri_ids[rep]]) & (mn > 1e-6)).any():
                wrong_map = True
            dd = (disp[lin].astype(np.float64) * 2 / 65535 - 1) * drange
            va, vb, vc = v3[rep, 0], v3[rep, 1], v3[rep, 2]
            P = np.empty((len(rep), 3))
            for c in range(3):
                P[:, c] = wa * pos[va, c] + wb * pos[vb, c] + wc * pos[vc, c] + (wa * nrm[va, c] + wb * nrm[vb, c] + wc * nrm[vc, c]) * dd
            out_P.append(P)
            out_v.append(rep)
            out_q.append(qd)
        a = b
    if outside:
        errs.append("texel outside tile")
    if wrong_map:
        errs.append("triangle map")
    if out_atlas:
        errs.append("texel outside the atlas")
    if not out_P:
        return np.zeros((0, 3)), np.zeros(0, np.int64), np.zeros(0, np.int64)
    return np.concatenate(out_P), np.concatenate(out_v), np.concatenate(out_q)


def vertex_points(pos, nrm, tc, disp, w, lod, errs):
    """The displaced point of every vertex entry's own texel: exactly the texel walk's point for a triangle corner (weights 1, 0, 0). The light
    check tests spheres, boxes and collision leaves on these corner points alone."""
    lin = tc[:, 1] * w + tc[:, 0]
    ok = (lin >= 0) & (lin < len(disp))
    if not ok.all():
        errs.append("texel outside the atlas")
    dd = np.zeros(len(pos))
    dd[ok] = (disp[lin[ok]].astype(np.float64) * 2 / 65535 - 1) * tm.disp_range(lod)
    return pos + nrm * dd[:, None]


# ---------------------------------------------------------------------------------------------------- one patch

RUNG_STEEP = 20.0      # deg: a LOD 9 control mesh steeper than this with vertical directions only may be the "vertical" fallback rung
RIM_BAND = 16.5        # m: the "rim" rung keeps slope directions on the outer lattice ring and on T vertices between it and the next ring (<= 16 m in)
SCULPT_HALF = 1.95     # m: S3D, a sculpt vertex lies this far at most from its cell's 4 m lattice point, across (jc3_mesher::sculpt HALF)
SCULPT_REACH = 6.0     # m: S3D, how far (x / z) the nearest change may lie from a sculpt quad's corner (jc3_mesher::sculpt: CELL / 2 + MARGIN from its cell's centre, the corner HALF off it)
CORNER_OFF = 0.25      # m: a triangle corner's texel this far from the heightfield is not on the ground the patch was made from (all of Europe and the corpus: <= 0.06 m)


def near_change(solid, xz, reach=SCULPT_REACH):
    """S3D: which of the world points (n, 2) have a change of the sculpt within `reach` m (a multiple of SCULPT_REACH) along x and z."""
    off = np.arange(-reach, reach + 1, 2.0)                    # (steps of 2 m: under a brick's 4 m, so no changed column between them is missed)
    X, Z = np.broadcast_arrays(xz[:, 0][:, None, None] + off[None, :, None], xz[:, 1][:, None, None] + off[None, None, :])
    return solid.covers(X, Z).reshape(len(xz), len(off) ** 2).any(1)


def shared_chords(Q, qk, pos, at, v3, start, cnt, seg, sculpt):
    """S3D: how far (m) the points Q (n, 3) of the quads qk lie off the straight edge their quad shares with a sculpt quad of more texels (inf: it shares none).
    The writer draws the edge between two sculpt quads of different tiles as the coarser one's even texels (`jc3_surface::conform_sculpt_edges`): of three texels
    those are the ends. A sculpt quad on four of the mesher's lattice points looks like ground (sculpt_quads), so the middle texel of such an edge is meant to lie
    on the straight line, not on the ground under it. at: the corner entries' surface points."""
    sides = ((0, 0, 0, 1), (0, 1, 0, 2), (0, 2, 1, 2), (1, 2, 1, 0))     # 00-01, 01-11, 11-10, 10-00 of the triangles (00, 01, 11), (00, 11, 10)
    edges = lambda k: [(v3[start[k] + a, b], v3[start[k] + c, d]) for a, b, c, d in sides]
    key = lambda e: frozenset(tuple(np.round(pos[v], 3)) for v in e)
    fine = {}
    for k in np.flatnonzero(sculpt & (cnt == 2) & (seg > 2)):
        for e in edges(k):
            fine[key(e)] = True
    out = np.full(len(Q), np.inf)
    for n, k in enumerate(qk):
        if cnt[k] != 2 or seg[k] != 2 or sculpt[k]:
            continue
        for e in edges(k):
            if key(e) in fine:
                a, d = at[e[0]], at[e[1]] - at[e[0]]
                out[n] = min(out[n], float(np.linalg.norm(Q[n] - a - d * np.clip((Q[n] - a) @ d / max(d @ d, 1e-12), 0.0, 1.0))))
    return out


def sculpt_rim(solid, pos, ox, oz, size):
    """S3D: the sculpt's rim points that are not on the patch border (`SculptStats::rim_extra`): where the rock meets a border too flat, the mesher puts the border
    cell's vertex on the rock beside the plane, the same one in both patches. No other vertex is as near to a border: the next cell's stay in their cell
    (2.05 m), and a height field's stand on the 2 m lattice."""
    p = np.unique(pos, axis=0)
    d = np.minimum(np.minimum(p[:, 0], p[:, 2]), np.minimum(size - p[:, 0], size - p[:, 2]))
    p = p[(d > 0) & (d < SCULPT_HALF + 0.02)]                  # (positions are stored in steps of 1/64 m)
    return p[near_change(solid, p[:, [0, 2]] + [ox, oz])] if len(p) else p


def sculpt_quads(pos, v3, start, cnt, seg, ox, oz, solid):
    """S3D: which quads are the sculpt's, as the writer has it (`ControlMesh::solid`): a two-triangle quad with a change within SCULPT_REACH of a corner whose
    footprint is no rectangle along x / z (every height-field quad's is one, a fan's too) or stands off the mesher's 2 m lattice (a height field's never
    does; the sculpt's border slivers slide both corners of a side alike), or has more texels (`seg` steps along the tile) than the writer
    gives a height field's: it lays those by the footprint, never closer than MIN_TEXEL_SPACING, and a sculpt's by the edges in 3-D (a wall on
    four of the mesher's lattice points). The column under a corner alone does not say it: the mesher's region reaches MARGIN past the change, and a wall there
    (2026-12-28: an extruded arm on a steep hill, 22 m high, 0.4 m deep) was measured as ground: "texel spacing 1.00 m", "off by 0.185 m"."""
    out = np.zeros(len(cnt), bool)
    two = np.flatnonzero(cnt == 2)
    if solid is None or not len(two):
        return out
    ft = start[two]                                            # triangles (00, 01, 11), (00, 11, 10)
    c = np.stack([pos[v3[ft, 0]], pos[v3[ft, 1]], pos[v3[ft, 2]], pos[v3[ft + 1, 2]]], 1)
    same = lambda a, b, k: np.abs(c[:, a, k] - c[:, b, k]) < 1e-3
    rect = (same(0, 1, 0) & same(3, 2, 0) & same(0, 3, 2) & same(1, 2, 2)) | (same(0, 1, 2) & same(3, 2, 2) & same(0, 3, 0) & same(1, 2, 0))
    side = np.ptp(c[:, :, [0, 2]], axis=1).max(1)
    off = (np.abs(c[:, :, [0, 2]] / 2.0 - np.round(c[:, :, [0, 2]] / 2.0)) > 1e-3).any((1, 2))
    k = np.flatnonzero(~rect | off | (side < (tg.MIN_TEXEL_SPACING - 0.005) * np.maximum(1, seg[two])))
    if len(k):
        at, inv = np.unique(c[k][:, :, [0, 2]].reshape(-1, 2), axis=0, return_inverse=True)
        out[two[k]] = near_change(solid, at + [ox, oz])[inv.ravel()].reshape(len(k), 4).any(1)
    return out


def check_far_sculpt(P, qd, tw, lod, solid, errs):
    """S3D, LOD 10-12: at most SOLID_FAR_SHARE of the texels `P` (world) in columns a sculpt changes lie further from the solid than SOLID_FAR in the world
    its texels are solved in (`jc3_core::solid::scale`), the writer's own rule. A patch of 17-texel tiles alone is the grid (the far mesh was refused, the generator's log says why): it draws
    the sculpt's column top as a curtain, a warning with the share."""
    k = np.flatnonzero(solid.covers(P[:, 0], P[:, 2]))
    if not len(k):
        return ""
    limit = SOLID_FAR * 2 ** (lod - 10)
    d = solid.dist(P[k])
    far = float((d > limit).mean())
    said = f"{far * 100:.3f} % of the sculpt texels more than {limit:g} m off the solid"
    if far > SOLID_FAR_SHARE and (tw[qd[k]] != 17).any():
        errs.append(f"{said} (> {SOLID_FAR_SHARE * 100:g} %)")
    return f", {'WARNING ' if far > SOLID_FAR_SHARE else ''}{said} (<= {d.max():.2f} m)"


def light_dmr(u, lod, errs):
    """The DynamicMemoryRequirements rules of check_trees / check_plants / check_audio, which need no heightfield: the light check runs them."""
    names, values = u.names, u.values
    dmr = values[names.index("StreamPatchFileHeader")]["DynamicMemoryRequirements"]
    tiles = [(values[k - 1], values[k]) for k, n in enumerate(names) if n == "InstanceDataPatch"]
    if tiles and lod in (10, 12):
        total = sum(len(L["Instances"]) for _, t in tiles for L in t["InstanceDataLayers"])
        tdmr, t_inst = template_dmr(lod)
        if dmr < tdmr - 24 * t_inst + 24 * total:
            errs.append(f"DynamicMemoryRequirements {dmr} < {tdmr - 24 * t_inst} + 24 x {total}")
    elif tiles and lod == 9:
        dyn = sum(head["MemorySize"] for head, _ in tiles)
        tdmr = template_dmr(9)[0]
        if dmr < dyn + 64 or dmr < tdmr:
            errs.append(f"DynamicMemoryRequirements {dmr} < dynamic blocks {dyn} + 64 / template {tdmr}")
    if lod == 9 and "WorldAudioPatchData" in names and dmr < sum(v["MemorySize"] for v, n in zip(values, names) if n == "StreamPatchBlockHeader" and v["MemoryType"] == 1) + 64:
        errs.append("DynamicMemoryRequirements below the dynamic blocks (audio)")


def sample_reasons(lod, nq, w, h, nb, tile_w, big_sphere, nrm, pos, idx, size, gtri_max, min_spacing):
    """Why a patch gets the full check under --sample, as [(kind, text)] (kind "rung" or "warning"); empty = nothing looks unusual.
    The generator's ladder (terrain_gen.write_patch_ladder) leaves no mark in the file, so rungs are read from what they leave behind:
    spheres above vanilla's codes (rim-spheres, vertical-spheres), slope directions within 16 m of the patch rim only (rim), vertical directions on
    ground a slope layer would have tilted them on (vertical; also true for any layer that asked for vertical directions), a 24 x 24
    lattice of 9-texel tiles (uniform-grid). Warnings are the limits the checker enforces, closer than 10 %."""
    out = []
    if lod == 9:
        if big_sphere:
            out.append(("rung", f"{big_sphere} spheres above vanilla's code"))
        nonvert = (nrm[:, 0] != 0) | (nrm[:, 2] != 0)
        if nonvert.any():
            on_rim = np.minimum(np.minimum(pos[:, 0], pos[:, 2]), np.minimum(size - pos[:, 0], size - pos[:, 2])) < RIM_BAND
            if not (nonvert & ~on_rim).any():
                out.append(("rung", "slope directions near the rim only"))
        else:
            t = np.asarray(idx).reshape(-1, 3)
            n = np.cross(pos[t[:, 1]] - pos[t[:, 0]], pos[t[:, 2]] - pos[t[:, 0]])
            nl = np.linalg.norm(n, axis=1)
            if ((nl > 0) & (np.abs(n[:, 1]) < nl * math.cos(math.radians(RUNG_STEEP)))).any():
                out.append(("rung", f"vertical directions on ground steeper than {RUNG_STEEP:g} deg"))
        if nq == 576 and (tile_w == 17).all():
            out.append(("rung", "uniform 24 x 24 lattice"))
        if nq > 0.9 * 8192:
            out.append(("warning", f"{nq} quads of 8192"))
        if h > 0.9 * tg.LIMIT_ATLAS_H or w * h > 0.9 * tg.LIMIT_TEXELS:
            out.append(("warning", f"atlas {w}x{h}"))
        if nb > 0.9 * tg.LIMIT_BUCKETS:
            out.append(("warning", f"{nb} buckets"))
        if gtri_max > 0.9 * 256:
            out.append(("warning", f"a quad group of {gtri_max} triangles"))
        if min_spacing < tg.MIN_TEXEL_SPACING + 0.05:
            out.append(("warning", f"texel spacing {min_spacing:.2f} m"))
    return out


def sample_draw(f, seed):
    """A number in [0, 1) from the file's bytes and the seed: the same bytes always draw the same, a changed patch draws again."""
    with open(f, "rb") as fh:
        d = hashlib.sha1(fh.read() + b"|" + str(seed).encode()).digest()
    return int.from_bytes(d[:8], "little") / 2.0 ** 64


def _check_patch(f, H, sample=None):
    """check_patch, plus how it was checked: (ok, tag). sample = None (every check) or (percent, seed): see the module doc."""
    _, lod, px, pz = os.path.splitext(os.path.basename(f))[0].split("_")
    lod, px, pz = int(lod), int(px), int(pz)
    size = 512 * 2 ** (lod - 9)
    ox, oz = worldlayout.patch_origin(px, pz, size)
    errs = []
    u = _read(f)
    tp = u.first("TerrainPatch")
    mesh0 = tp["TerrainMesh"][0]
    w, h = tp["TerrainDisplacementTexture"]["Width"], tp["TerrainDisplacementTexture"]["Height"]
    idx, pos, nrm, tc = tm.mesh_arrays(u.bufs["mesh0_Indices"], u.bufs["mesh0_Vertices"], u.bufs["mesh0_Vertices2"], mesh0["IndexTypeSize"], lod, w, h)
    q = u.bufs["mesh0_QuadInfos"]
    disp = np.frombuffer(u.bufs["TerrainDisplacementTexture"], "<u2", len(u.bufs["TerrainDisplacementTexture"]) // 2)
    tmap = np.frombuffer(u.bufs["TerrainTriangleMapTexture"], np.uint8)
    phys = u.bufs.get("physics")
    duplex = u.bufs["TerrainMaterialDuplexTexture"] if lod in (9, 10) else b""
    normal_tex = u.bufs["TerrainNormalTexture"] if lod == 9 else b""
    nq, ntri = len(q) // 24, len(idx) // 3
    ti = np.frombuffer(u.bufs["mesh0_TriangleIndices"], "<u4", len(u.bufs["mesh0_TriangleIndices"]) // 4)
    gt = np.frombuffer(u.bufs["mesh0_GroupTriIndices"], np.uint8)
    name = os.path.basename(f)
    if len(ti) != ntri or len(gt) < ntri:
        errs.append(f"triangle buffers: {len(ti)} triangle indices / {len(gt)} group indices for {ntri} triangles")
        print(f"{name}: {nq} quads {ntri} tris  ERRORS {sorted(set(errs))}")
        return False, ""
    cull = tp["CullingInfo"]
    buckets = cull["CullBuckets"]
    qbuf = np.asarray(list(cull["QuadBuffer"]), np.int64)
    bucket_of = np.zeros(nq, np.int64)                         # quad -> its cull bucket (Start/Count into QuadBuffer); 0 = none
    covered = np.zeros(nq, bool)
    for bi_, bk in enumerate(buckets):
        sel = qbuf[bk["Start"]:bk["Start"] + bk["Count"]]
        sel = sel[(sel >= 0) & (sel < nq)]
        bucket_of[sel] = bi_
        covered[sel] = True
    if not covered.all() or len(qbuf) != nq or not np.array_equal(np.sort(qbuf), np.arange(nq)):
        errs.append("cull buckets do not cover every quad once")
    fold = getattr(H, "fold", None)                            # T6c: --cliffs
    solid = getattr(H, "solid", None)                          # S3D: --sculpt3d (covers / dist like a fold's; its rim stays on the 512 m lines)
    sloped = lod == 9 and bool(((nrm[:, 0] != 0) | (nrm[:, 2] != 0)).any())      # T6b / T6c: texels on target
    unit = 4 * 2 ** (lod - 9)
    qa = np.frombuffer(q, QUAD_INFO, nq)
    a, g, bsp, m = qa["a"].astype(np.int64), qa["g"].astype(np.int64), qa["bi"].astype(np.int64), qa["m"].astype(np.float64)
    s0, t0, s1, t1 = (qa[k].astype(np.int64) for k in ("s0", "t0", "s1", "t1"))
    start, cnt = a & 0x7FFFFF, a >> 24
    if nq and (m > np.concatenate([[1e30], m[:-1]])).any():
        errs.append("metric order")
    tw = s1 - s0 + 1
    big_sphere = 0                                             # LOD 9 quads whose sphere code is above vanilla's largest for the tile
    if lod == 9:                                               # tile 3 / 5 / 9 / 17 (GPU m_LogSize) with a vanilla sphere code
        th = t1 - t0 + 1
        code = bsp >> 28
        bad = (tw != th) | ~np.isin(tw, list(VANILLA_SPHERE))
        for pair in sorted(set(zip(tw[bad].tolist(), th[bad].tolist()))):
            errs.append(f"tile {pair[0]} x {pair[1]} (LOD 9: 3, 5, 9 or 17 square)")
        tile = np.clip(tw, 0, 17)
        below = ~bad & (code < _CODE_LO[tile])
        for pair in sorted(set(zip(tw[below].tolist(), code[below].tolist()))):
            errs.append(f"(tile {pair[0]}, sphere code {pair[1]}): code below vanilla's smallest for the tile")
        big_sphere = int((~bad & ~below & (code > _CODE_HI[tile])).sum())     # larger than vanilla's: only culls later (the uniform grid's steep
        #                                                          seabed has (17, 9) and renders fine); the adaptive writer refuses it
    if int(cnt.min(initial=1)) == 0:
        errs.append("quad without triangles")
    qrep = np.repeat(np.arange(nq), cnt)                       # the triangles each quad owns, in quad order
    tri_ids = start[qrep] + (np.arange(len(qrep)) - np.repeat(np.cumsum(cnt) - cnt, cnt))
    if len(tri_ids) and (tri_ids.max() >= ntri or tri_ids.min() < 0):
        errs.append("quad triangle range")
        print(f"{name}: {nq} quads {ntri} tris  ERRORS {sorted(set(errs))}")
        return False, ""
    ix = g[qrep] + gt[tri_ids]
    if ((ix >= len(ti)) | (ti[np.minimum(ix, len(ti) - 1)] != tri_ids)).any():
        errs.append("group invariant")
    v3 = idx[:ntri * 3].reshape(-1, 3)[tri_ids]                # the three vertex entries of each visited triangle
    qstart = np.cumsum(cnt) - cnt                              # each quad's first triangle among the visited ones
    sculpt = sculpt_quads(pos, v3, qstart, cnt, s1 - s0, ox, oz, solid) if lod == 9 else np.zeros(nq, bool)
    min_spacing = 1e9                                          # displacement texel spacing (tg.MIN_TEXEL_SPACING, LOD 9)
    if lod == 9 and len(tri_ids):
        qs = qstart
        has = cnt > 0
        cxs, czs = pos[v3, 0], pos[v3, 2]
        rx = np.maximum.reduceat(cxs.max(1), qs[has]) - np.minimum.reduceat(cxs.min(1), qs[has])
        rz = np.maximum.reduceat(czs.max(1), qs[has]) - np.minimum.reduceat(czs.min(1), qs[has])
        ext = np.maximum(rx, rz)
        if solid is not None:                                  # S3D: a sculpt quad may stand upright (a bore's wall): its spacing is along its 3-D edges at corner 00, as the writer has it
            two = has & (cnt == 2)                             # (sculpt quads are never fans: triangles (00, 01, 11), (00, 11, 10))
            ft = qs[two]
            P0, P01, P10 = pos[v3[ft, 0]], pos[v3[ft, 1]], pos[v3[ft + 1, 2]]
            e3 = np.maximum(np.linalg.norm(P01 - P0, axis=1), np.linalg.norm(P10 - P0, axis=1))
            cov = solid.covers(P0[:, 0] + ox, P0[:, 2] + oz) | sculpt[two]
            sel = np.flatnonzero(two[has])                     # positions of the two-triangle quads within ext
            ext[sel[cov]] = np.maximum(ext[sel[cov]], e3[cov])
        min_spacing = min(min_spacing, float((ext / np.maximum(1, (s1 - s0)[has])).min()))
    gtri_max = 0
    if lod == 9:
        _, ginv = np.unique(g, return_inverse=True)            # quad groups, in the order of their start
        gtri = np.bincount(ginv.ravel(), weights=cnt)
        gtri_max = int(gtri.max()) if len(gtri) else 0
    nb = len(buckets)
    reasons = sample_reasons(lod, nq, w, h, nb, tw, big_sphere, nrm, pos, idx, size, gtri_max, min_spacing) if sample is not None else []
    if sample is not None and u.mismatch:
        reasons.append(("warning", "buffer sizes differ from their Uncompressed fields"))
    rnd = sample is not None and sample_draw(f, sample[1]) < sample[0] / 100.0
    full = sample is None or bool(reasons) or rnd
    tag = "" if sample is None else ("[full: " + ", ".join([t for _, t in reasons] + (["random"] if rnd else [])) + "] ") if full else "[light] "

    # the points the spheres, boxes and collision leaves are tested on: every texel of every triangle (the full check), or just the triangles'
    # corner texels (the light check: the texel walk is the expensive part)
    worst_sphere = worst_cull = 0.0
    se = None
    tri_lo = tri_hi = None
    if full:
        P, vis, qd = walk_texels(lod, tri_ids, qrep, v3, pos, nrm, tc, disp, w, h, tmap, gt, np.stack([s0, t0, s1, t1], axis=1), errs)
    else:
        P, vis, qd = vertex_points(pos, nrm, tc, disp, w, lod, errs)[v3.ravel()], np.repeat(np.arange(len(tri_ids)), 3), np.repeat(qrep, 3)
        cu, cv, box = tc[v3, 0], tc[v3, 1], np.stack([s0, t0, s1, t1], axis=1)[qrep]       # a corner outside its quad's tile is a texel outside it
        if ((cu < box[:, :1]) | (cu > box[:, 2:3]) | (cv < box[:, 1:2]) | (cv > box[:, 3:4])).any():
            errs.append("texel outside tile")
        light_dmr(u, lod, errs)
    # the surface against the heightfield at the triangles' corner texels, in both tiers: a patch from the wrong ground (a stale hit, a kernel reading the wrong rows) passes the rest of
    # the light tier, and on a LOD 9 vertical or LOD 11 patch the full tier too. Not on a fold (there the target is the fold, not H) or a clamped texel (the generator's own warning).
    vi = np.unique(v3)
    corner = vertex_points(pos, nrm, tc, disp, w, lod, errs)[vi]
    raw = disp[np.clip(tc[vi, 1] * w + tc[vi, 0], 0, len(disp) - 1)]
    keep = (raw > 0) & (raw < 65535)
    if fold is not None:
        keep &= ~fold.covers(corner[:, 0] + ox, corner[:, 2] + oz)
    far = 2 ** (lod - 9)                                       # (LOD 10-12: the sculpt is meshed in the world shrunk to 1 : this at most, crates/mesher far.rs: its reaches grow by it)
    if solid is not None and keep.any():
        keep &= ~solid.covers(corner[:, 0] + ox, corner[:, 2] + oz)
        off_h = np.flatnonzero(keep) if lod > 9 else []        # a far wall's corner may stand beside the changed columns: the sculpt's, held to the solid below
        if len(off_h):
            off_h = off_h[np.abs(corner[off_h, 1] - H(corner[off_h, 0] + ox, corner[off_h, 2] + oz)) > CORNER_OFF]
            keep[off_h] = ~near_change(solid, corner[off_h][:, [0, 2]] + [ox, oz], SCULPT_REACH * far)
    corner_off = float(np.abs(corner[keep, 1] - H(corner[keep, 0] + ox, corner[keep, 2] + oz)).max()) if keep.any() else 0.0
    # S3D (R pass 7b): sculpt control corners far from the solid: a warning with where, never an error here (the oracle may make it one)
    sculpt_vwarn = ""
    if solid is not None:
        cw = corner + [ox, 0, oz]
        sc = solid.covers(cw[:, 0], cw[:, 2])
        if lod > 9:
            sc[off_h] |= ~keep[off_h]
        if sc.any():
            dv = solid.dist(cw[sc])
            far_v = dv > SOLID_VERTEX_WARN * far
            if far_v.any():
                k = int(np.argmax(dv))
                q = cw[sc][k]
                sculpt_vwarn = f", WARNING {int(far_v.sum())} sculpt corners over {SOLID_VERTEX_WARN * far:g} m off the solid (worst {dv[k]:.2f} m at ({q[0]:.1f}, {q[1]:.1f}, {q[2]:.1f}))"
    if corner_off > CORNER_OFF:
        errs.append(f"corners off the heightfield by {corner_off:.2f} m (> {CORNER_OFF} m)")
    if len(P):
        starts = np.flatnonzero(np.concatenate([[True], qd[1:] != qd[:-1]]))
        uq = qd[starts]
        if len(uq) != int((cnt > 0).sum()):
            errs.append("quad that covers no texel")
        code = bsp >> 28
        ctr = np.stack([(bsp & 255) - 64, (bsp >> 8) & 0xFFF, ((bsp >> 20) & 255) - 64], axis=1) * unit
        r = (code + 1) * unit * math.sqrt(3)
        d = np.linalg.norm(P - ctr[qd], axis=1)
        worst_sphere = max(0.0, float((np.maximum.reduceat(d, starts) - r[uq]).max()))
        lo_b = np.array([b["AABBMin"] for b in buckets], float)[bucket_of[uq]]
        hi_b = np.array([b["AABBMax"] for b in buckets], float)[bucket_of[uq]]
        pmin, pmax = np.minimum.reduceat(P, starts, axis=0), np.maximum.reduceat(P, starts, axis=0)
        worst_cull = max(0.0, float(np.max(lo_b - pmin, axis=1).max()), float(np.max(pmax - hi_b, axis=1).max()))
        if full:
            sel = qd % 7 == 0                                  # the decoded surface against the heightfield, on every 7th quad
            se = np.abs(P[sel, 1] - H(P[sel, 0] + ox, P[sel, 2] + oz))
        if lod == 9:                                           # triangle -> the box of its points (collision leaf rule)
            ts = np.flatnonzero(np.concatenate([[True], vis[1:] != vis[:-1]]))
            tri_lo = np.full((ntri, 3), np.nan)
            tri_hi = np.full((ntri, 3), np.nan)
            tri_lo[tri_ids[vis[ts]]] = np.minimum.reduceat(P, ts, axis=0)
            tri_hi[tri_ids[vis[ts]]] = np.maximum.reduceat(P, ts, axis=0)
    else:
        errs.append("no texels")
    if worst_sphere > 0.01:
        errs.append(f"sphere miss {worst_sphere:.2f} m")
    if worst_cull > 0.01:
        errs.append(f"cull AABB miss {worst_cull:.2f} m")
    note = ""
    if lod == 9:
        if phys is None:
            errs.append("no collision (fast travel hangs)")
        else:
            pf = tph.Packfile(phys)
            leaves = [(box, key) for _, box, leaf, key in tph.walk(pf) if leaf]
            lk = np.array([k for _, k in leaves], np.int64)
            if not np.array_equal(np.sort(lk), np.arange(ntri)):
                errs.append("collision leaf keys")
            elif tri_lo is not None:                           # every surface point inside its triangle's leaf box
                lo = np.array([b[0] for b, _ in leaves], float)
                hi = np.array([b[1] for b, _ in leaves], float)
                have = ~np.isnan(tri_lo[lk, 0])
                out_leaf = 0.0
                if have.any():
                    out_leaf = max(0.0, float(np.max(lo[have] - tri_lo[lk[have]], axis=1).max()), float(np.max(tri_hi[lk[have]] - hi[have], axis=1).max()))
                if out_leaf > 0.02:
                    errs.append(f"surface {out_leaf:.2f} m outside its collision leaf")
            s = pf.base + pf.obj("hknpStaticCompoundShape")[0]
            nprim = struct.unpack_from("<I", phys, s + 0x68)[0]
            if phys[s + 0x12] != nprim.bit_length():
                errs.append("numShapeKeyBits")
            note = f", collision {len(leaves)} leaves"
        # near-range terrain keeps 4 candidate keys per duplex cell; more show as 2 m squares (terrain_gen.limit_cell_keys)
        mat = np.frombuffer(duplex, "<u4").reshape(h // 2, w // 2)
        nrm_tex = np.frombuffer(normal_tex, np.uint8).reshape(h, w, 4)
        over = int((tg.count_cell_keys(mat, nrm_tex) > 4).sum())
        if over:
            errs.append(f"{over} duplex cells with > 4 candidate keys")
        note += f", cells > 4 keys {over}"
        # per-patch counts within vanilla's (terrain_gen.LIMIT_*; the first fine-grid build exceeded them and broke in-game)
        if h > tg.LIMIT_ATLAS_H or w * h > tg.LIMIT_TEXELS or nb > tg.LIMIT_BUCKETS:
            errs.append(f"over vanilla limits: atlas {w}x{h}, {nb} buckets")
        note += f", atlas {w}x{h}, {nb} buckets, texel spacing >= {min_spacing:.2f} m"
        # mesh topology (T6a): <= 8,192 quads (GPU upload slot), groups <= 256 triangles (u8 GroupTriIndices) that share no texel
        # with another group, and no hole in the control mesh
        if nq > 8192:
            errs.append(f"{nq} quads > 8192 (GPU upload slot)")
        ngroups = int(ginv.max()) + 1 if nq else 0
        if (gtri > 256).any():
            errs.append("quad group over 256 triangles")
        clash = _group_clash(ginv.ravel(), s0, t0, s1, t1, w, h)
        if clash:
            errs.append(f"{clash} atlas texels shared by two quad groups")
        rim_extra = None
        if fold is not None:
            import terrain_carve
            rim_extra = terrain_carve.rim_keys(fold, ox, oz, size)
        if solid is not None:
            off_rim = sculpt_rim(solid, pos[np.unique(v3)], ox, oz, size)
            rim_extra = off_rim if rim_extra is None else np.concatenate([np.asarray(rim_extra, float).reshape(-1, 3), off_rim])
        holes = open_edges_arrays(idx[:ntri * 3], pos, size, rim_extra)
        if holes:
            errs.append(f"{len(holes)} open control-mesh edges (holes)")
        nonman, miswound = winding_errors(idx[:ntri * 3], pos)
        if nonman or miswound:
            msg = f"control mesh: {nonman} edges of more than two triangles, {miswound} edges whose two triangles are wound the same way"
            if os.environ.get("JC3_CHECK_STRICT_WINDING") == "1":   # --strict-winding (oracle.py checker): an error
                errs.append(msg)
            else:                                                   # the build's check: a warning until sculpt_mesh is manifold everywhere
                note += f", WARNING {msg}"                          # (S3D-K k-paused-resume.md; orchestrator 2026-11-16), so real edits install
        note += f", {ngroups} groups, holes {len(holes)}" + (f", {big_sphere} spheres above vanilla's code" if big_sphere else "")
        if min_spacing < tg.MIN_TEXEL_SPACING - 0.005:
            errs.append(f"texel spacing {min_spacing:.2f} m < {tg.MIN_TEXEL_SPACING} m (renders black at 64-128 m)")
    if lod == 10 and duplex:
        note += check_lod10_duplex(duplex, w, h, errs)
    grown = []                                                 # what only the baked trees and small plants get wrong
    if full:
        if lod == 12:
            note += check_forest(u, H, ox, oz, size, errs)
        if lod in (10, 12):
            note += check_trees(u, H, lod, px, pz, grown)
        if lod == 9:
            note += check_plants(u, H, px, pz, grown)
            note += check_audio(u, H, px, pz, errs)
        if sloped and len(P):                                  # T6b / T6c: every texel on its target surface
            Pw = P + [ox, 0, oz]
            inf = fold.covers(Pw[:, 0], Pw[:, 2]) if fold is not None else np.zeros(len(Pw), bool)
            sol = (solid.covers(Pw[:, 0], Pw[:, 2]) | sculpt[qd]) & ~inf if solid is not None else np.zeros(len(Pw), bool)
            miss = np.zeros(len(Pw))
            if inf.any():
                miss[inf] = fold.dist(Pw[inf])
            approx = 0.0
            if sol.any():                                      # S3D: a sculpt texel its direction cannot reach the solid with stays on its quad, up to SOLID_APPROX
                ds = solid.dist(Pw[sol])
                approx = float(ds.max())
                miss[sol] = np.where(ds <= SOLID_APPROX, 0.0, ds)
                far = float((ds > SOLID_FAR).mean())
                note += f", sculpt texels off the solid <= {approx:.2f} m ({far * 100:.3f} % over {SOLID_FAR:g} m)"
                if far > SOLID_FAR_SHARE:
                    errs.append(f"{far * 100:.3f} % of the sculpt texels more than {SOLID_FAR:g} m off the solid (> {SOLID_FAR_SHARE * 100:g} %)")
            inf = inf | sol
            X, Z, e = Pw[~inf, 0], Pw[~inf, 2], 0.25
            gr = np.hypot(H(X + e, Z) - H(X - e, Z), H(X, Z + e) - H(X, Z - e)) / (2 * e)
            miss[~inf] = np.abs(Pw[~inf, 1] - H(X, Z)) / np.sqrt(1 + gr * gr)
            over = np.flatnonzero(~inf & (miss > TEXEL_MISS))
            if solid is not None and len(over):
                miss[over] = np.minimum(miss[over], shared_chords(P[over], qd[over], pos, vertex_points(pos, nrm, tc, disp, w, lod, errs), v3, qstart, cnt, s1 - s0, sculpt))
            if miss.max() > TEXEL_MISS:
                errs.append(f"texels off their target surface by {miss.max():.3f} m (> {TEXEL_MISS} m)")
            note += f", texels on target <= {miss.max():.3f} m" + (f" ({int(inf.sum())} on folds)" if inf.any() else "")
    if full and lod > 9 and solid is not None and len(P):
        note += check_far_sculpt(P + [ox, 0, oz], qd, tw, lod, solid, errs)
    if u.mismatch:                                             # what terrain_unpack.main printed as SIZE MISMATCH (a note, as before: no verdict)
        note += f", SIZE MISMATCH {u.mismatch}"
    tail = (f", |surface - H| median {np.median(se):.3f} max {se.max():.2f} m" if se is not None and len(se) else (", light checks only" if not full else "")) + f", corners off H <= {corner_off:.3f} m" + sculpt_vwarn
    only = ONLY_GROWN if grown and not errs else ""
    errs += grown
    print(f"{name}: {tag}{nq} quads {ntri} tris{note}{tail}" + (f"  ERRORS {sorted(set(errs))}{only}" if errs else "  ok"))
    return not errs, tag


def _group_clash(ginv, s0, t0, s1, t1, w, h):
    """Atlas texels covered by the tiles of two quad groups: for each texel, the number of groups that cover it, less one, summed (what the
    old loop counted group by group). ginv = group number per quad, in the order of the groups' start."""
    c0, r0 = np.clip(s0, 0, w), np.clip(t0, 0, h)
    c1, r1 = np.clip(s1 + 1, 0, w), np.clip(t1 + 1, 0, h)
    ok = (c1 > c0) & (r1 > r0)
    if not ok.any():
        return 0
    cov = np.zeros((h + 1) * (w + 1), np.int64)                # tile coverage by a 2-D difference array
    W1 = w + 1
    for rr, cc, sgn in ((r0, c0, 1), (r0, c1, -1), (r1, c0, -1), (r1, c1, 1)):
        cov += np.bincount((rr * W1 + cc)[ok], weights=np.full(int(ok.sum()), sgn), minlength=(h + 1) * W1).astype(np.int64)
    cov = np.cumsum(np.cumsum(cov.reshape(h + 1, W1), axis=0), axis=1)
    if cov.max() <= 1:
        return 0                                               # no texel in two tiles at all
    owner = np.full((h, w), -1, np.int32)                      # some tile covers a texel twice: the old group by group count
    clash = 0
    for k in np.lexsort((np.arange(len(ginv)), ginv)):
        if ok[k]:
            part = owner[r0[k]:r1[k], c0[k]:c1[k]]
            clash += int(((part >= 0) & (part != ginv[k])).sum())
            part[...] = ginv[k]
    return clash


def check_patch(f, H, sample=None):
    return _check_patch(f, H, sample)[0]


_H = {}


def _init(args, style=None, paint="", sites="", waters="", cliffs="", sample=None, sculpt3d=""):
    tg.apply_style(style)
    _H["H"] = _sculpt3d(_cliffs(_paint(tg.heightfield(*args), paint, sites, waters), cliffs), sculpt3d)
    _H["sample"] = sample


def _cliffs(H, path):
    """T6c: --cliffs FILE: H = the column top with the fold (terrain_carve.CliffField), as the generator had it."""
    if not path:
        return H
    import terrain_carve
    return terrain_carve.CliffField(H, terrain_carve.load(path))


def _sculpt3d(H, path):
    """S3D: --sculpt3d FILE: H = the solid's column top (terrain_sculpt3d.Sculpt3dField), as the generator had it."""
    if not path:
        return H
    import terrain_sculpt3d
    return terrain_sculpt3d.wrap(H, path)


def _paint(H, path, sites="", waters=""):
    """V1: the build's paint layers (--paint): their tree mixes are known tree objects, their plants count in the file cap.
    B-4: --sites / --waters feed the baked trees' clearance rule (check_trees)."""
    if path:
        import terrain_paint
        H.paint = terrain_paint.Paint(path)
    if sites:
        import terrain_sites
        H.sites = terrain_sites.Sites(sites)
    if waters:
        import terrain_waters
        H.waters = terrain_waters.Waters(waters)
    if tg.CLIMATE is not None:                                 # CZ2: terrain.climate (the generator's own parsed spec)
        import terrain_climate
        H.climate = terrain_climate.Climate(tg.CLIMATE, tg)
    return H


def _check(f):
    """Pool worker: check_patch with its output captured, so the parent prints it in file order."""
    import contextlib
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        ok, tag = _check_patch(f, _H["H"], _H.get("sample"))
    return ok, buf.getvalue(), tag


def main(argv):
    opts = {"--cell": None, "--seed": "1", "--spike": "0", "--heightmap": "", "--hm-range": "-200,800", "--jobs": "1", "--style": "",
            "--list": "", "--paint": "", "--sites": "", "--waters": "", "--cliffs": "", "--sculpt3d": "", "--sample-pct": "5", "--sample-seed": "0"}
    paths, it, sampling = [], iter(argv), False
    for a in it:
        if a == "--cell":
            opts[a] = (int(next(it)), int(next(it)))
        elif a == "--sample":
            sampling = True
        elif a == "--strict-winding":              # bad welded edges are errors (oracle.py checker); the env var reaches the pool's workers
            os.environ["JC3_CHECK_STRICT_WINDING"] = "1"
        elif a in opts:
            opts[a] = next(it)
        else:
            paths.append(a)
    if opts["--list"]:                             # --list FILE: one patch path per line (a multi-cell island's patches overflow a
        with open(opts["--list"], encoding="utf-8") as f:   # Windows command line: WinError 206)
            paths += [l.strip() for l in f if l.strip()]
    if not opts["--cell"] or not paths:
        sys.exit(__doc__)
    files = []
    for p in paths:
        files += sorted(glob.glob(os.path.join(p, "*.streampatch"))) if os.path.isdir(p) else [p]
    hargs = (*opts["--cell"], int(opts["--seed"]), float(opts["--spike"]), opts["--heightmap"], opts["--hm-range"])
    jobs = pools.jobs(int(opts["--jobs"]), 0.5, "check", len(files))
    style = json.load(open(opts["--style"])) if opts["--style"] else {}
    sample = (float(opts["--sample-pct"]), int(opts["--sample-seed"])) if sampling else None
    tg.apply_style(style)
    if jobs > 1:                                   # --jobs N (0 = all cores): patches are checked independently
        with pools.Pool(jobs, _init, (hargs, style, opts["--paint"], opts["--sites"], opts["--waters"], opts["--cliffs"], sample, opts["--sculpt3d"]), what="check") as pool:
            res = []
            for r in pool.imap(_check, files, chunksize=1):       # streamed in file order (a 21,760-patch check shows its progress)
                print(r[1], end="", flush=True)
                res.append(r)
    else:
        H = _sculpt3d(_cliffs(_paint(tg.heightfield(*hargs), opts["--paint"], opts["--sites"], opts["--waters"]), opts["--cliffs"]), opts["--sculpt3d"])
        res = []
        for f in files:
            ok, tag = _check_patch(f, H, sample)
            res.append((ok, "", tag))
    bad = sum(not r[0] for r in res)
    if sample is not None:
        full = [r for r in res if r[2].startswith("[full")]
        print(f"sampled: {len(full)} of {len(files)} patches got every check ({sum('random' in r[2] for r in full)} drawn at random from "
              f"{sample[0]:g} %, the others for a fallback rung or a limit warning), the other {len(files) - len(full)} the light checks")
    print(f"files with errors: {bad} of {len(files)}")
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main(sys.argv[1:])
