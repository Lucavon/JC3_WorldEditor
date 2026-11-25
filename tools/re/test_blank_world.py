"""Tests for tools/re/blank_world.py (W0c). Real vanilla from build/assets.db; the merge test also needs ..\\special-mods\\hm_island.

Run (from workspace/): python -m unittest tools.re.test_blank_world -v      (~40 s)
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import blank_world as bw  # noqa: E402
import propfile  # noqa: E402
import rtpc  # noqa: E402

WS = bw.WS
ISLAND = os.path.join(bw.MODS, "hm_island")


def _rows(d):
    return propfile.Reader(d).node()["children"]


@unittest.skipUnless(os.path.exists(bw.DB), "build/assets.db missing")
class TestBlankWorld(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="w0c_test_", dir=os.path.join(WS, "build", "w0c"))
        cls.out = os.path.join(cls.tmp, "blank_world")
        cls.files, cls.report = bw.build(cls.out)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def read(self, p):
        return open(os.path.join(self.out, *p.split("/")), "rb").read()

    def test_check_passes(self):
        self.assertEqual(bw.check(self.out), [])

    def test_every_vanilla_row_decided(self):
        rows = bw.decisions(show=False)
        self.assertEqual(len(rows), 3046)
        acts = {r[3] for r in rows}
        self.assertLessEqual(acts, {"keep", "drop", "strip"})
        self.assertTrue(all(r[3] == "drop" for r in rows if r[2] == 0))         # every streamed row goes

    def test_index_edits_touch_only_enabled_and_enable_event(self):
        for p in bw.INDEXES:
            van, new = _rows(bw.vread(p)), _rows(self.read(p))
            self.assertEqual(list(van), list(new), p)
            for k, row in van.items():
                a, b = row["values"], new[k]["values"]
                self.assertEqual(set(a), set(b))
                for h in a:
                    if h not in (bw.K_ENABLED, bw.K_ENABLE_EV):
                        self.assertEqual(a[h], b[h], (p, k, h))
                act = bw.decide_row(a[bw.K_FILE][1], a[bw.K_TYPE][1])[0]
                if act == "drop":
                    self.assertEqual(b[bw.K_ENABLED][1], 0)
                    self.assertEqual(b.get(bw.K_ENABLE_EV, (14, []))[1], [])
                else:
                    self.assertEqual(b, a)                                       # kept rows are byte-for-byte vanilla

    def test_kept_globals(self):
        on = {r["values"][bw.K_FILE][1] for r in _rows(self.read("locations/world.bin")).values()
              if r["values"][bw.K_ENABLED][1] == 1}
        for f in ("global/global", "global/heat", "global/landmarks_gen", "global/rails", "global/region_1_global",
                  "locations/character/rico/character_rico_upgrades", "locations/frontend/frontend"):
            self.assertIn(f, on)
        for f in ("global/frontend_global", "global/lakes", "global/airplane_paths", "global/water_roads",
                  "global/region_1_occluders", "locations/world_locations/world_roads/region_03_roads"):
            self.assertNotIn(f, on)

    def test_revolution_empty(self):
        from modmerge.ad_adf import decode_adf
        for p in bw.REVOLUTIONS:
            v = decode_adf(self.read(p))[2][0]
            self.assertEqual({k: len(x) for k, x in v.items()}, {k: 0 for k in v}, p)

    def test_graphs_keep_nodes_drop_edges(self):
        from modmerge.ad_adf import decode_adf
        from modmerge.ad_graph import Graph
        for p in bw.GRAPHS:
            g, gv = Graph(decode_adf(self.read(p))[2]), Graph(decode_adf(bw.vread(p))[2])
            self.assertEqual((len(g.E), len(g.smp), len(g.N)), (0, 0, len(gv.N)), p)
        self.assertEqual(len(decode_adf(self.read(bw.ROUTES))[2][0]["Routes"]), 0)

    def test_blo_strips(self):
        for p, (_, classes, names) in bw.BLO_STRIPS.items():
            new = rtpc.parse(self.read(p))
            van = rtpc.parse(bw.vread(p))
            keep = [c for c in van.children if not bw.stripped(c, classes, names)]
            self.assertEqual(rtpc.build(new), rtpc.build(rtpc.Node(van.name, van.props, keep)), p)
        self.assertEqual(len(rtpc.parse(self.read("global/region_1_global.blo")).children), 13)    # the music tracks
        g = rtpc.parse(self.read("global/global.blo")).children
        self.assertEqual(len(rtpc.parse(bw.vread("global/global.blo")).children) - len(g), 6)          # the water rules
        self.assertEqual(sum(1 for c in g if (c.get(bw.CLS) or b"") == b"CAmbientTrafficRule"), 28)

    def test_lights_and_occluders_empty(self):
        from modmerge.ad_adf import decode_adf
        self.assertEqual(len(decode_adf(self.read(bw.LIGHTS))[2][0]["Lights"]), 0)
        self.assertEqual(len(decode_adf(bw.vread(bw.LIGHTS))[2][0]["Lights"]), 58619)
        self.assertEqual(len(decode_adf(self.read(bw.OCCLUDERS))[2][0]["TerrainOccluderBoxes"]), 0)

    def test_navmesh_tiles_empty(self):
        tiles = [p for p in self.files if p.startswith("ai/tiles/")]
        self.assertEqual(len(tiles), 1366)
        self.assertTrue(all(self.files[p] == b"" for p in tiles))

    def test_dlc_art(self):
        """The art images are same-size and blank, the atlas keeps its icons, the panel image stays vanilla (not written at all)."""
        import io
        import numpy as np
        from PIL import Image
        images, subs = bw.movie_images(bw.vread(bw.MAP_MOVIE))
        self.assertEqual(images, {0: "ui/comm_map_ia.dds", 1: "ui/comm_map_i102.dds", 2: "ui/comm_map_i10b.dds",
                                  3: "ui/comm_map_i112.dds"})
        self.assertEqual({k: subs[k] for k in (278, 274, 267)}, {278: (0, 0, 627, 569, 961), 274: (3, 0, 0, 1740, 1106),
                                                                 267: (2, 0, 0, 1563, 1671)})
        self.assertEqual(sorted(p for p in self.files if p.startswith("ui/")),
                         ["ui/comm_map_i10b.dds", "ui/comm_map_i112.dds", "ui/comm_map_ia.dds"])
        for p in ("ui/comm_map_i10b.dds", "ui/comm_map_i112.dds"):
            van, new = bw.vread(p), self.read(p)
            self.assertEqual((len(new), new[:128]), (len(van), van[:128]))
            self.assertEqual(new[128:], bytes(len(van) - 128))
        for p in images.values():
            self.assertEqual(bw.vanilla().dlc_archives(p), [], p)                # no DLC archive outranks the dropzone copy
        rgba = lambda d: np.asarray(Image.open(io.BytesIO(d)).convert("RGBA"))   # noqa: E731
        van, new = rgba(bw.vread("ui/comm_map_ia.dds")), rgba(self.read("ui/comm_map_ia.dds"))
        art = [subs[i][1:] for i in bw.DLC_ART_SUBIMAGES if subs[i][0] == 0]
        spare = [v[1:] for k, v in subs.items() if v[0] == 0 and k not in bw.DLC_ART_SUBIMAGES]
        self.assertEqual(len(art), 4)
        for x0, y0, x1, y1 in spare:
            self.assertTrue((van[y0:y1, x0:x1] == new[y0:y1, x0:x1]).all(), (x0, y0, x1, y1))
        for x0, y0, x1, y1 in art:
            self.assertGreater(int(van[y0:y1, x0:x1, 3].max()), 200)
            self.assertLessEqual(int(new[y0:y1, x0:x1, 3].max()), 12)            # faint pixels in blocks shared with an icon

    def test_dds_cleared_refuses_other_formats(self):
        d = bytearray(bw.vread("ui/comm_map_i102.dds"))
        d[84:88] = b"DXT1"
        with self.assertRaises(bw.BlankError):
            bw.dds_cleared(bytes(d))

    def test_keep_option(self):
        out = os.path.join(self.tmp, "keep")
        files, _ = bw.build(out, keep=["navmesh", "graphs", "roms", "dlcart"])
        self.assertFalse(any(p.startswith(("ai/tiles/", "ui/")) or p.endswith(".roadgraphc") for p in files))
        from modmerge.ad_adf import decode_adf
        v = decode_adf(files["global/revolution.revolutionc"])[2][0]
        self.assertEqual(len(v["ROMs"]), 112)
        self.assertEqual(len(v["Regions"]), 0)
        with self.assertRaises(bw.BlankError):
            bw.build(out, keep=["nonsense"])

    def test_mod_json(self):
        meta = json.load(open(os.path.join(self.out, "mod.json"), encoding="utf-8"))
        self.assertEqual((meta["name"], meta["checks"]), ("blank_world", "passed"))

    @unittest.skipUnless(os.path.isdir(ISLAND), "special-mods/hm_island missing")
    def test_merge_with_island(self):
        """blank_world + hm_island through the real merger (stand-in root): only the island's records and graph edges remain."""
        root = os.path.join(self.tmp, "root")
        mods = os.path.join(root, "special-mods")
        os.makedirs(os.path.join(mods, "profiles"))
        os.makedirs(os.path.join(root, "dropzone"))
        shutil.copytree(self.out, os.path.join(mods, "blank_world"))
        shutil.copytree(ISLAND, os.path.join(mods, "hm_island"))
        with open(os.path.join(mods, "profiles", "blank.json"), "w") as f:
            json.dump({"mods": ["blank_world", "hm_island"], "picks": bw.PICKS}, f)
        p = subprocess.run([sys.executable, os.path.join(WS, "tools", "modmerge.py"), "--root", root, "--dropzone",
                            os.path.join(root, "dropzone"), "--mods", mods, "--jobs", "4", "merge", "blank"],
                           capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        st = os.path.join(mods, "_state", "staging", "blank")
        rd = lambda q: open(os.path.join(st, *q.split("/")), "rb").read()     # noqa: E731
        from modmerge.ad_adf import decode_adf
        from modmerge.ad_graph import Graph
        rev = decode_adf(rd("global/revolution.revolutionc"))[2][0]
        self.assertEqual([str(r["Name"]) for r in rev["Regions"]], ["Region_Isle"])
        self.assertEqual(len(rev["Settlements"]) + len(rev["Chaos"]) + len(rev["ROMs"]), 0)
        self.assertEqual({(c.get(bw.CLS) or b"").decode() for c in rtpc.parse(rd("global/landmarks_gen.blo")).children},
                         {"CLandmark"})
        self.assertEqual(len(rtpc.parse(rd("global/landmarks_gen.blo")).children), 4)
        g = Graph(decode_adf(rd("global/roadgraph.roadgraphc"))[2])
        self.assertEqual(len(g.E), 4)
        # vanilla's two routes are gone with its rail edges; the island's own route survives, remapped onto its 4 rail edges (the routes
        # adapter, version 2: before, the profile's pick gave blank_world's empty list and the island had no trains; RD-4 follow-up)
        self.assertEqual(len(decode_adf(rd("global/routes.routec"))[2][0]["Routes"]), 1)
        self.assertEqual(rd("ai/tiles/30_30.navmeshc"), b"")
        self.assertTrue(len(rd("ai/tiles/10_40.navmeshc")) > 0)                 # the island's own tile wins


if __name__ == "__main__":
    unittest.main()
