class_name VanillaTables
extends RefCounted
## The F4 vanilla value tables (tools/editor/schema/vanilla/, format in its README): per RTPC class the observed values of each
## property (most frequent first), min/max, hints, and enum labels (enums.json bindings). A schema def opts in with
## "vanilla": "<Class>.<property>"; decorate() turns the table into def keys the property window shows (no UI code per property):
##   vanilla_values [{v, n, share, label}], vanilla_nodes, vanilla_min / vanilla_max, default (if the def has none),
##   options (enum defs without their own), and a share text in the tooltip.
## A def may add "vanilla_map": {option value: vanilla value} when its options are names for vanilla numbers (road direction
## both/forward/reverse = traverse_type 0/1/2): the options then show their vanilla share.

static var _dir := ""
static var _classes: Dictionary = {}  # class -> parsed file (or null when missing)
static var _enums = null

const MAX_VALUES := 12  # values offered in the picker


static func use_dir(path: String) -> void:
	_dir = path
	_classes.clear()
	_enums = null
	if not FileAccess.file_exists(path.path_join("index.json")):
		ensure()


## The tables are generated, not in git: ask the builder to make them (tools/editor/vanilla_tables.py ensure, up to ~1 min when
## nothing exists yet, a few seconds otherwise). Silent when python or the game data is missing: the property window then simply
## shows no vanilla values.
static func ensure() -> bool:
	if _dir == "":
		return false
	var script := _dir.path_join("../../vanilla_tables.py").simplify_path()
	if not FileAccess.file_exists(script):
		return false
	var out: Array = []
	var code := OS.execute(Paths.python(), [script, "ensure"], out, true)
	if code != 0:
		push_warning("vanilla tables: ensure failed (exit %d): %s" % [code, "".join(PackedStringArray(out)).right(300)])
	return code == 0 and FileAccess.file_exists(_dir.path_join("index.json"))


static func available() -> bool:
	return _dir != "" and FileAccess.file_exists(_dir.path_join("index.json"))


static func _class(cls: String):
	if not _classes.has(cls):
		var p := _dir.path_join(cls + ".json")
		_classes[cls] = JSON.parse_string(FileAccess.get_file_as_string(p)) if _dir != "" and FileAccess.file_exists(p) else null
	return _classes[cls]


## The table entry of "<Class>.<property>", or {} when the table or the property is missing.
static func entry(ref: String) -> Dictionary:
	var dot := ref.find(".")
	if dot < 0:
		return {}
	var c = _class(ref.substr(0, dot))
	if not (c is Dictionary):
		return {}
	var e = c.get("properties", {}).get(ref.substr(dot + 1))
	if not (e is Dictionary):
		return {}
	var out: Dictionary = e.duplicate(true)
	out["_nodes"] = c.get("nodes", e.get("n", 0))
	return out


## Enum label of a vanilla value through enums.json bindings ("" when none).
static func enum_label(ref: String, v) -> String:
	if _enums == null:
		var p := _dir.path_join("enums.json")
		_enums = JSON.parse_string(FileAccess.get_file_as_string(p)) if _dir != "" and FileAccess.file_exists(p) else {}
	if not (_enums is Dictionary):
		return ""
	var en = _enums.get("bindings", {}).get(ref)
	if en == null:
		return ""
	var names: Dictionary = _enums.get("enums", {}).get(en, {})
	for k in names:
		if (v is int or v is float) and is_equal_approx(float(names[k]), float(v)):
			return k
	return ""


static func _fmt(v) -> String:
	if v is float and v == floorf(v) and absf(v) < 1e9:
		return str(int(v))
	return str(v)


## A copy of `def` with the vanilla keys added (unchanged when it has no "vanilla" key or the table is missing).
static func decorate(def: Dictionary) -> Dictionary:
	if not def.has("vanilla"):
		return def
	var ref: String = def["vanilla"]
	var e := entry(ref)
	if e.is_empty():
		return def
	var d := def.duplicate(true)
	var total := float(maxi(int(e.get("n", 0)), 1))
	var vals: Array = []
	for row: Dictionary in e.get("values", []):
		if vals.size() >= MAX_VALUES:
			break
		var lab := enum_label(ref, row["v"])
		var share := 100.0 * float(row["n"]) / total
		vals.append({"v": row["v"], "n": row["n"], "share": share,
			"label": "%s%s (%s %%)" % [_fmt(row["v"]), (" " + lab) if lab != "" else "", _pct(share)]})
	d["vanilla_values"] = vals
	d["vanilla_nodes"] = int(e.get("_nodes", e.get("n", 0)))
	if e.has("min"):
		d["vanilla_min"] = e["min"]
	if e.has("max"):
		d["vanilla_max"] = e["max"]
	if not d.has("default") and not vals.is_empty() and d.get("type") in ["int", "float", "bool", "enum", "string"]:
		var v0 = vals[0]["v"]
		if d["type"] == "enum" and d.has("vanilla_map"):
			# options name vanilla numbers: the default is the option whose number is the commonest vanilla value
			for o: String in d["vanilla_map"]:
				if is_equal_approx(float(d["vanilla_map"][o]), float(v0)):
					for opt: Dictionary in d.get("options", []):
						if str(opt["value"]) == o:
							d["default"] = opt["value"]
		else:
			d["default"] = bool(v0) if d["type"] == "bool" else v0
	if d.get("type") == "enum" and not d.has("options"):
		var opts: Array = []
		for row: Dictionary in vals:
			opts.append({"value": row["v"], "label": row["label"]})
		d["options"] = opts
	elif d.get("type") == "enum" and d.has("vanilla_map"):
		var opts2: Array = []
		for o: Dictionary in d["options"]:
			var o2 := o.duplicate()
			var vv = d["vanilla_map"].get(str(o["value"]))
			for row: Dictionary in vals:
				if vv != null and is_equal_approx(float(row["v"]), float(vv)):
					o2["label"] = "%s (%s %%)" % [o["label"], _pct(row["share"])]
			opts2.append(o2)
		d["options"] = opts2
	var parts: PackedStringArray = []
	for row: Dictionary in vals.slice(0, 6):
		parts.append(row["label"])
	var rng := ""
	if e.has("min") and e.has("max"):
		rng = "; range %s..%s" % [_fmt(e["min"]), _fmt(e["max"])]
	d["tooltip"] = "%s\nVanilla (%s, %d of %d nodes, %d distinct%s): %s" % [d.get("tooltip", ""), ref, int(e.get("n", 0)),
		d["vanilla_nodes"], int(e.get("distinct", vals.size())), rng, ", ".join(parts)]
	return d


static func _pct(share: float) -> String:
	return ("%.1f" % share) if share < 10.0 else ("%d" % roundi(share))
