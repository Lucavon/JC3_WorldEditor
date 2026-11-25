"""Reads triangle meshes made in Blender (or any DCC) for the editor's model import (S3D-X, docs/asset-pipeline.md "6k").

    ms = mesh_import.load("rock.glb", up="y", unit=1.0)          # MeshSet
    ms.parts       [Part]: name, V (n, 3) f64, F (m, 3) i64, N (n, 3) | None, UV (n, 2) | None, C (n, 4) | None, material (index)
    ms.materials   [{name, base_colour [r g b a] (linear, glTF factors), image (index | None), normal_image, alpha_mode, double_sided}]
    ms.images      [Image]: name, data (the PNG / JPEG bytes as found), .array() -> uint8 (h, w, 4) via Pillow
    ms.warnings    [str]: what was ignored or fixed
    ms.col_parts   [Part]: the collision objects of the file (glTF node names `*_col`, `*_collision`, `*_convex`, `*_colmesh`, `UCX_*` ..., or anything under a node
                   named `collision` / `colliders`): not drawn, they make the model's physics (mesh_model.collision_pieces); same space as `parts`

Formats: glTF 2.0 (.glb, .gltf + .bin / data URIs: what Blender's "glTF Binary" writes) and Wavefront OBJ + MTL. Parsed in-house
(json, struct, numpy); only the image decoding uses Pillow (already a dependency of model_previews.py / backdrop.py). Draco and
meshopt compressed glTF are refused with the Blender setting to turn off. Result space = the engine's: right handed, +Y up,
metres. glTF is +Y up already (Blender's exporter converts), OBJ from Blender is usually Z up: `up="z"` maps (x, y, z) -> (x, z, -y).
`unit` multiplies every position (0.01 = the file is in centimetres).

CLI (from workspace/):  python tools/re/mesh_import.py info <file> [--up y|z] [--unit F]
                        python tools/re/mesh_import.py selftest
"""
import base64
import io
import json
import math
import os
import re
import struct
import sys
import urllib.parse

import numpy as np


class ImportError_(ValueError):
    """A file the importer cannot read; the message says what to change (it is shown in the dialog)."""


class Image:
    def __init__(self, name, data):
        self.name, self.data = name, data

    def array(self):
        from PIL import Image as PI
        im = PI.open(io.BytesIO(self.data))
        im.load()
        return np.asarray(im.convert("RGBA"), np.uint8)

    def size(self):
        from PIL import Image as PI
        return PI.open(io.BytesIO(self.data)).size


class Part:
    def __init__(self, name, V, F, N=None, UV=None, C=None, material=0):
        self.name, self.V, self.F, self.N, self.UV, self.C, self.material = name, V, F, N, UV, C, material
        self.path = []                       # the node names from the scene root down to this part's node (glTF); collision objects are found by them


COLLISION_NAME = re.compile(r"(^|[_\-. ])(col|collision|collider|colliders|colmesh|convex)([_\-. ]?\d+)?$|^(ucx|ubx|ucp|usp|col)[_\-]", re.I)
COLLISION_PARENT = re.compile(r"^(col|collision|collisions|collider|colliders|physics)([_\-. ]?\d+)?$", re.I)


def is_collision_path(path):
    """True when a node path names a collision object: its own node name (`hut_wall_col`, `UCX_hut`, Blender's `.001` suffix allowed) or an ancestor named `collision`."""
    if not path:
        return False
    if COLLISION_NAME.search(path[-1]):
        return True
    return any(COLLISION_PARENT.match(n) for n in path[:-1])


