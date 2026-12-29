"""LT-5 / RL-4 live ground: the LOD 9 ground material (TerrainMaterialDuplexTexture) of a patch with the paint and the road corridors as
they are in the editor now, computed with the build's own math (terrain_gen.patch_material on the run the build's terrain step used), for
an LTP1 payload array `material_duplex` (docs/research/LT_live_terrain.md §7 "LT-5", docs/research/RL_roads_live.md §2 "Material").

The run comes from the build: `work/terrain/gen_<i>.args.json` of the pass that makes LOD 9 (the step writes it). Overrides replace some of
its inputs (with_overrides): `--paint` by a spec made from the live paint tiles (terrain_paint.spec_for on the editor's live folder and
the paint_layer entities it sends, so a layer added after the build works too), `--sites` by the build's sites.json with the live road
corridors in place of theirs (live_sites: RL-4, the corridor entries r6_track.curve_corridors makes for the edited curves). The ground
shape is the build's: a live sculpt or road bed not yet settled keeps its old slope classes until the settle build. A run whose LOD 9 mesh
follows the corridors (--fine-grid) cannot take live sites (the game's mesh is the build's): follows_corridors.

The run must see the ground of the files the game holds. A quad's slot in a patch's atlas is its rank by longest edge (terrain_gen.build_patch),
so other heights give another slot order in a map of the same size: on the game's quads that shows every moved quad with another quad's
material (2026-11-08: a settle an edit cancelled had left its new heightmap.npy). So `--heightmap` is a pin of the installed one
(pin_heightmap), and LiveGround.material refuses a run whose atlas normal is not the patch's (OtherGround).

Usage (from workspace/): python tools/re/lt_ground.py BUILD_DIR PX PZ [--spec PAINT_SPEC.json] [--sites SITES.json]
   (prints the duplex size + CRC)
"""
import json
import os
import sys
import time
import zlib

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)


def pass_argv(build_dir, lod=9):
    """The saved terrain_gen.py argv of the build pass that makes `lod`, or None (built before LT-5: build once more)."""
    d = os.path.join(build_dir, "work", "terrain")
    if not os.path.isdir(d):
        return None
    for name in sorted(os.listdir(d)):
        if name.startswith("gen_") and name.endswith(".args.json"):
            with open(os.path.join(d, name), encoding="utf-8") as f:
                argv = json.load(f)
            if "--lods" in argv and str(lod) in argv[argv.index("--lods") + 1].split(","):
                return argv
    return None


KEEP = object()     # an override that keeps the build's own value (LiveGround.ready)


def with_overrides(argv, overrides):
    """argv with --jobs 1, no cache / report / only, and each option of `overrides` ({"--paint": path | None, "--sites": path | None,
    "--heightmap": path, "--sculpt3d": path | None}) put in place of the build's: a path replaces its value, None drops the option. An option not in `overrides` keeps
    the build's value."""
    drop = {"--jobs", "--cache", "--report", "--only"} | set(overrides)
    out, it = [], iter(argv)
    for a in it:
        if a in drop:
            next(it)
            continue
        out.append(a)
    out += ["--jobs", "1"]
    for k in ("--paint", "--sites", "--heightmap", "--sculpt3d"):
        if overrides.get(k):
            out += [k, overrides[k]]
    return out


def follows_corridors(argv):
    """True when the run's LOD 9 mesh is split along the corridors (--fine-grid): the material of live corridors would be that of another mesh
    than the game's (the build's), so live sites are not used then (the settle builds the road material)."""
    return "--fine-grid" in argv and argv[argv.index("--fine-grid") + 1] not in ("", "0")


def run_world(argv):
    """The world layout (JC3_WORLD value, "" = vanilla) the build ran a pass with: its baked heightmap's extent sidecar records it
    (terrain_gen.extent_spec; the builder sets JC3_WORLD for every tool it runs, and the heightfield refuses another layout)."""
    hm = argv[argv.index("--heightmap") + 1] if "--heightmap" in argv else ""
    if hm and os.path.exists(hm + ".json"):
        with open(hm + ".json", encoding="utf-8") as fh:
            return json.load(fh).get("world", "")
    return ""


PIN_DIR = "live_held"     # work/<PIN_DIR>/<tag>/: the baked heightmap of the build the game holds (pin_heightmap)


