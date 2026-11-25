extends VBoxContainer
## R3-i (plan §R3.5, guidelines §4b "Lists of references are chips with a picker"): the `event_list` widget (InspectorWidgets
## contract) of an event list (CRegion / CProvince on_enter_event …): one full-width chip per event (its readable name: who fires it in
## vanilla; a risk badge on vanilla targets; × removes it), "+ Add event" opens the option picker over the vanilla event index
## (EventTargets), and "Edit as text" shows the raw 'AAAAAAAA:b' ids for an id the index does not know. One edit per change.

signal edited(value)

var def: Dictionary
var chips: VBoxContainer
var add_btn: Button
var raw: LineEdit
var raw_toggle: Button
var picker: OptionPicker
var _value: Array = []
var _enabled := true


func _init(p_def: Dictionary) -> void:
	def = p_def
	name = "event_list"
	size_flags_horizontal = Control.SIZE_EXPAND_FILL
	add_theme_constant_override("separation", 3)
	chips = VBoxContainer.new()
	chips.add_theme_constant_override("separation", 3)
	add_child(chips)
	var row := HBoxContainer.new()
	add_child(row)
	add_btn = Button.new()
	add_btn.name = "add_event"
	add_btn.text = "+ Add event"
	add_btn.theme_type_variation = "FlatButton"
	add_btn.tooltip_text = "Pick an event target (the vanilla ones are listed by who fires them in the game)"
	add_btn.pressed.connect(open_picker)
	row.add_child(add_btn)
	raw_toggle = Button.new()
	raw_toggle.name = "edit_text"
	raw_toggle.text = "Edit as text"
	raw_toggle.toggle_mode = true
	raw_toggle.theme_type_variation = "FlatButton"
	raw_toggle.tooltip_text = "The raw ids 'AAAAAAAA:b' (hex : decimal), comma separated: for a target the list does not know"
	raw_toggle.toggled.connect(func(on: bool) -> void: raw.visible = on)
	row.add_child(raw_toggle)
	raw = LineEdit.new()
	raw.visible = false
	raw.placeholder_text = "AAAAAAAA:b, …"
	raw.text_submitted.connect(func(_t: String) -> void: _commit_raw())
	raw.focus_exited.connect(_commit_raw)
	add_child(raw)


func set_value(v) -> void:
	_value = (v as Array).duplicate() if v is Array else []
	for c in chips.get_children():
		chips.remove_child(c)
		c.queue_free()
	for i in _value.size():
		chips.add_child(_chip(i, str(_value[i])))
	raw.text = ", ".join(PackedStringArray(_value.map(func(x) -> String: return str(x))))
	if _value.is_empty():
		var none := Label.new()
		none.theme_type_variation = "DimLabel"
		none.text = "No events"
		chips.add_child(none)


func set_enabled(on: bool) -> void:
	_enabled = on
	DialogReason.set_greyed(add_btn, "" if on else DialogReason.READ_ONLY)
	raw.editable = on


func _chip(i: int, id: String) -> Control:
	var pc := PanelContainer.new()
	pc.name = "chip_%d" % i
	var risky := not EventTargets.row(id).is_empty()
	pc.add_theme_stylebox_override("panel", EditorTheme.box(EditorTheme.color("panel"), EditorTheme.color("warn") if risky else EditorTheme.color("border"), EditorTheme.RADIUS, 6.0, 2.0))
	var h := HBoxContainer.new()
	pc.add_child(h)
	if risky:
		var badge := ProblemMarks.icon_rect("warning")
		badge.tooltip_text = "A vanilla event: it may start or change a mission"
		h.add_child(badge)
	var l := Label.new()
	l.text = EventTargets.label_of(id)
	l.clip_text = true
	l.text_overrun_behavior = TextServer.OVERRUN_TRIM_ELLIPSIS
	l.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	l.tooltip_text = "%s\n%s" % [l.text, id]
	l.mouse_filter = Control.MOUSE_FILTER_PASS
	h.add_child(l)
	var x := Button.new()
	x.name = "remove"
	x.text = "×"
	x.theme_type_variation = "FlatButton"
	x.tooltip_text = "Remove this event"
	DialogReason.set_greyed(x, "" if _enabled else DialogReason.READ_ONLY)
	x.pressed.connect(func() -> void:
		var nv := _value.duplicate()
		nv.remove_at(i)
		edited.emit(nv))
	h.add_child(x)
	return pc


func open_picker() -> OptionPicker:
	if picker != null and is_instance_valid(picker):
		picker.queue_free()
	picker = OptionPicker.new()
	add_child(picker)
	var opts := EventTargets.options()
	picker.setup(opts, null, "Add event · %s" % Schemas.label_of(def), false, "events")
	picker.search.placeholder_text = "Search %d vanilla event targets (by who fires them)" % opts.size() if not opts.is_empty() else "No event index: run python tools/editor/event_targets.py"
	picker.chosen.connect(func(v) -> void:
		if v != null and not _value.has(v):
			edited.emit(_value + [v]))
	picker.open_beside(add_btn)
	return picker


func _commit_raw() -> void:
	var ids: Array = []
	for part: String in raw.text.split(",", false):
		if part.strip_edges() != "":
			ids.append(part.strip_edges())
	if str(ids) != str(_value):
		edited.emit(ids)
