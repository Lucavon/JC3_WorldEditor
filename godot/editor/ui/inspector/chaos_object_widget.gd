extends VBoxContainer
## R3-j (user 2026-10-29: "the Chaos object thing is literally a json object; it should be configurable fully via UI and have
## presets"): the `chaos_object` widget (InspectorWidgets contract) of a prop's `chaos` dict {type, amount, required}. A switch makes
## the prop a chaos object (or a plain prop again); the type is a value button opening the option picker over the chaos types
## (schema/options/chaos_types.json: readable names, vanilla points); Points shows the type's vanilla value until set (↺ resets it);
## Required; Presets… (an option picker: 36 entries) sets type + points in one edit. Every change is one edit (one undo step). Never a JSON row.
## R3-k (user 2026-10-29: "some chaos objects have multiple parts, e.g. the sphere tank having a platform, a base"): a preset of a type
## with a whole vanilla object (chaos_types.json `model`, measured by tools/re/r3_chaos_parts.py) also sets the prop's model to it, in
## the same undo step (`edited_props`); the line under the type says what the build places: the whole vanilla object (its base,
## debris, effects: objects_place "with": "chaos") or, for another model, what happens then, with a button back to the vanilla model.

signal edited(value)
signal edited_props(values: Dictionary)

var def: Dictionary
var on_switch: CheckButton
var body: VBoxContainer
var type_btn: Button
var type_name: Label
var type_detail: Label
var amount: SpinBox
var amount_reset: Button
var required: CheckBox
var presets: Button
var picker: OptionPicker
var whole: Label
var use_model: Button
var _value := {}
var _get := Callable()
var _block := false


func _init(p_def: Dictionary) -> void:
	def = p_def
	name = "chaos_object"
	size_flags_horizontal = Control.SIZE_EXPAND_FILL
	add_theme_constant_override("separation", 4)
	var top := HBoxContainer.new()
	add_child(top)
	on_switch = CheckButton.new()
	on_switch.name = "on"
	on_switch.text = "Counts for its settlement"
	on_switch.tooltip_text = "Destroying this prop counts towards the settlement around it"
	on_switch.toggled.connect(func(on: bool) -> void:
		if _block:
			return
		edited.emit({"type": "FUEL_TANK", "required": true} if on else {}))
	on_switch.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	top.add_child(on_switch)
	presets = Button.new()
	presets.name = "presets"
	presets.text = "Presets…"
	presets.tooltip_text = "A vanilla chaos object in one step: its model (the whole object: base, debris, effects), type and points"
	presets.pressed.connect(open_presets)
	top.add_child(presets)
	body = VBoxContainer.new()
	body.add_theme_constant_override("separation", 4)
	add_child(body)
	type_btn = Button.new()
	type_btn.name = "type"
	type_btn.custom_minimum_size = Vector2(60, 40)
	type_btn.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	type_btn.icon = EditorIcons.icon("arrow_down", EditorIcons.SIZE_SMALL, EditorTheme.color("dim"))
	type_btn.icon_alignment = HORIZONTAL_ALIGNMENT_RIGHT
	var tv := VBoxContainer.new()
	tv.mouse_filter = Control.MOUSE_FILTER_IGNORE
	tv.set_anchors_preset(Control.PRESET_FULL_RECT)
	tv.offset_left = 8
	tv.offset_right = -24
	tv.offset_top = 2
	tv.add_theme_constant_override("separation", -2)
	type_name = Label.new()
	type_name.mouse_filter = Control.MOUSE_FILTER_IGNORE
	type_name.clip_text = true
	tv.add_child(type_name)
	type_detail = Label.new()
	type_detail.theme_type_variation = "SmallLabel"
	type_detail.mouse_filter = Control.MOUSE_FILTER_IGNORE
	type_detail.clip_text = true
	type_detail.text_overrun_behavior = TextServer.OVERRUN_TRIM_ELLIPSIS
	tv.add_child(type_detail)
	type_btn.add_child(tv)
	type_btn.pressed.connect(open_picker)
	body.add_child(type_btn)
	var row := HBoxContainer.new()
	body.add_child(row)
	var al := Label.new()
	al.text = "Points"
	al.tooltip_text = "Chaos points the player gets for destroying it (unset: the type's vanilla points)"
	row.add_child(al)
	amount = SpinBox.new()
	amount.name = "amount"
	amount.min_value = 0
	amount.max_value = 100000
	amount.step = 50
	NumberGuard.spin(amount, 0, 100000)
	amount.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	amount.value_changed.connect(func(v: float) -> void:
		if _block:
			return
		var nv := _value.duplicate()
		nv["amount"] = int(v)
		edited.emit(nv))
	row.add_child(amount)
	amount_reset = Button.new()
	amount_reset.text = "↺"
	amount_reset.flat = true
	amount_reset.tooltip_text = "Back to the type's vanilla points"
	amount_reset.pressed.connect(func() -> void:
		var nv := _value.duplicate()
		nv.erase("amount")
		edited.emit(nv))
	row.add_child(amount_reset)
	required = CheckBox.new()
	required.name = "required"
	required.text = "Required to liberate"
	required.tooltip_text = "The settlement is liberated when every required chaos object is destroyed"
	required.toggled.connect(func(on: bool) -> void:
		if _block:
			return
		var nv := _value.duplicate()
		nv["required"] = on
		edited.emit(nv))
	body.add_child(required)
	whole = Label.new()
	whole.name = "whole"
	whole.theme_type_variation = "SmallLabel"
	whole.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	whole.custom_minimum_size.x = 120
	body.add_child(whole)
	use_model = Button.new()
	use_model.name = "use_model"
	use_model.theme_type_variation = "FlatButton"
	use_model.pressed.connect(func() -> void:
		var o := _option(str(_value.get("type", "FUEL_TANK")))
		if o.has("model"):
			edited_props.emit({"asset": str(o["model"])}))
	body.add_child(use_model)


