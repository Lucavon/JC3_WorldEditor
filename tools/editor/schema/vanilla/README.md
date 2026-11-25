# Vanilla value tables (`schema/vanilla/`)

Machine-readable form of the four R9 audits' histograms ([R9_objects](../../../../docs/research/R9_objects.md),
[R9_terrain](../../../../docs/research/R9_terrain.md), [R9_roads](../../../../docs/research/R9_roads.md),
[R9_regions](../../../../docs/research/R9_regions.md)). They feed enum options, defaults, ranges and tooltips of the editor's
property window (F8) and the template-leak lint (`tools/editor/leak_check.py`). **Format 1: keys listed here are stable; new keys
may be added, existing ones are not renamed or removed.**

**The tables are generated and not in git** (this README is the only versioned file of the folder). Every consumer makes them on demand:
`python tools/editor/vanilla_tables.py ensure` regenerates the folder when it is missing or older than its inputs (the histogram
pickle, `build/assets.db`, the name dictionary, the generator, `schema/vanilla_src/terrain.json`); `build.py build`,
`leak_check.py` and the Godot editor (`VanillaTables.use_dir`) call it. If the pickle is missing it is counted first
(`tools/editor/prophist.py`, ~30 s, needs `build/assets.db` from `tools/re/asset_catalog.py build`). Without `ghidra-projects/out/hashdict.tsv`
(`tools/re/hash_names.py build`, needs the PDB) property names stay hex. Two runs agree except for properties with 2,000+
distinct values (`distinct_capped`: which values are kept is not defined). Do not edit the generated files; `tables/terrain.json`
is copied from `schema/vanilla_src/terrain.json`, which is versioned.

## Files

| File | What |
| --- | --- |
| `index.json` | `{"format", "classes": {class: node count}, "tables": {name: row count}}` |
| `<Class>.json` | one RTPC class (`CRigidObject`, `CDynamicLightObject`, `CRoadObject`, `CRegion` …): every property with observed values (234 classes) |
| `enums.json` | `{"enums": {"CRoad::ETraverseType": {"BIDIRECTIONAL": 0, …}}, "bindings": {"CRoadObject.traverse_type": "<enum name>"}}`: enum labels from the May PDB; a binding says which class property carries which enum |
| `tables/road_size.json` `road_visual.json` `road_presets.json` `road_decoration.json` `music_tracks.json` | decoded settings files: `{"format", "about", "rows": [..]}` (`road_decoration`: `"tree"`). Road size row `id` = `CRoadObject.size`, `road_visual` row `visual_type` = `CRoadObject.visual_type`, `road_presets` = Avalanche's 16 editor presets, `music_tracks` rows are the `CMusicTrack`s (`_object_id` is what `CRegion.music_track` holds) |
| `tables/terrain.json` | terrain / maps / navmesh ranges and **engine limits** (`limits`), hand-transcribed from the terrain audit (copied from `schema/vanilla_src/terrain.json`) |

## `<Class>.json`

```json
{"format": 1, "class": "CRigidObject", "nodes": 1633977,
 "properties": {
  "type": {"hash": "2F6488D6", "type": "int", "n": 1633977, "locations": 2014, "distinct": 3,
           "values": [{"v": 3, "n": 1142946}, {"v": 1, "n": 445056}, {"v": 2, "n": 45975}], "other": 0,
           "min": 1, "max": 3, "hint": "enum"}}}
```

- Key = property name (`hashdict.tsv` plus the audit-verified names), else the 8-digit upper-case hash. `hash` is always given.
- `type`: `int | float | string | vec2 | vec3 | vec4 | mat4 | int_list | float_list | byte_list | objectid | events | none` (RTPC
  types 1, 2, 3, 4, 5, 6, 8, 9, 10, 11, 13, 14, 0). Bools are `int` with `"hint": "bool"`.
- `n` = nodes of the class that carry the property, `nodes` (top) = nodes of the class, `locations` = locations (bundles) holding
  it; `"partial": true` when `n < nodes`.
- `distinct` = number of distinct values; `values` = the **24 most frequent**, most frequent first, `other` = the count of all nodes
  whose value is not listed. `distinct_capped` = the scan stopped counting new values at 2,000 (`distinct` is then a lower bound).
- `v`: ints and floats as numbers (floats to 7 significant digits), strings, vectors as arrays, `objectid` as `"AAAAAAAA:b"`
  (only listed when ≤ 4 distinct), lists / events as `{"len": k}`, matrices as `"mat4"`.
- `min`, `max` for `int` / `float` over all distinct values seen. `hint`: `bool` (only 0/1 seen) or `enum` (≤ 12 distinct ints).
- `constant: true` = one value in **every** node of the class. These are the "constants list" of the lint rule
  ([editor-gap-plan.md](../../../../docs/editor-gap-plan.md) §1 rule 1): a writer may emit them without exposing them.

How the editor uses a table (convention, no change to the kind files needed): the property window finds `schema.kinds.<kind>.props[i]`
→ optional key `"vanilla": "<Class>.<property>"` (added by the owner of the kind) → the entry above gives options (`values`),
`min`/`max`, the default (the most frequent value) and the share text for the tooltip ("62 % of vanilla lights"). Enum labels come
from `enums.json` `bindings`.
