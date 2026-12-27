class_name ProjectPaths
extends RefCounted
## What a project may name as a file or a folder: a project can come from anyone, and its strings become paths. The rules are data,
## tools/editor/schema/paths.json, shared with the builder's tools/editor/project_paths.py (its docstring says when each table is used;
## the "built" ones are the builder's alone). JC3ProjLoader checks a project when it is loaded and again before it is saved.

const END := "(?![\\s\\S])"  # the very end ("$" also matches before a last line feed)

static var _rules: Dictionary = {}
static var _rx: Dictionary = {}


static func rules() -> Dictionary:
	if _rules.is_empty():
		var d = JSON.parse_string(FileAccess.get_file_as_string(ProjectSettings.globalize_path("res://").path_join("../../tools/editor/schema/paths.json").simplify_path()))
		if d is Dictionary:
			_rules = d
			var seg := str(d["segment"])
			_rx = {"name": RegEx.create_from_string("(?i)^%s%s" % [seg, END]), "relative": RegEx.create_from_string("(?i)^%s(?:/%s)*/?%s" % [seg, seg, END])}
	return _rules


## False also when the rules cannot be read: then nothing is opened or written.
static func fits(value, rule: String) -> bool:
	if rules().is_empty():
		return false
	if rule.ends_with("?"):
		return value == null or (value is String and value == "") or fits(value, rule.trim_suffix("?"))
	if rule == "names":
		return value is Array and value.all(func(v) -> bool: return fits(v, "name"))
	if not (value is String):
		return false
	match rule:
		"json":
			return value.to_lower().ends_with(".json") and fits(value, "name")
		"build":  # relative to workspace/, or absolute when that is the same place
			var v: String = value.replace("\\", "/")
			var ws := Paths.workspace() + "/"
			if v.to_lower().begins_with(ws.to_lower()):
				v = v.substr(ws.length())
			return v.to_lower().begins_with("build/") and fits(v.substr(6), "relative")
	return (_rx[rule] as RegEx).search(value) != null


## Why a project.json ("project"), layer.json ("layer") or entity record ("entity") is refused; "" = it is fine. A setting may be nested
## ({"build": {"out": ..}}, as in the files) or flat ({"build.out": ..}).
static func problem(kind: String, data: Dictionary) -> String:
	if rules().is_empty():
		return "the rules for names and paths (tools/editor/schema/paths.json) cannot be read"
	var table: Dictionary = _rules[kind]
	for key: String in table:
		for k: String in _keys(data, key, table):
			var v = _value(data, k)
			if not fits(v, table[key]):
				return "%s %s %s" % [k, JSON.stringify(v).left(120), _rules["rules"][str(table[key]).trim_suffix("?")]]
	return ""


## The settings of `data` a key of the table stands for: itself when it is there; for "locations.*" every one of that group without a row of its own.
static func _keys(data: Dictionary, key: String, table: Dictionary) -> Array:
	if not key.ends_with(".*"):
		return [key] if data.has(key) or (key.contains(".") and data.get(key.get_slice(".", 0)) is Dictionary and data[key.get_slice(".", 0)].has(key.get_slice(".", 1))) else []
	var head := key.trim_suffix("*")
	var out := []
	var group = data.get(head.trim_suffix("."))
	for k in (group if group is Dictionary else {}):
		out.append(head + str(k))
	for k in data:
		if str(k).begins_with(head):
			out.append(str(k))
	return out.filter(func(k: String) -> bool: return not table.has(k))


static func _value(data: Dictionary, key: String):
	return data[key] if data.has(key) else data[key.get_slice(".", 0)][key.substr(key.find(".") + 1)]
