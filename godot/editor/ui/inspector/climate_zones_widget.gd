extends VBoxContainer
## CZ2e (docs/work-plans/europe-biomes.md, format docs/terrain.md "Climate zones"): the `climate_zones` widget (InspectorWidgets contract) of a layer's
## `terrain.climate`: the zone raster's folder and one foldable row per zone (colour, name, a line saying what is set). An open zone shows its trees, its limits
## (a check box = this zone's own value, unchecked = the layer's) and its ground materials per surface class as chips with a picker. Every change is one edit, and
## keys the form does not show stay as they are. A layer without zones offers "Use the default zones" (schema/options/climate_default.json).

signal edited(value)
signal next_step  ## the next edit is an undo step of its own: undo goes field by field, while scrubbing one spinner stays one step

const DEFAULTS := "tools/editor/schema/options/climate_default.json"
const CLASSES := [
	["flat", "Flat ground"], ["mid", "Slopes"], ["rock", "Rock faces"], ["forest", "Forest floor"], ["beach", "Sea beach"], ["shore", "Shore"],
	["shore2", "Wet shore"], ["gravel", "Gravel"], ["bank", "Lake and river banks"],
	["bed", "Lake and river beds"],
]
const TREES := [["", "From the forest materials"], ["oak", "Broadleaf"], ["evergreen", "Evergreen"], ["snow", "Snow pines"], ["dead", "Dead trees"], ["none", "No trees"]]
## [key, label, max, help]
const NUMBERS := [
	["canopy", "Forest share", 1.0, "How much of the land under the treeline is forest"],
	["tree_density", "Tree density", 3.0, "Times the layer's density of the baked trees"],
	["open_trees", "Trees in the open", 3.0, "Times the trees outside the forest: hillside groups and single trees"],
]

var def: Dictionary
var raster_edit: LineEdit
var rows: VBoxContainer
var empty: VBoxContainer
var picker: OptionPicker
var _value := {}
var _open := {}  ## zone -> true: stays open across edits
var _enabled := true
var _labels := {}  ## material id -> readable name
var _edit_key := ""  ## the field the last edit changed


func _init(p_def: Dictionary) -> void:
	def = p_def
	name = "climate_zones"
	size_flags_horizontal = Control.SIZE_EXPAND_FILL
	add_theme_constant_override("separation", 4)
	for o in def.get("options", []):
		_labels[int(o["value"])] = str(o.get("label", o["value"]))
	empty = VBoxContainer.new()
	empty.name = "empty"
	var note := Label.new()
	note.theme_type_variation = "SmallLabel"
	note.text = "No climate zones: the whole layer uses one set of materials and trees"
	note.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	empty.add_child(note)
	var use := Button.new()
	use.name = "use_defaults"
	use.text = "Use the default zones"
	use.tooltip_text = "Fill in the eight zones with the materials and trees chosen for Europe. You can change every one of them afterwards"
	use.pressed.connect(use_defaults)
	empty.add_child(use)
	add_child(empty)
	var r := HBoxContainer.new()
	r.name = "raster_row"
	var lab := Label.new()
	lab.text = "Zone map"
	lab.tooltip_text = "The folder tools/re/earth_climate.py wrote: which zone each place on the map belongs to"
	lab.mouse_filter = Control.MOUSE_FILTER_STOP
	r.add_child(lab)
	raster_edit = LineEdit.new()
	raster_edit.name = "raster"
	raster_edit.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	raster_edit.placeholder_text = "build/earth/europe65/climate"
	raster_edit.text_submitted.connect(func(t: String) -> void: set_raster(t))
	raster_edit.focus_exited.connect(func() -> void: set_raster(raster_edit.text))
	r.add_child(raster_edit)
	add_child(r)
	rows = VBoxContainer.new()
	rows.name = "rows"
	rows.add_theme_constant_override("separation", 2)
	add_child(rows)


func set_value(v) -> void:
	_value = (v as Dictionary).duplicate(true) if v is Dictionary else {}
	_rebuild()


func set_enabled(on: bool) -> void:
	_enabled = on
	raster_edit.editable = on
	_rebuild()


func _zones() -> Dictionary:
	return _value.get("zones", {}) if _value.get("zones") is Dictionary else {}


