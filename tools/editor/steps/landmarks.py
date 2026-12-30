"""Step landmarks: far stand-ins of the building locations, generated from the clones just built (landmark.py), and of the
bridge locations (B1: bridges.landmarks). Runs concurrently (leaf).
A building without a landmark entity gets one of its own accord (houses()): the game draws nothing of a location beyond its far distance
(about 1 km for a house), so without a stand-in the house vanishes while the player looks at it."""
import json
import os
import shutil

from .context import issue, srckey, strip, tree_files, wj
from . import bridges

NAME = "landmarks"
HOUSE_BUDGET = 800              # triangles of a house's stand-in: it is never seen from nearer than about 1 km
HOUSE_MAX = 1000                # stand-ins added per project (vanilla has 700 landmarks in all; many more are untried in the game)
NOT_TYPE = ("name", "target", "yaw", "distances", "near_distance", "far_distance", "row_source")    # of a clone item: where it is, how it streams


def lm_name(b, f, byid):
    """CLandmark name of a landmark entity; None = landmark.py's default (<location>_landmark), legacy projects only."""
    building = byid[f["props"]["of"]]["name"]
    custom = f["name"] != building + "_landmark"
    if b.names.legacy:
        return f["name"] if custom else None
    return b.names.qualify(f["name"]) if custom else b.names.landmark_name(building)


def houses(b, have):
    """landmark.py `add` entries for the buildings without a landmark entity (`have`: ids of those that have one) whose Far stand-in is on.
    Copies of the same thing share one model ("placed"). Legacy projects keep the landmarks they list."""
    todo = [f for f in b.of("building") if f["id"] not in have and f["props"].get("stand_in", True)] if not b.names.legacy else []
    if not todo:
        return []
    import location_clone
    with open(b.d("buildings", "buildings.json"), encoding="utf-8") as f:
        spec = json.load(f)
    items = {i["name"]: i for i in spec["items"]}
    if len(todo) > HOUSE_MAX:
        issue("warning", NAME, "%d buildings have no far stand-in: the first %d get one, the others vanish beyond about 1 km"
              % (len(todo), HOUSE_MAX))
    out = []
    for f in todo[:HOUSE_MAX]:
        it = items[f["name"]]
        e = {"location": b.folder + f["name"], "name": b.names.landmark_name(f["name"]), "budget": HOUSE_BUDGET, "optional": True}
        if it.get("contents", "shell") == "shell":      # full: its chaos objects show in its own stand-in
            M, _ = location_clone.placement(it["pivot"], it["target"], it["yaw"])
            e["placed"] = {"type": {k: v for k, v in it.items() if k not in NOT_TYPE}, "M": [float(v) for v in M.reshape(16)]}
            if it.get("unit"):                          # the library's files can be written again; vanilla's cannot change
                e["placed"]["type"]["files"] = [srckey.file_sha1(p) for ext in (".nl", ".fl")
                                                for p in [os.path.join(spec["library"], it["source"] + ext)] if os.path.isfile(p)]
        out.append(e)
    return out


def plan(b):
    lms = b.of("landmark")
    brs = bridges.landmarks(b)
    own = houses(b, {f["props"].get("of") for f in lms})
    if lms or brs or own:
        byid = {f["id"]: f for f in b.flat}
        lt = b.layer.get("landmarks", {})
        # model files live under the project's tag; the CLandmark objects (one shared landmarks_gen.blo) carry the project's
        # namespace, except in legacy projects (naming.py)
        adds = []
        for f in lms:
            nm = lm_name(b, f, byid)
            adds.append(dict({"location": b.folder + byid[f["props"]["of"]]["name"]}, **({"name": nm} if nm else {}),
                             **strip(f["props"], "of")))
        adds += own + brs
        lspec = {"tag": b.names.landmark_tag(), "mode": lt.get("mode", "toc"), "add": adds}
        root = b.stage("locations")
        lfiles = sorted(tree_files(root).values())
        if brs:                      # B1: the bridge locations are read from the bridges stage too (one root for landmark.py)
            lfiles += sorted(tree_files(b.stage("bridges")).values())
            root = b.d("landmarks", "root")

        def do_landmarks():
            if brs:
                if os.path.isdir(root):
                    shutil.rmtree(root)
                for st in (b.stage("locations"), b.stage("bridges")):
                    for rel, src in tree_files(st).items() if os.path.isdir(st) else ():
                        if rel != b.index:
                            os.makedirs(os.path.dirname(os.path.join(root, rel)), exist_ok=True)
                            shutil.copyfile(src, os.path.join(root, rel))
            wj(b.d("landmarks", "spec.json"), lspec)
            b.run("landmarks", ["landmark.py", "build", b.d("landmarks", "spec.json"), b.stage("landmarks"), "--root", root,
                                "--jobs", b.jobs, "--cache", b.d("landmarks", "cache")])
        b.later("landmarks", lspec, lfiles, ["landmark.py"], do_landmarks)
