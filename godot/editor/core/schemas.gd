class_name Schemas
extends RefCounted
## Property schemas per entity kind (rule 10: every kind/property has an entry with a tooltip).
## Game knowledge (enum meanings) lives here and in the builder, never in UI code.
##
## Property def keys: name, type (bool|int|float|enum|string|vec2|vec3|colour|entity_ref|list|dict),
## label, tooltip, unit, min, max, step, options [{value,label}], ref_kind, item_type (list), readonly, default, optional,
## group (a heading), advanced (true: in the collapsed "Advanced" section), slider ([lo, hi]: slider range inside min..max),
## limit (why min/max: shown when a value is refused), vanilla ("<Class>.<property>": the F4 value table, VanillaTables).
## min / max are guard limits: the widgets refuse values outside them.
## widget ("points_table", "cell_picker" ...: a special widget), show_axes ("xz": a vec3 row that shows only those axes: a building's y is ignored).
## A kind file can adjust the COMMON rows for itself: `"common": {"pos": {"show_axes": "xz"}, "yaw": {"label": "Heading"}}` merges those keys
## over the common def of that name (props_of). R3-c: `"transform": ["pos", "yaw"]` lists the transform parts the kind shows (pos, yaw,
## tilt, roll); `"stored_yaw": "applied" | "ignored"` says what the build does with a heading the kind does not show (SchemaRules).

static var _kinds: Dictionary = {}
## Shared leading defs of every non-layer kind (id, kind, name, parent, pos, yaw) in file mode; empty for the built-in stub.
static var _common: Array = []
## common.json "project" defs (project.json settings such as detail.preset).
static var _project: Array = []


## Built-in stub schemas (tests / StubProjectLoader).
static func use_builtin() -> void:
	_kinds = _build()
	_common = []


## The real schemas: the folder tools/editor/schema/ (not copied; the builder owns it): common.json (common defs),
## kinds/<kind>.json and layers/<layer kind>.json ({label, tooltip, props}; file name = kind), merged like jc3proj.load_schema.
static func use_dir(path: String) -> bool:
	VanillaTables.use_dir(path.path_join("vanilla"))
	var parsed = _read(path.path_join("common.json"))
	if not (parsed is Dictionary):
		return false
	for sect: Array in [["layer_kinds", "layers"], ["kinds", "kinds"]]:
		var files := Array(DirAccess.get_files_at(path.path_join(sect[1])))
		files.sort()
		var d: Dictionary = {}
		for f: String in files:
			if f.ends_with(".json"):
				var v = _read(path.path_join(sect[1]).path_join(f))
				if not (v is Dictionary):
					return false
				d[f.get_basename()] = v
		parsed[sect[0]] = d
	var lists := {}  # R3-d: a prop's `options_from: <name>` = the shared list options/<name>.json (music tracks ...)
	for sect: String in ["layer_kinds", "kinds"]:
		for kd: Dictionary in (parsed[sect] as Dictionary).values():
			for p: Dictionary in kd.get("props", []):
				if p.has("options_from"):
					var n := str(p["options_from"])
					if not lists.has(n):
						var o = _read(path.path_join("options").path_join(n + ".json"))
						lists[n] = o if o is Dictionary else {}
					p["options"] = (lists[n] as Dictionary).get("options", [])
					if (lists[n] as Dictionary).has("preview") and not p.has("preview"):  # R3-h: "music": the picker plays it
						p["preview"] = lists[n]["preview"]
				if p.has("sets_from"):  # `<file>.<key>`: each option puts its row of constants/<file>.json in force (value_when_unset)
					var at := str(p["sets_from"]).split(".")
					var table = _read(path.path_join("constants").path_join(at[0] + ".json"))
					var rows: Dictionary = table.get(at[1], {}) if table is Dictionary else {}
					for o: Dictionary in p["options"]:
						o["sets"] = rows.get(o["value"], {})
	return use_parsed(parsed)


static func _read(path: String):
	var v = JSON.parse_string(FileAccess.get_file_as_string(path)) if FileAccess.file_exists(path) else null
	if not (v is Dictionary):
		push_error("cannot read schemas %s" % path)
	return v


