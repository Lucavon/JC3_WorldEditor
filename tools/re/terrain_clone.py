"""Clone one LOD 12 cell's terrain (all LODs 9-12) to another cell (step 5 test, see docs/terrain.md).

Usage: python tools/re/terrain_clone.py <src_patches_dir> <out_patches_dir> <src_x12> <src_z12> <dst_x12> <dst_z12> [--vegetation] [--forest]

For every source patch under the LOD 12 cell (1 + 4 + 16 + 64 files), writes the patch of the same relative
position under the destination cell. Kept: the TerrainPatch block and, at LOD 9, the collision block. Both are
patch-local except the world-space mesh BoundingBox, which is shifted. Dropped: audio, LOD 12 forest/vegetation
buffers and, unless --vegetation, the InstanceDataPatch blocks (with --vegetation their tile positions are shifted;
instances are tile-local X/Z and absolute Y, so they stay valid). --forest also keeps the LOD 12 far-forest blocks
(ForestMesh: 129x129 height grid with a world-space BoundingMin/Max, shifted; VegetationDataBuffer: a DDS texture).
Header and block positions are rewritten.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
import terrain_edit  # noqa: E402

KEEP = {"TerrainPatch", "PhysicsStreamPatchType"}
CELL12 = 4096
TILE7 = 128  # tile size at LOD 7; a tile at LOD L is TILE7 * 2^(L-7) metres


def clone_file(src, dst, dx_m, dz_m, vegetation, forest=False):
    adf, lib, values = terrain_edit.load(src)
    names = [lib[inst.type_hash].name for inst in adf.instances]
    keep = KEEP | ({"InstanceDataPatch"} if vegetation else set()) | ({"ForestMesh", "VegetationDataBuffer"} if forest else set())

    def shift(lod):
        size = TILE7 << (lod - 7)
        return dx_m // size, dz_m // size

    insts, vals, kept = [], [], []
    for i, name in enumerate(names):
        v = values[i]
        if name == "StreamPatchFileHeader":
            sx, sz = shift(v["PatchLod"])
            v["PatchPositionX"] += sx
            v["PatchPositionZ"] += sz
        elif name == "StreamPatchBlockHeader":
            if names[i + 1] not in keep:
                continue
            sx, sz = shift(v["PatchLod"])
            v["PatchPositionX"] += sx
            v["PatchPositionZ"] += sz
        elif name not in keep:
            continue
        elif name == "TerrainPatch":
            for mesh in v["TerrainMesh"]:
                bb = mesh["BoundingBox"]
                bb[0] += dx_m; bb[3] += dx_m
                bb[2] += dz_m; bb[5] += dz_m
        elif name == "ForestMesh":
            for k in ("BoundingMin", "BoundingMax"):
                v[k][0] += dx_m
                v[k][2] += dz_m
        elif name == "InstanceDataPatch":
            sx, sz = shift(v["PatchLod"])
            v["PatchX"] += sx
            v["PatchZ"] += sz
        if name != "StreamPatchFileHeader":
            kept.append(name)
        insts.append(adf.instances[i])
        vals.append(v)

    # Renumber block instances "1", "2", ... like the engine's files (the file header keeps its name).
    n = 0
    for inst in insts:
        if inst.name != "Stream patch header":
            n += 1
            inst.name, inst.name_hash = str(n), None
            inst.__post_init__()
    adf.instances, adf.names = insts, None
    terrain_edit.save(adf, lib, vals, dst)
    return kept


def main(argv):
    vegetation = "--vegetation" in argv
    forest = "--forest" in argv
    src_dir, out_dir, sx12, sz12, dx12, dz12 = [a for a in argv if not a.startswith("--")]
    sx12, sz12, dx12, dz12 = map(int, (sx12, sz12, dx12, dz12))
    dx_m, dz_m = (dx12 - sx12) * CELL12, (dz12 - sz12) * CELL12
    total = 0
    for lod in (12, 11, 10, 9):
        n = 1 << (12 - lod)
        for i in range(n):
            for j in range(n):
                x, z = sx12 * n + i, sz12 * n + j
                tx, tz = dx12 * n + i, dz12 * n + j
                src = os.path.join(src_dir, f"patch_{lod:02d}_{x:02d}_{z:02d}.streampatch")
                dst = os.path.join(out_dir, f"patch_{lod:02d}_{tx:02d}_{tz:02d}.streampatch")
                kept = clone_file(src, dst, dx_m, dz_m, vegetation, forest)
                total += 1
                if i == 0 and j == 0:
                    print(f"LOD {lod}: {os.path.basename(src)} -> {os.path.basename(dst)} keeps {sorted(set(kept))}")
    print(f"{total} patches written, world shift X {dx_m:+d} m, Z {dz_m:+d} m")


if __name__ == "__main__":
    main(sys.argv[1:])