## The preset list for the option picker (R3-k): the whole vanilla objects first (they set the model too), then the types with
## points only; value = the index into the type options.
func preset_options() -> Array:
	var opts := _options()
	var out: Array = []
	for i in opts.size():
		var o: Dictionary = opts[i]
		var whole_obj := o.has("model")
		out.append({"value": i, "label": str(o["label"]),
			"group": "Whole vanilla objects (sets the model)" if whole_obj else "Type and points only (keeps the model)",
			"detail": ("%d parts · about %d m across · %s points · %d in the game" % [int(o["parts"]), int(o["size_m"]), _fmt(int(o.get("amount", 0))), int(o.get("vanilla_count", 0))])
				if whole_obj else "%s points" % _fmt(int(o.get("amount", 0))),
			"keywords": o.get("keywords", [])})
	out.sort_custom(func(a: Dictionary, b: Dictionary) -> bool: return [str(a["group"]).begins_with("Type"), str(a["label"])] < [str(b["group"]).begins_with("Type"), str(b["label"])])
	return out


func open_presets() -> OptionPicker:
	if picker != null and is_instance_valid(picker):
		picker.queue_free()
	picker = OptionPicker.new()
	add_child(picker)
	picker.setup(preset_options(), null, "Chaos object presets", false, "chaos_preset")
	picker.chosen.connect(func(i) -> void:
		if i != null:
			apply_preset(int(i)))
	picker.open_beside(presets)
	return picker


## Presets › <type>: type and vanilla points; a type with a whole vanilla object also sets the prop's model (one undo step).
func apply_preset(i: int) -> void:
	var o: Dictionary = _options()[i]
	var c := {"type": o["value"], "amount": int(o.get("amount", 0)), "required": bool(_value.get("required", true))}
	if o.has("model"):
		edited_props.emit({"asset": str(o["model"]), "chaos": c})
	else:
		edited.emit(c)


func set_lookup(get: Callable) -> void:
	_get = get
	_show_whole()


## What the build places for the current type and model (R3-k).
func _show_whole() -> void:
	if whole == null or _value.is_empty():
		return
	var o := _option(str(_value.get("type", "FUEL_TANK")))
	var asset = _get.call("asset") if _get.is_valid() else null
	var label := str(o.get("label", _value.get("type", ""))).to_lower()
	use_model.visible = false
	if not o.has("model"):
		whole.text = "No whole vanilla %s is known: the build places this model with its own prefab." % label
	elif str(asset) == str(o["model"]):
		whole.text = "The build places the whole vanilla %s: its base, debris and effects (%d parts, about %d m across)." % [label, int(o["parts"]), int(o["size_m"])]
	else:
		whole.text = "Another model: the build places the whole vanilla %s only if this model is part of one, else the model with its own prefab." % label
		use_model.text = "Use the vanilla %s model" % label
		use_model.tooltip_text = str(o["model"])
		use_model.visible = true


func _options() -> Array:
	return def.get("options", []) if def.get("options") is Array else []


func _option(t: String) -> Dictionary:
	for o: Dictionary in _options():
		if str(o["value"]) == t:
			return o
	return {}


static func _fmt(n: int) -> String:
	var s := str(n)
	return s if n < 1000 else "%s,%s" % [s.substr(0, s.length() - 3), s.substr(s.length() - 3)]


func set_value(v) -> void:
	_block = true
	_value = (v as Dictionary).duplicate() if v is Dictionary else {}
	var on := not _value.is_empty()
	on_switch.set_pressed_no_signal(on)
	body.visible = on
	if on:
		var t := str(_value.get("type", "FUEL_TANK"))
		var o := _option(t)
		type_name.text = str(o.get("label", t))
		type_detail.text = str(o.get("detail", t))
		type_btn.tooltip_text = "%s\n%s\nClick to choose the type" % [type_name.text, type_detail.text]
		var vanilla := int(o.get("amount", 0))
		amount.set_value_no_signal(float(_value.get("amount", vanilla)))
		amount.modulate.a = 1.0 if _value.has("amount") else 0.6  # the vanilla value, greyed until set
		amount_reset.visible = _value.has("amount")
		required.set_pressed_no_signal(bool(_value.get("required", true)))
		_show_whole()
	_block = false


func set_enabled(on: bool) -> void:
	DialogReason.set_greyed(on_switch, "" if on else DialogReason.READ_ONLY)
	DialogReason.set_greyed(presets, "" if on else DialogReason.READ_ONLY)
	DialogReason.set_greyed(type_btn, "" if on else DialogReason.READ_ONLY)
	amount.editable = on
	DialogReason.set_greyed(required, "" if on else DialogReason.READ_ONLY)
	DialogReason.set_greyed(use_model, "" if on else DialogReason.READ_ONLY)


func open_picker() -> OptionPicker:
	if picker != null and is_instance_valid(picker):
		picker.queue_free()
	picker = OptionPicker.new()
	add_child(picker)
	picker.setup(_options(), str(_value.get("type", "FUEL_TANK")), "Chaos object type", false, "chaos_type")
	picker.chosen.connect(func(t) -> void:
		var nv := _value.duplicate()
		nv["type"] = t
		nv.erase("amount")  # the new type's vanilla points (a set value would belong to the old type)
		edited.emit(nv))
	picker.open_beside(type_btn)
	return picker
