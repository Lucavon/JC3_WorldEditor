class_name PropEditor
extends HBoxContainer
## One widget per property type. Emits `edited(value)` only for user edits, never for set_value().
## vec2/vec3/colour accept Vector/Color or plain arrays ([x,y,z], [r,g,b]) and emit the same representation
## they were given (project files hold arrays; the stub holds Godot types).
## Driven by the def only (Schemas keys): UF-1 min / max are the known-good range (past them the value is applied and marked amber, the rule
## <kind>.<prop>.past_limit); only hard_min / hard_max refuse (NumberLimits). int / float with a range get a slider ("slider" [lo, hi], else min..max,
## else the vanilla min..max inside the limits), and defs with vanilla_values (VanillaTables) get a picker of vanilla values.
## UI-3 tool style (rows of a non-document source: tool settings, preferences): a number with a range is a ValueSlider bar ("83 m",
## `percent`, `exp`; style "spin" keeps the spin box), an enum with style "segmented" (2-4 options) is a row of buttons, a `pick`
## descriptor gets an eyedropper button (pick_requested). `compact` (the collapsed settings bar) names the setting inside the widget
## (the bar's label, a spin box prefix, a check box text or a small label) and shows enums as a combo.

signal edited(value)
## R3-k: a special widget's edit of several fields at once ({field: value}, one undo step)
signal edited_props(values: Dictionary)
signal next_step  ## a widget's next edit starts a new undo step (see climate_zones_widget)
## A refused value: the text for the row's red message line ("Invalid JSON (an array): not applied"); "" = fine again.
signal error_changed(text: String)
## UF-1: a value past the usual range, for a row with no validator behind it (tool settings: `limit_line` on): the row's amber line; "" = fine again.
signal limit_changed(text: String)
## UI-3: the eyedropper of a `pick` descriptor was pressed.
signal pick_requested

const SEGMENTED_MAX := 4

var def: Dictionary
var _block := false
var _spins: Array = []  # SpinBox list (int/float/vec2/vec3)
var _check: CheckBox
var _line: LineEdit
var _option: OptionButton
var _value_btn: Button  ## R3-d: a big list's value button (two lines + ▾); it opens the OptionPicker
var _value_name: Label
var _value_detail: Label
var picker: OptionPicker  ## the open picker (tests); null while closed
const PICKER_MIN := 16  ## R3-d: an enum with this many options (or more) gets the option picker (guidelines §4b: more than 15)
const COMBO_ROWS := 12  ## R3-d: a combo never shows more than this many rows (it scrolls)
var _color: ColorPickerButton
var _ref_ids: Array = []
var _array_mode := false
var _current = null
var _json_text := false  # dict / list of non-scalars: edited as JSON text
var _slider: HSlider
var _vanilla: MenuButton
var _custom: Control  # a special widget from InspectorWidgets
var _table_mode := false
var _table: PointsTable  # a list of 3-part points is a small table (I2)
var _mixed := false
var _bar: ValueSlider  ## UI-3 tool style number
var _segments: Array = []  ## UI-3 segmented enum: one toggle Button per option
var tool_style := false
var compact := false
var limit_line := false  ## UF-1: the row shows limit_changed itself (no validator marks non-document rows)


