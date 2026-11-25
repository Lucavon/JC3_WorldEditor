extends VBoxContainer
## R3 leftover (handoff 2026-10-30: "detail_zone.dials still a JSON row"): the `dial_list` widget (InspectorWidgets contract) of a
## {dial: value} dict, e.g. a detail zone's single dials. The dials come from the def's options (schema/options/detail_dials.json,
## written by tools/editor/detail.py options: label, kind, min / max / choices, each preset's value, `about`). One row per set dial:
## its name, a control of its kind (a number with the dial's limits, or a combo of its choices), × to drop it; "Add a dial…" lists
## the dials not set yet (a new one starts at the value of the preset the entity names, else standard). Every change is one edit.

signal edited(value)

var def: Dictionary
var rows: VBoxContainer
var add_btn: MenuButton
var empty: Label
var _value := {}
var _get := Callable()
var _block := false


func _init(p_def: Dictionary) -> void:
	def = p_def
	name = "dial_list"
	size_flags_horizontal = Control.SIZE_EXPAND_FILL
	add_theme_constant_override("separation", 4)
	empty = Label.new()
	empty.name = "empty"
	empty.theme_type_variation = "SmallLabel"
	empty.text = "No single dials: the preset sets every one"
	add_child(empty)
	rows = VBoxContainer.new()
	rows.name = "rows"
	rows.add_theme_constant_override("separation", 2)
	add_child(rows)
	add_btn = MenuButton.new()
	add_btn.name = "add"
	add_btn.text = "Add a dial…"
	add_btn.flat = false
	add_btn.tooltip_text = "Set one dial here by itself (it wins over the preset)"
	add_btn.about_to_popup.connect(_fill_menu)
	add_btn.get_popup().id_pressed.connect(func(i: int) -> void: add_dial(str(_options()[i]["value"])))
	add_child(add_btn)


func set_lookup(p_get: Callable) -> void:
	_get = p_get


func set_value(v) -> void:
	_value = (v as Dictionary).duplicate() if v is Dictionary else {}
	_rebuild()


func set_enabled(on: bool) -> void:
	DialogReason.set_greyed(add_btn, "" if on else DialogReason.READ_ONLY)
	for c: Control in rows.find_children("*", "Control", true, false):
		if c is BaseButton:
			DialogReason.set_greyed((c as BaseButton), "" if on else DialogReason.READ_ONLY)
		elif c is SpinBox:
			(c as SpinBox).editable = on


func _options() -> Array:
	return def.get("options", []) if def.get("options") is Array else []


func option(dial: String) -> Dictionary:
	for o: Dictionary in _options():
		if str(o["value"]) == dial:
			return o
	return {}


## The value a newly added dial starts at: the entity's preset's (its `preset` row), else standard.
func start_value(dial: String) -> Variant:
	var o := option(dial)
	var pr: Dictionary = o.get("presets", {})
	var p = _get.call("preset") if _get.is_valid() else null
	return pr.get(str(p), pr.get("standard", o.get("min", 0)))


func add_dial(dial: String) -> void:
	if _value.has(dial) or option(dial).is_empty():
		return
	var nv := _value.duplicate()
	nv[dial] = start_value(dial)
	edited.emit(nv)


func remove_dial(dial: String) -> void:
	var nv := _value.duplicate()
	nv.erase(dial)
	edited.emit(nv)


func set_dial(dial: String, v: Variant) -> void:
	if _block:
		return
	var nv := _value.duplicate()
	nv[dial] = v
	edited.emit(nv)


func _fill_menu() -> void:
	var m := add_btn.get_popup()
	m.clear()
	var group := ""
	for i in _options().size():
		var o: Dictionary = _options()[i]
		if _value.has(str(o["value"])):
			continue
		if str(o.get("group", "")) != group:
			group = str(o.get("group", ""))
			m.add_separator(group)
		m.add_item(str(o.get("label", o["value"])), i)
		m.set_item_tooltip(m.item_count - 1, "%s\n\n%s" % [str(o.get("about", "")), str(o["value"])])


func _rebuild() -> void:
	_block = true
	for c in rows.get_children():
		rows.remove_child(c)
		c.queue_free()
	var names: Array = _value.keys()
	names.sort()
	for dial: String in names:
		rows.add_child(_row(dial, _value[dial]))
	empty.visible = names.is_empty()
	_block = false


func _row(dial: String, v: Variant) -> Control:
	var o := option(dial)
	var row := HBoxContainer.new()
	row.name = "dial_" + dial.replace(".", "_")
	var lab := Label.new()
	lab.text = str(o.get("label", dial))
	lab.tooltip_text = ("%s\n\nApplies per %s. %s" % [str(o.get("about", "")), str(o.get("applies_to", "")), dial]) if not o.is_empty() else "Not a known dial: the build refuses it (%s)" % dial
	lab.mouse_filter = Control.MOUSE_FILTER_STOP
	lab.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	lab.clip_text = true
	lab.text_overrun_behavior = TextServer.OVERRUN_TRIM_ELLIPSIS
	if o.is_empty():
		lab.add_theme_color_override("font_color", EditorTheme.color(EditorTheme.severity_token("error")))
	row.add_child(lab)
	var kind := str(o.get("kind", ""))
	if kind == "choice":
		var ob := OptionButton.new()
		ob.name = "value"
		var ch: Array = o.get("choices", [])
		for i in ch.size():
			ob.add_item(str(int(ch[i])) if ch[i] is float and is_equal_approx(ch[i], roundf(ch[i])) else str(ch[i]), i)
			if Schemas.same(ch[i], v):
				ob.select(i)
		ob.item_selected.connect(func(i: int) -> void: set_dial(dial, ch[i]))
		ob.fit_to_longest_item = false
		ob.clip_text = true
		ob.custom_minimum_size.x = 96
		row.add_child(ob)
	elif kind == "int" or kind == "float":
		var sb := SpinBox.new()
		sb.name = "value"
		sb.min_value = float(o.get("min", 0))
		sb.max_value = float(o.get("max", 100))
		sb.step = 1.0 if kind == "int" else 0.05
		sb.suffix = str(o.get("unit", ""))
		sb.value = float(v) if (v is float or v is int) else sb.min_value
		if kind == "float":  # the whole-number grid dials stay limited: the terrain generator refuses a grid outside them
			NumberGuard.spin(sb, float(o.get("min", 0)), float(o.get("max", 100)))
		sb.custom_minimum_size.x = 96
		sb.value_changed.connect(func(x: float) -> void: set_dial(dial, int(x) if kind == "int" else snappedf(x, 0.001)))
		row.add_child(sb)
	else:
		var val := Label.new()
		val.text = str(v)
		row.add_child(val)
	var rm := Button.new()
	rm.name = "remove"
	rm.text = "×"
	rm.flat = true
	rm.tooltip_text = "Drop this dial (the preset's value applies again)"
	rm.pressed.connect(remove_dial.bind(dial))
	row.add_child(rm)
	return row
