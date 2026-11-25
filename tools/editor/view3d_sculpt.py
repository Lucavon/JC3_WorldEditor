"""S3D-V: the 3-D sculpt surface for the editor's 3D view (godot/editor/ui/view3d/view_3d_sculpt.gd runs this on a thread).

    python -E -P tools/editor/view3d_sculpt.py STROKES --build BUILD_DIR --heightmap NPY --cell X Z --out DIR

Replays the op log (STROKES, the layer's strokes.jsonl or the editor's unsaved copy) in the sculpt kernel (crates/sculpt3d through
tools/re/native_sculpt3d.py) and meshes every LOD 9 patch (512 m) that has sculpted 32 m chunks with the build's own mesher
(Volume.preview = s3d_patch_preview = jc3_mesher::patch_mesh, the one mesher of build/s3d/board/b-k-eng-one-mesher.md), over the build's
ground and mesh values (terrain_sculpt3d.preview -> DIR/preview.json, made once per build). A build without a saved terrain pass
(older than LT-5) falls back to the bake's ground grid (terrain_sculpt3d.ground over --heightmap / --cell) and the kernel's default values.
The preview is the WHOLE patch, ground included: the 3D view hides its own ground there. Writes to DIR:
    index.json      {"patches": [{"x0", "z0", "file", "verts", "tris"}], "chunks": [[cx, cz], ...] (32 m columns of the meshed patches,
                    x0 = cx * 32), "sculpted": n chunk columns that differ from the ground, "strokes": n, "ms": mesh time}
    p_<x0>_<z0>.bin int32 verts, int32 tris, float32 pos[verts*3] (world, y with sea at 1024), float32 nrm[verts*3], uint32 idx[tris*3]
                    (counter-clockwise from outside, as the kernel's quads)
Nothing here meshes or samples by itself: the kernel does (the Rust-only rule). Normals: the area-weighted mean of the faces at a vertex
(the preview has none; this is glue arithmetic over the kernel's faces).
"""
import json
import os
import sys
import time

os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")  # docs/memories/jc3-hardware-floor.md

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "re"))

PATCH = 512
CHUNK = 32
LOD = 9


def _preview_spec(build, out):
    """out/preview.json for the build (made again when the build's terrain pass is newer), or None when the build saved no pass."""
    import lt_ground
    import terrain_sculpt3d as ts
    if not build or lt_ground.pass_argv(build, LOD) is None:
        return None
    path = os.path.join(out, "preview.json")
    d = os.path.join(build, "work", "terrain")
    newest = max(os.path.getmtime(os.path.join(d, n)) for n in os.listdir(d) if n.startswith("gen_"))
    hm = os.path.join(build, "work", "heightmap", "heightmap.npy")
    if os.path.exists(hm):
        newest = max(newest, os.path.getmtime(hm))
    if not os.path.exists(path) or os.path.getmtime(path) < newest:
        ts.preview(build, out)
    return path


def _world(build):
    """Sets worldlayout to the layout the build ran with (the patch ids of the preview are in that frame)."""
    import lt_ground
    import worldlayout
    argv = lt_ground.pass_argv(build, LOD) if build else None
    w = lt_ground.run_world(argv) if argv else os.environ.get("JC3_WORLD", "")
    if w != worldlayout.env():
        worldlayout.from_env(w)
    return worldlayout


def triangles(quads):
    """The kernel's quads (corners 00, 10, 01, 11, outward) as triangles (q0, q2, q3) + (q0, q3, q1): uint32 (2m, 3)."""
    q = np.asarray(quads, np.uint32).reshape(-1, 4)
    return np.concatenate([q[:, [0, 2, 3]], q[:, [0, 3, 1]]])


def vertex_normals(pos, tris):
    """Area-weighted mean of the face normals at each vertex (unit; up where a vertex has no face)."""
    p = np.asarray(pos, np.float64)
    a, b, c = p[tris[:, 0]], p[tris[:, 1]], p[tris[:, 2]]
    fn = np.cross(b - a, c - a)
    n = np.zeros_like(p)
    for k in range(3):
        np.add.at(n, tris[:, k], fn)
    ln = np.linalg.norm(n, axis=1)
    n[ln == 0] = (0.0, 1.0, 0.0)
    ln[ln == 0] = 1.0
    return n / ln[:, None]


def main(argv):
    opts, pos, it = {"--build": "", "--heightmap": "", "--cell": None, "--out": ""}, [], iter(argv)
    for a in it:
        if a == "--cell":
            opts[a] = (next(it), next(it))
        elif a in opts:
            opts[a] = next(it)
        else:
            pos.append(a)
    if len(pos) != 1 or not opts["--out"] or not (opts["--build"] or (opts["--heightmap"] and opts["--cell"])):
        sys.exit(__doc__)
    import terrain_sculpt3d as ts
    import native_sculpt3d as ns

    out = opts["--out"]
    os.makedirs(out, exist_ok=True)
    for f in os.listdir(out):
        if f.startswith("p_") and f.endswith(".bin"):
            os.remove(os.path.join(out, f))
    text = ts.load(pos[0])
    recs = ts.strokes(text)
    index = {"patches": [], "chunks": [], "sculpted": 0, "strokes": len(recs), "ms": 0}
    if recs:
        spec = _preview_spec(opts["--build"], out)
        wl = _world(opts["--build"])
        vs = float(recs[0].get("vs", ts.VS))
        with ns.Volume(vs) as vol:
            mesh_opts = None
            if spec:
                mesh_opts = vol.preview_load(spec)
            else:
                H = ts._heightfield(opts)
                raw = os.path.join(out, "ground.raw")
                _, cols, rows, x0, z0, step, north_up, key = ts.ground(H, raw, 2.0)
                vol.ground_grid(np.fromfile(raw, "<f4").reshape(rows, cols), x0, z0, step, bool(north_up), key)
            vol.replay(text)
            chunks = vol.sculpted_chunks()
            index["sculpted"] = len(chunks)
            patches = sorted({wl.patch_of(cx * CHUNK + CHUNK / 2, cz * CHUNK + CHUNK / 2, PATCH) for cx, cz in chunks})
            per = PATCH // CHUNK
            t0 = time.perf_counter()
            for px, pz in patches:
                ox, oz = wl.patch_origin(px, pz, PATCH)
                p = vol.preview(LOD, px, pz, ox, oz, opts=mesh_opts)
                tris = triangles(p["quads"])
                nv, nt = len(p["pos"]), len(tris)
                name = "p_%d_%d.bin" % (ox, oz)
                with open(os.path.join(out, name), "wb") as f:
                    f.write(np.array([nv, nt], "<i4").tobytes())
                    f.write(np.asarray(p["pos"], "<f4").tobytes())
                    f.write(np.asarray(vertex_normals(p["pos"], tris), "<f4").tobytes())
                    f.write(np.asarray(tris, "<u4").tobytes())
                index["patches"].append({"x0": ox, "z0": oz, "file": name, "verts": nv, "tris": nt})
                cx0, cz0 = int(ox) // CHUNK, int(oz) // CHUNK
                index["chunks"] += [[cx0 + i, cz0 + j] for j in range(per) for i in range(per)]
            index["ms"] = round((time.perf_counter() - t0) * 1000.0, 1)
    tmp = os.path.join(out, "index.json.tmp")
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        json.dump(index, f)
    os.replace(tmp, os.path.join(out, "index.json"))
    print("view3d sculpt: %d strokes, %d sculpted chunks, %d patches, %s ms" % (len(recs), index["sculpted"], len(index["patches"]), index["ms"]))


if __name__ == "__main__":
    main(sys.argv[1:])