func zone_of(zone: String) -> Dictionary:
	return _zones().get(zone, {}) if _zones().get(zone) is Dictionary else {}


## `key` = the field: repeated edits of one field are one undo step. "" = always a step of its own.
func _emit(nv: Dictionary, key: String) -> void:
	if key == "" or key != _edit_key:
		next_step.emit()
	_edit_key = key
	edited.emit(nv)


## Applies `change` to a copy of the zone's dictionary and emits the whole value. An emptied zone leaves the table.
func _edit_zone(zone: String, key: String, change: Callable) -> void:
	var nv := _value.duplicate(true)
	if not nv.get("zones") is Dictionary:
		nv["zones"] = {}
	var z: Dictionary = nv["zones"].get(zone, {}) if nv["zones"].get(zone) is Dictionary else {}
	change.call(z)
	if z.is_empty():
		nv["zones"].erase(zone)
	else:
		nv["zones"][zone] = z
	_emit(nv, key)


func use_defaults() -> void:
	var d = JSON.parse_string(FileAccess.get_file_as_string(Paths.workspace().path_join(DEFAULTS)))
	if d is Dictionary:
		_emit(d, "")


func set_raster(path: String) -> void:
	if path == str(_value.get("raster", "")) or (path == "" and _value.is_empty()):
		return
	var nv := _value.duplicate(true)
	nv["raster"] = path
	_emit(nv, "")


func set_trees(zone: String, species: String) -> void:
	_edit_zone(zone, "%s|trees" % zone, func(z: Dictionary) -> void:
		if species == "":
			z.erase("trees")
		elif species == "none":
			z["trees"] = "none"
		else:
			z["trees"] = {"species": species})


## null = the layer's own value.
func set_number(zone: String, key: String, v) -> void:
	_edit_zone(zone, "%s|%s" % [zone, key], func(z: Dictionary) -> void:
		if v == null:
			z.erase(key)
		else:
			z[key] = v)


## `key`: "treeline", or "forest" / "open" under `lowland`. null = the layer's own value.
func set_pair(zone: String, key: String, v) -> void:
	_edit_zone(zone, "%s|%s" % [zone, key], func(z: Dictionary) -> void:
		if key == "treeline":
			if v == null:
				z.erase("treeline")
			else:
				z["treeline"] = v
			return
		var low: Dictionary = z.get("lowland", {}) if z.get("lowland") is Dictionary else {}
		if v == null:
			low.erase(key)
		else:
			low[key] = v
		if low.is_empty():
			z.erase("lowland")
		else:
			z["lowland"] = low)


func set_canopy_colour(zone: String, c) -> void:
	_edit_zone(zone, "%s|canopy_rgb" % zone, func(z: Dictionary) -> void:
		if c == null:
			z.erase("canopy_rgb")
		else:
			z["canopy_rgb"] = [(c as Color).r8, (c as Color).g8, (c as Color).b8])


## A palette value in any of its forms (id | [id, ...] | [[id, weight(, rgb)], ...]) as [[id, weight(, rgb)], ...].
static func palette_rows(v) -> Array:
	if v == null:
		return []
	if not v is Array:
		return [[int(v), 1.0]]
	var out: Array = []
	for e in v:
		out.append(e.duplicate() if e is Array else [int(e), 1.0])
	return out


func _edit_palette(zone: String, cls: String, key: String, change: Callable) -> void:
	_edit_zone(zone, key, func(z: Dictionary) -> void:
		var p: Dictionary = z.get("palette", {}) if z.get("palette") is Dictionary else {}
		var list := palette_rows(p.get(cls))
		change.call(list)
		if list.is_empty():
			p.erase(cls)
		else:
			p[cls] = list
		if p.is_empty():
			z.erase("palette")
		else:
			z["palette"] = p)


func add_material(zone: String, cls: String, id: int) -> void:
	_edit_palette(zone, cls, "", func(list: Array) -> void:
		for e: Array in list:
			if int(e[0]) == id:
				return
		list.append([id, 1.0 if list.is_empty() else 0.25]))


func remove_material(zone: String, cls: String, id: int) -> void:
	_edit_palette(zone, cls, "", func(list: Array) -> void:
		for i in range(list.size() - 1, -1, -1):
			if int(list[i][0]) == id:
				list.remove_at(i))


