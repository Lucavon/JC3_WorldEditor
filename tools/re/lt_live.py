"""LT-1: the live terrain math worker (docs/research/LT_live_terrain.md §6.1, §6.1a, §7).

Turns a sculpt delta (height change in world metres, one 256 x 256 raster per 512 m LOD 9 tile, 2 m texel) into one LTP1 payload per
touched LOD 9 patch: the arrays the game must hold after the edit (terrain_gen_vanilla.edit_arrays, the build's own math) plus the
CRC-32 of the arrays as the game holds them now. No game, no files written except the payloads.

Usage (from workspace/):
  python tools/re/lt_live.py dab X Z RADIUS HEIGHT --out DIR [--root DIR ...] [--stroke N] [--no-collision]
      one gaussian raise (sigma = RADIUS m, cut at 4 sigma) -> DIR/ltp1_LL_PX_PZ_STROKE.bin per touched LOD 9 patch
  python tools/re/lt_live.py serve [--root DIR ...] [--no-collision]
      resident worker, one JSON object per line on stdin, one reply line on stdout:
        {"op": "delta", "stroke": N, "out": DIR, "mode": "set"|"add", "tiles": [{"x": PX, "z": PZ, "npy": "f.npy"} | {..., "b64": "..."}]}
            tile = float32 (256, 256) [row = z, column = x], metres; node (i, j) is the world point (ox + 2 i, oz + 2 j) of the tile's
            south-west corner; "set" (default) replaces the tile's TOTAL delta against the file, "add" adds to it. Patches whose
            3 x 3 neighbourhood changed are recomputed; the reply lists the payload files (or why one was not made).
            LT-4: a tile may carry "base_b64" (the sculpt as it was when the game's file was built) next to "b64" (the sculpt now): the
            delta is then b64 - base_b64, computed here (numpy) instead of in the editor. Every tile is stored as the TOTAL delta.
        {"op": "paint", "stroke": N, "out": DIR, "build": BUILD_DIR, "layer_dir": D, "origin": [x0, z0], "cells": [nx, nz],
         "layers": [[paint layer id, props], ...], "rects": [[x0, z0, x1, z1], ...], "patches": [[PX, PZ], ...]}
            LT-5: the LOD 9 ground material of every patch the rects (world, the dabs since the last request) reach, plus the patches
            named, with the paint tiles in D/paint/<id>/<i>_<j>.png (lt_ground.py: the build's math, BUILD_DIR's saved LOD 9 pass);
            one material-only payload (`material_duplex`, no bbox) per changed patch; reply like `delta`. With "warm": true nothing is made
            for the game: the patches named get the whole map a stroke on them starts from (seconds, once per patch), before the stroke.
        {"op": "roads", "stroke": N, "out": DIR, "build": BUILD_DIR, "layer": ID, "preview": bool, "changed": [entity ids],
         "entities": [the layer's road / rail entities as the editor holds them], "sculpt3d": PATH (optional: the layer's 3D sculpt log as
         the editor holds it; a terrain-following road through a sculpted tunnel follows the bore floor, sculpt3d_surface; absent = the saved log),
         "heights": [entity ids] (optional: the roads whose points the game shows)}
            RL-3 (docs/research/RL_roads_live.md §3.5a): the edited roads live. Preview: the changed road objects only (an RLP1 piece file for
            `rl set`). Final: also the ground: the corridor bake of the windows the old and the new corridors reach, from pads.npy + the live
            sculpt, composed into the TOTAL tiles (bake - heightmap.npy; the plain sculpt delta where no corridor reaches) -> LTP1 payloads,
            and the road rules of every road the edit can change (road_rules.affected, the settle's rule: review #6) as road_check rows.
            Reply {"ok", "stroke", "pieces": PATH | null, "payloads": [as delta's "patches"], "skipped", "issues", "checked": [the roads
            whose rows the editor replaces: one the edit fixed sends none] (final ops), "later": null | what of a live edit only the settle makes (a new junction), "settle": null | why the edit waits for the settle
            build, "ms"}. RL-9 (build/rl9/contract.md): the junction models at the nodes the edit reaches follow in the same piece file
            ("junctions": junction_place.live_entries of the binding's curves vs the edit, addressed by the installed object's id; only
            those the game does not hold already); the arms of a junction that would appear keep their installed fade; the reply's
            "sent_junctions" [{oid, name, show}] and "junctions_settle" [{pos, why}] (those that cannot follow live). The first op binds the build
            (BUILD_DIR/manifest.json names the project): the curve set and its corridor members (the spatial index) are read then; a new
            install (heightmap.npy changed) or `reset` with "tiles" binds again. The editor sends `lt apply` for every payload, then `rl set`.
            While a layer is bound, `delta` composes its tiles the same way (a sculpt stroke over a road keeps the bed the bake's); when
            that binding cannot be made (the binding rules below), the delta reply says why in "settle" (review #9: the stroke's tiles
            are the plain sculpt; the road beds there wait for the settle).
            "warm": true (a road selected): binds and replies "warm": [[PX, PZ], ...], the LOD 9 patches along the `changed` roads, for
            the `warm` op (one per request), and edits nothing; it also plans the binding's junctions at those roads' nodes now
            ("warm_junctions": roads planned; RL-9: the first final op of the road does not wait for them). Every reply carries "beds": true when the floors
            of roads on sculpted ground are others than the finished patches have (no payload brings them), and "material_pending": true when a final op moved a
            corridor whose material no `roads_material` op has made yet (RL-4).
            Every reply (previews, "warm", an edit that waits for the settle) also has "heights": where the terrain-following roads named in the
            request's "heights" lie, {id: {"at": [[x, z] of its points as sent], "y": [their world heights], "via": [the road's own world points
            between two of them, per segment]}} (LiveRoads.heights): the game's handles stand there, not at the height the document keeps.
        {"op": "roads_release" [, "bind": {"build": BUILD_DIR, "layer": ID}]}
            RL-3 / RL-8: close every map of the build's files (the bound layer's pads.npy / heightmap.npy, the LOD 9 run's height field and
            the native patch worker holding it): Windows refuses to replace a mapped file, so the editor sends it before every build.
            "bind" (a settle's build): bind that road layer first if it is not bound (the build removes manifest.json, and only a binding made
            before it answers road edits that cancel the settle, decision #4); its reply then has "bound": null or why it could not.
            Reply {"ok", "released": [paths that were mapped]}. From then on the worker opens no file of the build or the dropzone (the
            build replaces the first, the install the second) until `roads_rebind` or `reset`: `roads` / `roads_material` / `roads_graph`
            answer "settle": RELEASED (and "released": true) and keep their pending work, `delta` / `paint` / `resend` / `warm` answer
            {"ok": false, "error": RELEASED, "settle": RELEASED, "released": true} and store nothing (the editor sends them again).
            The sculpt tiles, the live curve set, the live corridors and the decoded graph stay. It also pins the installed heightmap
            (Worker.held_heightmap) while the folder still is that build: the material and veg runs read it after a cancelled build.
        {"op": "roads_rebind"}
            review #1: the build job chain ended (built, installed, failed or cancelled): ops may open the files again. Maps nothing itself;
            the next op binds by the binding rules below. Reply {"ok"}.
            Binding rules (review #5, rl5 §8.4): the worker binds only the build the game holds: the build's manifest hash
            (mergeinstall.build_hash) is special-mods/<project>/mod.json's build_hash and the project is in the installed profile (the
            merger's layout of the first --root), or the first --root is that build's own out/ folder. A build without manifest.json (a
            build running or failed) or one the game does not hold answers "settle" with the reason. The TOTAL tiles are against the
            files the game holds: when the bound project's installed build changed (an install), the worker forgets them (`reset` with
            "tiles") instead of composing them again (the install holds that sculpt); the editor sends what differs from its new
            baseline.
        {"op": "roads_held", "build": BUILD_DIR, "status": <the `rl status` reply, no OIDs>}
            R2a (RL doc §3.1, build/rl47/fix_plan2.md): after the settle's build, before its `build.py plan`: which roads location files
            of the new build the game already shows exactly (the file it loaded with the pieces this binding sent, confirmed by the DLL's
            registry), so the plan skips their `reload locations` (`--live PATH=SHA1`, "unless" as the road graph). Reply {"ok", "live":
            {game path: sha1}, "reload": {game path: why}, "ms"}; any doubt reloads. Allowed while released: it reads the new build's and
            the game's .nl files whole and maps nothing (the editor sends it between the build and the plan, when nothing writes them).
        {"op": "roads_graph", "stroke": N, "out": DIR [, "warm": true]}
            RL-7: the live road graph: the global/roadgraph.roadgraphc the game loaded (the first --root's: the dropzone, so the merged file
            on a profile that merges road graphs, review #2; decoded on the first call, then kept) with the edges of the
            roads moved since the last call rewritten in place (r6_build.graph_update: the bytes a full graph write of the live network
            gives), written to DIR/roadgraph_<stroke>_<n>.roadgraphc. Reply {"ok", "stroke", "graph": PATH | null, "sha1", "edges",
            "nodes_moved", "samples", "settle": null | why the graph waits for the settle, "ms"}. Every `roads` reply carries "graph":
            "reload" (a graph node moved: a cut point, an insert / extend shifting the cuts, a junction: send `roads_graph`, then load
            it in the game), "settle" (only lengths / samples / RoadInfos changed: the settle's graph) or null; a final reply also
            "graph_node_moved" (this op's own edit). "warm": true decodes the installed graph now (2.7 s on Europe, once per bind) and
            writes nothing: the editor sends it while idle after a road layer is bound, so the first release does not wait for it.
        {"op": "roads_material", "stroke": N, "out": DIR}
            RL-4: the ground material of the LOD 9 patches the moved corridors reach (old and new: asphalt, bare bed, clearing), with the
            build's LOD 9 run on the build's sites.json with the live corridors in place of theirs (lt_ground.py) and the live paint; one
            material-only payload per changed patch, reply like `paint` + "ms". The editor sends it after a final `roads` reply with
            "material_pending", `lt apply` per payload, then `world vegx 4` (near vegetation re-samples the ground).
        {"op": "roads_veg", "stroke": N, "out": DIR [, "stale": [[STREAM_LOD, TX, TZ, TILE_LOD], ...]]}
            RL-10 (build/rl10/plan.md): the baked trees, ridge trees and small plants the live corridors clear, by the build's own rule
            (lt_ground.veg_blocks), against the files the game loaded (decoded once per file, re-read when it changes): one VEG1 payload
            DIR/veg_<stroke>.json for `veg set` with every block whose removal set changed since the last payload (an empty set = the
            file's list back). The editor sends it after the material round (`roads_material`, `lt apply`), then `veg set PATH`, then
            `world vegx 4`. "stale": blocks `veg set` refused with `stale base`: their files are read again and they are sent again.
            Reply {"ok", "stroke", "payload": PATH | null (nothing changed), "blocks", "restored" (blocks given their file's list back),
            "removed" (instances cleared in blocks the game applied), "pending" / "pending_removed" (blocks sent and not applied yet, their
            instances), "kept" (blocks the DLL keeps for their stream-in), "rest_at_settle" (a corridor the build cleared moved: what it
            cleared comes back with the settle's files), "skipped": [{tile, why}], "ms"}.
        {"op": "veg_ack", "blocks": [{"stream_lod": L, "tile": [TX, TZ, TILE_LOD], "layer": HEX, "result": "applied"|"kept"|"refused",
         "why": "..."}]}
            RL-10: the game's answer to `veg set` per block (the editor maps the DLL's reply): applied (a restore's record goes), kept (the
            DLL applies it at its stream-in: pending, not sent again), refused (owed: the next `roads_veg` sends what the game lacks again,
            whatever was sent before; "stale base" re-reads the file). Reply {"ok", "acked": {"applied", "kept", "owed", "unknown"}}
            + the counts.
        {"op": "ack", "x": PX, "z": PZ, "ok": true|false}   the DLL's answer for a patch (false: the game holds the file's arrays again)
        {"op": "ack", "oids": [OID, ...], "ok": false}      review #3: the game does not hold these road pieces (`rl set` timed out or
                                                             refused them; OID = the "oid" of a roads reply's "sent"): the next `roads` op
                                                             sends them again (their roads are included even when they did not move).
                                                             Reply {"ok", "unsure": n}.
        {"op": "resend", "stroke": N, "out": DIR, "patches": [{"x": PX, "z": PZ}, ...]}
            LT-4: payloads again for these patches from the tiles already stored (after `ack false`: no tiles over the pipe); same reply
            as `delta`.
        {"op": "reset", "x": PX, "z": PZ}                    forget the installed state of a patch (or all), the next payload is vs the file;
                                                             "tiles": true also forgets the stored deltas (the file was rebuilt with them)
        {"op": "warm", "patches": [[PX, PZ], ...]}           decode the patches and build their ground model and texel enumeration now, so the
                                                             first click on them is as fast as the next ones (the editor asks while idle)
        {"op": "s3d_ground", "ground": {"path", "cols", "rows", "x0", "z0", "step", "north_up"} | null [, "held": [[PX, PZ], ...]] [, "out": DIR, "stroke": N]}
            s3d-live-terrain (docs/sculpt3d.md "Live terrain on sculpted patches"): the base ground of the game's sculpt kernel (the "ground"
            block of the preview.json it loaded; null = it has none) and the LOD 9 patches its 3D sculpt shows. While a ground is set, every
            reply that lists payloads (`delta`, `resend`, `roads`) also carries "s3d_regions": [{"path", "cols", "rows", "x0", "z0", "step",
            "key"}, ...] (empty without a ground): the base ground + the TOTAL tiles over the candidate patches, on the base ground's
            samples (raw f32, row 0 = minimum z), for `s3d ground_region` (sent before the payloads, in order); a held patch gets no array
            payload (skipped "held by the 3D sculpt"): the game meshes it from the kernel. Reply {"ok", "ground": bool, "held": n,
            "s3d_regions"}: with "out", the regions of the TOTAL tiles already stored (the kernel's ground was just set to the build's).
            "key" of a region is a decimal string (a u64).
        {"op": "s3d_held", "held": [[PX, PZ], ...]}            the patches the 3D sculpt shows now (each `s3d ground_region` reply names them)
        {"op": "info"} / {"op": "quit"}
  python tools/re/lt_live.py info FILE.bin     print the JSON header of a payload

The base is the file the game loaded: a copy under --root (default ../dropzone), else the vanilla archive copy (build/assets.db).
Decoded patches, their delta-independent tables and the old-ground model are cached per patch (re-read when the file changes).
The deltas are TOTALS against that file; `base` of a payload is what the game holds now (the file's arrays at first, then the last
payload's arrays: the worker assumes an applied payload until it hears `ack false`).
"""
import argparse
import base64
import contextlib
import copy
import io
import json
import os
import struct
import sys
import time
import warnings
import zlib

# One OpenBLAS thread, set before numpy loads: OpenBLAS commits about 32 MB per thread at import, so a resident worker on a 32-thread PC
# would hold about 1 GB of commit for nothing (build/reports/friend-oom.md). Nothing here uses BLAS (element-wise numpy only). The editor
# (boot.gd) sets it too; a value the user set stays.
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
import numpy as np  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import terrain_gen_vanilla as tgv  # noqa: E402
import lt_ground  # noqa: E402
import terrain_sites  # noqa: E402

WS = os.path.normpath(os.path.join(HERE, "..", ".."))
DROPZONE = os.path.normpath(os.path.join(WS, "..", "dropzone"))
LOD = 9
TILE = 256                  # nodes per tile side (2 m texel, 512 m)
STEP = 2.0
PAD = 8                     # nodes of neighbour data round a patch (16 m: slope probes, Newton slides, border texels)
ARRAYS = ("positions", "displacement", "quad_infos", "primitives", "cull_buckets")
MATERIAL = "material_duplex"  # LT-5: the LOD 9 ground material (u32 duplex map, lt_ground.py); sent alone by the `paint` op
TREE = "collision_tree"     # LT-3: tree domain + root AABB + nodes of the refitted collision tree (terrain_physics.tree_bytes; not with --no-collision)
MAGIC = b"LTP1"
RELEASED = "a build is replacing the ground files: send it again after the build"   # review #1 (`roads_release` .. `roads_rebind`)


def crc(b):
    return "%08x" % (zlib.crc32(b) & 0xFFFFFFFF)


# ---------------------------------------------------------------- the edit as terrain_gen_vanilla sees it

class Ground:
    """Bilinear old ground (world Y) from a patch's own displaced texels binned to a 2 m grid, `PAD` nodes beyond its box (filled from
    the edge by diffusion). G in edit_arrays' Newton step: only differences of G matter (the slide of a texel along its direction)."""

    def __init__(self, dec):
        ox, oz, size = tgv.patch_box(dec.lod, dec.px, dec.pz)
        m = dec.mesh
        s = m.surface(m.texels())
        n = int(size / STEP) + 1 + 2 * 32
        self.x0, self.z0, self.n = ox - 32 * STEP, oz - 32 * STEP, n
        c = np.rint((s[:, 0] + ox - self.x0) / STEP).astype(np.int64)
        r = np.rint((s[:, 2] + oz - self.z0) / STEP).astype(np.int64)
        ok = (c >= 0) & (c < n) & (r >= 0) & (r < n)
        acc = np.zeros(n * n)
        cnt = np.zeros(n * n)
        np.add.at(acc, r[ok] * n + c[ok], s[ok, 1])
        np.add.at(cnt, r[ok] * n + c[ok], 1)
        g = np.where(cnt > 0, acc / np.maximum(cnt, 1), np.nan).reshape(n, n)
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", RuntimeWarning)
            for _ in range(64):
                hole = np.isnan(g)
                if not hole.any():
                    break
                p = np.pad(g, 1, constant_values=np.nan)
                nb = np.stack([p[:-2, 1:-1], p[2:, 1:-1], p[1:-1, :-2], p[1:-1, 2:]])
                g = np.where(hole, np.nanmean(nb, 0), g)
        self.g = np.nan_to_num(g, nan=float(np.nanmean(g)))

    def seabed(self, x, z):
        u = np.clip((np.asarray(x, float) - self.x0) / STEP, 0, self.n - 1.001)
        v = np.clip((np.asarray(z, float) - self.z0) / STEP, 0, self.n - 1.001)
        i, j = u.astype(np.int64), v.astype(np.int64)
        fu, fv = u - i, v - j
        g = self.g
        return (g[j, i] * (1 - fu) * (1 - fv) + g[j, i + 1] * fu * (1 - fv) + g[j + 1, i] * (1 - fu) * fv + g[j + 1, i + 1] * fu * fv)


class RasterEdit:
    """What edit_arrays asks of an edit (the Edit interface of terrain_gen_vanilla) for a delta raster of nodes (D[j, i] at
    world (x0 + STEP i, z0 + STEP j), zero outside) over an old ground."""

    paint = []
    sites = None
    s3d = None

    def __init__(self, ground, D, x0, z0):
        self.H = ground
        self.Dp = np.pad(np.asarray(D, np.float64), 1)
        self.x0, self.z0 = x0, z0

    def delta(self, x, z):
        x, z = np.asarray(x, float), np.asarray(z, float)
        ny, nx = self.Dp.shape
        u = np.clip((x - self.x0) / STEP + 1, 0, nx - 1.001)
        v = np.clip((z - self.z0) / STEP + 1, 0, ny - 1.001)
        i, j = u.astype(np.int64), v.astype(np.int64)
        fu, fv = u - i, v - j
        D = self.Dp
        d = D[j, i] * (1 - fu) * (1 - fv) + D[j, i + 1] * fu * (1 - fv) + D[j + 1, i] * (1 - fu) * fv + D[j + 1, i + 1] * fu * fv
        return np.where(np.abs(d) >= tgv.EPS, d, 0.0)

    def slope(self, x, z, e=1.0):
        g = lambda x_, z_: self.H.seabed(x_, z_) + self.delta(x_, z_)       # noqa: E731
        return (g(x + e, z) - g(x - e, z)) / (2 * e), (g(x, z + e) - g(x, z - e)) / (2 * e)

    def absolute(self, x, z):
        return None

    def cleared(self, x, z):
        return np.zeros(np.asarray(x).shape, bool)

    def sculpt_gone(self, x, y, z):
        return np.zeros(np.asarray(x).size, bool)

    def painted(self, x, z):
        x = np.asarray(x)
        return np.full(x.shape, -1, np.int64), np.zeros(x.shape, np.int64)


# ---------------------------------------------------------------- the payload

def blob_offsets(blobs):
    """Where each blob starts after the JSON of a packed file: every one on a 16-byte boundary."""
    out, off = [], 0
    for b in blobs:
        out.append(off)
        off += (len(b) + 15) & ~15
    return out


def pack(magic, meta, blobs):
    """The layout of LTP1 (§6.1a) and RLP1 (RL doc §3.5a): magic, u32 json_len, JSON (padded with spaces so the data starts 16-aligned),
    the blobs, each padded to 16 bytes. The offsets in `meta` (blob_offsets) count from the first byte after the JSON."""
    js = json.dumps(meta, separators=(",", ":")).encode()
    js += b" " * (-(8 + len(js)) % 16)
    out = bytearray(magic + struct.pack("<I", len(js)) + js)
    for b in blobs:
        out += b
        out += b"\0" * (-len(b) % 16)
    return bytes(out)


def unpack(data, magic):
    """(meta dict, the data after the JSON) of a packed file's bytes."""
    if data[:4] != magic:
        raise ValueError("not a %s file" % magic.decode())
    n = struct.unpack_from("<I", data, 4)[0]
    return json.loads(data[8:8 + n]), data[8 + n:]


def pack_payload(lod, px, pz, stroke, base, arrays, stats, extra=None):
    """LTP1 (§6.1a): "LTP1", u32 json_len, JSON, array bytes (each array starts on a 16-byte boundary, offsets count from the first
    byte after the JSON, which itself starts 16-aligned: the JSON is padded with spaces)."""
    names = [n for n in ARRAYS + (TREE, MATERIAL) if n in arrays]
    meta = {"lod": lod, "x": px, "z": pz, "stroke": stroke, "base": {n: base[n] for n in names if n in base},
            "arrays": [], "stats": stats}
    if "bbox" in arrays:                       # a material-only payload carries none (the DLL keeps the live box)
        meta["bbox"] = arrays["bbox"]
    meta.update(extra or {})
    blobs = [arrays[n] for n in names]
    for n, b, off in zip(names, blobs, blob_offsets(blobs)):
        meta["arrays"].append({"name": n, "offset": off, "size": len(b)})
    return pack(MAGIC, meta, blobs)


def read_payload(data):
    """(meta dict, {name: bytes}) of an LTP1 file's bytes."""
    meta, body = unpack(data, MAGIC)
    return meta, {a["name"]: body[a["offset"]:a["offset"] + a["size"]] for a in meta["arrays"]}


# ---------------------------------------------------------------- faster decode and texels (same values, live latency)

# The sha1 of terrain_gen_vanilla.Mesh.texels' source that FastMesh was written against (line endings normalised). Another source: FastMesh is
# not used (Mesh as it is), so an edit of texels can never make the live path differ from the build.
TEXELS_SHA = "9f3ff406cda5ce6615bcb79cbd3ce1fd082bc460"
_ENUM = ("t", "i", "j", "wa", "wb", "wc")
_fast_ok = None


def fast_mesh_ok():
    """True when Mesh.texels is the source FastMesh mirrors (checked once per process)."""
    global _fast_ok
    if _fast_ok is None:
        import hashlib
        import inspect
        src = inspect.getsource(tgv.Mesh.texels).replace("\r\n", "\n")
        _fast_ok = hashlib.sha1(src.encode()).hexdigest() == TEXELS_SHA
        if not _fast_ok:
            print("lt_live: terrain_gen_vanilla.Mesh.texels changed: the texel cache is off (update FastMesh and TEXELS_SHA)", file=sys.stderr, flush=True)
    return _fast_ok


