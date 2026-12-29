"""RL-8: the heightmap step redoes only the changed curves (docs/research/RL_roads_live.md §4 "Settle", steps/heightmap.py "Roads / rails
only"). Every case edits roads / rails of a project copy, builds it again (the curves-only path: r6_track.py bake --from, terrain_locked.py
--from, road_rules.py --from) and compares with a fresh whole build of the same project: heightmap.npy, sites.json, locked.png and
road_rules.json byte for byte, the rule lines of road_rules.log and the step's @issue lines equal.

    python -m unittest tools.editor.test_rl8

Island cases need projects/hm_island.jc3proj (copied, never written); scratch in build/rl8/test_*. Each build runs the builder's
buildings, bridges and heightmap steps (heightmap_steps: the real Build and plan(); the island about 15 s, the 2 x 2 cells about 6 s).
"""
import copy
import json
import os
import re
import shutil
import subprocess
import sys
import unittest

os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
import numpy as np  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.normpath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(WS, "tools", "re"))
SCRATCH = os.path.join(WS, "build", "rl8")
ISLAND = os.path.join(WS, "projects", "hm_island.jc3proj")
FAST = "the ground under the changed corridors only"         # steps/heightmap.py prints it on the curves-only path
OUTPUTS = ("heightmap.npy", "heightmap.npy.json", "sites.json", "locked.png", "locked.json", "road_rules.json")


def build(pdir, out):
    """The builder's buildings, bridges and heightmap steps of the project into `out` (a process of its own: heightmap_steps)."""
    env = dict(os.environ, OPENBLAS_NUM_THREADS="1", PYTHONIOENCODING="utf-8")
    r = subprocess.run([sys.executable, os.path.abspath(__file__), "steps", pdir, out], capture_output=True, text=True, encoding="utf-8",
                       errors="replace", cwd=WS, env=env)
    return r.returncode, r.stdout + r.stderr


def heightmap_steps(pdir, out):
    """build.py build without the steps after the heightmap (a fresh folder has none of them, and `--only` refuses that): the real Build and
    the steps' own plan(); exit 1 on a step error."""
    import jc3proj as jp
    from steps import buildings, bridges, heightmap
    from steps.context import Build, StepError
    b = Build(jp.Project(pdir), os.path.abspath(out), None, None, False, 0)
    try:
        for m in (buildings, bridges, heightmap):
            m.plan(b)
        b.join()
    except StepError as e:
        print("BUILD FAILED: %s" % e, flush=True)
        return 1
    finally:
        b.pool.shutdown(wait=True)
    return 0


def outputs(out, text):
    """{file: bytes} of the step's outputs, the rule lines of its log and its @issue lines."""
    hd = os.path.join(out, "work", "heightmap")
    got = {f: open(os.path.join(hd, f), "rb").read() for f in OUTPUTS if os.path.exists(os.path.join(hd, f))}
    log = os.path.join(hd, "road_rules.log")
    rules = [l for l in open(log, encoding="utf-8").read().splitlines() if re.match(r"^\s*(warning|ERROR): |^ROAD RULES |^road rules: \d+ roads", l)] \
        if os.path.exists(log) else []
    issues = sorted(l for l in text.splitlines() if l.startswith("@issue ") and '"step": "heightmap"' in l)
    return got, rules, issues


def entities_file(pdir):
    lay = os.path.join(pdir, "layers", sorted(os.listdir(os.path.join(pdir, "layers")))[0])
    return os.path.join(lay, json.load(open(os.path.join(lay, "layer.json"))).get("entities", "entities.json"))


def read_entities(pdir):
    d = json.load(open(entities_file(pdir), encoding="utf-8"))
    return d["entities"] if isinstance(d, dict) else d


def write_entities(pdir, ents):
    with open(entities_file(pdir), "w", encoding="utf-8") as fh:
        json.dump({"entities": ents}, fh, indent=1)


def line(ents, name):
    return next(e for e in ents if e["name"] == name)