def pin_heightmap(build_dir, tag):
    """Path of a hard link (linkcopy, OP-5) of the build's baked heightmap.npy, with a copy of its extent sidecar, in work/live_held/<tag>/, or
    None (no saved LOD 9 pass, or its heightmap is no .npy). `tag` names the build the game holds: the caller pins while the folder is that
    build. A build replaces heightmap.npy with a new file, so the pin keeps the bytes the game's patches were made from until the next install,
    even when that build is cancelled. Made once per tag; the pins of other tags go (one still mapped stays until the next new pin)."""
    import shutil
    import linkcopy
    argv = pass_argv(build_dir)
    hm = argv[argv.index("--heightmap") + 1] if argv and "--heightmap" in argv else ""
    if not hm.lower().endswith(".npy") or not os.path.exists(hm):
        return None
    root = os.path.join(build_dir, "work", PIN_DIR)
    dst = os.path.join(root, tag, os.path.basename(hm))
    if not os.path.exists(dst):
        for old in os.listdir(root) if os.path.isdir(root) else []:
            shutil.rmtree(os.path.join(root, old), ignore_errors=True)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        if os.path.exists(hm + ".json"):
            shutil.copyfile(hm + ".json", dst + ".json")
        linkcopy.link_or_copy(hm, dst)                         # (last: the file's presence says the pin is whole)
    return dst


class OtherGround(Exception):
    """The run's ground is not the patch's: its material map would be in another slot order than the game's quads (module docstring)."""


def _sig(path):
    if not path:
        return None
    st = os.stat(path)
    return (path, st.st_mtime_ns, st.st_size)


_ACTIVE = [None]    # the LiveGround whose constants terrain_gen holds now


class LiveGround:
    """One build's run of the pass that makes `lod` (LOD 9: the ground material and the small plants; 10: the LOD 10-12 pass, the trees),
    re-made when the build's argv or an override file (paint spec, live sites, pinned heightmap) changes."""

    def __init__(self, build_dir, lod=9):
        self.build_dir = os.path.abspath(build_dir)
        self.lod = lod
        self._key = None
        self.a = self.H = None
        self.argv = None
        self.tiles = None                                     # (lt_bake: the live node blocks laid over a mapped heightmap)

    def ready(self, paint=KEEP, sites=KEEP, heightmap=KEEP, sculpt3d=KEEP):
        """The run with the build's argv and these overrides: a path, None (no such input) or KEEP (the build's own). The prepared run is
        kept while the argv, the override files and the build's own input files it keeps (heightmap, sites, paint: a rebuild replaces
        them under the same argv) are the same (path, mtime, size)."""
        argv = pass_argv(self.build_dir, self.lod)
        if argv is None:
            raise RuntimeError("%s has no saved terrain pass (work/terrain/gen_*.args.json): build once with this version" % self.build_dir)
        ov = {k: v for k, v in (("--paint", paint), ("--sites", sites), ("--heightmap", heightmap), ("--sculpt3d", sculpt3d)) if v is not KEEP}
        own = [(k, argv[argv.index(k) + 1]) for k in ("--heightmap", "--sites", "--paint", "--sculpt3d") if k in argv and k not in ov]
        key = (tuple(argv), tuple(sorted((k, _sig(v)) for k, v in ov.items())),
               tuple((k, _sig(v) if v and os.path.exists(v) else None) for k, v in own))
        if key != self._key:
            import terrain_gen as tg
            import worldlayout
            sys.modules.setdefault("terrain_gen", tg)
            w = run_world(argv)
            if w != worldlayout.env():                         # the build's layout (a 65 km world): as the builder ran the pass
                worldlayout.from_env(w)
            tg._STEEP.clear(), tg._SPLIT.clear()               # (kept per id(H): a new field may get a freed one's id)
            self.a, _opts, self.H = tg.prepare(with_overrides(argv, ov))
            self._mats = list(tg.MATS), dict(tg.MAT_ALBEDO)
            self._key, _ACTIVE[0] = key, self
        self.argv = argv
        return self.use()

    def use(self):
        """Give terrain_gen this run's constants back (style, materials, mesh mode are module state) when another run was prepared or used since:
        the LOD 9 pass is adaptive with the layer's plants, the LOD 10-12 pass uniform with its tree density."""
        if _ACTIVE[0] is not self:
            import terrain_gen as tg
            tg.apply_style(self.a["style"])
            tg.MATS[:], albedo = self._mats[0], self._mats[1]    # (with the painted looks' own materials: terrain_paint.Paint adds them)
            tg.MAT_ALBEDO.clear(), tg.MAT_ALBEDO.update(albedo)
            tg.MESH.update(self.a["mesh"])
            _ACTIVE[0] = self
        return self

    def release(self):
        """Drop the prepared run and the native patch worker that holds its height field (on a big world the run maps the build's
        heightmap.npy, hm_window.Flipped); the next ready() prepares it again. Returns the build files the run had mapped."""
        import hm_window
        import native_patch
        held = []
        if self.H is not None and isinstance(getattr(self.H, "hm", None), hm_window.Flipped):
            held.append(os.path.abspath(self.H.hm.path))
        self.a = self.H = self._key = None
        if _ACTIVE[0] is self:
            _ACTIVE[0] = None
        native_patch.release()
        return held

    def material(self, px, pz, box=None, raw=None, normal_crc=None):
        """(raw u32 [h, w] duplex before the 4-key limit, final duplex (limit_cell_keys), atlas (aw, ah), ms) of LOD 9 patch (px, pz).
        With box (world x0, z0, x1, z1) and raw (this patch's raw map from an earlier call): only the quads reaching box are
        recomputed and merged into raw, then limited: the same bytes as a full recompute (the limit is a function of the raw map).
        normal_crc (the CRC-32 of the atlas normal map of the patch the game holds): raises OtherGround when the run's differs."""
        import terrain_gen as tg
        t0 = time.perf_counter()
        new, normal, atlas = tg.patch_material(9, px, pz, self.H, self.a, box if raw is not None else None)
        if normal_crc is not None and zlib.crc32(normal.tobytes()) & 0xFFFFFFFF != normal_crc:
            raise OtherGround("the ground of this run is not the patch the game holds: the settle brings the material")
        if box is not None and raw is not None:
            if raw.shape != new.shape:
                raise ValueError("patch %d,%d: the atlas changed (%s vs %s): full recompute needed" % (px, pz, raw.shape, new.shape))
            new = np.where(new != 0, new, raw)
        final, _dropped = tg.limit_cell_keys(new, normal)
        return new, final, atlas, round(1000 * (time.perf_counter() - t0), 1)