class MeshSet:
    def __init__(self, source=""):
        self.parts, self.materials, self.images, self.warnings, self.source = [], [], [], [], source
        self.col_parts = []

    def warn(self, msg):
        if msg not in self.warnings:
            self.warnings.append(msg)

    def tris(self):
        return int(sum(len(p.F) for p in self.parts))

    def box(self):
        lo = np.min([p.V.min(0) for p in self.parts], 0)
        hi = np.max([p.V.max(0) for p in self.parts], 0)
        return lo, hi

    def info(self):
        lo, hi = self.box()
        mats = []
        for i, m in enumerate(self.materials):
            used = sum(len(p.F) for p in self.parts if p.material == i)
            if not used:
                continue
            sz = None
            if m["image"] is not None:
                try:
                    sz = list(self.images[m["image"]].size())
                except Exception:
                    sz = None
            has_uv = all(q.UV is not None for q in self.parts if q.material == i)
            mats.append({"index": i, "name": m["name"], "tris": int(used), "has_uv": has_uv, "base_colour": [round(float(c), 4) for c in m["base_colour"]],
                         "texture": None if m["image"] is None else self.images[m["image"]].name, "texture_size": sz,
                         "normal_texture": m.get("normal_image") is not None, "alpha_mode": m["alpha_mode"],
                         "metal_rough": m.get("mr_image") is not None or float(m.get("metallic", 0.0)) > 0.0 or float(m.get("roughness", 1.0)) < 1.0,
                         "metallic": round(float(m.get("metallic", 0.0)), 3), "roughness": round(float(m.get("roughness", 1.0)), 3),
                         "emissive": m.get("emissive_image") is not None or max(m.get("emissive", [0, 0, 0])) > 0.0})
        return {"source": self.source, "parts": len(self.parts), "tris": self.tris(), "verts": int(sum(len(p.V) for p in self.parts)),
                "box_lo": [round(float(v), 4) for v in lo], "box_hi": [round(float(v), 4) for v in hi],
                "size": [round(float(v), 4) for v in hi - lo], "has_uv": all(p.UV is not None for p in self.parts),
                "has_normals": all(p.N is not None for p in self.parts), "materials": mats, "warnings": list(self.warnings),
                "collision": [{"name": p.name, "tris": int(len(p.F))} for p in self.col_parts]}


def new_material(name="default", colour=(0.8, 0.8, 0.8, 1.0)):
    return {"name": name, "base_colour": list(colour), "image": None, "normal_image": None, "alpha_mode": "OPAQUE", "double_sided": False,
            "normal_scale": 1.0, "mr_image": None, "metallic": 0.0, "roughness": 1.0, "emissive_image": None, "emissive": [0.0, 0.0, 0.0]}


# ---------------------------------------------------------------- glTF
_CT = {5120: "i1", 5121: "u1", 5122: "i2", 5123: "u2", 5125: "u4", 5126: "f4"}
_NC = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4}
GLB_MAGIC = 0x46546C67


def _read_glb(data):
    if len(data) < 20:
        raise ImportError_("not a glb file (too short)")
    magic, ver, length = struct.unpack_from("<III", data, 0)
    if magic != GLB_MAGIC:
        raise ImportError_("not a glb file (bad magic)")
    if ver != 2:
        raise ImportError_("glTF version %d: only glTF 2.0 is read" % ver)
    p, js, binc = 12, None, None
    while p + 8 <= min(length, len(data)):
        n, t = struct.unpack_from("<II", data, p)
        body = data[p + 8:p + 8 + n]
        if t == 0x4E4F534A and js is None:
            js = json.loads(body.decode("utf-8"))
        elif t == 0x004E4942 and binc is None:
            binc = bytes(body)
        p += 8 + ((n + 3) & ~3)
    if js is None:
        raise ImportError_("glb without a JSON chunk")
    return js, binc


def _read(path):
    with open(path, "rb") as f:
        return f.read()


def _lines(path):
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        return f.read().splitlines()


def _uri_bytes(uri, base):
    if uri.startswith("data:"):
        head, _, body = uri.partition(",")
        return base64.b64decode(body) if ";base64" in head else urllib.parse.unquote_to_bytes(body)
    path = os.path.join(base, urllib.parse.unquote(uri))
    if not os.path.exists(path):
        raise ImportError_("file %r is missing next to the model" % uri)
    return _read(path)