func set_weight(zone: String, cls: String, id: int, w: float) -> void:
	_edit_palette(zone, cls, "%s|%s|%d" % [zone, cls, id], func(list: Array) -> void:
		for e: Array in list:
			if int(e[0]) == id:
				e[1] = w)


func material_label(id: int) -> String:
	return str(_labels.get(id, "Material %d" % id))


## What the zone's closed row says.
func summary(zone: String) -> String:
	var z := zone_of(zone)
	if z.is_empty():
		return "as the layer"
	var t = z.get("trees")
	var parts: Array[String] = []
	if t is String and t == "none":
		parts.append("no trees")
	elif t is Dictionary and t.has("mix"):
		parts.append("own tree mix")
	elif t is Dictionary:
		for row: Array in TREES:
			if row[0] == t.get("species"):
				parts.append(str(row[1]).to_lower())
	if z.get("treeline") is Array:
		parts.append("treeline %d-%d m" % [int(z["treeline"][0]), int(z["treeline"][1])])
	if z.get("palette") is Dictionary and not z["palette"].is_empty():
		parts.append("%d ground types" % z["palette"].size())
	return " · ".join(parts) if not parts.is_empty() else "own limits"


func toggle_zone(zone: String) -> void:
	_open[zone] = not bool(_open.get(zone, false))
	_rebuild()


func _rebuild() -> void:
	for c in rows.get_children():
		rows.remove_child(c)
		c.queue_free()
	var has_table := not _value.is_empty()
	empty.visible = not has_table
	raster_edit.get_parent().visible = has_table
	rows.visible = has_table
	if not raster_edit.has_focus():
		raster_edit.text = str(_value.get("raster", ""))
	if not has_table:
		return
	for zone: String in ClimateZones.ZONES:
		rows.add_child(_zone_header(zone))
		if bool(_open.get(zone, false)):
			rows.add_child(_zone_form(zone))
	for zone: String in _zones():
		if not ClimateZones.ZONES.has(zone):
			var bad := Label.new()
			bad.text = "Not a zone: %s (the build refuses it)" % zone
			bad.add_theme_color_override("font_color", EditorTheme.color(EditorTheme.severity_token("error")))
			rows.add_child(bad)


func _zone_header(zone: String) -> Control:
	var row := HBoxContainer.new()
	row.name = "zone_" + zone
	var chip := ColorRect.new()
	chip.color = ClimateZones.COLOURS[zone]
	chip.custom_minimum_size = Vector2(14, 14)
	chip.size_flags_vertical = Control.SIZE_SHRINK_CENTER
	chip.tooltip_text = "This zone's colour on the map: Layers > Climate zones"
	row.add_child(chip)
	var b := Button.new()
	b.name = "open"
	b.flat = true
	b.alignment = HORIZONTAL_ALIGNMENT_LEFT
	b.text = "%s %s" % ["▾" if bool(_open.get(zone, false)) else "▸", str(ClimateZones.LABELS[zone])]
	b.pressed.connect(toggle_zone.bind(zone))
	row.add_child(b)
	var s := Label.new()
	s.name = "summary"
	s.text = summary(zone)
	s.tooltip_text = s.text
	s.theme_type_variation = "SmallLabel"
	s.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	s.horizontal_alignment = HORIZONTAL_ALIGNMENT_RIGHT
	s.clip_text = true
	s.text_overrun_behavior = TextServer.OVERRUN_TRIM_ELLIPSIS
	s.mouse_filter = Control.MOUSE_FILTER_STOP
	row.add_child(s)
	return row


## A row that wraps in a narrow Inspector, so the form never scrolls sideways.
func _labelled(title: String, help: String = "") -> HFlowContainer:
	var row := HFlowContainer.new()
	var lab := Label.new()
	lab.text = title
	lab.tooltip_text = help
	lab.mouse_filter = Control.MOUSE_FILTER_STOP
	lab.custom_minimum_size.x = 120
	lab.clip_text = true
	row.add_child(lab)
	return row


