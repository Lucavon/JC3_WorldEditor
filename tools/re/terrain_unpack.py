"""Unpack the zlib buffers of a terrain .streampatch for analysis.

Usage: python tools/re/terrain_unpack.py <patch.streampatch> <out_dir>

Writes one .bin per decompressed buffer (TerrainMesh[i].Indices, textures, physics container, ...)
plus summary.json with the scalar fields. Decompressed sizes are checked against the Uncompressed*
fields. Needs tools/adf on sys.path (added below).

From Python, read(path) does the same in memory: one ADF decode, the buffers inflated into Unpacked.bufs (the file stems main() writes),
every instance's decoded values in Unpacked.values. terrain_gen_check reads patches that way (no temp folder, no JSON); main() is read() plus
the files.
"""
import json
import os
import sys
import zlib

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "adf"))
from avadf import AdfFile, decode_instance  # noqa: E402
from avadf.values import Array, Struct  # noqa: E402

MESH_BUFFERS = [  # (buffer field, uncompressed size field)
    ("Indices", "UncompressedIndexSize"),
    ("Vertices", "UncompressedVertexSize"),
    ("Vertices2", "UncompressedVertexSize2"),
    ("QuadInfos", "UncompressedQuadInfosSize"),
    ("TriangleIndices", "UncompressedTriangleIndicesSize"),
    ("GroupTriIndices", "UncompressedGroupTriIndicesSize"),
]
TEXTURES = ["TerrainDisplacementTexture", "TerrainNormalTexture", "TerrainTriangleMapTexture",
            "TerrainMaterialDuplexTexture", "TerrainColorTexture", "TerrainQualityTexture",
            "TerrainIndirectionTexture", "TerrainSSDFAtlas", "BakedDetailedDisplacementTexture"]


def raw(v):
    if isinstance(v, Array) and v.data is not None:
        return bytes(v.data)
    if isinstance(v, (bytes, bytearray)):
        return bytes(v)
    return bytes(v)


def plain(v):
    if isinstance(v, Struct):
        return {k: plain(x) for k, x in v.items()}
    if isinstance(v, Array) and v.data is not None:
        return f"<{len(v.data)} bytes>"
    if isinstance(v, list):
        return [plain(x) for x in v] if len(v) <= 8 else f"<{len(v)} items>"
    return v


def inflate(packed, expected):
    """(bytes, info): a zlib buffer inflated, with how it compares to its Uncompressed* field."""
    data = zlib.decompress(packed) if packed else b""
    ok = expected is None or len(data) == expected
    return data, {"packed": len(packed), "unpacked": len(data), "expected": expected, "ok": ok}


def unpack(out_dir, name, packed, expected):
    data, info = inflate(packed, expected)
    with open(os.path.join(out_dir, name + ".bin"), "wb") as f:
        f.write(data)
    return info


class Unpacked:
    """One patch, decoded once. names[i] / inst_names[i] / values[i] = type name, instance name and decoded root of ADF instance i;
    bufs = inflated buffers by file stem ("mesh0_QuadInfos", "TerrainDisplacementTexture", "physics", ...); info[i] = main()'s summary entry
    of TerrainPatch / physics instance i; mismatch = the buffers whose inflated size differs from their Uncompressed* field."""

    def __init__(self, path):
        self.path = path
        self.adf = self.lib = None
        self.names, self.inst_names, self.values = [], [], []
        self.bufs, self.info, self.mismatch = {}, {}, []

    def first(self, type_name):
        """The decoded root of the first instance of that type, or None."""
        return self.values[self.names.index(type_name)] if type_name in self.names else None

    def summary(self):
        """main()'s summary.json content."""
        out = {}
        for i, v in enumerate(self.values):
            out[f"{self.inst_names[i]}:{self.names[i]}"] = self.info[i] if i in self.info else plain(v)
        return out

    def cull(self):
        """culling.json's content, from the (last) TerrainPatch: {"CullBuckets": [...], "QuadBuffer": [...]}."""
        c = [v for n, v in zip(self.names, self.values) if n == "TerrainPatch"][-1]["CullingInfo"]
        return {"CullBuckets": [plain(b) for b in c["CullBuckets"]], "QuadBuffer": list(c["QuadBuffer"])}


def read(path):
    """Decode a patch once, in memory (no files): see Unpacked. Same decode as main(), which is this plus the files."""
    u = Unpacked(path)
    u.adf = AdfFile.load(path)
    u.lib = u.adf.type_library()
    for k, inst in enumerate(u.adf.instances):
        t = u.lib.get(inst.type_hash)
        v = decode_instance(u.adf, inst, u.lib, fit=False)
        u.names.append(t.name)
        u.inst_names.append(inst.name)
        u.values.append(v)
        if t.name == "TerrainPatch":
            info = {"SourceChecksum": raw(v["SourceChecksum"]).hex(), "meshes": [], "textures": {}}
            for i, mesh in enumerate(v["TerrainMesh"]):
                m = {"BoundingBox": list(mesh["BoundingBox"]), "IndexTypeSize": mesh["IndexTypeSize"],
                     "primitives": len(mesh["TerrainPrimitive"])}
                for buf, size in MESH_BUFFERS:
                    u.bufs[f"mesh{i}_{buf}"], m[buf] = inflate(raw(mesh[buf]), mesh[size])
                    if not m[buf]["ok"]:
                        u.mismatch.append(f"mesh{i}_{buf}")
                info["meshes"].append(m)
            for tex in TEXTURES:
                tv = v[tex]
                field = next(f for f in tv if isinstance(tv[f], Array))
                d = {f: tv[f] for f in tv if not isinstance(tv[f], Array)}
                u.bufs[tex], tinfo = inflate(raw(tv[field]), tv["UncompressedSize"])
                d.update(tinfo)
                if not tinfo["ok"]:
                    u.mismatch.append(tex)
                info["textures"][tex] = d
            cull = v["CullingInfo"]
            info["CullingInfo"] = {"buckets": len(cull["CullBuckets"]), "quads": len(cull["QuadBuffer"])}
            u.info[k] = info
        elif t.name == "PhysicsStreamPatchType":
            u.bufs["physics"], u.info[k] = inflate(raw(v["ResourceContainer"]), v["ResourceContainerSizeUnpacked"])
            if not u.info[k]["ok"]:
                u.mismatch.append("physics")
    return u


def main(path, out_dir):
    os.makedirs(out_dir, exist_ok=True)
    u = read(path)
    for stem, data in u.bufs.items():
        with open(os.path.join(out_dir, stem + ".bin"), "wb") as f:
            f.write(data)
    for name, v in zip(u.names, u.values):
        if name == "TerrainPatch":
            for i, mesh in enumerate(v["TerrainMesh"]):
                with open(os.path.join(out_dir, f"mesh{i}_primitives.json"), "w") as f:
                    json.dump([dict(p) for p in mesh["TerrainPrimitive"]], f)
            with open(os.path.join(out_dir, "culling.json"), "w") as f:
                cull = v["CullingInfo"]
                json.dump({"CullBuckets": [plain(b) for b in cull["CullBuckets"]],
                           "QuadBuffer": list(cull["QuadBuffer"])}, f)
    summary = u.summary()
    with open(os.path.join(out_dir, "summary.json"), "w") as f:
        json.dump(summary, f, indent=1)
    bad = [k for k, s in summary.items() if isinstance(s, dict) and s.get("ok") is False]
    print(f"{path}: {len(summary)} instances -> {out_dir}" + (f" SIZE MISMATCH {bad}" if bad else ""))


if __name__ == "__main__":
    main(*sys.argv[1:3])
