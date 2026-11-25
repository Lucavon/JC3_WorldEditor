class_name ObjectInfo
extends RefCounted
## The object an `edit` entity targets, as the editor's world holds it (M5, docs/modmerge.md "Base edits"): the merge view of the
## profile without this project (build/merge_view/<profile>/, `build.py view <project>`), next to vanilla's values. Read through
## `modmerge.py object <target> --profile <p> --view --json`; without a view the merger falls back to vanilla files.
## rows() lines it up with the edit's own values: prop | vanilla | base (other mods, before this edit) | ours (after this edit).

static var script_path := ""  # tools/modmerge.py; default from the schema folder (VanillaTables' dir)
static var _cache: Dictionary = {}  # "<profile>|<target>" -> parsed info


## Forgets the cached objects (teardown, tests).
static func clear() -> void:
	_cache.clear()


static func _script() -> String:
	if script_path != "":
		return script_path
	var p := ProjectSettings.globalize_path("res://").path_join("../../tools/modmerge.py").simplify_path()
	return p if FileAccess.file_exists(p) else ""


## {} when python, the script or the object is missing ("error" then says why). Cached per profile + target; force re-reads.
static func fetch(target: String, profile: String = "editor", force: bool = false) -> Dictionary:
	var key := profile + "|" + target
	if _cache.has(key) and not force:
		return _cache[key]
	var s := _script()
	if s == "" or target.strip_edges() == "":
		return {"error": "no target" if s != "" else "tools/modmerge.py not found"}
	var out: Array = []
	var code := OS.execute(Paths.python(), [s, "object", target, "--profile", profile, "--view", "--json"], out, true)
	var text := "".join(PackedStringArray(out))
	var info := parse(text) if code == 0 else {"error": text.strip_edges().right(300)}
	_cache[key] = info
	return info


static func parse(text: String) -> Dictionary:
	var i := text.find("{")
	var v = JSON.parse_string(text.substr(i)) if i >= 0 else null
	if not (v is Dictionary) or not v.has("props"):
		return {"error": "unreadable object info"}
	return v


static func forget() -> void:
	_cache.clear()


## Rows for the window: [{prop, vanilla, base, ours, changed}] (values as JSON text; "ours" only where this edit changes it).
## props = the edit entity's props (op, offset / position / turn / world, values, restore).
static func rows(info: Dictionary, props: Dictionary) -> Array:
	var out: Array = []
	if not info.has("props"):
		return out
	var op := str(props.get("op", "move"))
	var vals: Dictionary = props.get("values", {}) if props.get("values") is Dictionary else {}
	var rest = props.get("restore", null)
	var seen := {}
	for p: Dictionary in info["props"]:
		var name := str(p["prop"])
		var hx := "0x" + str(p["hash"]).to_upper()
		seen[name] = true
		seen[hx] = true
		var ours = null
		match op:
			"delete":
				ours = "(deleted)"
			"move":
				if name == "world" and p["value"] is Array:
					ours = moved(p["value"], props)
			"set":
				if vals.has(name):
					ours = vals[name]
				elif vals.has(hx):
					ours = vals[hx]
			"restore":
				if rest == null or name in rest:
					ours = p["vanilla"] if info.get("in_vanilla", false) else "(not in vanilla)"
		out.append({"prop": name, "vanilla": _t(p["vanilla"]), "base": _t(p["value"]), "ours": "" if ours == null else _t(ours),
			"changed": p.get("changed", false) or (ours != null and not Schemas.same(ours, p["value"]))})
	if op == "set":  # new properties
		for k in vals:
			if not seen.has(k) and not seen.has(str(k).to_upper().replace("0X", "0x")):
				out.append({"prop": k, "vanilla": "", "base": "(absent)", "ours": _t(vals[k]), "changed": true})
	return out


## The world matrix (16 numbers) after a move: offset / position / world, turn about +Y (+90 turns +X to -Z).
static func moved(w: Array, props: Dictionary) -> Array:
	if props.get("world") is Array and (props["world"] as Array).size() == 16:
		return props["world"]
	var m: Array = w.duplicate()
	if props.has("turn"):
		var a := deg_to_rad(float(props["turn"]))
		var c := cos(a)
		var s := sin(a)
		for r in 3:  # basis row r times Ry = [[c, 0, -s], [0, 1, 0], [s, 0, c]]
			var x: float = m[r * 4]
			var z: float = m[r * 4 + 2]
			m[r * 4] = x * c + z * s
			m[r * 4 + 2] = -x * s + z * c
	if props.get("position") is Array:
		for i in 3:
			m[12 + i] = float(props["position"][i])
	elif props.get("offset") is Array:
		for i in 3:
			m[12 + i] = float(m[12 + i]) + float(props["offset"][i])
	return m


## Short text of a value: a world matrix shows its position.
static func _t(v) -> String:
	if v == null:
		return ""
	if v is String:
		return v
	if v is Array and v.size() == 16:
		return "pos (%.2f, %.2f, %.2f)" % [float(v[12]), float(v[13]), float(v[14])]
	var s := JSON.stringify(v)
	return s if s.length() <= 48 else s.left(45) + "..."
