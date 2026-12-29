class_name EditorPrefs
extends PropertySource
## UI-0: the user's editor preferences (Edit > Preferences), kept per user in user://editor_prefs.cfg, never in a project.
## A non-document PropertySource (no undo), so the Preferences window is a generic PropertyPanel over DEFS (the entity schema format).
## Plain data only (no UI classes, core rule 1.1). Tests point `path` at a temp file.

const DEFAULT_PATH := "user://editor_prefs.cfg"
const AUTO := 0.0  ## Interface scale "Auto": each window follows the Windows scale of the monitor it is on (EditorTheme.wanted_scale)
const SCALES := [AUTO, 0.75, 0.9, 1.0, 1.1, 1.25, 1.5, 1.75, 2.0]  ## the options, in the order of the list

const DEFS := [
	{"name": "interface_scale", "type": "enum", "label": "Interface scale", "default": AUTO, "group": "Interface",
	 "tooltip": "Size of all text, icons and controls (100 % = 14 px text). Auto uses the scale set in Windows for the monitor the window is on, and changes when you move the window to another monitor. A fixed value is the same on every monitor.",
	 "options": [{"value": AUTO, "label": "Auto (this monitor's Windows scale)"}, {"value": 0.75, "label": "75 %"}, {"value": 0.9, "label": "90 %"}, {"value": 1.0, "label": "100 %"},
		{"value": 1.1, "label": "110 %"}, {"value": 1.25, "label": "125 %"}, {"value": 1.5, "label": "150 %"},
		{"value": 1.75, "label": "175 %"}, {"value": 2.0, "label": "200 %"}]},
	{"name": "palette_names", "type": "bool", "label": "Show tool names in the palette", "default": false, "group": "Interface",
	 "tooltip": "The tool palette on the map's left edge shows each tool's name next to its icon (about 118 px wide)"},
	{"name": "problems_on_failure", "type": "bool", "label": "Open Problems when a job fails", "default": false, "group": "Messages",
	 "tooltip": "A failed build or Play opens the Problems drawer instead of showing a toast that stays until closed (one signal either way)."},
]

var path := DEFAULT_PATH
var _values: Dictionary = {}
var dynamic_defaults: Dictionary = {}  ## UI-12: defaults that depend on the user's state (palette_names: on for the first project)


func _init(p_path: String = DEFAULT_PATH) -> void:
	path = p_path
	load_file()


func title() -> String:
	return "Preferences"


func schema() -> Array:
	return DEFS


func is_document() -> bool:
	return false


func load_file() -> void:
	_values = {}
	var cf := ConfigFile.new()
	if cf.load(path) != OK:
		return
	for d: Dictionary in DEFS:
		if cf.has_section_key("prefs", d["name"]):
			_values[d["name"]] = cf.get_value("prefs", d["name"])


static func def_of(name: String) -> Dictionary:
	for d: Dictionary in DEFS:
		if d["name"] == name:
			return d
	return {}


func get_value(name: String):
	return _values.get(name, dynamic_defaults.get(name, def_of(name).get("default")))


func apply(name: String, v) -> void:
	if def_of(name).is_empty():
		push_error("EditorPrefs: unknown preference %s" % name)
		return
	_values[name] = v
	var cf := ConfigFile.new()
	cf.load(path)
	cf.set_value("prefs", name, v)
	cf.save(path)
	changed.emit([name])


## The Interface scale: AUTO, or a factor clamped to the offered steps' range.
func interface_scale() -> float:
	var v := float(get_value("interface_scale"))
	return AUTO if v <= 0.0 else clampf(v, SCALES[1], SCALES[-1])