class FastMesh(tgv.Mesh):
    """Mesh whose texel enumeration (which texels each triangle covers, their barycentric weights and order: t, i, j, wa, wb, wc) is computed once.
    It depends only on the triangles and the texture coordinates, which a height edit never changes (an edited copy, copy.copy in _edit_core, shares
    them and this cache); the points, directions and lifts (p, n, vl) are computed per call exactly as Mesh.texels does. A click costs one
    enumeration less per texels() call (about 60 % of the edit math). The cached arrays are read-only, so a caller that wrote into them would fail
    loudly instead of corrupting the cache."""

    def texels(self, lift=None):
        en = self.__dict__.get("_texel_enum")
        if en is None:
            e = tgv.Mesh.texels(self)
            tri = self.idx.reshape(len(self.idx) // 3, 3)
            vi = tri[e["t"]]
            en = {k: e[k] for k in _ENUM}
            en["vi"] = vi
            en["w3"] = np.stack([e["wa"], e["wb"], e["wc"]], -1)[..., None]
            en["pi"] = self.vpi[vi]
            for v in en.values():
                v.flags.writeable = False
            self._texel_enum = en
        e = {k: en[k] for k in _ENUM}
        vi, w3, pi = en["vi"], en["w3"], en["pi"]
        e["p"] = self._gather(en, "p", self.p2, pi)
        e["n"] = self._gather(en, "n", self.n2, pi)
        if lift is None:
            e["vl"] = np.zeros(len(e["t"]))
        else:
            # rows whose three vertices have no lift are (w * +0).sum = +0.0 (the weights sum to 1, so one product is +0 and +0 wins the sum)
            lifted = np.nonzero(lift != 0)[0]
            vl = np.zeros(len(e["t"]))
            if len(lifted):
                rows = self._rows(en, "rows_vi", vi, lifted)
                vl[rows] = (w3[rows][..., 0] * lift[vi[rows]]).sum(1)
            e["vl"] = vl
        return e

    @staticmethod
    def _rows(en, key, idx, which):
        """Entry rows whose (N, 3) index array `idx` holds any of the vertices `which` (a CSR index built once per array)."""
        csr = en.get(key)
        if csr is None:
            flat = idx.ravel()
            order = np.argsort(flat, kind="stable")
            starts = np.searchsorted(flat[order], np.arange(int(flat.max()) + 2))
            csr = en[key] = (order // 3, starts)
        rows_of, starts = csr
        which = which[which < len(starts) - 1]
        if not len(which):
            return np.zeros(0, np.int64)
        return np.unique(np.concatenate([rows_of[starts[v]:starts[v + 1]] for v in which]))

    def _gather(self, en, name, src, pi):
        """(w3 * src[pi]).sum(1), recomputing only the rows of vertices whose `src` row changed since the last call (same per-row arithmetic)."""
        w3 = en["w3"]
        last = en.get("last_" + name)
        if last is not None and last[0].shape == src.shape:
            moved = np.nonzero((last[0] != src).any(1))[0]
            out = last[1].copy()
            if len(moved):
                rows = self._rows(en, "rows_pi", pi, moved)
                out[rows] = (w3[rows] * src[pi[rows]]).sum(1)
        else:
            out = (w3 * src[pi]).sum(1)
        en["last_" + name] = (src.copy(), out.copy())
        return out


def decode(px, pz, data):
    """tgv.Decoded.from_bytes without avadf's fit_layout: that re-encodes every instance to learn where empty arrays had their own storage, which only
    matters when the values are written back to a file (edit_patch loads its own copy). It was about 80 % of a cold patch's decode."""
    if os.environ.get("JC3_LT_FAST", "") == "off":                  # the path before WL, for A/B timing
        return tgv.Decoded.from_bytes(LOD, px, pz, data)
    adf = tgv.AdfFile.from_bytes(data)
    lib = adf.type_library()
    dec = tgv.Decoded(LOD, px, pz, adf, lib, [tgv.decode_instance(adf, inst, lib, fit=False) for inst in adf.instances], data)
    if dec.has_mesh and fast_mesh_ok():
        dec._c["m"] = FastMesh(dec.tp, dec.lod)
    return dec


# ---------------------------------------------------------------- the worker

class PatchState:
    def __init__(self, dec, tag, stamp):
        self.dec, self.tag, self.stamp = dec, tag, stamp
        self._ground = None
        m = dec.mesh
        c = dec.cull
        mesh = dec.tp["TerrainMesh"][0]
        self.file = {"positions": zlib.decompress(mesh["Vertices2"].data), "displacement": zlib.decompress(dec.tp["TerrainDisplacementTexture"]["Displacement"].data),
                     "quad_infos": zlib.decompress(mesh["QuadInfos"].data), "primitives": dec.prim_bits.astype("<u4").tobytes(),
                     "cull_buckets": tgv.pack_cull(c, c["lo"], c["hi"])}
        self.base = {k: crc(v) for k, v in self.file.items()}      # what the game holds after loading this file
        self.installed = dict(self.base)                           # what the game holds now (assumed)
        self.tree_base = None                                      # the same for the collision tree (LT-3; None: no physics block)
        if dec.phys is not None:
            import terrain_physics
            self.tree_base = crc(terrain_physics.tree_bytes(terrain_physics.Packfile(dec.phys_raw)))
        self.tree_installed = self.tree_base
        self.edited = False
        t = dec.tp["TerrainMaterialDuplexTexture"]           # LT-5: the ground material as the file has it
        self.mat_shape = (int(t["Height"]), int(t["Width"]))
        self.mat_base = crc(zlib.decompress(t["Data"].data)) if t["Width"] else None
        self.mat_installed = self.mat_base
        self.mat_raw = None                                  # the raw (pre-limit) map of the paint last computed (lt_ground)
        self._normal_crc = None

    @property
    def normal_crc(self):
        """CRC-32 of the file's atlas normal map (decoded on the first material op): lt_ground.LiveGround.material compares its run's with it."""
        if self._normal_crc is None:
            self._normal_crc = zlib.crc32(zlib.decompress(self.dec.tp["TerrainNormalTexture"]["NormalTexture"].data)) & 0xFFFFFFFF
        return self._normal_crc

    @property
    def ground(self):
        if self._ground is None:
            self._ground = Ground(self.dec)
        return self._ground


class Worker:
    def __init__(self, roots=None, collision=True, grid=64):
        self.roots = [DROPZONE] if roots is None else list(roots)
        self.grid = int(grid)        # LOD 9 patches per world side: 64 (vanilla's 32 km), 128 in a 65 km world (the editor passes --grid)
        self.collision = collision
        self.tiles = {}              # (px, pz) -> float32 (256, 256) total delta vs the file (what the payloads are made from)
        self.sculpt = {}             # (px, pz) -> float32 (256, 256) the live sculpt delta (`delta` op); = the totals until a road layer is bound
        self.sculpt_now = {}         # (px, pz) -> float32 (256, 256) the layer's sculpt itself, for the tiles that came with their baseline (LiveShape)
        self.sculpt_v = 0            # bumped on every sculpt change (the live ground of LiveRoads)
        self.roads = None            # RL-3: LiveRoads of the bound build / layer (the `roads` op binds it)
        self.states = {}             # (px, pz) -> PatchState
        self.ground = None           # LT-5: lt_ground.LiveGround of the build the game loaded
        self.paint_defs = None       # the paint layers' definitions (not their tiles) the raw maps were made with
        self.live_paint = lt_ground.KEEP   # the paint spec of the last `paint` op (None: nothing painted); the build's until then
        self.released = False        # review #1: between `roads_release` and `roads_rebind` / `reset` (a build replaces the files)
        self.road_key = None         # (build, layer) of the road binding the editor made (a `roads` op); `delta` binds it again
        self.owed = set()            # TOTAL tiles a bind recomposed that no payload carried yet (a `roads_release` "bind"): the next bind returns them
        self.base = None             # (build, manifest hash) the TOTAL tiles were composed against (rl5 §8.4: an install of another hash
                                     # holds them, so they are forgotten, not composed again)
        self.veg_files = {}          # RL-10: (stream LOD, hx, hz) -> (source, stamp, lt_ground.instance_blocks) of the file the game loaded
        self.veg_sent = {}           # block key (lt_ground.veg_blocks) -> ((source, stamp), base CRC, remove, state) of the last payload
                                     # naming it; state "sent" | "kept" | "applied" | "owed" (veg_ack)
        self.veg_grounds = {}        # pass LOD -> lt_ground.LiveGround the veg rule runs on (the build's paint, the live sites)
        self.veg_build = None        # the build those runs are of
        self.pins = {}               # build folder -> (hash, project, path of its pinned heightmap or None) of the build the game holds (held_heightmap)
        self.s3d = None              # s3d-live-terrain: the game's sculpt kernel's base ground ({path, cols, rows, x0, z0, step, north_up}: the
                                     # preview.json "ground" block the editor sent): emit() writes it + the TOTAL tiles as a ground region
        self.s3d_held = set()        # (px, pz) the game's 3D sculpt shows (the last `s3d ground_region` reply): no array payload for them
        self.baked = {}              # (px, pz) -> (path of the baked file the game shows there, {(px, pz): TOTAL tile} it was made with) (`baked` op)
        self._s3d_base = None        # ((path, mtime_ns, size), float32 rows x cols, row 0 = minimum z) of self.s3d

    def held_heightmap(self, bd):
        """The `--heightmap` of the LOD 9 / veg runs of build `bd`: the pin (lt_ground.pin_heightmap) of the build the game holds, made while the
        folder is that build. A build that runs or was cancelled (no manifest) has replaced heightmap.npy, and the game still shows the old
        ground: the pin answers while the game holds its hash. lt_ground.KEEP (the folder's file) when no pin is known; the material op's
        check (lt_ground.OtherGround) then refuses a patch whose ground differs."""
        bd = os.path.abspath(bd)
        root = self.roots[0] if self.roots else None
        why, h = build_state(bd, root)
        if why is None:
            try:
                path = lt_ground.pin_heightmap(bd, h[:16])
            except OSError:                                   # (no pin must not stop a build: the check below still guards the ground)
                path = None
            self.pins[bd] = (h, _json_at(os.path.join(bd, "manifest.json"))["project"], path)
        pin = self.pins.get(bd)
        if pin is None or pin[2] is None:
            return lt_ground.KEEP
        held, whynot = held_build(bd, pin[1], root)
        return pin[2] if whynot is None and held in (None, pin[0]) else lt_ground.KEEP

    def refuse(self):
        """The answer of an op that would open a file while a build or its install replaces them (review #1)."""
        return {"ok": False, "error": RELEASED, "settle": RELEASED, "released": True}

    def where(self, px, pz, lod=LOD):
        """(path, stamp) of the first root's copy of patch (lod, px, pz), or ("vanilla", None) when no root has one."""
        rel = tgv.patch_path(lod, px, pz)
        for r in self.roots:
            p = os.path.join(r, *rel.split("/"))
            if os.path.isfile(p):
                s = os.stat(p)
                return p, (s.st_mtime_ns, s.st_size)
        return "vanilla", None

    def source(self, px, pz, lod=LOD):
        """(bytes, tag, stamp) of the file the game loads for patch (lod, px, pz): the first root's copy, else vanilla."""
        p, stamp = self.where(px, pz, lod)
        if stamp is not None:
            with open(p, "rb") as fh:
                return fh.read(), p, stamp
        data = tgv.vanilla_read(tgv.patch_path(lod, px, pz))
        if data is None:
            return None, "none", None
        return data, "vanilla", None

    def state(self, px, pz):
        st = self.states.get((px, pz))
        if st is not None and st.stamp is not None:        # a dropzone copy: re-read when the file changed under us
            try:
                s = os.stat(st.tag)
                if (s.st_mtime_ns, s.st_size) != st.stamp:
                    st = None
            except OSError:
                st = None
        if st is None:
            baked = self.baked.get((px, pz))
            if baked is None:
                data, tag, stamp = self.source(px, pz)
            else:                                             # the live bake is what the game holds: the quick rounds move its vertices
                with open(baked[0], "rb") as fh:
                    data, tag, stamp = fh.read(), baked[0], None
            if data is None:
                return None
            dec = decode(px, pz, data)
            if not dec.has_mesh:
                return None
            st = self.states[(px, pz)] = PatchState(dec, tag, stamp)
        return st

    def padded(self, px, pz):
        """Nodes of the 3 x 3 tiles round (px, pz) cropped to the patch + PAD nodes: (raster, x0, z0)."""
        big = np.zeros((3 * TILE, 3 * TILE), np.float32)
        at = self.baked[(px, pz)][1] if (px, pz) in self.baked else {}      # (what the file the game holds there has in it already)
        for dz in (-1, 0, 1):
            for dx in (-1, 0, 1):
                k = (px + dx, pz + dz)
                t, b = self.tiles.get(k), at.get(k)
                if t is not None and t is b:
                    continue
                if b is not None:
                    t = (0.0 if t is None else t) - b
                if t is not None:
                    big[(dz + 1) * TILE:(dz + 2) * TILE, (dx + 1) * TILE:(dx + 2) * TILE] = t
        a = TILE - PAD
        ox, oz, _ = tgv.patch_box(LOD, px, pz)
        return big[a:2 * TILE + PAD + 1, a:2 * TILE + PAD + 1], ox - STEP * PAD, oz - STEP * PAD

    def edit(self, px, pz, stroke=0):
        """Payload bytes + info for one patch with the tiles as they are now, or (None, info) when there is nothing to send."""
        t0 = time.perf_counter()
        D, x0, z0 = self.padded(px, pz)
        known = self.states.get((px, pz))
        if not (np.abs(D) >= tgv.EPS).any() and not (known and known.edited):
            return None, {"x": px, "z": pz, "skipped": "no delta"}          # (no decode for a neighbour the delta does not reach)
        if (px, pz) in self.s3d_held:                                       # the game shows the 3D sculpt's mesh there: its heights go as the ground
            return None, {"x": px, "z": pz, "skipped": "held by the 3D sculpt (the ground region)"}   # region (emit), not as the file's arrays
        st = self.state(px, pz)
        if st is None:
            return None, {"x": px, "z": pz, "skipped": "no LOD 9 terrain patch"}
        t1 = time.perf_counter()
        E = RasterEdit(st.ground, D, x0, z0)
        t2 = time.perf_counter()
        arrays, stats = tgv.edit_arrays(st.dec, E, collision=self.collision)
        t3 = time.perf_counter()
        new = {k: crc(arrays[k]) for k in ARRAYS}
        # the tree only grows (the DLL never shrinks it on a lower stroke): sent when it changed, kept as installed otherwise
        tree = crc(arrays[TREE]) if TREE in arrays and arrays[TREE] else None
        if tree is None or tree == st.tree_installed:
            arrays.pop(TREE, None)
            tree = None
        if new == st.installed and tree is None:
            return None, {"x": px, "z": pz, "skipped": "unchanged"}
        base = dict(st.installed)
        if tree is not None:
            base[TREE] = st.tree_installed
        data = pack_payload(LOD, px, pz, stroke, base, arrays, stats,
                            {"src": "dropzone" if st.tag != "vanilla" else "vanilla", "file_crc": st.base, "new": new})
        st.installed = new                         # optimistic: `ack false` / `reset` puts the file's arrays back
        if tree is not None:
            st.tree_installed = tree
        st.edited = new != st.base
        info = {"x": px, "z": pz, "bytes": len(data), "stats": stats,
                "ms": round(1000 * (time.perf_counter() - t0), 1), "ms_ground": round(1000 * (t2 - t1), 1), "ms_math": round(1000 * (t3 - t2), 1)}
        return data, info

    def delta(self, tiles, stroke=0, mode="set", out=None, now=None, build=None, layer=None):
        """Store the tiles ({(px, pz): raster}) and recompute every patch they reach. Returns the reply dict. now: {(px, pz): the layer's sculpt
        itself} of the tiles whose raster is the difference from a baseline; build, layer: the build the game holds (bound when nothing is yet)."""
        if self.released:
            return self.refuse()
        t0 = time.perf_counter()
        r, extra, why = None, set(), None
        if build and self.road_key is None:
            self.road_key = (os.path.abspath(build), layer)
        if self.road_key is not None and tiles:
            try:                                              # (bound first: an install it finds forgets the stored totals, rl5 §8.4)
                with contextlib.redirect_stdout(io.StringIO()):
                    r, extra = self.bind(*self.road_key)
            except Settle as e:                               # review #9: said in the reply; the stroke's tiles are the plain sculpt
                r, extra, why = None, set(), str(e)
        changed = set()
        for (px, pz), arr in tiles.items():
            if not (0 <= px < self.grid and 0 <= pz < self.grid):
                continue
            arr = np.asarray(arr, np.float32).reshape(TILE, TILE)
            self.sculpt[(px, pz)] = (self.sculpt.get((px, pz), 0) + arr).astype(np.float32) if mode == "add" else arr.copy()
            self.tiles[(px, pz)] = self.sculpt[(px, pz)].copy()
            if now and mode != "add" and (px, pz) in now:
                self.sculpt_now[(px, pz)] = np.asarray(now[(px, pz)], np.float32).reshape(TILE, TILE)
            else:
                self.sculpt_now.pop((px, pz), None)
            changed.add((px, pz))
        self.sculpt_v += 1
        if r is not None and changed:                         # RL-3: over a corridor the bed stays the bake's (the TOTAL tiles composed)
            changed |= r.sculpt_changed(changed) | extra
        cand = sorted({(x + dx, z + dz) for x, z in changed for dx in (-1, 0, 1) for dz in (-1, 0, 1) if 0 <= x + dx < self.grid and 0 <= z + dz < self.grid})
        rep = self.emit(cand, stroke, out, t0)
        rep["settle"] = why
        return rep

    def bind(self, bd, layer=None):
        """(LiveRoads of build `bd` / `layer`, tiles whose TOTAL was recomposed) by the binding rules (module docstring). Raises Settle while
        released, for a build the game does not hold (its binding is dropped: its files are another build's) or one LiveRoads refuses. When
        the project's installed build changed since the TOTAL tiles were made (an install), they are forgotten (`reset` "tiles": the install
        holds them). A binding of another build or layer, or one whose pads.npy / heightmap.npy changed (stamps), is made again from the
        build, and the tiles still held (the sculpt sent before the bind) are composed over its corridors (the caller emits their payloads);
        a released one maps the same files again and keeps its live state."""
        if self.released:
            raise Settle(RELEASED)
        r = self.roads
        if r is not None and r.build == bd and (not layer or r.layer["id"] == layer) and not r.stale():
            # decision #4: the binding is of the build the game still holds; a build of the folder running or cancelled (no manifest, new
            # files under the same names) does not end it: its maps show the installed bytes (sharedfile), its other inputs were read at bind
            if r.released:
                r.open_files()
            self.road_key = (bd, r.layer["id"])
            return r, self.take_owed()
        why, h = build_state(bd, self.roots[0] if self.roots else None)
        if why is not None:
            if self.roads is not None and self.roads.build == bd:
                self.roads.release()
                self.roads = None
            raise Settle(why)
        if self.base is not None and self.base[0] == bd and self.base[1] != h:
            self.forget()
        self.base = (bd, h)
        r, extra = self.roads, set()
        if r is not None and (r.build != bd or (layer and r.layer["id"] != layer) or r.stale()):
            r = None
        if r is None:
            if self.roads is not None:
                self.roads.release()
            self.roads = None
            for st in self.states.values():                 # (raw material maps made with another binding's live corridors)
                st.mat_raw = None
            r = LiveRoads(self, bd, layer, h)
            self.roads = r
            held = set(self.sculpt) | set(self.tiles)        # every TOTAL tile against the files the game holds: the sculpt sent before the
            if held:                                          # bind, and tiles an earlier binding of the same installed build composed
                extra = r.sculpt_changed(held)
        elif r.released:
            r.open_files()
        self.road_key = (bd, r.layer["id"])
        return r, extra | self.take_owed()

    def take_owed(self):
        owed, self.owed = self.owed, set()
        return owed

    def forget(self):
        """The game's files were rebuilt and installed with the live edits (a sync's `reset` "tiles", or an install the binding found): forget
        the TOTAL tiles, the binding (its live roads are the build's now) and what the game holds of each patch beyond its file."""
        self.tiles.clear()
        self.sculpt.clear()
        self.sculpt_now.clear()
        for k in self.baked:                                  # (the install holds them: the next touch reads its file)
            self.states.pop(k, None)
        self.baked.clear()
        self.owed.clear()
        self.sculpt_v += 1
        if self.roads is not None:
            self.roads.release()
        self.roads = None
        for st in self.states.values():
            st.installed, st.edited, st.tree_installed = dict(st.base), False, st.tree_base
            st.mat_installed = st.mat_base
            st.mat_raw = None                                 # (made with live corridors / paint the build has now)

    def current_roads(self):
        """The bound LiveRoads for an op that needs its live state but not its ground (`roads_material`, `roads_graph`: their files stay closed
        after a release); None when nothing is bound, while released, or when its files or the build the game holds changed (that install
        brought its edits: the next `roads` / `delta` op binds again)."""
        r = self.roads
        if r is None or self.released or r.stale():
            return None
        return r if self.base is None or self.base == (r.build, r.hash) else None   # (decision #4: no manifest needed, a build may be running)

    def bake_inputs(self, req):
        """`bake_inputs` op: the live state as the files a build pass reads, for lt_bake.py (LiveRoads.bake_inputs), and what changed since the last
        call. Reply {"ok", "inputs": {...} | null, "roads" (LiveRoads.road_strokes), "settle": why there is none}: a vanilla-base layer (its live edit
        is the build's own math already), a build without a saved pass, a build of the folder running."""
        if self.released:
            return dict(self.refuse(), inputs=None)
        os.makedirs(req["out"], exist_ok=True)
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                bd = os.path.abspath(req["build"])
                bound = self.roads is not None and self.roads.build == bd      # (its layer stays: another one would drop its live roads)
                r, extra = self.bind(bd, None if bound else req.get("layer"))
            self.owed |= extra                                # (tiles a new binding composed: the next payloads carry them)
            return {"ok": True, "inputs": r.bake_inputs(req["out"], req.get("log")), "roads": r.road_strokes(req["out"]), "settle": None}
        except Settle as e:
            return {"ok": True, "inputs": None, "settle": str(e)}

    def set_baked(self, req):
        """`baked` op: the game shows these patches (lt_bake.py's entries, made from the inputs `id`) from now on: the quick rounds move their
        vertices, by what the tiles gained since those inputs. Everything the next click on them needs is made now (as `warm` does)."""
        r, n = self.roads, 0
        at = r.snaps.get(int(req["id"])) if r is not None else None
        if at is None:
            return {"ok": True, "baked": 0}
        raws = {}
        for p in req.get("patches", []):
            k = (int(p["x"]), int(p["z"]))
            if int(p["lod"]) != LOD:
                continue
            if k in self.states and self.states[k].mat_raw is not None:
                raws[k] = self.states[k].mat_raw, self.states[k].normal_crc
            self.baked[k] = (p["path"], {(k[0] + dx, k[1] + dz): at[(k[0] + dx, k[1] + dz)] for dx in (-1, 0, 1) for dz in (-1, 0, 1)
                                         if (k[0] + dx, k[1] + dz) in at})
            self.states.pop(k, None)
            n += 1
        w = self.warm([k for k in self.baked if k not in self.states]) if not self.released else {}
        for k, (raw, normals) in raws.items():                # (the same ground, only painted: the paint goes on from the map it has, not from a whole new one)
            st = self.states.get(k)
            if st is not None and st.mat_base is not None and st.normal_crc == normals and raw.shape == st.mat_shape:
                st.mat_raw = raw
        return {"ok": True, "baked": n, "ms": w.get("ms", 0)}

    def roads_release(self, bind=None):
        """`roads_release` op: close the maps a build could not replace (the LOD 9 run's height field and the native patch worker holding it, the
        veg rule's runs) and open no file until `roads_rebind` / `reset` (review #1); the sculpt tiles, the live curve set, the live corridors and
        the decoded graph stay. The road binding keeps its pads.npy / heightmap.npy maps (decision #4): they are shared (sharedfile), so the build
        replaces the files under them, and when the build is cancelled the binding still holds the installed ground the game shows.
        `bind` {"build", "layer"} (a settle's build): bind that road layer first when it is not bound. The build removes manifest.json at its
        start, and a binding can only be made while the folder is the build the game holds: without this, an edit that cancels the settle
        (decision #4) found no binding to answer with, and every road edit waited for the next settle that got through. Tiles the bind
        recomposes are owed to the next payloads (`owed`). Reply "bound": null (bound) or why not."""
        import gc
        bound = None
        if bind and not self.released:
            try:
                with contextlib.redirect_stdout(io.StringIO()):     # (the builder's tools print; stdout is the reply channel)
                    _, extra = self.bind(os.path.abspath(bind["build"]), bind.get("layer"))
                self.owed |= extra
            except Settle as e:
                bound = str(e)
            except SystemExit as e:                          # (a builder tool's refusal must not end the resident worker)
                bound = "the build's tools refuse the roads as they are: %s" % e
        for bd in {g.build_dir for g in (self.ground, *self.veg_grounds.values()) if g is not None} | ({self.roads.build} if self.roads else set()):
            self.held_heightmap(bd)                           # (the last moment the folder is the build the game holds)
        released = []                                         # (decision #4: the road binding keeps its maps: sharedfile lets the build
        if self.ground is not None:                           #  replace the files, and a cancelled build leaves it what the game holds)
            released += self.ground.release()
        released += self.veg_release()
        self.released = True
        gc.collect()                                          # (a map closes when its last view is gone)
        rep = {"ok": True, "released": sorted(set(released))}
        if bind:
            rep["bound"] = bound
        return rep

    def roads_rebind(self):
        """`roads_rebind` op (review #1): the build job chain ended; the next op binds by the binding rules."""
        self.released = False
        return {"ok": True}

    def roads_held(self, req):
        """R2a op `roads_held` (build/rl47/fix_plan2.md; RL doc §3.1): which roads location files of the new build `req["build"]` (built,
        not installed yet) the game already shows exactly, so the settle's plan sends no `reload locations` for them (`build.py plan --live
        PATH=SHA1`). `req["status"]`: the `rl status` reply (no OIDs: every kept entry, with the loaded object's live CRC). Reply {"ok",
        "live": {game path: sha1 of the new file}, "reload": {game path: why it reloads}, "ms"}; only files that differ from what the game
        loaded are named. Any doubt is a reload: no road binding of this build, no registry answer, another install than the binding's, a
        file whose loaded bytes the binding never read, or anything LiveRoads.holds finds. Reads the .nl files whole (nothing mapped: also
        while released, between the build and the plan, when nothing writes them)."""
        import hashlib
        import re
        t0 = time.perf_counter()
        bd = os.path.abspath(req["build"])
        root = self.roots[0] if self.roots else None
        man = _json_at(os.path.join(bd, "manifest.json"))
        spec = _json_at(os.path.join(bd, "work", "tracks", "spec.json")) or {}
        live, reload = {}, {}
        loc_cfg = spec.get("road_location") if man is not None else None
        if not loc_cfg:                                       # (no build, or one without roads: nothing to decide)
            return {"ok": True, "live": live, "reload": reload, "ms": round(1000 * (time.perf_counter() - t0), 1)}
        rx = re.compile(r"^%s(_c\d+_\d+)?\.nl$" % re.escape(loc_cfg["location"]), re.I)
        r, status, dz = self.roads, req.get("status"), not own_out(bd, root)
        why = None
        if r is None or r.build != bd:
            why = "no live road binding of this build (nothing was sent live since the install)"
        elif not (isinstance(status, dict) and status.get("ok")):
            why = "the game's road registry was not read (rl status: %s)" % (status.get("error") if isinstance(status, dict) else status)
        elif dz and (self.base is None or self.base != (bd, installed_build(man["project"], root)[0])):
            why = "the game holds another install than the one the live pieces were made against"
        st = {str(k).lower(): v for k, v in status.items() if isinstance(v, dict)} if isinstance(status, dict) else {}
        for rel in sorted(k for k in man.get("files", {}) if rx.match(k)):
            with open(os.path.join(bd, "out", *rel.split("/")), "rb") as fh:
                data = fh.read()
            sha = hashlib.sha1(data).hexdigest()
            loc = rel[:-len(".nl")]
            snap = r.raw.get(loc) if r is not None else None
            game = None
            if dz:
                p = os.path.join(root, *rel.split("/"))
                if os.path.exists(p):
                    with open(p, "rb") as fh:
                        game = fh.read()
            if (game if dz else snap) is not None and hashlib.sha1(game if dz else snap).hexdigest() == sha:
                continue                                      # the game's file already (not in the plan)
            if sha != man["files"][rel].get("sha1"):
                reload[rel] = "the build's file is not the one its manifest names"
            elif why is not None:
                reload[rel] = why
            elif snap is None:
                reload[rel] = "no piece of it was sent live: the game shows the installed file"
            elif dz and game != snap:
                reload[rel] = "the game's file is not the one the live pieces were made against"
            else:
                w = r.holds(loc, data, st)
                if w is None:
                    live[rel] = sha
                else:
                    reload[rel] = w
        return {"ok": True, "live": live, "reload": reload, "ms": round(1000 * (time.perf_counter() - t0), 1)}

    def roads_ack(self, oids):
        """`ack` with "oids" (review #3): the game does not hold these pieces; the next `roads` op sends them again."""
        r = self.roads
        return {"ok": True, "unsure": r.forget_pieces(oids) if r is not None else 0}

    def roads_op(self, req):
        """RL-3 op `roads` (contract RL doc §3.5a): binds the build / layer (again after an install), then LiveRoads.edit. Returns the reply."""
        t0 = time.perf_counter()
        stroke, out = int(req.get("stroke", 0)), req["out"]
        extra = set()
        settle = {"stroke": stroke, "pieces": None, "payloads": [], "skipped": [], "issues": [], "settle": None, "ms": {}}
        if self.released:                                     # review #1: nothing opened, nothing changed
            rep = dict(settle, settle=RELEASED, released=True)
        else:
            try:
                with contextlib.redirect_stdout(io.StringIO()):    # the builder's tools print; stdout is this worker's reply channel
                    r, extra = self.bind(os.path.abspath(req["build"]), req.get("layer"))
                    if req.get("warm"):                      # a road selected: bind now, name the patches to warm (no edit)
                        rep = dict(settle, warm=r.patches_along(set(req.get("changed") or []), req.get("entities") or []))
                        with contextlib.redirect_stdout(io.StringIO()):          # (r6_build prints; stdout is the reply channel)
                            rep["warm_junctions"] = r.junctions_warm(set(req.get("changed") or []), req.get("entities") or [])
                    else:
                        rep = r.edit(req, stroke, out)
            except Settle as e:
                rep = dict(settle, settle=str(e))
            except SystemExit as e:                          # (a builder tool's refusal must not end the resident worker)
                rep = dict(settle, settle="the build's tools refuse the roads as they are: %s" % e)
            rep["heights"] = self.road_heights(req)
        rep["material_pending"] = bool(self.roads is not None and self.roads.material_rects)   # RL-4: send `roads_material` next
        rep["graph"] = self.roads.graph_state() if self.roads is not None else None            # RL-7: "reload" -> `roads_graph`
        rep["beds"] = self.roads is not None and not req.get("preview") and self.roads.beds_moved()    # (the finished patches bring them: no payload here does)
        if extra:
            em = self.emit(sorted({(x + dx, z + dz) for x, z in extra for dx in (-1, 0, 1) for dz in (-1, 0, 1)
                                   if 0 <= x + dx < self.grid and 0 <= z + dz < self.grid}), stroke, out, time.perf_counter())
            rep["payloads"] = em["patches"] + [p for p in rep["payloads"] if (p["x"], p["z"]) not in {(q["x"], q["z"]) for q in em["patches"]}]
            rep["s3d_regions"] = rep.get("s3d_regions", []) + em["s3d_regions"]
        rep["ok"] = True
        rep.setdefault("ms", {})["op"] = round(1000 * (time.perf_counter() - t0), 1)
        return rep

    def road_heights(self, req):
        """The reply's `heights` (LiveRoads.heights) of a `roads` request, also when the edit itself waits for the settle; {} when they cannot be told."""
        r = self.roads
        if r is None or not req.get("heights"):
            return {}
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                return r.heights(req)
        except (Settle, SystemExit):                          # (roads the build refuses as they are: the editor keeps the heights it has)
            return {}

    def warm(self, patches):
        """Everything a patch's first click would otherwise wait for: the decode, the old-ground model and the texel enumeration (the editor asks
        for the patches round the player and the brush before a click). Returns the reply dict."""
        if self.released:
            return self.refuse()
        t0 = time.perf_counter()
        done = []
        for px, pz in patches:
            px, pz = int(px), int(pz)
            if not (0 <= px < self.grid and 0 <= pz < self.grid):
                continue
            st = self.state(px, pz)
            if st is None:
                continue
            st.ground                                       # (builds the texel enumeration too)
            done.append([px, pz])
        return {"ok": True, "warm": done, "ms": round(1000 * (time.perf_counter() - t0), 1)}

    def resend(self, patches, stroke=0, out=None):
        """Payloads for `patches` ([(px, pz)]) from the stored tiles (what `ack false` asks for)."""
        if self.released:
            return self.refuse()
        cand = sorted({(int(x), int(z)) for x, z in patches if 0 <= int(x) < self.grid and 0 <= int(z) < self.grid})
        return self.emit(cand, stroke, out, time.perf_counter())

    def emit(self, cand, stroke, out, t0):
        files, skipped = [], []
        for px, pz in cand:
            data, info = self.edit(px, pz, stroke)
            if data is None:
                if info.get("skipped") != "no delta":
                    skipped.append(info)
                continue
            if out:
                os.makedirs(out, exist_ok=True)
                path = os.path.join(out, f"ltp1_{LOD:02d}_{px:02d}_{pz:02d}_{stroke}.bin")
                with open(path, "wb") as fh:
                    fh.write(data)
                info["path"] = path
            else:
                info["data"] = data
            files.append(info)
        region = self.s3d_region(cand, stroke, out) if out else None
        return {"ok": True, "stroke": stroke, "patches": files, "skipped": skipped, "s3d_regions": [region] if region else [],
                "ms": round(1000 * (time.perf_counter() - t0), 1)}

    def set_s3d(self, ground, held=None, out=None, stroke=0):
        """The `s3d_ground` op: the base ground of the game's sculpt kernel (None: it has none, no region is written) and the patches its
        3D sculpt shows (None keeps them). With `out`, the reply's "s3d_regions" hold the TOTAL tiles already stored over the new ground (the
        kernel's ground is the build's again after `s3d preview`: what was edited live since that build goes to it once more)."""
        self.s3d = dict(ground) if ground else None
        if held is not None:
            self.s3d_held = {(int(p[0]), int(p[1])) for p in held}
        regions = []
        if self.s3d and out and self.tiles:
            r = self.s3d_region(sorted(self.tiles), stroke, out)
            regions = [r] if r else []
        return {"ok": True, "ground": self.s3d is not None, "held": len(self.s3d_held), "s3d_regions": regions}

    def s3d_base(self):
        """The kernel's base ground as float32 rows x cols, row 0 at the minimum z (read whole, never mapped: the editor rewrites the file
        for the next build's preview), or None."""
        g = self.s3d
        if not g:
            return None
        s = os.stat(g["path"])
        stamp = (g["path"], s.st_mtime_ns, s.st_size, int(g["cols"]), int(g["rows"]), bool(g.get("north_up")))
        if self._s3d_base is None or self._s3d_base[0] != stamp:
            a = np.fromfile(g["path"], "<f4")
            if a.size != int(g["cols"]) * int(g["rows"]):
                raise ValueError("%s holds %d values, not %s x %s" % (g["path"], a.size, g["cols"], g["rows"]))
            a = a.reshape(int(g["rows"]), int(g["cols"]))
            self._s3d_base = (stamp, np.ascontiguousarray(a[::-1]) if g.get("north_up") else a)
        return self._s3d_base[1]

    def s3d_region(self, cand, stroke, out):
        """s3d-live-terrain: the heights the game shows over the patches `cand` (the kernel's base ground + the TOTAL tiles, on the base
        ground's own samples) as a raw f32 file for `s3d ground_region PATH COLS ROWS X0 Z0 STEP KEY` (row 0 = minimum z), so a patch the 3D
        sculpt shows follows road grading and the ground brush, and a stroke starts from the live ground. None: no base ground, or the
        patches lie outside it."""
        H = self.s3d_base()
        if H is None or not cand:
            return None
        g = self.s3d
        gx0, gz0, step = float(g["x0"]), float(g["z0"]), float(g["step"])
        rows, cols = H.shape
        o0x, o0z, size = tgv.patch_box(LOD, 0, 0)                 # (the patches the ground reaches: a far tile must not widen the box)
        gpx0, gpx1 = int(np.floor((gx0 - o0x) / size)), int(np.floor((gx0 + (cols - 1) * step - o0x) / size))
        gpz0, gpz1 = int(np.floor((gz0 - o0z) / size)), int(np.floor((gz0 + (rows - 1) * step - o0z) / size))
        cand = [p for p in cand if gpx0 <= p[0] <= gpx1 and gpz0 <= p[1] <= gpz1]
        if not cand:
            return None
        px0, px1 = min(p[0] for p in cand), max(p[0] for p in cand)
        pz0, pz1 = min(p[1] for p in cand), max(p[1] for p in cand)
        ox, oz, _ = tgv.patch_box(LOD, px0, pz0)
        nx, nz = (px1 - px0 + 1) * TILE, (pz1 - pz0 + 1) * TILE
        D = np.zeros((nz + 1, nx + 1), np.float32)             # the TOTAL delta at every node of the box (+ the far edge: the next tiles' first nodes)
        for pz in range(pz0, pz1 + 2):
            for px in range(px0, px1 + 2):
                t = self.tiles.get((px, pz))
                if t is not None:
                    r0, c0 = (pz - pz0) * TILE, (px - px0) * TILE
                    rr, cc = min(TILE, nz + 1 - r0), min(TILE, nx + 1 - c0)
                    D[r0:r0 + rr, c0:c0 + cc] = np.asarray(t, np.float32).reshape(TILE, TILE)[:rr, :cc]
        c_lo = max(0, int(np.ceil((ox - gx0) / step - 1e-9)))
        c_hi = min(cols - 1, int(np.floor((ox + nx * STEP - gx0) / step - 1e-9)))
        r_lo = max(0, int(np.ceil((oz - gz0) / step - 1e-9)))
        r_hi = min(rows - 1, int(np.floor((oz + nz * STEP - gz0) / step - 1e-9)))
        if c_lo > c_hi or r_lo > r_hi:
            return None
        u = (gx0 + np.arange(c_lo, c_hi + 1) * step - ox) / STEP   # node coordinates of the ground's samples (whole numbers on a 2 m ground)
        v = (gz0 + np.arange(r_lo, r_hi + 1) * step - oz) / STEP
        i, j = np.clip(np.floor(u).astype(np.int64), 0, nx - 1), np.clip(np.floor(v).astype(np.int64), 0, nz - 1)
        fu, fv = (u - i)[None, :], (v - j)[:, None]
        d = (D[j][:, i] * (1 - fu) * (1 - fv) + D[j][:, i + 1] * fu * (1 - fv) + D[j + 1][:, i] * (1 - fu) * fv + D[j + 1][:, i + 1] * fu * fv)
        h = (H[r_lo:r_hi + 1, c_lo:c_hi + 1].astype(np.float64) + d).astype("<f4")
        data = np.ascontiguousarray(h).tobytes()
        os.makedirs(out, exist_ok=True)
        path = os.path.join(out, f"s3dg_{stroke}.f32")
        with open(path, "wb") as fh:
            fh.write(data)
        import hashlib
        key = int(hashlib.sha1(data).hexdigest()[:16], 16) or 1      # (a string: the editor's JSON would round a u64)
        return {"path": path, "cols": c_hi - c_lo + 1, "rows": r_hi - r_lo + 1, "x0": gx0 + c_lo * step, "z0": gz0 + r_lo * step, "step": step,
                "key": str(key)}

    def ack(self, px, pz, ok):
        st = self.states.get((px, pz))
        if st is not None and not ok:
            st.installed, st.edited, st.tree_installed = dict(st.base), False, st.tree_base
            st.mat_installed = st.mat_base
        return {"ok": True}

    def reset(self, px=None, pz=None, tiles=False):
        if tiles:                                             # a sync: the files were rebuilt with them, the live roads are the build's again;
            self.forget()                                     # the build job chain is over (review #1); the editor binds again with a road op
            self.released, self.road_key, self.base = False, None, None
        for k, st in self.states.items():
            if px is None or k == (px, pz):
                st.installed, st.edited, st.tree_installed = dict(st.base), False, st.tree_base
                st.mat_installed = st.mat_base
        return {"ok": True}

    def material_ground(self, bd):
        """The build's LOD 9 run (lt_ground.LiveGround) with the live paint (the last `paint` op's spec; the build's until then) and the live road
        corridors (the bound layer's live sites, written when they changed; the build's sites.json while no road was moved)."""
        if self.ground is None or self.ground.build_dir != bd:
            self.ground = lt_ground.LiveGround(bd)
            for st in self.states.values():
                st.mat_raw = None
        r = self.current_roads()
        sites = lt_ground.KEEP
        argv = lt_ground.pass_argv(bd)
        if r is not None and r.build == bd and argv is not None and not lt_ground.follows_corridors(argv):
            sites = r.write_sites()
        live = r.live_hm if r is not None and r.build == bd and self.baked else None      # (the ground the baked patches were made on)
        return self.ground.ready(self.live_paint, sites, live or self.held_heightmap(bd))

    def material(self, rects, patches, stroke, out, kind):
        """Material-only LTP1 payloads (`material_duplex`, no bbox) of every LOD 9 patch the world rects (x0, z0, x1, z1) reach, plus `patches`
        [(px, pz)]: per patch the run's material inside the union of the rects on it, merged into the patch's raw map of the last call (the
        whole patch on a first touch, or for a patch named without a rect). self.ground must be ready. Returns (payload infos, skipped)."""
        import worldlayout
        cand = set()
        for x0, z0, x1, z1 in rects:
            p0, p1 = worldlayout.patch_of(x0, z0, 512), worldlayout.patch_of(x1, z1, 512)
            cand |= {(px, pz) for pz in range(p0[1], p1[1] + 1) for px in range(p0[0], p1[0] + 1)
                     if 0 <= px < self.grid and 0 <= pz < self.grid}
        cand |= {(int(q[0]), int(q[1])) for q in patches}
        files, skipped = [], []
        for px, pz in sorted(cand):
            if self.sculpted(px, pz):                           # (its mesh is not this run's: the material would not fit it, and making it takes seconds)
                skipped.append({"x": px, "z": pz, "skipped": "sculpted in 3D since the build: the finished patch brings its material", "sculpted": True})
                continue
            st = self.state(px, pz)
            if st is None or st.mat_base is None:
                skipped.append({"x": px, "z": pz, "skipped": "no LOD 9 terrain patch with a material map"})
                continue
            ox, oz = worldlayout.patch_origin(px, pz, 512)
            box = None
            for x0, z0, x1, z1 in rects:
                b = (max(x0, ox), max(z0, oz), min(x1, ox + 512), min(z1, oz + 512))
                if b[0] <= b[2] and b[1] <= b[3]:
                    box = b if box is None else (min(box[0], b[0]), min(box[1], b[1]), max(box[2], b[2]), max(box[3], b[3]))
            partial = box is not None and st.mat_raw is not None
            try:
                raw, final, _atlas, ms = self.ground.material(px, pz, box if partial else None, st.mat_raw if partial else None, st.normal_crc)
            except Exception as e:                           # noqa: BLE001
                st.mat_raw = None                             # (the next call on it recomputes the whole patch)
                skipped.append({"x": px, "z": pz, "skipped": "%s: %s" % (type(e).__name__, e)})
                continue
            if final.shape != st.mat_shape:
                st.mat_raw = None
                skipped.append({"x": px, "z": pz, "skipped": "material map %s, the game's %s (the ground was re-meshed since the "
                                "build: the settle build brings the material)" % (list(final.shape), list(st.mat_shape))})
                continue
            st.mat_raw = raw
            b = final.astype("<u4").tobytes()
            new = crc(b)
            if new == st.mat_installed:
                skipped.append({"x": px, "z": pz, "skipped": "unchanged", "ms": ms})
                continue
            data = pack_payload(LOD, px, pz, stroke, {MATERIAL: st.mat_installed}, {MATERIAL: b}, {"ms_material": ms},
                                {"src": "dropzone" if st.tag != "vanilla" else "vanilla", "kind": kind, "file_crc": {MATERIAL: st.mat_base}})
            st.mat_installed = new
            info = {"x": px, "z": pz, "bytes": len(data), "ms": ms, "partial": partial}
            if out:
                os.makedirs(out, exist_ok=True)
                path = os.path.join(out, f"ltp1_{LOD:02d}_{px:02d}_{pz:02d}_{stroke}_{'m' if kind == 'paint' else 'rm'}.bin")
                with open(path, "wb") as fh:
                    fh.write(data)
                info["path"] = path
            files.append(info)
        return files, skipped

    def sculpted(self, px, pz):
        """Whether the ground of LOD 9 patch (px, pz) is another one than the build's by the 3D sculpt: the game shows its mesh, or strokes came or went since."""
        import worldlayout
        ox, oz = worldlayout.patch_origin(px, pz, 512)
        return (px, pz) in self.s3d_held or self.roads is not None and any(b[0] <= ox + 512 and b[2] >= ox and b[1] <= oz + 512 and b[3] >= oz for b in self.roads.s3d_boxes)

    def paint(self, req):
        """LT-5 `paint` op: the ground material of every LOD 9 patch the rects reach, with the paint as the editor has it now (and the live road
        corridors, RL-4), as material-only LTP1 payloads (reply like `delta`)."""
        if self.released:
            return self.refuse()
        t0 = time.perf_counter()
        bd = os.path.abspath(req["build"])
        out = req["out"]
        layers = [(e[0], e[1]) for e in req.get("layers", [])]
        spec_path, spec = lt_ground.write_spec(out, req["layer_dir"], req["origin"], req.get("cells", [1, 1]), layers)
        defs = None
        if spec:
            defs = json.dumps([{k: v for k, v in L.items() if k not in ("tiles", "sha")} for L in spec["layers"]], sort_keys=True)
        full = defs != self.paint_defs                      # a layer's look / limits changed (or one came / went): no partial maps
        if full:
            for st in self.states.values():
                st.mat_raw = None
            self.paint_defs = defs
        self.live_paint = spec_path
        self.material_ground(bd)
        if req.get("warm"):                                   # the brush is over these patches: the map the first stroke starts from, nothing to send
            for px, pz in req.get("patches", []):
                st = None if self.sculpted(int(px), int(pz)) else self.state(int(px), int(pz))
                if st is not None and st.mat_base is not None and st.mat_raw is None:
                    try:
                        st.mat_raw = self.ground.material(int(px), int(pz), None, None, st.normal_crc)[0]
                    except Exception:                         # noqa: BLE001  (the stroke's own round says why)
                        pass
            return {"ok": True, "warm": req.get("patches", []), "ms": round(1000 * (time.perf_counter() - t0), 1)}
        pad = 8.0
        rects = [(float(r[0]) - pad, float(r[1]) - pad, float(r[2]) + pad, float(r[3]) + pad) for r in req.get("rects", [])]
        stroke = int(req.get("stroke", 0))
        if self.roads is not None:
            self.roads.touched += rects                       # (the live bake looks at the patches they reach)
        files, skipped = self.material(rects, req.get("patches", []), stroke, out, "paint")
        return {"ok": True, "stroke": stroke, "patches": files, "skipped": skipped, "full": full,
                "ms": round(1000 * (time.perf_counter() - t0), 1)}

    def roads_graph(self, req):
        """RL-7 `roads_graph` op: the live road graph file (LiveRoads.graph_write); reply {"ok", "stroke", "graph": PATH | null, "sha1", "edges",
        "nodes_moved", "samples", "settle": null | why not, "ms"}."""
        t0 = time.perf_counter()
        stroke = int(req.get("stroke", 0))
        r = self.current_roads()
        if self.released:                                    # review #1: the edges stay pending for after the build
            rep = {"stroke": stroke, "graph": None, "settle": RELEASED, "released": True, "ms": {}}
        elif r is None or (r.graph_state() is None and not req.get("warm")):
            rep = {"stroke": stroke, "graph": None, "settle": None, "ms": {}}
        else:
            try:
                with contextlib.redirect_stdout(io.StringIO()):      # (the builder's tools print; stdout is the reply channel)
                    if req.get("warm"):                          # decode the installed graph now (the editor is idle), write nothing
                        r.graph_load()
                        rep = {"stroke": stroke, "graph": None, "settle": None, "ms": {}}
                    else:
                        rep = r.graph_write(stroke, req["out"])
            except (Settle, SystemExit) as e:                     # (a builder tool's refusal must not end the resident worker)
                r.graph_off, r.graph = str(e), None                # (the settle's graph brings every edit from now on)
                rep = {"stroke": stroke, "graph": None, "settle": str(e), "ms": {}}
        rep["ok"] = True
        rep["ms"]["op"] = round(1000 * (time.perf_counter() - t0), 1)
        return rep

    def roads_material(self, req):
        """RL-4 `roads_material` op: the ground material (asphalt, bare bed, clearing: the corridors' sites) of the LOD 9 patches the road
        corridors moved by the `roads` ops since the last call reach, the old and the new corridor (material-only LTP1 payloads, reply like
        `paint`). The editor sends it when a final `roads` reply says "material_pending", then `lt apply` per payload, then `world vegx 4`."""
        t0 = time.perf_counter()
        stroke, out = int(req.get("stroke", 0)), req["out"]
        r = self.current_roads()
        rep = {"ok": True, "stroke": stroke, "patches": [], "skipped": [], "ms": {}}
        if self.released:                                    # review #1: the rects stay pending for after the build
            rep.update(skipped=[{"skipped": RELEASED}], settle=RELEASED, released=True)
            r = None
        if r is None or not r.material_rects:
            rep["ms"]["op"] = round(1000 * (time.perf_counter() - t0), 1)
            return rep
        argv = lt_ground.pass_argv(r.build)
        if argv is None or lt_ground.follows_corridors(argv):
            why = ("the build has no saved terrain pass: the settle brings the road material" if argv is None else
                   "the LOD 9 mesh of this build follows the corridors (finer quads under roads): the settle brings the road material")
            rep["skipped"] = [{"skipped": why}]
            r.material_rects = []
            rep["ms"]["op"] = round(1000 * (time.perf_counter() - t0), 1)
            return rep
        with contextlib.redirect_stdout(io.StringIO()):          # (terrain_gen prints; stdout is the reply channel)
            t1 = time.perf_counter()
            self.material_ground(r.build)
            rep["ms"]["ready"] = round(1000 * (time.perf_counter() - t1), 1)
            t2 = time.perf_counter()
            rep["patches"], rep["skipped"] = self.material(r.material_rects, [], stroke, out, "roads")
            rep["ms"]["material"] = round(1000 * (time.perf_counter() - t2), 1)
        r.material_rects = []
        rep["ms"]["op"] = round(1000 * (time.perf_counter() - t0), 1)
        return rep

    # -- RL-10: the baked vegetation the live corridors clear (build/rl10/plan.md)
    def veg_file(self, lod, hx, hz):
        """(lt_ground.instance_blocks of the file the game loaded for patch (lod, hx, hz) or None, its source: path, "vanilla" or "none"),
        decoded once per file and again when another file is loaded there now (the copy changed, appeared or went)."""
        k = (lod, hx, hz)
        here = self.where(hx, hz, lod)
        hit = self.veg_files.get(k)
        if hit is None or hit[0] != here:
            data, tag, _stamp = self.source(hx, hz, lod)
            hit = self.veg_files[k] = (here, tag, lt_ground.instance_blocks(data) if data is not None else None)
        return hit[2], hit[1]

    def veg_release(self):
        """Close the veg rule's runs (their height fields map the build's heightmap on a big world); the files they had mapped."""
        held = []
        for g in self.veg_grounds.values():
            held += g.release()
        self.veg_grounds = {}
        return held

    def veg_counts(self):
        """The reply counts of the live veg sets: "removed" (instances cleared in blocks the game applied), "pending" (blocks sent and not
        applied yet: no answer, kept for their stream-in, or refused and owed), "pending_removed" (their instances), "kept" (blocks the DLL
        keeps for their stream-in)."""
        st = list(self.veg_sent.values())
        pend = [v for v in st if v[3] != "applied"]
        return {"removed": sum(len(v[2]) for v in st if v[3] == "applied"), "pending": len(pend),
                "pending_removed": sum(len(v[2]) for v in pend), "kept": sum(v[3] == "kept" for v in st)}

    def veg_ack(self, req):
        """`veg_ack` op (RL-10, rl47-lag.md §14): the game's answer to `veg set` per block, mapped by the editor from the DLL's reply:
        {"blocks": [{"stream_lod", "tile": [tx, tz, tl], "layer": hex, "result": "applied" | "kept" | "refused", "why"?}]}. "applied": the
        game holds the set (a restore's record goes); "kept": the DLL keeps it and applies it at its stream-in (pending, not sent again);
        "refused": owed, the next `roads_veg` sends what the game lacks again (a "stale base" refusal re-reads the file first). Opens no
        file (also while released). Reply {"ok", "acked": {"applied", "kept", "owed", "unknown"}} + the counts of `roads_veg`."""
        n = {"applied": 0, "kept": 0, "owed": 0, "unknown": 0}
        for b in req.get("blocks") or []:
            tx, tz, tl = (int(v) for v in b["tile"])
            L = int(b["stream_lod"])
            key = (L, tx, tz, tl, int(str(b["layer"]), 16))
            v = self.veg_sent.get(key)
            res = b.get("result")
            if v is None or res not in ("applied", "kept", "refused"):
                n["unknown"] += 1
                continue
            if res == "applied":
                if v[2]:
                    self.veg_sent[key] = v[:3] + ("applied",)
                else:
                    del self.veg_sent[key]                    # the file's list is back: nothing live here any more
                n["applied"] += 1
            elif res == "kept":
                self.veg_sent[key] = v[:3] + ("kept",)
                n["kept"] += 1
            else:
                self.veg_sent[key] = v[:3] + ("owed",)
                if str(b.get("why", "")).startswith("stale base"):
                    self.veg_files.pop((L, tx >> (L - tl), tz >> (L - tl)), None)
                n["owed"] += 1
        return dict({"ok": True, "acked": n}, **self.veg_counts())

    def roads_veg(self, req):
        """RL-10 `roads_veg` op (build/rl10/plan.md §1-§4): the VEG1 payload of the baked instance blocks whose removal set changed. The sets
        are lt_ground.veg_blocks (the build's own rule on the build's runs with the live sites), against the files the game loaded, from
        scratch per call for every block the corridor changes since the last call reach (LiveRoads.veg_rects: old and new line) and every
        block that holds a live set now (an undo gives it a smaller one), plus req["stale"] (blocks `veg set` refused: their files are read
        again and they are sent whatever was sent before, an empty set too). A block is sent when its set differs from the last one sent
        (an empty set after a non-empty one = the file's list back), when `veg_ack` said the game refused it ("owed"), or when it is
        "stale"; a block of another file than the one the last set was made against (a settle's install: the DLL drops its state, "the
        file wins") counts as never sent. A sent block is pending until `veg_ack` says the game applied it ("kept": the DLL keeps it for its
        stream-in, so it is not sent again; "removed" counts applied blocks only); a restore's record goes once it is applied."""
        t0 = time.perf_counter()
        stroke, out = int(req.get("stroke", 0)), req["out"]
        rep = {"ok": True, "stroke": stroke, "payload": None, "blocks": 0, "removed": 0, "restored": 0, "rest_at_settle": False,
               "skipped": [], "ms": {}}
        stale = {tuple(int(v) for v in b) for b in req.get("stale", [])}        # (stream LOD, tx, tz, tile LOD)
        for L, tx, tz, tl in stale:
            self.veg_files.pop((L, tx >> (L - tl), tz >> (L - tl)), None)
        r = None if self.released else self.current_roads()
        if self.released:                                    # review #1: the rects stay for after the build
            rep.update(skipped=[{"tile": None, "why": RELEASED}], settle=RELEASED, released=True)
        if r is None:
            rep.update(self.veg_counts())
            rep["ms"]["op"] = round(1000 * (time.perf_counter() - t0), 1)
            return rep
        tiles = {(k[0], k[3], k[1], k[2]) for k in self.veg_sent} | {(L, tl, tx, tz) for L, tx, tz, tl in stale}
        if r.veg_rects or tiles:
            if self.veg_build != r.build:
                self.veg_release()
                self.veg_build = r.build
            t1 = time.perf_counter()
            got, rep["skipped"] = lt_ground.veg_blocks(r.build, r.write_sites(), r.veg_rects, self.veg_file, self.veg_grounds, tiles,
                                                       self.held_heightmap(r.build))
            rep["ms"]["rule"] = round(1000 * (time.perf_counter() - t1), 1)
            seen = {g[0] for g in got}
            for k in [k for k in self.veg_sent if (k[0], k[3], k[1], k[2]) in tiles and k not in seen]:
                del self.veg_sent[k]                          # its block is gone from the file the game loads now (another file)
            blocks, sent = [], {}
            for key, count, crc, rem in got:
                L, tx, tz, tl, name = key
                here = self.veg_files[(L, tx >> (L - tl), tz >> (L - tl))][0]
                last = self.veg_sent.get(key)
                if last is not None and (last[0] != here or last[1] != crc):
                    last = None                               # another file than the set was made against: the game holds its list
                    self.veg_sent.pop(key)
                owed = key[:4] in stale or (last is not None and last[3] == "owed")     # refused: what the game lacks, whatever it is
                if not owed and tuple(rem) == (last[2] if last is not None else ()):
                    continue                                  # (sent, kept for its stream-in or applied: not again)
                blocks.append({"stream_lod": L, "tile": [tx, tz, tl], "layer": "%08x" % name, "count": count, "base": crc, "remove": rem})
                sent[key] = (here, crc, tuple(rem), "sent")
                rep["restored"] += not rem
            if blocks:
                os.makedirs(out, exist_ok=True)
                path, n = os.path.join(out, "veg_%d.json" % stroke), 1
                while os.path.exists(path):                  # (the editor may still retry an earlier payload of this stroke)
                    n += 1
                    path = os.path.join(out, "veg_%d_%d.json" % (stroke, n))
                with open(path + ".tmp", "w", encoding="utf-8") as fh:
                    json.dump({"format": "VEG1", "stroke": stroke, "blocks": blocks}, fh)
                os.replace(path + ".tmp", path)
                self.veg_sent.update(sent)                    # (a restore too: pending until the game applied it)
                rep["payload"], rep["blocks"] = path, len(blocks)
            rep["rects"] = [[float(v) for v in x] for x in r.veg_rects]     # the corridors this call looked at: the editor's `world vegx 4` covers them only
            r.veg_rects = []
        rep.update(self.veg_counts())
        own = r.build_sites()[1]
        rep["rest_at_settle"] = any(name in own for name in r.live_corridors)
        rep["ms"]["op"] = round(1000 * (time.perf_counter() - t0), 1)
        return rep


# ---------------------------------------------------------------- live roads (RL-3, docs/research/RL_roads_live.md §2, §3, §3.5a)

RLP1 = b"RLP1"
ROAD_BLOCK = 128            # nodes per side of a live bake block (256 m); the bake's bytes do not depend on it (RD-1)
TILE_REACH = 48.0           # m round a curve's samples whose ground decides its corridor (the bank grows with the cut: a sculpt there re-plans it)


class Settle(Exception):
    """An edit the live path does not apply (RL doc §3.6): the auto-settle builds it. The message is the reason the editor shows."""


_STATE_JSON = {}            # path -> ((mtime, size), parsed JSON or None): the files build_state reads, re-read when they change
_STATE_HASH = {}            # manifest path -> ((mtime, size), mergeinstall.build_hash)


def _stat(p):
    try:
        s = os.stat(p)
    except OSError:
        return None
    return (s.st_mtime_ns, s.st_size)


def _json_at(p):
    st = _stat(p)
    hit = _STATE_JSON.get(p)
    if hit is None or hit[0] != st:
        v = None
        if st is not None:
            try:
                with open(p, encoding="utf-8") as fh:
                    v = json.load(fh)
            except (OSError, ValueError):
                v = None
        hit = _STATE_JSON[p] = (st, v)
    return hit[1]


def build_state(bd, root):
    """(None, manifest hash) when the game holds build `bd` (review #5): the first --root `root` is the build's own out/ folder, or, through
    the merger's layout of `root` (the dropzone), special-mods/<project>/mod.json has this build's hash (mergeinstall.build_hash: the publish
    commits only when the install went through) and the project is in the installed profile. Else (why, hash or None): no manifest.json (a
    build of it is running or failed: build.py removes it before the first step and writes it last) or another build installed. Files are
    re-read only when they change (a stat per file and op)."""
    bd = os.path.abspath(bd)
    mp = os.path.join(bd, "manifest.json")
    man = _json_at(mp)
    if man is None:
        return ("no build of this project in %s (no manifest.json: never built, or a build of it is running or failed): the next Play "
                "or settle builds it" % bd, None)
    _editor_path()
    import mergeinstall
    st = _stat(mp)
    hit = _STATE_HASH.get(mp)
    if hit is None or hit[0] != st:
        hit = _STATE_HASH[mp] = (st, mergeinstall.build_hash(man))
    h = hit[1]
    if own_out(bd, root):
        return None, h
    ih, why = installed_build(man["project"], root)
    if ih != h:
        return ("the game holds another build of %s than %s (a Build without Play, or an install that failed): the next Play or settle "
                "installs it" % (man["project"], bd), h)
    return why, h


def own_out(bd, root):
    """The first --root is the build's own out/ folder (the game reads the build directly: no install, no merger layout)."""
    return root is None or os.path.normcase(os.path.abspath(root)) == os.path.normcase(os.path.join(os.path.abspath(bd), "out"))


def held_build(bd, project, root):
    """(hash of the build of `project` the game holds now, why it does not count or None): the installed mod's (special-mods mod.json, the
    merger's layout of `root`), or the build folder's own when the game reads its out/ (own_out); hash None while that is not known (own_out
    with a build of the folder running: no manifest)."""
    if own_out(bd, root):
        return build_state(bd, root)[1], None
    return installed_build(project, root)


def installed_build(project, root):
    """(build_hash of the install of `project` the game holds: special-mods/<project>/mod.json in the merger's layout of the dropzone
    `root`, or None; None or why the project is not in the installed profile)."""
    _editor_path()
    import mergeinstall
    lay = mergeinstall.layout(dz=root)
    name = mergeinstall.mod_name(project)
    meta = _json_at(os.path.join(lay.mods, name, "mod.json")) or {}
    rec = _json_at(lay.record) or {}
    prof = None
    if rec.get("profile"):
        _, core, _, _ = mergeinstall._mm()
        prof = _json_at(core.profile_path(lay, rec["profile"]))
    if not prof or name not in prof.get("mods", []):
        return meta.get("build_hash"), "%s is not in the profile installed in %s (%s): Play installs it" % (project, lay.dropzone, rec.get("profile"))
    return meta.get("build_hash"), None


def without_new_joins(new, old):
    """The curves `new` without the junction rows the curves `old` (the installed build) do not have. A new join needs a new road object (the other road is
    split at the node), a junction model and a graph node: the settle's. Until then the roads go live as plain roads, which is exact for the road that was moved
    (its end lies on the node already, and an end at a T keeps the straight handle of a dead end)."""
    had = {cv["name"]: [json.dumps(j, sort_keys=True) for j in cv.get("junctions") or []] for cv in old}
    out = []
    for cv in new:
        rows = cv.get("junctions") or []
        keep = [j for j in rows if json.dumps(j, sort_keys=True) in had.get(cv["name"], [])]
        if len(keep) != len(rows):
            cv = dict(cv, junctions=keep)
            if not keep:
                del cv["junctions"]
        out.append(cv)
    return out


def drop_joins(cvs, names):
    """The curves `cvs` without their junction rows to roads that are not in `names`."""
    out = []
    for cv in cvs:
        rows = cv.get("junctions") or []
        keep = [j for j in rows if (j.get("to") or {}).get("road") is None or j["to"]["road"] in names]
        out.append(cv if len(keep) == len(rows) else dict(cv, junctions=keep))
    return out


OBJECTS_PER_BUNDLE = 64    # road objects per `lo add` file (the DLL takes 256; its answer names every object)


def pack_pieces(stroke, layer, pieces, junctions=()):
    """An RLP1 piece file (RL doc §3.5a): "RLP1", u32 json_len, JSON {stroke, layer, pieces: [{oid, name, loc, world, spline {offset, n},
    arrays {ten names: {offset, n}}, fade, file_crc}]}, then per piece its spline (f32 x, y, z, w per control point, both handles) and its
    ten arrays (f32, opacity / texture_index u8; n 0 = empty), each blob 16-byte aligned, offsets from the first byte after the JSON."""
    import r6_build
    blobs, metas = [], []
    off = 0

    def blob(b):
        nonlocal off
        o = off
        blobs.append(b)
        off += (len(b) + 15) & ~15
        return o
    for p in pieces:
        sp = np.ascontiguousarray(p["spline"], "<f4")
        m = {"oid": p["oid"], "name": p["name"], "loc": p["loc"], "world": [float(v) for v in p["world"]],
             "spline": {"offset": blob(sp.tobytes()), "n": int(sp.shape[0])}, "arrays": {}, "fade": [float(v) for v in p["fade"]],
             "file_crc": p.get("file_crc")}
        for key, _, byte in r6_build.ROAD_ARRAYS:
            v = p["arrays"][key]
            m["arrays"][key] = {"offset": blob(bytes(v) if byte else np.asarray(v, "<f4").tobytes()), "n": len(v)}
        metas.append(m)
    meta = {"stroke": stroke, "layer": layer, "pieces": metas}
    if junctions:                                             # RL-9 (build/rl9/contract.md §1): after the pieces' data
        import junction_place
        jm, jb = junction_place.rlp1_entries(junctions, offset=off)
        meta["junctions"] = jm
        blobs += jb
    return pack(RLP1, meta, blobs)


def read_pieces(data):
    """The pieces of an RLP1 file's bytes, decoded: [{oid, name, loc, world, spline (N, 4) float32, arrays {name: list}, fade, file_crc}]."""
    import r6_build
    meta, body = unpack(data, RLP1)
    out = []
    for m in meta["pieces"]:
        sp = m["spline"]
        p = dict(m, spline=np.frombuffer(body, "<f4", count=4 * sp["n"], offset=sp["offset"]).reshape(-1, 4), arrays={})
        for key, _, byte in r6_build.ROAD_ARRAYS:
            a = m["arrays"][key]
            raw = body[a["offset"]:a["offset"] + a["n"] * (1 if byte else 4)]
            p["arrays"][key] = list(raw) if byte else list(np.frombuffer(raw, "<f4").astype(float))
        out.append(p)
    return meta, out


def piece_key(v):
    """What the game holds of a road piece, as one comparable value: the RTPC bytes RL-1 writes (world, spline, arrays, fade)."""
    return (tuple(v["world"]), np.ascontiguousarray(v["spline"], "<f4").tobytes(),
            tuple((k, tuple(v["arrays"][k])) for k in sorted(v["arrays"])), tuple(v["fade"]))


def bundle_parts(data):
    """[(entry name, bytes or None (a reference), size)] of a .nl's bytes (raw SARC or AAF), in file order."""
    from asset_bundles import sarc_entries
    from asset_names import aaf_decompress
    d = aaf_decompress(data)
    ents = sarc_entries(d)
    if ents is None:
        raise ValueError("not a SARC bundle")
    return [(n, d[o:o + s] if o else None, s) for n, o, s in ents]


def is_road_node(n):
    """A CRoadObject of a roads location (what the live path sends): a spline and an object id."""
    import r6_build
    return n.get(r6_build.SPLINE) is not None and n.get(r6_build.OID) is not None


def same_tree(a, b):
    """Two lists of RTPC nodes are equal (names, props, children)."""
    return len(a) == len(b) and all(x.name == y.name and x.props == y.props and same_tree(x.children, y.children) for x, y in zip(a, b))


def rlp1_props():
    """The property hashes of a road piece that `rl set` writes (RLP1): world, spline, the ten arrays, the fade."""
    import r6_build
    return {r6_build.WORLD, r6_build.SPLINE, r6_build.FADE_MIN, r6_build.FADE_MAX} | {h for _, h, _ in r6_build.ROAD_ARRAYS}


def same_beyond_rlp1(a, b):
    """Two road pieces' nodes are the same object but for what `rl set` writes (class, flags, size, name, ..., children)."""
    rlp1 = rlp1_props()
    return (a.name == b.name and [p for p in a.props if p[0] not in rlp1] == [p for p in b.props if p[0] not in rlp1]
            and same_tree(a.children, b.children))


def is_junction_node(n):
    """A CJunctionObject of a roads location (RL-9: what the piece file's "junctions" re-pose)."""
    import junction_place
    return n.get(junction_place.CLASS) == b"CJunctionObject"


def _f32(a):
    return None if a is None else np.ascontiguousarray(a, "<f4").tobytes()


def same_junction(held, e):
    """The game shows junction entry `e` (junction_place.live_entries) when it holds `held` ({"show", "world", "palette"}): the same
    show, and with show the same world and palette float32 bytes."""
    if bool(held["show"]) != bool(e["show"]):
        return False
    return not e["show"] or (_f32(held["world"]) == _f32(e["world"]) and _f32(held["palette"]) == _f32(e["palette"]))


def junction_crc(e):
    import junction_place
    return junction_place.crc(e["world"], e["palette"])


_SCHEMA = []


def saved_types(entities):
    """The road / rail entities as the editor sends them, with the number types the builder reads from the saved project: Godot's
    JSON.parse_string (live_roads.gd entities_of) makes every number a float, while the project file keeps ints where the editor's value is
    an int (JsonOut): the props the schema types "int" (segments, trains, seeds, sort bias) and the junctions' point indices (`at`,
    `to.point`: r6_track.point_index takes an int). Those integral floats become ints again, so no builder function sees a float there
    (rl-roleplay Europe: "junction at 86.0 is not a point of its 175 points"); everything else is left as it came."""
    def as_int(v):
        return int(v) if isinstance(v, float) and v.is_integer() else v
    if not _SCHEMA:
        _editor_path()
        import jc3proj
        _SCHEMA.append({k: {q["name"] for q in d.get("props", []) if q.get("type") == "int"} for k, d in jc3proj.load_schema()["kinds"].items()})
    ints = _SCHEMA[0]
    out = []
    for e in entities:
        props = dict(e.get("props") or {})
        for k in ints.get(e.get("kind"), ()):
            if k in props:
                props[k] = as_int(props[k])
        if isinstance(props.get("junctions"), list):
            js = []
            for j in props["junctions"]:
                j = dict(j) if isinstance(j, dict) else j
                if isinstance(j, dict):
                    if "at" in j:
                        j["at"] = as_int(j["at"])
                    if isinstance(j.get("to"), dict) and "point" in j["to"]:
                        j["to"] = dict(j["to"], point=as_int(j["to"]["point"]))
                js.append(j)
            props["junctions"] = js
        out.append(dict(e, props=props))
    return out


def _editor_path():
    ed = os.path.normpath(os.path.join(HERE, "..", "editor"))
    if ed not in sys.path:
        sys.path.insert(0, ed)


class LiveShape:
    """The ground before any road with the live sculpt, as the build makes it: terrain_sites.bake's steps (the layer's source with the sculpt under
    its seabed clamp and edge fade, the shore remap, the pads) on the tiles the editor changes. pads.npy + the sculpt delta is that ground only
    where none of these acts: near the waterline the shore remap moved a drawn sandbar by up to 1.15 m at the settle (2026-12-28).

    Everything is read when the binding is made (decision #4). `check` compares the build's own sculpt through here with pads.npy, tile by
    tile, before the tile is used: a tile that does not come out as built (another version's build) keeps the plain delta."""

    def __init__(self, hdir, hm):
        import terrain_sculpt
        import terrain_sites
        with open(os.path.join(hdir, "bake.json"), encoding="utf-8") as fh:
            spec = json.load(fh)
        self.hm, self.shore, self.vanilla = hm, spec["shore"], spec["vanilla"]
        self.st = terrain_sites.Sites(spec["sites"])
        cells = tuple(spec["cells"])
        self.H = terrain_sites.source(spec["src"], self.st.cell[0], self.st.cell[1], spec["hm_range"], cells, spec["fade"], spec["lower"], spec["vanilla"],
                                      spec["sculpt"])
        self.st.resolve(self.H)                               # (a pad without a height keeps the build's: the house on it stands there)
        self.built = terrain_sculpt.Deltas(spec["sculpt"] or "", hm.x0, hm.z0, cells)
        self.live = {}                                        # (i, j) of a sculpt tile -> the layer's sculpt there now (float32)
        self.good = {}                                        # (px, pz) -> pads.npy came out of `nodes` with the build's sculpt

    def built_tile(self, key):
        n = -1 if not self.built or not (0 <= key[1] < self.built.index.shape[0] and 0 <= key[0] < self.built.index.shape[1]) else self.built.index[key[1], key[0]]
        return None if n < 0 else self.built.stack[n]

    def deltas(self, x0, z0, live):
        """terrain_sculpt.Deltas of the sculpt tile whose first node is (x0, z0) and its next ones (what a query at the tile's nodes reads), or None."""
        i, j = int(round((x0 - self.hm.x0) / STEP)) // TILE, int(round((z0 - self.hm.z0) / STEP)) // TILE
        got = {}
        for key in ((i, j), (i + 1, j), (i, j + 1), (i + 1, j + 1)):
            t = self.live.get(key) if live else None
            t = self.built_tile(key) if t is None else t
            if t is not None:
                got[key] = t
        d = copy.copy(self.built)
        d.tiles, d.stack = got, np.stack(list(got.values())) if got else None
        d.index = np.full((j + 2, i + 2), -1, np.int32)
        for n, (a, b) in enumerate(got):
            d.index[b, a] = n
        return d if got else None

    def nodes(self, x0, z0, live=True):
        """Metres above sea (float32, row = z from z0) of the 256 x 256 nodes from (x0, z0), with the live sculpt or the build's."""
        import terrain_gen
        import terrain_sites
        self.H.sculpt = self.deltas(x0, z0, live)
        X, Z = np.meshgrid(x0 + STEP * np.arange(TILE), z0 + STEP * np.arange(TILE))
        y = self.H(X, Z)
        if self.shore and not self.vanilla:
            y = terrain_gen.SEA + terrain_sites.shore(y - terrain_gen.SEA, *self.shore)
        y = self.st.apply(y, X, Z, self.st.near_sites(X[0, 0], Z[0, 0], X[0, -1], Z[-1, 0]))
        return (y - terrain_gen.SEA).astype(np.float32)

    def effect(self, tile, box, p, sculpt, now=None):
        """float64 (256, 256): what the live sculpt does to pads.npy on the tile (px, pz): `box` = LiveRoads.tile_box's, p = pads.npy there (row = z, NaN
        off the layer), sculpt = the tile's plain delta, now = the layer's sculpt itself (None: the build's + the delta)."""
        r0, c0, _ = box
        x0, z0 = self.hm.x0 + STEP * c0, self.hm.z0 + self.hm.depth - STEP * (r0 + TILE - 1)
        key = (c0 // TILE, int(round((z0 - self.hm.z0) / STEP)) // TILE)
        on = ~np.isnan(p)
        if tile not in self.good:
            self.good[tile] = bool(np.array_equal(self.nodes(x0, z0, live=False)[on], p[on].astype(np.float32)))
        if not self.good[tile]:
            return np.asarray(sculpt, np.float64)
        b = self.built_tile(key)
        self.live[key] = np.asarray(now if now is not None else sculpt if b is None else b + sculpt, np.float32)
        return np.where(on, self.nodes(x0, z0).astype(np.float64) - np.where(on, p, 0.0), 0.0)


class LiveRoads:
    """RL-3: the roads of one built layer as the game holds them live, and the ground under them.

    Bound to a build (BUILD_DIR/manifest.json names the project) and one island layer: its `pads.npy` (the ground before any road) and
    `heightmap.npy` (the installed bake) memory-mapped when big, the build's curve files as the live curve set (build order), the tracks step's
    road specs, and per curve its corridor member (dense line, bank widths, the nodes each sample reaches): the spatial index that picks the
    curves a window needs in a millisecond. The worker's sculpt tiles (the live sculpt delta) stay apart; the TOTAL tiles the LT payloads are
    made from are composed here (RL doc §2):

        total = bake(pads + sculpt, live curves) - heightmap.npy

    per node, which is the sculpt's effect wherever no corridor reaches (bit for bit: there the node's value is taken as it is). The effect is what the
    layer's own bake makes of the sculpt (LiveShape: seabed, edge fade, shore remap, pads), the plain delta for a build without bake.json. The tiles
    are float64, so heightmap.npy + total rounded to float32 is the heightmap the next build writes (live_heightmap)."""

    def __init__(self, worker, build_dir, layer_id=None, build_hash=None):
        _editor_path()
        import jc3proj as jp
        import r6_track
        import worldlayout
        self.w = worker
        self.build = os.path.abspath(build_dir)
        self.hash = build_hash    # the build this binding was made from (decision #4: valid while the game holds it, stale())
        mp = os.path.join(self.build, "manifest.json")
        if not os.path.exists(mp):
            raise Settle("no build of this project yet: the first Play builds it")
        man = json.load(open(mp, encoding="utf-8"))
        self.project = man.get("project")
        pp = man["project_path"]
        self.proj = jp.Project(pp if os.path.isabs(pp) else os.path.join(WS, pp))
        lays = [l for l in self.proj.layers if l.get("kind") == "island" and l.get("enabled", True) and (not layer_id or l["id"] == layer_id)]
        if len(lays) != 1:
            raise Settle("layer %s is not one island layer of %s" % (layer_id, self.proj.name))
        self.layer = lays[0]
        w = self.proj.world
        worldlayout.configure(w["size"], w["origin"], tuple(w["maps"]), w["pda_size"])
        ox, oz = jp.layer_origin(self.layer)
        self.cell = (int((ox - worldlayout.OX) // worldlayout.CELL12), int((oz - worldlayout.OZ) // worldlayout.CELL12))
        work = os.path.join(self.build, "layers", os.path.basename(self.layer["_dir"]), "work")    # a build of several island layers
        self.work = work if os.path.isdir(work) else os.path.join(self.build, "work")
        hdir = os.path.join(self.work, "heightmap")
        self.pads_path, self.h_path = os.path.join(hdir, "pads.npy"), os.path.join(hdir, "heightmap.npy")
        if not (os.path.exists(self.pads_path) and os.path.exists(self.h_path)):
            raise Settle("the build has no baked ground (pads.npy / heightmap.npy): the next Play builds it")
        self.open_files()
        self.effects = {}         # (px, pz) -> (the sculpt tile it was made from, LiveShape.effect: float64)
        self.shape = LiveShape(hdir, self.hm) if os.path.exists(os.path.join(hdir, "bake.json")) else None
        lst = os.path.join(hdir, "curves.txt")                # the build's order (the bake applies the curves in it)
        if os.path.exists(lst):
            names = [os.path.basename(l.strip())[:-len(".curve.json")] for l in open(lst, encoding="utf-8") if l.strip()]
        else:                                                 # a build before curves.txt: the project's order (heightmap.curves)
            ents = [e for e in self.layer["_entities"] if e["kind"] in ("road", "rail")]
            names = [cv["name"] for _, cv, _ in self.specs(ents)[1]] if ents else []
            names = [n for n in names if os.path.exists(os.path.join(hdir, n + ".curve.json"))]    # (a road saved since the build is not one of its)
        self.cvs = [json.load(open(os.path.join(hdir, n + ".curve.json"))) for n in names]
        self.nets, self.classes = r6_track.resolve(self.cvs)
        spec = os.path.join(self.work, "tracks", "spec.json")
        spec = json.load(open(spec, encoding="utf-8")) if os.path.exists(spec) else {}
        self.cfgs = {c.get("entity", c.get("name")): c for c in spec.get("roads", [])}
        self.loc_cfg = spec.get("road_location")
        self.built = {cv["name"] for cv in self.cvs}   # the roads and rails of the installed build; any other road of `cvs` was drawn since (its objects: `added`)
        self.added = {}           # oid -> {"loc", "node", "crc", "road"} of the pieces of drawn roads: objects the game got as such (`lo add`), as sent
        self.rows, self.sent_rows = None, {}     # the installed location index's rows; location -> (lo, hi) of the row sent for the added pieces
        self.stand_in = {}        # location the game does not have (the layer's first road, a cell's) -> the live location its pieces stand in until the settle
        self.members = {}         # curve name -> (key, CorridorMember, reach box (r0, r1, c0, c1) or None, tiles its ground lies on)
        self.files = {}           # location -> {oid: road_values} of the installed .nl (the build's out)
        self.raw = {}             # location -> that .nl's bytes as read (what the game loaded: R2a `roads_held` compares a new build with it)
        self.held = {}            # oid -> road_values the game holds now (the installed file's until a piece is sent)
        self.pending = set()      # roads whose pieces a preview sent since the last final op (the final op sends them as committed)
        self.unsure = set()       # review #3: oids the game may not hold (`ack` "oids"): the next op sends them whatever `held` says
        self.resend = set()       # their roads (the next op includes them even when they did not move)
        self.road_of = {}         # oid -> road (curve name) of every piece sent
        self.jfiles = {}          # RL-9: location -> {junction oid: junction_place.installed() values + "loc"} of the installed .nl
        self.jheld = {}           # junction oid -> {"show", "world", "palette", "crc"} the game holds since this binding sent it
        self.jroads = {}          # junction oid -> the roads at its node (`ack` false on it: their next op sends it again)
        self.old_junc = None      # (road order, {node key: the binding's plan object}, roads covered, nets, classes): live_entries' old side
        self.sites_file = os.path.join(hdir, "sites.json")   # the build's sites (pads + corridors) its terrain step read
        self.sites_spec = None    # that file, read on the first corridor a final op moves
        self.live_corridors = {}  # RL-4: corridor name -> its terrain_sites entry as the live curves make it (only the moved ones)
        self.sites_v = 0          # bumped when live_corridors changes
        self.sites_out = None     # the folder of the last final op (the live sites file goes there)
        self.sites_written = None  # (sites_v, path) of the live sites file last written
        self.material_rects = []  # world rects round the corridor changes no `roads_material` op has made yet (RL-4)
        self.veg_rects = []       # the same rects no `roads_veg` op has looked at yet (RL-10)
        self.touched = []         # world rects paint and road corridors changed since the last bake_inputs()
        self.seen = {}            # TOTAL tile -> the array the last bake_inputs() handed over
        # the inputs' number (from the clock: lt_bake.py outlives a restarted worker and must not take its first inputs for ones it has seen), every
        # box changed since the bind, the last inputs
        self.bake_id, self.bake_all, self.bake_last = int(time.time()) * 10, [], None
        self.s3d_boxes = []                                   # where strokes of the 3D sculpt came or went since the build (bake_inputs)
        self.snaps = {}           # inputs number -> the TOTAL tiles in them (`baked`)
        self.live_hm = None       # the live heightmap file of the last inputs
        self.live_prev = None     # the one before it (lt_bake may still read it; the next version removes it)
        self.s3d_log = None       # the 3D sculpt log (bytes) of the last inputs
        self.patch_keys = self.read_patch_keys()
        self.graph = None         # RL-7: (adf, lib, decoded values, index of the network's first edge) of the live road graph
        self.graph_roads = set()  # roads whose graph edges changed since the last `roads_graph` write
        self.graph_reload = False  # a graph node moved since then (the game needs the graph before the settle)
        self.graph_off = None     # why the graph cannot follow live any more (until the next bind): the settle writes it
        self.seq = 0
        self.ground_v = None
        self._beds = None         # (the curves they are of, log bytes): beds()
        self.beds_out = None      # the beds of the last bake_inputs() (None: none yet, the build's)
        self._surf = None         # (key, sculpt3d_surface.Surfaces) of the follow roads' 3D sculpt (surfaces())
        self._s3d_text = None     # ((path, mtime, size), text) of the last log file the editor sent
        self._laid = None         # (request, sub-build, specs, curves) of the lines the last `roads` op laid: heights()
        t0 = time.perf_counter()
        self.index(self.cvs, self.nets, commit=True)
        import road_rules
        self.lines = road_rules.Lines(self.cvs, self.nets)     # the crossing hint's dense lines, kept between edits: made now (Europe
        for k in range(len(self.lines)):                       # 0.3 s), not when the first failing rule asks for all of them; and their
            self.lines[k]                                      # boxes, which road_rules.affected tests every road by (review #6)
            self.lines.box(k)
        if any(cl["ends"] in (3, 4) for cl in self.classes.values()):
            import r6_build
            r6_build.store()                                   # the archive the junction models come from (0.6 s to open): now, not on the first drag
        # decision #4: everything the binding reads of the build folder is read now: a later build replaces these files (the binding must keep
        # answering for the install the game holds, also when that build is cancelled half way)
        self.build_sites()
        netp = os.path.join(self.work, "tracks", "network.json")
        self.net_gids = None
        if os.path.exists(netp):
            with open(netp, encoding="utf-8") as fh:
                self.net_gids = [gid for r in json.load(fh)["roads"] for gid in r["edges"]]
        self.ms_bind = round(1000 * (time.perf_counter() - t0), 1)

    # -- the live bake's inputs (lt_bake.py)
    def read_patch_keys(self):
        """{patch name: inputs key (terrain_gen.patch_inputs)} of the files of the build the game holds, from its terrain passes' reports; {} for a
        vanilla-base layer. Read at the bind: a later build of the folder replaces the reports, the game keeps its files."""
        d, out = os.path.join(self.work, "terrain"), {}
        for name in sorted(os.listdir(d)) if os.path.isdir(d) else ():
            if name.startswith("gen_") and name.endswith(".json") and not name.endswith(".args.json"):
                with open(os.path.join(d, name), encoding="utf-8") as f:
                    out.update({p.split(".")[0]: os.path.basename(e["cache"]).split(".")[1] for p, e in json.load(f).items() if e.get("cache")})
        p = os.path.join(d, "sculpt3d.jsonl")
        self.s3d_built = open(p, "rb").read() if os.path.exists(p) else b""
        return out

    def bake_inputs(self, out, log_path=None):
        """The live state as a build pass's inputs, files in `out`: {"id", "hash" (the build the game holds), "dir" (the folder with work/terrain),
        "keys" (read_patch_keys as a file), "boxes" (world boxes changed since the last call), "all" (since the bind), "heightmap" or "tiles" (a
        mapped layer), "sites", "paint", "sculpt3d"}; an input that is the build's own is left out. The same dict again when nothing changed."""
        import sculpt_log
        import terrain_sculpt3d
        if not self.patch_keys:
            raise Settle("the build has no generated terrain passes (a vanilla-base layer, or built before the patch cache)")
        new, self.touched = [list(b) for b in self.touched], []
        self.beds_out = self.beds()
        moved = [k for k in set(self.w.tiles) | set(self.seen) if self.w.tiles.get(k) is not self.seen.get(k)]
        for k in moved:                                       # the box of the nodes that moved (node [j, i] at x + 2 i, z + 2 j)
            d = np.asarray(self.w.tiles.get(k, 0.0), np.float64) - np.asarray(self.seen.get(k, 0.0), np.float64)
            j, i = np.nonzero(d.any(1))[0], np.nonzero(d.any(0))[0]
            if len(j):
                ox, oz, _size = tgv.patch_box(LOD, *k)
                new.append([ox + STEP * int(i[0]), oz + STEP * int(j[0]), ox + STEP * int(i[-1]), oz + STEP * int(j[-1])])
        log = self.s3d_log
        if log_path:                                          # (the logs in the order of steps/sculpt3d.py `logs`; the beds of the roads as they are now)
            log = sculpt_log.joined([self.tunnels(), log_path, self.beds()])
            a, b = ((self.s3d_built if self.s3d_log is None else self.s3d_log).splitlines(), log.splitlines())
            n = next((i for i, (x, y) in enumerate(zip(a, b)) if x != y), min(len(a), len(b)))
            a, b = a[n:], b[n:]                               # (what the two have in common before and after a change is the same ground)
            n = next((i for i, (x, y) in enumerate(zip(a[::-1], b[::-1])) if x != y), min(len(a), len(b)))
            a, b = a[:len(a) - n], b[:len(b) - n]
            boxes = [list(v) for v in (terrain_sculpt3d.stroke_box(json.loads(t)) for t in a + b if t.strip()) if v is not None]
            new += boxes
            self.s3d_boxes += [v for v in boxes if v not in self.s3d_boxes]
        if not new and self.bake_last is not None:
            return self.bake_last
        self.bake_id += 1
        inp = {"id": self.bake_id, "hash": self.hash, "dir": os.path.dirname(self.work), "boxes": new}
        self.bake_all += [b for b in new if b not in self.bake_all]
        inp["all"] = list(self.bake_all)
        inp["keys"] = os.path.join(out, "patch_keys_%s.json" % str(self.hash)[:12])
        if not os.path.exists(inp["keys"]):
            with open(inp["keys"], "w", encoding="utf-8") as f:
                json.dump(self.patch_keys, f)

        def fresh(name, write, old=None):                     # (a new name per version: lt_bake may still read the last one)
            p = os.path.join(out, "%s_%d_%d%s" % (name, os.getpid(), self.bake_id, ".npz" if write == self.live_tiles else ".npy"))
            write(p)
            for q in (old, old + ".json") if old else ():
                with contextlib.suppress(OSError):
                    os.remove(q)
            return p

        mapped = self.hm.mapped
        self.seen = dict(self.w.tiles)
        if not self.seen:
            pin = self.w.held_heightmap(self.build)
            if pin is not lt_ground.KEEP:
                inp["heightmap"] = pin
        elif mapped:
            pin = self.w.held_heightmap(self.build)
            if pin is not lt_ground.KEEP:
                inp["heightmap"] = pin
            inp["tiles"] = fresh("live_tiles", self.live_tiles)
        else:
            if moved or self.live_hm is None:
                old, self.live_prev = self.live_prev, self.live_hm
                self.live_hm = fresh("live_hm", self.live_heightmap, old)
            inp["heightmap"] = self.live_hm
        self.sites_out = self.sites_out or out
        for k, v in (("sites", self.write_sites()), ("paint", self.w.live_paint)):
            if v is not lt_ground.KEEP:
                inp[k] = v
        self.s3d_log = log
        if log is not None and log != self.s3d_built:
            inp["sculpt3d"] = self.log_file(out, "live_sculpt3d", log) if log.strip() else None
        self.snaps[self.bake_id] = self.seen
        for k in sorted(self.snaps)[:-8]:
            del self.snaps[k]
        self.bake_last = inp
        return inp

    @staticmethod
    def log_file(out, name, log):
        """Path in `out` of the strokes `log` (bytes), one file per content."""
        import hashlib
        p = os.path.join(out, "%s_%s.jsonl" % (name, hashlib.sha1(log).hexdigest()[:12]))
        if not os.path.exists(p):
            with open(p, "wb") as f:
                f.write(log)
        return p

    def road_strokes(self, out):
        """The strokes a build adds to the layer's own for the roads as they are live, as a file in `out`: what the game's sculpt has under and over its
        log (`s3d roads`)."""
        import sculpt_log
        return self.log_file(out, "live_roads3d", sculpt_log.joined([self.tunnels(), self.beds()]))

    def tunnels(self):
        """The strokes that bore the roads' own tunnels (RD-11): the build's file, until a build bores them anew."""
        return os.path.join(self.work, "heightmap", "tunnels.jsonl")

    def beds(self):
        """The strokes that plane the live roads' strips into sculpted ground, as log bytes (r6_track.bed_strokes; as built: work/heightmap/beds.jsonl)."""
        import r6_track
        if self._beds is None or self._beds[0] is not self.cvs:
            self._beds = (self.cvs, r6_track.stroke_lines(r6_track.bed_strokes(self.cvs, self.nets)).encode("utf-8"))
        return self._beds[1]

    def beds_moved(self):
        """Whether the beds are others than the ones the finished patches have. In a tunnel a road that moves changes nothing else of the ground."""
        if self.beds_out is None:
            p = os.path.join(self.work, "heightmap", "beds.jsonl")
            self.beds_out = open(p, "rb").read() if os.path.exists(p) else b""
        return self.beds() != self.beds_out

    # -- the build's files (mapped while bound and shared: a build replaces them under the maps, decision #4)
    def open_files(self):
        """Map (or read: r6_track.HM's size rule) the build's pads.npy and map heightmap.npy, shared (sharedfile, decision #4): a build replaces
        the files under the maps, which keep the bytes they were opened with."""
        import r6_track
        import sharedfile
        self.hm = r6_track.HM(self.pads_path, r6_track.cell_origin({"--cell": "%d,%d" % self.cell}))
        self.h = sharedfile.load(self.h_path)
        self._ground, self.ground_v = None, None
        if abs(self.hm.px - STEP) > 1e-9 or self.h.shape != (self.hm.rows, self.hm.cols):
            raise Settle("the layer's heightmap is not on the live terrain's 2 m grid (terrain.bake_res 2049)")

    def held_hash(self):
        """held_build of this binding's build and project: (hash of the build the game holds, why it is not this binding's or None)."""
        return held_build(self.build, self.project, self.w.roots[0] if self.w.roots else None)

    def stale(self):
        """The game holds another build than this binding's (an install, review #5): it must be made again. A build of the folder that runs or was
        cancelled is not one (decision #4: the binding keeps answering for the install)."""
        h, why = self.held_hash()
        return why is not None or (h is not None and h != self.hash)

    @property
    def released(self):
        return self.h is None

    def release(self):
        """Close the maps of the build's files (Windows refuses to replace a mapped file); the live state (curve set, corridors, pieces held,
        pending material / graph, the decoded graph: bytes, no file) stays. Worker.bind maps them again. Returns the paths that were mapped."""
        held = []
        if self.hm is not None and self.hm.mapped:
            held.append(self.pads_path)
        if self.h is not None:
            held.append(self.h_path)
        self.hm = self.h = self._ground = None
        self.ground_v = None
        if self._surf is not None:                            # (it reads the ground it was made on)
            self._surf[1].close()
            self._surf = None
        return held

    # -- what the build's code says about entities
    def specs(self, entities):
        """(sub-build, curves [(entity, curve spec, path)], road_check.Issues) of road / rail entities as the editor holds them: the build's own
        flattening (steps/heightmap.curves) on a project whose layer holds only them."""
        _editor_path()
        import copy as _copy
        import road_check
        from steps.context import Build
        lay = dict(self.layer)
        lay["_entities"] = entities                           # (read only: flatten copies the props it hands out)
        proj = _copy.copy(self.proj)
        proj.layers = [lay]
        b = Build(proj, os.path.join(WS, "build", "rl_live", "sub"), None, None, True, 1, layer=lay, extra_layers=False)   # (writes nothing)
        b.pool.shutdown(wait=False)
        cs, issues = road_check.line_curves(b)
        return b, cs, issues

    # -- the ground and the corridor members
    def tile_box(self, px, pz):
        """(r0, c0) of the node at tile (px, pz) node (j = 255, i = 0) in the layer's heightmap (row 0 = Z max: tile row j is node row
        R0 - j with R0 = the row of the tile's first row), and R0."""
        import worldlayout
        ox, oz = worldlayout.patch_origin(px, pz, 512)
        c0 = int(round((ox - self.hm.x0) / STEP))
        R0 = int(round((self.hm.z0 + self.hm.depth - oz) / STEP))
        return R0 - (TILE - 1), c0, R0

    def tiles_over(self, r0, r1, c0, c1):
        """The tiles (px, pz) holding the nodes rows r0:r1, columns c0:c1."""
        import worldlayout
        xs = (self.hm.x0 + STEP * c0, self.hm.x0 + STEP * (c1 - 1))
        zs = (self.hm.z0 + self.hm.depth - STEP * (r1 - 1), self.hm.z0 + self.hm.depth - STEP * r0)
        p0, p1 = worldlayout.patch_of(xs[0], zs[0], 512), worldlayout.patch_of(xs[1], zs[1], 512)
        return [(px, pz) for pz in range(p0[1], p1[1] + 1) for px in range(p0[0], p1[0] + 1)
                if 0 <= px < self.w.grid and 0 <= pz < self.w.grid]

    def overlay(self, base, tiles):
        """r6_track.Overlay of `base` with the tiles {(px, pz): (256, 256) float32, row = z} added where they lie on the layer."""
        import r6_track
        ov = r6_track.Overlay(base)
        for (px, pz), t in tiles.items():
            r0, c0, _ = self.tile_box(px, pz)
            a = np.asarray(t, np.float64)[::-1]
            q0, q1 = max(0, -r0), min(TILE, self.hm.rows - r0)
            s0, s1 = max(0, -c0), min(TILE, self.hm.cols - c0)
            if q0 < q1 and s0 < s1:
                ov.add(r0 + q0, c0 + s0, a[q0:q1, s0:s1])
        return ov

    def ground(self):
        """The ground the bake starts from: pads.npy plus the live sculpt (an HM; the plain pads while nothing is sculpted)."""
        if self.w.sculpt_v != self.ground_v:
            self.ground_v = self.w.sculpt_v
            self._ground = self.hm.with_nodes(self.overlay(self.hm.a, {k: self.effect(k) for k in self.w.sculpt})) if self.w.sculpt else self.hm
        return self._ground

    def effect(self, tile):
        """What the live sculpt of a tile does to pads.npy there (float64, row = z), None where nothing is sculpted: LiveShape.effect, kept while the
        tile's sculpt is the same array."""
        s = self.w.sculpt.get(tile)
        if s is None:
            return None
        e = self.effects.get(tile)
        if e is None or e[0] is not s:
            if self.shape is None:
                v = np.asarray(s, np.float64)
            else:
                box = self.tile_box(*tile)
                p = np.full((TILE, TILE), np.nan)
                q0, q1 = max(0, -box[0]), min(TILE, self.hm.rows - box[0])
                s0, s1 = max(0, -box[1]), min(TILE, self.hm.cols - box[1])
                if q0 < q1 and s0 < s1:
                    p[q0:q1, s0:s1] = self.hm.a[box[0] + q0:box[0] + q1, box[1] + s0:box[1] + s1]
                v = self.shape.effect(tile, box, p[::-1], s, self.w.sculpt_now.get(tile))
            e = self.effects[tile] = (s, v)
        return e[1]

    def surfaces(self, path, b, cvs):
        """sculpt3d_surface.Surfaces of the layer's 3D sculpt over the live ground (None: no stroke), for the follow roads among `cvs`: the log the
        editor sends (`sculpt3d`: its strokes now, saved or not), else the project's saved log (an older editor). Their spec's `sculpt3d` key is
        made from that same log (steps/heightmap.curves' rule). Kept while the log and the ground are the same (the kernel's replay: about 0.5 s
        for 46 strokes)."""
        import sculpt3d_surface
        if path:
            st = os.stat(path)
            if self._s3d_text is None or self._s3d_text[0] != (path, st.st_mtime_ns, st.st_size):
                with open(path, encoding="utf-8") as fh:
                    self._s3d_text = ((path, st.st_mtime_ns, st.st_size), fh.read())
            text = self._s3d_text[1]
        else:
            from steps import heightmap
            text = heightmap.sculpt3d_text(b)
        sculpt3d_surface.mark(cvs, text)
        if not text.strip():
            return None
        k = (sculpt3d_surface.digest(text), self.ground_v, id(self._ground))
        if self._surf is None or self._surf[0] != k:
            if self._surf is not None:
                self._surf[1].close()
            self._surf = (k, sculpt3d_surface.Surfaces(self.ground(), text))
        return self._surf[1]

    def live_heightmap(self, path):
        """Write the heightmap the next build makes of the live state to `path` (.npy, float32, its extent sidecar with it): heightmap.npy with the TOTAL
        tiles. (A mapped layer is too big to write per edit: live_tiles.)"""
        import shutil
        a = np.array(self.h, np.float32)
        for r, c, nodes in self.total_nodes():
            a[r:r + nodes.shape[0], c:c + nodes.shape[1]] = nodes
        np.save(path, a)
        if os.path.exists(self.h_path + ".json"):
            shutil.copyfile(self.h_path + ".json", path + ".json")

    def total_nodes(self):
        """[(row, column, float32 nodes)] of the TOTAL tiles on the layer: heightmap.npy + the tile, rounded as the bake rounds."""
        out = []
        for (px, pz), t in self.w.tiles.items():
            r0, c0, _ = self.tile_box(px, pz)
            q0, q1 = max(0, -r0), min(TILE, self.hm.rows - r0)
            s0, s1 = max(0, -c0), min(TILE, self.hm.cols - c0)
            if q0 < q1 and s0 < s1:
                h = np.asarray(self.h[r0 + q0:r0 + q1, c0 + s0:c0 + s1], np.float64)
                out.append((r0 + q0, c0 + s0, (h + np.asarray(t, np.float64)[::-1][q0:q1, s0:s1]).astype(np.float32)))
        return out

    def live_tiles(self, path):
        """The nodes of live_heightmap as blocks (npz: "at" rows / columns, "n<k>" nodes), for a mapped layer (lt_bake.overlay)."""
        nodes = self.total_nodes()
        with open(path, "wb") as f:
            np.savez(f, at=np.array([(r, c) for r, c, _ in nodes], np.int64).reshape(-1, 2), **{"n%d" % k: a for k, (_, _, a) in enumerate(nodes)})

    def live_nodes(self):
        """The heightmap the game shows now, as nodes: heightmap.npy plus the TOTAL tiles."""
        return self.overlay(self.h, self.w.tiles) if self.w.tiles else self.h

    def member(self, k, cvs, nets, alone, cache=None):
        """((cv, net, alone), CorridorMember, reach box, tiles) of curve k of a network; from the cache when the curve is the same there
        (r6_track.same_curve) and baked the same way (a step of its own or not): r6_track.bake_members' rule, the identity curve_diff reads."""
        import r6_track
        cv, net, al = cvs[k], nets[k], bool(alone[k])
        hit = (cache if cache is not None else self.members).get(cv.get("name"))
        if hit is not None and hit[0][2] == al and r6_track.same_curve(hit[0][:2], (cv, net)):
            return hit
        m = r6_track.CorridorMember(self.ground(), cv, r6_track.bake_dense(cv, net, al))
        return self.with_box((cv, net, al), m)

    def with_box(self, key, m):
        import worldlayout
        ok = (m.r0 < m.r1) & (m.c0 < m.c1) & ~m.deck
        box = (int(m.r0[ok].min()), int(m.r1[ok].max()), int(m.c0[ok].min()), int(m.c1[ok].max())) if ok.any() else None
        tiles = set()
        if len(m.D):
            P = m.D[::4]
            for dx in (-TILE_REACH, 0.0, TILE_REACH):
                for dz in (-TILE_REACH, 0.0, TILE_REACH):           # worldlayout.patch_of on every point at once (the same floor)
                    t = np.stack([(P[:, 0] + dx - worldlayout.OX) // 512, (P[:, 2] + dz - worldlayout.OZ) // 512], 1).astype(np.int64)
                    tiles |= set(map(tuple, np.unique(t, axis=0).tolist()))
        return (key, m, box, tiles)

    @staticmethod
    def alone(nets):
        """{curve index: True when the bake applies it as a step of its own} (r6_track.bake_steps: joined curves are one step)."""
        import r6_track
        return {i: len(st) == 1 for st in r6_track.bake_steps(nets) for i in st}

    def index(self, cvs, nets, commit=False):
        """The members of every curve of a network (cached ones reused): {curve index: entry}. commit: they become the cache."""
        alone = self.alone(nets)
        out = {k: self.member(k, cvs, nets, alone) for k in range(len(cvs))}
        if commit:
            self.members = {cvs[k].get("name"): e for k, e in out.items()}
        return out

    def block_box(self, k):
        B = ROAD_BLOCK
        return k[0] * B, min((k[0] + 1) * B, self.hm.rows), k[1] * B, min((k[1] + 1) * B, self.hm.cols)

    def reaching(self, entries, boxes):
        """The curve indices whose member reaches any of the node boxes."""
        out = {}
        for k, e in entries.items():
            rb = e[2]
            if rb is not None and any(rb[0] < r1 and r0 < rb[1] and rb[2] < c1 and c0 < rb[3] for r0, r1, c0, c1 in boxes):
                out[k] = e[1]
        return out

    # -- composing the TOTAL tiles
    def compose(self, boxes, baked):
        """The TOTAL tiles on the node boxes recomputed from the ground, the bake of the blocks `baked` ({key: (box, float64 nodes)}) and the
        installed heightmap: {(px, pz): new tile} (the worker's tiles are not changed: the caller applies them)."""
        touched = {}
        bk = list(baked.values())
        for r0, r1, c0, c1 in boxes:
            for px, pz in self.tiles_over(r0, r1, c0, c1):
                tr0, tc0, R0 = self.tile_box(px, pz)
                a0, a1 = max(r0, tr0, 0), min(r1, tr0 + TILE, self.hm.rows)
                b0, b1 = max(c0, tc0, 0), min(c1, tc0 + TILE, self.hm.cols)
                if a0 >= a1 or b0 >= b1:
                    continue
                p = np.asarray(self.hm.a[a0:a1, b0:b1], np.float64)
                h = np.asarray(self.h[a0:a1, b0:b1], np.float64)
                j0, j1, i0, i1 = R0 - (a1 - 1), R0 - a0 + 1, b0 - tc0, b1 - tc0          # tile rows j1-1 .. j0 = node rows a0 .. a1-1
                s = self.effect((px, pz))
                d = np.zeros(p.shape) if s is None else np.asarray(s, np.float64)[j0:j1, i0:i1][::-1]
                g = p + d
                b = g.copy()
                for (q0, q1, e0, e1), a in bk:
                    u0, u1, v0, v1 = max(a0, q0), min(a1, q1), max(b0, e0), min(b1, e1)
                    if u0 < u1 and v0 < v1:
                        b[u0 - a0:u1 - a0, v0 - b0:v1 - b0] = a[u0 - q0:u1 - q0, v0 - e0:v1 - e0]
                tot = np.where((b == g) & (h == p), d, b.astype(np.float32).astype(np.float64) - h)
                t = touched.get((px, pz))
                if t is None:
                    t = self.w.tiles.get((px, pz))
                    t = np.zeros((TILE, TILE)) if t is None else np.array(t, np.float64)
                t[j0:j1, i0:i1] = tot[::-1]
                touched[(px, pz)] = t
        return touched

    def sculpt_changed(self, tiles):
        """The live sculpt changed on `tiles`: their TOTAL tiles again, and the nodes the banks of the curves on them reach (a bank's width
        follows the ground under its sample). Returns the tiles written."""
        import r6_track
        import road_window
        with contextlib.redirect_stdout(io.StringIO()):
            boxes = []
            for px, pz in tiles:
                r0, c0, _ = self.tile_box(px, pz)
                boxes.append((max(r0, 0), min(r0 + TILE, self.hm.rows), max(c0, 0), min(c0 + TILE, self.hm.cols)))
            B = ROAD_BLOCK                                    # (the tiles' own nodes: every block they lie on)
            keys = {(br, bc) for r0, r1, c0, c1 in boxes if r0 < r1 and c0 < c1
                    for br in range(r0 // B, (r1 - 1) // B + 1) for bc in range(c0 // B, (c1 - 1) // B + 1)}
            new, old_m, new_m = {}, {}, {}
            alone = self.alone(self.nets)
            for k, cv in enumerate(self.cvs):
                e = self.members.get(cv.get("name"))
                if e is not None and e[3] & set(tiles):
                    m = self.member(k, self.cvs, self.nets, alone, cache={})          # the same curve on the new ground
                    new[cv.get("name")] = m
                    old_m[k], new_m[k] = e[1], m[1]
            if new_m:                                         # the samples whose bank follows the new ground (review #6: curve_diff)
                net = (self.cvs, self.nets, self.classes)
                d = r6_track.curve_diff(net, net, members=(old_m, new_m))
                boxes += d.windows()
                keys |= d.blocks(B)
            self.members.update(new)
            ents = {k: self.members[cv.get("name")] for k, cv in enumerate(self.cvs)}
            mem = self.reaching(ents, [self.block_box(k) for k in keys])
            baked = {}
            if mem:
                w = road_window.window(self.ground(), self.cvs, self.nets, self.classes, keys=keys, block=ROAD_BLOCK, members=mem, check=set())
                baked = w["baked"]
            got = self.compose(boxes, baked)
            self.w.tiles.update(got)
            return set(got)

    # -- roads drawn since the install
    def drawn(self, name):
        """The road `name` is not in the installed build: its pieces are objects this binding makes (and may take away again)."""
        return name not in self.built

    def line_changes(self, new, live):
        """(names new to the binding, names it has that are gone) of the curves `new`. Raises Settle for what does not follow live: a line of the
        installed build that is gone, a new rail, another order; and any new road when the request cannot take objects (`live` false)."""
        was, now = [cv["name"] for cv in self.cvs], [cv["name"] for cv in new]
        fresh, gone = [n for n in now if n not in was], [n for n in was if n not in now]
        if ([n for n in was if n in now] != [n for n in now if n in was] or any(not self.drawn(n) for n in gone)
                or (fresh and (not live or any(cv["kind"] != "road" for cv in new if cv["name"] in fresh)))):
            raise Settle("roads or rails were added, removed or reordered")
        return fresh, gone

    def row(self, loc):
        """The row of location `loc` in the location index the game loaded (the first --root holding it, as `installed`), or None."""
        import propfile
        import r6_build
        if self.rows is None:
            rel = self.loc_cfg["index"].split("/")
            p = next((q for q in (os.path.join(r, *rel) for r in self.w.roots) if os.path.isfile(q)), os.path.join(self.build, "out", *rel))
            self.rows = {}
            if os.path.isfile(p):
                with open(p, "rb") as fh:
                    self.rows = propfile.Reader(fh.read()).node()["children"]
        return self.rows.get(r6_build.HX(loc))

    def grown_rows(self, pieces):
        """The index rows the locations of `pieces` need now (objects_place.grown_row + "title"), those the game has left out: a location streams
        by its row's box and distances, so a road drawn or moved outside the built box must grow it. Returns (rows, {loc: box})."""
        import objects_place
        import r6_build
        rows, boxes = [], {}
        for loc in sorted({p["loc"] for p in pieces}):
            D = np.vstack([p["dense"] for p in pieces if p["loc"] == loc])
            r = self.row(loc)
            if r is None and loc not in self.sent_rows:       # (the stand-in's row is written with it)
                continue
            lo, hi = self.sent_rows.get(loc) or objects_place.row_values(r)[:2]
            if (D.min(0) < lo).any() or (D.max(0) > hi).any():              # (a piece just inside needs no new row: the reset it brings is not free)
                nlo, nhi = np.minimum(lo, D.min(0) - r6_build.ROW_MARGIN), np.maximum(hi, D.max(0) + r6_build.ROW_MARGIN)
                boxes[loc] = (nlo, nhi)
                rows.append(dict(objects_place.grown_row(r, loc, nlo, nhi), title=self.stand_in.get(loc, loc)))
        return rows, boxes

    def write_stand_ins(self, pieces, where):
        """For each location of the drawn `pieces` the game does not have (no index row: the layer's first road, a cell's): an empty live location
        (live_house.FOLDER, a name no session used) in the game's dropzone and its index row (a small world.bin for `world locadd`). The settle writes the
        real one; the editor takes this one away then. Returns ([{"title", "files", "locadd"}], {location: title}, {location: box})."""
        import secrets
        import live_house
        import propfile
        import r6_build
        from asset_test import sarc_write
        new, titles, boxes = [], {}, {}
        for loc in sorted({p["loc"] for p in pieces}):
            if self.row(loc) is not None or loc in self.stand_in:
                continue
            D = np.vstack([p["dense"] for p in pieces if p["loc"] == loc])
            lo, hi = D.min(0) - r6_build.ROW_MARGIN, D.max(0) + r6_build.ROW_MARGIN
            title = "%sroads_%s" % (live_house.FOLDER, secrets.token_hex(6))
            nl = os.path.join(where["dir"], *(title + ".nl").split("/"))
            row = os.path.join(where["dir"], *where["path"].strip("/").split("/"), title.rsplit("/", 1)[1] + ".locadd.bin")
            for f, data in ((nl, sarc_write([(title + ".blo", r6_build.roads_blo([]), None)])),
                            (row, propfile.write_node({"values": {}, "children": {r6_build.HX(title): r6_build.index_row(title, lo, hi)}}))):
                os.makedirs(os.path.dirname(f), exist_ok=True)
                with open(f, "wb") as fh:
                    fh.write(data)
            new.append({"title": title, "file": nl, "locadd": row})
            titles[loc], boxes[loc] = title, (lo, hi)
        return new, titles, boxes

    def write_bundles(self, pieces, where):
        """The entity bundles that make the road objects `pieces` (`lo add LOCATION BUNDLE keep replace each`): per location, OBJECTS_PER_BUNDLE at
        most, each the bytes the build writes into the location's .blo. where = the request's "bundles": {"dir": the game's dropzone, "path":
        the VFS folder in it}; a file's name is its content's hash (the game keeps the first bytes it saw under a name). Returns [{"loc",
        "bundle" (VFS path), "file", "oids", "stand_in": the location is a live one (write_stand_ins)}]."""
        import hashlib
        import r6_build
        from asset_test import sarc_write
        out = []
        for loc in sorted({p["loc"] for p in pieces}):
            mine = [p for p in pieces if p["loc"] == loc]
            for i in range(0, len(mine), OBJECTS_PER_BUNDLE):
                part = mine[i:i + OBJECTS_PER_BUNDLE]
                blo = r6_build.roads_blo([p["node"] for p in part])
                vfs = "%s/roads_%s" % (where["path"].strip("/"), hashlib.sha1(loc.encode() + blo).hexdigest()[:16])
                f = os.path.join(where["dir"], *(vfs + ".ee").split("/"))
                os.makedirs(os.path.dirname(f), exist_ok=True)
                with open(f + ".tmp", "wb") as fh:
                    fh.write(sarc_write([(vfs + ".epe", blo, 0)]))
                os.replace(f + ".tmp", f)                       # (the game never sees half a file)
                out.append({"loc": self.stand_in.get(loc, loc), "bundle": vfs + ".ee", "file": f, "oids": [p["oid"] for p in part],
                            "stand_in": loc in self.stand_in})
        return out

    # -- the road graph (RL-7)
    def graph_change(self, moved, new, nets, classes):
        """A final op changes the graph edges of the moved roads (lengths, samples, RoadInfos: kept for the next `roads_graph` op). True when a
        graph node moved with them (a piece end: a cut point or its neighbour moved, an insert or extend shifting the cuts, a junction): the
        game then needs the graph at once (`roads_graph` + reload), else it waits for the settle (RL doc §3.5). Returns (the roads whose
        edges changed, that bool); edit() keeps them once the op went through."""
        import r6_track

        def ends(cv, net, cls):
            out = []
            for _, _, ca, cb in r6_track.net_segments(cv, net):
                for c in (ca, cb):
                    cl = cls[net["keys"][c]]
                    x = cl["ext"]                             # (a vanilla node keeps its own position: graph_network)
                    out.append(None if x is not None and x["src"] == "vanilla" else np.asarray(cl["pos"], np.float32).tobytes())
            return out
        node, roads = False, set()
        old = {cv["name"]: k for k, cv in enumerate(self.cvs)}
        for k in moved:
            if new[k]["kind"] != "road" or self.drawn(new[k]["name"]):      # (a drawn road gets its edges with the settle's graph)
                continue
            roads.add(new[k]["name"])
            o = old[new[k]["name"]]
            node = node or ends(self.cvs[o], self.nets[o], self.classes) != ends(new[k], nets[k], classes)
        return roads, node

    def graph_state(self):
        """What the game's road graph waits for: "reload" (a node moved: `roads_graph`, then the game loads it), "settle" (edges changed, no
        node: the settle's graph), or None."""
        if not self.graph_roads:
            return None
        return "reload" if self.graph_reload and self.graph_off is None else "settle"

    def graph_load(self):
        """The live road graph, decoded on the first call from the global/roadgraph.roadgraphc the game loaded (the first --root holding one:
        the dropzone, so on a profile that merges road graphs the merged file with the other projects' roads, review #2; 2.7 s on Europe;
        `roads_graph` with "warm" asks for it while the editor is idle), then kept: (adf, lib, values, index of the network's first edge,
        number of its edges). The network's edges are one run in it (r6_build.network_first: the end of the project's own file, the middle
        of a merged one), and graph_update on that run gives the merger's bytes for the updated project file (tools/modmerge/ad_graph.py:
        vanilla's kept edges, then the added ones in mod order; test_rl47.MergedGraph)."""
        import r6_build
        if self.graph_off is not None:
            raise Settle(self.graph_off)
        if self.graph is None:
            rel = r6_build.ROAD_GRAPH.split("/")
            p = next((q for q in (os.path.join(r, *rel) for r in self.w.roots) if os.path.isfile(q)), None)
            if p is None or self.net_gids is None:             # (net_gids: the binding's work/tracks/network.json, read at bind)
                raise Settle("the game has no road graph of this build's roads: the settle writes it")
            adf, lib, vals = r6_build.load_adf(p)
            gids = self.net_gids
            first = r6_build.network_first(vals, gids)
            if first is None:
                raise Settle("the road graph the game loaded does not hold this build's network (work/tracks/network.json): the settle writes it")
            self.graph = (adf, lib, vals, first, len(gids))
        return self.graph

    def graph_write(self, stroke, out):
        """The `roads_graph` op: the live road graph (graph_load) with the edges of the roads moved since the last write rewritten in place
        (r6_build.graph_update: the bytes a full graph write of the live network gives), written to OUT/roadgraph_<stroke>_<n>.roadgraphc.
        Returns the reply dict (without "ok"); raises Settle when the graph cannot follow live."""
        import hashlib
        import r6_build
        from avadf import encode_instances
        ms = {}
        t0 = time.perf_counter()
        if self.graph is None:
            self.graph_load()
            ms["decode"] = round(1000 * (time.perf_counter() - t0), 1)
        adf, lib, vals, first, count = self.graph
        t1 = time.perf_counter()
        road_idx = [k for k, cv in enumerate(self.cvs) if cv["kind"] == "road" and not self.drawn(cv["name"])]
        only = [j for j, k in enumerate(road_idx) if self.cvs[k]["name"] in self.graph_roads]
        plan = r6_build.road_pieces([self.cfgs[self.cvs[k]["name"]] for k in road_idx], self.loc_cfg, curves=[self.cvs[k] for k in road_idx],
                                    only=only)
        edges, nodes = r6_build.network_edges(plan["roads"], plan["classes"])
        ms["pieces"] = round(1000 * (time.perf_counter() - t1), 1)
        t2 = time.perf_counter()
        try:
            res = r6_build.graph_update(vals, edges, nodes, first, r6_build.ROAD_GRAPH, count=count)
        except (ValueError, SystemExit) as e:
            self.graph = None                                 # (half edited: decoded again next time)
            raise Settle("road graph: %s" % e)
        ms["update"] = round(1000 * (time.perf_counter() - t2), 1)
        t3 = time.perf_counter()
        encode_instances(adf, vals, lib)
        ms["encode"] = round(1000 * (time.perf_counter() - t3), 1)
        self.seq += 1
        os.makedirs(out, exist_ok=True)
        path = os.path.join(out, "roadgraph_%d_%d.roadgraphc" % (stroke, self.seq))
        adf.save(path)
        with open(path, "rb") as fh:
            sha = hashlib.sha1(fh.read()).hexdigest()
        self.graph_roads, self.graph_reload = set(), False
        ms["total"] = round(1000 * (time.perf_counter() - t0), 1)
        return {"stroke": stroke, "graph": path, "sha1": sha, "edges": len(res["edges"]), "nodes_moved": len(res["nodes_moved"]),
                "samples": res["samples"], "settle": None, "ms": ms}

    # -- the live corridors (RL-4: the road material)
    def build_sites(self):
        """The build's sites.json (read once), and {corridor name: entry} of it."""
        if self.sites_spec is None:
            self.sites_spec = json.load(open(self.sites_file, encoding="utf-8")) if os.path.exists(self.sites_file) else {"sites": [], "corridors": []}
            self._build_cor = {c["name"]: c for c in self.sites_spec.get("corridors", [])}
        return self.sites_spec, self._build_cor

    def corridor(self, name):
        """The terrain_sites entry of corridor `name` as the game shows it now: the live one, else the build's sites.json's (None: absent)."""
        if name in self.live_corridors:
            return self.live_corridors[name]
        return self.build_sites()[1].get(name)

    def corridor_changes(self, d, entries):
        """(the corridor entries a final op made ({name: entry}, road_window.window's) that differ from what the game shows, the world rects
        round the changed stretches of the changed curves' corridor lines: CurveDiff.rects, each widened by its version's corridor reach
        (terrain_sites.corridor_reach) + 8 m: what the road material reaches). Pure: corridors_commit keeps them."""
        rects = [r for rs in d.rects(lambda v: max([terrain_sites.corridor_reach(e) for e in v.entries.values()] or [0.0]) + 8.0).values()
                 for r in rs]
        shown = [(name, e) for name, e in entries.items() if json.loads(json.dumps(e)) != json.loads(json.dumps(self.corridor(name)))]
        return shown, rects

    def corridors_commit(self, changes, gone=()):
        """Keep corridor_changes() as the live corridors and their rects for the next `roads_material` op. An entry equal to the build's own
        leaves the live set (an undo back to the build's line: the build's sites.json is the live one again, rl-roleplay N2), as those of the
        drawn roads that are `gone` do. Returns the number of corridors changed."""
        own = self.build_sites()[1]
        shown, rects = changes
        self.touched += rects
        self.material_rects += [tuple(r) for r in rects]
        self.veg_rects += [tuple(r) for r in rects]
        for name, e in shown:
            if name in own and json.loads(json.dumps(e)) == own[name]:
                self.live_corridors.pop(name, None)
            else:
                self.live_corridors[name] = e
        went = [n for n in gone if self.live_corridors.pop(n, None) is not None]
        if shown or went:
            self.sites_v += 1
        return len(shown) + len(went)

    def write_sites(self):
        """The path of the live sites file (the build's sites.json with the live corridors in place of theirs, lt_ground.live_sites), written
        when they changed; lt_ground.KEEP while no corridor was moved (the build's own file is the live one then)."""
        if not self.live_corridors:
            return lt_ground.KEEP
        if self.sites_written is None or self.sites_written[0] != self.sites_v:
            os.makedirs(self.sites_out, exist_ok=True)
            p = os.path.join(self.sites_out, "live_sites_%d_%d.json" % (os.getpid(), self.sites_v))   # a new name per version (the run's key)
            body = json.dumps(lt_ground.live_sites(self.build_sites()[0], self.live_corridors))      # (one write: json.dump to a file
            with open(p + ".tmp", "w", encoding="utf-8") as fh:                                       #  writes in small pieces, 4x slower)
                fh.write(body)
            os.replace(p + ".tmp", p)
            if self.sites_written is not None and self.sites_written[1] != p:
                with contextlib.suppress(OSError):
                    os.remove(self.sites_written[1])
            self.sites_written = (self.sites_v, p)
        return self.sites_written[1]

    # -- pieces
    def installed(self, loc):
        """{oid: road_values} of the installed roads location `loc`, read once from the file the game loaded (the first --root holding it, as
        graph_load: the dropzone, or the build's own out/; decision #4: never the out/ a running build is assembling); its junction objects go to
        jfiles[loc] (junction_place.installed: world, palette, CRC, model, name)."""
        if loc not in self.files:
            import junction_place
            import r6_build
            import rtpc
            rel = (loc + ".nl").split("/")
            p = next((q for q in (os.path.join(r, *rel) for r in self.w.roots) if os.path.isfile(q)),
                     os.path.join(self.build, "out", *rel))
            got, junc = {}, {}
            if os.path.exists(p):
                with open(p, "rb") as fh:
                    self.raw[loc] = fh.read()
                blo = next((d for n, d, _ in bundle_parts(self.raw[loc]) if n == loc + ".blo"), None)
                if blo:
                    for n in rtpc.parse(blo).children:
                        if is_road_node(n):
                            v = r6_build.road_values(n)
                            got[v["oid"]] = dict(v, loc=loc)
                    junc = {k: dict(v, loc=loc) for k, v in junction_place.installed(blo).items()}
            self.files[loc] = got
            self.jfiles[loc] = junc
        return self.files[loc]

    def resend_roads(self):
        """The roads the next op includes because the game may not hold what was sent (`ack` false): a piece's road, a junction's roads."""
        return {self.road_of[o] for o in self.unsure if o in self.road_of} | {r for o in self.unsure for r in self.jroads.get(o, ())}

    def holds(self, loc, data, status):
        """R2a (fix_plan2.md rules 2-4): None when the game shows exactly `data`, the new build's bytes of the roads location `loc`: the file
        it loaded (the bytes `installed` read) with the pieces this binding sent, which the DLL confirms (`status`: the `rl status` reply,
        every kept entry with the loaded object's live CRC); else why not. Every bundle entry but the .blo, the .blo's root and every object
        must be the loaded file's, except on a road piece the values RLP1 sets (`world`, `spline`, the ten arrays, the fade), which must be
        the ones the game holds: the sent piece's (kept by the DLL with live = kept = its CRC), or the loaded file's (no kept entry). The
        pieces of drawn roads are the game's own objects already (`added`, `lo add`): the new file must hold each of them, as sent."""
        _editor_path()
        import objects_map
        import r6_build
        import rtpc
        blo = loc + ".blo"
        old, new = bundle_parts(self.raw[loc]), bundle_parts(data)
        rest = lambda parts: [(n, None, None) if n == blo else (n, d, s) for n, d, s in parts]     # noqa: E731
        if rest(old) != rest(new):
            return "its bundle entries other than the .blo changed (junction models)"
        a_blo, b_blo = (next((d for n, d, _ in parts if n == blo), None) for parts in (old, new))
        if a_blo is None or b_blo is None:
            return "no %s in the loaded or the new file" % blo
        a, b = rtpc.parse(a_blo), rtpc.parse(b_blo)
        if a.name != b.name or a.props != b.props:
            return "the .blo's root changed"
        live = {o: v for o, v in self.added.items() if v["loc"] == loc}
        theirs = {objects_map.oid_hex(y): y for y in b.children}
        for oid, v in sorted(live.items()):
            y, s, held = theirs.pop(oid, None), status.get(oid), self.held[oid]
            if y is None:
                return "road piece %s was drawn since: the new file does not have it" % oid
            if oid in self.unsure:
                return "road piece %s may not be in the game (`ack` false)" % oid
            if not is_road_node(y) or not same_beyond_rlp1(v["node"], y) or piece_key(held) != piece_key(r6_build.road_values(y)):
                return "road piece %s: the new file has other values than the game shows (an edit newer or older than the build)" % oid
            want = held["crc"] if held["crc"] != v["crc"] else None      # (the values `lo add` made: no kept `rl set`; one that went back to them: either)
            if not isinstance(s, dict) or str(s.get("live")).lower() != held["crc"] or (s.get("kept") is not None or want) and str(s.get("kept")).lower() != held["crc"]:
                return "road piece %s: the game does not confirm the piece sent (rl status %s)" % (oid, s)
        if len(a.children) != len(theirs):
            return "objects were added or removed (%d -> %d)" % (len(a.children), len(theirs))
        rlp1 = rlp1_props()
        for x, y in zip(a.children, theirs.values()):
            oid = objects_map.oid_hex(x)
            if oid != objects_map.oid_hex(y) or x.name != y.name or not same_tree(x.children, y.children):
                return "the objects are not the same ones in the same order (at %s)" % oid
            if not is_road_node(x):
                if is_junction_node(x) and is_junction_node(y):   # RL-9: a junction re-posed live is equal when it holds that pose
                    why = self.junction_holds(oid, x, y, status.get(oid))
                    if why:
                        return why
                    continue
                if x.props != y.props:
                    return "object %s (no road piece) changed" % oid
                continue
            if not is_road_node(y) or [p for p in x.props if p[0] not in rlp1] != [p for p in y.props if p[0] not in rlp1]:
                return "road piece %s changed beyond what RLP1 sets (class, flags, name, ...)" % oid
            got = r6_build.road_values(y)
            s = status.get(oid)
            if oid in self.road_of:                           # sent by this binding: the game holds what was sent, if the DLL says so
                if oid in self.unsure:
                    return "road piece %s may not be in the game (`ack` false)" % oid
                held = self.held[oid]
                if piece_key(held) != piece_key(got):
                    return "road piece %s: the new file has other values than the game shows (an edit newer or older than the build)" % oid
                if not isinstance(s, dict) or str(s.get("live")).lower() != held["crc"] or str(s.get("kept")).lower() != held["crc"]:
                    return "road piece %s: the game does not confirm the piece sent (rl status %s)" % (oid, s)
            else:                                             # not sent: the loaded file's, and no edit the worker did not make
                if s is not None:
                    return "road piece %s holds a live edit this worker did not send (rl status %s)" % (oid, s)
                if piece_key(r6_build.road_values(x)) != piece_key(got):
                    return "road piece %s changed in the file but was not sent live" % oid
        return None

    def junction_holds(self, oid, x, y, s):
        """holds() for one CJunctionObject (contract.md §4): None when the new file's node `y` is what the game shows: the loaded node `x`
        with, if this binding sent it, the pose sent (shown, world and palette float32 bytes; the DLL confirms: `rl status` live = kept =
        its junction CRC), else unchanged with no kept entry. Every other prop, and the bone count, as loaded."""
        import junction_place as jp
        pose = {jp.WORLD, jp.SKINNING}
        if [q for q in x.props if q[0] not in pose] != [q for q in y.props if q[0] not in pose]:
            return "junction %s changed beyond its pose (model, name, ...)" % oid
        xs, ys = x.get(jp.SKINNING), y.get(jp.SKINNING)
        if xs is None or ys is None or len(xs) != len(ys) or xs[:4] != ys[:4]:
            return "junction %s: another bone count" % oid
        if oid in self.jheld:                                 # sent by this binding: the game holds what was sent, if the DLL says so
            h = self.jheld[oid]
            if oid in self.unsure:
                return "junction %s may not be in the game (`ack` false)" % oid
            if not h["show"]:
                return "junction %s is hidden live, the new file keeps it" % oid
            if y.get(jp.WORLD) != _f32(h["world"]) or ys[4:] != _f32(h["palette"]):
                return "junction %s: the new file has another pose than the game shows" % oid
            if (not isinstance(s, dict) or str(s.get("live")).lower() != h["crc"] or str(s.get("kept")).lower() != h["crc"]
                    or s.get("hidden")):
                return "junction %s: the game does not confirm the pose sent (rl status %s)" % (oid, s)
        else:                                                 # not sent: the loaded node, and no edit the worker did not make
            if s is not None:
                return "junction %s holds a live edit this worker did not send (rl status %s)" % (oid, s)
            if x.get(jp.WORLD) != y.get(jp.WORLD) or xs != ys:
                return "junction %s changed in the file but was not sent live" % oid
        return None

    def installed_value(self, oid, loc):
        """road_values of piece `oid` in the installed build (its location `loc`, else any installed roads location read so far), or None."""
        v = self.installed(loc).get(oid)
        for got in self.files.values():
            v = v if v is not None else got.get(oid)
        return v

    def old_objects(self, cfgs, order, only):
        """(the binding's road curves in `order`, {node key: their junction plan object}, nets, classes): r6_build.road_pieces on the
        binding's curves, run once per road for the nodes it meets (the roads `only`, indices into `order`, not planned yet), then kept."""
        import r6_build
        if self.old_junc is None or self.old_junc[0] != order:
            self.old_junc = (order, {}, set(), None, None)
        _, objs, covered, onets, ocls = self.old_junc
        mine = {cv["name"]: cv for cv in self.cvs}
        ocurves = [mine[n] for n in order]
        need = [j for j in only if order[j] not in covered]
        if need or onets is None:
            op = r6_build.road_pieces(cfgs, self.loc_cfg, curves=ocurves, only=need or list(only))
            for o in op["junc"]["objects"]:
                objs.setdefault(o["key"], o)
            covered |= {order[j] for j in (need or only)}
            onets, ocls = op["nets"], op["classes"]
            self.old_junc = (order, objs, covered, onets, ocls)
        return ocurves, objs, onets, ocls

    def junctions_warm(self, ids, entities):
        """RL-9: plan the binding's junctions at the nodes of the roads `ids` (entity ids) and their neighbours now (the `roads` op with
        "warm": a road selected, the editor idle), so that road's first final op does not (0.5 s on Europe). Returns the roads planned."""
        names = {e["name"] for e in entities if e.get("id") in ids}
        rcurves = [cv for cv in self.cvs if cv["kind"] == "road" and not self.drawn(cv["name"])]
        if not names or any(cv["name"] not in self.cfgs for cv in rcurves):
            return 0
        touched = set(names)
        for cl in self.classes.values():
            nm = {self.cvs[i]["name"] for i, _ in cl["members"]}
            if nm & names and len(cl["members"]) > 1:
                touched |= nm
        order = tuple(cv["name"] for cv in rcurves)
        only = [j for j, n in enumerate(order) if n in touched]
        if only:
            self.old_objects([self.cfgs[n] for n in order], order, only)
        return len(only)

    def junctions_live(self, cfgs, rcurves, plan, only, built):
        """RL-9 (build/rl9/contract.md): junction_place.live_entries for this op: old = the binding's road curves (their plan objects
        kept per node, computed once per road for the nodes it meets), new = the edit (`plan`, r6_build.road_pieces(only=...)). built: how
        many of rcurves (the first ones) are the installed build's: a drawn road meets no junction before the settle. Returns
        (live_entries' result, {oid: installed junction values} of the locations the old objects lie in, {oid: old plan object})."""
        import junction_place
        import r6_build
        only = [j for j in only if j < built]
        if not only:
            return {"entries": [], "settle": [], "uncut": []}, {}, {}
        order = tuple(cv["name"] for cv in rcurves[:built])
        ocurves, objs, onets, ocls = self.old_objects(cfgs[:built], order, only)
        split = self.loc_cfg.get("split") == "cell"

        def loc_of(pos):
            return r6_build.cell_location(self.loc_cfg["location"], r6_build.world_cell(pos[0], pos[2], "junction"))
        files, by_oid = {}, {}
        for o in objs.values():
            loc = loc_of(o["pos"]) if split else self.loc_cfg["location"]
            self.installed(loc)
            files.update(self.jfiles.get(loc, {}))
            by_oid[junction_place.oid_of(junction_place.ident(o, cfgs)[1])] = o
        old = (ocurves, onets, ocls, {"objects": list(objs.values())})
        new = (rcurves, plan["nets"], plan["classes"], plan["junc"])
        return junction_place.live_entries(old, new, cfgs, files, only=only, loc_of=loc_of if split else None), files, by_oid

    def held_value(self, oid, loc):
        if oid not in self.held:
            v = self.installed(loc).get(oid)
            if v is None:                                     # the piece may sit in another cell's location of the installed build
                for got in self.files.values():
                    v = got.get(oid, v)
            if v is not None:
                self.held[oid] = v
        return self.held.get(oid)

    def patches_along(self, ids, entities):
        """The LOD 9 patches the corridors of the roads `ids` (entity ids) lie on, in the order along each road: what the editor warms
        (`warm` op, one patch per request) when a road is selected, so the release's LT math finds them decoded."""
        names = {e["name"] for e in entities if e.get("id") in ids}
        out = []
        import worldlayout
        for cv in self.cvs:
            e = self.members.get(cv.get("name"))
            if cv.get("name") in names and e is not None:
                for x, z in e[1].D[::8][:, [0, 2]]:
                    p = list(worldlayout.patch_of(x, z, 512))
                    if p not in out and 0 <= p[0] < self.w.grid and 0 <= p[1] < self.w.grid:
                        out.append(p)
        return out

    def heights(self, req):
        """{entity id: {"at": [[x, z] of each control point as the request has it], "y": [its world height], "via": [per segment [[x, y, z], ...], the road's own
        world points between its two]}} of the terrain-following roads among `req["heights"]` (ids). The document keeps such a road's points at the height they were drawn at; the road lies where
        follow_curves put it, on sculpted rock far above them: there the editor shows the points in the game. Taken from the lines this very request laid, else
        (a road that is only selected) from the binding's, which the game shows, while its points are the same; else the road is followed now."""
        import r6_track
        want = set(req["heights"])
        laid = self._laid if self._laid is not None and self._laid[0] is req else None
        self._laid = None
        if laid is None:
            b, cs, _ = self.specs(saved_types([e for e in req.get("entities") or [] if e.get("kind") in ("road", "rail")]))
            lines = self.cvs
        else:
            _, b, cs, lines = laid
        lines = {cv["name"]: cv for cv in lines}
        points = {e["id"]: e["props"]["points"] for e in req["entities"] if e["id"] in want}
        rows, todo = [], []
        for f, spec, _ in cs:
            if f["id"] not in want or not r6_track.curve_follows(spec):
                continue
            P, idx = r6_track.follow_points(spec)
            cv = lines.get(spec["name"])
            if cv is not None and cv.get("structures"):
                continue                                      # (laid on a bridge deck by the build, not on the ground)
            Q = np.asarray(cv["points"], float) if cv is not None else P[:0]
            if len(Q) != len(P) or np.abs(Q[:, [0, 2]] - P[:, [0, 2]]).max() > 0.05:   # (a joined end lies on the other road's point, to the document's cm)
                cv = json.loads(json.dumps(spec))
                todo.append(cv)
            rows.append((f["id"], idx, cv))
        if todo:
            r6_track.follow_curves(self.ground(), todo, sculpt=self.surfaces(req.get("sculpt3d"), b, todo))
        out = {}
        for eid, idx, cv in rows:
            P = cv["points"]
            ends = idx[1:] + ([len(P)] if r6_track.curve_closed(cv) else [])
            out[eid] = {"at": [[q[0], q[-1]] for q in points[eid]], "y": [P[i][1] for i in idx], "via": [P[i + 1:j] for i, j in zip(idx, ends)]}
        return out

    # -- the op
    def edit(self, req, stroke, out):
        """The `roads` op (contract §3.5a). Returns the reply dict (without "ok"); raises Settle when the edit is not live."""
        import r6_build
        import r6_track
        import road_rules
        import road_window
        ms = {}
        t0 = time.perf_counter()
        preview = bool(req.get("preview"))
        changed_ids = set(req.get("changed") or [])
        ents = saved_types([e for e in req.get("entities") or [] if e.get("kind") in ("road", "rail")])
        lid = self.layer["id"]
        for e in ents:
            if e["id"] in changed_ids and ((e.get("parent") or lid) != lid or any(float(v) for v in (e.get("pos") or [0, 0, 0]))
                                           or float(e.get("yaw") or 0)):
                raise Settle("%s %s is under a group or turned: its live frame is not known here" % (e["kind"], e["name"]))
        b, cs, issues = self.specs(ents)
        if any(i["severity"] == "error" for i in issues):
            raise Settle("the build refuses the roads as they are: " + "; ".join(i["msg"] for i in issues if i["severity"] == "error"))
        new = [json.loads(json.dumps(cv)) for _, cv, _ in cs]
        flat = {f["name"]: (f, cp) for f, _, cp in cs}
        mine = {cv["name"]: cv for cv in self.cvs}
        fresh, gone = self.line_changes(new, req.get("bundles"))
        if fresh and not self.loc_cfg:                        # the layer's first road: where the settle will put it
            from steps import tracks
            self.loc_cfg = tracks.road_location(b)
        if preview and (fresh or gone):                       # objects come and go with the final op: until then the lines the game shows
            by = {cv["name"]: cv for cv in new}
            new = drop_joins([by[n] if n in by else json.loads(json.dumps(cv)) for n, cv in mine.items()], set(mine))
        for k, cv in enumerate(new):
            f, was = flat.get(cv["name"], (None,))[0], mine.get(cv["name"])
            if f is None or was is None:
                continue
            if was.get("structures"):                         # laid on a bridge deck by the build (the bridges are not in the request)
                if f["id"] in changed_ids:
                    raise Settle("%s %s lies on a bridge deck" % (f["kind"], f["name"]))
                new[k] = json.loads(json.dumps(was))
            elif was.get("bores") and f["id"] not in changed_ids:
                cv["bores"] = was["bores"]                    # RD-11: bored by the build (r6_track bores); an edited road is cut live, the settle bores it again
        ground = self.ground()
        surf = self.surfaces(req.get("sculpt3d"), b, new)
        if surf is not None or any(r6_track.curve_follows(cv) for cv in new):
            r6_track.follow_curves(ground, new, sculpt=surf)
        self._laid = (req, b, cs, new)
        if preview and gone:
            new = [mine[cv["name"]] if cv["name"] in gone else cv for cv in new]
        try:
            nets, classes = r6_track.resolve(new)
        except SystemExit as e:
            issues.network(e)
            raise Settle("the road network is refused: %s" % issues[-1]["msg"])

        def topo(cvs, cls):
            return sorted(sorted([cvs[i]["name"] for i, _ in cl["members"]]) + ([repr(cl["ext"]["key"])] if cl["ext"] else [])
                          for cl in cls.values() if len(cl["members"]) + (cl["ext"] is not None) > 1)
        joined = False
        if topo(new, classes) != topo(self.cvs, self.classes):
            new = without_new_joins(new, self.cvs)            # a new junction: the roads go live as plain roads, the settle makes the junction
            nets, classes = r6_track.resolve(new)
            if topo(new, classes) != topo(self.cvs, self.classes):
                raise Settle("a junction was added or removed")   # (a junction removed or renumbered)
            joined = True
        ms["curves"] = round(1000 * (time.perf_counter() - t0), 1)

        td = time.perf_counter()
        changed = set(r6_track.curve_diff((self.cvs, self.nets, self.classes), (new, nets, classes)).changed)    # review #6
        ms["diff"] = round(1000 * (time.perf_counter() - td), 1)
        new = [cv if cv["name"] in changed else mine[cv["name"]] for cv in new]   # (an unchanged curve keeps the binding's object: the
        moved = [k for k in range(len(new)) if new[k]["name"] in changed]         #  member cache and curve_diff then compare nothing)
        redo = {f["name"] for f, _ in flat.values() if f["id"] in changed_ids and self.drawn(f["name"])}   # (a drawn road's flags, look, ... are its objects': made again)
        if not moved and not self.pending and not self.resend and (preview or not (redo or gone)):   # (a drag that ended where it began still sends its roads back: pending;
                                                                     #  pieces the game may not hold: resend)
            if joined:
                raise Settle("a junction was added or removed")   # (the join alone: nothing moved, nothing to show until the settle)
            return {"stroke": stroke, "pieces": None, "payloads": [], "skipped": [], "issues": [], "settle": None, "ms": ms, "sent": [],
                    "sent_junctions": []}
        for k in moved:
            n_ = new[k]
            if self.drawn(n_["name"]):
                continue                                      # (its objects are made again as they are now)
            o = mine[n_["name"]]
            what = "%s %s" % (n_["kind"], n_["name"])
            if n_["kind"] != "road":
                raise Settle("%s: rails follow at the next start (a train route keeps its graph copy)" % what)
            if o.get("structures") or n_.get("structures"):
                raise Settle("%s lies on a bridge deck" % what)
            for key in ("segments", "closed", "kind", "terrain"):
                if o.get(key) != n_.get(key):
                    raise Settle("%s: %s changed" % (what, key))
            for key in ("preset", "half_width", "width_scale", "width_scales", "shoulder", "corridor", "bed", "banking", "bankings"):
                if o.get(key) != n_.get(key):
                    raise Settle("%s: %s changed (the corridor and the object's size: at the next settle)" % (what, key))

        # the road objects: every piece of the roads that changed and of the roads that share a junction with them (its fades)
        t1 = time.perf_counter()
        road_idx = [k for k, cv in enumerate(new) if cv["kind"] == "road"]
        built = [k for k in road_idx if not self.drawn(new[k]["name"])]
        road_idx, nb = built + [k for k in road_idx if k not in set(built)], len(built)      # the installed build's roads first: the plan numbers them as the build does
        mv = {new[k]["name"] for k in moved} | self.pending | self.resend | redo
        touched = set(mv)
        for cl in classes.values():
            nm = {new[i]["name"] for i, _ in cl["members"]}
            if nm & mv and len(cl["members"]) > 1:
                touched |= nm
        missing = [new[k]["name"] for k in built if new[k]["name"] not in self.cfgs]
        if missing:
            raise Settle("road %s is not in the installed build" % ", ".join(missing))
        cfgs = [self.cfgs[new[k]["name"]] for k in built]
        if nb < len(road_idx):
            from steps import tracks
            for k in road_idx[nb:]:
                f, cp = flat.get(new[k]["name"], (None, None))
                cfgs.append({"entity": new[k]["name"], "name": new[k]["name"]} if f is None else tracks.road_cfg(b, f, new[k], cp))   # (none: gone, in a preview)
        rcurves = [new[k] for k in road_idx]
        only = [j for j, k in enumerate(road_idx) if new[k]["name"] in touched and new[k]["name"] in flat]
        old = {cv["name"]: k for k, cv in enumerate(self.cvs)}
        for k in built:
            o = old[new[k]["name"]]
            if new[k]["name"] in touched and (len(r6_track.net_segments(new[k], nets[k])) !=
                                              len(r6_track.net_segments(self.cvs[o], self.nets[o]))):
                raise Settle("road %s gets another number of objects (its segments over its points)" % new[k]["name"])
        plan = r6_build.road_pieces(cfgs, self.loc_cfg, curves=rcurves, only=only)
        tj = time.perf_counter()
        jl, jfiles, jobjs = self.junctions_live(cfgs, rcurves, plan, only, nb)   # RL-9: the junction models at the reached nodes
        by_piece = {(p["road"], p["piece"]): p for p in plan["pieces"]}
        for ri, si, side in jl["uncut"]:                     # F1: a junction that appears only at the settle: its arms keep the
            p = by_piece.get((ri, si))                       # installed fade of that end (no 24 m alpha-0 hole until then)
            if p is None:
                continue
            f = self.installed_value(p["oid"], p["loc"])
            if f is None:
                raise Settle("road %s: piece %d is not in the installed build (its junction's arm)" % (cfgs[ri].get("entity"), si))
            k = 0 if side == "min" else 1
            p["fade"] = [f["fade"][k] if j == k else v for j, v in enumerate(p["fade"])]
        jsend = []
        for e in jl["entries"]:
            held = self.jheld.get(e["oid"])
            if held is None:                                 # the game holds the installed node until this binding sends it
                f = jfiles[e["oid"]]
                held = {"show": True, "world": f["world"], "palette": f["palette"], "crc": "%08x" % f["crc"]}
            if e["oid"] in self.unsure or not same_junction(held, e):
                jsend.append(dict(e, crc=("%08x" % junction_crc(e)) if e["show"] else e.get("file_crc")))
        ms["junctions"] = round(1000 * (time.perf_counter() - tj), 1)
        send, make, there = [], [], set()                     # `rl set`; the objects of drawn roads to make; those that stay
        for p in plan["pieces"]:
            if p["road"] >= nb:                               # a drawn road: its pieces are objects of the binding's own
                a = self.added.get(p["oid"])
                if a is None or a["loc"] != p["loc"] or p["oid"] in self.unsure or not same_beyond_rlp1(a["node"], p["node"]):
                    make.append(p)
                elif piece_key(self.held[p["oid"]]) != piece_key(p):
                    send.append(dict(p, file_crc=a["crc"]))    # (the value it streams in with again: the registered bundle's)
                there.add(p["oid"])
                continue
            held = self.held_value(p["oid"], p["loc"])
            if held is not None and held.get("loc", p["loc"]) != p["loc"]:
                raise Settle("road %s: piece %d moves to another LOD 12 cell's location" % (cfgs[p["road"]].get("entity"), p["piece"]))
            if held is None or p["oid"] in self.unsure or piece_key(held) != piece_key(p):
                f = self.installed(p["loc"]).get(p["oid"])
                send.append(dict(p, file_crc=f["crc"] if f else None))
        ms["pieces"] = round(1000 * (time.perf_counter() - t1), 1)
        again = {cfgs[j]["entity"] for j in only if j >= nb} | set(gone)
        drop = [o for o, a in self.added.items() if a["road"] in again and o not in there]
        if preview:
            make, drop = [], []                               # (objects are made and taken by the final op)
        path = None
        if send or jsend:
            self.seq += 1
            os.makedirs(out, exist_ok=True)
            path = os.path.join(out, "rlp1_%d_%d.bin" % (stroke, self.seq))
            with open(path, "wb") as fh:
                fh.write(pack_pieces(stroke, self.layer["id"], send, jsend))
        rep = {"stroke": stroke, "pieces": path, "payloads": [], "skipped": [], "issues": [], "settle": None, "later": "a junction was added" if joined else None, "ms": ms,
               "sent": [{"oid": p["oid"], "name": p["name"], "n": int(len(p["spline"]))} for p in send],
               "sent_junctions": [{"oid": e["oid"], "name": e.get("name"), "show": bool(e["show"])} for e in jsend],
               # RL-9 (build/rl9/contract.md §4): the junction models that cannot follow live (they come with the settle's files)
               "junctions_settle": [dict(x) for x in jl["settle"]],
               # the objects of drawn roads, before the pieces: {"rm": [oid], "rows": [index row a road left: `world locbox`], "new": [live location:
               # `world locadd`], "add": [bundle: `lo add`]}, in this order
               "objects": None}
        def commit_pieces():                                  # (once the op cannot fail any more: review #3)
            for e in jsend:
                self.jroads[e["oid"]] = set(jobjs[e["oid"]]["roads"]) if e["oid"] in jobjs else set()
            for q in send:
                self.held[q["oid"]] = {k: q[k] for k in ("oid", "name", "world", "spline", "arrays", "fade", "loc", "crc")}
                self.road_of[q["oid"]] = cfgs[q["road"]]["entity"]
            for o in drop:
                for d in (self.added, self.held, self.road_of):
                    d.pop(o, None)
            for q in make:
                if q["loc"] not in self.stand_in:
                    self.installed(q["loc"])                  # (holds() compares the settle's file with the one the game loaded)
                self.held[q["oid"]] = {k: q[k] for k in ("oid", "name", "world", "spline", "arrays", "fade", "loc", "crc")}
                self.added[q["oid"]] = {k: q[k] for k in ("loc", "node", "crc")}
            for q in plan["pieces"]:
                if q["oid"] in self.added:                    # (also the road's new name after a rename)
                    self.added[q["oid"]]["road"] = self.road_of[q["oid"]] = cfgs[q["road"]]["entity"]
            for e in jsend:
                self.jheld[e["oid"]] = {k: e.get(k) for k in ("show", "world", "palette", "crc")}
            self.unsure -= {q["oid"] for q in send + make} | {e["oid"] for e in jsend} | set(drop)
            self.resend = self.resend_roads()
        if preview:                                           # the game shows these roads' preview until a final op (or the settle)
            commit_pieces()
            self.pending |= {cfgs[q["road"]]["entity"] for q in send}
            ms["total"] = round(1000 * (time.perf_counter() - t0), 1)
            return rep
        g_roads, g_node = self.graph_change(moved, new, nets, classes)     # RL-7 (before self.cvs / nets / classes change)
        rep["graph_node_moved"] = g_node
        # the ground: the windows the changed corridors reach, baked from pads + sculpt with the new curves, composed into the TOTAL tiles
        t2 = time.perf_counter()
        ents_new = self.index(new, nets)
        old_m = {k: self.members[cv["name"]][1] for k, cv in enumerate(self.cvs) if cv["name"] in self.members}
        d = r6_track.curve_diff((self.cvs, self.nets, self.classes), (new, nets, classes),
                                members=(old_m, {k: e[1] for k, e in ents_new.items()}))       # (an unchanged curve's member: the same object)
        keys = d.blocks(ROAD_BLOCK)
        boxes = [self.block_box(k) for k in sorted(keys)]
        mem = self.reaching(ents_new, boxes)
        ms["plan"] = round(1000 * (time.perf_counter() - t2), 1)
        # What must be in place for the computation (the crossing hints' lines, the TOTAL tiles emit reads, the patch states emit moves)
        # is put back when any later step raises (review #3): the op then changed nothing.
        undo = []
        try:
            t3 = time.perf_counter()
            spans = []
            ln = self.lines.follow(new, nets, {new[k]["name"] for k in moved})     # the crossing hint's dense lines: the moved curves' made again
            # review #6: every road whose rule answers the edit can change (the settle's own rule), not only the moved ones
            check = road_rules.affected(new, nets, d.record(nodes=d.node_boxes(ground)), ground.px, lines=ln)
            w = road_window.window(ground, new, nets, classes, keys=keys, block=ROAD_BLOCK, members=mem, rest=self.live_nodes(),
                                   check=check, spans=spans, lines=ln)
            ms["bake_rules"] = round(1000 * (time.perf_counter() - t3), 1)
            t4 = time.perf_counter()
            tiles = self.compose(boxes, w["baked"])
            ms["compose"] = round(1000 * (time.perf_counter() - t4), 1)
            issues.rules(w["errors"], w["warnings"], spans)
            rep["issues"] = road_window.seed_issues(issues, check)
            rep["checked"] = sorted(check)                    # (the roads whose rows the editor replaces: a fixed one sends none)
            tc = time.perf_counter()
            changes = self.corridor_changes(d, w["corridors"])
            ms["corridors"] = round(1000 * (time.perf_counter() - tc), 1)
            t5 = time.perf_counter()
            cand = sorted({(x + dx, z + dz) for x, z in tiles for dx in (-1, 0, 1) for dz in (-1, 0, 1)
                           if 0 <= x + dx < self.w.grid and 0 <= z + dz < self.w.grid})
            had = {k: self.w.tiles.get(k) for k in tiles}

            def tiles_back():
                for k, v in had.items():
                    if v is None:
                        self.w.tiles.pop(k, None)
                    else:
                        self.w.tiles[k] = v
            undo.append(tiles_back)
            self.w.tiles.update(tiles)
            sts = {k: (st, st.installed, st.edited, st.tree_installed) for k, st in self.w.states.items() if k in set(cand)}

            def states_back():
                for k in cand:
                    if k in sts:
                        st, a, b, c = sts[k]
                        st.installed, st.edited, st.tree_installed = a, b, c
                        self.w.states[k] = st
                    else:
                        self.w.states.pop(k, None)
            undo.append(states_back)
            em = self.w.emit(cand, stroke, out, t5)
            rows, boxes = self.grown_rows(plan["pieces"])
            new_locs, titles, b2 = self.write_stand_ins(make, req["bundles"]) if make else ([], {}, {})
            boxes.update(b2)
            self.stand_in.update(titles)
            if make or drop or rows:
                rep["objects"] = {"rm": sorted(drop), "rows": rows, "new": new_locs,
                                  "add": self.write_bundles(make, req["bundles"]) if make else []}
                self.sent_rows.update(boxes)
        except BaseException:
            for u in reversed(undo):
                u()
            raise
        # the op went through: what the game will hold from here on
        commit_pieces()
        self.pending = set()
        self.lines = ln
        self.graph_roads |= g_roads
        self.graph_reload = self.graph_reload or g_node
        self.cvs, self.nets, self.classes = new, nets, classes
        self.members = {new[k]["name"]: e for k, e in ents_new.items()}
        self.corridors = w["corridors"]
        self.sites_out = out
        rep["corridors_moved"] = self.corridors_commit(changes, gone)
        rep["payloads"], rep["skipped"], rep["s3d_regions"] = em["patches"], em["skipped"], em["s3d_regions"]
        rep["tiles"] = sorted([list(t) for t in tiles])
        rep["blocks"] = len(keys)
        ms["emit"] = round(1000 * (time.perf_counter() - t5), 1)
        ms["total"] = round(1000 * (time.perf_counter() - t0), 1)
        return rep

    def forget_pieces(self, oids):
        """`ack` "oids" (review #3): the game does not hold these pieces (`rl set` timed out or refused them): the next op sends them again,
        whatever `held` says, and includes their roads. Returns how many of them this binding sent."""
        n = 0
        for o in oids:
            if o in self.road_of or o in self.jroads:         # (RL-9: a junction oid as a piece's)
                self.unsure.add(o)
                n += 1
        self.resend = self.resend_roads()
        return n


# ---------------------------------------------------------------- dab

def dab_tiles(x, z, sigma, height, reach=4.0):
    """{(px, pz): raster} of a gaussian dab (centre x, z; sigma m; peak `height` m), cut at `reach` sigma."""
    r = sigma * reach
    tiles = {}
    for pz in range(int(np.floor((z - r + 16384) / 512)), int(np.floor((z + r + 16384) / 512)) + 1):
        for px in range(int(np.floor((x - r + 16384) / 512)), int(np.floor((x + r + 16384) / 512)) + 1):
            ox, oz = -16384 + px * 512, -16384 + pz * 512
            X = ox + STEP * np.arange(TILE)[None, :]
            Z = oz + STEP * np.arange(TILE)[:, None]
            d2 = (X - x) ** 2 + (Z - z) ** 2
            a = np.where(d2 <= r * r, height * np.exp(-d2 / (2 * sigma * sigma)), 0.0).astype(np.float32)
            if (np.abs(a) >= tgv.EPS).any():
                tiles[(px, pz)] = a
    return tiles


# ---------------------------------------------------------------- CLI

def serve(w):
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
            op = req.get("op")
            if op == "delta":
                tiles, now = {}, {}
                for t in req["tiles"]:
                    a = np.load(t["npy"]) if "npy" in t else np.frombuffer(base64.b64decode(t["b64"]), "<f4")
                    if t.get("base_b64"):
                        now[(int(t["x"]), int(t["z"]))] = a
                        a = a.astype(np.float32).reshape(TILE, TILE) - np.frombuffer(base64.b64decode(t["base_b64"]), "<f4").reshape(TILE, TILE)
                    tiles[(int(t["x"]), int(t["z"]))] = a
                if not req.get("out"):
                    raise ValueError("delta needs an out folder (payloads are files)")
                rep = w.delta(tiles, int(req.get("stroke", 0)), req.get("mode", "set"), req["out"], now, req.get("build"), req.get("layer"))
            elif op == "resend":
                if not req.get("out"):
                    raise ValueError("resend needs an out folder")
                rep = w.resend([(p["x"], p["z"]) for p in req["patches"]], int(req.get("stroke", 0)), req["out"])
            elif op == "paint":
                if not req.get("out"):
                    raise ValueError("paint needs an out folder (payloads are files)")
                rep = w.paint(req)
            elif op == "roads":
                if not req.get("out") or not req.get("build"):
                    raise ValueError("roads needs an out folder and the build folder")
                rep = w.roads_op(req)
            elif op == "bake_inputs":
                if not req.get("out") or not req.get("build"):
                    raise ValueError("bake_inputs needs an out folder and the build folder")
                rep = w.bake_inputs(req)
            elif op == "baked":
                rep = w.set_baked(req)
            elif op == "roads_release":
                rep = w.roads_release(req.get("bind"))
            elif op == "roads_rebind":
                rep = w.roads_rebind()
            elif op == "roads_held":
                if not req.get("build"):
                    raise ValueError("roads_held needs the build folder")
                with contextlib.redirect_stdout(io.StringIO()):      # (the builder's tools print; stdout is the reply channel)
                    rep = w.roads_held(req)
            elif op == "roads_graph":
                if not req.get("out") and not req.get("warm"):
                    raise ValueError("roads_graph needs an out folder (the graph is a file)")
                rep = w.roads_graph(req)
            elif op == "roads_material":
                if not req.get("out"):
                    raise ValueError("roads_material needs an out folder (payloads are files)")
                rep = w.roads_material(req)
            elif op == "roads_veg":
                if not req.get("out"):
                    raise ValueError("roads_veg needs an out folder (the payload is a file)")
                with contextlib.redirect_stdout(io.StringIO()):      # (terrain_gen prints; stdout is the reply channel)
                    rep = w.roads_veg(req)
            elif op == "veg_ack":
                rep = w.veg_ack(req)
            elif op == "s3d_ground":
                rep = w.set_s3d(req.get("ground"), req.get("held"), req.get("out"), int(req.get("stroke", 0)))
            elif op == "s3d_held":
                w.s3d_held = {(int(p[0]), int(p[1])) for p in req.get("held", [])}
                rep = {"ok": True, "held": len(w.s3d_held)}
            elif op == "warm":
                rep = w.warm([(p[0], p[1]) for p in req.get("patches", [])])
            elif op == "ack" and "oids" in req:
                rep = w.roads_ack(list(req["oids"]) if not req.get("ok", False) else [])
            elif op == "ack":
                rep = w.ack(int(req["x"]), int(req["z"]), bool(req.get("ok", True)))
            elif op == "reset":
                rep = w.reset(req.get("x"), req.get("z"), bool(req.get("tiles", False)))
            elif op == "info":
                rep = {"ok": True, "patches": [{"x": k[0], "z": k[1], "src": s.tag, "edited": s.edited} for k, s in sorted(w.states.items())],
                       "tiles": len(w.tiles), "sculpt": len(w.sculpt), "roots": w.roots, "pid": os.getpid(), "released": w.released,
                       "roads": None if w.roads is None else {"build": w.roads.build, "layer": w.roads.layer["id"], "curves": len(w.roads.cvs),
                                                               "held": len(w.roads.held), "added": len(w.roads.added), "ms_bind": w.roads.ms_bind,
                                                               "live_corridors": len(w.roads.live_corridors),
                                                               "material_pending": bool(w.roads.material_rects)},
                       "veg": dict(w.veg_counts(), blocks=len(w.veg_sent), files=len(w.veg_files))}
            elif op == "quit":
                print(json.dumps({"ok": True}), flush=True)
                return
            else:
                rep = {"ok": False, "error": f"unknown op {op!r}"}
        except (Exception, SystemExit) as e:                    # noqa: BLE001 (a bad request, or a builder tool's sys.exit, must not end
                                                                 # the resident worker)
            rep = {"ok": False, "error": f"{type(e).__name__}: {e}"}
        print(json.dumps(rep), flush=True)


def main(argv):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=("dab", "serve", "info"))
    ap.add_argument("args", nargs="*")
    ap.add_argument("--out")
    ap.add_argument("--root", action="append")
    ap.add_argument("--stroke", type=int, default=1)
    ap.add_argument("--collision", action="store_true", help="(default) carry the refitted collision tree (`collision_tree`, LT-3)")
    ap.add_argument("--grid", type=int, default=64, help="LOD 9 patches per world side (the editor passes its world's: 128 at 65 km)")
    ap.add_argument("--no-collision", action="store_true", help="no collision tree (render arrays only; ~70 ms less math per patch)")
    a = ap.parse_args(argv)
    if a.cmd == "info":
        meta, arrs = read_payload(open(a.args[0], "rb").read())
        print(json.dumps(meta, indent=1))
        return 0
    w = Worker(a.root, not a.no_collision, a.grid)
    if a.cmd == "serve":
        serve(w)
        return 0
    if len(a.args) != 4 or not a.out:
        ap.error("dab X Z RADIUS HEIGHT --out DIR")
    x, z, radius, height = (float(v) for v in a.args)
    tiles = dab_tiles(x, z, radius, height)
    rep = w.delta(tiles, a.stroke, "set", a.out)
    print(json.dumps(rep, indent=1))
    return 0 if rep["patches"] else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
