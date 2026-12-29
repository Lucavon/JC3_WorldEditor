"""The live global maps: what the game draws from maps of the ground and not from the ground itself, as the next build writes them.

LiveWater: the ocean's waves, four files (terrain_gen_maps.WATER_FILES: the shader's texture, the two CPU maps boats and swimmers read, the cull
mask), made again only round an edit.

The sea takes its waves from these maps, not from the ground: without this a sandbar drawn in the editor stands in the open sea's waves until the
next build. lt_bake.py's `water` op keeps one LiveWater per build and hands the folder it writes to the game (`world water DIR`, world_reload.cpp).

LiveHorizon: the shadow the terrain casts (textures/landscape/horizon_0..31, one per time of day). The game holds two of the 32 at a time: only
those are made (`horizon` op, `world horizon DIR`; about 0.1 s each). The others come with the build: a slice the clock reaches before is the old one.

No rule of its own: terrain_gen_maps.water_rect / terrain_gen_maps_world.water_rect are the build's own functions for a part of the maps. (A world
bigger than vanilla's keeps the installed texture's mips below 5: one of their texels is 2 km and more.)
"""
import hashlib
import json
import os
import shutil

import numpy as np

import terrain_gen_maps as tgm
import terrain_gen_maps_world as tgw
import worldlayout


class NoMaps(Exception):
    """The build has no such maps an edit could change."""


class Folder:
    """The folder with the maps last handed to the game."""
    dir = None

    def put(self, out, name, write):
        """A new folder filled by write(folder); the one before it is gone then (the game reads a folder at once)."""
        self.drop()
        self.dir = os.path.join(out, "%s_%d_%s" % (name, os.getpid(), self.id()[:12]))
        write(self.dir)
        return self.dir

    def drop(self):
        if self.dir:
            shutil.rmtree(self.dir, ignore_errors=True)
            self.dir = None


class LiveIsland:
    """What terrain_gen_maps.water_cell asks of an IslandGrid, read from the heightfield where it is asked for."""

    def __init__(self, H):
        self.H, self.vanilla = H, getattr(H, "base", "seabed") == "vanilla"
        self.x0, self.z0, self.w, self.d = worldlayout.clip_to_maps(H.x0, H.z0, H.w, H.d)

    def nodes(self, i0, j0, nx, nz):
        x, z = np.meshgrid(self.x0 + (i0 + np.arange(nx)) * tgm.GRID, self.z0 + (j0 + np.arange(nz)) * tgm.GRID)
        return self.H(x, z).astype(np.float32)


class LiveWater(Folder):
    """The wave maps of one build folder's live state, from the files the game loaded (`roots`' first copy, else vanilla's)."""

    def __init__(self, roots, work):
        self.world = tgw.is_world()

        def path(rel):
            p = next((q for q in (os.path.join(r, *rel.split("/")) for r in roots) if os.path.isfile(q)), None)
            if p is None and self.world:
                raise NoMaps("the installed build has no %s" % rel)
            return p or tgm.vanilla_water(rel)
        self.files = tgm.read_water(path)
        self.installed = self.id()
        p = os.path.join(work, "maps", "areas.json")
        self.areas = json.load(open(p, encoding="utf-8")) if os.path.exists(p) else ()
        w = int.from_bytes(self.files[0][12:14], "little")
        if self.world:
            self.plan, self.table = tgw.Plan(), tgw.water_depth_table()
            if w != self.plan.water_n:
                raise NoMaps("the installed wave texture is %d wide, this world's is %d" % (w, self.plan.water_n))
            with open(os.path.join(work, "maps", "state", "world_maps.json"), encoding="utf-8") as f:
                side = json.load(f)
            self.window = float(side.get("ocean_mask_x", self.plan.ox)), float(side.get("ocean_mask_z", self.plan.oz))
        else:
            self.base = tgm.read_water(tgm.vanilla_water)
            self.img = tgm.bc1_decode(bytes(self.base[0]))
        self.w = w

    def rects(self, boxes):
        """The WATER_ALIGN texel rects of the maps that world boxes [x0, z0, x1, z1] reach."""
        m, size = tgm.SHELTER_END + 64.0, tgm.WATER_ALIGN * worldlayout.MAPS_SIZE / self.w
        n, out = self.w // tgm.WATER_ALIGN, set()
        for x0, z0, x1, z1 in boxes:
            i0, i1 = (int((v - worldlayout.MAPS_OX) // size) for v in (x0 - m, x1 + m))
            j0, j1 = (int((v - worldlayout.MAPS_OZ) // size) for v in (z0 - m, z1 + m))
            out |= {(i, j) for i in range(max(0, i0), min(n - 1, i1) + 1) for j in range(max(0, j0), min(n - 1, j1) + 1)}
        return [(i * tgm.WATER_ALIGN, j * tgm.WATER_ALIGN, tgm.WATER_ALIGN, tgm.WATER_ALIGN) for i, j in sorted(out)]

    def update(self, H, boxes):
        """Make the maps again where the ground H (the live heightfield, without 3D sculpt: the build's maps know none) changed inside the boxes."""
        rects = self.rects(boxes)
        if self.world:
            g = tgw.LiveGrid(H, self.plan)
            for r in rects:
                tgw.water_rect(g, self.plan, self.files, r, self.table, self.areas, self.window)
        else:
            isl = LiveIsland(H)
            for r in rects:
                tgm.water_rect(isl, self.img, self.base, self.files, r, self.areas)
        return len(rects)

    def id(self):
        h = hashlib.sha1()
        for v in self.files:
            h.update(bytes(v) if isinstance(v, bytearray) else v.tobytes())
        return h.hexdigest()

    def write(self, out):
        """The folder with the four files."""
        return self.put(out, "water", lambda d: tgm.write_water(self.files, d))


class LiveHorizon(Folder):
    """The terrain's sun shadow maps of one build folder's live state, from the build's last bake (its work/maps/state)."""

    def __init__(self, work):
        if tgw.is_world():
            raise NoMaps("the shadow maps of a world bigger than the game's own are made as a whole")
        self.state = os.path.join(work, "maps", "state")
        try:
            with open(os.path.join(self.state, "meta.json"), encoding="utf-8") as f:
                self.bias = json.load(f)["bias"]
        except (OSError, ValueError, KeyError):
            raise NoMaps("the build made no terrain shadow maps (switched off in the layer, or no build yet)")
        self.maps = {}                                        # slice -> its file's bytes

    def update(self, H, slices):
        """Make the slices of the ground H (the live heightfield, without 3D sculpt: the build's maps know none)."""
        isl, self.maps = tgm.IslandGrid(0, 0, 0, bias=self.bias, H=H), {}
        box = tgm.plan_dirty(isl, self.state, tgm.GRID)       # (None: all of a slice)
        for k in slices:
            if box == "same":
                p = os.path.join(self.state, "horizon", "horizon_%d.ddsc" % k)
                with open(p, "rb") as f:
                    self.maps[k] = f.read()
            else:
                self.maps[k] = tgm.horizon_bytes(isl, k, tgm.GRID, (box, os.path.join(self.state, "horizon")) if box else None)[0]

    def id(self):
        h = hashlib.sha1()
        for k in sorted(self.maps):
            h.update(b"%d:" % k + self.maps[k])
        return h.hexdigest()

    def write(self, out):
        """The folder with the slices (horizon_N.ddsc, flat)."""
        def files(d):
            os.makedirs(d, exist_ok=True)
            for k, v in self.maps.items():
                with open(os.path.join(d, "horizon_%d.ddsc" % k), "wb") as f:
                    f.write(v)
        return self.put(out, "horizon", files)
