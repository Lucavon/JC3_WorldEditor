"""The live bake: the patches an edit reached, made by the build's own writer on the live state, while the game runs.

A quick live round (lt_live.py `delta`, `paint`, `roads`) moves the vertices the installed file has: it shows a stroke at once, but it is not what
the next build writes (another mesh, other texel positions, the old LOD 10-12, materials of the old slopes, the old plants). When a stroke ends the
editor asks for the bake: every patch whose cache key (terrain_gen.patch_inputs: the build's own answer to "does this patch change") differs from
the one the game shows is generated with the build's saved pass on the live heightmap (LiveRoads.live_heightmap: node for node what the settle's
heightmap step writes), the live paint, the live road corridors and the live 3D sculpt. The game swaps those exact arrays in (`s3d bake`,
mod/src/features/sculpt3d_live.cpp), so what stands on screen is the settled file and the settle has nothing left to change
(`build.py plan --live PATH=SHA1`: LiveBake.held). A generated file also goes into the build's own patch cache under its key: the settle's
terrain step takes it from there.

The container (LTB1, lt_live.pack's layout): JSON {"stroke", "patches": [{"lod", "x", "z", "sha1", "index_size", "nquads", "nbuckets", "bbox", "atlas",
"map", "material", "indirection", "arrays": [{"name", "offset", "size"}]}]}, then the arrays as the game holds them after loading the file.

No generator and no rule of its own: terrain_gen decides the split, the key and the bytes, lt_ground.instance_blocks reads the plants.

Near patches first, the edited ones before those an edit reaches only at their margin (`order`); up to min(4, half the CPU's threads) of them are made at once
(`take_off`), and all are down (`land`) before the ground under them changes. The bytes do not depend on that.

A process of its own (`lt_bake.py serve`, JSON lines, one reply per request), at a lower priority: a far patch takes a second, and the worker that
answers the brush (lt_live.py) must not wait for it. That worker hands over the live state as files (its `bake_inputs` op); the editor passes them on.
  {"op": "bake", "build": DIR, "roots": [DIR], "out": DIR, "stroke": N, "budget_ms": 250, "inputs": {bake_inputs' reply}, "shown": [patch, ...]}
     -> {"ok", "stroke", "container": PATH | null, "patches": [{"lod", "x", "z", "inputs", "sha1", "path"}], "veg": PATH | null, "left": N, "refused":
        [{"lod", "x", "z", "box", "why"}], "ms"}. "shown" = the patch entries of earlier replies the game holds (`s3d bake list` names their sha1), "live" =
        [[lod, x, z]] it shows a live mesh of (same reply): those come even when their inputs did not change. "left" > 0: send it again (same
        inputs) for the next slice; a patch the game did not take (not in "shown") comes again.
  {"op": "water", "build": DIR, "roots": [DIR], "out": DIR, "inputs": {...}, "shown": id | ""} -> {"ok", "dir": PATH | null, "id", "why"}: the ocean's
        wave maps of the live ground (lt_maps.py) in a folder for `world water DIR`; null = the game shows them (`shown`: the id of the maps it took
        last), or why the build has none.
  {"op": "horizon", ..., "slices": [k, k]} -> the same: the terrain's sun shadow maps the game holds now (`s3d bake list`, "horizon"), for
        `world horizon DIR`.
  {"op": "held", "build": DIR, "shown": [...] [, "roots": [DIR, ...]]} -> {"ok", "live": {game path: sha1}, "slices": []}: the files of the newly built folder the game shows
        already. With "loaded" ([[lod, x, z]]: `lt loaded`), "live" (as above), "roots", "out" and "stroke" also "slices" [{"container", "veg", "patches"}]: the patches
        it has loaded whose file the build changed otherwise (a new road's bed and asphalt, say), to swap in as finished ones too. Each entry has
        its "file" (the game path): taken, it is held like the others, and the game reloads nothing.
  {"op": "release"} closes the build's files (before a build replaces them); {"op": "quit"}.
"""
import concurrent.futures
import contextlib
import hashlib
import io
import json
import os
import sys
import time
import zlib

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import lt_ground  # noqa: E402
import lt_maps  # noqa: E402
import terrain_gen_vanilla as tgv  # noqa: E402