class Settle:
    """A project copy built once in full into `fast`; each edit is built again there (the curves-only path) and in full into a fresh folder."""

    def __init__(self, tc, root, pdir):
        self.tc, self.root, self.pdir = tc, root, pdir
        self.fast = os.path.join(root, "fast")
        self.n = 0
        with open(os.path.join(root, "summary.txt"), "w", encoding="utf-8") as fh:
            fh.write("edit | step | blocks baked again | roads checked again | locked.png flags\n")
        rc, text = build(pdir, self.fast)
        tc.assertEqual(rc, 0, text[-3000:])
        tc.assertNotIn(FAST, text)

    def check(self, ents, why, fast=True, fail=None):
        """Write `ents`, build again, compare with a whole build (both pass or both fail; `fail` True / False: that one). Returns the
        curves-only build's text."""
        write_entities(self.pdir, ents)
        self.n += 1
        rc, text = build(self.pdir, self.fast)
        ref = os.path.join(self.root, "ref%d" % self.n)
        shutil.rmtree(ref, ignore_errors=True)
        rc2, text2 = build(self.pdir, ref)
        if fail is not None:
            self.tc.assertEqual(rc2 != 0, fail, "%s (whole build): %s" % (why, text2[-3000:]))
        self.tc.assertEqual(rc != 0, rc2 != 0, "%s: %s" % (why, text[-3000:]))
        if fast:
            self.tc.assertIn(FAST, text, "%s: not the curves-only path\n%s" % (why, text[-3000:]))
        a, b = outputs(self.fast, text), outputs(ref, text2)
        for f in sorted(set(a[0]) | set(b[0])):
            self.tc.assertTrue(a[0].get(f) == b[0].get(f), "%s: %s differs from a whole build" % (why, f))
        self.tc.assertEqual(a[1], b[1], why + ": rule lines")
        self.tc.assertEqual(a[2], b[2], why + ": @issue lines")
        if rc == 0:                                 # (a road that was deleted leaves no curve behind: the live worker takes the ones it finds for built)
            self.tc.assertEqual(curve_files(self.fast), curve_files(ref), why + ": curve files")
        shutil.rmtree(ref, ignore_errors=True)
        hd = os.path.join(self.fast, "work", "heightmap")
        got = [why, "fail" if rc else "ok"]
        for f, rx in (("r6_bake.log", r"re-bake from .*?: (\d+ of \d+ blocks)"), ("road_rules.log", r"checked again (\d+ of \d+ roads)"),
                      ("locked.log", r"(pad \d+ / road \d+)")):
            m = re.search(rx, open(os.path.join(hd, f), encoding="utf-8").read()) if os.path.exists(os.path.join(hd, f)) else None
            got.append(m.group(1) if m else "-")
        with open(os.path.join(self.root, "summary.txt"), "a", encoding="utf-8") as fh:
            fh.write(" | ".join(got) + "\n")
        return text


def curve_files(out):
    return sorted(f for f in os.listdir(os.path.join(out, "work", "heightmap")) if f.endswith(".curve.json") or f == "curves.txt")


def copy_island(root):
    shutil.rmtree(root, ignore_errors=True)
    pdir = os.path.join(root, "hm_island.jc3proj")
    shutil.copytree(ISLAND, pdir)
    pj = os.path.join(pdir, "project.json")
    meta = json.load(open(pj, encoding="utf-8"))
    meta.pop("frozen", None)                       # the copy is editable (e2e.py does the same); its name keeps the legacy names
    meta["build"]["out"] = os.path.relpath(os.path.join(root, "fast"), WS).replace("\\", "/")
    json.dump(meta, open(pj, "w", encoding="utf-8"), indent=1)
    return pdir


def blocks_baked(text_or_log):
    m = re.search(r"re-bake from .*?: (\d+) of (\d+) blocks", text_or_log)
    return (int(m.group(1)), int(m.group(2))) if m else None


@unittest.skipUnless(os.path.isdir(ISLAND), "needs projects/hm_island.jc3proj")
class Island(unittest.TestCase):
    """hm_island: the islet road moved / inserted / extended, a new road joined to it (a junction group) and moved, the rail moved, all back."""

    def test_island_edits(self):
        root = os.path.join(SCRATCH, "test_island")
        pdir = copy_island(root)
        s = Settle(self, root, pdir)
        e0 = read_entities(pdir)
        ents = copy.deepcopy(e0)
        P = line(ents, "jc3mod_islet_road")["props"]["points"]
        P[10] = [P[10][0] + 20.0, P[10][1], P[10][2]]
        s.check(ents, "islet point 10 + 20 m")
        log = open(os.path.join(s.fast, "work", "heightmap", "r6_bake.log"), encoding="utf-8").read()
        n, of = blocks_baked(log)
        self.assertLess(n, of, "a move bakes only some blocks again")
        P.insert(11, [(P[10][0] + P[11][0]) / 2 + 8.0, P[10][1], (P[10][2] + P[11][2]) / 2])
        s.check(ents, "islet point inserted after 10")
        P.append([(P[-1][0] + P[0][0]) / 2, P[-1][1], (P[-1][2] + P[0][2]) / 2 - 10.0])
        s.check(ents, "islet point added on the closing stretch")
        # a road joined to the islet road: one junction group (one union step of the bake)
        q = P[20]
        spur = {"id": "ent_rl8000000001", "kind": "road", "name": "rl8_spur", "parent": line(ents, "jc3mod_islet_road")["parent"],
                "pos": [0, 0, 0], "yaw": 0,
                "props": {"points": [list(q), [q[0] + 60.0, q[1], q[2] + 40.0], [q[0] + 140.0, q[1], q[2] + 60.0]], "segments": 2,
                          "closed": False, "half_width": 4.0, "shoulder": 8.0,
                          "junctions": [{"at": "start", "to": {"road": "jc3mod_islet_road", "point": 20}}]}}
        ents.append(spur)
        s.check(ents, "a spur joined to the islet road")
        sp = spur["props"]["points"]
        sp[1] = [sp[1][0] + 15.0, sp[1][1], sp[1][2] - 10.0]
        s.check(ents, "the spur's middle point moved (a junction group member)")
        P[21] = [P[21][0], P[21][1], P[21][2] + 12.0]
        s.check(ents, "the islet road moved next to the junction")
        R = line(ents, "jc3mod_rail")["props"]["points"]
        R[30] = [R[30][0] + 15.0, R[30][1], R[30][2] + 5.0]
        s.check(ents, "rail point 30 + 15 m")
        ents.remove(spur)
        s.check(ents, "the spur removed")
        s.check(copy.deepcopy(e0), "back to the project as it was")
        # anything but curves: the whole step (the pads change)
        ents = copy.deepcopy(e0)
        b = next(e for e in ents if e["kind"] == "building")
        b["pos"] = [b["pos"][0] + 5.0, b["pos"][1], b["pos"][2]]
        text = s.check(ents, "a building moved", fast=False)
        self.assertNotIn(FAST, text)
        s.check([e for e in ents if e["kind"] not in ("road", "rail")], "the last roads and rails removed", fast=False)
        self.assertEqual(curve_files(s.fast), [])
        write_entities(pdir, e0)

    def test_failed_bend_then_back(self):
        """rl-roleplay §8.2: the islet road bent 20 m at (-11234, 4583) (the role-play's own point) fails FLAT; the road back as it was
        (Ctrl+Z) is curves-only again from the failed run's outputs and gives the whole step's bytes and its pass."""
        root = os.path.join(SCRATCH, "test_bend")
        pdir = copy_island(root)
        s = Settle(self, root, pdir)
        e0 = read_entities(pdir)
        ents = copy.deepcopy(e0)
        P = line(ents, "jc3mod_islet_road")["props"]["points"]
        b = np.array([-11234.1 + 12288.0, 1033.6, 4582.7 - 4096.0])                # world -> the layer's local frame (origin -12288, 4096)
        A = np.array(P, float)
        i = int(np.argmin([np.hypot(*(A[k, [0, 2]] - b[[0, 2]])) + np.hypot(*(A[(k + 1) % len(A), [0, 2]] - b[[0, 2]]))
                           - np.hypot(*(A[k, [0, 2]] - A[(k + 1) % len(A), [0, 2]])) for k in range(len(A))]))
        P.insert(i + 1, b.tolist())
        s.check(ents, "the islet road bent at (-11234, 4583)", fail=True)
        s.check(copy.deepcopy(e0), "the road back as it was after the failed run", fail=False)
        s.check(ents, "the bend again", fail=True)
        s.check(copy.deepcopy(e0), "back again", fail=False)
        write_entities(pdir, e0)
        shutil.rmtree(root, ignore_errors=True)


