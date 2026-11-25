"""merge_view: the world as the editor sees it = merge(vanilla, profile minus the mods being edited) (editor-gap-plan §3.3, M4).

A read-only second staging folder: `merge()` runs unchanged on a profile without the excluded mods, only the staging folder, its
index and the report live under `outdir` instead of `_state/staging`. Decisions, adapter blobs and file hashes are shared with
the normal merge (same `_state/cache`), so a view next to an installed profile costs almost nothing, and a rerun with nothing
changed computes nothing. It never touches dropzone, the install record or the profile.

    outdir/<profile>/            the merged files (dropzone layout)
    outdir/_index/<profile>.json staging index (core's)
    outdir/_reports/<profile>.{json,txt}
    outdir/<profile>.view.json   {"profile", "without", "time", "paths", "report"} of the last view
"""
import copy
import datetime
import os

from . import core
from .core import Layout, MergeError, wj


class ViewLayout(Layout):
    """A layout whose staging/report paths live under `outdir`; everything else (mods, caches, hashes) is the base layout's."""

    def __init__(self, base, outdir):
        self.__dict__.update(copy.copy(base.__dict__))
        self.outdir = os.path.abspath(outdir)

    def staging(self, profile):
        return os.path.join(self.outdir, profile)

    def staging_index(self, profile):
        return os.path.join(self.outdir, "_index", profile + ".json")

    def report_path(self, profile, ext="json"):
        return os.path.join(self.outdir, "_reports", "%s.%s" % (profile, ext))


def view(layout, profile, without, vanilla, outdir, log=print, jobs=1):
    """Merge `profile` minus the mods in `without` into outdir/<profile>/. Returns (report, staging folder).
    A mod in `without` that the profile does not list is fine (a project not installed yet)."""
    prof = core.load_profile(layout, profile)
    drop = set(without)
    prof = dict(prof, mods=[m for m in prof["mods"] if m not in drop])
    vl = ViewLayout(layout, outdir)
    rep = core.merge(vl, profile, vanilla, profile=prof, log=log, jobs=jobs)
    if rep["errors"]:
        raise MergeError("view of %s failed: %s" % (profile, "; ".join(rep["errors"])))
    wj(os.path.join(vl.outdir, profile + ".view.json"),
       {"profile": profile, "without": sorted(drop), "mods": prof["mods"], "time": datetime.datetime.now().isoformat(timespec="seconds"),
        "paths": len(rep["paths"]), "report": vl.report_path(profile)})
    return rep, vl.staging(profile)
