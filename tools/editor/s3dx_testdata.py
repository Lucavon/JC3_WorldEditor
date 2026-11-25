"""Small test models for the Blender import (S3D-X), written with plain Python: no Blender needed.

    rock_mesh()                 closed noisy sphere (V, F, N, UV), ~2,000 triangles, UV = lat/long with a seam
    checker_png(size)           a texture whose four quadrants differ and whose top-left carries an "F" mark (orientation test)
    write_gltf(path, glb=True)  rock (interleaved vertex buffer, byteStride 32, textured) + a red cube on a rotated, scaled node
                                + a mirrored cube; the same data as .glb (embedded image) or .gltf + .bin (external image)
    write_obj(path)             the cube as quads with negative indices, an .mtl with a textured and a flat material
    big_grid(n)                 an n x n vertex grid (the 65,535 vertex block limit)
"""
import io
import json
import os
import struct

import numpy as np


def icosphere(sub=3):
    t = (1 + 5 ** 0.5) / 2
    V = [(-1, t, 0), (1, t, 0), (-1, -t, 0), (1, -t, 0), (0, -1, t), (0, 1, t), (0, -1, -t), (0, 1, -t), (t, 0, -1), (t, 0, 1), (-t, 0, -1), (-t, 0, 1)]
    F = [(0, 11, 5), (0, 5, 1), (0, 1, 7), (0, 7, 10), (0, 10, 11), (1, 5, 9), (5, 11, 4), (11, 10, 2), (10, 7, 6), (7, 1, 8), (3, 9, 4), (3, 4, 2),
         (3, 2, 6), (3, 6, 8), (3, 8, 9), (4, 9, 5), (2, 4, 11), (6, 2, 10), (8, 6, 7), (9, 8, 1)]
    V = [np.array(v, float) / np.linalg.norm(v) for v in V]
    for _ in range(sub):
        cache, F2 = {}, []

        def mid(a, b):
            k = (min(a, b), max(a, b))
            if k not in cache:
                m = (V[a] + V[b]) / 2
                V.append(m / np.linalg.norm(m))
                cache[k] = len(V) - 1
            return cache[k]
        for a, b, c in F:
            ab, bc, ca = mid(a, b), mid(b, c), mid(c, a)
            F2 += [(a, ab, ca), (b, bc, ab), (c, ca, bc), (ab, bc, ca)]
        F = F2
    return np.array(V), np.array(F, np.int64)


def rock_mesh(sub=3, seed=3, radius=1.5):
    """Closed rock: icosphere with value noise; counter-clockwise from outside. UV: longitude / latitude per vertex (a seam where the
    longitude wraps: the triangles across it are split into separate vertices, as a DCC would)."""
    V, F = icosphere(sub)
    rng = np.random.default_rng(seed)
    k = rng.normal(size=(6, 3))
    ph = rng.uniform(0, 6.28, 6)
    d = sum(0.12 / (i + 1) * np.sin(V @ (k[i] * (2 + i)) + ph[i]) for i in range(6))
    V = V * (radius * (1 + d))[:, None]
    V[:, 1] += radius * 0.9                                   # sits on y = 0
    Vc = V.copy()
    Vc[:, 1] -= radius * 0.9
    u = (np.arctan2(Vc[:, 2], Vc[:, 0]) / (2 * np.pi)) % 1.0
    v = 0.5 - np.arcsin(np.clip(Vc[:, 1] / np.linalg.norm(Vc, axis=1), -1, 1)) / np.pi
    # split the seam: a triangle whose u spans > 0.5 gets its low-u corners moved up by 1 (own vertices)
    Vn, Un, Vv, Fn, cache = [], [], [], [], {}
    for tri in F:
        us = u[tri].copy()
        if us.max() - us.min() > 0.5:
            us[us < 0.5] += 1.0
        row = []
        for j, vi in enumerate(tri):
            key = (int(vi), round(float(us[j]), 6))
            if key not in cache:
                cache[key] = len(Vn)
                Vn.append(V[vi])
                Un.append(us[j])
                Vv.append(v[vi])
            row.append(cache[key])
        Fn.append(row)
    V2, F2 = np.array(Vn), np.array(Fn, np.int64)
    UV = np.stack([np.array(Un), np.array(Vv)], 1)
    a, b, c = (V2[F2[:, i]] for i in range(3))
    fn = np.cross(b - a, c - a)
    N = np.zeros_like(V2)
    for i in range(3):
        np.add.at(N, F2[:, i], fn)
    N /= np.maximum(np.linalg.norm(N, axis=1), 1e-30)[:, None]
    return V2, F2, N, UV