def write_spec(out_dir, layer_dir, origin, cells, entities):
    """(path, spec) of the live paint spec (terrain_paint.spec_for) written to out_dir; (None, None) when nothing is painted."""
    import terrain_paint
    spec = terrain_paint.spec_for(layer_dir, origin, cells, entities)
    if spec is None:
        return None, None
    os.makedirs(out_dir, exist_ok=True)
    p = os.path.join(out_dir, "live_paint.json")
    body = json.dumps(spec, sort_keys=True)
    old = open(p, encoding="utf-8").read() if os.path.exists(p) else None
    if old != body:                           # unchanged spec keeps its mtime (LiveGround.ready keeps its run)
        with open(p, "w", encoding="utf-8") as f:
            f.write(body)
    return p, spec


def live_sites(spec, entries):
    """The sites dict `spec` (a build's sites.json) with the corridors of `entries` ({name: terrain_sites corridor}, r6_track.curve_corridors)
    in place of theirs, at their place in the list (what `r6_track.py sites` writes for the same curves: one entry per curve, in curve order);
    a name the spec lacks is added at the end, as r6_track.py sites adds it."""
    old = {c["name"] for c in spec.get("corridors", [])}
    return dict(spec, corridors=[entries.get(c["name"], c) for c in spec.get("corridors", [])] +
                [c for n, c in entries.items() if n not in old])


# ---------------------------------------------------------------- RL-10: the baked instances a live corridor clears (build/rl10/plan.md)

VEG_PAIRS = ((9, 7), (10, 9), (12, 11))   # (stream LOD of a file, LOD of its instance tiles): small plants, trees, ridge trees
RECORD = np.dtype([("x", "<u2"), ("z", "<u2"), ("rest", "V20")])     # an instance record as the file holds it (24 bytes; X, Z: terrain_gen_vanilla.record_xz)


def tile_size(tl):
    """Side (m) of an instance tile of LOD tl (LOD 7: 128 m)."""
    return 128 << (tl - 7)