## Merged schema {common, layer_kinds, kinds} -> the kind table.
static func use_parsed(parsed: Dictionary) -> bool:
	if not (parsed.get("kinds") is Dictionary) or not (parsed.get("layer_kinds", {}).get("island") is Dictionary):
		push_error("schemas: kinds or layer_kinds.island missing")
		return false
	var k: Dictionary = {}
	for kind: String in parsed["kinds"]:
		k[kind] = _decorated(parsed["kinds"][kind])
	var island: Dictionary = parsed["layer_kinds"]["island"]
	var layer_props: Array = [
		{"name": "name", "type": "string", "label": "Name", "tooltip": "Layer name."},
		{"name": "kind", "type": "string", "label": "Layer kind", "readonly": true, "tooltip": "Layer kind (island)."},
	]
	layer_props.append_array(island["props"].map(labelled))
	k["layer"] = {"label": island.get("label", "Layer"), "tooltip": island.get("tooltip", ""), "props": layer_props}
	# other layer kinds (base_edit ...): their own table under "layer:<kind>" (kind_of picks it for a layer entity)
	for lk: String in parsed["layer_kinds"]:
		if lk == "island":
			continue
		var lp: Array = layer_props.slice(0, 2)
		lp.append_array(parsed["layer_kinds"][lk].get("props", []).map(labelled))
		k["layer:" + lk] = {"label": parsed["layer_kinds"][lk].get("label", lk), "tooltip": parsed["layer_kinds"][lk].get("tooltip", ""),
			"props": lp}
	_kinds = k
	_common = _decorated({"props": parsed["common"]})["props"]
	_project = parsed.get("project", []).map(labelled)
	return true


## A kind entry with every prop def decorated from the vanilla tables (VanillaTables.decorate; "vanilla" key) and labelled (UI-7).
static func _decorated(kind: Dictionary) -> Dictionary:
	var out := kind.duplicate()
	var props: Array = []
	for d: Dictionary in kind.get("props", []):
		props.append(labelled(VanillaTables.decorate(d)))
	out["props"] = props
	return out


## Project-level defs (common.json "project": detail.preset ...).
static func project_props() -> Array:
	return _project


static func kinds() -> Dictionary:
	if _kinds.is_empty():
		use_builtin()
	return _kinds


## The schema table of an entity: its kind, or "layer:<layer kind>" for a layer of a kind other than island.
static func kind_of(e: Entity) -> String:
	if e == null:
		return ""
	if e.kind == "layer":
		var lk := str(e.props.get("kind", "island"))
		if lk != "island" and kinds().has("layer:" + lk):
			return "layer:" + lk
	return e.kind


## UI-7: words a humanised prop name spells out (never a raw name in a panel: "fow_warning_text" -> "Fog of war warning text").
const WORDS := {"fow": "fog of war", "dlc2": "DLC 2", "pda": "PDA", "lod10": "LOD 10", "hm": "heightmap", "incl": "include",
	"num": "number of", "ai": "AI", "id": "ID", "ao": "AO", "npc": "NPC", "fx": "FX", "ui": "UI", "rgb": "RGB"}


## A def's label: its own, else its name humanised (the part after the last dot, words spelled out, first letter upper case).
static func label_of(d: Dictionary) -> String:
	var l := str(d.get("label", ""))
	return l if l != "" else humanize(str(d.get("name", "")))


static func humanize(name: String) -> String:
	var words: Array = []
	for w: String in name.get_slice(".", name.get_slice_count(".") - 1).split("_", false):
		words.append(WORDS.get(w, w))
	var s := " ".join(words)
	return s.substr(0, 1).to_upper() + s.substr(1) if s != "" else s


## The def with its label filled in (label_of).
static func labelled(d: Dictionary) -> Dictionary:
	if str(d.get("label", "")) != "" or not d.has("name"):
		return d
	var o := d.duplicate()
	o["label"] = humanize(str(d["name"]))
	return o


static func kind_label(kind: String) -> String:
	return kinds().get(kind, {}).get("label", kind)


## The kind label up to its first bracket ("Prop (vanilla CRigidObject)" gives "Prop"): buttons, the Inspector header.
static func short_label(kind: String) -> String:
	var l := kind_label(kind)
	var b := l.find(" (")
	return l.substr(0, b) if b > 0 else l


## The common defs then the kind's own; a kind's def named like a common one replaces it in place (WB: water_box's yaw is an
## enum 0 / 90 / 180 / 270).
static func props_of(kind: String) -> Array:
	var own: Array = kinds().get(kind, {}).get("props", [])
	if kind == "layer" or kind.begins_with("layer:") or _common.is_empty():
		return _with_overrides(kind, own)
	var by := {}
	for d: Dictionary in own:
		by[d["name"]] = d
	var out: Array = []
	for d: Dictionary in _common:
		out.append(by.get(d["name"], d))
		by.erase(d["name"])
	return _with_overrides(kind, _transform_only(kind, out) + own.filter(func(d: Dictionary) -> bool: return by.has(d["name"])))