func _init(p_def: Dictionary, p_tool_style: bool = false, p_compact: bool = false) -> void:
	def = p_def
	tool_style = p_tool_style
	compact = p_compact
	size_flags_horizontal = Control.SIZE_EXPAND_FILL
	_table_mode = wants_table(def)
	_custom = InspectorWidgets.make(def) if def.has("widget") else null
	if _custom != null:  # a registered special widget (cell_picker ...): it owns the row's editing
		_custom.size_flags_horizontal = Control.SIZE_EXPAND_FILL
		_custom.connect("edited", func(v) -> void: _emit(v))
		if _custom.has_signal("edited_props"):
			_custom.connect("edited_props", func(values: Dictionary) -> void: edited_props.emit(values))
		if _custom.has_signal("next_step"):
			_custom.connect("next_step", func() -> void: next_step.emit())
		add_child(_custom)
		return
	_json_text = not _table_mode and (def["type"] == "dict" or (def["type"] == "list" and not (def.get("item_type", "") in ["string", "float", "int"])))
	match def["type"]:
		"bool":
			_check = CheckBox.new()
			_check.toggled.connect(func(v: bool) -> void: _emit(v))
			add_child(_check)
		"int", "float":
			if wants_bar(def, tool_style, compact):
				_add_bar()
			else:
				_add_spin(def["type"] == "int")
				if not (tool_style and str(def.get("style", "")) == "spin"):
					_add_slider()
		"vec2":
			for i in 2:
				_add_spin(false, (def.get("parts", ["x", "z"]) as Array)[i])  # (a range says from / to)
		"vec3":
			for i in 3:
				_add_spin(false, "xyz"[i])
			_apply_show_axes()
		"enum" when tool_style and not compact and str(def.get("style", "")) == "segmented" and (def["options"] as Array).size() <= SEGMENTED_MAX:
			_add_segments()
		"enum" when wants_picker(def):
			_add_value_button()
		"enum":
			_option = OptionButton.new()
			_option.size_flags_horizontal = Control.SIZE_EXPAND_FILL
			_fit(_option)
			for o: Dictionary in def["options"]:
				_option.add_item(o["label"])
			_option.item_selected.connect(func(i: int) -> void: _emit(def["options"][i]["value"]))
			add_child(_option)
		"list", "dict", "string":
			if _table_mode:
				_table = PointsTable.new()
				_table.readonly = def.get("readonly", false)
				_table.min_points = int(def.get("min_items", PointsTable.MIN_POINTS))
				_table.edited.connect(func(pts: Array) -> void: _emit(pts))
				add_child(_table)
				return
			_line = LineEdit.new()
			_line.size_flags_horizontal = Control.SIZE_EXPAND_FILL
			_line.custom_minimum_size.x = 60  # long texts scroll inside the box: the row never makes the dock wider (I-FIT)
			_line.text_submitted.connect(func(_t: String) -> void: _commit_line())
			_line.focus_exited.connect(_commit_line)
			add_child(_line)
		"colour":
			_color = ColorPickerButton.new()
			_color.custom_minimum_size = Vector2(80, 24)
			_color.size_flags_horizontal = Control.SIZE_EXPAND_FILL
			_color.edit_alpha = false
			_color.color_changed.connect(func(c: Color) -> void: _emit(_color_out(c)))
			add_child(_color)
		"entity_ref":
			_option = OptionButton.new()
			_option.size_flags_horizontal = Control.SIZE_EXPAND_FILL
			_fit(_option)
			_option.item_selected.connect(func(i: int) -> void: _emit(_ref_ids[i]))
			add_child(_option)
		_:
			var l := Label.new()
			l.text = "(unsupported type %s)" % def["type"]
			add_child(l)
	if def.has("vanilla_values") and def["type"] in ["int", "float", "string", "bool"]:
		_add_vanilla_menu()
	if compact and _bar == null:
		_compact_label()
	if def.has("pick"):
		var pb := Button.new()
		pb.theme_type_variation = "FlatButton"
		pb.icon = EditorIcons.icon("eyedropper", EditorIcons.SIZE_SMALL)
		pb.tooltip_text = "Pick it on the map (or Alt+click with the tool)"
		pb.pressed.connect(func() -> void: pick_requested.emit())
		add_child(pb)
	if def.get("readonly", false):
		set_enabled(false)


## `show_axes: "xz"` (a kind's override of the common `pos` row): only those boxes are shown; the others keep their value (a building's y is ignored).
func _apply_show_axes() -> void:
	var axes := str(def.get("show_axes", ""))
	if axes == "":
		return
	for i in _spins.size():
		(_spins[i] as SpinBox).visible = axes.contains("xyz"[i])


