# Constants lists for the template-leak lint (`tools/editor/leak_check.py`)

One file per RTPC class a writer emits: `schema/constants/<Class>.json`. It says, for the properties whose value is **equal to the
vanilla template node's**, why that is acceptable (editor-gap-plan §1 rule 1). Anything equal to the template and not listed here
is a **leak**.

```json
{"format": 1, "class": "CDynamicLightObject", "about": "...",
 "exposed":   {"diffuse": "light.color"},             // schema property "<kind>.<prop>" (checked against the loaded schema)
 "derived":   {"name": "jc3mod_light"},               // set by the writer from exposed fields (formula/reason)
 "constants": {"number": "never read by the exe"},    // fixed, with the reason (audit row, code trace)
 "hardcoded": {"spot_angle": "LIGHT_DEFAULTS 45"},    // writer sets a fixed value: informational, planned to be exposed
 "prefab":    "reason"}                               // whole class is content of a copied vanilla prefab (sub-objects only)
```

- Keys are property names (or the 8-digit hash for unresolved ones). `name@group` limits an entry to one group
  (`prop`, `light`, `road`, `rail`, `train_route`, `region`, `province`, `restartpoint`, `landmark`).
- Besides this file, every property that is `"constant": true` in `schema/vanilla/<Class>.json` (one value in every vanilla node
  of the class) counts as a constant automatically.
- `_all.json` holds rules for every class; its `children` block covers node labels (`name`, `name_hash`) of sub-objects.
- Adding an entry is a decision, not a silencer: write the reason. The better fix is usually to expose the property in the
  schema (then list it under `exposed`).
