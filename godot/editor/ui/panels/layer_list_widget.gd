extends VBoxContainer
## UI-5: the `layer_list` widget of the Paint tools (plan §5.3; InspectorWidgets contract): the island's paint layers as rows (colour
## swatch, name, an eye that shows / hides its paint on the map), Add with a look, Duplicate, Delete. The value is the selected layer's
## id; picking a row emits it. Empty state: "No paint layers yet" with the look picker and Add. The def carries the feature's callbacks:
## `layers` () -> [{id, name, color, visible}], `looks` () -> [[key, label]], `add` (look) -> id, `duplicate` (id) -> id, `delete` (id),
## `set_visible` (id, on). Keys 1-9 pick the n-th layer (the tool's keys).

signal edited(value)

var def: Dictionary
var rows: VBoxContainer
var empty: Label
var look: OptionButton
var dup_btn: Button
var del_btn: Button
var _value := ""
var _buttons: Dictionary = {}  # layer id -> its row Button


func _init(p_def: Dictionary) -> void:
	def = p_def
	name = "layer_list"
	add_theme_constant_override("separation", 4)
	empty = Label.new()
	empty.text = "No paint layers yet: pick a look and Add one, then paint it on the island."
	empty.theme_type_variation = "DimLabel"
	empty.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	empty.custom_minimum_size.x = 120
	add_child(empty)
	rows = VBoxContainer.new()
	rows.add_theme_constant_override("separation", 0)
	add_child(rows)
	var add_row := HBoxContainer.new()
	add_child(add_row)
	look = OptionButton.new()
	look.fit_to_longest_item = false
	look.clip_text = true
	look.custom_minimum_size.x = 80
	look.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	look.tooltip_text = "The look of the new layer: biome looks follow the island's own palette, the others are fixed material mixes"
	for l: Array in _call("looks", []):
		look.add_item(str(l[1]))
		look.set_item_metadata(look.item_count - 1, l[0])
	add_row.add_child(look)
	var add := Button.new()
	add.text = "Add"
	add.icon = EditorIcons.icon("add", EditorIcons.SIZE_SMALL)
	add.tooltip_text = "Add a paint layer with this look (then paint it on the map)"
	add.pressed.connect(func() -> void:
		var id = _call("add", "", [str(look.get_item_metadata(look.selected))])
		if str(id) != "":
			_value = str(id)
			edited.emit(_value)
		refresh())
	add_row.add_child(add)
	var r2 := HBoxContainer.new()
	add_child(r2)
	dup_btn = _small("Duplicate", "duplicate", "A new layer with the same look and settings", func() -> void:
		var id = _call("duplicate", "", [_value])
		if str(id) != "":
			_value = str(id)
			edited.emit(_value)
		refresh())
	r2.add_child(dup_btn)
	del_btn = _small("Delete", "delete", "Delete the layer (its paint goes too; Ctrl+Z brings both back)", func() -> void:
		_call("delete", null, [_value])
		_value = ""
		edited.emit(_value)
		refresh())
	r2.add_child(del_btn)
	refresh()


func _small(text: String, icon: String, tip: String, cb: Callable) -> Button:
	var b := Button.new()
	b.text = text
	b.icon = EditorIcons.icon(icon, EditorIcons.SIZE_SMALL)
	b.theme_type_variation = "FlatButton"
	b.tooltip_text = tip
	b.pressed.connect(cb)
	return b


func _call(key: String, fallback, args: Array = []):
	var cb: Callable = def.get(key, Callable())
	return cb.callv(args) if cb.is_valid() else fallback


func set_value(v) -> void:
	_value = str(v) if v != null else ""
	refresh()


## Rebuilds the rows from the feature (a layer added / removed / renamed, undo).
func refresh() -> void:
	for c in rows.get_children():
		rows.remove_child(c)
		c.queue_free()
	_buttons = {}
	var list: Array = _call("layers", [])
	empty.visible = list.is_empty()
	var n := 0
	for l: Dictionary in list:
		n += 1
		var r := HBoxContainer.new()
		rows.add_child(r)
		var b := Button.new()
		b.toggle_mode = true
		b.theme_type_variation = "FlatButton"
		b.alignment = HORIZONTAL_ALIGNMENT_LEFT
		b.size_flags_horizontal = Control.SIZE_EXPAND_FILL
		b.clip_text = true
		b.text_overrun_behavior = TextServer.OVERRUN_TRIM_ELLIPSIS
		b.text = "%s%s" % ["%d  " % n if n <= 9 else "", l["name"]]
		b.tooltip_text = "%s (key %d)" % [l["name"], n] if n <= 9 else str(l["name"])
		var img := Image.create(14, 14, false, Image.FORMAT_RGBA8)
		img.fill(l["color"])
		b.icon = ImageTexture.create_from_image(img)
		b.button_pressed = l["id"] == _value
		var id: String = l["id"]
		b.pressed.connect(func() -> void:
			_value = id
			edited.emit(id)
			refresh())
		r.add_child(b)
		_buttons[id] = b
		var eye := Button.new()
		eye.theme_type_variation = "FlatButton"
		eye.toggle_mode = true
		eye.button_pressed = bool(l.get("visible", true))
		eye.icon = EditorIcons.icon("visible" if eye.button_pressed else "hidden", EditorIcons.SIZE_SMALL)
		eye.tooltip_text = "Show this layer's paint on the map (editor only)"
		eye.toggled.connect(func(on: bool) -> void:
			_call("set_visible", null, [id, on])
			eye.icon = EditorIcons.icon("visible" if on else "hidden", EditorIcons.SIZE_SMALL))
		r.add_child(eye)
	DialogReason.set_greyed(dup_btn, "Select a layer first" if _value == "" else "")
	DialogReason.set_greyed(del_btn, "Select a layer first" if _value == "" else "")


## The ids listed now, in order (tests).
func layer_ids() -> Array:
	return _buttons.keys()


func press(id: String) -> void:
	if _buttons.has(id):
		(_buttons[id] as Button).pressed.emit()
