class_name ToolSettings
extends RefCounted
## UI-3: the registry of declared tool setting sets (ToolProps), one instance per set id, shared by every tool that references it (all
## sculpt tools share "brush.terrain": plan §5.3, user decision Q7 = brush memory per mode). Values are kept per user in
## user://tool_settings.cfg (section = set id), never in a project; section states of the Tool panel live here too (section "ui").
## Migration: a set that has no section yet takes the old brush settings of user://editor_ui.cfg ([brush] settings_<channel>) once
## (MIGRATE: Paint takes today's Ground values).

const DEFAULT_PATH := "user://tool_settings.cfg"
const LEGACY_PATH := "user://editor_ui.cfg"
## set id -> [legacy key in editor_ui.cfg [brush], {new name: [old key, scale]}]
const MIGRATE := {
	"brush.terrain": ["settings_height", {"size": ["radius", 2.0], "strength": ["strength", 1.0], "falloff": ["falloff", 1.0], "curve": ["curve", 1.0]}],
	"brush.paint": ["settings_ground", {"size": ["radius", 2.0], "strength": ["strength", 1.0], "falloff": ["falloff", 1.0], "curve": ["curve", 1.0]}],
	"brush.scatter": ["settings_scatter", {"size": ["radius", 2.0], "strength": ["strength", 1.0], "falloff": ["falloff", 1.0], "curve": ["curve", 1.0]}],
}

var path := DEFAULT_PATH
var legacy_path := LEGACY_PATH
var _sets: Dictionary = {}  # id -> ToolProps
var _cfg := ConfigFile.new()


func _init(p_path: String = DEFAULT_PATH, p_legacy: String = LEGACY_PATH) -> void:
	path = p_path
	legacy_path = p_legacy
	_cfg.load(path)


## The one set with this id (made on first use from `defs`; later calls return the same instance).
func set_of(id: String, label: String, defs: Array, persist: String = "user") -> ToolProps:
	if _sets.has(id):
		return _sets[id]
	var tp := ToolProps.new(id, label, defs)
	tp.persist = persist
	if persist == "user":
		if _cfg.has_section(id):
			var d := {}
			for k: String in _cfg.get_section_keys(id):
				d[k] = _cfg.get_value(id, k)
			tp.from_dict(d)
		else:
			_migrate(tp)
	tp.settings = self
	_sets[id] = tp
	return tp


func get_set(id: String) -> ToolProps:
	return _sets.get(id)


func ids() -> Array:
	return _sets.keys()


## Writes a set's values (ToolProps.apply calls it).
func store(tp: ToolProps) -> void:
	if tp.persist != "user":
		return
	if _cfg.has_section(tp.id):
		_cfg.erase_section(tp.id)
	var d := tp.to_dict()
	for k: String in d:
		_cfg.set_value(tp.id, k, d[k])
	if d.is_empty():
		_cfg.set_value(tp.id, "_", true)  # an all-default set still has its section (no second migration)
	_cfg.save(path)


## Tool panel section state (collapsed or not), remembered per set id.
func section_open(set_id: String, default_open: bool = true) -> bool:
	return bool(_cfg.get_value("ui", "open_" + set_id, default_open))


func set_section_open(set_id: String, on: bool) -> void:
	_cfg.set_value("ui", "open_" + set_id, on)
	_cfg.save(path)


func _migrate(tp: ToolProps) -> void:
	if not MIGRATE.has(tp.id):
		return
	var old := ConfigFile.new()
	if old.load(legacy_path) != OK:
		return
	if not old.has_section_key("brush", MIGRATE[tp.id][0]):
		return
	var d = old.get_value("brush", MIGRATE[tp.id][0])
	if not (d is Dictionary):
		return
	var out := {}
	var m: Dictionary = MIGRATE[tp.id][1]
	for name: String in m:
		var k: String = m[name][0]
		if (d as Dictionary).has(k):
			var v = d[k]
			out[name] = v if v is String else float(v) * float(m[name][1])
	tp.from_dict(out)
	store(tp)