func _spin(value: float, lo: float, hi: float, step: float, unit: String = "") -> SpinBox:
	var sb := SpinBox.new()
	sb.min_value = lo
	sb.max_value = hi
	sb.step = step
	sb.value = value
	sb.suffix = unit
	sb.custom_minimum_size.x = 76
	sb.editable = _enabled
	NumberGuard.spin(sb, lo, hi)
	sb.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	return sb


func _own_check(on: bool, zone: String) -> CheckBox:
	var ck := CheckBox.new()
	ck.name = "own"
	ck.button_pressed = on
	DialogReason.set_greyed(ck, "" if _enabled else DialogReason.READ_ONLY)
	ck.tooltip_text = "Checked: this value for %s. Unchecked: the layer's own value" % str(ClimateZones.LABELS[zone])
	return ck


func _zone_form(zone: String) -> Control:
	var z := zone_of(zone)
	var box := VBoxContainer.new()
	box.name = "form_" + zone
	box.add_theme_constant_override("separation", 2)
	var t := _labelled("Trees", "Which trees grow in this zone")
	var ob := OptionButton.new()
	ob.name = "trees"
	ob.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	DialogReason.set_greyed(ob, "" if _enabled else DialogReason.READ_ONLY)
	var cur = z.get("trees")
	var cur_id := ""
	if cur is String:
		cur_id = cur
	elif cur is Dictionary:
		cur_id = str(cur.get("species", "mix"))
	for i in TREES.size():
		ob.add_item(str(TREES[i][1]), i)
		if TREES[i][0] == cur_id:
			ob.select(i)
	if cur_id == "mix":
		ob.add_item("Own mix of tree models", TREES.size())
		ob.select(TREES.size())
	ob.item_selected.connect(func(i: int) -> void:
		if i < TREES.size():
			set_trees(zone, str(TREES[i][0])))
	t.add_child(ob)
	box.add_child(t)
	box.add_child(_pair_row(zone, "treeline", "Treeline", "Height in metres where trees thin out and end", z.get("treeline"), [480, 620]))
	var low: Dictionary = z.get("lowland", {}) if z.get("lowland") is Dictionary else {}
	box.add_child(_pair_row(zone, "forest", "Forest from", "Height in metres where forest fades in: 0 and 0 lets it reach the plains", low.get("forest"), [8, 30]))
	box.add_child(_pair_row(zone, "open", "Open trees from", "Height in metres where trees in the open fade in", low.get("open"), [4, 12]))
	for n: Array in NUMBERS:
		box.add_child(_number_row(zone, n, z.get(n[0])))
	box.add_child(_colour_row(zone, z.get("canopy_rgb")))
	var head := Label.new()
	head.text = "Ground"
	head.tooltip_text = "Materials per kind of surface, with their shares. A kind with none uses the layer's own"
	head.mouse_filter = Control.MOUSE_FILTER_STOP
	head.theme_type_variation = "SmallLabel"
	box.add_child(head)
	var pal: Dictionary = z.get("palette", {}) if z.get("palette") is Dictionary else {}
	for c: Array in CLASSES:
		box.add_child(_class_row(zone, str(c[0]), str(c[1]), palette_rows(pal.get(c[0]))))
	return box


## The title over its values: two numbers do not fit beside a title in a narrow Inspector.
func _pair_row(zone: String, key: String, title: String, help: String, v, fallback: Array) -> Control:
	var box := VBoxContainer.new()
	box.name = "pair_" + key
	box.add_theme_constant_override("separation", 0)
	box.add_child(_labelled(title, help))
	var row := HBoxContainer.new()
	box.add_child(row)
	var own: bool = v is Array and v.size() == 2
	var pair: Array = v if own else fallback
	var ck := _own_check(own, zone)
	row.add_child(ck)
	var a := _spin(float(pair[0]), -100, 4000, 1, " m")
	var b := _spin(float(pair[1]), -100, 4000, 1, " m")
	a.name = "from"
	b.name = "to"
	a.editable = _enabled and own
	b.editable = _enabled and own
	var send := func() -> void: set_pair(zone, key, [a.value, b.value])
	a.value_changed.connect(func(_x: float) -> void: send.call())
	b.value_changed.connect(func(_x: float) -> void: send.call())
	ck.toggled.connect(func(on: bool) -> void: set_pair(zone, key, [a.value, b.value] if on else null))
	row.add_child(a)
	row.add_child(b)
	return box