def cube(size=1.0):
    h = size / 2
    P = np.array([(-h, 0, -h), (h, 0, -h), (h, 0, h), (-h, 0, h), (-h, size, -h), (h, size, -h), (h, size, h), (-h, size, h)], float)
    quads = [(0, 1, 2, 3), (4, 7, 6, 5), (0, 4, 5, 1), (1, 5, 6, 2), (2, 6, 7, 3), (3, 7, 4, 0)]   # outward (bottom, top, ...)
    return P, quads


def checker_png(size=64):
    from PIL import Image, ImageDraw
    im = Image.new("RGB", (size, size))
    d = ImageDraw.Draw(im)
    h = size // 2
    for (x, y, col) in [(0, 0, (230, 40, 40)), (h, 0, (40, 200, 60)), (0, h, (40, 80, 230)), (h, h, (240, 220, 40))]:
        d.rectangle([x, y, x + h - 1, y + h - 1], fill=col)
    for i in range(0, size, 8):                                        # a fine grid so the texture is not flat
        d.line([(i, 0), (i, size)], fill=(0, 0, 0))
        d.line([(0, i), (size, i)], fill=(0, 0, 0))
    d.rectangle([2, 2, size // 4, size // 4], fill=(255, 255, 255))        # the mark in the top-left corner of the image
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue()


def _w(path, data, mode="wb"):
    with open(path, mode) as f:
        f.write(data)


def _pad(b, ch=b"\0"):
    return b + ch * (-len(b) % 4)


def write_gltf(path, glb=True):
    """Rock + cube (rotated 30 degrees about Y, scale 2 on a node with a parent translation) + a mirrored cube (scale x = -1)."""
    V, F, N, UV = rock_mesh()
    png = checker_png()
    bin_ = bytearray()
    views, accs = [], []

    def view(data, stride=None, target=None):
        while len(bin_) % 4:
            bin_.append(0)
        v = {"buffer": 0, "byteOffset": len(bin_), "byteLength": len(data)}
        if stride:
            v["byteStride"] = stride
        if target:
            v["target"] = target
        bin_.extend(data)
        views.append(v)
        return len(views) - 1

    inter = np.zeros(len(V), [("p", "<f4", 3), ("n", "<f4", 3), ("t", "<f4", 2)])
    inter["p"], inter["n"], inter["t"] = V, N, UV
    vi = view(inter.tobytes(), 32, 34962)
    accs += [{"bufferView": vi, "byteOffset": 0, "componentType": 5126, "count": len(V), "type": "VEC3", "min": V.min(0).tolist(), "max": V.max(0).tolist()},
             {"bufferView": vi, "byteOffset": 12, "componentType": 5126, "count": len(V), "type": "VEC3"},
             {"bufferView": vi, "byteOffset": 24, "componentType": 5126, "count": len(V), "type": "VEC2"}]
    # indices as u16 when they fit (a DCC does), the cube as u8 normalized-free
    ii = view(F.astype("<u2").reshape(-1).tobytes(), None, 34963)
    accs.append({"bufferView": ii, "componentType": 5123, "count": F.size, "type": "SCALAR"})
    P, quads = cube(1.0)
    tris = np.array([(q[0], q[1], q[2]) for q in quads] + [(q[0], q[2], q[3]) for q in quads], np.uint8)
    cp = view(P.astype("<f4").tobytes(), None, 34962)
    accs.append({"bufferView": cp, "componentType": 5126, "count": 8, "type": "VEC3", "min": P.min(0).tolist(), "max": P.max(0).tolist()})
    ci = view(tris.reshape(-1).tobytes(), None, 34963)
    accs.append({"bufferView": ci, "componentType": 5121, "count": tris.size, "type": "SCALAR"})
    img = {"mimeType": "image/png", "name": "checker"}
    if glb:
        img["bufferView"] = view(png)
    else:
        img["uri"] = "checker.png"
        _w(os.path.join(os.path.dirname(path), "checker.png"), png)
    c, s = np.cos(np.radians(15)), np.sin(np.radians(15))            # 30 degrees about Y as a quaternion
    g = {"asset": {"version": "2.0"}, "scene": 0, "scenes": [{"nodes": [0, 1, 3]}],
         "nodes": [{"name": "rock", "mesh": 0},
                   {"name": "parent", "translation": [6, 0, 0], "children": [2]},
                   {"name": "cube_a", "mesh": 1, "rotation": [0, float(s), 0, float(c)], "scale": [2, 2, 2]},
                   {"name": "cube_mirror", "mesh": 1, "translation": [-6, 0, 0], "scale": [-1, 1, 1]}],
         "meshes": [{"name": "rock", "primitives": [{"attributes": {"POSITION": 0, "NORMAL": 1, "TEXCOORD_0": 2}, "indices": 3, "material": 0}]},
                    {"name": "cube", "primitives": [{"attributes": {"POSITION": 4}, "indices": 5, "material": 1}]}],
         "materials": [{"name": "checker_mat", "pbrMetallicRoughness": {"baseColorTexture": {"index": 0}, "baseColorFactor": [1, 1, 1, 1]}},
                       {"name": "red_mat", "pbrMetallicRoughness": {"baseColorFactor": [0.8, 0.05, 0.05, 1.0]}, "doubleSided": True}],
         "textures": [{"source": 0}], "images": [img], "accessors": accs, "bufferViews": views}
    if glb:
        g["buffers"] = [{"byteLength": len(bin_)}]
        js = _pad(json.dumps(g).encode(), b" ")
        b = _pad(bytes(bin_))
        data = struct.pack("<III", 0x46546C67, 2, 12 + 8 + len(js) + 8 + len(b)) + struct.pack("<II", len(js), 0x4E4F534A) + js \
            + struct.pack("<II", len(b), 0x004E4942) + b
        _w(path, data)
    else:
        binp = os.path.splitext(path)[0] + ".bin"
        _w(binp, bytes(bin_))
        g["buffers"] = [{"byteLength": len(bin_), "uri": os.path.basename(binp)}]
        _w(path, json.dumps(g), "w")
    return {"rock_tris": len(F), "rock_verts": len(V)}


def write_obj(path):
    """The unit cube as 6 quads (negative indices), two materials, a texture; Z up like Blender's default OBJ export."""
    d = os.path.dirname(path)
    _w(os.path.join(d, "checker.png"), checker_png())
    base = os.path.splitext(os.path.basename(path))[0]
    _w(os.path.join(d, base + ".mtl"), "newmtl wood\nKd 0.5 0.5 0.5\nmap_Kd -s 1 1 1 checker.png\nnewmtl paint\nKd 0.1 0.6 0.2\n", "w")
    h = 0.5
    # Blender space: x right, y forward, z up: a cube standing on z = 0
    P = [(-h, -h, 0), (h, -h, 0), (h, h, 0), (-h, h, 0), (-h, -h, 1), (h, -h, 1), (h, h, 1), (-h, h, 1)]
    quads = [(1, 4, 3, 2), (5, 6, 7, 8), (1, 2, 6, 5), (2, 3, 7, 6), (3, 4, 8, 7), (4, 1, 5, 8)]       # ccw from outside, 1 based
    lines = ["mtllib %s.mtl" % base]
    lines += ["v %g %g %g" % p for p in P]
    lines += ["vt 0 0", "vt 1 0", "vt 1 1", "vt 0 1"]
    lines += ["vn 0 0 -1", "vn 0 0 1", "vn 0 -1 0", "vn 1 0 0", "vn 0 1 0", "vn -1 0 0"]
    lines.append("usemtl wood")
    for k, q in enumerate(quads[:3]):
        lines.append("f " + " ".join("%d/%d/%d" % (v - 8 - 1, j + 1 - 4 - 1, k + 1 - 6 - 1) for j, v in enumerate(q)))   # negative indices
    lines.append("usemtl paint")
    for k, q in enumerate(quads[3:], 3):
        lines.append("f " + " ".join("%d//%d" % (v, k + 1) for v in q))
    _w(path, "\n".join(lines) + "\n", "w")


def big_grid(n=300):
    """n x n vertices (n * n > 65,535 for n >= 257), flat, counter-clockwise from above (+Y)."""
    x, z = np.meshgrid(np.arange(n, dtype=float), np.arange(n, dtype=float))
    V = np.stack([x.ravel(), np.sin(x.ravel() * 0.2) * np.cos(z.ravel() * 0.2), z.ravel()], 1)
    i = (np.arange(n - 1)[:, None] * n + np.arange(n - 1)[None, :]).ravel()
    F = np.concatenate([np.stack([i, i + n, i + 1], 1), np.stack([i + 1, i + n, i + n + 1], 1)])
    return V, F


if __name__ == "__main__":
    import sys
    out = sys.argv[1] if len(sys.argv) > 1 else "."
    os.makedirs(out, exist_ok=True)
    print(write_gltf(os.path.join(out, "rock_test.glb")))
    write_obj(os.path.join(out, "crate_test.obj"))
