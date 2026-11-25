extends VBoxContainer
## R3 leftover (handoff 2026-10-30: "edit.values still a JSON row"): the `property_values` widget (InspectorWidgets contract) of a vanilla
## edit's {property: value} dict (objects_place / base_edit "set": property = its name or its hash 0x%08X). One row per property:
## its name, what to write (keep the property's own type, a typed value, raw bytes, or remove it) and the value as text (numbers,
## "x, y, z" for vectors and lists); × drops the row; "Add a property" adds an empty one. Stored exactly as the builder reads it:
## a plain value keeps the type, {"type": t, "value": v} a typed one, {"type": t, "hex": h} raw bytes, null removes the property.

signal edited(value)

const KEEP := 0  ## the "what" ids: 0 keep the type, 99 remove, else the RTPC type (an OptionButton id must not be -1)
const REMOVE := 99
const TYPES := [[KEEP, "Keep type"], [1, "Whole number"], [2, "Number"], [3, "Text"], [4, "Vector 2"], [5, "Vector 3"], [6, "Vector 4"],
	[8, "Matrix 4x4"], [9, "Whole numbers list"], [10, "Numbers list"], [13, "Object id"], [14, "Event pairs"], [11, "Raw bytes (hex)"], [REMOVE, "Remove"]]

var def: Dictionary
var rows: VBoxContainer
var add_btn: Button
var empty: Label
var _value := {}
var _block := false


func _init(p_def: Dictionary) -> void:
	def = p_def
	name = "property_values"
	size_flags_horizontal = Control.SIZE_EXPAND_FILL
	add_theme_constant_override("separation", 4)
	empty = Label.new()
	empty.name = "empty"
	empty.theme_type_variation = "SmallLabel"
	empty.text = "No property changed yet"
	add_child(empty)
	rows = VBoxContainer.new()
	rows.name = "rows"
	rows.add_theme_constant_override("separation", 2)
	add_child(rows)
	add_btn = Button.new()
	add_btn.name = "add"
	add_btn.text = "Add a property"
	add_btn.tooltip_text = "Change, add or remove one property of the vanilla object (by its name, e.g. name, or its hash 0x1234ABCD)"
	add_btn.pressed.connect(add_property)
	add_child(add_btn)


func set_value(v) -> void:
	_value = (v as Dictionary).duplicate() if v is Dictionary else {}
	_rebuild()


func set_enabled(on: bool) -> void:
	DialogReason.set_greyed(add_btn, "" if on else DialogReason.READ_ONLY)
	for c: Control in rows.find_children("*", "Control", true, false):
		if c is BaseButton:
			DialogReason.set_greyed((c as BaseButton), "" if on else DialogReason.READ_ONLY)
		elif c is LineEdit:
			(c as LineEdit).editable = on


## A new row with a free name (property, property_2, …), keeping its type, value 0.
func add_property() -> void:
	var k := "property"
	var i := 2
	while _value.has(k):
		k = "property_%d" % i
		i += 1
	var nv := _value.duplicate()
	nv[k] = 0
	edited.emit(nv)


## (what, text) of a stored value: what = KEEP / REMOVE / an RTPC type.
static func decode(v: Variant) -> Array:
	if v == null:
		return [REMOVE, ""]
	if v is Dictionary and (v as Dictionary).has("type"):
		var d := v as Dictionary
		if d.has("hex"):
			return [int(d["type"]), str(d["hex"])]
		return [int(d["type"]), _text(d.get("value"))]
	return [KEEP, _text(v)]


## The stored value of (what, text); the text is read as numbers / a list where the type needs one.
static func encode(what: int, text: String) -> Variant:
	if what == REMOVE:
		return null
	if what == 11:
		return {"type": 11, "hex": text.replace(" ", "")}
	var v: Variant = _parse(text, what)
	return v if what == KEEP else {"type": what, "value": v}


static func _text(v: Variant) -> String:
	if v is Array:
		return ", ".join(PackedStringArray((v as Array).map(func(x) -> String: return _text(x))))
	if v is float and is_equal_approx(v, roundf(v)):
		return str(int(v))
	return str(v)


