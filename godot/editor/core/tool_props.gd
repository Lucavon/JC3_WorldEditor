class_name ToolProps
extends PropertySource
## UI-3: one declared set of tool settings (docs/work-plans/ui-redesign.md §5.1-5.2): "Brush" (size, strength, falloff, curve), "Flatten"
## (height, direction), "Noise" ... A non-document PropertySource: the generic PropertyPanel renders it, an edit calls apply() (clamped,
## stored by its ToolSettings, `changed` emitted), there is no undo step (tool settings are not island data, as in UE / Blender).
## Descriptors are the entity schema format plus the tool keys of §5.2:
##   unit "m" / "%" / "°"   percent: true (0..1 shown as 0..100 %)   exp: true (logarithmic slider)   bar: 1..9 (collapsed settings bar)
##   key_step {"up": action, "down": action, "factor": 1.25} or {"delta": 0.1}   pick: "height" | "layer"   style: "segmented" | "bar" | "spin"
## An `optional` value may be unset (Absent): the panel shows its default greyed with a reset (e.g. Flatten's height = "where the stroke
## starts" until one is picked). Plain data only (core rule 1.1).

var id := ""  ## "brush.terrain", "flatten", "noise", ...
var label := ""  ## the section title ("Brush", "Flatten")
var persist := "user"  ## "user" (kept in the ToolSettings file) | "session" | "none"
var settings  ## the ToolSettings that stores this set (untyped: it owns us)
var _defs: Array = []
var _values: Dictionary = {}


func _init(p_id: String = "", p_label: String = "", defs: Array = []) -> void:
	id = p_id
	label = p_label
	_defs = defs
	for d: Dictionary in _defs:
		if not d.get("optional", false) and d.has("default"):
			_values[d["name"]] = d["default"]


func title() -> String:
	return label


func schema() -> Array:
	return _defs


func is_document() -> bool:
	return false


func def_of(name: String) -> Dictionary:
	for d: Dictionary in _defs:
		if d["name"] == name:
			return d
	return {}


func has_value(name: String) -> bool:
	return _values.has(name)


## The value (Absent for an unset optional one).
func get_value(name: String):
	if _values.has(name):
		return _values[name]
	var d := def_of(name)
	return Absent.instance if d.get("optional", false) or d.is_empty() else d.get("default")


## The value, or the descriptor's default for an unset optional one (what a tool computes with).
func value_or_default(name: String):
	var v = get_value(name)
	return def_of(name).get("default") if v is Absent else v


## Stores what can exist (NumberLimits: min / max are not limits, a typed value may pass them), emits changed. Absent unsets an optional value.
func apply(name: String, v) -> void:
	var d := def_of(name)
	if d.is_empty():
		push_error("ToolProps %s: unknown setting %s" % [id, name])
		return
	if v is Absent:
		if not _values.has(name):
			return
		_values.erase(name)
	else:
		v = clamp_value(d, v)
		if _values.has(name) and Schemas.same(_values[name], v):
			return
		_values[name] = v
	if settings != null:
		settings.store(self)
	changed.emit([name])


static func clamp_value(d: Dictionary, v):
	match str(d.get("type", "")):
		"float":
			v = NumberLimits.clamp_hard(d, float(v))
		"int":
			v = int(NumberLimits.clamp_hard(d, float(int(v))))
		"bool":
			v = bool(v)
	return v


## The action ids its descriptors step (key_step up / down), in descriptor order: [[action, name, +1 | -1], ...].
func key_actions() -> Array:
	var out: Array = []
	for d: Dictionary in _defs:
		var ks: Dictionary = d.get("key_step", {})
		if ks.has("up"):
			out.append([str(ks["up"]), d["name"], 1])
		if ks.has("down"):
			out.append([str(ks["down"]), d["name"], -1])
	return out


## One key step of a setting: `factor` multiplies (size: x1.25), `delta` adds (strength: +0.1). A key stops at the usual range (only typing goes past it); from
## a typed value past it, it steps back towards the range and never further out.
func step(name: String, steps: int) -> void:
	var d := def_of(name)
	var ks: Dictionary = d.get("key_step", {})
	var v0 := float(value_or_default(name))
	var v: float
	if ks.has("factor"):
		v = v0 * pow(float(ks["factor"]), steps)
	else:
		v = snappedf(v0 + float(ks.get("delta", 1.0)) * steps, 0.0001)
	if d.has("max") and v > float(d["max"]):
		v = maxf(float(d["max"]), v0) if steps > 0 else v
	if d.has("min") and v < float(d["min"]):
		v = minf(float(d["min"]), v0) if steps < 0 else v
	apply(name, v)


## Back to the defaults ("⋯ > Reset settings").
func reset() -> void:
	_values = {}
	for d: Dictionary in _defs:
		if not d.get("optional", false) and d.has("default"):
			_values[d["name"]] = d["default"]
	if settings != null:
		settings.store(self)
	changed.emit([])


## The stored values (ToolSettings writes them; only declared names, plain data).
func to_dict() -> Dictionary:
	return _values.duplicate()


func from_dict(dd: Dictionary) -> void:
	for d: Dictionary in _defs:
		if dd.has(d["name"]):
			_values[d["name"]] = clamp_value(d, dd[d["name"]])
