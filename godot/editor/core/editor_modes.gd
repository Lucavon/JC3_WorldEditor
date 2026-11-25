class_name EditorModes
extends RefCounted
## UI-4: the editor's four modes (docs/work-plans/ui-redesign.md §4.4): Objects, Terrain, Paint, Scatter. A mode is pure UI state: which
## tools the palette lists, which panel the left dock shows, which key context is active ("objects", "terrain", "paint", "scatter": a mode
## context wins over "map"). Entering a mode activates its last tool. The current mode and each mode's last tool are remembered per
## project (user://editor_modes.cfg, section = the project folder). Plain data (core rule 1.1): the UI wiring is ui/map/mode_controller.gd.

signal mode_changed(mode: String)

## id, label, icon, key, the tool a mode starts with, one help line.
const MODES := [
	{"id": "objects", "label": "Objects", "icon": "mode_objects", "key": "Shift+1", "tool": "select",
	 "help": "Select, move, turn and place things; draw roads, rails, rivers and areas"},
	{"id": "terrain", "label": "Terrain", "icon": "mode_terrain", "key": "Shift+2", "tool": "raise",
	 "help": "Shape the island's ground: raise, smooth, flatten, noise, ramp, stamp"},
	{"id": "paint", "label": "Paint", "icon": "mode_paint", "key": "Shift+3", "tool": "paint",
	 "help": "Paint ground materials and vegetation (the paint layers)"},
	{"id": "scatter", "label": "Scatter", "icon": "mode_scatter", "key": "Shift+4", "tool": "scatter",
	 "help": "Scatter sets of rocks, bushes and props"},
]
const DEFAULT_FILE := "user://editor_modes.cfg"

var current := "objects"
var path := DEFAULT_FILE  ## tests point this elsewhere
var project := ""  ## the open project's folder ("" = nothing is remembered)
var _last_tool: Dictionary = {}  # mode -> tool id
var _flags: Dictionary = {}  # UI-12: small per-project UI facts ("empty_card_seen")


static func ids() -> Array:
	return MODES.map(func(m: Dictionary) -> String: return str(m["id"]))


static func info(id: String) -> Dictionary:
	for m: Dictionary in MODES:
		if m["id"] == id:
			return m
	return {}


static func is_mode(id: String) -> bool:
	return not info(id).is_empty()


## The project whose mode memory is used; reads its remembered mode and tools (does not emit: the caller applies the mode).
func use_project(dir: String) -> void:
	project = dir
	_last_tool = {}
	_flags = {}
	current = "objects"
	if dir == "":
		return
	var cf := ConfigFile.new()
	if cf.load(path) != OK:
		return
	if cf.has_section(dir):
		for k: String in cf.get_section_keys(dir):
			if k.begins_with("flag_"):
				_flags[k.trim_prefix("flag_")] = cf.get_value(dir, k)
	var m := str(cf.get_value(dir, "mode", "objects"))
	current = m if is_mode(m) else "objects"
	for id: String in ids():
		var t := str(cf.get_value(dir, "tool_" + id, ""))
		if t != "":
			_last_tool[id] = t


## Switches the mode (an unknown id is ignored). Emits mode_changed when it changed.
func set_mode(id: String) -> void:
	if not is_mode(id) or id == current:
		return
	current = id
	_save()
	mode_changed.emit(id)


## The tool a mode starts with: the one used last in it, else its default.
func last_tool(mode: String) -> String:
	return str(_last_tool.get(mode, info(mode).get("tool", "")))


## A tool of `mode` became active: remembered as that mode's last tool.
func note_tool(mode: String, tool_id: String) -> void:
	if not is_mode(mode) or tool_id == "" or _last_tool.get(mode, "") == tool_id:
		return
	_last_tool[mode] = tool_id
	_save()


## UI-12: a per-project UI fact kept with the mode memory (false when never set).
func flag(name: String) -> bool:
	return bool(_flags.get(name, false))


func set_flag(name: String, on: bool) -> void:
	if flag(name) == on:
		return
	_flags[name] = on
	_save()


func _save() -> void:
	if project == "":
		return
	var cf := ConfigFile.new()
	cf.load(path)
	cf.set_value(project, "mode", current)
	for id: String in _last_tool:
		cf.set_value(project, "tool_" + id, _last_tool[id])
	for k: String in _flags:
		cf.set_value(project, "flag_" + k, _flags[k])
	cf.save(path)