## UI-7: the unit as shown: the schemas' "deg" is written "°" (the guidelines' unit set).
static func unit_text(d: Dictionary) -> String:
	var u := str(d.get("unit", ""))
	return "°" if u == "deg" else u


## UI-3 bar: the compact form names the setting inside the widget (the bar has no label column): a spin box gets it as its prefix
## ("Height 412.0 m"), a check box as its text, anything else a small label in front (an enum is a combo here, not segmented).
func _compact_label() -> void:
	var lbl := Schemas.label_of(def)
	if _spins.size() == 1:
		(_spins[0] as SpinBox).prefix = lbl
	elif _check != null:
		_check.text = lbl
	elif _custom == null:
		var l := Label.new()
		l.text = lbl
		l.theme_type_variation = "SmallLabel"
		add_child(l)
		move_child(l, 0)
		if _option != null:
			_option.custom_minimum_size.x = 56


## UI-3: a tool-style number with a range is a ValueSlider bar (style "spin" keeps the spin box, except in the compact bar: there the label
## must fit inside the 120 px item).
static func wants_bar(d: Dictionary, p_tool_style: bool, p_compact: bool = false) -> bool:
	return p_tool_style and (p_compact or str(d.get("style", "")) != "spin") and (d.has("slider") or (d.has("min") and d.has("max")))


func _add_bar() -> void:
	_bar = ValueSlider.new()
	var span: Array = def["slider"] if def.has("slider") else [def["min"], def["max"]]
	_bar.min_value = float(span[0])
	_bar.max_value = float(span[1])
	_bar.limits = def
	_bar.tooltip_text = (str(def["tooltip"]) + "\n" if def.has("tooltip") else "") + "Click to type any value, drag to slide."
	_bar.refused.connect(func(text: String) -> void: error_changed.emit(text))
	_bar.step = 1.0 if def["type"] == "int" else float(def.get("step", 0.01 if def.get("percent", false) else 0.1))
	_bar.exp_edit = bool(def.get("exp", false))
	_bar.percent = bool(def.get("percent", false))
	_bar.unit = unit_text(def)
	if compact:
		_bar.compact_label = Schemas.label_of(def)
	_bar.value_changed.connect(func(v: float) -> void:
		error_changed.emit("")
		_limit_note(v)
		_emit(int(v) if def["type"] == "int" else v))
	add_child(_bar)


func _add_segments() -> void:
	var group := ButtonGroup.new()
	var box := HBoxContainer.new()
	box.add_theme_constant_override("separation", 0)
	box.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	for o: Dictionary in def["options"]:
		var b := Button.new()
		b.text = str(o["label"])
		b.toggle_mode = true
		b.button_group = group
		b.size_flags_horizontal = Control.SIZE_EXPAND_FILL
		b.clip_text = true
		b.tooltip_text = str(o.get("tooltip", o["label"]))
		var v = o["value"]
		b.pressed.connect(func() -> void: _emit(v))
		box.add_child(b)
		_segments.append(b)
	add_child(box)


## A list of 3-part points is edited as a table.
static func wants_table(d: Dictionary) -> bool:
	return d.get("type", "") == "list" and d.get("item_type", "") == "vec3"


## Rows whose widget needs the full width (the panel puts the label above it): the points table and the 2 / 3-number rows (pos, size ...), whose
## spin boxes would otherwise be cut off at the right of a 340 px dock (I-FIT).
static func wants_full_width(d: Dictionary) -> bool:
	return wants_table(d) or d.get("type", "") in ["vec2", "vec3"] or bool(d.get("full_width", false))


## A drop-down shows its text cut off instead of growing to its longest item (I-FIT); R3-d: its list shows at most COMBO_ROWS rows.
static func _fit(o: OptionButton) -> void:
	o.clip_text = true
	o.fit_to_longest_item = false
	o.custom_minimum_size.x = 60
	var pm := o.get_popup()
	pm.max_size = Vector2i(16384, COMBO_ROWS * (EditorTheme.ROW + 2))


