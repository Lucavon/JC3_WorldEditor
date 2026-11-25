"""Format adapters: the plug-in point for three-way merges of files several mods ship (docs/modmerge.md "Adapters").

M1 registers none, so every multi-mod path is a whole-file decision (core.resolve_whole_file). M2 adds RTPC, property-file,
ADF and map-block adapters, M3 road graph and SARC bundles; each is a subclass registered with `register()`.

Contract (what core relies on):
- `claims(path)` decides by path alone (lower-case, '/'), never by peeking at a mod's bytes.
- `merge(path, vanilla, inputs, picks)` is pure: same arguments -> same result, no I/O, no state. `vanilla` is the file the
  game would load without dropzone (bytes, or None when vanilla has no such path); `inputs` is [(mod, bytes)] in profile
  order (later = higher priority); `picks` is {unit: mod} from the profile (unit "*" = whole file).
- Inputs are untrusted: decode only with our own parsers; any decode problem raises `CannotMerge`, and core falls back to a
  whole-file decision for that path (reported, never silently mixed).
- Return `Merged`. `data=None` with `source=<mod>` means "that mod's file verbatim" (no re-encode); otherwise `data` holds the
  newly encoded file. Every unit two mods changed differently is listed in `conflicts`, with the winner and why.
- `older` (only for adapters with `wants_older`): vanilla copies the game doesn't load; the adapter notes units where a mod
  equals such a copy and not the loaded one (a mod built against an older game version). Notes only, never changes a result.
- Bump `version` whenever the output for the same inputs could change: it is part of the per-path cache key.
- Companions (M3): an adapter whose output must match another path's *merged* result (a bundle's `.toc` lists offsets into
  the merged bundle; `routes.routec` lists edge indices of the merged rail graph) returns that path from `companion(path)`.
  Core decides such paths after all others and passes `companion=Companion(...)` to merge(): the companion's final bytes,
  vanilla's, and the copy each input mod was built against (its own, else vanilla's). Core runs the adapter even for a single
  input when that mod's copy differs from the final one, and for no input at all when the companion got a new encode and
  vanilla has the dependent path (`dependent(companion_path)` names it). A companion path never has a companion itself.
"""


class CannotMerge(Exception):
    """The adapter can't merge these inputs (decode failure, unsupported variant); core falls back to whole file."""


class Conflict:
    __slots__ = ("unit", "values", "winner", "how")

    def __init__(self, unit, values, winner, how):
        self.unit = unit          # adapter-specific unit id, e.g. "obj:1a2b3c4d/prop:deadbeef"; "*" = whole file
        self.values = values      # {mod: short printable value}; vanilla under the key "(vanilla)" when it helps
        self.winner = winner      # mod name
        self.how = how            # "order" | "pick"

    def to_json(self):
        return {"unit": self.unit, "values": self.values, "winner": self.winner, "how": self.how}

    @staticmethod
    def from_json(d):
        return Conflict(d["unit"], d["values"], d["winner"], d["how"])


class Merged:
    __slots__ = ("data", "source", "conflicts", "notes")

    def __init__(self, data=None, source=None, conflicts=(), notes=()):
        assert (data is None) != (source is None), "either new bytes or a verbatim source"
        self.data = data
        self.source = source
        self.conflicts = list(conflicts)
        self.notes = list(notes)


class Companion:
    """What a companion-bound adapter gets (see the module doc). `final` / `vanilla`: bytes or None; `seen`: {mod: bytes or
    None}, the companion file each input mod was built against; `path`: the companion's path."""
    __slots__ = ("path", "final", "vanilla", "seen")

    def __init__(self, path, final, vanilla, seen):
        self.path, self.final, self.vanilla, self.seen = path, final, vanilla, dict(seen)


class Adapter:
    name = "abstract"
    version = 1
    wants_older = False     # True: core also passes `older=[(archive, bytes)]` (superseded vanilla copies) to merge()

    def claims(self, path):
        raise NotImplementedError

    def companion(self, path):
        """The path whose merged result this path's output depends on, or None (the usual case)."""
        return None

    def dependent(self, path):
        """For a companion path: the dependent path this adapter derives from it (inverse of `companion`), or None."""
        return None

    def merge(self, path, vanilla, inputs, picks):
        raise NotImplementedError


_REGISTRY = []


def register(adapter):
    """Add an adapter instance. The first registered adapter that claims a path handles it."""
    _REGISTRY.append(adapter)
    return adapter


def unregister(adapter):
    _REGISTRY.remove(adapter)


def find(path):
    for a in _REGISTRY:
        if a.claims(path):
            return a
    return None


def dependent_of(path):
    """The dependent path some registered adapter derives from `path` (a bundle -> its .toc), or None."""
    for a in _REGISTRY:
        d = a.dependent(path)
        if d is not None and find(d) is a:
            return d
    return None


def registered():
    return list(_REGISTRY)
