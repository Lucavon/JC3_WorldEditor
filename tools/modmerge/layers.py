"""Merging a project's island layers (F10): every enabled island layer is built on its own (tools/editor/build.py, a sub-build
per layer under <out>/layers/<dir>/), and their out/ folders are merged here with the merger engine, exactly like separate mods
(docs/modmerge.md): files only one layer writes are copied, shared files (road / rail graph, location index, revolution, landmarks,
regions, horizon maps, heightfield, PDA, water maps) are merged by the adapters (the horizon / heightfield max rule keeps both
islands' shadows over a shared border), anything else two layers write differently is a whole-file conflict won by the later layer
(reported). The merger's state (hash and decision caches, blobs, report) lives in <out>/work/merge/, the result in <out>/out/.
"""
import os

from . import core
from .core import Layout


class DirLayout(Layout):
    """A layout without special-mods: state in `state`, the staging folder is `out` (cleaned to hold exactly the merge)."""

    def __init__(self, state, out):
        self.root = os.path.abspath(state)
        self.mods = os.path.join(self.root, "_no_mods")
        self.dropzone = os.path.join(self.root, "_no_dropzone")
        self.state = os.path.abspath(state)
        self.profiles = os.path.join(self.state, "profiles")
        self.unmanaged = os.path.join(self.state, "_unmanaged")
        self.zips = os.path.join(self.state, "zips")
        self.record = os.path.join(self.state, "installed.json")
        self.backup = os.path.join(self.state, "backup")
        self.journal = os.path.join(self.state, "install.journal.json")
        self.out = os.path.abspath(out)

    def staging(self, profile):
        return self.out

    def staging_index(self, profile):
        return os.path.join(self.state, "out_index.json")

    def report_path(self, profile, ext="json"):
        return os.path.join(self.state, "report.%s" % ext)

    def is_real_game(self):
        return False


def merge_builds(builds, out, state, vanilla, log=print, jobs=1):
    """builds = [(name, out folder)] in layer order (later wins a whole-file conflict). Returns the merger's report."""
    lay = DirLayout(state, out)
    mods = {n: core.Mod(n, "folder", d, d, {}, []) for n, d in builds}
    for m in mods.values():
        m.home = []         # a layer's base_edit.json is the project's, applied at install (build.py copies it), not here
    return core.merge(lay, "layers", vanilla, profile={"mods": [n for n, _ in builds], "picks": {}}, log=log, jobs=jobs,
                      mods=mods)