## R3-c (plan §R3.3): the transform parts a kind declares (`transform`, a subset of TRANSFORM_PARTS); the others are no rows. A kind
## without the key keeps all of them.
const TRANSFORM_PARTS := ["pos", "yaw", "tilt", "roll"]


static func transform_of(kind: String) -> Array:
	var t = kinds().get(kind, {}).get("transform")
	return t if t is Array else TRANSFORM_PARTS


static func _transform_only(kind: String, defs: Array) -> Array:
	var t := transform_of(kind)
	return defs.filter(func(d: Dictionary) -> bool: return not TRANSFORM_PARTS.has(d["name"]) or t.has(d["name"]))


## Editor-side widgets for props whose schema row has none (the schema files are the builder's: a build loads them). {prop: {widget, full_width, options_of: the prop whose
## option list this one shares}}. Gap 5: the island's ground palette.
const EDITOR_WIDGETS := {"terrain.palette": {"widget": "ground_palette", "full_width": true, "options_of": "terrain.climate"}}


## The kind's `common` overrides merged over the defs of those names (a def the kind does not have is left out); a layer's props also get EDITOR_WIDGETS.
static func _with_overrides(kind: String, defs: Array) -> Array:
	if kind == "layer" or kind.begins_with("layer:"):
		var out: Array = []
		for d: Dictionary in defs:
			var h = EDITOR_WIDGETS.get(d["name"])
			if h is Dictionary and not d.has("widget"):
				var m: Dictionary = d.duplicate()
				m["widget"] = h["widget"]
				m["full_width"] = h["full_width"]
				for o: Dictionary in defs:
					if o["name"] == h["options_of"]:
						m["options"] = o.get("options", [])
				d = m
			out.append(d)
		defs = out
	var over = kinds().get(kind, {}).get("common")
	if not (over is Dictionary) or (over as Dictionary).is_empty():
		return defs
	var out: Array = []
	for d: Dictionary in defs:
		out.append(d.merged(over[d["name"]], true) if over.get(d["name"]) is Dictionary else d)
	return out


static func prop_def(kind: String, prop: String) -> Dictionary:
	for d: Dictionary in props_of(kind):
		if d["name"] == prop:
			return d
	return {}


## Value equality that treats 5 and 5.0 as equal, also inside arrays/dictionaries.
static func same(a, b) -> bool:
	if (a is int or a is float) and (b is int or b is float):
		return is_equal_approx(a, b) if (a is float or b is float) else a == b
	if a is Array and b is Array:
		if a.size() != b.size():
			return false
		for i in a.size():
			if not same(a[i], b[i]):
				return false
		return true
	if a is Dictionary and b is Dictionary:
		if a.size() != b.size():
			return false
		for k in a:
			if not b.has(k) or not same(a[k], b[k]):
				return false
		return true
	if typeof(a) != typeof(b):
		return false
	return a == b


## The value an unset field has: the one a preset field of the same `schema` puts in force (an enum option's `sets: {field: value}`, e.g. the
## island's "Grows by itself", a paint layer's Look; `value_of(name)` = the entity's value or Absent), else the field's default. The builder reads the same table
## (tools/editor/veg_preset.py).
static func value_when_unset(schema: Array, value_of: Callable, def: Dictionary):
	for d: Dictionary in schema:
		if not d.get("options") is Array:
			continue
		for o in d["options"]:
			if o is Dictionary and (o.get("sets", {}) as Dictionary).has(def["name"]):
				var v = value_of.call(d["name"])
				if same(default_value(d) if v is Absent else v, o["value"]):
					return o["sets"][def["name"]]
	return default_value(def)


static func default_value(def: Dictionary):
	if def.has("default"):
		return def["default"].duplicate(true) if (def["default"] is Array or def["default"] is Dictionary) else def["default"]
	match def["type"]:
		"bool": return false
		"int": return 0
		"float": return 0.0
		"enum": return (def["options"] as Array)[0]["value"] if def.has("options") else 0
		"string": return ""
		"vec2": return Vector2.ZERO
		"vec3": return Vector3.ZERO
		"colour": return Color.WHITE
		"entity_ref": return ""
		"list": return []
		"dict": return {}
	return null