MAGIC = b"LTB1"
PASSES = ((9, (9,)), (10, (10, 11, 12)))     # (a LOD that names the build's pass, the LODs baked with it), the near patches first
MAX_BYTES = 32 << 20                      # a reply's container ends after the patch that passes this (the DLL reads files up to 64 MB)
GRASS = 32.0                              # m round a changed box whose ground plants are made again (slope and material reach)
PLANT_CELL, PLANT_REACH = 32.0, 4.0       # m: the squares changed ground is told in (the finest plant patch), and how far a plant sees (slope: two texels)
TEXTURES = (("triangle_map", "TerrainTriangleMapTexture"), ("displacement", "TerrainDisplacementTexture"),
            ("baked_displacement", "BakedDetailedDisplacementTexture"), ("normal", "TerrainNormalTexture"), ("material", "TerrainMaterialDuplexTexture"),
            ("color", "TerrainColorTexture"), ("ssdf", "TerrainSSDFAtlas"), ("indirection", "TerrainIndirectionTexture"), ("quality", "TerrainQualityTexture"))
SHARED = {"triangle_map": "atlas", "displacement": "atlas", "normal": "atlas", "color": "map", "baked_displacement": "map"}


def _raw(a):
    return zlib.decompress(a.data) if len(a) else b""


def engine_arrays(lod, px, pz, data):
    """(meta, {name: bytes}) of a patch file's terrain and collision as the game holds them after loading it."""
    adf = tgv.AdfFile.from_bytes(data)
    lib = adf.type_library()
    vals = {lib[i.type_hash].name: tgv.decode_instance(adf, i, lib, fit=False) for i in adf.instances
            if lib[i.type_hash].name in ("TerrainPatch", "PhysicsStreamPatchType")}
    tp, phys = vals["TerrainPatch"], vals.get("PhysicsStreamPatchType")
    mesh = tp["TerrainMesh"][0]
    dec = tgv.Decoded(lod, px, pz, adf, lib, [], data)
    dec.tp = tp
    c = dec.cull
    arrays = {"vertices": _raw(mesh["Vertices"]), "positions": _raw(mesh["Vertices2"]), "indices": _raw(mesh["Indices"]),
              "quad_infos": _raw(mesh["QuadInfos"]), "triangle_indices": _raw(mesh["TriangleIndices"]), "group_tri_indices": _raw(mesh["GroupTriIndices"]),
              "primitives": dec.prim_bits.astype("<u4").tobytes(), "cull_buckets": tgv.pack_cull(c, c["lo"], c["hi"]),
              "quad_buffer": c["qbuf"].astype("<u2").tobytes(), "collision": _raw(phys["ResourceContainer"]) if phys is not None else b""}
    size = {}
    for name, key in TEXTURES:
        t = tp[key]
        size[name] = [int(t["Width"]), int(t["Height"])]
        arrays[name] = next(_raw(v) for v in t.values() if hasattr(v, "data"))
    for name, of in SHARED.items():
        if size[name] != size["displacement" if of == "atlas" else "color"]:
            raise ValueError("patch %d_%d_%d: %s is %s, the %s maps are not" % (lod, px, pz, name, size[name], of))
    meta = {"lod": lod, "x": px, "z": pz, "index_size": int(mesh["IndexTypeSize"]), "nquads": len(arrays["quad_infos"]) // 24, "nbuckets": len(c["start"]),
            "bbox": [float(v) for v in mesh["BoundingBox"]], "atlas": size["displacement"], "map": size["color"], "material": size["material"],
            "indirection": size["indirection"]}
    return meta, arrays