## R3-d (guidelines §4b): big lists (more than 15 options) and options with groups / details get the option picker.
static func wants_picker(d: Dictionary) -> bool:
	if d.get("type") != "enum":
		return false
	if str(d.get("widget", "")) == "option_picker":
		return true
	return (d.get("options", []) as Array).size() >= PICKER_MIN


## The value button: one full-width button, the option's readable name and (dim) its detail, ▾ at the right (never a value box with a
## separate "Choose…" button: it does not fit a 320 px Inspector).
func _add_value_button() -> void:
	_value_btn = Button.new()
	_value_btn.name = "value_button"
	_value_btn.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	_value_btn.alignment = HORIZONTAL_ALIGNMENT_LEFT
	_value_btn.icon = EditorIcons.icon("arrow_down", EditorIcons.SIZE_SMALL, EditorTheme.color("dim"))
	_value_btn.icon_alignment = HORIZONTAL_ALIGNMENT_RIGHT
	_value_btn.clip_text = true
	_value_btn.custom_minimum_size = Vector2(60, 40)
	var v := VBoxContainer.new()
	v.mouse_filter = Control.MOUSE_FILTER_IGNORE
	v.set_anchors_preset(Control.PRESET_FULL_RECT)
	v.offset_left = 8
	v.offset_right = -24
	v.offset_top = 2
	v.add_theme_constant_override("separation", -2)
	_value_name = Label.new()
	_value_name.clip_text = true
	_value_name.text_overrun_behavior = TextServer.OVERRUN_TRIM_ELLIPSIS
	_value_name.mouse_filter = Control.MOUSE_FILTER_IGNORE
	v.add_child(_value_name)
	_value_detail = Label.new()
	_value_detail.theme_type_variation = "SmallLabel"
	_value_detail.clip_text = true
	_value_detail.text_overrun_behavior = TextServer.OVERRUN_TRIM_ELLIPSIS
	_value_detail.mouse_filter = Control.MOUSE_FILTER_IGNORE
	v.add_child(_value_detail)
	_value_btn.add_child(v)
	_value_btn.pressed.connect(open_picker)
	add_child(_value_btn)


## Opens the option picker beside this field (non-modal); a choice is an edit (one undo step), Cancel changes nothing.
func open_picker() -> OptionPicker:
	if picker != null and is_instance_valid(picker):
		picker.queue_free()
	picker = OptionPicker.new()
	add_child(picker)
	picker.setup(def["options"], _current, Schemas.label_of(def), bool(def.get("optional", false)), str(def.get("name", "")), str(def.get("preview", "")))
	picker.chosen.connect(func(v) -> void:
		if v == null:
			v = Absent.instance if def.get("optional", false) else _current
		_emit(v))
	picker.popup_hide.connect(func() -> void:
		var p := picker
		picker = null
		if p != null and is_instance_valid(p):
			p.queue_free.call_deferred())
	picker.open_beside(_value_btn)
	return picker


func _show_value_button(v) -> void:
	var o := {}
	for x: Dictionary in def["options"]:
		if Schemas.same(x["value"], v):
			o = x
	_value_name.text = str(o.get("label", "—" if v == null else str(v)))
	_value_detail.text = str(o.get("detail", "")) if not o.is_empty() else ("not one of the options" if v != null else "")
	_value_btn.tooltip_text = "%s\n%s\nClick to choose (search, groups, preview)" % [_value_name.text, str(v)]


