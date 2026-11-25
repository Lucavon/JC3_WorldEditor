class_name GroundPaletteWidget
extends VBoxContainer
## Gap 5 of build/reports/stamp-gap-research.md (brush-design §4.2 "palette editor"): the `ground_palette` widget (InspectorWidgets contract) of a layer's `terrain.palette`,
## {surface class: material | [material, ...] | [[material, weight], ...]}. One row per surface class of the island (sea floor, beach, flat ground ... road strips): the
## ground materials it uses as named chips with a weight and a x, "+ Add" opens the material picker (519 vanilla materials, search, groups), "Use the default" takes the
## class out of the table so the generator's own choice applies again. Every change is one edit and emits the whole dictionary; classes the form does not know stay as they are.
## Climate zones (terrain.climate) have their own palettes; this is the layer's one. No colour swatches: the game's materials have no trustworthy colour in our data
## (docs/water-colour.md: a material's table colour is not its look), so each chip carries the material's name, group and number instead.

signal edited(value)
signal next_step

const CLASSES := [
	["flat", "Flat ground", "Gentle ground below the slope limit"], ["mid", "Slopes", "Ground between flat and rock"], ["rock", "Rock faces", "Steep ground"],
	["forest", "Forest floor", "Ground under the trees (the species also follow it)"], ["beach", "Beach", "The sand band at the waterline"], ["shore", "Shore", "Just above the beach"],
	["shore2", "Wet shore", "The band between the shore and the water"], ["gravel", "Gravel", "Gravel patches and river beds"], ["sea", "Sea floor", "Under the water"],
	["yard", "Yards", "The ground round buildings"], ["pad", "Pads", "The levelled ground of a pad"], ["road", "Road strips", "The strip under a road"],
]

var def: Dictionary
var rows: VBoxContainer
var picker: OptionPicker
var head: Label
var _value := {}
var _enabled := true
var _labels := {}  ## material id -> readable name
var _groups := {}  ## material id -> group
var _edit_key := ""


func _init(p_def: Dictionary) -> void:
	def = p_def
	name = "ground_palette"
	size_flags_horizontal = Control.SIZE_EXPAND_FILL
	add_theme_constant_override("separation", 4)
	for o in def.get("options", []):
		_labels[int(o["value"])] = str(o.get("label", o["value"]))
		_groups[int(o["value"])] = str(o.get("group", ""))
	head = Label.new()
	head.name = "summary"
	head.theme_type_variation = "SmallLabel"
	head.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	add_child(head)
	rows = VBoxContainer.new()
	rows.name = "rows"
	rows.add_theme_constant_override("separation", 6)
	add_child(rows)


func set_value(v) -> void:
	_value = (v as Dictionary).duplicate(true) if v is Dictionary else {}
	_rebuild()


func set_enabled(on: bool) -> void:
	_enabled = on
	_rebuild()


## The rows of one class as [[material, weight], ...]: the three stored forms (a number, a list of numbers, a list of pairs) read the same way.
static func rows_of(v) -> Array:
	if v == null:
		return []
	if not v is Array:
		return [[int(v), 1.0]]
	var out: Array = []
	for e in v:
		out.append([int(e[0]), float(e[1]) if (e as Array).size() > 1 else 1.0] if e is Array else [int(e), 1.0])
	return out


## How many classes the table customises (a class with at least one material).
func customised() -> int:
	var n := 0
	for c: Array in CLASSES:
		if not rows_of(_value.get(c[0])).is_empty():
			n += 1
	return n


func material_label(id: int) -> String:
	return str(_labels.get(id, "Material %d" % id))


func _edit_class(cls: String, key: String, change: Callable) -> void:
	var nv := _value.duplicate(true)
	var list := rows_of(nv.get(cls))
	change.call(list)
	if list.is_empty():
		nv.erase(cls)
	else:
		nv[cls] = list
	if key == "" or key != _edit_key:
		next_step.emit()
	_edit_key = key
	edited.emit(nv)


func add_material(cls: String, id: int) -> void:
	_edit_class(cls, "", func(list: Array) -> void:
		for e: Array in list:
			if int(e[0]) == id:
				return
		list.append([id, 1.0 if list.is_empty() else 0.25]))


func remove_material(cls: String, id: int) -> void:
	_edit_class(cls, "", func(list: Array) -> void:
		for i in range(list.size() - 1, -1, -1):
			if int(list[i][0]) == id:
				list.remove_at(i))