def ground_points(lod, px, pz, data):
    """[n, 4] int64 of a patch file: every displaced texel as world X, Y, Z in 1/64 m and its material texel."""
    adf = tgv.AdfFile.from_bytes(data)
    lib = adf.type_library()
    tp = next(tgv.decode_instance(adf, i, lib, fit=False) for i in adf.instances if lib[i.type_hash].name == "TerrainPatch")
    m, t = tgv.Mesh(tp, lod), tp["TerrainMaterialDuplexTexture"]
    e, (ox, oz, _size) = m.texels(), tgv.patch_box(lod, px, pz)
    w, h = int(t["Width"]), int(t["Height"])
    mat = np.frombuffer(next(_raw(v) for v in t.values() if hasattr(v, "data")), "<u4").reshape(h, w)
    return np.column_stack([np.round((m.surface(e) + [ox, 0, oz]) * 64).astype(np.int64), mat[e["j"] * h // m.h, e["i"] * w // m.w].astype(np.int64)])


def changed_ground(lod, px, pz, old, new):
    """The world rects (one per PLANT_CELL square) where the ground or its material differs between two files of a LOD 9 patch: there the plants the
    game samples from the ground (grass, loose rocks and wood) are other ones."""
    a, b = ground_points(lod, px, pz, old), ground_points(lod, px, pz, new)
    if a.shape == b.shape:                                    # (the same quads, the usual case: only the texels that differ are looked at)
        k = (a != b).any(1)
        a, b = a[k], b[k]
    rows = lambda v: np.ascontiguousarray(v).view("V32").ravel()                     # noqa: E731
    q = np.frombuffer(np.setxor1d(rows(a), rows(b)).tobytes(), np.int64).reshape(-1, 4)[:, [0, 2]] / 64
    if not len(q):
        return []
    cells, at_ = np.unique(np.floor(q / PLANT_CELL), axis=0, return_inverse=True)
    lo, hi = np.full(cells.shape, np.inf), np.full(cells.shape, -np.inf)
    np.minimum.at(lo, at_.ravel(), q)
    np.maximum.at(hi, at_.ravel(), q)
    return np.hstack([lo - PLANT_REACH, hi + PLANT_REACH]).tolist()


def game_bytes(entry, file):
    """The bytes of the patch the game shows: its finished patch's (`entry`, a patch entry of an earlier reply), else the installed file's; None = not known."""
    if entry is None:
        return file
    try:
        with open(entry["path"], "rb") as f:
            data = f.read()
    except (KeyError, OSError):
        return None
    return data if hashlib.sha1(data).hexdigest() == entry["sha1"] else None


def write_container(path, stroke, patches):
    """Write the LTB1 file of `patches` [(meta with sha1, arrays)]."""
    import lt_live
    metas, blobs = [], []
    for meta, arrays in patches:
        metas.append(dict(meta, arrays=[{"name": n, "size": len(b)} for n, b in arrays.items()]))
        blobs += arrays.values()
    offs = iter(lt_live.blob_offsets(blobs))
    for m in metas:
        for a in m["arrays"]:
            a["offset"] = next(offs)
    with open(path, "wb") as f:
        f.write(lt_live.pack(MAGIC, {"stroke": stroke, "patches": metas}, blobs))


def write_slice(out, stroke, done, blocks):
    """The files of one slice: {"container", "patches", "veg"} for `s3d bake`; done: [(meta, arrays, the patch's entry)], blocks: the VEG1 blocks."""
    rep = {"container": None, "patches": [d[2] for d in done], "veg": None}
    if done:
        rep["container"] = os.path.join(out, "bake_%d_%d.bin" % (stroke, time.time_ns()))
        write_container(rep["container"], stroke, [d[:2] for d in done])
    if blocks:
        rep["veg"] = os.path.join(out, "bake_veg_%d_%d.json" % (stroke, time.time_ns()))
        with open(rep["veg"], "w", encoding="utf-8") as f:
            json.dump({"format": "VEG1", "stroke": stroke, "blocks": blocks}, f)
    return rep


def name_of(lod, px, pz):
    return "patch_%02d_%02d_%02d" % (lod, px, pz)


def reached(H, lod, boxes):
    """[(lod, px, pz)] of the layer's patches whose cache key can see one of the world boxes (terrain_gen.patch_inputs' own reach)."""
    import terrain_gen as tg
    import worldlayout
    size, m, out = 512 * 2 ** (lod - 9), tg.key_reach(H, lod), set()
    n, (cx, cz), (nx, nz) = 1 << (12 - lod), H.cell, H.cells
    for x0, z0, x1, z1 in boxes:
        a, b = worldlayout.patch_of(x0 - m, z0 - m, size)
        c, d = worldlayout.patch_of(x1 + m, z1 + m, size)
        out |= {(lod, px, pz) for px in range(max(a, cx * n), min(c, (cx + nx) * n - 1) + 1) for pz in range(max(b, cz * n), min(d, (cz + nz) * n - 1) + 1)}
    return sorted(out)


def record_changes(old, new):
    """(remove, y, add) that turn one instance layer's records `old` (bytes, lt_ground.RECORD) into `new` for `veg set`: the file indices gone, the
    [index, y24] whose height moved, and the records of `new` no record of the file becomes (a plant that grows somewhere new, or one that differs in
    more than its height), as [its place in `new`, the 24 bytes as 6 u32]. A record is found again by everything but its height (bytes 4-6), in the
    file's order (the build writes both lists in the order of its candidates), so the three give `new` byte for byte."""
    def split(raw):
        a = np.frombuffer(raw, np.uint8).reshape(-1, 24)
        k = a.copy()
        k[:, 4:7] = 0
        return [bytes(r) for r in k], a[:, 4].astype(int) | a[:, 5].astype(int) << 8 | a[:, 6].astype(int) << 16
    (ka, ya), (kb, yb) = split(old), split(new)
    at = {}
    for i, k in enumerate(ka):
        at.setdefault(k, []).append(i)
    kept, ys, add, last, words = set(), [], [], -1, np.frombuffer(new, "<u4").reshape(-1, 6)
    for n, (k, y) in enumerate(zip(kb, yb)):
        i = next((i for i in at.get(k, ()) if i > last), None)
        if i is None:
            add.append([n] + words[n].tolist())
            continue
        last = i
        kept.add(i)
        if y != ya[i]:
            ys.append([i, int(y)])
    return [i for i in range(len(ka)) if i not in kept], ys, add


def veg_edits(old, new):
    """(VEG1 blocks, records that cannot be made) that turn the instance blocks `old` (lt_ground.instance_blocks of the file the game loaded; its
    records stay the base of every set) into `new`: one entry per layer whose records differ. What `veg set` cannot make is a layer the file does
    not have (or one that is gone from it)."""
    blocks, rest = [], 0
    for key, layers in new.items():
        was = {l[0]: l for l in old.get(key, [])}
        for name, count, crc, lo, hi, raw in layers:
            o = was.pop(name, None)
            if o is None:
                rest += count
            elif o[2] != crc or o[1] != count:
                rem, ys, add = record_changes(o[5], raw)
                blocks.append({"tile": list(key), "layer": "%08x" % name, "count": o[1], "base": o[2], "remove": rem, "y": ys, "add": add, "bounds": lo + hi})
        rest += sum(l[1] for l in was.values())
    return blocks, rest


def sent_blocks(lod, had, blocks):
    """The VEG1 blocks to send for a patch of `lod`: its changed layers, and the layers an earlier set (`had`) changed that are the file's again (an empty
    set)."""
    at = lambda b: (tuple(b["tile"]), b["layer"])                                    # noqa: E731
    have = {at(b) for b in blocks}
    file = lambda b: {k: b[k] for k in ("tile", "layer", "count", "base")}           # noqa: E731
    return [dict(b, stream_lod=lod) for b in blocks] + [dict(file(b), stream_lod=lod, remove=[]) for b in had if at(b) not in have]


class LiveBake:
    """The bakes of one build folder against the build the game holds (`key`: that build's hash; another one starts anew)."""

    def __init__(self, build, key):
        self.build, self.key = build, key
        self.runs = {}                    # pass LOD -> lt_ground.LiveGround
        self.refused = {}                 # (lod, px, pz) -> (inputs key, why): the writer refuses the live shape there
        self.offered = {}                 # patches sent last -> (sha1, the VEG1 blocks before it): not known to be in the game yet
        self.queue = []                   # patches still to look at
        self.seen = None                  # the inputs id the queue was made for
        self.ready = {}                   # pass LOD -> the inputs id its run was prepared from
        self.installed = None             # patch name -> inputs key of the file the game loads
        self.same = {}                    # patch -> inputs key whose bytes are that file's (the edit lies in the key's margin only)
        self.veg = {}                     # patch -> (VEG1 blocks of the last set sent)
        self.changed = []                 # world boxes the queued patches changed in
        self.sea, self.sea_seen = None, None    # lt_maps.LiveWater, the inputs id its maps show
        self.shade = None                 # lt_maps.LiveHorizon
        self.pool, self.flying = None, {}  # the patches the kernel makes at once: patch -> (its cache entry, st, pk, the future of its result)
        self.over = None                  # the height field those stand on

    def run(self, lod, out, inp):
        g = self.runs.setdefault(lod, lt_ground.LiveGround(self.build, lod))
        if self.ready.get(lod) == inp["id"]:                  # (prepared from these inputs: their files need not exist any more)
            return g.use()
        self.land()
        before = g._key
        keep = lambda k: inp[k] if k in inp else lt_ground.KEEP                      # noqa: E731
        g.ready(keep("paint"), keep("sites"), keep("heightmap"), keep("sculpt3d"))
        if g._key != before or g.tiles != inp.get("tiles"):
            import terrain_gen as tg
            tg.native_patch.close_worker()                     # (it reads the run before; its sculpt goes on in this one's)
            if inp.get("tiles") or g.tiles:
                overlay(g.H, inp.get("tiles"))
            g.tiles, g.a["cache"] = inp.get("tiles"), ""
            if not hasattr(self, "digest"):
                self.digest = tg.tool_digest()
        g.a["out"], self.ready[lod] = out, inp["id"]
        return g

    def bake(self, req):
        """One slice of the live bake (the module docstring's op)."""
        import terrain_gen as tg
        t0 = time.perf_counter()
        out, stroke, inp, roots = req["out"], int(req.get("stroke", 0)), req["inputs"], req.get("roots") or []
        os.makedirs(out, exist_ok=True)
        shown = {at(p): p for p in req.get("shown", [])}
        live = {tuple(int(v) for v in p) for p in req.get("live", [])}
        if self.installed is None:
            with open(inp["keys"], encoding="utf-8") as f:
                self.installed = json.load(f)
        again = self.not_taken(shown)
        if inp["id"] != self.seen:                            # new inputs: what they changed, what was still queued, what the game did not take
            boxes = news(inp, self.seen)
            todo = set(self.queue) | again | live
            self.changed = (self.changed if self.queue or again else []) + boxes
            for lod, lods in PASSES:
                H = self.run(lod, out, inp).H
                for L in lods:
                    todo |= set(reached(H, L, boxes))
            self.queue, self.seen = list(todo), inp["id"]
        self.queue = sorted(set(self.queue) | again | live, key=self.order)   # (a stroke and its undo leave the inputs as they were, but a live mesh in the game)
        budget, done, refused, blocks, first, size = float(req.get("budget_ms", 1e9)), [], [], [], True, 0
        while self.queue and (first or 1000 * (time.perf_counter() - t0) < budget and size < MAX_BYTES):
            if "budget_ms" in req and done and done[-1][2]["lod"] == 9 < self.queue[0][0]:
                break                                         # (in slices, a finished near patch does not wait for a far one)
            first, p = False, self.queue.pop(0)
            lod, px, pz = p
            g = self.run(next(q for q, lods in PASSES if lod in lods), out, inp)
            for a, H, tasks in tg.sculpt_groups(g.a, g.H, [p]):    # (a patch no 3D stroke reaches is built over the plain ground, as the build does)
                if tasks:
                    break
            split, flags = tg.patch_split(a, H, lod, px, pz)
            inputs, now = tg.patch_inputs(H, lod, px, pz, flags), shown.get(p)
            if p not in live and inputs == self.showing(p, shown):
                self.refused.pop(p, None)
                continue
            got = None
            if self.refused.get(p, (None,))[0] != inputs:
                self.take_off(tg, g, [p] + self.queue, live, shown)
                got = self.make(tg, a, H, lod, px, pz, split, flags)
                if isinstance(got, str):
                    self.refused[p] = (inputs, got)
            if got is None or isinstance(got, str):
                refused.append(p)
                continue
            self.refused.pop(p, None)
            data, entry = got
            sha, file = hashlib.sha1(data).hexdigest(), self.file(roots, lod, px, pz)
            if now is None and p not in live and file is not None and hashlib.sha1(file).hexdigest() == sha:
                self.same[p] = inputs
                continue
            meta, arrays = engine_arrays(lod, px, pz, data)
            size += sum(len(a) for a in arrays.values())
            self.offered[p] = (sha, self.veg.get(p, []))
            done.append((dict(meta, sha1=sha, grass=self.grass(p, game_bytes(now, file) if p not in live else None, data)), arrays, {"lod": lod, "x": px, "z": pz, "inputs": inputs, "sha1": sha, "path": entry}))
            if file is not None:
                bl, rest = veg_edits(lt_ground.instance_blocks(file), lt_ground.instance_blocks(data))
                done[-1][2]["veg_rest"] = rest
                blocks += sent_blocks(lod, self.veg.get(p, []), bl)
                self.veg[p] = bl
        rep = dict(write_slice(out, stroke, done, blocks), ok=True, stroke=stroke, left=len(self.queue),
                   refused=[{"lod": p[0], "x": p[1], "z": p[2], "box": box_of(*p), "why": self.refused[p][1]} for p in refused])
        rep["ms"] = round(1000 * (time.perf_counter() - t0), 1)
        return rep

    def order(self, p):
        """The near patches first, of those the edited ones: the others are only reached by its margin."""
        x0, z0, x1, z1 = box_of(*p)
        return p[0], not any(b[0] < x1 and b[2] > x0 and b[1] < z1 and b[3] > z0 for b in self.changed), p

    def showing(self, p, shown):
        """The inputs key of the file or finished patch the game shows for patch p."""
        return shown[p]["inputs"] if p in shown else self.same.get(p, self.installed.get(name_of(*p)))

    def entry(self, tg, H, p, flags):
        return os.path.join(self.build, "work", "terrain", "cache", "%s.%s.streampatch" % (name_of(*p), tg.patch_key(H, self.digest, *p, flags)))

    def take_off(self, tg, g, patches, live, shown):
        """Keeps the next patches of the pass that need the writer under way, a few at once (each takes up to 2 s): `make` takes them as their turn comes. Stops as soon as the first
        of `patches` is done: it goes to the game before the others are even prepared (a near one takes a second to prepare: two of them, not more, are ahead)."""
        n = min(2 if patches[0][0] == 9 else 4, (os.cpu_count() or 2) // 2)
        lods = next(lods for _q, lods in PASSES if patches[0][0] in lods)
        for p in patches if n > 1 else []:
            first = self.flying.get(patches[0])
            if len(self.flying) >= n or p[0] not in lods or (first is not None and first[3].done()):
                return
            if p in self.flying:
                continue
            for a, H, some in tg.sculpt_groups(g.a, g.H, [p]):
                if some:
                    break
            if H is not self.over:                             # (over the plain ground, or the sculpted one: another worker, and to open it closes this one)
                if p != patches[0] and any(not f[3].done() for f in self.flying.values()):
                    return
                self.wait()
            split, flags = tg.patch_split(a, H, *p)
            inputs, entry = tg.patch_inputs(H, *p, flags), self.entry(tg, H, p, flags)
            if not (p in live or inputs != self.showing(p, shown)) or self.refused.get(p, (None,))[0] == inputs or os.path.exists(entry):
                continue
            st, pk = tg.native_patch.whole_task(a, *p, H, split)
            self.pool = self.pool or concurrent.futures.ThreadPoolExecutor(4)
            self.over, self.flying[p] = H, (entry, st, pk, self.pool.submit(tg.native_patch._run_task, st, pk))

    def wait(self):
        """Until no patch is under way; their results stay (they need no worker)."""
        concurrent.futures.wait([f[3] for f in self.flying.values()])

    def land(self):
        """Waits for the patches under way and drops them: their ground is about to change."""
        if self.pool is not None:
            self.pool.shutdown(wait=True, cancel_futures=True)
        self.pool, self.flying, self.over = None, {}, None

    def not_taken(self, shown):
        """The patches of the last slice the game does not show (it refused the slice, or the patch was edited since): they come again, and so do the plants
        they took with them."""
        out = {p for p, (sha, _veg) in self.offered.items() if p not in shown or shown[p]["sha1"] != sha}
        for p in out:
            self.veg[p] = self.offered[p][1] + self.veg.get(p, [])
        self.offered = {}
        return out

    def make(self, tg, a, H, lod, px, pz, split, flags):
        """(bytes, path) of the patch as the build writes it: its cache entry, made when it is not there yet; or the writer's refusal (str)."""
        name = name_of(lod, px, pz)
        src = entry = self.entry(tg, H, (lod, px, pz), flags)
        up = self.flying.pop((lod, px, pz), None)
        if not os.path.exists(entry):
            tg.native_patch.job_begin()
            try:
                if up is not None and up[0] == entry:
                    src, _st, _note = tg.native_patch.whole_write(up[1], up[2], up[3].result(), a)
                else:
                    self.wait()                                # (it may open another worker)
                    src, _st, _note = tg.write_patch_ladder(a, lod, px, pz, H, split)
            except SystemExit as e:
                return str(e)
            finally:
                tg.native_patch.job_end()
            tg._store_entry(dict(a, cache=os.path.dirname(entry)), name + ".streampatch", src, entry)
        with open(src, "rb") as f:
            return f.read(), entry

    def grass(self, p, before, data):
        """The world rects of LOD 9 patch p whose ground plants change with its new bytes: where they differ from those the game shows (`before`); where a live
        mesh stands (None: no bytes), the changed boxes and the material's reach round them, or all of it."""
        if p[0] != 9:
            return []
        if before is not None:
            return changed_ground(*p, before, data)
        x0, z0, x1, z1 = (float(v) for v in box_of(*p))
        cut = [[max(b[0] - GRASS, x0), max(b[1] - GRASS, z0), min(b[2] + GRASS, x1), min(b[3] + GRASS, z1)] for b in self.changed]
        return [[float(v) for v in c] for c in cut if c[0] < c[2] and c[1] < c[3]] or [[x0, z0, x1, z1]]

    @staticmethod
    def file(roots, lod, px, pz):
        """The bytes of the file the game loads for the patch (the first root's copy, else vanilla's), or None."""
        rel = tgv.patch_path(lod, px, pz)
        for r in roots:
            p = os.path.join(r, *rel.split("/"))
            if os.path.isfile(p):
                with open(p, "rb") as f:
                    return f.read()
        return tgv.vanilla_read(rel)

    def water(self, req):
        """The `water` op (the module docstring)."""
        inp = req["inputs"]
        if self.sea is None:
            try:
                self.sea = lt_maps.LiveWater(req.get("roots") or [], os.path.join(self.build, "work"))
            except lt_maps.NoMaps as e:
                return {"ok": True, "dir": None, "id": "", "why": str(e)}
        if inp["id"] != self.sea_seen:
            H = self.run(PASSES[0][0], req["out"], inp).H
            self.sea.update(plain(H), news(inp, self.sea_seen))
            self.sea_seen = inp["id"]
        now = self.sea.id()
        return {"ok": True, "dir": self.sea.write(req["out"]) if now != req.get("shown") else None, "id": now, "why": ""}

    def horizon(self, req):
        """The `horizon` op (the module docstring)."""
        inp = req["inputs"]
        try:
            self.shade = self.shade or lt_maps.LiveHorizon(os.path.join(self.build, "work"))
        except lt_maps.NoMaps as e:
            return {"ok": True, "dir": None, "id": "", "why": str(e)}
        self.shade.update(plain(self.run(PASSES[0][0], req["out"], inp).H), sorted({int(k) for k in req["slices"] if 0 <= int(k) < 32}))
        now = self.shade.id()
        return {"ok": True, "dir": self.shade.write(req["out"]) if self.shade.maps and now != req.get("shown") else None, "id": now, "why": ""}

    def release(self):
        self.land()
        for g in self.runs.values():
            g.release()
        self.ready = {}
        for m in (self.sea, self.shade):
            if m is not None:
                m.drop()


def plain(H):
    """The heightmap's ground of a pass, without its 3D sculpt (terrain_sculpt3d.Sculpt3dField wraps it as `base`): what the build's global maps read."""
    return H if isinstance(getattr(H, "base", ""), str) else H.base


def news(inp, seen):
    """The world boxes that changed between the inputs number `seen` (None = the build's own state) and `inp`: its own when it is the next one (an edit
    may end a cycle before every op of it ran), else all since the build."""
    return inp["boxes"] if seen is not None and inp["id"] == seen + 1 else inp["all"]


def at(p):
    """(lod, x, z) of a patch entry as the editor sends it back (Godot's JSON has no whole numbers: 9 comes as 9.0)."""
    return int(p["lod"]), int(p["x"]), int(p["z"])


def box_of(lod, px, pz):
    """The world rect [x0, z0, x1, z1] of a patch."""
    ox, oz, s = tgv.patch_box(lod, px, pz)
    return [ox, oz, ox + s, oz + s]


def forest_sheet(data):
    """The far forest of a LOD 12 file's bytes (ForestMesh + VegetationDataBuffer, `docs/terrain.md` "Far forest"), or None without one."""
    from avadf import AdfFile
    adf = AdfFile.from_bytes(data)
    lib = adf.type_library()
    return [bytes(i.data) for i in adf.instances if lib[i.type_hash].name in ("ForestMesh", "VegetationDataBuffer")] or None


def same_forest(lod, old, new):
    """Does the game draw the far forest of the file `new` with `old` loaded? A swap leaves that sheet as the loaded file had it: another one needs the reload."""
    return lod != 12 or (old is not None and forest_sheet(old) == forest_sheet(new))


def held(build, shown, roots=None):
    """{game path: sha1} of the built folder's patches the game shows already (terrain, plants, far forest), for `build.py plan --live`.
    roots: where the game loads its files from; without them a LOD 12 patch counts as not shown."""
    with open(os.path.join(build, "manifest.json"), encoding="utf-8") as f:
        files = json.load(f)["files"]
    out = {}
    for p in shown:
        rel = tgv.patch_path(*at(p))
        if files.get(rel, {}).get("sha1") != p["sha1"] or p.get("veg_rest"):
            continue
        lod, x, z = at(p)
        if lod == 12:
            with open(os.path.join(build, "out", *rel.split("/")), "rb") as f:
                if not same_forest(lod, LiveBake.file(roots, lod, x, z) if roots else None, f.read()):
                    continue
        out[rel] = p["sha1"]
    return out


def new_files(req, live, had):
    """The `held` op's "slices": the loaded patches whose file in the new build is another one than the game's, and that it does not show already. The
    plan would reload them, and a reload shows the bare far mesh for a second or two. had: {patch: VEG1 blocks} of the live bake's sets (LiveBake.veg)."""
    with open(os.path.join(req["build"], "manifest.json"), encoding="utf-8") as f:
        files = json.load(f)["files"]
    slices, done, blocks, size = [], [], [], 0
    shown, live_mesh = {at(p): p for p in req.get("shown", [])}, {tuple(int(v) for v in p) for p in req.get("live", [])}

    def end():
        nonlocal done, blocks, size
        if done:
            slices.append(write_slice(req["out"], int(req.get("stroke", 0)), done, blocks))
        done, blocks, size = [], [], 0

    for lod, x, z in sorted(tuple(int(v) for v in p) for p in req.get("loaded", [])):
        rel = tgv.patch_path(lod, x, z)
        new, path = files.get(rel, {}).get("sha1"), os.path.join(req["build"], "out", *rel.split("/"))
        if new is None or rel in live or not os.path.isfile(path):
            continue
        old = LiveBake.file(req.get("roots") or [], lod, x, z)
        if old is None or hashlib.sha1(old).hexdigest() == new:
            continue
        with open(path, "rb") as f:
            data = f.read()
        bl, rest = veg_edits(lt_ground.instance_blocks(old), lt_ground.instance_blocks(data))
        if not same_forest(lod, old, data):
            continue
        if rest:                                              # (plants the swap cannot make: the reload brings them)
            continue
        meta, arrays = engine_arrays(lod, x, z, data)
        was = game_bytes(shown.get((lod, x, z)), old) if (lod, x, z) not in live_mesh else None
        whole = [[float(v) for v in box_of(lod, x, z)]]
        grass = [] if lod != 9 else changed_ground(lod, x, z, was, data) if was is not None else whole
        done.append((dict(meta, sha1=new, grass=grass), arrays, {"lod": lod, "x": x, "z": z, "inputs": "", "sha1": new, "path": path, "file": rel, "veg_rest": 0}))
        blocks += sent_blocks(lod, had.get((lod, x, z), []), bl)
        size += sum(len(a) for a in arrays.values())
        if size >= MAX_BYTES:
            end()
    end()
    return slices


def overlay(H, path):
    """Put the live nodes of `path` (LiveRoads.live_tiles: npz "at" [n, 2] rows / columns, "nodes" [n] float32 blocks in file order) into the run of a
    mapped heightmap (hm_window.Flipped): the map is opened again copy-on-write, so only the pages under the blocks take memory and the file stays
    as it is. The run then reads what LiveRoads.live_heightmap would write. path None: the plain map again."""
    hm = plain(H).hm
    mm = np.load(hm.path, mmap_mode="c")
    if path:
        with np.load(path) as z:
            for k, (r0, c0) in enumerate(z["at"]):
                a = z["n%d" % k]
                mm[r0:r0 + a.shape[0], c0:c0 + a.shape[1]] = a
    hm._view, hm.live = mm[::-1], path or None
    H.__dict__.pop("_ns", None)                                # (a sampler opened over the map before)


def serve():
    try:
        sys.path.insert(0, os.path.join(HERE, "..", "editor"))
        import priority
        priority.lower("below")                               # (the game and the brush's worker come first)
    except ImportError:
        pass
    bakes = {}
    for line in sys.stdin:
        if not line.strip():
            continue
        try:
            req = json.loads(line)
            op = req.get("op")
            with contextlib.redirect_stdout(io.StringIO()):    # (terrain_gen prints; stdout is the reply channel)
                if op in ("bake", "water", "horizon"):
                    bd = os.path.abspath(req["build"])
                    if bd not in bakes or bakes[bd].key != req["inputs"]["hash"]:
                        for b in bakes.values():
                            b.release()
                        bakes = {bd: LiveBake(bd, req["inputs"]["hash"])}
                    rep = getattr(bakes[bd], op)(req)
                elif op == "held":
                    live = held(req["build"], req.get("shown", []), req.get("roots"))
                    b = bakes.get(os.path.abspath(req["build"]))
                    rep = {"ok": True, "live": live, "slices": new_files(req, live, b.veg if b else {}) if req.get("loaded") else []}
                elif op == "release":
                    for b in bakes.values():
                        b.release()
                    rep = {"ok": True}
                elif op == "quit":
                    rep = None
                else:
                    rep = {"ok": False, "error": "unknown op %r" % op}
        except (Exception, SystemExit) as e:                   # noqa: BLE001 (a bad request must not end the resident worker)
            rep = {"ok": False, "error": "%s: %s" % (type(e).__name__, e)}
        print(json.dumps(rep if rep is not None else {"ok": True}), flush=True)
        if rep is None:
            return


if __name__ == "__main__":
    if sys.argv[1:2] != ["serve"]:
        sys.exit(__doc__)
    serve()