def synthetic(root):
    """test_road_window's 2 x 2-cell layer on Europe's world (a plain with a ridge, edge_fade 0, lower): roads a, b (joined to a), c."""
    import test_road_window as trw
    shutil.rmtree(root, ignore_errors=True)
    pdir, ldir = trw.make_project(root, ridge=True)
    pj = os.path.join(pdir, "project.json")
    meta = json.load(open(pj, encoding="utf-8"))
    meta["build"]["out"] = os.path.relpath(os.path.join(root, "fast"), WS).replace("\\", "/")
    json.dump(meta, open(pj, "w", encoding="utf-8"))
    a = trw.road(1, "a", trw.world_pts((5, 500), (1500, 500), (2900, 500), (3100, 500), (3500, 500), (5000, 500)))
    b = trw.road(2, "b", trw.world_pts((1500, 500), (1500, 1400), (1500, 2200), (4500, 4300), (4200, 7000)),
                 junctions=[{"at": "start", "to": {"road": "a", "point": 1}}])
    c = trw.road(3, "c", trw.world_pts((500, 6000), (1500, 6000)))
    trw.write_entities(ldir, [a, b, c])
    return pdir


class MultiCell(unittest.TestCase):
    """A layer of 2 x 2 cells: a joined road crossing the cell borders moved, a road added across a border, one removed."""

    def test_multi_cell(self):
        root = os.path.join(SCRATCH, "test_multicell")
        pdir = synthetic(root)
        s = Settle(self, root, pdir)
        ents = read_entities(pdir)
        B = line(ents, "b")["props"]["points"]
        B[3] = [B[3][0] + 40.0, B[3][1], B[3][2] - 30.0]                    # the stretch across the cell corner (4096, 4096)
        s.check(ents, "b point 3 moved across a cell corner")
        A = line(ents, "a")["props"]["points"]
        A[2] = [A[2][0], A[2][1], A[2][2] + 25.0]                           # the road a, before the ridge
        s.check(ents, "a point 2 moved aside")
        A[3] = [A[3][0], A[3][1] + 3.0, A[3][2]]                            # on the ridge, 3 m up: a FLAT error (the step fails)
        s.check(ents, "a point 3 raised on the ridge", fail=True)
        A[3] = [A[3][0], A[3][1] - 3.0, A[3][2]]                            # after a failed run: the curves-only path again
        s.check(ents, "a point 3 back down")
        import test_road_window as trw
        ents.append(trw.road(4, "d", [(1200, 1064.0, 1400), (1500, 1064.0, 1400), (1800, 1064.0, 1400)]))   # across b, 30 m up, no junction
        s.check(ents, "d crosses b without a junction", fail=True)
        ents.pop()
        s.check(ents, "d removed again")