func _number_row(zone: String, n: Array, v) -> Control:
	var row := _labelled(str(n[1]), str(n[3]))
	row.name = "number_" + str(n[0])
	var own: bool = v is float or v is int
	var ck := _own_check(own, zone)
	row.add_child(ck)
	var sb := _spin(float(v) if own else 1.0, 0, float(n[2]), 0.05, "")
	sb.name = "value"
	sb.editable = _enabled and own
	sb.value_changed.connect(func(x: float) -> void: set_number(zone, str(n[0]), snappedf(x, 0.001)))
	ck.toggled.connect(func(on: bool) -> void: set_number(zone, str(n[0]), sb.value if on else null))
	row.add_child(sb)
	return row


func _colour_row(zone: String, v) -> Control:
	var row := _labelled("Far forest colour", "The colour forests show from far away. Match it to the zone's trees")
	row.name = "canopy_rgb"
	var own: bool = v is Array and v.size() == 3
	var ck := _own_check(own, zone)
	row.add_child(ck)
	var cp := ColorPickerButton.new()
	cp.name = "value"
	cp.edit_alpha = false
	DialogReason.set_greyed(cp, DialogReason.READ_ONLY if not _enabled else ("" if own else "Only a zone with its own values can be copied"))
	cp.color = Color8(int(v[0]), int(v[1]), int(v[2])) if own else Color8(19, 21, 8)
	cp.custom_minimum_size = Vector2(76, 24)
	cp.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	cp.popup_closed.connect(func() -> void: set_canopy_colour(zone, cp.color))
	ck.toggled.connect(func(on: bool) -> void: set_canopy_colour(zone, cp.color if on else null))
	row.add_child(cp)
	return row


func _class_row(zone: String, cls: String, title: String, list: Array) -> Control:
	var col := VBoxContainer.new()
	col.name = "class_" + cls
	col.add_theme_constant_override("separation", 1)
	var head := _labelled(title)
	var add := Button.new()
	add.name = "add"
	add.text = "+ Add"
	add.flat = true
	DialogReason.set_greyed(add, "" if _enabled else DialogReason.READ_ONLY)
	add.tooltip_text = "Add a ground material to this kind of surface"
	add.size_flags_horizontal = Control.SIZE_SHRINK_END
	add.pressed.connect(open_picker.bind(zone, cls, add))
	head.add_child(add)
	col.add_child(head)
	for e: Array in list:
		var id := int(e[0])
		var row := HBoxContainer.new()
		row.name = "material_%d" % id
		var lab := Label.new()
		lab.text = material_label(id)
		lab.tooltip_text = "%s\n\nMaterial %d" % [lab.text, id]
		lab.mouse_filter = Control.MOUSE_FILTER_STOP
		lab.size_flags_horizontal = Control.SIZE_EXPAND_FILL
		lab.clip_text = true
		lab.text_overrun_behavior = TextServer.OVERRUN_TRIM_ELLIPSIS
		row.add_child(lab)
		var sb := _spin(float(e[1]) if e.size() > 1 else 1.0, 0, 1, 0.05, "")
		sb.name = "weight"
		sb.size_flags_horizontal = Control.SIZE_SHRINK_END
		sb.tooltip_text = "This material's share among the ones of this surface"
		sb.value_changed.connect(func(x: float) -> void: set_weight(zone, cls, id, snappedf(x, 0.001)))
		row.add_child(sb)
		var rm := Button.new()
		rm.name = "remove"
		rm.text = "×"
		rm.flat = true
		DialogReason.set_greyed(rm, "" if _enabled else DialogReason.READ_ONLY)
		rm.tooltip_text = "Take this material out"
		rm.pressed.connect(remove_material.bind(zone, cls, id))
		row.add_child(rm)
		col.add_child(row)
	return col


func open_picker(zone: String, cls: String, anchor: Control) -> OptionPicker:
	if picker != null and is_instance_valid(picker):
		picker.queue_free()
	picker = OptionPicker.new()
	add_child(picker)
	picker.setup(def.get("options", []), null, "Ground material", false, "climate.material")
	picker.chosen.connect(func(v) -> void: add_material(zone, cls, int(v)))
	picker.open_beside(anchor)
	return picker
