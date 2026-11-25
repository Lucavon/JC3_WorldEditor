extends VBoxContainer
## S3D-L: the `lamp_style` widget (InspectorWidgets contract) of a road's `lamps` row: the style as a combo (off / rural / modern / highway) and
## the schema's one-click presets (`presets` of the def: [{label, tooltip, values}], e.g. Village road, Highway) as flat buttons under it. A
## preset sets the style, the spacing and the side in ONE edit (`edited_props`: one undo step); a style change alone is one edit (`edited`).
## The values live in the schema only (schema/kinds/road.json), the build's rules in tools/editor/road_lamps.py.

signal edited(value)
signal edited_props(values: Dictionary)

var def: Dictionary
var combo: OptionButton
var presets_row: HBoxContainer
var _block := false
var _enabled := true


func _init(p_def: Dictionary) -> void:
	def = p_def
	name = "lamp_style"
	size_flags_horizontal = Control.SIZE_EXPAND_FILL
	add_theme_constant_override("separation", 4)
	combo = OptionButton.new()
	combo.name = "style"
	combo.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	combo.tooltip_text = str(def.get("tooltip", ""))
	for o: Dictionary in def.get("options", []):
		combo.add_item(str(o["label"]))
	combo.item_selected.connect(func(i: int) -> void:
		if not _block:
			edited.emit((def["options"] as Array)[i]["value"]))
	add_child(combo)
	var ps: Array = def.get("presets", [])
	if ps.is_empty():
		return
	presets_row = HBoxContainer.new()
	presets_row.name = "presets"
	presets_row.add_theme_constant_override("separation", 4)
	add_child(presets_row)
	for p: Dictionary in ps:
		var b := Button.new()
		b.name = "preset_" + str(p["label"]).validate_node_name()
		b.text = str(p["label"])
		b.flat = false
		b.tooltip_text = "%s\nSets the style, the spacing and the side in one step." % str(p.get("tooltip", ""))
		b.size_flags_horizontal = Control.SIZE_EXPAND_FILL
		b.pressed.connect(func() -> void:
			if not _block and _enabled:
				edited_props.emit((p["values"] as Dictionary).duplicate()))
		presets_row.add_child(b)


func set_value(v) -> void:
	_block = true
	var want := str(v) if v is String else str(Schemas.default_value(def))
	var opts: Array = def.get("options", [])
	for i in opts.size():
		if str(opts[i]["value"]) == want:
			combo.select(i)
	_block = false


func set_enabled(on: bool) -> void:
	_enabled = on
	combo.disabled = not on
	if presets_row != null:
		for b: Node in presets_row.get_children():
			(b as Button).disabled = not on