def _accessor(g, bufs, i):
    a = g["accessors"][i]
    if "sparse" in a:
        raise ImportError_("sparse accessors are not supported (export without sparse / shape keys)")
    dt = np.dtype(_CT[a["componentType"]]).newbyteorder("<")
    nc, n = _NC[a["type"]], a["count"]
    if "bufferView" not in a:
        return np.zeros((n, nc), np.float64 if dt.kind == "f" else np.int64)
    bv = g["bufferViews"][a["bufferView"]]
    buf = bufs[bv["buffer"]]
    off = bv.get("byteOffset", 0) + a.get("byteOffset", 0)
    stride = bv.get("byteStride") or dt.itemsize * nc
    need = off + stride * (n - 1) + dt.itemsize * nc if n else off
    if need > len(buf):
        raise ImportError_("accessor %d reads past the end of its buffer" % i)
    arr = np.ndarray((n, nc), dt, buf, off, (stride, dt.itemsize)).astype(np.float64 if dt.kind in "fiu" else np.float64)
    if a.get("normalized") and dt.kind in "iu":
        info = np.iinfo(dt)
        arr = np.maximum(arr / float(info.max), -1.0) if dt.kind == "i" else arr / float(info.max)
    return arr


def _node_matrix(nd):
    if "matrix" in nd:
        return np.array(nd["matrix"], np.float64).reshape(4, 4).T
    t = np.array(nd.get("translation", (0, 0, 0)), np.float64)
    x, y, z, w = nd.get("rotation", (0, 0, 0, 1))
    n = math.sqrt(x * x + y * y + z * z + w * w) or 1.0
    x, y, z, w = x / n, y / n, z / n, w / n
    R = np.array([[1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
                  [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
                  [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)]])
    s = np.array(nd.get("scale", (1, 1, 1)), np.float64)
    M = np.eye(4)
    M[:3, :3] = R * s[None, :]
    M[:3, 3] = t
    return M


def _tri_indices(mode, idx, nv):
    if idx is None:
        idx = np.arange(nv, dtype=np.int64)
    idx = np.asarray(idx, np.int64).reshape(-1)
    if mode == 4:
        return idx[:len(idx) // 3 * 3].reshape(-1, 3)
    if mode == 5 and len(idx) >= 3:                       # strip: alternate the winding
        k = np.arange(len(idx) - 2)
        F = np.stack([idx[k], idx[k + 1], idx[k + 2]], 1)
        odd = (k % 2) == 1
        F[odd] = F[odd][:, [0, 2, 1]]
        return F
    if mode == 6 and len(idx) >= 3:
        k = np.arange(1, len(idx) - 1)
        return np.stack([np.full(len(k), idx[0]), idx[k], idx[k + 1]], 1)
    return np.zeros((0, 3), np.int64)


def load_gltf(path, ms):
    data = _read(path)
    base = os.path.dirname(os.path.abspath(path))
    if data[:4] == b"glTF":
        g, binc = _read_glb(data)
    else:
        try:
            g, binc = json.loads(data.decode("utf-8-sig")), None
        except ValueError:
            raise ImportError_("%s is not a glTF file" % os.path.basename(path))
    if g.get("asset", {}).get("version", "2.0")[:1] != "2":
        raise ImportError_("only glTF 2.0 is read")
    used = set(g.get("extensionsRequired", []))
    for ext in used:
        if ext in ("KHR_draco_mesh_compression", "EXT_meshopt_compression"):
            raise ImportError_("the file is compressed (%s): export again from Blender with Compression off" % ext)
        if ext not in ("KHR_materials_unlit", "KHR_texture_transform", "KHR_mesh_quantization", "KHR_materials_emissive_strength"):
            ms.warn("required extension %s ignored" % ext)
    bufs = []
    for i, b in enumerate(g.get("buffers", [])):
        if "uri" in b:
            bufs.append(_uri_bytes(b["uri"], base))
        elif binc is not None and i == 0:
            bufs.append(binc)
        else:
            raise ImportError_("buffer %d has no data" % i)
    img_cache = {}

    def image(i):
        if i is None:
            return None
        if i not in img_cache:
            im = g["images"][i]
            try:
                if "uri" in im:
                    data_ = _uri_bytes(im["uri"], base)
                else:
                    bv = g["bufferViews"][im["bufferView"]]
                    o = bv.get("byteOffset", 0)
                    data_ = bytes(bufs[bv["buffer"]][o:o + bv["byteLength"]])
            except ImportError_ as e:
                ms.warn(str(e) + ": its material uses a flat colour")
                img_cache[i] = None
                return None
            if not (data_[:4] == b"\x89PNG" or data_[:2] == b"\xff\xd8"):
                ms.warn("image %r is not PNG or JPEG: ignored (flat colour)" % im.get("name", i))
                img_cache[i] = None
                return None
            ms.images.append(Image(im.get("name") or os.path.basename(im.get("uri", "")) or "image%d" % i, data_))
            img_cache[i] = len(ms.images) - 1
        return img_cache[i]

    def tex(t):
        if not t:
            return None
        if t.get("texCoord", 0) != 0:
            ms.warn("a texture uses UV set %d: only the first UV set is read" % t["texCoord"])
        if "KHR_texture_transform" in t.get("extensions", {}):
            ms.warn("KHR_texture_transform ignored (apply UV scale in Blender before export)")
        tx = g["textures"][t["index"]]
        return image(tx.get("source"))

    for gm in g.get("materials", []):
        pbr = gm.get("pbrMetallicRoughness", {})
        m = new_material(gm.get("name", "material%d" % len(ms.materials)), pbr.get("baseColorFactor", (1, 1, 1, 1)))
        m["image"] = tex(pbr.get("baseColorTexture"))
        m["normal_image"] = tex(gm.get("normalTexture"))
        m["normal_scale"] = float((gm.get("normalTexture") or {}).get("scale", 1.0))
        m["mr_image"] = tex(pbr.get("metallicRoughnessTexture"))
        m["metallic"] = float(pbr.get("metallicFactor", 1.0 if m["mr_image"] is not None else 0.0))    # spec default is 1; a file that says nothing and has no map is read as a plain surface
        m["roughness"] = float(pbr.get("roughnessFactor", 1.0))
        m["emissive_image"] = tex(gm.get("emissiveTexture"))
        es = float((gm.get("extensions", {}).get("KHR_materials_emissive_strength") or {}).get("emissiveStrength", 1.0))
        m["emissive"] = [float(c) * es for c in gm.get("emissiveFactor", (0.0, 0.0, 0.0))]
        m["alpha_mode"] = gm.get("alphaMode", "OPAQUE")
        m["double_sided"] = bool(gm.get("doubleSided", False))
        if m["alpha_mode"] == "BLEND":
            ms.warn("material %r is BLEND: drawn opaque" % m["name"])
        ms.materials.append(m)
    default_mat = None
    meshes, nodes = g.get("meshes", []), g.get("nodes", [])
    scenes = g.get("scenes", [])
    roots = scenes[g.get("scene", 0)].get("nodes", []) if scenes else None
    if roots is None:
        child = {c for nd in nodes for c in nd.get("children", [])}
        roots = [i for i in range(len(nodes)) if i not in child]
    if not nodes and meshes:                              # a file with meshes and no nodes: draw each once
        nodes, roots = [{"mesh": i} for i in range(len(meshes))], list(range(len(meshes)))
    seen_skin = []

    def walk(i, parent, depth, path=()):
        nonlocal default_mat
        if depth > 64:
            raise ImportError_("node tree deeper than 64 levels")
        nd = nodes[i]
        path = path + (str(nd.get("name", "")),)
        W = parent @ _node_matrix(nd)
        if "skin" in nd and not seen_skin:
            seen_skin.append(1)
            ms.warn("skinned mesh imported in its bind pose")
        if "mesh" in nd:
            mesh = meshes[nd["mesh"]]
            for pi, pr in enumerate(mesh.get("primitives", [])):
                at = pr.get("attributes", {})
                if "POSITION" not in at:
                    continue
                if "KHR_draco_mesh_compression" in pr.get("extensions", {}):
                    raise ImportError_("the file is compressed (Draco): export again from Blender with Compression off")
                mode = pr.get("mode", 4)
                if mode not in (4, 5, 6):
                    ms.warn("points / lines ignored")
                    continue
                P = _accessor(g, bufs, at["POSITION"])
                nv = len(P)
                F = _tri_indices(mode, _accessor(g, bufs, pr["indices"])[:, 0] if "indices" in pr else None, nv)
                if len(F) and (F.max() >= nv or F.min() < 0):
                    raise ImportError_("mesh %r: an index points past its vertices" % mesh.get("name", nd["mesh"]))
                N = _accessor(g, bufs, at["NORMAL"]) if "NORMAL" in at else None
                UV = _accessor(g, bufs, at["TEXCOORD_0"]) if "TEXCOORD_0" in at else None
                C = _accessor(g, bufs, at["COLOR_0"]) if "COLOR_0" in at else None
                if C is not None and C.shape[1] == 3:
                    C = np.hstack([C, np.ones((len(C), 1))])
                A = W[:3, :3]
                V = P @ A.T + W[:3, 3]
                if N is not None:
                    Ni = np.linalg.inv(A).T if abs(np.linalg.det(A)) > 1e-18 else A
                    N = N @ Ni.T
                    N /= np.maximum(np.linalg.norm(N, axis=1), 1e-30)[:, None]
                if np.linalg.det(A) < 0:                  # a mirrored node turns the faces inside out
                    F = F[:, [0, 2, 1]]
                if "material" in pr and pr["material"] < len(g.get("materials", [])):
                    mi = pr["material"]
                else:
                    if default_mat is None:
                        ms.materials.append(new_material("default"))
                        default_mat = len(ms.materials) - 1
                    mi = default_mat
                part = Part("%s.%d" % (mesh.get("name", "mesh%d" % nd["mesh"]), pi), V, F, N, UV, C, mi)
                part.path = list(path)
                ms.parts.append(part)
        for c in nd.get("children", []):
            walk(c, W, depth + 1, path)

    for r in roots:
        walk(r, np.eye(4), 0)


# ---------------------------------------------------------------- OBJ + MTL
def _parse_mtl(path, ms, names, imgs):
    """Adds the materials of one .mtl to ms; `names` maps a material name to its index."""
    if not os.path.exists(path):
        ms.warn("material file %s is missing: flat grey" % os.path.basename(path))
        return
    base = os.path.dirname(os.path.abspath(path))
    cur = None

    def img(arg):
        toks = arg.split()
        i = 0
        while i < len(toks) and toks[i].startswith("-"):              # options such as -s 1 1 1 -o 0 0 0 -bm 1
            i += 1 + {"-s": 3, "-o": 3, "-t": 3, "-bm": 1, "-mm": 2, "-clamp": 1, "-blendu": 1, "-blendv": 1, "-imfchan": 1, "-texres": 1}.get(toks[i], 1)
        name = " ".join(toks[i:]).replace("\\", "/")
        p = os.path.join(base, name)
        if not os.path.exists(p):
            alt = os.path.join(base, os.path.basename(name))
            if os.path.exists(alt):
                p = alt
            else:
                ms.warn("texture %s is missing: flat colour" % name)
                return None
        if p not in imgs:
            ms.images.append(Image(os.path.basename(p), _read(p)))
            imgs[p] = len(ms.images) - 1
        return imgs[p]

    for ln in _lines(path):
        ln = ln.strip()
        if not ln or ln[0] == "#":
            continue
        key, _, arg = ln.partition(" ")
        key, arg = key.lower(), arg.strip()
        if key == "newmtl":
            ms.materials.append(new_material(arg))
            cur = ms.materials[-1]
            names[arg] = len(ms.materials) - 1
        elif cur is None:
            continue
        elif key == "kd":
            v = [float(x) for x in arg.split()[:3]]
            cur["base_colour"][:3] = v + [v[-1]] * (3 - len(v))
        elif key == "d":
            cur["base_colour"][3] = float(arg.split()[0])
        elif key == "tr":
            cur["base_colour"][3] = 1.0 - float(arg.split()[0])
        elif key == "map_kd":
            cur["image"] = img(arg)
        elif key in ("map_bump", "bump", "norm"):
            cur["normal_image"] = img(arg)
        elif key == "ke":
            v = [float(x) for x in arg.split()[:3]]
            cur["emissive"] = v + [v[-1]] * (3 - len(v))
        elif key == "map_ke":
            cur["emissive_image"] = img(arg)
            if max(cur["emissive"]) <= 0.0:
                cur["emissive"] = [1.0, 1.0, 1.0]
        elif key == "pm":
            cur["metallic"] = float(arg.split()[0])
        elif key == "pr":
            cur["roughness"] = float(arg.split()[0])


def load_obj(path, ms):
    base = os.path.dirname(os.path.abspath(path))
    V, VT, VN, VC = [], [], [], []
    groups = []                      # (material name, [face corner triples])
    cur, faces = None, []
    mtl_names, mtl_imgs = {}, {}
    for ln in _lines(path):
        ln = ln.strip()
        if not ln or ln[0] == "#":
            continue
        t = ln.split()
        k = t[0]
        if k == "v":
            V.append([float(x) for x in t[1:4]])
            VC.append([float(x) for x in t[4:7]] if len(t) >= 7 else None)
        elif k == "vt":
            VT.append([float(x) for x in t[1:3]])
        elif k == "vn":
            VN.append([float(x) for x in t[1:4]])
        elif k == "f":
            c = []
            for w in t[1:]:
                p = w.split("/")
                vi = int(p[0])
                ti = int(p[1]) if len(p) > 1 and p[1] else 0
                ni = int(p[2]) if len(p) > 2 and p[2] else 0
                c.append((vi - 1 if vi > 0 else len(V) + vi, (ti - 1 if ti > 0 else len(VT) + ti) if ti else -1,
                          (ni - 1 if ni > 0 else len(VN) + ni) if ni else -1))
            for j in range(1, len(c) - 1):
                faces.append((c[0], c[j], c[j + 1]))
        elif k == "usemtl":
            if faces:
                groups.append((cur, faces))
                faces = []
            cur = " ".join(t[1:])
        elif k == "mtllib":
            _parse_mtl(os.path.join(base, " ".join(t[1:]).replace("\\", "/")), ms, mtl_names, mtl_imgs)
    if faces:
        groups.append((cur, faces))
    if not V or not groups:
        raise ImportError_("the OBJ has no faces")
    V = np.array(V, np.float64)
    VT = np.array(VT, np.float64) if VT else None
    VN = np.array(VN, np.float64) if VN else None
    allc = any(c is not None for c in VC)
    VCa = np.array([c if c is not None else (1, 1, 1) for c in VC], np.float64) if allc else None
    default_mat = None
    for name, fc in groups:
        a = np.array(fc, np.int64).reshape(-1, 3)             # (tris * 3, 3): v, vt, vn
        if a[:, 0].max() >= len(V) or a[:, 0].min() < 0:
            raise ImportError_("the OBJ has a face that points past its vertices")
        key, inv = np.unique(a, axis=0, return_inverse=True)
        inv = np.asarray(inv).reshape(-1)
        part_V = V[key[:, 0]]
        has_t = VT is not None and (key[:, 1] >= 0).all()
        has_n = VN is not None and (key[:, 2] >= 0).all()
        if not has_t and VT is not None and (key[:, 1] >= 0).any():
            ms.warn("some faces have no texture coordinates: the mesh is imported without UVs")
        UV = VT[key[:, 1]] if has_t else None
        if UV is not None and UV.shape[1] == 1:
            UV = np.hstack([UV, np.zeros((len(UV), 1))])
        N = VN[key[:, 2]] if has_n else None
        if N is not None:
            N = N / np.maximum(np.linalg.norm(N, axis=1), 1e-30)[:, None]
        C = np.hstack([VCa[key[:, 0]], np.ones((len(key), 1))]) if allc else None
        if name is not None and name in mtl_names:
            mi = mtl_names[name]
        else:
            if name is not None:
                ms.warn("material %r is not defined in the .mtl: flat grey" % name)
            if default_mat is None:
                ms.materials.append(new_material(name or "default"))
                default_mat = len(ms.materials) - 1
            mi = default_mat
        ms.parts.append(Part(name or "mesh", part_V, inv.reshape(-1, 3), N, UV, C, mi))


# ---------------------------------------------------------------- entry points
def _to_engine(ms, up, unit):
    """Result space: +Y up, metres. up="z": Blender's Z-up (x, y, z) -> (x, z, -y)."""
    for p in ms.parts + ms.col_parts:
        if up == "z":
            R = np.array([[1, 0, 0], [0, 0, 1], [0, -1, 0]], np.float64)
            p.V = p.V @ R.T
            if p.N is not None:
                p.N = p.N @ R.T
        p.V = p.V * float(unit)


def clean_set(ms):
    """Drops degenerate triangles and parts without any; welds nothing (the model builder welds with its own rules)."""
    keep = []
    for p in ms.parts:
        F = p.F
        a, b, c = (p.V[F[:, i]] for i in range(3))
        ok = (F[:, 0] != F[:, 1]) & (F[:, 1] != F[:, 2]) & (F[:, 0] != F[:, 2]) & (np.linalg.norm(np.cross(b - a, c - a), axis=1) > 1e-14)
        if not ok.all():
            ms.warn("%d degenerate triangles dropped" % int((~ok).sum()))
            p.F = F[ok]
        if len(p.F):
            keep.append(p)
    ms.parts = keep
    if not ms.parts:
        raise ImportError_("the file has no triangles")
    for p in ms.parts + ms.col_parts:
        if not np.isfinite(p.V).all():
            raise ImportError_("the mesh has NaN or infinite coordinates")
    return ms


def load(path, up="y", unit=1.0):
    """MeshSet of a .glb / .gltf / .obj file, in engine space (+Y up, metres)."""
    ext = os.path.splitext(path)[1].lower()
    ms = MeshSet(os.path.basename(path))
    if not os.path.exists(path):
        raise ImportError_("%s does not exist" % path)
    if ext in (".glb", ".gltf"):
        load_gltf(path, ms)
    elif ext == ".obj":
        load_obj(path, ms)
    else:
        raise ImportError_("%s: only .glb, .gltf and .obj files are read (Blender: File > Export > glTF 2.0)" % ext)
    if not ms.materials:
        ms.materials.append(new_material("default"))
    split_collision(ms)
    _to_engine(ms, up, unit)
    return clean_set(ms)


def split_collision(ms):
    """Moves the collision objects out of ms.parts into ms.col_parts (named by their node: `Part.name` = the node's name, so a written .glb finds them again)."""
    keep = []
    for p in ms.parts:
        if is_collision_path(p.path):
            p.name = p.path[-1]
            ms.col_parts.append(p)
        else:
            keep.append(p)
    if ms.col_parts and not keep:
        raise ImportError_("the file has only collision objects (%s): add the visible mesh, or rename one of them" % ", ".join(q.name for q in ms.col_parts[:4]))
    ms.parts = keep


# ---------------------------------------------------------------- glb writer (previews and tests)
def write_glb(ms, path=None, collision=True):
    """The MeshSet as a .glb (one node per part, one primitive each, embedded images). Returns the bytes (and writes `path`). `collision` = also the collision
    objects (as nodes with their own names: the project's stored copy keeps them; the dialog's 3D preview leaves them out)."""
    bin_, views, accs = bytearray(), [], []

    def add(arr, target=None):
        while len(bin_) % 4:
            bin_.append(0)
        views.append({"buffer": 0, "byteOffset": len(bin_), "byteLength": arr.nbytes, **({"target": target} if target else {})})
        bin_.extend(arr.tobytes())
        return len(views) - 1

    def acc(arr, ctype, typ, target=None, minmax=False):
        a = {"bufferView": add(arr, target), "componentType": ctype, "count": len(arr), "type": typ}
        if minmax:
            a["min"], a["max"] = arr.min(0).tolist(), arr.max(0).tolist()
        accs.append(a)
        return len(accs) - 1

    meshes, nodes = [], []
    for i, p in enumerate(ms.parts + (ms.col_parts if collision else [])):
        at = {"POSITION": acc(np.ascontiguousarray(p.V, "<f4"), 5126, "VEC3", 34962, True)}
        if p.N is not None:
            at["NORMAL"] = acc(np.ascontiguousarray(p.N, "<f4"), 5126, "VEC3", 34962)
        if p.UV is not None:
            at["TEXCOORD_0"] = acc(np.ascontiguousarray(p.UV, "<f4"), 5126, "VEC2", 34962)
        idx = acc(np.ascontiguousarray(p.F.reshape(-1), "<u4"), 5125, "SCALAR", 34963)
        meshes.append({"name": p.name, "primitives": [{"attributes": at, "indices": idx, "material": p.material}]})
        nodes.append({"mesh": i, "name": p.name})
    images = []
    for im in ms.images:
        images.append({"bufferView": add(np.frombuffer(im.data, np.uint8)), "mimeType": "image/jpeg" if im.data[:2] == b"\xff\xd8" else "image/png",
                       "name": im.name})
    mats, textures, g_ext = [], [], set()
    for m in ms.materials:
        pbr = {"baseColorFactor": [float(c) for c in m["base_colour"]], "metallicFactor": float(m.get("metallic", 0.0)),
               "roughnessFactor": float(m.get("roughness", 1.0))}
        gm = {"name": m["name"], "pbrMetallicRoughness": pbr, "doubleSided": bool(m["double_sided"])}

        def tex_ref(key):
            if m.get(key) is None:
                return None
            textures.append({"source": m[key]})
            return {"index": len(textures) - 1}
        if m["image"] is not None:
            pbr["baseColorTexture"] = tex_ref("image")
        if m.get("mr_image") is not None:
            pbr["metallicRoughnessTexture"] = tex_ref("mr_image")
        if m.get("normal_image") is not None:
            gm["normalTexture"] = dict(tex_ref("normal_image"), scale=float(m.get("normal_scale", 1.0)))
        if m.get("emissive_image") is not None:
            gm["emissiveTexture"] = tex_ref("emissive_image")
        em = [float(c) for c in m.get("emissive", (0, 0, 0))]
        if max(em) > 0.0:
            k = max(1.0, max(em))                                 # glTF's factor is 0..1; the strength rides in KHR_materials_emissive_strength
            gm["emissiveFactor"] = [c / k for c in em]
            if k > 1.0:
                gm["extensions"] = {"KHR_materials_emissive_strength": {"emissiveStrength": k}}
                g_ext.add("KHR_materials_emissive_strength")
        if m["alpha_mode"] != "OPAQUE":
            gm["alphaMode"] = m["alpha_mode"]
        mats.append(gm)
    g = {"asset": {"version": "2.0", "generator": "jc3 mesh_import"}, "scene": 0, "scenes": [{"nodes": list(range(len(nodes)))}],
         "nodes": nodes, "meshes": meshes, "accessors": accs, "bufferViews": views, "buffers": [{"byteLength": len(bin_)}], "materials": mats}
    if g_ext:
        g["extensionsUsed"] = sorted(g_ext)
    if images:
        g["images"], g["textures"] = images, textures
    js = json.dumps(g, separators=(",", ":")).encode()
    js += b" " * (-len(js) % 4)
    bin_ += b"\0" * (-len(bin_) % 4)
    out = struct.pack("<III", GLB_MAGIC, 2, 12 + 8 + len(js) + 8 + len(bin_)) + struct.pack("<II", len(js), 0x4E4F534A) + js \
        + struct.pack("<II", len(bin_), 0x004E4942) + bytes(bin_)
    if path:
        with open(path, "wb") as f:
            f.write(out)
    return out


def main(argv):
    if argv[:1] == ["info"] and len(argv) >= 2:
        up = argv[argv.index("--up") + 1] if "--up" in argv else "y"
        unit = float(argv[argv.index("--unit") + 1]) if "--unit" in argv else 1.0
        print(json.dumps(load(argv[1], up, unit).info(), indent=1))
        return
    if argv[:1] == ["selftest"]:
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "editor"))
        import test_s3dx
        import unittest
        unittest.main(module=test_s3dx, argv=["x"], exit=False)
        return
    sys.exit(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