static func _parse(text: String, what: int) -> Variant:
	var t := text.strip_edges()
	if what == 3:
		return t
	if what in [4, 5, 6, 8, 9, 10, 14] or (what == KEEP and t.contains(",")):
		var out: Array = []
		for part: String in t.split(",", false):
			out.append(_num(part.strip_edges(), what in [9, 14]))
		return out
	if what in [1, 2] or (what == KEEP and t.is_valid_float()):
		return _num(t, what == 1)
	return t  # KEEP with text, 13 object id (a name or 0x hex): as typed


static func _num(t: String, whole: bool) -> Variant:
	if t.begins_with("0x") and t.substr(2).is_valid_hex_number():
		return t  # a hex word stays text (the writer reads 0x… itself)
	if whole and t.is_valid_int():
		return int(t)
	return float(t) if t.is_valid_float() else t


func _commit_row(old_key: String, key_edit: LineEdit, what_btn: OptionButton, val_edit: LineEdit) -> void:
	if _block:
		return
	var k := key_edit.text.strip_edges()
	if k == "":
		k = old_key
	var nv := {}
	for kk: String in _value:  # keep the order; a renamed key takes the old one's place
		if kk == old_key:
			nv[k] = encode(what_btn.get_selected_id(), val_edit.text)
		elif kk != k:
			nv[kk] = _value[kk]
	if not Schemas.same(nv, _value):
		edited.emit(nv)


func _rebuild() -> void:
	_block = true
	for c in rows.get_children():
		rows.remove_child(c)
		c.queue_free()
	for k: String in _value:
		rows.add_child(_row(k, _value[k]))
	empty.visible = _value.is_empty()
	_block = false


func _row(key: String, v: Variant) -> Control:
	var dv := decode(v)
	var row := HBoxContainer.new()
	row.name = "prop_" + key.validate_node_name()
	var ke := LineEdit.new()
	ke.name = "key"
	ke.text = key
	ke.placeholder_text = "name or 0x hash"
	ke.tooltip_text = "The property: its name (hashed, e.g. name, filename) or its hash 0x%08X"
	ke.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	ke.size_flags_stretch_ratio = 1.0
	ke.custom_minimum_size.x = 64
	row.add_child(ke)
	var wb := OptionButton.new()
	wb.name = "what"
	for t: Array in TYPES:
		wb.add_item(str(t[1]), int(t[0]))
	wb.select(wb.get_item_index(int(dv[0])) if wb.get_item_index(int(dv[0])) >= 0 else 0)
	wb.tooltip_text = "What to write: keep the property's own type, a value of a given type (a new property needs one), raw bytes, or remove it"
	wb.fit_to_longest_item = false  # (the longest type name would push the row out of the Inspector)
	wb.clip_text = true
	wb.custom_minimum_size.x = 92
	row.add_child(wb)
	var ve := LineEdit.new()
	ve.name = "value"
	ve.text = str(dv[1])
	ve.placeholder_text = "value (x, y, z for vectors)"
	ve.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	ve.size_flags_stretch_ratio = 1.2
	ve.custom_minimum_size.x = 56
	ve.visible = int(dv[0]) != REMOVE
	row.add_child(ve)
	var commit := func() -> void: _commit_row(key, ke, wb, ve)
	ke.text_submitted.connect(func(_t: String) -> void: commit.call())
	ke.focus_exited.connect(commit)
	ve.text_submitted.connect(func(_t: String) -> void: commit.call())
	ve.focus_exited.connect(commit)
	wb.item_selected.connect(func(_i: int) -> void: commit.call())
	var rm := Button.new()
	rm.name = "remove"
	rm.text = "×"
	rm.flat = true
	rm.tooltip_text = "Drop this row (the vanilla value stays)"
	rm.pressed.connect(func() -> void:
		var nv := _value.duplicate()
		nv.erase(key)
		edited.emit(nv))
	row.add_child(rm)
	return row
