"""Step locations: the building locations (location_clone.py) -> the first rows of the location index (b.index_base)."""
import re

from .context import StepError, tree_files

NAME = "locations"


def plan(b):
    def do_locations():
        b.run("locations", ["location_clone.py", "build", b.d("buildings", "buildings.json"), b.stage("locations")])
        # namespacing guard (naming.py): a project's locations live in its own folder, nowhere else, so two projects
        # installed side by side cannot write the same location file
        stray = [r for r in tree_files(b.stage("locations")) if r != b.index and not r.startswith(b.folder)]
        if stray:
            raise StepError("locations: files outside the project's folder %s: %s" % (b.folder, ", ".join(sorted(stray)[:5])))
    for f in b.of("building"):
        if not re.fullmatch(r"[a-z0-9_]+", f["name"]):
            raise StepError("locations: building name %r must be a lower-case identifier (it names the location files)" % f["name"])
    if b.of("building"):
        b.step("locations", {}, [b.d("buildings", "buildings.json")], ["location_clone.py"], do_locations)
        b.index_base = b.stage("locations")