func set_weight(cls: String, id: int, w: float) -> void:
	_edit_class(cls, "%s|%d" % [cls, id], func(list: Array) -> void:
		for e: Array in list:
			if int(e[0]) == id:
				e[1] = w)


## Takes the class out of the table: the generator's own choice applies again.
func use_default(cls: String) -> void:
	_edit_class(cls, "", func(list: Array) -> void: list.clear())


func _rebuild() -> void:
	for c in rows.get_children():
		rows.remove_child(c)
		c.queue_free()
	var n := customised()
	head.text = "The generator's own materials are used everywhere." if n == 0 else "%d of %d surfaces use your materials; the others use the generator's." % [n, CLASSES.size()]
	for c: Array in CLASSES:
		rows.add_child(_class_row(str(c[0]), str(c[1]), str(c[2]), rows_of(_value.get(c[0]))))


func _class_row(cls: String, title: String, help: String, list: Array) -> Control:
	var col := VBoxContainer.new()
	col.name = "class_" + cls
	col.add_theme_constant_override("separation", 1)
	var h := HFlowContainer.new()
	h.name = "head"
	var lab := Label.new()
	lab.text = title
	lab.tooltip_text = help
	lab.mouse_filter = Control.MOUSE_FILTER_STOP
	lab.custom_minimum_size.x = 120
	h.add_child(lab)
	if list.is_empty():
		var d := Label.new()
		d.name = "default"
		d.text = "the generator's choice"
		d.theme_type_variation = "DimLabel"
		h.add_child(d)
	var add := Button.new()
	add.name = "add"
	add.text = "+ Add"
	add.flat = true
	DialogReason.set_greyed(add, "" if _enabled else DialogReason.READ_ONLY)
	add.tooltip_text = "Add a ground material to this surface"
	add.pressed.connect(open_picker.bind(cls, add))
	h.add_child(add)
	if not list.is_empty():
		var reset := Button.new()
		reset.name = "reset"
		reset.text = "Use the default"
		reset.flat = true
		DialogReason.set_greyed(reset, "" if _enabled else DialogReason.READ_ONLY)
		reset.tooltip_text = "Take this surface out of the table: the generator's own materials apply again"
		reset.pressed.connect(use_default.bind(cls))
		h.add_child(reset)
	col.add_child(h)
	for e: Array in list:
		var id := int(e[0])
		var row := HBoxContainer.new()
		row.name = "material_%d" % id
		var ml := Label.new()
		ml.text = material_label(id)
		ml.tooltip_text = "%s\n%s\nMaterial %d" % [ml.text, str(_groups.get(id, "")), id]
		ml.mouse_filter = Control.MOUSE_FILTER_STOP
		ml.size_flags_horizontal = Control.SIZE_EXPAND_FILL
		ml.clip_text = true
		ml.text_overrun_behavior = TextServer.OVERRUN_TRIM_ELLIPSIS
		row.add_child(ml)
		var sb := SpinBox.new()
		sb.name = "weight"
		sb.min_value = 0.0
		sb.max_value = 1.0
		sb.step = 0.05
		sb.value = float(e[1])
		sb.custom_minimum_size.x = 76
		NumberGuard.spin(sb, 0.0, 1.0, "shares are divided by their sum, so this only makes it more common")
		sb.editable = _enabled
		sb.tooltip_text = "This material's share among the ones of this surface"
		sb.value_changed.connect(func(x: float) -> void: set_weight(cls, id, snappedf(x, 0.001)))
		row.add_child(sb)
		var rm := Button.new()
		rm.name = "remove"
		rm.text = "×"
		rm.flat = true
		DialogReason.set_greyed(rm, "" if _enabled else DialogReason.READ_ONLY)
		rm.tooltip_text = "Take this material out"
		rm.pressed.connect(remove_material.bind(cls, id))
		row.add_child(rm)
		col.add_child(row)
	return col


func open_picker(cls: String, anchor: Control) -> OptionPicker:
	if picker != null and is_instance_valid(picker):
		picker.queue_free()
	picker = OptionPicker.new()
	add_child(picker)
	picker.setup(def.get("options", []), null, "Ground material", false, "ground.material")
	picker.chosen.connect(func(v) -> void: add_material(cls, int(v)))
	picker.open_beside(anchor)
	return picker