## Slider range: "slider", else min..max, else the vanilla range clipped to the guards; none without a finite range.
func slider_range() -> Array:
	if def.has("slider"):
		return [float(def["slider"][0]), float(def["slider"][1])]
	var lo = def.get("min", def.get("vanilla_min"))
	var hi = def.get("max", def.get("vanilla_max"))
	if lo == null or hi == null or not (float(hi) > float(lo)):
		return []
	if def.has("min"):
		lo = maxf(float(lo), float(def["min"]))
	if def.has("max"):
		hi = minf(float(hi), float(def["max"]))
	return [float(lo), float(hi)]


## The row's amber line for a value past the usual range (tool settings; a document row has the validator's mark instead).
func _limit_note(v: float) -> void:
	if limit_line:
		var n := NumberLimits.note(def, v)
		limit_changed.emit(str(n["text"]) if n["level"] == "warn" else "")


func _add_slider() -> void:
	var r := slider_range()
	if r.is_empty():
		return
	_slider = HSlider.new()
	_slider.custom_minimum_size.x = 40  # the slider gives way first (I-FIT: a row never makes the 340 px dock scroll)
	_slider.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	_slider.size_flags_vertical = Control.SIZE_SHRINK_CENTER
	_slider.min_value = r[0]
	_slider.max_value = r[1]
	_slider.step = 1.0 if def["type"] == "int" else def.get("step", (r[1] - r[0]) / 200.0)
	_slider.value_changed.connect(func(v: float) -> void:
		if _block:
			return
		_spins[0].set_value_no_signal(v)
		_emit(_read_spins()))
	add_child(_slider)


func _add_vanilla_menu() -> void:
	_vanilla = MenuButton.new()
	_vanilla.text = "▾"
	_vanilla.tooltip_text = "Vanilla values (share of %d nodes)" % def.get("vanilla_nodes", 0)
	var pm := _vanilla.get_popup()
	for row: Dictionary in def["vanilla_values"]:
		pm.add_item(row["label"])
	pm.id_pressed.connect(func(i: int) -> void: pick_vanilla(i))
	add_child(_vanilla)


## Applies vanilla value i (as a user edit).
func pick_vanilla(i: int) -> void:
	var v = def["vanilla_values"][i]["v"]
	match def["type"]:
		"int": v = int(v)
		"float": v = float(v)
		"bool": v = bool(v)
		"string": v = str(v)
	set_value(v)
	_emit(v)


## Inside the known-good range (min / max).
func in_guard(v) -> bool:
	if not (v is int or v is float):
		return true
	return not NumberLimits.past_limit(def, float(v))


## An optional value that is not set: the DEFAULT is shown greyed but stays editable (editing it sets the value; the row's ↺ appears then).
func set_dimmed(on: bool) -> void:
	modulate = Color(Color.WHITE, 0.5) if on else Color.WHITE


## The values the table shows (tests).
func table_points() -> Array:
	return _table.points()


func table_spin(i: int, k: int) -> SpinBox:
	return _table.spin(i, k)


func table() -> PointsTable:
	return _table


## Several entities with different values: the widget shows a dash (the value in it is a stand-in). An edit still applies to all.
func set_mixed(on: bool) -> void:
	_mixed = on
	if on:
		modulate = Color(Color.WHITE, 0.75)
		tooltip_text = "The selected entities have different values here (\"—\"); an edit sets all of them."
		if _spins.size() == 1:
			_spins[0].get_line_edit().text = "—"
		if _line != null:
			_line.text = ""
			_line.placeholder_text = "—"
		if _option != null and def["type"] == "enum":
			_option.select(-1)
		if _value_btn != null:
			_value_name.text = "—"
			_value_detail.text = "the selected entities differ"
	elif tooltip_text.begins_with("The selected entities"):
		tooltip_text = def.get("tooltip", "")


func is_mixed() -> bool:
	return _mixed


