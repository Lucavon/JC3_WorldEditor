"""Step landmarks: far stand-ins of the building locations, generated from the clones just built (landmark.py), and of the
bridge locations (B1: bridges.landmarks). Runs concurrently (leaf)."""
import os
import shutil

from .context import strip, tree_files, wj
from . import bridges

NAME = "landmarks"


def lm_name(b, f, byid):
    """CLandmark name of a landmark entity; None = landmark.py's default (<location>_landmark), legacy projects only."""
    building = byid[f["props"]["of"]]["name"]
    custom = f["name"] != building + "_landmark"
    if b.names.legacy:
        return f["name"] if custom else None
    return b.names.qualify(f["name"]) if custom else b.names.landmark_name(building)


def plan(b):
    lms = b.of("landmark")
    brs = bridges.landmarks(b)
    if lms or brs:
        byid = {f["id"]: f for f in b.flat}
        lt = b.layer.get("landmarks", {})
        # model files live under the project's tag; the CLandmark objects (one shared landmarks_gen.blo) carry the project's
        # namespace, except in legacy projects (naming.py)
        adds = []
        for f in lms:
            nm = lm_name(b, f, byid)
            adds.append(dict({"location": b.folder + byid[f["props"]["of"]]["name"]}, **({"name": nm} if nm else {}),
                             **strip(f["props"], "of")))
        adds += brs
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