def instance_blocks(data):
    """{(tx, tz, tile LOD): [(layer name, count, CRC-32 hex of its records, bounds min [3], bounds max [3] (float32), raw records)]} of the
    InstanceDataPatch blocks of one stream patch file's bytes. The records are the count x 24 bytes as the file (and the loaded block) holds
    them; the CRC is zlib.crc32 of them, what `veg probe` reports (mod/src/features/live_veg.cpp)."""
    import terrain_gen_vanilla  # noqa: F401  (puts the ADF package on sys.path)
    from avadf import AdfFile
    from avadf.values import Decoder
    adf = AdfFile.from_bytes(data)
    lib = adf.type_library()
    f32 = lambda a: [float(np.float32(x)) for x in a]                                   # noqa: E731
    out = {}
    for inst in adf.instances:
        if lib[inst.type_hash].name != "InstanceDataPatch":
            continue
        dec = Decoder(lib, inst.data, adf.string_lookup())      # decode_instance's own decoder, kept for the array offsets
        v = dec.decode_root(inst.type_hash)
        layers = []
        for L in v["InstanceDataLayers"]:
            its = L["Instances"]
            off = dec.offsets.get(id(its)) if len(its) else 0
            raw = bytes(inst.data[off:off + 24 * len(its)])
            if len(raw) != 24 * len(its):
                raise ValueError("instance array outside its block")
            layers.append((int(L["Name"]), len(its), "%08x" % zlib.crc32(raw), f32(L["BoundingMin"]), f32(L["BoundingMax"]), raw))
        out[(int(v["PatchX"]), int(v["PatchZ"]), int(v["PatchLod"]))] = layers
    return out