## Greys the widget out (readonly props).
func set_enabled(on: bool) -> void:
	if _custom != null:
		if _custom.has_method("set_enabled"):
			_custom.call("set_enabled", on and not def.get("readonly", false))
		return
	var off: bool = not on or def.get("readonly", false)
	if _bar: _bar.editable = not off
	for b: Button in _segments:
		b.disabled = off
	for s: SpinBox in _spins:
		s.editable = not off
	if _check: _check.disabled = off
	if _slider: _slider.editable = not off
	if _vanilla: _vanilla.disabled = off
	if _line: _line.editable = not off
	if _option: _option.disabled = off
	if _value_btn: _value_btn.disabled = off
	if _color: _color.disabled = off


func _add_spin(is_int: bool, axis: String = "") -> void:
	var s := SpinBox.new()
	s.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	s.allow_greater = true  # UF-1: min / max are the usual range, typing past them works; what cannot exist is refused below
	s.allow_lesser = true
	s.step = 1.0 if is_int else def.get("step", 0.01)
	# a SpinBox snaps relative to min_value: without a min the grid must still be anchored at 0 (origin step 4096 = cell corners)
	s.min_value = def.get("min", -floorf(1.0e9 / s.step) * s.step)
	s.max_value = def.get("max", floorf(1.0e9 / s.step) * s.step)
	s.rounded = is_int
	if def.has("unit"):
		s.suffix = unit_text(def)
	if axis != "":
		s.prefix = axis
	if axis != "":  # the x / y / z boxes share the row: no minimum width from the text box
		s.custom_minimum_size.x = 0
		s.get_line_edit().custom_minimum_size.x = 0
		s.get_line_edit().expand_to_text_length = false
	s.value_changed.connect(func(v: float) -> void:
		if _block:
			return
		if NumberLimits.impossible(def, v):
			_refuse(s, v)
			return
		if _slider:
			_slider.set_value_no_signal(v)
		if axis == "":
			_mark_guard(v)
		_emit(_read_spins()))
	_spins.append(s)
	add_child(s)


## A value that cannot exist: the box goes back to what it held, the row's red line says why.
func _refuse(s: SpinBox, v: float) -> void:
	var i := _spins.find(s)
	var back = _current
	if back is Vector2 or back is Vector3 or back is Array:
		back = back[i] if not (back is Vector2 and i > 1) else 0.0
	_block = true
	s.value = float(back) if (back is float or back is int) else NumberLimits.clamp_hard(def, v)
	_block = false
	error_changed.emit(str(NumberLimits.note(def, v)["text"]))


func _read_spins():
	match def["type"]:
		"int": return int(_spins[0].value)
		"float": return float(_spins[0].value)
		"vec2":
			return [_spins[0].value, _spins[1].value] if _array_mode else Vector2(_spins[0].value, _spins[1].value)
		"vec3":
			return [_spins[0].value, _spins[1].value, _spins[2].value] if _array_mode else Vector3(_spins[0].value, _spins[1].value, _spins[2].value)


func _color_out(c: Color):
	if _array_mode:
		return [snappedf(c.r, 0.0001), snappedf(c.g, 0.0001), snappedf(c.b, 0.0001)]
	return c


func _commit_line() -> void:
	if _block:
		return
	var v
	if _json_text:
		var r := JsonIn.try_parse(_line.text)
		if not r[0] or typeof(r[1]) != (TYPE_DICTIONARY if def["type"] == "dict" else TYPE_ARRAY):
			var msg := "Invalid JSON (%s): not applied" % ("an object" if def["type"] == "dict" else "an array")
			_line.modulate = EditorTheme.color("error").lightened(0.3)
			_line.tooltip_text = msg
			error_changed.emit(msg)
			return
		_line.modulate = Color.WHITE
		error_changed.emit("")
		v = r[1]
	elif def["type"] == "list":
		var items: Array = []
		for part in _line.text.split(",", false):
			var t := part.strip_edges()
			items.append(float(t) if def.get("item_type") in ["float", "int"] else t)
		v = items
	else:
		v = _line.text
	if v != _current:
		_emit(v)


func _emit(v) -> void:
	if not _block:
		_current = v
		edited.emit(v)


