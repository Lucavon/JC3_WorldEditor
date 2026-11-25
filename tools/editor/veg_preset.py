"""U1: the island layer's one-word vegetation setting `vegetation.preset` (none / sparse / normal / dense).

The builder expands it, before any step reads the layer, into the fields that really decide the plants (docs/terrain.md
"Vegetation", "Materials decide near vegetation"). Anything the layer sets itself wins: a vegetation field that is present
keeps its value, a palette class that is present keeps its materials. No preset (or "normal") changes nothing, so existing
projects build byte for byte as before.

  none    no trees, no far canopy, no baked small plants, near vegetation at its minimum density (0.1), and the ground classes that
          carry grass / trees / bushes painted with the three rock materials 1009 / 1011 / 158, which spawn no near vegetation
          (sea, beach, shore and the building / road classes keep their own materials, none of them grows anything)
  sparse  a few trees (0.4 x), half the near density
  normal  today's defaults
  dense   1.5 x trees, vanilla-density small plants, 1.5 x near density
"""

NAMES = ("none", "sparse", "normal", "dense")
BARE = [1009, 1011, 158]                         # veg: [] in terrain_gen_materials.json = nothing grows (docs/terrain.md)
BARE_CLASSES = ("flat", "mid", "rock", "forest", "gravel", "yard")

VEGETATION = {
    "none": {"tree_density": 0.0, "far_forest": False, "small_plants": 0.0, "near_density": 0.1},
    "sparse": {"tree_density": 0.4, "near_density": 0.5},
    "normal": {},
    "dense": {"tree_density": 1.5, "small_plants": 1.0, "near_density": 1.5},
}
PALETTE = {"none": {c: list(BARE) for c in BARE_CLASSES}}


def expand(name):
    """(vegetation fields, palette classes) a preset stands for."""
    if name not in NAMES:
        raise ValueError("vegetation.preset = %r: one of %s" % (name, ", ".join(NAMES)))
    return dict(VEGETATION[name]), {c: list(m) for c, m in PALETTE.get(name, {}).items()}


def apply(layer):
    """Fill the layer dict in place from its vegetation.preset (absent = nothing). Returns the keys it set, for the log / tests."""
    veg = layer.get("vegetation")
    name = veg.get("preset") if isinstance(veg, dict) else None
    if name is None:
        return []
    fields, palette = expand(name)
    set_keys = []
    for k, v in fields.items():
        if k not in veg:
            veg[k] = v
            set_keys.append("vegetation." + k)
    if palette:
        pal = layer.setdefault("terrain", {}).setdefault("palette", {})
        if not isinstance(pal, dict):
            raise ValueError("terrain.palette must be a dict {class: material(s)}")
        for c, m in palette.items():
            if c not in pal:
                pal[c] = m
                set_keys.append("terrain.palette." + c)
    return set_keys
