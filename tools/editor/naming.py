"""Namespacing of everything a project generates (editor-gap-plan §3, F9): ids and names come from project id + entity id, so two
projects (or two island layers) installed side by side never write the same file or object name.

Rules
  - The namespace `ns` is project.json "namespace", else "id", else "name" (lower-case identifier [a-z0-9_]).
  - LEGACY projects (below) keep the names they were built with: every function returns the old default for them, so
    `hm_island` builds byte for byte what it always built. Everything else is namespaced.
  - An explicit setting in the project (layer.json "locations.folder", "landmarks.tag") always wins.
  - File names that belong to ONE project live in its own folder / tag (locations/world_locations/jc3mod_<ns>/, models/landmarks/
    jc3mod/<ns>/); names of objects that live in SHARED files (CLandmark in landmarks_gen, CRoadObject in rails.blo, CRegion in a
    global location, location index rows) are prefixed with the namespace: `qualify`.
  - Object ids are hashes of a tag string; `tag()` builds it from namespace + entity id (+ role), so renaming an entity does not
    change its object ids.

For the writers owned by other sessions (do not edit here; call these from the build steps that feed them):
  region_place.py   record / object names:   names.qualify(spec["region"]["name"]) and qualify(spec["province"]["name"]);
                    `object_id("jc3mod_" + name)` -> `object_id(names.tag(entity, "region"))`; global location
                    `names.global_location("jc3mod_regions")`, restart points `names.tag(entity, "restart")`
  r6_build.py       `oid_bytes(f"{name} road {s}")` -> `oid_bytes(names.tag(entity, "road %d" % s))`; object names
                    `f"{name}.road{s}"` -> `f"{names.qualify(name)}.road{s}"` (same for rails: "rail", "track")
  objects_place     node names `H("%s obj %d" % (loc, i))` are already unique per location folder (the folder is namespaced)
"""
import re

LEGACY = frozenset({"hm_island"})          # projects whose generated names predate namespacing (defaults unchanged)
LEGACY_FOLDER = "locations/world_locations/jc3mod_island/"
LEGACY_TAG = "v1"


def slug(s, limit=32):
    out = re.sub(r"[^a-z0-9]+", "_", str(s).lower()).strip("_")
    return (out or "x")[:limit].strip("_") or "x"


class Names:
    def __init__(self, proj, layer):
        m = proj.meta
        self.ns = slug(m.get("namespace") or m.get("id") or m["name"])
        self.layer = layer
        islands = [l for l in proj.layers if l.get("kind") == "island" and l.get("enabled", True)]
        first = not islands or islands[0] is layer
        # legacy names belong to the first (or only) island layer; any further layer is namespaced like a new project's
        self.legacy = m["name"] in LEGACY and not m.get("namespace") and first
        # a second island layer of the project gets its own sub-namespace (F10); the first / only layer has none
        self.suffix = "" if self.legacy or len(islands) < 2 or first else "_" + slug(layer.get("name") or layer["id"], 16)
        self._loc = layer.get("locations", {})

    # -- files owned by one project
    @property
    def folder(self):
        """Folder of the layer's streamed locations (buildings, props, statics, roads)."""
        if self._loc.get("folder"):
            return self._loc["folder"]
        return LEGACY_FOLDER if self.legacy else "locations/world_locations/jc3mod_%s%s/" % (self.ns, self.suffix)

    def landmark_tag(self):
        """Model path tag: models/landmarks/jc3mod/<tag>/."""
        t = self.layer.get("landmarks", {}).get("tag")
        return t or (LEGACY_TAG if self.legacy else self.ns + self.suffix)

    # -- names inside shared files
    def qualify(self, name):
        """Object / record name in a shared file: unchanged for legacy projects, else <ns>_<name>."""
        return name if self.legacy else "%s%s_%s" % (self.ns, self.suffix, name)

    def landmark_name(self, building_name):
        """CLandmark name (default <building>_landmark; qualified outside legacy projects)."""
        return self.qualify(building_name + "_landmark")

    def global_location(self, base):
        """A global location of ours (e.g. global/jc3mod_regions): the base name for legacy projects, else with the namespace."""
        if self.legacy:
            return base
        head, _, tail = base.rpartition("/")
        return "%s%s%s_%s" % (head + "/" if head else "", self.ns, self.suffix, tail)

    # -- ids
    def tag(self, entity, role="", legacy=None):
        """String an object id is hashed from: <ns>/<entity id>/<role>. `legacy` is the tag the old writer used; legacy
        projects keep it (so their ids are unchanged), `entity` is the entity dict or its id."""
        if self.legacy and legacy is not None:
            return legacy
        eid = entity["id"] if isinstance(entity, dict) else entity
        return "%s%s/%s%s" % (self.ns, self.suffix, eid, "/" + role if role else "")

    def owns(self, rel):
        """True if the file is under this project's own folders (a sanity check, not an exhaustive list)."""
        return rel.startswith(self.folder) or ("/%s/" % self.landmark_tag()) in rel