## UF-1: past the usual range: amber, with the reason in the tooltip (a value that cannot exist, from a file: red). Never refused here.
func _mark_guard(v) -> void:
	var n := NumberLimits.note(def, float(v))
	var level := str(n["level"])
	_spins[0].modulate = Color.WHITE if level == "" else EditorTheme.color("warn" if level == "warn" else "error").lightened(0.3)
	_spins[0].tooltip_text = str(n["text"])
	error_changed.emit(str(n["text"]) if level == "error" else "")
	_limit_note(float(v))


## Candidates for entity_ref: [{id,label}]. Call before set_value.
func set_ref_candidates(cands: Array) -> void:
	_block = true
	_ref_ids = [""]
	_option.clear()
	_option.add_item("(none)")
	for c: Dictionary in cands:
		_ref_ids.append(c["id"])
		_option.add_item(c["label"])
	_block = false


## What a widget shows for an optional value that has no default at all.
static func blank_for(type: String):
	match type:
		"int", "float":
			return 0
		"bool":
			return false
		"string":
			return ""
		"vec2":
			return Vector2.ZERO
		"vec3":
			return Vector3.ZERO
		"colour":
			return Color.WHITE
		"list":
			return []
		"dict":
			return {}
	return ""


## R3-k: hands a special widget the entity's other values (get(field)), when it wants them.
func set_lookup(get: Callable) -> void:
	if _custom != null and _custom.has_method("set_lookup"):
		_custom.call("set_lookup", get)


func set_value(v) -> void:
	_mixed = false
	if _custom != null:
		_current = v
		_custom.call("set_value", v)
		return
	if _table_mode:
		_current = v
		_table.set_points(v if v is Array else [])
		return
	if v == null and def["type"] != "enum":
		v = blank_for(def["type"])  # an optional value without a default: show an empty widget, not an error
	_block = true
	_current = v
	if def["type"] == "vec3" and (v is float or v is int):  # a uniform scale is stored as one number (`scale`): three equal boxes
		v = [v, v, v]
	_array_mode = v is Array
	match def["type"]:
		"bool": _check.set_pressed_no_signal(v)
		"int", "float":
			if _bar:
				_bar.set_value_no_signal(float(v))
				_limit_note(float(v))
			else:
				_spins[0].set_value_no_signal(v)
				if _slider:
					_slider.set_value_no_signal(v)
				_mark_guard(v)
		"vec2":
			var p := Document.xz(v)
			_spins[0].set_value_no_signal(p.x)
			_spins[1].set_value_no_signal(p.y)
		"vec3":
			var a := Vector3(v[0], v[1], v[2]) if v is Array else (v as Vector3)
			_spins[0].set_value_no_signal(a.x)
			_spins[1].set_value_no_signal(a.y)
			_spins[2].set_value_no_signal(a.z)
		"enum":
			var hit := -1
			for i in (def["options"] as Array).size():
				if Schemas.same(def["options"][i]["value"], v):
					hit = i
			if not _segments.is_empty():
				for i in _segments.size():
					(_segments[i] as Button).set_pressed_no_signal(i == hit)
			elif _value_btn != null:
				_show_value_button(v)
			else:
				_option.select(hit)
			if hit < 0 and v != null:
				push_warning("enum %s: value %s (%s) is not one of its options" % [def["name"], str(v), type_string(typeof(v))])
		"string": _line.text = str(v)
		"list", "dict":
			if _json_text:
				_line.text = JsonOut.flat(v)
				_line.modulate = Color.WHITE
				_line.tooltip_text = ""
				error_changed.emit("")
			else:
				var parts: PackedStringArray = []
				for it in v:
					parts.append(str(it))
				_line.text = ", ".join(parts)
		"colour": _color.color = Color(v[0], v[1], v[2]) if v is Array else (v as Color)
		"entity_ref":
			var idx := _ref_ids.find(v)
			_option.select(maxi(idx, 0))
	_block = false
