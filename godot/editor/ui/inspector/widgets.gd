class_name InspectorWidgets
extends RefCounted
## Special widgets for property rows (schema key `widget`, e.g. "cell_picker"): a feature registers the script of a widget under a name, and a def
## with `widget: <name>` gets that control instead of the plain one (I-CP, w-terrain's cell picker for an island's origin). The script's contract:
## `extends Control`, `_init(def: Dictionary)`, `signal edited(value)` (user changes only), `func set_value(v)` (the model's value, no signal),
## optionally `set_enabled(on: bool)`, `signal edited_props(values: Dictionary)` (R3-k: several fields of the entity in ONE edit,
## {field: value}, e.g. a chaos preset sets the model too), `signal next_step` (the next edit starts a new undo step, for a widget holding many fields in one value)
## and `set_lookup(get: Callable)` (get(field) = the entity's other values,
## Absent when unset). Registered by script PATH (a static var holds plain data only, roadmap 1.9).

static var _paths: Dictionary = {}  # widget name -> res:// path of the script


static func register(widget: String, script_path: String) -> void:
	_paths[widget] = script_path


static func has(widget: String) -> bool:
	return _paths.has(widget)


## A new widget control for the def's `widget`, or null when none is registered (the plain widget is used then).
static func make(def: Dictionary) -> Control:
	var path: String = _paths.get(str(def.get("widget", "")), "")
	if path == "" or not ResourceLoader.exists(path):
		return null
	return (load(path) as GDScript).new(def)


static func reset() -> void:
	_paths.clear()