def spans(A, B):
    """Boxes round the runs of segments of the closed line A that the closed line B lacks (r6_track's primitives, as CurveDiff uses them)."""
    import r6_track as T
    return T.span_boxes(A, T.rows_only(T.segment_rows(A), T.segment_rows(B)))


def baked(hm, plan):
    """The map a whole bake of `plan` writes (cmd_bake: the pads, every block a corridor reaches baked), float32."""
    out = np.asarray(hm.a, np.float32).copy()
    for k in plan.work:
        (b0, b1, c0, c1), a, _ = plan.bake_block(k)
        out[b0:b1, c0:c1] = a.astype(np.float32)
    return out


ISLAND_HM = os.path.join(WS, "build", "verify_rs1", "work", "heightmap")       # the frozen island's reference build (read only)


class Units(unittest.TestCase):
    """The pieces on their own: rows_only / segment_rows / span_boxes, cmd_rebake = cmd_bake on a small map."""

    def test_segments(self):
        import r6_track as T
        A = np.array([[0, 0], [1, 0], [2, 0], [3, 0], [4, 0]], float)
        B = A.copy()
        B[2] = [2, 1]
        self.assertEqual(spans(A, B), [[1.0, 0.0, 3.0, 0.0]])
        self.assertEqual(spans(A, A), [])
        C = np.vstack([A[:3], [[2.5, 0]], A[3:]])                          # a point inserted: the segment 2-3 is gone from A
        self.assertEqual(spans(A, C), [[2.0, 0.0, 3.0, 0.0]])
        self.assertEqual(spans(A[::-1].copy(), A), [])                      # the same segments the other way round
        self.assertEqual(T.rows_only(A, A[::-1]).tolist(), [False] * 5)
        self.assertTrue(T.rows_only(A, np.zeros((0, 2))).all())
        self.assertTrue(T.rows_only(np.array([[0.0, 0.0]]), np.array([[-0.0, 0.0]]))[0], "bytes, not values: never too few")

    def test_rebake_equals_bake(self):
        import r6_track as T
        root = os.path.join(SCRATCH, "test_units")
        shutil.rmtree(root, ignore_errors=True)
        os.makedirs(root)
        n = 1025
        g = np.arange(n) * 4.0
        y = (20.0 + 30.0 * np.sin(g / 300.0)[:, None] * np.cos(g / 400.0)[None, :]).astype(np.float32)
        pads = os.path.join(root, "pads.npy")
        np.save(pads, y)
        org = T.cell_origin({"--cell": "1,4"})

        def curve(name, pts, **kw):
            p = os.path.join(root, name + ".curve.json")
            cv = dict({"kind": "road", "name": name, "points": [[x, 1044.0, z] for x, z in pts], "segments": 2, "closed": False,
                       "half_width": 4.0, "shoulder": 8.0}, **kw)
            json.dump(cv, open(p, "w"))
            return p
        x0, z0 = org
        old = [curve("r1", [(x0 + 300, z0 + 300), (x0 + 1500, z0 + 900), (x0 + 3000, z0 + 1200)]),
               curve("r2", [(x0 + 1500, z0 + 900), (x0 + 1600, z0 + 2500)], junctions=[{"at": "start", "to": {"road": "r1", "point": 1}}]),
               curve("r3", [(x0 + 200, z0 + 3500), (x0 + 3800, z0 + 3600)])]
        base = os.path.join(root, "base.npy")
        T.main(["bake", pads, base] + old + ["--cell", "1,4", "--block", "128"])
        wl = os.path.join(root, "was.txt")
        open(wl, "w").write("".join(p + "\n" for p in old))
        new_dir = os.path.join(root, "new")
        os.makedirs(new_dir)
        new = []
        for p in old:
            cv = json.load(open(p))
            if cv["name"] == "r2":
                cv["points"][1] = [cv["points"][1][0] + 60.0, cv["points"][1][1] + 2.0, cv["points"][1][2]]
            q = os.path.join(new_dir, os.path.basename(p))
            json.dump(cv, open(q, "w"))
            new.append(q)
        full = os.path.join(root, "full.npy")
        T.main(["bake", pads, full] + new + ["--cell", "1,4"])
        inc = os.path.join(root, "inc.npy")
        shutil.copyfile(base, inc)
        ch = os.path.join(root, "changes.json")
        T.main(["bake", pads, inc] + new + ["--cell", "1,4", "--from", inc, "--was", "@" + wl, "--changes", ch])
        self.assertEqual(open(full, "rb").read(), open(inc, "rb").read())
        rec = json.load(open(ch))
        self.assertEqual(rec["curves"], ["r2"])
        self.assertFalse(rec["order"])
        self.assertTrue(rec["nodes"])
        a, b = np.load(base), np.load(full)
        ch_nodes = np.argwhere(a != b)
        for r, c in ch_nodes[:: max(1, len(ch_nodes) // 50)]:              # every changed node lies in a box of the record
            x, z = T.HM(full, org).xz(r, c)
            self.assertTrue(any(bx[0] - 1e-6 <= x <= bx[2] + 1e-6 and bx[1] - 1e-6 <= z <= bx[3] + 1e-6 for bx in rec["nodes"]))


@unittest.skipUnless(os.path.isdir(ISLAND), "needs projects/hm_island.jc3proj")
class CancelledBuild(unittest.TestCase):
    """Decision #4 (§11): a settle's build that starts (manifest.json gone), replaces pads.npy / heightmap.npy and is then cancelled leaves the
    bound live worker answering for the install the game holds: a road edit after it gives the payloads and pieces of the same edit before it,
    byte for byte (the worker's maps are shared, sharedfile; the heightmap step frees the names, make_room)."""

    def test_worker_keeps_the_install(self):
        import lt_live
        import test_rl23 as t
        root = os.path.join(SCRATCH, "test_cancel")
        pdir = copy_island(root)
        out = os.path.join(root, "fast")
        env = dict(os.environ, OPENBLAS_NUM_THREADS="1", PYTHONIOENCODING="utf-8")
        r = subprocess.run([sys.executable, os.path.join(HERE, "build.py"), "build", pdir, "--out", out, "--no-lint"], capture_output=True,
                           text=True, encoding="utf-8", errors="replace", cwd=WS, env=env)
        self.assertEqual(r.returncode, 0, (r.stdout + r.stderr)[-3000:])
        layer, ents = t.lines_of(out)
        road = next(e for e in ents if e["kind"] == "road")
        moved = copy.deepcopy(ents)
        P = next(e for e in moved if e["id"] == road["id"])["props"]["points"]
        P[10] = [P[10][0] + 20.0, P[10][1], P[10][2]]
        workers = [lt_live.Worker([os.path.join(out, "out")], True, 64) for _ in range(3)]
        for i, w in enumerate(workers):                       # all bound to the installed build first
            rep = t.op(w, out, layer, ents, [], 1, os.path.join(root, "bind%d" % i))
            self.assertIsNone(rep["settle"])

        def edit(w, tag):
            rep = t.op(w, out, layer, moved, [road["id"]], 2, os.path.join(root, tag))
            self.assertIsNone(rep["settle"], tag)
            files = [open(p["path"], "rb").read() for p in rep["payloads"]] + ([open(rep["pieces"], "rb").read()] if rep["pieces"] else [])
            return [(p["x"], p["z"]) for p in rep["payloads"]], files

        def sha(p):
            import hashlib
            return hashlib.sha1(open(p, "rb").read()).hexdigest()
        want = edit(workers[0], "before")
        self.assertTrue(want[0] and want[1], "the edit makes ground payloads and pieces")
        hd = os.path.join(out, "work", "heightmap")
        e0 = read_entities(pdir)
        for i, (why, drop_state) in enumerate((("whole heightmap step", True), ("curves-only heightmap step", False)), start=1):
            e2 = copy.deepcopy(e0)                            # what the cancelled settle builds: another edit of the road
            Q = line(e2, "jc3mod_islet_road")["props"]["points"]
            Q[20] = [Q[20][0] + 6.0 * i, Q[20][1], Q[20][2] - 4.0 * i]
            write_entities(pdir, e2)
            w = workers[i]
            w.roads_release()                                 # the editor's `before` hook of the build job
            before = {f: sha(os.path.join(hd, f)) for f in ("pads.npy", "heightmap.npy")}
            if os.path.exists(os.path.join(out, "manifest.json")):
                os.remove(os.path.join(out, "manifest.json"))  # build.py's first act
            if drop_state and os.path.exists(os.path.join(hd, "settle.json")):
                os.remove(os.path.join(hd, "settle.json"))
            rc, text = build(pdir, out)                       # the settle's build up to its heightmap step, then "cancelled" (nothing assembled;
            self.assertIn("heightmap: building", text, why)   #  a road rule may stop it too: a failed build leaves the folder as a cancelled one)
            self.assertNotIn("WinError", text, why + ": the build replaced the files the worker maps")
            self.assertEqual(FAST in text, not drop_state, why)
            self.assertNotEqual(before["heightmap.npy"], sha(os.path.join(hd, "heightmap.npy")), why + ": the build replaced the bake")
            if drop_state:
                self.assertTrue(os.path.exists(os.path.join(hd, "pads.npy")))
            self.assertFalse(os.path.exists(os.path.join(out, "manifest.json")))
            w.roads_rebind()                                  # the chain is over (cancelled)
            got = edit(w, "after%d" % i)
            self.assertEqual(got[0], want[0], why + ": the same patches")
            self.assertTrue(got[1] == want[1], why + ": the payloads and pieces of the edit before the build, byte for byte")
        for w in workers:
            w.forget()
        import gc
        gc.collect()
        write_entities(pdir, read_entities(pdir))
        shutil.rmtree(root, ignore_errors=True)


    def test_prebind_before_the_settle(self):
        """User report 2026-12-07: terrain edited (no road op since the last settle, so no road binding), the settle's build began and an edit
        cancelled it: every road edit then answered "no manifest.json" until a settle got through. The settle's `roads_release` now carries
        "bind": the worker binds the layer before the build removes the manifest, and the edit after the cancelled build is the same as before
        it, byte for byte. Control: the same release without "bind" still cannot answer (the binding rules are unchanged)."""
        import lt_live
        import test_rl23 as t
        root = os.path.join(SCRATCH, "test_prebind")
        pdir = copy_island(root)
        out = os.path.join(root, "fast")
        env = dict(os.environ, OPENBLAS_NUM_THREADS="1", PYTHONIOENCODING="utf-8")
        r = subprocess.run([sys.executable, os.path.join(HERE, "build.py"), "build", pdir, "--out", out, "--no-lint"], capture_output=True,
                           text=True, encoding="utf-8", errors="replace", cwd=WS, env=env)
        self.assertEqual(r.returncode, 0, (r.stdout + r.stderr)[-3000:])
        layer, ents = t.lines_of(out)
        road = next(e for e in ents if e["kind"] == "road")
        moved = copy.deepcopy(ents)
        P = next(e for e in moved if e["id"] == road["id"])["props"]["points"]
        P[10] = [P[10][0] + 20.0, P[10][1], P[10][2]]
        ref, pre, ctl = (lt_live.Worker([os.path.join(out, "out")], True, 64) for _ in range(3))

        def edit(w, tag):
            rep = t.op(w, out, layer, moved, [road["id"]], 2, os.path.join(root, tag))
            files = [open(p["path"], "rb").read() for p in rep["payloads"]] + ([open(rep["pieces"], "rb").read()] if rep["pieces"] else [])
            return rep, [(p["x"], p["z"]) for p in rep["payloads"]], files
        want = edit(ref, "ref")
        self.assertIsNone(want[0]["settle"])
        self.assertTrue(want[1] and want[2], "the edit makes ground payloads and pieces")
        self.assertIsNone(pre.roads)                          # nothing bound: the user only sculpted since the last settle
        rep = pre.roads_release({"build": out, "layer": layer})
        self.assertTrue(rep["ok"])
        self.assertIn("bound", rep)
        self.assertIsNone(rep["bound"])
        self.assertIsNotNone(pre.roads, "bound by the release")
        self.assertNotIn("bound", ctl.roads_release())       # the old op: no bind
        os.remove(os.path.join(out, "manifest.json"))         # build.py's first act
        e2 = copy.deepcopy(read_entities(pdir))
        Q = line(e2, "jc3mod_islet_road")["props"]["points"]
        Q[20] = [Q[20][0] + 6.0, Q[20][1], Q[20][2] - 4.0]
        e0 = read_entities(pdir)
        write_entities(pdir, e2)
        rc, text = build(pdir, out)                           # the settle's build, then "cancelled"
        self.assertNotIn("WinError", text)
        self.assertFalse(os.path.exists(os.path.join(out, "manifest.json")))
        pre.roads_rebind()
        ctl.roads_rebind()
        got = edit(pre, "pre")
        self.assertIsNone(got[0]["settle"], "the prebound worker answers the edit after the cancelled build")
        self.assertEqual(got[1], want[1])
        self.assertTrue(got[2] == want[2], "the payloads and pieces of the edit before the build, byte for byte")
        self.assertIn("no manifest.json", str(edit(ctl, "ctl")[0]["settle"]), "control: unbound, it waits for a settle")
        for w in (ref, pre, ctl):
            w.forget()
        import gc
        gc.collect()
        write_entities(pdir, e0)
        shutil.rmtree(root, ignore_errors=True)


class Diff(unittest.TestCase):
    """r6_track.curve_diff (RL review #6: the one "what changed" of the re-bake, the live worker and the road rules) against whole answers:
    every node a whole bake changes lies in its windows (so in its blocks, any size); every point whose terrain_sites corridor answer
    (clear / floor / road) changes lies in its material rects; every road whose rule answers change is in road_rules.affected."""

    def cover(self, hm, old, new):
        """curve_diff(old, new) with the bake's members (the new ones reusing the old where unchanged) against two whole bakes. Returns
        (diff, number of nodes that changed)."""
        import r6_track as T
        (ocv, onet, _), (ncv, nnet, _) = old, new
        om = T.bake_members(hm, ocv, onet)
        nm = T.bake_members(hm, ncv, nnet, prev=(ocv, onet, om))
        d = T.curve_diff(old, new, members=(om, nm))
        a = baked(hm, T.BakePlan(hm, ocv, 256, nets=onet, members=om))
        b = baked(hm, T.BakePlan(hm, ncv, 256, nets=nnet, members=nm))
        moved = a != b
        inside = np.zeros(moved.shape, bool)
        for r0, r1, c0, c1 in d.windows():
            inside[r0:r1, c0:c1] = True
        self.assertFalse((moved & ~inside).any(), "a changed node outside every window")
        rr, cc = np.nonzero(moved)
        for B in (64, 256, 1024):
            self.assertLessEqual(set(zip((rr // B).tolist(), (cc // B).tolist())), d.blocks(B), "block size %d" % B)
        return d, int(moved.sum())

    def material(self, old, new, d, root):
        """Every point (a 4 m grid round the changed stretches) whose terrain_sites corridor answer differs lies in d.rects(reach)."""
        import contextlib
        import io
        import lt_ground
        import r6_track as T
        import terrain_sites
        S = []
        for k, (cvs, nets, _) in enumerate((old, new)):
            with contextlib.redirect_stdout(io.StringIO()):
                cor = T.curve_corridors(cvs, nets, [cv["name"] for cv in cvs], {})
            p = os.path.join(root, "sites%d.json" % k)
            json.dump({"sites": [], "corridors": list(cor.values())}, open(p, "w"))
            S.append(terrain_sites.Sites(p))
        rects = d.rects(lambda v: max(terrain_sites.corridor_reach(e) for e in v.entries.values()))
        R = np.array([r for rs in rects.values() for r in rs], float).reshape(-1, 4)
        if not len(R):
            return 0
        x0, z0 = R[:, 0].min() - 60.0, R[:, 1].min() - 60.0
        x1, z1 = R[:, 2].max() + 60.0, R[:, 3].max() + 60.0
        X, Z = np.meshgrid(np.arange(x0 + 1.3, x1, 4.0), np.arange(z0 + 1.3, z1, 4.0))
        X, Z = X.ravel(), Z.ravel()
        moved = np.zeros(len(X), bool)
        for f in ("clear", "floor", "road"):
            moved |= getattr(S[0], f)(X, Z) != getattr(S[1], f)(X, Z)
        inside = np.zeros(len(X), bool)
        for r in R:
            inside |= (X >= r[0]) & (X <= r[2]) & (Z >= r[1]) & (Z <= r[3])
        self.assertFalse((moved & ~inside).any(), "%d points whose corridor answer changed outside every rect" % (moved & ~inside).sum())
        return int(moved.sum())

    def rules(self, hm, old, new, d):
        """The roads whose rule answers (check_network on whole bakes, no material) differ are in affected(prev=the old answers); with the
        curves' order kept, affected(prev=None, lines=a kept Lines) is the same set."""
        import contextlib
        import io
        import road_rules
        import road_window
        rec = []
        for cvs, nets, classes in (old, new):
            got = {}
            with contextlib.redirect_stdout(io.StringIO()):
                w = road_window.window(hm, cvs, nets, classes, rules=False)
                road_rules.check_network(w["hm"], w["sites"], cvs, nets, classes, record=got)
            rec.append(got)
        ncv, nnet, _ = new
        ch = d.record(nodes=d.node_boxes(hm))
        aff = road_rules.affected(ncv, nnet, ch, hm.px, prev=rec[0])
        moved = {n for n in rec[1] if rec[0].get(n) != rec[1][n]}
        self.assertLessEqual(moved, aff, "roads whose answers changed, not named")
        if not ch["order"]:
            lines = road_rules.Lines(ncv, nnet)
            self.assertEqual(road_rules.affected(ncv, nnet, ch, hm.px, lines=lines),
                             road_rules.affected(ncv, nnet, ch, hm.px, prev={n: [[], []] for n in rec[1]}))
        return moved, aff

    @unittest.skipUnless(os.path.isdir(ISLAND_HM), "needs build/verify_rs1 (the frozen island's reference build)")
    def test_island(self):
        import r6_track as T
        root = os.path.join(SCRATCH, "test_diff")
        shutil.rmtree(root, ignore_errors=True)
        os.makedirs(root)
        hm = T.HM(os.path.join(ISLAND_HM, "pads.npy"), T.cell_origin({"--cell": "1,5"}))
        base = [json.load(open(os.path.join(ISLAND_HM, f))) for f in ("jc3mod_rail.curve.json", "jc3mod_islet_road.curve.json")]

        def net(cvs):
            nets, classes = T.resolve(cvs)
            return cvs, nets, classes

        def edit(fn, cvs=None):
            c = copy.deepcopy(cvs or base)
            fn(c)
            return c
        isl = lambda c: next(x for x in c if x["name"] == "jc3mod_islet_road")      # noqa: E731
        q = isl(base)["points"][20]
        spur = {"kind": "road", "name": "rl8_spur", "points": [list(q), [q[0] + 60.0, q[1], q[2] + 40.0], [q[0] + 140.0, q[1], q[2] + 60.0]],
                "segments": 2, "closed": False, "half_width": 4.0, "shoulder": 8.0,
                "junctions": [{"at": "start", "to": {"road": "jc3mod_islet_road", "point": 20}}]}
        with_spur = base + [spur]
        P10 = lambda c: isl(c)["points"].__setitem__(10, [isl(c)["points"][10][0] + 20.0] + isl(c)["points"][10][1:])   # noqa: E731
        cases = [
            ("islet point 10 + 20 m", base, edit(P10)),
            ("islet point inserted after 10", base, edit(lambda c: isl(c)["points"].insert(11, [isl(c)["points"][10][0] + 8.0,
                                                                                               isl(c)["points"][10][1],
                                                                                               isl(c)["points"][11][2]]))),
            ("islet point added on the closing stretch", base, edit(lambda c: isl(c)["points"].append(
                [(isl(c)["points"][-1][0] + isl(c)["points"][0][0]) / 2, isl(c)["points"][-1][1],
                 (isl(c)["points"][-1][2] + isl(c)["points"][0][2]) / 2 - 10.0]))),
            ("a spur joined at point 20 (a junction group)", base, with_spur),
            ("the spur's middle point moved", with_spur, edit(lambda c: c[2]["points"].__setitem__(1, [q[0] + 75.0, q[1], q[2] + 30.0]),
                                                              with_spur)),
            ("the spur removed", with_spur, base),
            ("rail point 30 moved", base, edit(lambda c: c[0]["points"].__setitem__(30, [c[0]["points"][30][0] + 15.0,
                                                                                        c[0]["points"][30][1], c[0]["points"][30][2] + 5.0]))),
            ("the islet road's points reversed", base, edit(lambda c: isl(c)["points"].reverse())),
            ("the two curves' order swapped", base, base[::-1]),
            ("the islet road 1 m wider", base, edit(lambda c: isl(c).__setitem__("half_width", 7.0))),
        ]
        rows = []
        for why, a, b in cases:
            old, new = net(copy.deepcopy(a)), net(copy.deepcopy(b))
            with self.subTest(why):
                d, nodes = self.cover(hm, old, new)
                pts = self.material(old, new, d, root)
                moved, aff = self.rules(hm, old, new, d)
                rows.append("%s | %d nodes changed, %d windows, %d blocks of 256 | %d material points changed | answers changed %s, "
                            "checked %s" % (why, nodes, len(d.windows()), len(d.blocks(256)), pts, sorted(moved), sorted(aff)))
        with open(os.path.join(SCRATCH, "test_diff_island.txt"), "w", encoding="utf-8") as fh:
            fh.write("\n".join(rows) + "\n")
        shutil.rmtree(root, ignore_errors=True)

    def test_order_and_steps(self):
        """The rules beyond changed samples: reversed samples (the same rows in another order), two curves swapped, a curve joining a group,
        and the same member objects (nothing changed)."""
        import r6_track as T
        root = os.path.join(SCRATCH, "test_diff_units")
        shutil.rmtree(root, ignore_errors=True)
        os.makedirs(root)
        n = 1025
        g = np.arange(n) * 4.0
        pads = os.path.join(root, "pads.npy")
        np.save(pads, (20.0 + 30.0 * np.sin(g / 300.0)[:, None] * np.cos(g / 400.0)[None, :]).astype(np.float32))
        hm = T.HM(pads, T.cell_origin({"--cell": "1,4"}))
        x0, z0 = hm.x0, hm.z0

        def road(name, pts, y=1044.0, **kw):
            return dict({"kind": "road", "name": name, "points": [[x0 + x, y, z0 + z] for x, z in pts], "segments": 2, "closed": False,
                         "half_width": 4.0, "shoulder": 8.0}, **kw)

        def net(cvs):
            nets, classes = T.resolve(copy.deepcopy(cvs))
            return copy.deepcopy(cvs), nets, classes
        r1 = road("r1", [(300, 300), (1500, 900), (3000, 1200)])
        r2 = road("r2", [(1500, 900), (1600, 2500)], junctions=[{"at": "start", "to": {"road": "r1", "point": 1}}])
        r4 = road("r4", [(300, 300), (1100, 1600), (1200, 3000)], y=1050.0)      # 6 m above r1 where they meet: the order of the steps shows

        # the same member objects on both sides: nothing changed
        old = net([r1, r2, r4])
        om = T.bake_members(hm, old[0], old[1])
        d = T.curve_diff(old, old, members=(om, om))
        self.assertEqual((d.changed, d.bake, d.windows(), d.junctions), ([], [], [], []))
        self.assertTrue(all(nm is om[k] for k, nm in T.bake_members(hm, old[0], old[1], prev=(old[0], old[1], om)).items()))

        # r4's samples reversed (the same rows in another order): all of them changed (a distance tie goes to the first sample)
        rev = copy.copy(om[2])
        for f in ("D", "shs", "deck", "r0", "r1", "c0", "c1"):
            setattr(rev, f, getattr(rev, f)[::-1].copy())
        d = T.curve_diff(old, old, members=(om, {**om, 2: rev}))
        self.assertEqual(sorted((s, n_, int(mk.sum()), len(m.D)) for s, _, n_, m, mk in d.bake),
                         [(0, "r4", len(rev.D), len(rev.D)), (1, "r4", len(rev.D), len(rev.D))])

        # r1 / r2 (a group) and r4 swapped (r4 crosses r1): every curve of both steps whole; the whole bakes differ and are covered
        d, nodes = self.cover(hm, old, net([r4, r1, r2]))
        self.assertEqual(sorted(n_ for _, _, n_, _, _ in d.bake), ["r1", "r1", "r2", "r2", "r4", "r4"])
        self.assertTrue(all(mk.all() for *_, mk in d.bake))
        self.assertTrue(d.order and nodes > 0)

        # r4 joins r1 at its start: the group's step changes, so r1, r2 and r4 are whole
        d, nodes = self.cover(hm, old, net([r1, r2, dict(r4, junctions=[{"at": "start", "to": {"road": "r1", "point": 0}}])]))
        self.assertEqual(sorted({n_ for _, _, n_, _, _ in d.bake}), ["r1", "r2", "r4"])
        self.assertTrue(all(mk.all() for *_, mk in d.bake))
        self.assertTrue(len(d.junctions) >= 1)
        shutil.rmtree(root, ignore_errors=True)


if __name__ == "__main__":
    if sys.argv[1:2] == ["steps"]:
        sys.exit(heightmap_steps(sys.argv[2], sys.argv[3]))
    unittest.main()