def veg_tiles(boxes):
    """Sorted [(stream LOD, tile LOD, tx, tz)] of every instance tile inside the world that the world boxes (x0, z0, x1, z1) meet."""
    import worldlayout
    out = set()
    for L, tl in VEG_PAIRS:
        s = tile_size(tl)
        n = int(worldlayout.SIZE // s)
        for x0, z0, x1, z1 in boxes:
            a, b = worldlayout.patch_of(x0, z0, s)
            c, d = worldlayout.patch_of(x1, z1, s)
            out |= {(L, tl, tx, tz) for tx in range(max(a, 0), min(c, n - 1) + 1) for tz in range(max(b, 0), min(d, n - 1) + 1)}
    return sorted(out)


def build_base(build_dir):
    """"vanilla" when the build edits the game's own patches (terrain.base vanilla: its heightmap's extent sidecar says so), else "generated"."""
    p = os.path.join(build_dir, "work", "heightmap", "heightmap.npy.json")
    if os.path.exists(p):
        with open(p, encoding="utf-8") as fh:
            if json.load(fh).get("base") == "vanilla":
                return "vanilla"
    return "generated"


def veg_blocks(build_dir, sites, boxes, read_file, grounds=None, tiles=(), heightmap=KEEP):
    """RL-10 (build/rl10/plan.md §2-§3): ([(key, file count, base CRC hex, remove)], skipped [{tile, layer?, why}]) for every instance layer
    of the files the game loaded that the world boxes (x0, z0, x1, z1) meet, and of `tiles` [(stream LOD, tile LOD, tx, tz)]; key = (stream
    LOD, tx, tz, tile LOD, layer name). `remove` =
    the sorted indices of the file's records that the build's own rule clears with `sites` (a sites.json path: the build's with the live
    corridors, live_sites; KEEP = the build's own), from scratch: an empty list = the file's list back.
      - a generated build (terrain_gen: island, Europe): a tree or ridge tree (TREE_LAYER of a LOD 9 / 11 tile) goes when it fails
        terrain_gen.tree_room at its record and at every corner of its rounding cell (terrain_gen_check.room_in_cell, the checker's rule: a
        tree the build could have kept stays), a small plant (SMALL_LAYERS of a LOD 7 tile) when terrain_gen.plant_room fails at every corner; each on
        the run of the pass that made its file (LOD 9: plants, LOD 10-12: trees), the build's paint, `sites`. A file the build did not make
        (vanilla's) is skipped;
      - a vanilla-base build (terrain_gen_vanilla.edit_patch): every layer's records where Edit.cleared (sites clear >= 0.5) is True.
    read_file(stream LOD, hx, hz) -> (instance_blocks of the file the game loaded or None, its source: a path, "vanilla" or "none").
    grounds: {pass LOD: LiveGround} kept by the caller between calls (filled here). heightmap: the runs' `--heightmap` (LiveGround.ready)."""
    import worldlayout
    import terrain_gen_vanilla as tgv
    bd = os.path.abspath(build_dir)
    grounds = {} if grounds is None else grounds
    skipped = []
    if build_base(bd) == "vanilla":
        import types
        import terrain_sites
        hd = os.path.join(bd, "work", "heightmap")
        w = run_world(["--heightmap", os.path.join(hd, "heightmap.npy")])
        if w != worldlayout.env():
            worldlayout.from_env(w)
        E = types.SimpleNamespace(sites=terrain_sites.Sites(os.path.join(hd, "sites.json") if sites is KEEP else sites))   # what
        generated = False                                     # Edit.cleared reads: Edit(...) builds its sites the same way

        def removed(tl, name, box, x, z):
            return tgv.Edit.cleared(E, x, z)
    else:
        import terrain_gen as tg
        import terrain_gen_check as tgc
        generated = True
        plants = dict(tg.SMALL_LAYERS)

        def H_of(lod):
            if lod not in grounds:
                grounds[lod] = LiveGround(bd, lod)
            return grounds[lod].ready(KEEP, sites, heightmap).H

        try:
            H_of(10)                                          # (sets the build's world layout before the tiles are named)
        except RuntimeError as e:
            return [], [{"tile": None, "why": str(e)}]

        def removed(tl, name, box, x, z):
            q = tile_size(tl) / 65536.0
            if tl == 7:
                if name not in plants:
                    return None
                H = H_of(9)
                gone = ~tg.plant_room(H, x, z, H(x, z))
                for dx in (0.0, q):
                    for dz in (0.0, q):
                        i = np.flatnonzero(gone)
                        if len(i):
                            xx, zz = x[i] + dx, z[i] + dz
                            gone[i] = ~tg.plant_room(H, xx, zz, H(xx, zz))
                return gone
            if name != tg.TREE_LAYER:
                return None
            H = H_of(10)
            gone = ~tg.tree_room(H, x, z, box)
            i = np.flatnonzero(gone)
            if len(i):
                gone[i] = ~tgc.room_in_cell(H, x[i], z[i], box, q)
            return gone
    out = []
    for L, tl, tx, tz in sorted(set(veg_tiles(boxes)) | {tuple(int(v) for v in t) for t in tiles}):
        blocks, src = read_file(L, tx >> (L - tl), tz >> (L - tl))
        layers = (blocks or {}).get((tx, tz, tl))
        if not layers:
            continue
        if generated and src == "vanilla":
            skipped.append({"tile": [L, tx, tz, tl], "why": "vanilla's file: the build did not make it (kept)"})
            continue
        s = tile_size(tl)
        ox, oz = worldlayout.patch_origin(tx, tz, s)
        box = (ox, oz, ox + s, oz + s)
        for name, count, crc, _mn, _mx, raw in layers:
            if not count:
                continue
            rec = np.frombuffer(raw, RECORD)
            x, z = tgv.record_xz(rec["x"], rec["z"], s, ox, oz)
            gone = removed(tl, name, box, x, z)
            if gone is None:
                skipped.append({"tile": [L, tx, tz, tl], "layer": "%08x" % name, "why": "a layer the build does not make (no rule: kept)"})
                continue
            out.append(((L, tx, tz, tl, name), count, crc, [int(i) for i in np.flatnonzero(gone)]))
    return out, skipped


def main(argv):
    if len(argv) < 3:
        sys.exit(__doc__)
    spec = argv[argv.index("--spec") + 1] if "--spec" in argv else None
    sites = argv[argv.index("--sites") + 1] if "--sites" in argv else KEEP
    g = LiveGround(argv[0]).ready(spec, sites)
    _raw, mat, atlas, ms = g.material(int(argv[1]), int(argv[2]))
    print(json.dumps({"w": mat.shape[1], "h": mat.shape[0], "atlas": list(atlas), "crc": "%08x" % (zlib.crc32(mat.tobytes()) & 0xFFFFFFFF),
                      "ms": ms, "materials": sorted({int(v) for v in np.unique((mat >> 4) & 0x3FF)})}))


if __name__ == "__main__":
    main(sys.argv[1:])