static func default_props(kind: String) -> Dictionary:
	var out := {}
	for d: Dictionary in props_of(kind):
		out[d["name"]] = default_value(d)
	return out


# --- JSON conversion (project files are text) -------------------------------------------------

static func to_json(type: String, v):
	match type:
		"vec2": return [v.x, v.y]
		"vec3": return [v.x, v.y, v.z]
		"colour": return (v as Color).to_html(false)
	return v


static func from_json(type: String, v):
	match type:
		"vec2": return Vector2(v[0], v[1])
		"vec3": return Vector3(v[0], v[1], v[2])
		"colour": return Color.html(v)
		"int": return int(v)
		"float": return float(v)
		"enum": return int(v) if v is float else v
	return v


# --- the schemas ------------------------------------------------------------------------------

static func _build() -> Dictionary:
	var building_styles := [
		{"value": "house", "label": "House"},
		{"value": "church", "label": "Church"},
		{"value": "warehouse", "label": "Warehouse"},
		{"value": "tower", "label": "Tower"},
	]
	return {
		"layer": {
			"label": "Layer",
			"props": [
				{"name": "name", "type": "string", "label": "Name", "tooltip": "Layer name shown in the tree."},
				{"name": "origin", "type": "vec2", "label": "Origin", "unit": "m",
					"tooltip": "World X/Z of this layer's origin. Everything inside is relative to it. Terrain-bearing layers accept translation only."},
				{"name": "enabled", "type": "bool", "label": "Enabled", "default": true, "tooltip": "Disabled layers are skipped by the build."},
			],
		},
		"building": {
			"label": "Building",
			"props": [
				{"name": "name", "type": "string", "label": "Name", "tooltip": "Free text label."},
				{"name": "style", "type": "enum", "label": "Style", "options": building_styles, "tooltip": "Which building model family the builder picks."},
				{"name": "pos", "type": "vec3", "label": "Position", "unit": "m", "group": "Transform", "tooltip": "Layer-relative X/Y/Z."},
				{"name": "yaw", "type": "float", "label": "Heading", "unit": "deg", "min": -360.0, "max": 360.0, "step": 0.5, "group": "Transform", "tooltip": "Rotation around Y."},
				{"name": "height", "type": "float", "label": "Height", "unit": "m", "min": 0.0, "max": 200.0, "step": 0.1, "default": 6.0, "tooltip": "Building height."},
				{"name": "floors", "type": "int", "label": "Floors", "min": 1, "max": 40, "default": 1, "tooltip": "Number of floors."},
				{"name": "tint", "type": "colour", "label": "Tint", "tooltip": "Wall tint."},
				{"name": "has_lights", "type": "bool", "label": "Lights", "tooltip": "Spawn street/porch lights."},
				{"name": "light", "type": "entity_ref", "label": "Main light", "ref_kind": "light", "tooltip": "Light entity attached to this building."},
				{"name": "tags", "type": "list", "item_type": "string", "label": "Tags", "tooltip": "Comma-separated free tags."},
			],
		},
		"light": {
			"label": "Light",
			"props": [
				{"name": "name", "type": "string", "label": "Name", "tooltip": "Free text label."},
				{"name": "pos", "type": "vec3", "label": "Position", "unit": "m", "tooltip": "Layer-relative X/Y/Z."},
				{"name": "colour", "type": "colour", "label": "Colour", "tooltip": "Light colour."},
				{"name": "intensity", "type": "float", "label": "Intensity", "unit": "cd", "min": 0.0, "max": 100000.0, "step": 10.0, "default": 500.0, "tooltip": "Luminous intensity."},
			],
		},
		"road": {
			"label": "Road",
			"props": [
				{"name": "name", "type": "string", "label": "Name", "tooltip": "Free text label."},
				{"name": "pos", "type": "vec2", "label": "Start", "unit": "m", "tooltip": "Layer-relative X/Z of the first point."},
				{"name": "width", "type": "float", "label": "Width", "unit": "m", "min": 2.0, "max": 40.0, "step": 0.25, "default": 8.0, "tooltip": "Carriageway width."},
				{"name": "lanes", "type": "int", "label": "Lanes", "min": 1, "max": 8, "default": 2, "tooltip": "Traffic lanes."},
				{"name": "speed_limit", "type": "float", "label": "Speed limit", "unit": "km/h", "min": 0.0, "max": 200.0, "default": 50.0, "tooltip": "AI traffic speed."},
			],
		},
	}
